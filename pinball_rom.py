#!/usr/bin/env python3
"""Detect whether a .vpx table needs a PinMAME ROM, which one, and whether it is installed.

The answer lives in the table script (stored as plain text inside the .vpx):
  * tables driven by PinMAME call ``LoadVPM`` (or create ``VPinMAME.Controller``);
  * the ROM name is the active (uncommented) ``cGameName = "ij_l7"`` or
    ``Controller.GameName = "spacejam"`` line.
Original/EM tables often define cGameName too (for high-score storage) but never call
LoadVPM, so they are reported as not needing a ROM.

CLI:  python3 pinball_rom.py [carpeta_o_vpx ...]
"""

from __future__ import annotations

import dataclasses
import json
import mmap
import os
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional

CACHE_FILE = Path(__file__).resolve().parent / "cache" / "rominfo.json"
_CACHE_VERSION = 2

# Needles searched with mmap.find (C speed); regexes run only on the few lines around hits.
_PINMAME_NEEDLES = (b"LoadVPM", b"loadvpm", b"LoadVpm", b"LOADVPM", b"VPinMAME.Controller", b"vpinmame.controller")
_NAME_NEEDLES = (b"GameName", b"gamename", b"Gamename", b"GAMENAME", b"gameName")
_MAX_HITS = 400
_ACTIVE_RE = re.compile(
    rb'''^[ \t]*(?:(?:Const|Dim|Private|Public)[ \t]+)?(?:cGameName|(?:Controller)?\.GameName)[ \t]*=[ \t]*"([A-Za-z0-9_\-]{2,32})"''',
    re.IGNORECASE,
)
_COMMENTED_RE = re.compile(
    rb'''^[ \t]*'[ \t]*(?:Const[ \t]+)?cGameName[ \t]*=[ \t]*"([A-Za-z0-9_\-]{2,32})"''',
    re.IGNORECASE,
)

# status values
NONE = "none"          # table does not use PinMAME
OK = "ok"              # needs ROM and it is installed
MISSING = "missing"    # needs ROM, not installed
UNKNOWN = "unknown"    # uses PinMAME but the ROM name could not be read


