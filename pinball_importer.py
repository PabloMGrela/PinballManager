#!/usr/bin/env python3
"""Direct downloader, archive inspector, and VPinballX table/ROM importer."""

from __future__ import annotations

import dataclasses
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import pinball_core as core


USER_AGENT = "PinballManager/1.3 (SteamDeck VPinballX)"
DEFAULT_DOWNLOADS_DIR = Path.home() / "Downloads"
ARCHIVE_EXTS = (".zip", ".7z", ".rar")

# Common PinMAME ROM member extensions / patterns
_ROM_EXT_RE = re.compile(
    r"^(\.(rom|bin|cpu|snd|vid|prg|chr|ic\d+|u\d+[a-z]?|l\d+[a-z]?|p\d+[a-z]?|s\d+[a-z]?|c\d+[a-z]?|d\d+[a-z]?|a\d+[a-z]?|g\d+[a-z]?|\d+[a-z]?))$",
    re.IGNORECASE,
)


@dataclasses.dataclass
class ImportCandidate:
    source_path: Path
    kind: str  # "vpx", "table_archive", "rom_zip", "b2s"
    size_bytes: int
    vpx_members: List[str]
    suggested_folder: str
    summary: str
    selected: bool = True

    @property
    def size_mb_str(self) -> str:
        mb = self.size_bytes / (1024 * 1024)
        if mb < 1.0:
            return f"{self.size_bytes / 1024:.0f} KB"
        return f"{mb:.1f} MB"


