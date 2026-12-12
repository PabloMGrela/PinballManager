#!/usr/bin/env python3
"""Steam artwork inspector, multi-source fetcher, and image composer for Pinball Manager."""

from __future__ import annotations

import base64
import dataclasses
import difflib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402


USER_AGENT = "PinballManager/1.2 (SteamDeck VPinballX; +https://github.com/vpinball/vpinball)"
HTTP_TIMEOUT = 15

# Steam grid slot specifications:
#   slot -> (filename_suffix, (width, height), Spanish label)
SLOT_SPECS: Dict[str, Tuple[str, Tuple[int, int], str]] = {
    "poster": ("p", (600, 900), "Póster vertical (600×900)"),
    "cover": ("", (920, 430), "Portada horizontal (920×430)"),
    "hero": ("_hero", (1920, 620), "Banner / Hero (1920×620)"),
    "logo": ("_logo", (1000, 400), "Logo transparente"),
    "icon": ("_icon", (256, 256), "Icono (256×256)"),
}

ESSENTIAL_SLOTS = ("poster", "cover", "hero", "icon")
ALL_SLOTS = ("poster", "cover", "hero", "logo", "icon")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")


@dataclasses.dataclass
class TableArtworkStatus:
    poster_path: Optional[Path] = None
    cover_path: Optional[Path] = None
    hero_path: Optional[Path] = None
    logo_path: Optional[Path] = None
    icon_path: Optional[Path] = None

    def get_slot(self, slot: str) -> Optional[Path]:
        return getattr(self, f"{slot}_path", None)

    @property
    def has_poster(self) -> bool:
        return self.poster_path is not None

    @property
    def has_cover(self) -> bool:
        return self.cover_path is not None

    @property
    def has_hero(self) -> bool:
        return self.hero_path is not None

    @property
    def has_logo(self) -> bool:
        return self.logo_path is not None

    @property
    def has_icon(self) -> bool:
        return self.icon_path is not None

    @property
    def missing_essential(self) -> List[str]:
        return [s for s in ESSENTIAL_SLOTS if self.get_slot(s) is None]

    @property
    def has_essential(self) -> bool:
        return len(self.missing_essential) == 0

    @property
    def present_count(self) -> int:
        return sum(1 for s in ESSENTIAL_SLOTS if self.get_slot(s) is not None)


def slot_dest_path(grid_dir: Path, appid_u32: int, slot: str) -> Path:
    suffix = SLOT_SPECS[slot][0]
    return grid_dir / f"{appid_u32}{suffix}.png"


def inspect_table_artwork(grid_dir: Path, appid_u32: int) -> TableArtworkStatus:
    """Check which Steam artwork files exist in `grid_dir` for `appid_u32`."""
    found: Dict[str, Optional[Path]] = {}
    for slot, (suffix, _, _) in SLOT_SPECS.items():
        match: Optional[Path] = None
        for ext in IMAGE_EXTS:
            cand = grid_dir / f"{appid_u32}{suffix}{ext}"
            if cand.is_file() and cand.stat().st_size > 0:
                match = cand
                break
        found[f"{slot}_path"] = match
    return TableArtworkStatus(**found)


def _remove_stale_slot_files(grid_dir: Path, appid_u32: int, slot: str, keep: Path) -> None:
    suffix = SLOT_SPECS[slot][0]
    for ext in IMAGE_EXTS:
        cand = grid_dir / f"{appid_u32}{suffix}{ext}"
        if cand != keep and cand.is_file():
            try:
                cand.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Headless GdkPixbuf image loader & composer (zero external pip deps)
# ---------------------------------------------------------------------------

def load_pixbuf_from_bytes(data: bytes) -> GdkPixbuf.Pixbuf:
    loader = GdkPixbuf.PixbufLoader()
    try:
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
    except GLib.Error as exc:
        raise ValueError(f"No se pudo decodificar la imagen: {exc}") from exc
    if pb is None:
        raise ValueError("Datos de imagen vacíos o inválidos.")
    return pb


def load_pixbuf_from_file(path: Path) -> GdkPixbuf.Pixbuf:
    try:
        pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
    except GLib.Error as exc:
        raise ValueError(f"No se pudo abrir la imagen {path.name}: {exc}") from exc
    if pb is None:
        raise ValueError(f"Imagen vacía: {path}")
    return pb


