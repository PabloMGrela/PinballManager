#!/usr/bin/env python3
"""Core backend for Pinball Manager (VPinballX + Steam Deck vertical setup)."""

from __future__ import annotations

import base64
import dataclasses
import glob
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import time
import zlib
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pinball_art as art


HOME_DIR = Path.home()
APP_DIR = Path(__file__).resolve().parent
STEAM_ROOT = HOME_DIR / ".local" / "share" / "Steam"
VPINBALL_DIR = HOME_DIR / "Applications" / "VPinballX"
VPINBALL_EXE = VPINBALL_DIR / "VPinballX_BGFX"
VPINBALL_ICON = VPINBALL_DIR / "docs" / "img" / "VisualPinball.svg"
VPINBALL_INI = HOME_DIR / ".local" / "share" / "VPinballX" / "10.9" / "VPinballX.ini"
DEFAULT_TABLES_DIR = HOME_DIR / "Games" / "VPinballX" / "Tables"
CONTROLLER_TEMPLATE_NAME = "vpinballx_neptune_vertical.vdf"
CONTROLLER_TEMPLATE_PATH = STEAM_ROOT / "controller_base" / "templates" / CONTROLLER_TEMPLATE_NAME
BUNDLED_CONTROLLER_TEMPLATE = APP_DIR / "templates" / CONTROLLER_TEMPLATE_NAME
COLLECTION_NAME = "Pinball"
BACKUP_ROOT = APP_DIR / "backups"

DEFAULT_TABLE_INI = """[TableOverride]
ViewDTMode = 1
ViewDTLookAt = 43.0
ViewDTFOV = 60.5
ViewDTScaleX = 1.0
ViewDTScaleY = 1.0
ViewDTScaleZ = 1.0
ViewDTPlayerX = 0.0
ViewDTPlayerY = 0.0
ViewDTPlayerZ = 1100.0
ViewDTHOfs = 0.0
ViewDTVOfs = 0.0
ViewDTRotation = 0.0
"""

GLOBAL_VERTICAL_SETTINGS = {
    "Player": {
        "BGSet": "1",
        "CabinetAutofitMode": "2",
        "CabinetAutofitPos": "0.05",
    },
    "ScoreView": {
        "ScoreViewOutput": "2",
    },
    "TableOverride": {
        "ViewCabMode": "2",
        "ViewCabRotation": "0.0",
    },
}


@dataclasses.dataclass
class TableEntry:
    vpx_path: Path
    display_name: str
    suggested_name: str
    appid_u32: int
    appid_s32: int
    in_steam: bool
    shortcut_index: Optional[str]
    in_collection: bool
    controls_ok: bool
    rotation_ok: bool
    has_roms: bool
    icon_path: str
    artwork: art.TableArtworkStatus = dataclasses.field(default_factory=art.TableArtworkStatus)
    selected: bool = False

    @property
    def artwork_ok(self) -> bool:
        return self.artwork.has_essential

    @property
    def status(self) -> str:
        if not self.in_steam:
            return "new"
        if not (self.in_collection and self.controls_ok and self.rotation_ok and self.artwork_ok):
            return "incomplete"
        return "ready"


# ---------------------------------------------------------------------------
# Steam paths & helpers
# ---------------------------------------------------------------------------

def detect_steam_user_id() -> str:
    """Detect the active Steam userdata numeric ID."""
    userdata = STEAM_ROOT / "userdata"
    candidates = []
    fallback_dirs = []
    if userdata.is_dir():
        for entry in userdata.iterdir():
            if entry.is_dir() and entry.name.isdigit() and entry.name != "0":
                sc = entry / "config" / "shortcuts.vdf"
                if sc.is_file():
                    candidates.append((sc.stat().st_mtime, entry.name))
                else:
                    fallback_dirs.append((entry.stat().st_mtime, entry.name))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    if fallback_dirs:
        fallback_dirs.sort(reverse=True)
        return fallback_dirs[0][1]
    raise RuntimeError(
        f"No se encontró ningún usuario de Steam en {userdata}. "
        "Inicia sesión en Steam al menos una vez antes de ejecutar Pinball Manager."
    )


def ensure_controller_template_installed(log: Optional[Callable[[str], None]] = None) -> bool:
    """Install the bundled R4/R5 vertical Steam Input template if missing."""
    if CONTROLLER_TEMPLATE_PATH.is_file():
        return True
    if BUNDLED_CONTROLLER_TEMPLATE.is_file():
        CONTROLLER_TEMPLATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(BUNDLED_CONTROLLER_TEMPLATE, CONTROLLER_TEMPLATE_PATH)
        if log is not None:
            log(f"Plantilla de controles instalada en {CONTROLLER_TEMPLATE_PATH}.")
        return True
    return False


