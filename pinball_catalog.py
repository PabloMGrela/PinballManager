#!/usr/bin/env python3
"""VPSdb catalog fetcher, local cache, and VPX-valid search/filter engine."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple


USER_AGENT = "PinballManager/1.3 (SteamDeck VPinballX)"
HTTP_TIMEOUT = 45

VPSDB_URL = "https://virtualpinballspreadsheet.github.io/vps-db/db/vpsdb.json"
VPSDB_LAST_UPDATED_URLS = (
    "https://virtualpinballspreadsheet.github.io/vps-db/db/lastUpdated.json",
    "https://virtualpinballspreadsheet.github.io/vps-db/lastUpdated.json",
)

CACHE_DIR = Path(__file__).resolve().parent / "cache"
VPSDB_CACHE_FILE = CACHE_DIR / "vpsdb.json"
VPSDB_META_FILE = CACHE_DIR / "vpsdb_meta.json"

DIRECT_FILE_EXTS = (".vpx", ".zip", ".7z", ".rar", ".directb2s")


@dataclasses.dataclass
class CatalogLink:
    url: str
    site: str
    is_direct: bool
    broken: bool = False
    label: str = ""  # for ROM links: PinMAME ROM name (VPSdb "version", e.g. "ij_l7")


@dataclasses.dataclass
class CatalogRelease:
    vps_game_id: str
    vps_file_id: str
    game_name: str
    manufacturer: str
    year: str
    game_type: str
    themes: List[str]
    table_format: str
    version: str
    authors: List[str]
    features: List[str]
    comment: str
    img_url: str
    updated_at: int
    links: List[CatalogLink]
    rom_links: List[CatalogLink]
    b2s_links: List[CatalogLink]
    pup_links: List[CatalogLink]

    @property
    def is_vpx(self) -> bool:
        return self.table_format.upper() == "VPX"

    @property
    def is_vpw(self) -> bool:
        hay = " ".join(self.authors + self.features + [self.comment]).lower()
        return ("vpw" in hay) or ("vpin workshop" in hay) or ("vpinworkshop" in hay)

    @property
    def rom_hint(self) -> str:
        """Before downloading: 'yes' (VPSdb lists ROMs), 'maybe' (solid-state, no ROM listed), 'no'.

        The exact answer comes after download, from the table script (pinball_rom.py)."""
        if self.rom_links:
            return "yes"
        if self.game_type.upper() == "SS":
            return "maybe"
        return "no"

    @property
    def needs_rom(self) -> bool:
        return self.rom_hint == "yes"

    @property
    def rom_names(self) -> List[str]:
        out: List[str] = []
        for l in self.valid_rom_links:
            if l.label and l.label not in out:
                out.append(l.label)
        return out

    @property
    def needs_pup(self) -> bool:
        if self.pup_links:
            return True
        hay = " ".join(self.features + [self.comment]).lower()
        return bool(re.search(r"\b(pup[\s\-]?pack|pinup|pupdmd)\b", hay))

    @property
    def has_direct_download(self) -> bool:
        return any(l.is_direct and not l.broken for l in self.links)

    @property
    def valid_links(self) -> List[CatalogLink]:
        return [l for l in self.links if not l.broken]

    @property
    def valid_rom_links(self) -> List[CatalogLink]:
        return [l for l in self.rom_links if not l.broken]

    @property
    def valid_b2s_links(self) -> List[CatalogLink]:
        return [l for l in self.b2s_links if not l.broken]

    @property
    def sites(self) -> List[str]:
        seen: List[str] = []
        for l in self.valid_links:
            if l.site not in seen:
                seen.append(l.site)
        return seen

    @property
    def primary_site(self) -> str:
        s = self.sites
        return s[0] if s else (self.links[0].site if self.links else "—")

    @property
    def authors_str(self) -> str:
        return ", ".join(self.authors[:4]) + ("…" if len(self.authors) > 4 else "")

    @property
    def requirements_badge(self) -> str:
        parts = [self.table_format.upper() or "?"]
        if self.is_vpw:
            parts.append("VPW")
        if self.has_direct_download:
            parts.append("Directa")
        hint = self.rom_hint
        if hint == "yes":
            parts.append("ROM")
        elif hint == "maybe":
            parts.append("ROM?")
        else:
            parts.append("Sin ROM")
        if self.needs_pup:
            parts.append("PuP")
        return " · ".join(parts)

    @property
    def search_blob(self) -> str:
        extra = ["vpw"] if self.is_vpw else []
        return " ".join(
            [
                self.game_name,
                self.manufacturer,
                self.year,
                " ".join(self.authors),
                " ".join(self.themes),
                " ".join(self.features),
                self.version,
                self.comment,
                *extra,
            ]
        ).lower()


# ---------------------------------------------------------------------------
# URL classification
# ---------------------------------------------------------------------------

def classify_url(url: str) -> Tuple[str, bool]:
    """Return (site_name, is_direct_downloadable) for a URL."""
    u = url.strip()
    parsed = urllib.parse.urlparse(u)
    host = (parsed.netloc or "").lower()
    path = (parsed.path or "").lower()

    if "vpuniverse.com" in host:
        return "VPUniverse", False
    if "vpforums.org" in host:
        return "VPForums", False
    if "pinballnirvana.com" in host:
        return "Pinball Nirvana", False
    if "vpinball.com" in host:
        return "VPinball", False
    if "github.com" in host or "raw.githubusercontent.com" in host:
        is_direct = (
            "raw.githubusercontent.com" in host
            or "/releases/download/" in path
            or any(path.endswith(ext) for ext in DIRECT_FILE_EXTS)
        )
        return "GitHub", is_direct
    if "archive.org" in host:
        is_direct = "/download/" in path and any(path.endswith(ext) for ext in DIRECT_FILE_EXTS)
        return "Internet Archive", is_direct
    if "mega.nz" in host or "mega.co.nz" in host:
        return "Mega", False
    if "drive.google.com" in host or "docs.google.com" in host:
        return "Google Drive", False
    if "dropbox.com" in host:
        is_direct = ("dl=1" in (parsed.query or "").lower()) and any(
            path.endswith(ext) for ext in DIRECT_FILE_EXTS
        )
        return "Dropbox", is_direct
    if "vpinworkshop" in host:
        is_direct = any(path.endswith(ext) for ext in DIRECT_FILE_EXTS)
        return "VPinWorkshop", is_direct

    is_direct = any(path.endswith(ext) for ext in DIRECT_FILE_EXTS)
    label = host.removeprefix("www.") or "Otra web"
    return label, is_direct


def _extract_links_from_obj(obj: object) -> List[CatalogLink]:
    if not isinstance(obj, dict):
        return []
    out: List[CatalogLink] = []
    seen: set[str] = set()

    def _add(raw_url: object, broken: bool = False) -> None:
        if not isinstance(raw_url, str):
            return
        u = raw_url.strip()
        if not u.startswith(("http://", "https://")):
            return
        if u in seen:
            return
        seen.add(u)
        site, is_direct = classify_url(u)
        out.append(CatalogLink(url=u, site=site, is_direct=is_direct, broken=broken))

    for field in ("urls", "links"):
        arr = obj.get(field)
        if isinstance(arr, list):
            for item in arr:
                if isinstance(item, str):
                    _add(item, False)
                elif isinstance(item, dict):
                    _add(item.get("url"), bool(item.get("broken", False)))
        elif isinstance(arr, str):
            _add(arr, False)

    if isinstance(obj.get("url"), str):
        _add(obj.get("url"), bool(obj.get("broken", False)))

    return out


def _as_str_list(val: object) -> List[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if isinstance(x, (str, int, float)) and str(x).strip()]
    if isinstance(val, str) and val.strip():
        return [val.strip()]
    return []


def _as_int_ts(val: object) -> int:
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str) and val.strip().isdigit():
        return int(val.strip())
    return 0


# ---------------------------------------------------------------------------
# VPSdb download, cache & parser
# ---------------------------------------------------------------------------

def _http_get(url: str, timeout: int = HTTP_TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _fetch_remote_last_updated() -> Optional[str]:
    for url in VPSDB_LAST_UPDATED_URLS:
        try:
            raw = _http_get(url, timeout=10).decode("utf-8", errors="replace").strip()
            if raw:
                return raw
        except Exception:
            continue
    return None


def get_cache_info() -> Dict[str, object]:
    info: Dict[str, object] = {
        "exists": VPSDB_CACHE_FILE.is_file(),
        "size_mb": 0.0,
        "fetched_at": 0,
        "remote_stamp": "",
    }
    if VPSDB_CACHE_FILE.is_file():
        st = VPSDB_CACHE_FILE.stat()
        info["size_mb"] = round(st.st_size / (1024 * 1024), 2)
        info["fetched_at"] = int(st.st_mtime)
    if VPSDB_META_FILE.is_file():
        try:
            meta = json.loads(VPSDB_META_FILE.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                info.update(meta)
        except Exception:
            pass
    return info


def update_catalog_cache(
    *,
    force: bool = False,
    log: Callable[[str], None] = print,
) -> Path:
    """Download or refresh local vpsdb.json cache if outdated (or forced)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    meta = get_cache_info()
    remote_stamp = _fetch_remote_last_updated()

    if (
        not force
        and VPSDB_CACHE_FILE.is_file()
        and VPSDB_CACHE_FILE.stat().st_size > 100_000
    ):
        age = time.time() - int(meta.get("fetched_at", 0) or 0)
        if remote_stamp and remote_stamp == str(meta.get("remote_stamp", "")):
            log("Catálogo VPSdb ya está al día (caché local).")
            return VPSDB_CACHE_FILE
        if remote_stamp is None and age < 86400:
            log("Usando caché local de VPSdb.")
            return VPSDB_CACHE_FILE

    log("Descargando catálogo VPSdb (VPUniverse, VPForums, Pinball Nirvana, GitHub)...")
    data = _http_get(VPSDB_URL, timeout=60)
    if len(data) < 10_000:
        raise RuntimeError("Respuesta inesperadamente pequeña al descargar VPSdb.")

    # Validate JSON before replacing cache
    json.loads(data.decode("utf-8"))

    tmp = VPSDB_CACHE_FILE.with_name(f".vpsdb.json.tmp.{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, VPSDB_CACHE_FILE)

    new_meta = {
        "fetched_at": int(time.time()),
        "remote_stamp": remote_stamp or "",
        "size_mb": round(len(data) / (1024 * 1024), 2),
    }
    VPSDB_META_FILE.write_text(json.dumps(new_meta, indent=2), encoding="utf-8")
    log(f"Catálogo VPSdb actualizado ({new_meta['size_mb']} MB).")
    return VPSDB_CACHE_FILE


def parse_vpsdb_json(raw_data: object) -> List[CatalogRelease]:
    """Parse vpsdb.json root (list of games or {'games': [...]}) into CatalogRelease list."""
    if isinstance(raw_data, dict):
        games = raw_data.get("games", [])
    elif isinstance(raw_data, list):
        games = raw_data
    else:
        return []

    releases: List[CatalogRelease] = []
    for g in games:
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id", "")).strip()
        gname = str(g.get("name", "")).strip()
        if not gname:
            continue
        manufacturer = str(g.get("manufacturer", "") or "").strip()
        year_raw = g.get("year")
        year = str(year_raw).strip() if year_raw not in (None, "") else ""
        game_type = str(g.get("type", "") or "").strip()
        themes = _as_str_list(g.get("theme"))
        game_img = str(g.get("imgUrl", "") or "").strip()

        # Collect parent game auxiliary links
        rom_links: List[CatalogLink] = []
        for rf in g.get("romFiles") or []:
            rname = str(rf.get("version", "") or "").strip() if isinstance(rf, dict) else ""
            for l in _extract_links_from_obj(rf):
                l.label = rname
                rom_links.append(l)

        b2s_links: List[CatalogLink] = []
        for bf in g.get("b2sFiles") or []:
            b2s_links.extend(_extract_links_from_obj(bf))

        pup_links: List[CatalogLink] = []
        for pf in g.get("pupPackFiles") or []:
            pup_links.extend(_extract_links_from_obj(pf))

        tfiles = g.get("tableFiles")
        if not isinstance(tfiles, list):
            continue

        for tf in tfiles:
            if not isinstance(tf, dict):
                continue
            links = _extract_links_from_obj(tf)
            if not links:
                continue
            fmt = str(tf.get("tableFormat", "") or "").strip()
            if not fmt:
                # Infer VPX if url/comment clearly indicates VPX
                joined = " ".join(l.url for l in links).lower()
                if ".vpx" in joined or "vpx" in str(tf.get("comment", "")).lower():
                    fmt = "VPX"
            ver = str(tf.get("version", "") or "").strip()
            authors = _as_str_list(tf.get("authors"))
            features = _as_str_list(tf.get("features"))
            comment = str(tf.get("comment", "") or "").strip()
            img_url = str(tf.get("imgUrl", "") or "").strip() or game_img
            updated_at = max(
                _as_int_ts(tf.get("updatedAt")),
                _as_int_ts(tf.get("createdAt")),
                _as_int_ts(g.get("updatedAt")),
            )

            releases.append(
                CatalogRelease(
                    vps_game_id=gid,
                    vps_file_id=str(tf.get("id", "")).strip(),
                    game_name=gname,
                    manufacturer=manufacturer,
                    year=year,
                    game_type=game_type,
                    themes=themes,
                    table_format=fmt,
                    version=ver,
                    authors=authors,
                    features=features,
                    comment=comment,
                    img_url=img_url,
                    updated_at=updated_at,
                    links=links,
                    rom_links=rom_links,
                    b2s_links=b2s_links,
                    pup_links=pup_links,
                )
            )

    return releases


def load_cached_catalog(cache_path: Path = VPSDB_CACHE_FILE) -> List[CatalogRelease]:
    if not cache_path.is_file():
        return []
    raw = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
    return parse_vpsdb_json(raw)


# ---------------------------------------------------------------------------
# Filtering & Search
# ---------------------------------------------------------------------------

SITE_FILTERS = (
    "Todas",
    "VPUniverse",
    "VPForums",
    "Pinball Nirvana",
    "GitHub",
    "Descarga directa",
    "Mega / Drive",
)


def search_releases(
    releases: List[CatalogRelease],
    *,
    query: str = "",
    only_vpx: bool = True,
    hide_broken: bool = True,
    site_filter: str = "Todas",
    only_vpw: bool = False,
    only_no_pup: bool = False,
    only_no_rom: bool = False,
    only_direct: bool = False,
    sort_by: str = "updated",
    limit: int = 300,
) -> Tuple[List[CatalogRelease], int]:
    """Filter and sort catalog releases. Returns (top_results, total_matching_count)."""
    tokens = [t for t in re.split(r"\s+", query.strip().lower()) if t]

    matched: List[CatalogRelease] = []
    for r in releases:
        if only_vpx and not r.is_vpx:
            continue
        if hide_broken and not r.valid_links:
            continue
        if only_vpw and not r.is_vpw:
            continue
        if only_no_pup and r.needs_pup:
            continue
        if only_no_rom and r.rom_hint != "no":
            continue
        if only_direct and not r.has_direct_download:
            continue

        if site_filter and site_filter != "Todas":
            if site_filter == "Descarga directa":
                if not r.has_direct_download:
                    continue
            elif site_filter == "Mega / Drive":
                if not any(s in ("Mega", "Google Drive", "Dropbox") for s in r.sites):
                    continue
            else:
                if site_filter not in r.sites:
                    continue

        if tokens:
            blob = r.search_blob
            if not all(tok in blob for tok in tokens):
                continue

        matched.append(r)

    if sort_by == "name":
        matched.sort(key=lambda r: (r.game_name.lower(), -r.updated_at))
    elif sort_by == "year":
        matched.sort(
            key=lambda r: (int(r.year) if r.year.isdigit() else 0, r.game_name.lower()),
            reverse=True,
        )
    elif sort_by == "vpw":
        matched.sort(key=lambda r: (not r.is_vpw, -r.updated_at, r.game_name.lower()))
    else:
        matched.sort(key=lambda r: (-r.updated_at, not r.is_vpw, r.game_name.lower()))

    total = len(matched)
    return matched[:limit], total


def find_rom_links(releases: List[CatalogRelease], rom_name: str) -> List[CatalogLink]:
    """All catalog links for a PinMAME ROM name (case-insensitive), from any game."""
    want = rom_name.lower()
    out: List[CatalogLink] = []
    seen: set = set()
    for r in releases:
        for l in r.valid_rom_links:
            if l.label.lower() == want and l.url not in seen:
                seen.add(l.url)
                out.append(l)
    return out