def open_url_in_browser(url: str) -> None:
    """Open a URL in the user's default browser without blocking."""
    subprocess.Popen(
        ["xdg-open", url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def sanitize_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-")
    return cleaned or "Pinball Table"


def derive_table_folder_name(vpx_filename: str) -> str:
    stem = Path(vpx_filename).stem
    # Keep "(Manufacturer Year)" if present, strip trailing mod/version junk
    name = stem.replace("_", " ")
    name = re.sub(
        r"\b(VPWmod|VPW|Siggis\s+Mod|LED\s+Mod|Ejse83|v\d+(?:\.\d+)*|\d+\.\d+(?:\.\d+)*)\b.*$",
        "",
        name,
        flags=re.IGNORECASE,
    )
    name = re.sub(r"\s+", " ", name).strip(" -_")
    return sanitize_folder_name(name or stem)


# ---------------------------------------------------------------------------
# Archive listing & safe extraction
# ---------------------------------------------------------------------------

def list_archive_members(archive_path: Path) -> List[str]:
    ext = archive_path.suffix.lower()
    if ext == ".zip":
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                return [m for m in zf.namelist() if not m.endswith("/")]
        except Exception:
            return []

    if ext == ".7z" or ext == ".rar":
        cmd = ["7z", "l", "-slt", str(archive_path)]
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode == 0:
                members: List[str] = []
                in_list = False
                for line in res.stdout.splitlines():
                    if line.strip() == "----------":
                        in_list = True
                        continue
                    if in_list and line.startswith("Path = "):
                        p = line[7:].strip()
                        if p and not p.endswith("/"):
                            members.append(p)
                if members:
                    return members
        except Exception:
            pass

        if ext == ".rar":
            try:
                res = subprocess.run(
                    ["unrar", "lb", str(archive_path)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if res.returncode == 0:
                    return [l.strip() for l in res.stdout.splitlines() if l.strip()]
            except Exception:
                pass
    return []


def _looks_like_rom_zip(archive_path: Path, members: List[str], size_bytes: int) -> bool:
    """Heuristically identify a PinMAME ROM .zip (small zip with flat ROM binaries)."""
    if archive_path.suffix.lower() != ".zip":
        return False
    if size_bytes == 0 or size_bytes > 64 * 1024 * 1024:
        return False
    if not members or len(members) > 40:
        return False
    # PinMAME ROM zips are typically named like 'taf_l7.zip', 'mm_109c.zip' (short, no spaces)
    stem = archive_path.stem
    if " " in stem or len(stem) > 20:
        return False

    rom_like = 0
    for m in members:
        if "/" in m.strip("/"):
            return False  # ROM zips are flat
        base = Path(m).name
        ext = Path(m).suffix
        if ext.lower() in (".vpx", ".exe", ".dll", ".pdf", ".mp4", ".png", ".jpg", ".html", ".py", ".sh"):
            return False
        if ext == "" or _ROM_EXT_RE.match(ext):
            rom_like += 1
    return rom_like >= 1 and (rom_like / len(members)) >= 0.5


def inspect_candidate(path: Path) -> Optional[ImportCandidate]:
    """Return ImportCandidate if `path` is a valid VPX table, table archive, ROM zip, or B2S."""
    if not path.is_file():
        return None
    ext = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0:
        return None

    if ext == ".vpx":
        return ImportCandidate(
            source_path=path,
            kind="vpx",
            size_bytes=size,
            vpx_members=[path.name],
            suggested_folder=derive_table_folder_name(path.name),
            summary="Mesa VPX lista para instalar",
        )

    if ext == ".directb2s":
        return ImportCandidate(
            source_path=path,
            kind="b2s",
            size_bytes=size,
            vpx_members=[],
            suggested_folder="",
            summary="Backglass (.directB2S)",
            selected=False,
        )

    if ext in ARCHIVE_EXTS:
        members = list_archive_members(path)
        if not members:
            return None
        vpx_members = [m for m in members if m.lower().endswith(".vpx") and "__macosx" not in m.lower()]
        if vpx_members:
            extras = []
            if any(m.lower().endswith(".directb2s") for m in members):
                extras.append("B2S")
            if any("pupvideos" in m.lower() for m in members):
                extras.append("PuP")
            if any(m.lower().endswith(".zip") for m in members):
                extras.append("ROM/ZIP")
            extra_str = f" (+ {', '.join(extras)})" if extras else ""
            return ImportCandidate(
                source_path=path,
                kind="table_archive",
                size_bytes=size,
                vpx_members=vpx_members,
                suggested_folder=derive_table_folder_name(Path(vpx_members[0]).name),
                summary=f"Archivo {ext} con {len(vpx_members)} mesa(s) VPX{extra_str}",
            )

        if _looks_like_rom_zip(path, members, size):
            return ImportCandidate(
                source_path=path,
                kind="rom_zip",
                size_bytes=size,
                vpx_members=[],
                suggested_folder="",
                summary=f"ROM PinMAME ({len(members)} archivos)",
                selected=False,
            )

    return None


def scan_importable_downloads(downloads_dir: Path = DEFAULT_DOWNLOADS_DIR) -> List[ImportCandidate]:
    """Scan `downloads_dir` (top-level) for valid VPX tables, VPX archives, and PinMAME ROMs."""
    if not downloads_dir.is_dir():
        return []
    out: List[ImportCandidate] = []
    for p in sorted(downloads_dir.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
        if p.name.startswith("."):
            continue
        cand = inspect_candidate(p)
        if cand is not None:
            out.append(cand)
    return out


def _safe_extract_archive(archive_path: Path, dest_dir: Path) -> None:
    ext = archive_path.suffix.lower()
    dest_resolved = dest_dir.resolve()

    if ext == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            for member in zf.infolist():
                target = (dest_dir / member.filename).resolve()
                if not str(target).startswith(str(dest_resolved) + os.sep) and target != dest_resolved:
                    raise RuntimeError(f"Ruta insegura en archivo ZIP: {member.filename}")
            zf.extractall(dest_dir)
        return

    if ext in (".7z", ".rar"):
        res = subprocess.run(
            ["7z", "x", "-y", f"-o{dest_dir}", str(archive_path)],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        if res.returncode == 0:
            return
        if ext == ".rar":
            res2 = subprocess.run(
                ["unrar", "x", "-o+", str(archive_path), str(dest_dir) + "/"],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            if res2.returncode == 0:
                return
        raise RuntimeError(f"Error al descomprimir {archive_path.name}: {res.stderr or res.stdout}")

    raise RuntimeError(f"Formato de archivo no soportado: {ext}")


def _copy_merge_tree(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        if item.name == "__MACOSX" or item.name.startswith("._"):
            continue
        target = dst / item.name
        if item.is_dir():
            _copy_merge_tree(item, target)
        else:
            shutil.copy2(item, target)


def import_table_file(
    source_path: Path,
    tables_root: Path = core.DEFAULT_TABLES_DIR,
    *,
    folder_name: Optional[str] = None,
    delete_source: bool = False,
    log: Callable[[str], None] = print,
) -> List[Path]:
    """Import a .vpx file or .zip/.7z/.rar archive containing .vpx into `tables_root`.

    Returns list of installed .vpx file paths.
    """
    if not source_path.is_file():
        raise FileNotFoundError(f"Archivo no encontrado: {source_path}")

    tables_root.mkdir(parents=True, exist_ok=True)
    ext = source_path.suffix.lower()

    if ext == ".vpx":
        fname = sanitize_folder_name(folder_name or derive_table_folder_name(source_path.name))
        dest_dir = tables_root / fname
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_vpx = dest_dir / source_path.name
        shutil.copy2(source_path, dest_vpx)
        log(f"Mesa copiada a {dest_vpx}")
        # Also copy sibling .vbs/.ini/.directB2S with same stem if present next to .vpx
        for extra_ext in (".vbs", ".ini", ".directB2S", ".directb2s"):
            sib = source_path.with_suffix(extra_ext)
            if sib.is_file():
                shutil.copy2(sib, dest_dir / sib.name)
                log(f"  Archivo complementario copiado: {sib.name}")
        if delete_source:
            try:
                source_path.unlink()
            except OSError:
                pass
        return [dest_vpx]

    if ext not in ARCHIVE_EXTS:
        raise ValueError(f"Formato no válido para mesa VPX: {source_path.name}")

    with tempfile.TemporaryDirectory(prefix="vpx_import_") as tmp_str:
        stage = Path(tmp_str)
        log(f"Descomprimiendo {source_path.name}...")
        _safe_extract_archive(source_path, stage)

        vpx_found = sorted(
            p for p in stage.rglob("*")
            if p.is_file() and p.suffix.lower() == ".vpx" and "__MACOSX" not in p.parts
        )
        if not vpx_found:
            raise ValueError(f"El archivo {source_path.name} no contiene ninguna mesa .vpx válida.")

        # Determine the content root (the folder containing the primary .vpx,
        # or stage root if pupvideos/pinmame/music sit alongside a subfolder)
        primary_vpx = vpx_found[0]
        vpx_parent = primary_vpx.parent
        # Check if stage has top-level companion folders like pupvideos/ or pinmame/
        has_root_companions = any(
            (stage / d).is_dir() for d in ("pupvideos", "pinmame", "music", "media", "roms")
        )
        copy_root = stage if (has_root_companions and vpx_parent != stage) else vpx_parent

        fname = sanitize_folder_name(folder_name or derive_table_folder_name(primary_vpx.name))
        dest_dir = tables_root / fname
        _copy_merge_tree(copy_root, dest_dir)

        # If any bundled PinMAME ROM zip was unpacked at root of dest_dir, move into pinmame/roms/
        for zcand in list(dest_dir.glob("*.zip")):
            zmembers = list_archive_members(zcand)
            if _looks_like_rom_zip(zcand, zmembers, zcand.stat().st_size):
                rom_dest_dir = dest_dir / "pinmame" / "roms"
                rom_dest_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(zcand), str(rom_dest_dir / zcand.name))
                log(f"  ROM detectada y colocada en pinmame/roms/{zcand.name}")

        # If a flat `roms/` directory was unpacked at root, move its contents into `pinmame/roms/`
        flat_roms = dest_dir / "roms"
        if flat_roms.is_dir():
            rom_dest_dir = dest_dir / "pinmame" / "roms"
            _copy_merge_tree(flat_roms, rom_dest_dir)
            shutil.rmtree(flat_roms, ignore_errors=True)
            log("  Carpeta roms/ movida a pinmame/roms/.")

        installed_vpx = sorted(
            p for p in dest_dir.rglob("*")
            if p.is_file() and p.suffix.lower() == ".vpx"
        )
        log(f"Instalada en {dest_dir} ({len(installed_vpx)} archivo(s) .vpx).")

        if delete_source:
            try:
                source_path.unlink()
            except OSError:
                pass
        return installed_vpx


def install_rom_zip(
    rom_zip: Path,
    target_table_dir: Path,
    *,
    delete_source: bool = False,
    log: Callable[[str], None] = print,
) -> Path:
    """Install a PinMAME ROM .zip into `<target_table_dir>/pinmame/roms/`."""
    if not rom_zip.is_file():
        raise FileNotFoundError(f"ROM no encontrada: {rom_zip}")
    rom_dir = target_table_dir / "pinmame" / "roms"
    rom_dir.mkdir(parents=True, exist_ok=True)
    dest = rom_dir / rom_zip.name
    shutil.copy2(rom_zip, dest)
    log(f"ROM instalada en {dest}")
    if delete_source:
        try:
            rom_zip.unlink()
        except OSError:
            pass
    return dest


def install_b2s_file(
    b2s_path: Path,
    target_table_dir: Path,
    *,
    delete_source: bool = False,
    log: Callable[[str], None] = print,
) -> Path:
    """Copy a .directB2S file into `<target_table_dir>/`."""
    if not b2s_path.is_file():
        raise FileNotFoundError(f"Backglass no encontrado: {b2s_path}")
    target_table_dir.mkdir(parents=True, exist_ok=True)
    dest = target_table_dir / b2s_path.name
    shutil.copy2(b2s_path, dest)
    log(f"Backglass instalado en {dest}")
    if delete_source:
        try:
            b2s_path.unlink()
        except OSError:
            pass
    return dest


# ---------------------------------------------------------------------------
# Direct HTTP downloader (validates response is a real file, not HTML login)
# ---------------------------------------------------------------------------

def _guess_filename_from_response(url: str, headers: object) -> str:
    cd = ""
    if hasattr(headers, "get"):
        cd = str(headers.get("Content-Disposition") or "")
    m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cd, flags=re.IGNORECASE)
    if m:
        name = urllib.parse.unquote(m.group(1).strip())
        if name:
            return Path(name).name
    path_name = Path(urllib.parse.unquote(urllib.parse.urlparse(url).path)).name
    return path_name or "download.zip"


def download_direct_url(
    url: str,
    dest_dir: Path,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    log: Callable[[str], None] = print,
) -> Path:
    """Download a direct file URL into `dest_dir`, rejecting HTML login/bot pages."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    log(f"Descargando {url} ...")
    with urllib.request.urlopen(req, timeout=45) as resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or "application/xhtml" in ctype:
            raise RuntimeError(
                "Esta web devolvió una página HTML (requiere iniciar sesión o descarga manual en el navegador)."
            )
        total = int(resp.headers.get("Content-Length") or 0)
        fname = _guess_filename_from_response(resp.geturl() or url, resp.headers)
        out_path = dest_dir / fname
        tmp_path = out_path.with_name(f".{fname}.part.{os.getpid()}")

        done = 0
        first_chunk = True
        try:
            with tmp_path.open("wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    if first_chunk:
                        first_chunk = False
                        head = chunk[:256].lstrip().lower()
                        if head.startswith((b"<!doctype html", b"<html", b"<head")):
                            raise RuntimeError(
                                "El enlace devolvió HTML en lugar de un archivo descargable. Ábrelo en el navegador."
                            )
                    fh.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
            os.replace(tmp_path, out_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise

    log(f"Descarga completada: {out_path.name} ({done / (1024 * 1024):.1f} MB)")
    return out_path


# ---------------------------------------------------------------------------
# Install a bundle of freshly downloaded files (table + ROM + B2S)
# ---------------------------------------------------------------------------

def install_downloaded_files(
    files: List[Path],
    tables_root: Path = core.DEFAULT_TABLES_DIR,
    *,
    folder_name: Optional[str] = None,
    target_table_dir: Optional[Path] = None,
    log: Callable[[str], None] = print,
) -> Tuple[List[Path], int, List[str]]:
    """Install downloaded files: tables first, then ROMs/B2S into the table's folder.

    Returns (installed_vpx_paths, extras_installed, skipped_file_names).
    """
    cands = []
    skipped: List[str] = []
    for f in files:
        c = inspect_candidate(f)
        if c is None:
            skipped.append(f.name)
        else:
            cands.append(c)

    installed: List[Path] = []
    for c in cands:
        if c.kind in ("vpx", "table_archive"):
            installed.extend(import_table_file(c.source_path, tables_root, folder_name=folder_name, log=log))

    dest = installed[0].parent if installed else target_table_dir
    extras = 0
    for c in cands:
        if c.kind not in ("rom_zip", "b2s"):
            continue
        if dest is None:
            skipped.append(c.source_path.name)
            continue
        if c.kind == "rom_zip":
            install_rom_zip(c.source_path, dest, log=log)
        else:
            install_b2s_file(c.source_path, dest, log=log)
        extras += 1
    return installed, extras, skipped