def get_steam_paths(user_id: Optional[str] = None) -> Dict[str, Path]:
    uid = user_id or detect_steam_user_id()
    cfg = STEAM_ROOT / "userdata" / uid / "config"
    cc_dir = STEAM_ROOT / "steamapps" / "common" / "Steam Controller Configs" / uid / "config"
    return {
        "user_id": Path(uid),
        "config_dir": cfg,
        "shortcuts": cfg / "shortcuts.vdf",
        "localconfig": cfg / "localconfig.vdf",
        "grid_dir": cfg / "grid",
        "ns1": cfg / "cloudstorage" / "cloud-storage-namespace-1.json",
        "ns1_mod": cfg / "cloudstorage" / "cloud-storage-namespace-1.modified.json",
        "controller_config_dir": cc_dir,
    }


def get_neptune_configset_paths(controller_config_dir: Path) -> List[Path]:
    """Return configset_controller_neptune.vdf and any built-in Deck serial configsets."""
    paths: List[Path] = []
    neptune = controller_config_dir / "configset_controller_neptune.vdf"
    paths.append(neptune)

    # Detect built-in Steam Deck controller serials (e.g. FWAAXXXXXXXX)
    if controller_config_dir.is_dir():
        for p in sorted(controller_config_dir.glob("configset_*.vdf")):
            if p == neptune:
                continue
            name = p.name
            if name.startswith("configset_controller_"):
                continue
            # Match Steam Deck serials (FWAA...) or any configset already referencing our template
            try:
                content = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            if name.startswith("configset_FW") or CONTROLLER_TEMPLATE_NAME in content:
                paths.append(p)
    return paths


def quoted_vpinball_exe() -> str:
    return f'"{VPINBALL_EXE}"'


def compute_shortcut_appid(exe: str, appname: str) -> Tuple[int, int]:
    """Return (appid_u32, appid_s32) using Steam's CRC32 shortcut algorithm."""
    u32 = (zlib.crc32((exe + appname).encode("utf-8")) | 0x80000000) & 0xFFFFFFFF
    s32 = struct.unpack("<i", struct.pack("<I", u32))[0]
    return u32, s32


def sanitize_controller_key(appname: str) -> str:
    """Sanitize a non-Steam shortcut name the same way Steam builds configset keys."""
    return re.sub(r'[/\\:*?"<>|.]', "", appname).lower().strip()


def suggest_display_name(vpx_path: Path) -> str:
    """Derive a clean Steam display name from a .vpx file path."""
    stem = vpx_path.stem
    # Replace underscores with spaces
    name = stem.replace("_", " ")
    # Remove bracketed/parenthesized metadata like (Williams 1997), (Original), [Mod]
    name = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", name)
    # Remove common trailing mod/version suffixes
    name = re.sub(
        r"\b(VPWmod|VPW|mod|Siggis\s+Mod|LED\s+Mod|Ejse83|v\d+(?:\.\d+)*|\d+\.\d+(?:\.\d+)*)\b.*$",
        "",
        name,
        flags=re.IGNORECASE,
    )
    # Insert spaces around '&' if glued (e.g., Dungeons&Dragons -> Dungeons & Dragons)
    name = re.sub(r"\s*&\s*", " & ", name)
    name = re.sub(r"\s+", " ", name).strip(" -_")
    if not name:
        name = vpx_path.parent.name or vpx_path.stem
    return name


def detect_table_icon(vpx_path: Path, appid_u32: int, grid_dir: Path) -> str:
    """Pick the best available icon for a table."""
    art_status = art.inspect_table_artwork(grid_dir, appid_u32)
    if art_status.icon_path is not None:
        return str(art_status.icon_path)
    table_dir = vpx_path.parent
    if table_dir.is_dir():
        for pattern in ("media/*icon*.png", "media/*.png", "*icon*.png", "*.png"):
            matches = sorted(table_dir.glob(pattern))
            if matches:
                return str(matches[0])
    if VPINBALL_ICON.is_file():
        return str(VPINBALL_ICON)
    return ""


def set_shortcut_field(
    sc_fields: List[Tuple[int, str, object]],
    field_name: str,
    field_type: int,
    new_value: object,
) -> bool:
    """Update or insert a field in a shortcut's VDF field list. Returns True if modified."""
    for i, (t, k, v) in enumerate(sc_fields):
        if k.lower() == field_name.lower():
            if t == field_type and v == new_value:
                return False
            sc_fields[i] = (field_type, k, new_value)
            return True
    sc_fields.append((field_type, field_name, new_value))
    return True


def update_shortcut_icon(
    appid_u32: int,
    icon_path: str,
    user_id: Optional[str] = None,
) -> bool:
    """Update the icon field of an existing shortcut in shortcuts.vdf."""
    if not icon_path:
        return False
    paths = get_steam_paths(user_id)
    if not paths["shortcuts"].is_file():
        return False
    root_items, sc_entries = load_shortcuts(paths["shortcuts"])
    changed = False
    for _, _, sc_fields in sc_entries:
        assert isinstance(sc_fields, list)
        d = vdf_list_to_dict(sc_fields)
        if (int(d.get("appid", 0)) & 0xFFFFFFFF) == appid_u32:
            if set_shortcut_field(sc_fields, "icon", 0x01, icon_path):
                changed = True
            break
    if changed:
        atomic_write_bytes(paths["shortcuts"], dump_binary_vdf(root_items))
    return changed