@dataclasses.dataclass
class RomInfo:
    uses_pinmame: bool
    rom: str = ""
    alternatives: List[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class RomStatus:
    status: str
    rom: str = ""
    alternatives: List[str] = dataclasses.field(default_factory=list)
    found_zip: Optional[Path] = None

    @property
    def needs_rom(self) -> bool:
        return self.status in (OK, MISSING, UNKNOWN)

    def label(self) -> str:
        if self.status == NONE:
            return "No necesita"
        if self.status == OK:
            return f"✓ {self.rom}"
        if self.status == MISSING:
            return f"Falta {self.rom}"
        return "Necesita (nombre desconocido)"


def _lines_with(mm, needles) -> List[tuple]:
    """(offset, line_bytes) for each line containing any needle, in file order."""
    hits = {}
    for nd in needles:
        pos = mm.find(nd)
        n = 0
        while pos != -1 and n < _MAX_HITS:
            a = mm.rfind(b"\n", max(0, pos - 300), pos) + 1 or max(0, pos - 300)
            b = mm.find(b"\n", pos, pos + 300)
            if b == -1:
                b = min(len(mm), pos + 300)
            hits[a] = mm[a:b].rstrip(b"\r")
            pos = mm.find(nd, pos + len(nd))
            n += 1
    return sorted(hits.items())


def _strip_comment(line: bytes) -> bytes:
    """Drop a VBScript ' comment (ignoring apostrophes inside "strings")."""
    in_str = False
    for i, ch in enumerate(line):
        if ch == 0x22:  # "
            in_str = not in_str
        elif ch == 0x27 and not in_str:  # '
            return line[:i]
    return line


def analyze_vpx(vpx: Path) -> RomInfo:
    """Scan the raw .vpx (OLE file) for the script markers. Uses mmap: no full read into RAM."""
    with vpx.open("rb") as fh:
        try:
            mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:  # empty file
            return RomInfo(False)
        with mm:
            # Only count LoadVPM / VPinMAME.Controller in real code, not in comments
            # (originals often say "' ... must be called before LoadVPM").
            uses = False
            for _off, line in _lines_with(mm, _PINMAME_NEEDLES):
                code = _strip_comment(line).lower()
                if b"loadvpm" in code or b"vpinmame.controller" in code:
                    uses = True
                    break
            if not uses:
                return RomInfo(False)
            rom = ""
            alts: List[str] = []
            for _off, line in _lines_with(mm, _NAME_NEEDLES):
                m = _ACTIVE_RE.match(line)
                if m and not rom:
                    rom = m.group(1).decode("ascii", "replace")
                    continue
                m = _COMMENTED_RE.match(line)
                if m:
                    a = m.group(1).decode("ascii", "replace")
                    if a not in alts:
                        alts.append(a)
    alts = [a for a in alts if a != rom]
    return RomInfo(uses_pinmame=True, rom=rom, alternatives=alts)


# --- cache keyed by path + size + mtime (tables are 50-500 MB, scanning every time is slow) ---

_cache: Optional[Dict[str, dict]] = None


def _load_cache() -> Dict[str, dict]:
    global _cache
    if _cache is None:
        try:
            data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            _cache = data.get("items", {}) if data.get("v") == _CACHE_VERSION else {}
        except (OSError, ValueError, AttributeError):
            _cache = {}
    return _cache


def _save_cache() -> None:
    if _cache is None:
        return
    try:
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_FILE.with_name(f".rominfo.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"v": _CACHE_VERSION, "items": _cache}), encoding="utf-8")
        os.replace(tmp, CACHE_FILE)
    except OSError:
        pass


def get_rom_info(vpx: Path) -> RomInfo:
    cache = _load_cache()
    try:
        st = vpx.stat()
    except OSError:
        return RomInfo(False)
    key = str(vpx.resolve())
    stamp = f"{st.st_size}:{int(st.st_mtime)}"
    hit = cache.get(key)
    if hit and hit.get("stamp") == stamp:
        return RomInfo(hit["uses"], hit.get("rom", ""), hit.get("alts", []))
    info = analyze_vpx(vpx)
    cache[key] = {"stamp": stamp, "uses": info.uses_pinmame, "rom": info.rom, "alts": info.alternatives}
    _save_cache()
    return info


def roms_dir(vpx: Path) -> Path:
    return vpx.parent / "pinmame" / "roms"


def find_rom_zip(vpx: Path, rom: str) -> Optional[Path]:
    d = roms_dir(vpx)
    if not rom or not d.is_dir():
        return None
    want = f"{rom}.zip".lower()
    for p in d.iterdir():
        if p.name.lower() == want and p.is_file():
            return p
    return None


def rom_status(vpx: Path) -> RomStatus:
    info = get_rom_info(vpx)
    if not info.uses_pinmame:
        return RomStatus(NONE)
    if not info.rom:
        return RomStatus(UNKNOWN, alternatives=info.alternatives)
    z = find_rom_zip(vpx, info.rom)
    return RomStatus(OK if z else MISSING, info.rom, info.alternatives, z)


def _main(argv: List[str]) -> int:
    targets = [Path(a).expanduser() for a in argv] or [Path.home() / "Games" / "VPinballX" / "Tables"]
    vpxs: List[Path] = []
    for t in targets:
        vpxs.extend(sorted(t.rglob("*.vpx")) if t.is_dir() else [t])
    for v in vpxs:
        st = rom_status(v)
        extra = f"  (alternativas comentadas: {', '.join(st.alternatives)})" if st.alternatives else ""
        print(f"{st.label():<28} {v.name}{extra}")
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