def _ensure_rgba(pb: GdkPixbuf.Pixbuf) -> GdkPixbuf.Pixbuf:
    if pb.get_has_alpha():
        return pb
    return pb.add_alpha(False, 0, 0, 0)


def _cover_crop(pb: GdkPixbuf.Pixbuf, target_w: int, target_h: int) -> GdkPixbuf.Pixbuf:
    """Scale preserving aspect ratio to completely fill (target_w, target_h), center-cropped."""
    src_w, src_h = pb.get_width(), pb.get_height()
    scale = max(target_w / src_w, target_h / src_h)
    scaled_w = max(target_w, int(round(src_w * scale)))
    scaled_h = max(target_h, int(round(src_h * scale)))
    scaled = pb.scale_simple(scaled_w, scaled_h, GdkPixbuf.InterpType.HYPER)
    if scaled is None:
        raise RuntimeError("Error escalando imagen.")
    ox = max(0, (scaled_w - target_w) // 2)
    oy = max(0, (scaled_h - target_h) // 2)
    return scaled.new_subpixbuf(ox, oy, target_w, target_h).copy()


def _compose_with_blurred_backdrop(
    pb: GdkPixbuf.Pixbuf, target_w: int, target_h: int
) -> GdkPixbuf.Pixbuf:
    """Compose image centered on a darkened, softly blurred backdrop of itself."""
    rgba = _ensure_rgba(pb)

    # 1. Create smooth blurred backdrop by downscaling then upscaling
    small_w = max(24, target_w // 24)
    small_h = max(24, target_h // 24)
    bg_crop = _cover_crop(rgba, target_w, target_h)
    tiny = bg_crop.scale_simple(small_w, small_h, GdkPixbuf.InterpType.BILINEAR)
    blurred = tiny.scale_simple(target_w, target_h, GdkPixbuf.InterpType.HYPER)

    canvas = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, target_w, target_h)
    canvas.fill(0x0D1117FF)
    blurred.composite(
        canvas,
        0,
        0,
        target_w,
        target_h,
        0.0,
        0.0,
        1.0,
        1.0,
        GdkPixbuf.InterpType.BILINEAR,
        145,  # darken backdrop so foreground pops
    )

    # 2. Fit foreground cleanly with small breathing margin
    src_w, src_h = rgba.get_width(), rgba.get_height()
    pad_x = int(target_w * 0.04)
    pad_y = int(target_h * 0.04)
    avail_w = max(1, target_w - 2 * pad_x)
    avail_h = max(1, target_h - 2 * pad_y)
    scale = min(avail_w / src_w, avail_h / src_h)
    fg_w = max(1, int(round(src_w * scale)))
    fg_h = max(1, int(round(src_h * scale)))
    fg = rgba.scale_simple(fg_w, fg_h, GdkPixbuf.InterpType.HYPER)

    dx = (target_w - fg_w) // 2
    dy = (target_h - fg_h) // 2

    # Subtle dark backing rectangle behind foreground for crisp edges
    shadow = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, fg_w, fg_h)
    shadow.fill(0x00000090)
    shadow_dx = min(target_w - fg_w, dx + 4)
    shadow_dy = min(target_h - fg_h, dy + 4)
    shadow.composite(
        canvas,
        shadow_dx,
        shadow_dy,
        fg_w,
        fg_h,
        float(shadow_dx),
        float(shadow_dy),
        1.0,
        1.0,
        GdkPixbuf.InterpType.NEAREST,
        180,
    )

    fg.composite(
        canvas,
        dx,
        dy,
        fg_w,
        fg_h,
        float(dx),
        float(dy),
        1.0,
        1.0,
        GdkPixbuf.InterpType.BILINEAR,
        255,
    )
    return canvas


def format_pixbuf_for_slot(pb: GdkPixbuf.Pixbuf, slot: str) -> GdkPixbuf.Pixbuf:
    """Format a source pixbuf to exact Steam dimensions for `slot`."""
    target_w, target_h = SLOT_SPECS[slot][1]
    src_w, src_h = pb.get_width(), pb.get_height()

    if slot == "logo":
        rgba = _ensure_rgba(pb)
        scale = min(1.0, target_w / src_w, target_h / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        if new_w == src_w and new_h == src_h:
            return rgba
        return rgba.scale_simple(new_w, new_h, GdkPixbuf.InterpType.HYPER)

    if slot == "icon":
        return _cover_crop(_ensure_rgba(pb), target_w, target_h)

    src_ratio = src_w / max(1, src_h)
    tgt_ratio = target_w / max(1, target_h)
    ratio_diff = max(src_ratio / tgt_ratio, tgt_ratio / src_ratio)

    # If aspect ratio is reasonably close (e.g., native poster/cover/hero), center-crop fill.
    # If aspect ratio differs strongly (e.g., vertical flyer -> wide hero), use blurred backdrop.
    if ratio_diff <= 1.55:
        return _cover_crop(_ensure_rgba(pb), target_w, target_h)
    return _compose_with_blurred_backdrop(pb, target_w, target_h)


def save_pixbuf_to_slot(
    pb: GdkPixbuf.Pixbuf,
    grid_dir: Path,
    appid_u32: int,
    slot: str,
) -> Path:
    """Format and atomically write a pixbuf into Steam's grid folder for `slot`."""
    grid_dir.mkdir(parents=True, exist_ok=True)
    formatted = format_pixbuf_for_slot(pb, slot)
    dest = slot_dest_path(grid_dir, appid_u32, slot)
    tmp = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
    formatted.savev(str(tmp), "png", [], [])
    os.replace(tmp, dest)
    _remove_stale_slot_files(grid_dir, appid_u32, slot, dest)
    return dest


def install_image_file_for_slot(
    src_path: Path,
    grid_dir: Path,
    appid_u32: int,
    slot: str,
) -> Path:
    pb = load_pixbuf_from_file(src_path)
    return save_pixbuf_to_slot(pb, grid_dir, appid_u32, slot)


def install_single_image_for_all_slots(
    src_path: Path,
    grid_dir: Path,
    appid_u32: int,
    slots: Tuple[str, ...] = ESSENTIAL_SLOTS,
) -> Dict[str, Path]:
    pb = load_pixbuf_from_file(src_path)
    out: Dict[str, Path] = {}
    for slot in slots:
        out[slot] = save_pixbuf_to_slot(pb, grid_dir, appid_u32, slot)
    return out


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def _http_get_bytes(url: str, headers: Optional[Dict[str, str]] = None) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return resp.read()


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None) -> object:
    raw = _http_get_bytes(url, headers=headers)
    return json.loads(raw.decode("utf-8", errors="replace"))


def _clean_search_name(appname: str) -> str:
    s = re.sub(r"\s*[\(\[][^\)\]]*[\)\]]", "", appname)
    s = re.sub(r"[:\-–—_]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or appname.strip()


def _name_similarity(a: str, b: str) -> float:
    na = re.sub(r"[^a-z0-9 ]", "", a.lower()).strip()
    nb = re.sub(r"[^a-z0-9 ]", "", b.lower()).strip()
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.85
    return difflib.SequenceMatcher(None, na, nb).ratio()


# ---------------------------------------------------------------------------
# Source 1: SteamGridDB API v2 (optional free API key)
# ---------------------------------------------------------------------------

def _fetch_from_steamgriddb(
    appname: str,
    needed_slots: List[str],
    api_key: str,
    log: Callable[[str], None],
) -> Dict[str, GdkPixbuf.Pixbuf]:
    if not api_key.strip():
        return {}
    headers = {"Authorization": f"Bearer {api_key.strip()}"}
    clean = _clean_search_name(appname)
    queries = [f"{clean} Pinball", clean] if "pinball" not in clean.lower() else [clean]

    best_game: Optional[Tuple[float, int, str]] = None
    for q in queries:
        try:
            url = f"https://www.steamgriddb.com/api/v2/search/autocomplete/{urllib.parse.quote(q)}"
            res = _http_get_json(url, headers=headers)
            if not isinstance(res, dict) or not res.get("success"):
                continue
            for item in res.get("data", []):
                gid = int(item.get("id", 0))
                gname = str(item.get("name", ""))
                if not gid:
                    continue
                sim = max(_name_similarity(clean, gname), _name_similarity(f"{clean} pinball", gname))
                if "pinball" in gname.lower():
                    sim += 0.12
                if best_game is None or sim > best_game[0]:
                    best_game = (sim, gid, gname)
        except Exception as exc:
            log(f"SteamGridDB búsqueda '{q}': {exc}")

    if best_game is None or best_game[0] < 0.45:
        return {}

    _, game_id, game_name = best_game
    log(f"SteamGridDB: coincidencia '{game_name}' (ID {game_id}).")

    endpoints = {
        "poster": f"https://www.steamgriddb.com/api/v2/grids/game/{game_id}?dimensions=600x900&types=static",
        "cover": f"https://www.steamgriddb.com/api/v2/grids/game/{game_id}?dimensions=920x430,460x215&types=static",
        "hero": f"https://www.steamgriddb.com/api/v2/heroes/game/{game_id}?types=static",
        "logo": f"https://www.steamgriddb.com/api/v2/logos/game/{game_id}?types=static",
        "icon": f"https://www.steamgriddb.com/api/v2/icons/game/{game_id}?types=static",
    }

    fetched: Dict[str, GdkPixbuf.Pixbuf] = {}
    for slot in needed_slots:
        ep = endpoints.get(slot)
        if not ep:
            continue
        try:
            res = _http_get_json(ep, headers=headers)
            if not isinstance(res, dict) or not res.get("success"):
                continue
            items = [x for x in res.get("data", []) if not x.get("nsfw") and not x.get("epilepsy")]
            if not items:
                items = list(res.get("data", []))
            if not items:
                continue
            # Prefer highest score / non-humor
            items.sort(key=lambda x: (not bool(x.get("humor")), int(x.get("score", 0))), reverse=True)
            img_url = str(items[0].get("url", ""))
            if not img_url:
                continue
            raw = _http_get_bytes(img_url)
            fetched[slot] = load_pixbuf_from_bytes(raw)
        except Exception as exc:
            log(f"SteamGridDB ({slot}): {exc}")

    return fetched


# ---------------------------------------------------------------------------
# Source 2: Local table media & .directB2S backglass image
# ---------------------------------------------------------------------------

def _extract_directb2s_image(table_dir: Path) -> Optional[GdkPixbuf.Pixbuf]:
    """Extract embedded BackglassImage base64 payload from a .directB2S file if present."""
    for b2s in sorted(table_dir.glob("*.directB2S")) + sorted(table_dir.glob("*.directb2s")):
        try:
            # Read in chunks/text; BackglassImage is inside <Images><BackglassImage Value="..."/>
            text = b2s.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'<BackglassImage[^>]+Value="([^"]+)"', text)
            if m and len(m.group(1)) > 200:
                raw = base64.b64decode(m.group(1))
                return load_pixbuf_from_bytes(raw)
        except Exception:
            continue
    return None


def _find_local_table_images(
    vpx_path: Path,
    needed_slots: List[str],
    log: Callable[[str], None],
) -> Dict[str, GdkPixbuf.Pixbuf]:
    table_dir = vpx_path.parent
    candidates: List[Path] = []
    for sub in (table_dir / "media", table_dir):
        if sub.is_dir():
            for p in sorted(sub.iterdir()):
                if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                    candidates.append(p)

    found: Dict[str, GdkPixbuf.Pixbuf] = {}
    slot_keywords = {
        "poster": ("poster", "flyer", "portrait", "boxart", "vertical", "cover"),
        "cover": ("cover", "capsule", "header", "backglass", "banner", "hero"),
        "hero": ("hero", "banner", "backglass", "marquee", "bg"),
        "logo": ("logo", "wheel", "title"),
        "icon": ("icon", "wheel", "logo"),
    }

    for slot in needed_slots:
        kws = slot_keywords.get(slot, ())
        for kw in kws:
            for cand in candidates:
                if kw in cand.stem.lower():
                    try:
                        found[slot] = load_pixbuf_from_file(cand)
                        break
                    except Exception:
                        continue
            if slot in found:
                break

    # Check .directB2S embedded backglass if cover/hero still missing
    if any(s in needed_slots and s not in found for s in ("cover", "hero", "poster")):
        b2s_pb = _extract_directb2s_image(table_dir)
        if b2s_pb is not None:
            log(f"Extraída imagen de backglass desde .directB2S para {vpx_path.stem}.")
            for s in ("hero", "cover", "poster"):
                if s in needed_slots and s not in found:
                    found[s] = b2s_pb

    # Last local fallback: any image inside media/
    if not found and candidates:
        for cand in candidates:
            if "playfield" in cand.stem.lower() and len(candidates) > 1:
                continue
            try:
                pb = load_pixbuf_from_file(cand)
                found["poster"] = pb
                break
            except Exception:
                continue

    return found


# ---------------------------------------------------------------------------
# Source 3: Steam Store public search + Steam CDN (no API key needed)
# ---------------------------------------------------------------------------

def _fetch_from_steam_store(
    appname: str,
    needed_slots: List[str],
    log: Callable[[str], None],
) -> Dict[str, GdkPixbuf.Pixbuf]:
    clean = _clean_search_name(appname)
    queries = [f"{clean} Pinball", clean] if "pinball" not in clean.lower() else [clean]

    best: Optional[Tuple[float, int, str]] = None
    for q in queries:
        try:
            url = (
                "https://store.steampowered.com/api/storesearch/"
                f"?term={urllib.parse.quote(q)}&l=english&cc=US"
            )
            res = _http_get_json(url)
            if not isinstance(res, dict):
                continue
            for item in res.get("items", []):
                sid = int(item.get("id", 0))
                sname = str(item.get("name", ""))
                if not sid:
                    continue
                sim = max(_name_similarity(clean, sname), _name_similarity(f"{clean} pinball", sname))
                if "pinball" in sname.lower():
                    sim += 0.12
                if best is None or sim > best[0]:
                    best = (sim, sid, sname)
        except Exception:
            continue

    if best is None or best[0] < 0.62:
        return {}

    _, steam_id, steam_name = best
    log(f"Steam Store: coincidencia '{steam_name}' (AppID {steam_id}).")

    cdn_base = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_id}"
    slot_urls = {
        "poster": [f"{cdn_base}/library_600x900_2x.jpg", f"{cdn_base}/library_600x900.jpg"],
        "cover": [f"{cdn_base}/header.jpg"],
        "hero": [f"{cdn_base}/library_hero.jpg", f"{cdn_base}/page_bg_generated_v6b.jpg"],
        "logo": [f"{cdn_base}/logo.png"],
    }

    fetched: Dict[str, GdkPixbuf.Pixbuf] = {}
    for slot in needed_slots:
        for u in slot_urls.get(slot, []):
            try:
                raw = _http_get_bytes(u)
                pb = load_pixbuf_from_bytes(raw)
                if pb.get_width() >= 100 and pb.get_height() >= 80:
                    fetched[slot] = pb
                    break
            except Exception:
                continue
    return fetched


# ---------------------------------------------------------------------------
# Source 4: Wikipedia / Wikimedia Commons public API (no API key needed)
# ---------------------------------------------------------------------------

def _fetch_from_wikipedia(
    appname: str,
    log: Callable[[str], None],
) -> Optional[GdkPixbuf.Pixbuf]:
    clean = _clean_search_name(appname)
    queries = [f"{clean} pinball", clean] if "pinball" not in clean.lower() else [clean]

    for q in queries:
        try:
            url = (
                "https://en.wikipedia.org/w/api.php?"
                + urllib.parse.urlencode(
                    {
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": q,
                        "gsrlimit": "4",
                        "prop": "pageimages",
                        "piprop": "original|thumbnail",
                        "pithumbsize": "900",
                        "format": "json",
                    }
                )
            )
            res = _http_get_json(url)
            if not isinstance(res, dict):
                continue
            pages = list((res.get("query") or {}).get("pages", {}).values())
            pages.sort(key=lambda p: int(p.get("index", 99)))
            for page in pages:
                title = str(page.get("title", ""))
                sim = max(
                    _name_similarity(clean, title),
                    _name_similarity(f"{clean} pinball", title),
                )
                if sim < 0.45:
                    continue
                img_info = page.get("original") or page.get("thumbnail")
                if not isinstance(img_info, dict):
                    continue
                img_url = str(img_info.get("source", ""))
                if not img_url or img_url.lower().endswith(".svg"):
                    continue
                raw = _http_get_bytes(img_url)
                pb = load_pixbuf_from_bytes(raw)
                if pb.get_width() >= 200 and pb.get_height() >= 200:
                    log(f"Wikipedia: imagen encontrada en '{title}' ({pb.get_width()}×{pb.get_height()}).")
                    return pb
        except Exception as exc:
            log(f"Wikipedia búsqueda '{q}': {exc}")
    return None


# ---------------------------------------------------------------------------
# High-level fetch & install orchestrator
# ---------------------------------------------------------------------------

def fetch_and_install_artwork(
    appname: str,
    vpx_path: Optional[Path],
    appid_u32: int,
    grid_dir: Path,
    *,
    steamgriddb_api_key: str = "",
    overwrite: bool = False,
    log: Callable[[str], None] = print,
) -> Tuple[TableArtworkStatus, int]:
    """Fetch and install Steam artwork (poster, cover, hero, logo, icon).

    Returns (updated_status, num_slots_written).
    """
    current = inspect_table_artwork(grid_dir, appid_u32)
    if overwrite:
        needed = list(ALL_SLOTS)
    else:
        needed = [s for s in ALL_SLOTS if current.get_slot(s) is None]
        # Don't hit network solely for optional logo if all 4 essential slots exist
        if set(needed) == {"logo"}:
            return current, 0

    if not needed:
        return current, 0

    api_key = steamgriddb_api_key.strip() or os.environ.get("STEAMGRIDDB_API_KEY", "").strip()
    collected: Dict[str, GdkPixbuf.Pixbuf] = {}

    # 1. SteamGridDB (best native multi-slot artwork when API key is configured)
    if api_key:
        sgdb = _fetch_from_steamgriddb(appname, needed, api_key, log)
        collected.update(sgdb)

    # 2. Local table media / .directB2S backglass
    still_needed = [s for s in needed if s not in collected]
    if still_needed and vpx_path is not None:
        local_imgs = _find_local_table_images(vpx_path, still_needed, log)
        for k, v in local_imgs.items():
            collected.setdefault(k, v)

    # 3. Steam Store public CDN (no API key needed)
    still_needed = [s for s in needed if s not in collected]
    if any(s in still_needed for s in ESSENTIAL_SLOTS):
        steam_imgs = _fetch_from_steam_store(appname, still_needed, log)
        for k, v in steam_imgs.items():
            collected.setdefault(k, v)

    # 4. Wikipedia / Wikimedia public API (great for classic pinball flyers, no API key needed)
    still_needed = [s for s in needed if s not in collected]
    if any(s in still_needed for s in ("poster", "cover", "hero")):
        wiki_pb = _fetch_from_wikipedia(appname, log)
        if wiki_pb is not None:
            for s in ("poster", "cover", "hero", "icon"):
                if s in still_needed and s not in collected:
                    collected[s] = wiki_pb

    # 5. Synthesize any remaining essential slots from whatever best image we have
    #    (including already-existing poster/cover/hero on disk if doing a partial fill!)
    fallback_pb: Optional[GdkPixbuf.Pixbuf] = (
        collected.get("poster")
        or collected.get("cover")
        or collected.get("hero")
        or collected.get("icon")
    )
    if fallback_pb is None:
        for existing_slot in ("poster", "cover", "hero"):
            p = current.get_slot(existing_slot)
            if p is not None:
                try:
                    fallback_pb = load_pixbuf_from_file(p)
                    break
                except Exception:
                    continue

    wide_pb: Optional[GdkPixbuf.Pixbuf] = (
        collected.get("hero") or collected.get("cover") or fallback_pb
    )
    tall_pb: Optional[GdkPixbuf.Pixbuf] = (
        collected.get("poster") or fallback_pb
    )

    if fallback_pb is not None:
        if "poster" in needed and "poster" not in collected and tall_pb is not None:
            collected["poster"] = tall_pb
        if "cover" in needed and "cover" not in collected and wide_pb is not None:
            collected["cover"] = wide_pb
        if "hero" in needed and "hero" not in collected and wide_pb is not None:
            collected["hero"] = wide_pb
        if "icon" in needed and "icon" not in collected:
            collected["icon"] = collected.get("logo") or tall_pb or fallback_pb

    written = 0
    for slot in needed:
        pb = collected.get(slot)
        if pb is None:
            continue
        try:
            dest = save_pixbuf_to_slot(pb, grid_dir, appid_u32, slot)
            written += 1
            log(f"  Imagen guardada [{slot}]: {dest.name}")
        except Exception as exc:
            log(f"  Error guardando imagen [{slot}] para {appname}: {exc}")

    if written == 0:
        log(
            f"Aviso: no se encontraron imágenes automáticas para '{appname}'. "
            "Puedes asignarlas manualmente con el botón 'Imágenes...' o añadir una API key de SteamGridDB."
        )

    return inspect_table_artwork(grid_dir, appid_u32), written