# ---------------------------------------------------------------------------
# Lossless Binary VDF parser / writer for shortcuts.vdf
# ---------------------------------------------------------------------------

def parse_binary_vdf(data: bytes, pos: int = 0) -> Tuple[List[Tuple[int, str, object]], int]:
    items: List[Tuple[int, str, object]] = []
    while pos < len(data):
        t = data[pos]
        pos += 1
        if t == 0x08:
            break
        end = data.index(b"\x00", pos)
        key = data[pos:end].decode("utf-8", errors="surrogateescape")
        pos = end + 1
        if t == 0x00:
            val, pos = parse_binary_vdf(data, pos)
            items.append((t, key, val))
        elif t == 0x01:
            end = data.index(b"\x00", pos)
            val = data[pos:end].decode("utf-8", errors="surrogateescape")
            pos = end + 1
            items.append((t, key, val))
        elif t == 0x02:
            val = struct.unpack("<i", data[pos:pos + 4])[0]
            pos += 4
            items.append((t, key, val))
        else:
            raise ValueError(f"Unsupported binary VDF type {t:#x} at offset {pos - 1}")
    return items, pos


def dump_binary_vdf(items: List[Tuple[int, str, object]]) -> bytes:
    out = bytearray()
    for t, key, val in items:
        out.append(t)
        out.extend(key.encode("utf-8", errors="surrogateescape") + b"\x00")
        if t == 0x00:
            assert isinstance(val, list)
            out.extend(dump_binary_vdf(val))
        elif t == 0x01:
            assert isinstance(val, str)
            out.extend(val.encode("utf-8", errors="surrogateescape") + b"\x00")
        elif t == 0x02:
            assert isinstance(val, int)
            out.extend(struct.pack("<i", val))
        else:
            raise ValueError(f"Unsupported binary VDF type {t:#x}")
    out.append(0x08)
    return bytes(out)


def vdf_list_to_dict(items: List[Tuple[int, str, object]]) -> Dict[str, object]:
    result: Dict[str, object] = {}
    for t, k, v in items:
        result[k.lower()] = vdf_list_to_dict(v) if t == 0x00 else v
    return result


def extract_vpx_from_launch_options(launch_options: str) -> Optional[Path]:
    if not launch_options:
        return None
    m = re.search(r'-Play\s+"([^"]+\.vpx)"', launch_options, flags=re.IGNORECASE)
    if m:
        return Path(m.group(1))
    m = re.search(r"-Play\s+(\S+\.vpx)", launch_options, flags=re.IGNORECASE)
    if m:
        return Path(m.group(1))
    return None


def load_shortcuts(shortcuts_path: Path) -> Tuple[List[Tuple[int, str, object]], List[Tuple[int, str, object]]]:
    """Return (root_items, shortcuts_entries_list)."""
    if not shortcuts_path.is_file():
        sc_list: List[Tuple[int, str, object]] = []
        return [(0x00, "shortcuts", sc_list)], sc_list
    raw = shortcuts_path.read_bytes()
    root_items, _ = parse_binary_vdf(raw)
    for t, k, v in root_items:
        if t == 0x00 and k.lower() == "shortcuts":
            return root_items, v  # type: ignore[return-value]
    sc_list = []
    root_items.append((0x00, "shortcuts", sc_list))
    return root_items, sc_list


def make_shortcut_entry(
    appid_s32: int,
    appname: str,
    vpx_path: Path,
    icon_path: str,
) -> List[Tuple[int, str, object]]:
    return [
        (0x02, "appid", appid_s32),
        (0x01, "appname", appname),
        (0x01, "exe", quoted_vpinball_exe()),
        (0x01, "StartDir", f"{VPINBALL_DIR}/"),
        (0x01, "icon", icon_path),
        (0x01, "ShortcutPath", ""),
        (0x01, "LaunchOptions", f'-Play "{vpx_path}"'),
        (0x02, "IsHidden", 0),
        (0x02, "AllowDesktopConfig", 1),
        (0x02, "AllowOverlay", 1),
        (0x02, "OpenVR", 0),
        (0x02, "Devkit", 0),
        (0x01, "DevkitGameID", ""),
        (0x02, "DevkitOverrideAppID", 0),
        (0x02, "LastPlayTime", 0),
        (0x01, "FlatpakAppID", ""),
        (0x01, "sortas", ""),
        (0x00, "tags", []),
    ]


# ---------------------------------------------------------------------------
# Steam Collection (cloud-storage-namespace-1.json + localconfig.vdf)
# ---------------------------------------------------------------------------

def find_pinball_collection_id(ns1_path: Path) -> Optional[str]:
    if not ns1_path.is_file():
        return None
    try:
        ns1 = json.loads(ns1_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    for key, obj in ns1:
        if not isinstance(key, str) or not key.startswith("user-collections."):
            continue
        if obj.get("is_deleted"):
            continue
        val_str = obj.get("value")
        if not val_str:
            continue
        try:
            val = json.loads(val_str)
        except Exception:
            continue
        if str(val.get("name", "")).strip().lower() == COLLECTION_NAME.lower():
            return str(val.get("id"))
    return None


def read_local_collection_appids(localconfig_path: Path, col_id: Optional[str]) -> set[int]:
    if not col_id or not localconfig_path.is_file():
        return set()
    text = localconfig_path.read_text(encoding="utf-8", errors="ignore")
    m = re.search(r'^\s*"user-collections"\s+"(.*)"\r?$', text, flags=re.MULTILINE)
    if not m:
        return set()
    try:
        unescaped = m.group(1).replace('\\"', '"').replace("\\\\", "\\")
        uc_obj = json.loads(unescaped)
        col = uc_obj.get(col_id, {})
        return {int(x) for x in col.get("added", [])}
    except Exception:
        return set()


def generate_collection_id() -> str:
    raw = secrets.token_bytes(9)
    b64 = base64.b64encode(raw).decode("ascii").replace("/", "+")
    return f"uc-{b64}"


def ensure_pinball_collection_and_add(
    paths: Dict[str, Path],
    appids_u32: List[int],
    log: Callable[[str], None],
) -> str:
    ns1_path = paths["ns1"]
    mod1_path = paths["ns1_mod"]
    local_path = paths["localconfig"]

    col_id = find_pinball_collection_id(ns1_path)
    if not col_id:
        col_id = generate_collection_id()
        col_key = f"user-collections.{col_id}"
        ns1 = json.loads(ns1_path.read_text(encoding="utf-8")) if ns1_path.is_file() else []
        val_str = json.dumps(
            {"id": col_id, "name": COLLECTION_NAME, "added": [], "removed": []},
            separators=(",", ":"),
        )
        ns1.append(
            [
                col_key,
                {
                    "key": col_key,
                    "timestamp": int(time.time()),
                    "value": val_str,
                    "conflictResolutionMethod": "custom",
                    "strMethodId": "union-collections",
                },
            ]
        )
        atomic_write_text(ns1_path, json.dumps(ns1, separators=(",", ":")))

        mod1 = json.loads(mod1_path.read_text(encoding="utf-8")) if mod1_path.is_file() else []
        if col_key not in mod1:
            mod1.append(col_key)
        atomic_write_text(mod1_path, json.dumps(mod1, separators=(",", ":")))
        log(f"Colección '{COLLECTION_NAME}' creada ({col_id}).")

    # Update localconfig.vdf -> WebStorage -> user-collections
    lines = local_path.read_text(encoding="utf-8").splitlines(keepends=True)
    updated = False
    for idx, line in enumerate(lines):
        m = re.match(r'^(\s*"user-collections"\s+")(.*)("[\r\n]*)$', line)
        if m:
            unescaped = m.group(2).replace('\\"', '"').replace("\\\\", "\\")
            uc_obj = json.loads(unescaped)
            entry = uc_obj.get(col_id, {"id": col_id, "added": [], "removed": []})
            existing = list(entry.get("added", []))
            added_count = 0
            for aid in appids_u32:
                if aid not in existing:
                    existing.append(aid)
                    added_count += 1
            entry["id"] = col_id
            entry["added"] = existing
            entry.setdefault("removed", [])
            uc_obj[col_id] = entry

            new_json = json.dumps(uc_obj, separators=(",", ":"))
            new_escaped = new_json.replace("\\", "\\\\").replace('"', '\\"')
            lines[idx] = m.group(1) + new_escaped + m.group(3)
            updated = True
            log(f"Colección '{COLLECTION_NAME}': +{added_count} mesas añadidas (total {len(existing)}).")
            break

    if not updated:
        raise RuntimeError(
            "No se encontró la clave 'user-collections' dentro de localconfig.vdf."
        )

    atomic_write_text(local_path, "".join(lines))
    return col_id


# ---------------------------------------------------------------------------
# Steam Input vertical controller configsets (R4/R5 flippers)
# ---------------------------------------------------------------------------

def read_configset_templates(configset_path: Path) -> Dict[str, str]:
    if not configset_path.is_file():
        return {}
    text = configset_path.read_text(encoding="utf-8", errors="ignore")
    mapping: Dict[str, str] = {}
    for m in re.finditer(
        r'"([^"]+)"\s*\{\s*([^}]*)\}', text, flags=re.DOTALL
    ):
        key = m.group(1).lower()
        body = m.group(2)
        tm = re.search(r'"template"\s+"([^"]+)"', body)
        if tm:
            mapping[key] = tm.group(1)
    return mapping


def upsert_configset_templates(
    configset_path: Path,
    keys: List[str],
    template_name: str,
) -> int:
    """Ensure every sanitized key in `keys` points to `template_name` in `configset_path`."""
    if not configset_path.is_file():
        text = '"controller_config"\n{\n}\n'
    else:
        text = configset_path.read_text(encoding="utf-8")

    changed = 0
    for key in keys:
        block_re = re.compile(
            r'(\s*"' + re.escape(key) + r'"\s*[\r\n]+\s*\{\s*[\r\n]+)(.*?)([\r\n]+\s*\})',
            flags=re.DOTALL | re.IGNORECASE,
        )
        m = block_re.search(text)
        if m:
            body = m.group(2)
            if f'"{template_name}"' in body:
                continue
            new_block = f'\n\t"{key}"\n\t{{\n\t\t"template"\t\t"{template_name}"\n\t}}'
            text = text[:m.start()] + new_block + text[m.end():]
            changed += 1
        else:
            # Insert right before final closing brace
            close_idx = text.rfind("}")
            if close_idx == -1:
                raise RuntimeError(f"Formato VDF inválido en {configset_path}")
            insertion = f'\t"{key}"\n\t{{\n\t\t"template"\t\t"{template_name}"\n\t}}\n'
            text = text[:close_idx] + insertion + text[close_idx:]
            changed += 1

    if changed > 0:
        atomic_write_text(configset_path, text)
    return changed


# ---------------------------------------------------------------------------
# VPinballX rotation & per-table .ini configuration
# ---------------------------------------------------------------------------

def check_global_vpinball_vertical() -> bool:
    if not VPINBALL_INI.is_file():
        return False
    text = VPINBALL_INI.read_text(encoding="utf-8", errors="ignore")
    checks = [
        r"(?m)^BGSet\s*=\s*1\s*$",
        r"(?m)^CabinetAutofitMode\s*=\s*2\s*$",
        r"(?m)^ScoreViewOutput\s*=\s*2\s*$",
    ]
    return all(re.search(pat, text) for pat in checks)


def ensure_global_vpinball_vertical(log: Callable[[str], None]) -> bool:
    if not VPINBALL_INI.is_file():
        log(f"Aviso: no se encontró {VPINBALL_INI}; se omite ajuste global.")
        return False
    text = VPINBALL_INI.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines(keepends=True)
    section = ""
    changed = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip()
            continue
        if section in GLOBAL_VERTICAL_SETTINGS and "=" in stripped and not stripped.startswith(";"):
            k, v = stripped.split("=", 1)
            k = k.strip()
            v = v.strip()
            if k in GLOBAL_VERTICAL_SETTINGS[section]:
                desired = GLOBAL_VERTICAL_SETTINGS[section][k]
                if v != desired:
                    eol = "\r\n" if line.endswith("\r\n") else "\n"
                    lines[i] = f"{k} = {desired}{eol}"
                    changed = True

    if changed:
        atomic_write_text(VPINBALL_INI, "".join(lines))
        log("VPinballX.ini global ajustado a modo vertical/cabinet (BGSet = 1).")
    return changed


def check_table_ini_ok(vpx_path: Path) -> bool:
    ini_path = vpx_path.with_suffix(".ini")
    if not ini_path.is_file():
        return False
    text = ini_path.read_text(encoding="utf-8", errors="ignore")
    # Ensure no conflicting overrides break vertical mode or controls
    if re.search(r"(?m)^BGSet\s*=\s*0\s*$", text):
        return False
    if re.search(r"(?m)^\[Input\]\s*$", text):
        return False
    m_rot = re.search(r"(?m)^ViewCabRotation\s*=\s*([0-9.\-]+)\s*$", text)
    if m_rot and float(m_rot.group(1)) != 0.0:
        return False
    return True


def configure_table_ini(vpx_path: Path, log: Callable[[str], None]) -> bool:
    ini_path = vpx_path.with_suffix(".ini")
    if not ini_path.is_file():
        atomic_write_text(ini_path, DEFAULT_TABLE_INI)
        log(f"Creado .ini de mesa: {ini_path.name}")
        return True

    text = ini_path.read_text(encoding="utf-8", errors="ignore")
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    skip_section = False
    changed = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            sec = stripped[1:-1].strip()
            if sec.lower() == "input":
                skip_section = True
                changed = True
                continue
            skip_section = False
        if skip_section:
            continue
        if re.match(r"^BGSet\s*=\s*0\s*$", stripped):
            changed = True
            continue
        m_rot = re.match(r"^ViewCabRotation\s*=\s*([0-9.\-]+)\s*$", stripped)
        if m_rot and float(m_rot.group(1)) != 0.0:
            eol = "\r\n" if line.endswith("\r\n") else "\n"
            out.append(f"ViewCabRotation = 0.0{eol}")
            changed = True
            continue
        out.append(line)

    if changed:
        atomic_write_text(ini_path, "".join(out))
        log(f"Limpiado .ini conflictivo en: {ini_path.name}")
    return changed


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

def scan_tables(
    tables_dir: Path,
    user_id: Optional[str] = None,
    include_other_steam_tables: bool = True,
) -> List[TableEntry]:
    paths = get_steam_paths(user_id)
    _, sc_entries = load_shortcuts(paths["shortcuts"])

    # Index existing VPinballX shortcuts by resolved .vpx path
    existing_by_vpx: Dict[Path, Tuple[str, Dict[str, object], Path]] = {}
    for _, sc_idx, sc_fields in sc_entries:
        assert isinstance(sc_fields, list)
        d = vdf_list_to_dict(sc_fields)
        exe = str(d.get("exe", ""))
        if "vpinball" not in exe.lower():
            continue
        vpx = extract_vpx_from_launch_options(str(d.get("launchoptions", "")))
        if vpx:
            try:
                key_path = vpx.resolve()
            except OSError:
                key_path = vpx
            existing_by_vpx[key_path] = (sc_idx, d, vpx)

    col_id = find_pinball_collection_id(paths["ns1"])
    col_appids = read_local_collection_appids(paths["localconfig"], col_id)

    cc_paths = get_neptune_configset_paths(paths["controller_config_dir"])
    cc_maps = [read_configset_templates(p) for p in cc_paths]
    global_vert_ok = check_global_vpinball_vertical()

    vpx_files: List[Path] = []
    seen_resolved: set[Path] = set()
    if tables_dir.is_dir():
        for root, _, files in os.walk(tables_dir):
            for fname in files:
                if fname.lower().endswith(".vpx"):
                    p = Path(root) / fname
                    vpx_files.append(p)
                    try:
                        seen_resolved.add(p.resolve())
                    except OSError:
                        seen_resolved.add(p)

    # Also surface already-registered VPinballX shortcuts from other folders (e.g. Downloads)
    if include_other_steam_tables:
        for resolved_key, (_, _, raw_vpx) in existing_by_vpx.items():
            if resolved_key not in seen_resolved:
                vpx_files.append(raw_vpx)
                seen_resolved.add(resolved_key)

    vpx_files.sort(key=lambda p: str(p).lower())

    entries: List[TableEntry] = []
    for vpx in vpx_files:
        try:
            resolved = vpx.resolve()
        except OSError:
            resolved = vpx

        suggested = suggest_display_name(vpx)
        if resolved in existing_by_vpx:
            sc_idx, d, _ = existing_by_vpx[resolved]
            appname = str(d.get("appname", suggested))
            appid_s32 = int(d.get("appid", 0))
            appid_u32 = appid_s32 & 0xFFFFFFFF
            in_steam = True
            icon_path = str(d.get("icon", ""))
        else:
            sc_idx = None
            appname = suggested
            appid_u32, appid_s32 = compute_shortcut_appid(quoted_vpinball_exe(), appname)
            in_steam = False
            icon_path = detect_table_icon(vpx, appid_u32, paths["grid_dir"])

        sanitized = sanitize_controller_key(appname)
        controls_ok = (
            CONTROLLER_TEMPLATE_PATH.is_file()
            and len(cc_maps) > 0
            and all(m.get(sanitized) == CONTROLLER_TEMPLATE_NAME for m in cc_maps)
        )
        in_collection = in_steam and (appid_u32 in col_appids)
        rotation_ok = global_vert_ok and (check_table_ini_ok(vpx) if vpx.is_file() else True)
        roms_dir = vpx.parent / "pinmame" / "roms"
        has_roms = roms_dir.is_dir() and any(roms_dir.iterdir())
        artwork_status = art.inspect_table_artwork(paths["grid_dir"], appid_u32)

        entries.append(
            TableEntry(
                vpx_path=vpx,
                display_name=appname,
                suggested_name=suggested,
                appid_u32=appid_u32,
                appid_s32=appid_s32,
                in_steam=in_steam,
                shortcut_index=sc_idx,
                in_collection=in_collection,
                controls_ok=controls_ok,
                rotation_ok=rotation_ok,
                has_roms=has_roms,
                icon_path=icon_path,
                artwork=artwork_status,
                selected=(not in_steam),
            )
        )

    return entries


# ---------------------------------------------------------------------------
# Steam process lifecycle & atomic file helpers
# ---------------------------------------------------------------------------

def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def is_steam_running() -> bool:
    pid_file = HOME_DIR / ".steam" / "steam.pid"
    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text().strip())
            if pid > 0 and Path(f"/proc/{pid}").exists():
                return True
        except Exception:
            pass
    try:
        res = subprocess.run(
            ["pgrep", "-x", "steam"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def shutdown_steam(log: Callable[[str], None], timeout: float = 20.0) -> bool:
    if not is_steam_running():
        return True
    log("Cerrando Steam de forma segura (steam -shutdown)...")
    try:
        subprocess.run(["steam", "-shutdown"], check=False, timeout=10)
    except Exception as exc:
        log(f"Aviso al enviar cierre a Steam: {exc}")

    deadline = time.time() + timeout
    while time.time() < deadline:
        if not is_steam_running():
            time.sleep(0.8)
            log("Steam cerrado correctamente.")
            return True
        time.sleep(0.5)

    log("Aviso: Steam tardó demasiado en cerrarse.")
    return not is_steam_running()


def get_running_steam_cmdline() -> Optional[List[str]]:
    """Capture Steam's current command-line flags before shutting it down."""
    pid_file = HOME_DIR / ".steam" / "steam.pid"
    if pid_file.is_file():
        try:
            pid = int(pid_file.read_text().strip())
            cmdline_p = Path(f"/proc/{pid}/cmdline")
            if pid > 0 and cmdline_p.is_file():
                raw = cmdline_p.read_bytes().split(b"\x00")
                args = [x.decode("utf-8", errors="ignore") for x in raw if x]
                if args:
                    # Prefer /usr/bin/steam wrapper rather than internal ubuntu12_32/steam binary
                    flags = [a for a in args[1:] if a.startswith("-")]
                    return ["/usr/bin/steam", *flags]
        except Exception:
            pass
    return None


def start_steam(log: Callable[[str], None], cmdline: Optional[List[str]] = None) -> None:
    log("Iniciando Steam en segundo plano...")
    cmd = cmdline or ["/usr/bin/steam", "-steamdeck", "-pipewire", "-silent"]
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception as exc:
        log(f"No se pudo relanzar Steam automáticamente: {exc}")


def create_backups(paths: Dict[str, Path], cc_paths: List[Path], log: Callable[[str], None]) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_ROOT / stamp
    dest.mkdir(parents=True, exist_ok=True)
    targets = [
        paths["shortcuts"],
        paths["localconfig"],
        paths["ns1"],
        paths["ns1_mod"],
        VPINBALL_INI,
        *cc_paths,
    ]
    copied = 0
    for src in targets:
        if src.is_file():
            shutil.copy2(src, dest / src.name)
            copied += 1
    log(f"Copia de seguridad creada ({copied} archivos) en {dest}")
    return dest


# ---------------------------------------------------------------------------
# Main apply operation
# ---------------------------------------------------------------------------

def apply_tables(
    selected_entries: List[TableEntry],
    *,
    add_to_steam_and_collection: bool = True,
    configure_artwork: bool = True,
    configure_controls: bool = True,
    configure_rotation: bool = True,
    auto_restart_steam: bool = True,
    steamgriddb_api_key: str = "",
    overwrite_artwork: bool = False,
    user_id: Optional[str] = None,
    log: Callable[[str], None] = print,
) -> Dict[str, object]:
    if not selected_entries:
        log("No hay mesas seleccionadas.")
        return {"ok": False, "error": "No hay mesas seleccionadas."}

    paths = get_steam_paths(user_id)
    cc_paths = get_neptune_configset_paths(paths["controller_config_dir"])

    needs_steam_write = add_to_steam_and_collection or configure_controls or configure_artwork
    steam_was_running = is_steam_running()
    saved_steam_cmd = get_running_steam_cmdline() if steam_was_running else None
    if steam_was_running and needs_steam_write:
        if auto_restart_steam:
            if not shutdown_steam(log):
                return {
                    "ok": False,
                    "error": "No se pudo cerrar Steam. Ciérralo manualmente y vuelve a intentarlo.",
                }
        else:
            log("Aviso: Steam está abierto; los cambios podrían requerir reiniciar Steam para aplicarse.")

    backup_dir = create_backups(paths, cc_paths, log)

    # 1. Load shortcuts.vdf and resolve AppIDs / display names
    root_items, sc_entries = load_shortcuts(paths["shortcuts"])
    existing_indices = [int(k) for _, k, _ in sc_entries if k.isdigit()]
    next_idx = (max(existing_indices) + 1) if existing_indices else 0

    existing_by_vpx: Dict[Path, Tuple[str, List[Tuple[int, str, object]]]] = {}
    for _, sc_idx, sc_fields in sc_entries:
        assert isinstance(sc_fields, list)
        d = vdf_list_to_dict(sc_fields)
        if "vpinball" not in str(d.get("exe", "")).lower():
            continue
        vpx = extract_vpx_from_launch_options(str(d.get("launchoptions", "")))
        if vpx:
            try:
                existing_by_vpx[vpx.resolve()] = (sc_idx, sc_fields)
            except OSError:
                existing_by_vpx[vpx] = (sc_idx, sc_fields)

    added_shortcuts = 0
    shortcuts_dirty = False
    art_files_written = 0
    target_appids: List[int] = []
    target_controller_keys: List[str] = []

    for entry in selected_entries:
        try:
            resolved = entry.vpx_path.resolve()
        except OSError:
            resolved = entry.vpx_path

        name = entry.display_name.strip() or entry.suggested_name
        sc_fields_ref: Optional[List[Tuple[int, str, object]]] = None

        if resolved in existing_by_vpx:
            _, sc_fields_ref = existing_by_vpx[resolved]
            d = vdf_list_to_dict(sc_fields_ref)
            appid_s32 = int(d.get("appid", 0))
            appid_u32 = appid_s32 & 0xFFFFFFFF
            actual_name = str(d.get("appname", name))
            if add_to_steam_and_collection:
                log(f"Acceso directo ya existente: {actual_name} ({appid_u32})")
        else:
            actual_name = name
            appid_u32, appid_s32 = compute_shortcut_appid(quoted_vpinball_exe(), actual_name)

        # Fetch/generate Steam artwork (poster, cover, hero, logo, icon)
        if configure_artwork:
            log(f"Verificando imágenes de Steam para '{actual_name}' (AppID {appid_u32})...")
            _, n_written = art.fetch_and_install_artwork(
                actual_name,
                entry.vpx_path if entry.vpx_path.is_file() else None,
                appid_u32,
                paths["grid_dir"],
                steamgriddb_api_key=steamgriddb_api_key,
                overwrite=overwrite_artwork,
                log=log,
            )
            art_files_written += n_written

        icon_path = detect_table_icon(entry.vpx_path, appid_u32, paths["grid_dir"])

        if sc_fields_ref is not None:
            # Update icon on existing shortcut if we now have a proper grid icon
            if icon_path and set_shortcut_field(sc_fields_ref, "icon", 0x01, icon_path):
                shortcuts_dirty = True
                log(f"Icono actualizado en Steam para '{actual_name}'.")
        elif add_to_steam_and_collection:
            sc_fields_ref = make_shortcut_entry(appid_s32, actual_name, entry.vpx_path, icon_path)
            sc_entries.append((0x00, str(next_idx), sc_fields_ref))
            next_idx += 1
            added_shortcuts += 1
            shortcuts_dirty = True
            log(f"Añadido acceso directo en Steam: {actual_name} (AppID {appid_u32})")

        target_appids.append(appid_u32)
        target_controller_keys.append(sanitize_controller_key(actual_name))

    if shortcuts_dirty:
        atomic_write_bytes(paths["shortcuts"], dump_binary_vdf(root_items))
        log(f"shortcuts.vdf guardado (+{added_shortcuts} nuevas).")

    if add_to_steam_and_collection and target_appids:
        ensure_pinball_collection_and_add(paths, target_appids, log)

    # 2. Vertical controls (R4/R5 flippers)
    if configure_controls:
        if not ensure_controller_template_installed(log):
            log(f"Aviso: falta la plantilla {CONTROLLER_TEMPLATE_PATH}.")
        else:
            for cc_path in cc_paths:
                n = upsert_configset_templates(
                    cc_path, target_controller_keys, CONTROLLER_TEMPLATE_NAME
                )
                log(f"Controles verticales R4/R5 en {cc_path.name}: {n} actualizadas.")

    # 3. Vertical rotation & per-table .ini
    if configure_rotation:
        ensure_global_vpinball_vertical(log)
        ini_touched = 0
        for entry in selected_entries:
            if not entry.vpx_path.is_file():
                log(f"Aviso: no se encontró el archivo {entry.vpx_path}; se omite .ini.")
                continue
            if configure_table_ini(entry.vpx_path, log):
                ini_touched += 1
        log(f"Rotación vertical / .ini verificada en {len(selected_entries)} mesas ({ini_touched} creados/ajustados).")

    if steam_was_running and auto_restart_steam and needs_steam_write:
        start_steam(log, cmdline=saved_steam_cmd)

    log("¡Listo! Todas las mesas seleccionadas quedaron configuradas.")
    return {
        "ok": True,
        "added_shortcuts": added_shortcuts,
        "art_files_written": art_files_written,
        "processed": len(selected_entries),
        "backup_dir": str(backup_dir),
    }


def _cli() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Pinball Manager CLI (VPinballX + Steam)")
    parser.add_argument("--dir", type=Path, default=DEFAULT_TABLES_DIR, help="Carpeta de mesas .vpx")
    parser.add_argument("--scan", action="store_true", help="Listar mesas detectadas")
    parser.add_argument("--apply-new", action="store_true", help="Añadir y configurar solo mesas nuevas")
    parser.add_argument("--fix-all", action="store_true", help="Verificar/reparar todas las mesas")
    parser.add_argument("--sgdb-key", type=str, default="", help="API Key opcional de SteamGridDB")
    parser.add_argument("--overwrite-art", action="store_true", help="Reemplazar imágenes existentes")
    parser.add_argument("--no-artwork", action="store_true", help="No descargar imágenes de Steam")
    parser.add_argument("--no-steam-restart", action="store_true", help="No cerrar/reabrir Steam")
    args = parser.parse_args()

    entries = scan_tables(args.dir)
    if args.scan or (not args.apply_new and not args.fix_all):
        for e in entries:
            art_str = f"Art:{e.artwork.present_count}/4" if not e.artwork_ok else "Art:OK"
            flags = [
                "Steam:OK" if e.in_steam else "Steam:NO",
                "Col:OK" if e.in_collection else "Col:NO",
                "R4/R5:OK" if e.controls_ok else "R4/R5:NO",
                "Rot:OK" if e.rotation_ok else "Rot:NO",
                art_str,
            ]
            print(f"[{e.status:10}] {e.display_name} | {e.vpx_path.name} | {' '.join(flags)}")
        return

    chosen = [e for e in entries if e.status == "new"] if args.apply_new else entries
    apply_tables(
        chosen,
        configure_artwork=not args.no_artwork,
        steamgriddb_api_key=args.sgdb_key,
        overwrite_artwork=args.overwrite_art,
        auto_restart_steam=not args.no_steam_restart,
    )


if __name__ == "__main__":
    _cli()
