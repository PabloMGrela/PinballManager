#!/usr/bin/env python3
"""Pinball Manager — GTK3 app for VPinballX tables, VPSdb search, importer & Steam Deck."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

import pinball_art as art  # noqa: E402
import pinball_catalog as catalog  # noqa: E402
import pinball_core as core  # noqa: E402
import pinball_importer as importer  # noqa: E402
import pinball_sites as sites  # noqa: E402
import pinball_rom as romdet  # noqa: E402


APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"

CSS = b"""
window, dialog {
    background-color: #171a21;
    color: #e6edf3;
}
.header-box {
    background-color: #1b2838;
    border-bottom: 1px solid #2a475e;
    padding: 10px 16px;
}
.app-title {
    font-size: 18px;
    font-weight: bold;
    color: #ffffff;
}
.app-subtitle {
    font-size: 12px;
    color: #8f98a0;
}
.steam-badge-on {
    background-color: #204a32;
    color: #a4d007;
    border: 1px solid #3c7a52;
    border-radius: 12px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: bold;
}
.steam-badge-off {
    background-color: #2c3440;
    color: #b8c2cc;
    border: 1px solid #414d5c;
    border-radius: 12px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: bold;
}
notebook header {
    background-color: #151c26;
    border-bottom: 1px solid #2a475e;
}
notebook tab {
    background-color: #1b2430;
    color: #9bb0c4;
    padding: 8px 18px;
    font-weight: 600;
    border: none;
}
notebook tab:checked {
    background-color: #2a475e;
    color: #ffffff;
}
.toolbar-box {
    background-color: #1e2631;
    border-bottom: 1px solid #2a3441;
    padding: 8px 14px;
}
.summary-label {
    font-size: 13px;
    color: #c7d5e0;
}
.art-card, .detail-card {
    background-color: #131922;
    border: 1px solid #2a3c4f;
    border-radius: 8px;
    padding: 10px;
}
.art-title {
    font-size: 12px;
    font-weight: bold;
    color: #c7d5e0;
}
entry {
    background-color: #10151c;
    color: #ffffff;
    border: 1px solid #324459;
    border-radius: 6px;
    padding: 6px 10px;
}
button {
    background-color: #2a475e;
    color: #e6edf3;
    border: 1px solid #3b6382;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 600;
}
button:hover {
    background-color: #365c7a;
}
button:disabled {
    background-color: #242b33;
    border-color: #303942;
    color: #6c7782;
}
button.primary-btn {
    background-color: #5c7e10;
    border: 1px solid #7aa617;
    color: #ffffff;
    font-size: 13px;
    font-weight: bold;
    padding: 8px 16px;
}
button.primary-btn:hover {
    background-color: #6f9814;
}
button.primary-btn:disabled {
    background-color: #2d343d;
    border-color: #3c4550;
    color: #77818c;
}
treeview {
    background-color: #131922;
    color: #e6edf3;
    font-size: 13px;
}
treeview:selected {
    background-color: #2a475e;
    color: #ffffff;
}
treeview header button {
    background-color: #1b2838;
    color: #8ab4d8;
    border-radius: 0px;
    border: none;
    border-bottom: 1px solid #2a475e;
    padding: 6px 8px;
}
.options-box {
    background-color: #1b222c;
    border-top: 1px solid #2a3441;
    padding: 10px 14px;
}
textview, textview text {
    background-color: #0e131a;
    color: #b8d4e8;
    font-family: monospace;
    font-size: 11px;
}
progressbar trough {
    background-color: #2a3442;
    border: 1px solid #3d4f66;
    border-radius: 4px;
    min-height: 14px;
}
progressbar progress {
    background-color: #66c0f4;
    border-radius: 4px;
    min-height: 14px;
}
progressbar text {
    color: #e6edf3;
    font-weight: bold;
}
"""


def load_config() -> Dict[str, str]:
    if CONFIG_FILE.is_file():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def save_config(cfg: Dict[str, str]) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


def load_saved_dir(cfg: Dict[str, str]) -> Path:
    raw = cfg.get("tables_dir", "")
    if raw:
        p = Path(raw)
        if p.is_dir():
            if any(p.rglob("*.vpx")) or p == core.DEFAULT_TABLES_DIR:
                return p
    return core.DEFAULT_TABLES_DIR


def pick_fetchable_link(links: List[catalog.CatalogLink]) -> Optional[catalog.CatalogLink]:
    """Best link we can fetch without a browser: direct file first, then account sites."""
    for l in links:
        if l.is_direct and not l.broken:
            return l
    for site in sites.SUPPORTED_SITES:
        for l in links:
            if l.site == site and not l.broken:
                return l
    return None


def fetch_link(
    link: catalog.CatalogLink, dest: Path, progress=None, log: Callable[[str], None] = print
) -> List[Path]:
    if link.is_direct:
        return [importer.download_direct_url(link.url, dest, progress=progress, log=log)]
    return sites.download_from_url(link.url, dest, progress=progress, log=log)


def _install_rom_as(src: Path, vpx: Path, rom: str, log: Callable[[str], None]) -> None:
    d = romdet.roms_dir(vpx)
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"{rom}.zip"
    shutil.copy2(src, dest)
    log(f"ROM {rom} instalada en {dest.parent}")


ALTCOLOR_EXTS = (".pal", ".vni", ".crz", ".cromc")


def _find_bundled_rom(table_dir: Path, rom: str) -> Optional[Path]:
    want = f"{rom}.zip".lower()
    roms_dir = (table_dir / "pinmame" / "roms").resolve()
    for z in table_dir.rglob("*.zip"):
        if z.name.lower() == want and z.parent.resolve() != roms_dir:
            return z
    return None


def _install_altcolor(src_dir: Path, vpx: Path, rom: str, log: Callable[[str], None]) -> None:
    """Colour-DMD files (Serum .cRZ / VNI .pal+.vni) go to pinmame/altcolor/<rom>/."""
    files = [f for f in src_dir.iterdir() if f.is_file() and f.suffix.lower() in ALTCOLOR_EXTS]
    if not files:
        return
    dest = vpx.parent / "pinmame" / "altcolor" / rom
    dest.mkdir(parents=True, exist_ok=True)
    for f in files:
        shutil.copy2(f, dest / f.name)
    log(f"DMD a color instalado en pinmame/altcolor/{rom}/ ({len(files)} archivos)")


def fix_missing_roms(
    vpxs: List[Path],
    tables_root: Path,
    releases: List[catalog.CatalogRelease],
    *,
    preferred_links: Optional[List[catalog.CatalogLink]] = None,
    allow_download: bool = True,
    progress=None,
    log: Callable[[str], None] = print,
) -> Tuple[List[str], List[str]]:
    """Install the exact ROM each table script asks for (cGameName).

    Order: 1) copy from another table folder that already has it, 2) download the
    VPSdb ROM entry with that exact name. Returns (fixed, unresolved) messages.
    """
    fixed: List[str] = []
    unresolved: List[str] = []
    local_zips: Optional[Dict[str, Path]] = None
    for vpx in vpxs:
        st = romdet.rom_status(vpx)
        if st.status == romdet.UNKNOWN:
            unresolved.append(f"{vpx.name}: usa PinMAME pero no se pudo leer el nombre de la ROM")
            continue
        if st.status != romdet.MISSING:
            continue
        rom = st.rom
        # 0) Packs often bundle the ROM in odd places ("rom color/godzilla/godzilla.zip").
        bundled = _find_bundled_rom(vpx.parent, rom)
        if bundled is not None:
            _install_rom_as(bundled, vpx, rom, log)
            _install_altcolor(bundled.parent, vpx, rom, log)
            fixed.append(f"{rom} (venía dentro del pack, en '{bundled.parent.relative_to(vpx.parent)}')")
            continue
        if local_zips is None:
            local_zips = {}
            for z in tables_root.glob("*/pinmame/roms/*.zip"):
                local_zips.setdefault(z.name.lower(), z)
        src = local_zips.get(f"{rom}.zip".lower())
        if src is not None:
            _install_rom_as(src, vpx, rom, log)
            fixed.append(f"{rom} (copiada de '{src.parent.parent.parent.name}')")
            continue
        if not allow_download:
            unresolved.append(f"{rom}: no está en ninguna otra mesa")
            continue
        cands = [l for l in (preferred_links or []) if l.label.lower() == rom.lower()]
        cands += catalog.find_rom_links(releases, rom)
        link = pick_fetchable_link(cands)
        if link is None:
            where = f" (solo en {cands[0].site}, ábrela en la web)" if cands else " (no está en VPSdb)"
            unresolved.append(f"{rom}{where}")
            continue
        try:
            with tempfile.TemporaryDirectory(prefix="vpx_rom_") as td:
                files = fetch_link(link, Path(td), progress=progress, log=log)
                exact = [f for f in files if f.name.lower() == f"{rom}.zip".lower()]
                roms = [f for f in files if (c := importer.inspect_candidate(f)) and c.kind == "rom_zip"]
                chosen = exact[0] if exact else (roms[0] if len(roms) == 1 else None)
                if chosen is None:
                    unresolved.append(f"{rom}: la descarga no contenía {rom}.zip ({', '.join(f.name for f in files)})")
                    continue
                _install_rom_as(chosen, vpx, rom, log)
                local_zips[f"{rom}.zip".lower()] = romdet.roms_dir(vpx) / f"{rom}.zip"
                fixed.append(f"{rom} (descargada de {link.site})")
        except Exception as exc:  # noqa: BLE001
            unresolved.append(f"{rom}: {exc}")
    return fixed, unresolved


def fmt_rom_status(st: Optional[romdet.RomStatus]) -> str:
    if st is None:
        return '<span foreground="#5c6773">…</span>'
    if st.status == romdet.NONE:
        return '<span foreground="#5c6773">No usa</span>'
    if st.status == romdet.OK:
        return f'<span foreground="#a4d007"><b>✓</b> {GLib.markup_escape_text(st.rom)}</span>'
    if st.status == romdet.MISSING:
        return f'<span foreground="#e06c75"><b>✘ {GLib.markup_escape_text(st.rom)}</b></span>'
    return '<span foreground="#e5c07b"><b>?</b></span>'


def _make_image_file_filter() -> Gtk.FileFilter:
    flt = Gtk.FileFilter()
    flt.set_name("Imágenes (PNG, JPG, WEBP, SVG)")
    for pat in ("*.png", "*.PNG", "*.jpg", "*.JPG", "*.jpeg", "*.JPEG", "*.webp", "*.WEBP", "*.svg", "*.SVG"):
        flt.add_pattern(pat)
    return flt


def _make_table_file_filter() -> Gtk.FileFilter:
    flt = Gtk.FileFilter()
    flt.set_name("Mesas y archivos VPX (.vpx, .zip, .7z, .rar, .directB2S)")
    for pat in ("*.vpx", "*.VPX", "*.zip", "*.ZIP", "*.7z", "*.7Z", "*.rar", "*.RAR", "*.directB2S", "*.directb2s"):
        flt.add_pattern(pat)
    return flt


# ---------------------------------------------------------------------------
# Artwork Editor Dialog
# ---------------------------------------------------------------------------

class ArtworkDialog(Gtk.Dialog):
    """Manage Steam grid artwork (poster, horizontal cover, hero, logo, icon) for one table."""

    THUMB_SIZES = {
        "poster": (120, 180),
        "cover": (214, 100),
        "hero": (260, 84),
        "logo": (200, 84),
        "icon": (96, 96),
    }

    def __init__(
        self,
        parent: Gtk.Window,
        entry: core.TableEntry,
        grid_dir: Path,
        api_key: str,
        on_changed: Callable[[], None],
    ) -> None:
        super().__init__(
            title=f"Imágenes de Steam — {entry.display_name}",
            transient_for=parent,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
        )
        self.set_default_size(880, 560)
        self.entry = entry
        self.grid_dir = grid_dir
        self.api_key = api_key
        self.on_changed = on_changed
        self.modified = False
        self._busy = False

        self.img_widgets: Dict[str, Gtk.Image] = {}
        self.status_labels: Dict[str, Gtk.Label] = {}
        self.slot_buttons: Dict[str, Gtk.Button] = {}

        self._build_ui()
        self._refresh_previews()
        self.show_all()

    def _build_ui(self) -> None:
        box = self.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        box.pack_start(top, False, False, 0)

        lbl_info = Gtk.Label(
            label=f"<b>{GLib.markup_escape_text(self.entry.display_name)}</b>  "
                  f"<span foreground='#8f98a0'>(AppID Steam: {self.entry.appid_u32})</span>",
            xalign=0,
        )
        lbl_info.set_use_markup(True)
        top.pack_start(lbl_info, True, True, 0)

        self.spinner = Gtk.Spinner()
        top.pack_start(self.spinner, False, False, 0)

        self.btn_auto = Gtk.Button(label="Descargar automáticamente")
        self.btn_auto.get_style_context().add_class("primary-btn")
        self.btn_auto.connect("clicked", self._on_auto_fetch)
        top.pack_end(self.btn_auto, False, False, 0)

        self.btn_one_for_all = Gtk.Button(label="Usar 1 imagen para todo...")
        self.btn_one_for_all.connect("clicked", self._on_pick_one_for_all)
        top.pack_end(self.btn_one_for_all, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=12)
        grid.set_column_homogeneous(True)
        box.pack_start(grid, True, True, 0)

        positions = [
            ("poster", 0, 0),
            ("cover", 1, 0),
            ("hero", 2, 0),
            ("logo", 0, 1),
            ("icon", 1, 1),
        ]
        for slot, col, row in positions:
            _, _, title = art.SLOT_SPECS[slot]
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.get_style_context().add_class("art-card")

            lbl_t = Gtk.Label(label=title, xalign=0.5)
            lbl_t.get_style_context().add_class("art-title")
            card.pack_start(lbl_t, False, False, 0)

            img = Gtk.Image()
            tw, th = self.THUMB_SIZES[slot]
            img.set_size_request(tw, th)
            card.pack_start(img, True, True, 2)
            self.img_widgets[slot] = img

            lbl_st = Gtk.Label(label="", xalign=0.5)
            lbl_st.set_use_markup(True)
            card.pack_start(lbl_st, False, False, 0)
            self.status_labels[slot] = lbl_st

            btn = Gtk.Button(label="Elegir archivo...")
            btn.connect("clicked", self._on_pick_slot_file, slot)
            card.pack_end(btn, False, False, 0)
            self.slot_buttons[slot] = btn

            grid.attach(card, col, row, 1, 1)

        tip_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        tip_card.get_style_context().add_class("art-card")
        lbl_tip = Gtk.Label(
            label=(
                "<b>Consejo Steam:</b>\n\n"
                "• <b>Póster vertical</b>: cuadrícula de la colección Pinball.\n"
                "• <b>Portada horizontal</b>: vista de juegos recientes.\n"
                "• <b>Banner / Hero</b>: cabecera de la ficha.\n"
                "• Si Steam estaba abierto, reinícialo para ver las nuevas imágenes."
            ),
            xalign=0,
            yalign=0,
        )
        lbl_tip.set_use_markup(True)
        lbl_tip.set_line_wrap(True)
        tip_card.pack_start(lbl_tip, True, True, 0)
        grid.attach(tip_card, 2, 1, 1, 1)

        self.lbl_msg = Gtk.Label(label="", xalign=0)
        self.lbl_msg.get_style_context().add_class("app-subtitle")
        box.pack_start(self.lbl_msg, False, False, 0)

        self.add_button("Cerrar", Gtk.ResponseType.CLOSE)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.btn_auto.set_sensitive(not busy)
        self.btn_one_for_all.set_sensitive(not busy)
        for btn in self.slot_buttons.values():
            btn.set_sensitive(not busy)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()

    def _refresh_previews(self) -> None:
        status = art.inspect_table_artwork(self.grid_dir, self.entry.appid_u32)
        self.entry.artwork = status
        for slot in art.ALL_SLOTS:
            p = status.get_slot(slot)
            tw, th = self.THUMB_SIZES[slot]
            if p is not None and p.is_file():
                try:
                    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(p), tw, th, True)
                    self.img_widgets[slot].set_from_pixbuf(pb)
                    self.status_labels[slot].set_markup(
                        f'<span foreground="#a4d007">✓ {GLib.markup_escape_text(p.name)}</span>'
                    )
                except Exception:
                    self.img_widgets[slot].set_from_icon_name("image-missing", Gtk.IconSize.DIALOG)
                    self.status_labels[slot].set_markup('<span foreground="#e06c75">Archivo dañado</span>')
            else:
                self.img_widgets[slot].set_from_icon_name("image-x-generic", Gtk.IconSize.DIALOG)
                opt_txt = " (opcional)" if slot == "logo" else ""
                self.status_labels[slot].set_markup(
                    f'<span foreground="#e06c75">Sin imagen{opt_txt}</span>'
                )

    def _sync_shortcut_icon(self) -> None:
        status = art.inspect_table_artwork(self.grid_dir, self.entry.appid_u32)
        if self.entry.in_steam and status.icon_path is not None:
            core.update_shortcut_icon(self.entry.appid_u32, str(status.icon_path))

    def _choose_image_file(self, title: str) -> Optional[Path]:
        dlg = Gtk.FileChooserDialog(
            title=title,
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL,
            Gtk.ResponseType.CANCEL,
            "Seleccionar",
            Gtk.ResponseType.OK,
        )
        dlg.add_filter(_make_image_file_filter())
        start_dir = self.entry.vpx_path.parent
        if start_dir.is_dir():
            dlg.set_current_folder(str(start_dir))
        resp = dlg.run()
        chosen = dlg.get_filename()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and chosen:
            return Path(chosen)
        return None

    def _on_pick_slot_file(self, _btn: Gtk.Button, slot: str) -> None:
        _, _, label = art.SLOT_SPECS[slot]
        src = self._choose_image_file(f"Elegir {label} para {self.entry.display_name}")
        if not src:
            return
        try:
            dest = art.install_image_file_for_slot(src, self.grid_dir, self.entry.appid_u32, slot)
            if slot == "icon":
                self._sync_shortcut_icon()
            self.modified = True
            self._refresh_previews()
            self.on_changed()
            self.lbl_msg.set_text(f"Guardada {dest.name} desde {src.name}.")
        except Exception as exc:
            self.lbl_msg.set_text(f"Error: {exc}")

    def _on_pick_one_for_all(self, _btn: Gtk.Button) -> None:
        src = self._choose_image_file(f"Elegir imagen base para {self.entry.display_name}")
        if not src:
            return
        try:
            art.install_single_image_for_all_slots(src, self.grid_dir, self.entry.appid_u32)
            self._sync_shortcut_icon()
            self.modified = True
            self._refresh_previews()
            self.on_changed()
            self.lbl_msg.set_text(f"Póster, portada, banner e icono generados desde {src.name}.")
        except Exception as exc:
            self.lbl_msg.set_text(f"Error: {exc}")

    def _on_auto_fetch(self, _btn: Gtk.Button) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.lbl_msg.set_text("Buscando y descargando imágenes...")
        logs: List[str] = []

        def worker() -> None:
            try:
                _, written = art.fetch_and_install_artwork(
                    self.entry.display_name,
                    self.entry.vpx_path if self.entry.vpx_path.is_file() else None,
                    self.entry.appid_u32,
                    self.grid_dir,
                    steamgriddb_api_key=self.api_key,
                    overwrite=True,
                    log=logs.append,
                )
                if written > 0:
                    self._sync_shortcut_icon()
                GLib.idle_add(self._on_auto_done, written, logs, None)
            except Exception as exc:
                GLib.idle_add(self._on_auto_done, 0, logs, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_done(self, written: int, logs: List[str], err: Optional[str]) -> None:
        self._set_busy(False)
        self._refresh_previews()
        if written > 0:
            self.modified = True
            self.on_changed()
        if err:
            self.lbl_msg.set_text(f"Error: {err}")
        elif written > 0:
            self.lbl_msg.set_text(f"¡Listo! {written} imagen(es) descargadas y ajustadas.")
        else:
            last = logs[-1] if logs else "No se encontraron imágenes automáticas."
            self.lbl_msg.set_text(last)


# ---------------------------------------------------------------------------
# Tab 2: Online Catalog Browser (VPSdb -> VPUniverse, VPForums, GitHub, etc.)
# ---------------------------------------------------------------------------

class CatalogTab(Gtk.Box):
    """Search & filter VPX tables across VPUniverse, VPForums, Pinball Nirvana, GitHub via VPSdb."""

    SORT_OPTIONS = [
        ("updated", "Más recientes"),
        ("vpw", "VPW primero"),
        ("name", "Nombre A-Z"),
        ("year", "Año (desc.)"),
    ]

    def __init__(
        self,
        parent_win: "PinballManagerWindow",
        on_table_installed: Callable[[List[Path]], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.parent_win = parent_win
        self.on_table_installed = on_table_installed
        self.all_releases: List[catalog.CatalogRelease] = []
        self.filtered_releases: List[catalog.CatalogRelease] = []
        self.catalog_loaded = False
        self.busy = False
        self._thumb_token = 0
        self._search_timer_id: Optional[int] = None

        self._build_ui()

    def _build_ui(self) -> None:
        # Search bar
        sbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sbar.get_style_context().add_class("toolbar-box")
        self.pack_start(sbar, False, False, 0)

        sbar.pack_start(Gtk.Label(label="Buscar:"), False, False, 0)
        self.search_entry = Gtk.Entry()
        self.search_entry.set_placeholder_text("Nombre de mesa, fabricante, año o autor (ej: Addams, Williams, VPW)...")
        self.search_entry.connect("changed", self._on_search_changed)
        self.search_entry.connect("activate", lambda *_: self._apply_filter())
        sbar.pack_start(self.search_entry, True, True, 0)

        self.spinner = Gtk.Spinner()
        sbar.pack_start(self.spinner, False, False, 0)

        self.btn_refresh = Gtk.Button(label="Actualizar catálogo")
        self.btn_refresh.connect("clicked", lambda *_: self.load_or_update_catalog(force=True))
        sbar.pack_start(self.btn_refresh, False, False, 0)

        # Filter bar
        fbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        fbar.get_style_context().add_class("toolbar-box")
        self.pack_start(fbar, False, False, 0)

        fbar.pack_start(Gtk.Label(label="Web:"), False, False, 0)
        self.cmb_site = Gtk.ComboBoxText()
        for site in catalog.SITE_FILTERS:
            self.cmb_site.append_text(site)
        self.cmb_site.set_active(0)
        self.cmb_site.connect("changed", lambda *_: self._apply_filter())
        fbar.pack_start(self.cmb_site, False, False, 0)

        fbar.pack_start(Gtk.Label(label="Orden:"), False, False, 0)
        self.cmb_sort = Gtk.ComboBoxText()
        for key, label in self.SORT_OPTIONS:
            self.cmb_sort.append(key, label)
        self.cmb_sort.set_active(0)
        self.cmb_sort.connect("changed", lambda *_: self._apply_filter())
        fbar.pack_start(self.cmb_sort, False, False, 0)

        self.chk_only_vpx = Gtk.CheckButton(label="Solo VPX válidos")
        self.chk_only_vpx.set_active(True)
        self.chk_only_vpx.connect("toggled", lambda *_: self._apply_filter())
        fbar.pack_start(self.chk_only_vpx, False, False, 0)

        self.chk_vpw = Gtk.CheckButton(label="Solo VPW")
        self.chk_vpw.connect("toggled", lambda *_: self._apply_filter())
        fbar.pack_start(self.chk_vpw, False, False, 0)

        self.chk_no_pup = Gtk.CheckButton(label="Sin PuP-Pack")
        self.chk_no_pup.connect("toggled", lambda *_: self._apply_filter())
        fbar.pack_start(self.chk_no_pup, False, False, 0)

        self.chk_no_rom = Gtk.CheckButton(label="Sin ROM")
        self.chk_no_rom.connect("toggled", lambda *_: self._apply_filter())
        fbar.pack_start(self.chk_no_rom, False, False, 0)

        self.chk_direct = Gtk.CheckButton(label="Descarga directa")
        self.chk_direct.connect("toggled", lambda *_: self._apply_filter())
        fbar.pack_start(self.chk_direct, False, False, 0)

        # Results summary bar
        infobar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        infobar.get_style_context().add_class("toolbar-box")
        self.pack_start(infobar, False, False, 0)

        self.lbl_count = Gtk.Label(
            label="Pulsa 'Actualizar catálogo' o abre esta pestaña con internet para cargar VPSdb.",
            xalign=0,
        )
        self.lbl_count.get_style_context().add_class("summary-label")
        infobar.pack_start(self.lbl_count, True, True, 0)

        # TreeView: 0=name, 1=year_mfg, 2=ver, 3=authors, 4=site, 5=req_markup, 6=idx
        self.store = Gtk.ListStore(str, str, str, str, str, str, int)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.set_grid_lines(Gtk.TreeViewGridLines.HORIZONTAL)
        self.tree.get_selection().connect("changed", self._on_release_selected)

        cols = [
            ("Mesa", 0, 260, True, False),
            ("Año / Fabricante", 1, 155, False, False),
            ("Versión", 2, 75, False, False),
            ("Autores", 3, 190, True, False),
            ("Web", 4, 120, False, False),
            ("Formato / Requisitos", 5, 195, False, True),
        ]
        for title, cidx, min_w, expand, is_markup in cols:
            ren = Gtk.CellRendererText()
            ren.set_property("ellipsize", Pango.EllipsizeMode.END)
            if is_markup:
                col = Gtk.TreeViewColumn(title, ren, markup=cidx)
            else:
                col = Gtk.TreeViewColumn(title, ren, text=cidx)
            col.set_min_width(min_w)
            col.set_expand(expand)
            self.tree.append_column(col)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        self.pack_start(scroll, True, True, 0)

        # Bottom detail & actions panel
        detail_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        detail_wrap.get_style_context().add_class("options-box")
        self.pack_start(detail_wrap, False, False, 0)

        detail_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        detail_row.get_style_context().add_class("detail-card")
        detail_wrap.pack_start(detail_row, False, False, 0)

        self.preview_img = Gtk.Image.new_from_icon_name("applications-games", Gtk.IconSize.DIALOG)
        self.preview_img.set_size_request(150, 105)
        detail_row.pack_start(self.preview_img, False, False, 0)

        info_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        detail_row.pack_start(info_col, True, True, 0)

        self.lbl_det_title = Gtk.Label(label="Selecciona una mesa del listado para ver detalles y descargar", xalign=0)
        self.lbl_det_title.set_use_markup(True)
        self.lbl_det_title.set_ellipsize(Pango.EllipsizeMode.END)
        info_col.pack_start(self.lbl_det_title, False, False, 0)

        self.lbl_det_meta = Gtk.Label(label="", xalign=0)
        self.lbl_det_meta.set_use_markup(True)
        self.lbl_det_meta.set_line_wrap(True)
        info_col.pack_start(self.lbl_det_meta, False, False, 0)

        self.lbl_det_comment = Gtk.Label(label="", xalign=0)
        self.lbl_det_comment.get_style_context().add_class("app-subtitle")
        self.lbl_det_comment.set_line_wrap(True)
        self.lbl_det_comment.set_max_width_chars(75)
        self.lbl_det_comment.set_lines(2)
        self.lbl_det_comment.set_ellipsize(Pango.EllipsizeMode.END)
        info_col.pack_start(self.lbl_det_comment, False, False, 0)

        btn_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        detail_row.pack_end(btn_col, False, False, 0)

        self.btn_dl_direct = Gtk.Button(label="Descargar e instalar")
        self.btn_dl_direct.get_style_context().add_class("primary-btn")
        self.btn_dl_direct.set_sensitive(False)
        self.btn_dl_direct.connect("clicked", self._on_direct_download_clicked)
        btn_col.pack_start(self.btn_dl_direct, False, False, 0)

        self.btn_open_table = Gtk.Button(label="Abrir en la web")
        self.btn_open_table.set_sensitive(False)
        self.btn_open_table.connect("clicked", self._on_open_table_clicked)
        btn_col.pack_start(self.btn_open_table, False, False, 0)

        aux_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_col.pack_start(aux_row, False, False, 0)

        self.btn_open_rom = Gtk.Button(label="ROM")
        self.btn_open_rom.set_sensitive(False)
        self.btn_open_rom.connect("clicked", self._on_open_rom_clicked)
        aux_row.pack_start(self.btn_open_rom, True, True, 0)

        self.btn_open_b2s = Gtk.Button(label="Backglass")
        self.btn_open_b2s.set_sensitive(False)
        self.btn_open_b2s.connect("clicked", self._on_open_b2s_clicked)
        aux_row.pack_start(self.btn_open_b2s, True, True, 0)

        # Progress bar + status
        prog_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        detail_wrap.pack_start(prog_row, False, False, 0)

        self.lbl_status = Gtk.Label(
            label="VPUniverse y VPForums se descargan con tu cuenta (botón 'Cuentas webs...' arriba). Mesa + ROM + backglass en un clic.",
            xalign=0,
        )
        self.lbl_status.get_style_context().add_class("app-subtitle")
        self.lbl_status.set_ellipsize(Pango.EllipsizeMode.END)
        self.lbl_status.set_tooltip_text("")
        prog_row.pack_start(self.lbl_status, True, True, 0)

        # Own full-width row so it is never pushed off-screen on the Deck's 1280px display.
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        self.progress.set_text("")
        self.progress.set_pulse_step(0.08)
        detail_wrap.pack_start(self.progress, False, False, 0)
        self._pulse_id: Optional[int] = None

    def ensure_loaded(self) -> None:
        if self.catalog_loaded or self.busy:
            return
        if catalog.VPSDB_CACHE_FILE.is_file():
            self.load_or_update_catalog(force=False)
        else:
            self.load_or_update_catalog(force=True)

    def load_or_update_catalog(self, force: bool = False) -> None:
        if self.busy:
            return
        self.busy = True
        self.btn_refresh.set_sensitive(False)
        self.spinner.start()
        self.lbl_count.set_text("Cargando catálogo VPSdb...")

        def worker() -> None:
            try:
                if force or not catalog.VPSDB_CACHE_FILE.is_file():
                    catalog.update_catalog_cache(
                        force=force,
                        log=lambda m: GLib.idle_add(self.lbl_status.set_text, m),
                    )
                releases = catalog.load_cached_catalog()
                GLib.idle_add(self._on_catalog_loaded, releases, None)
            except Exception as exc:
                # Fall back to existing cache if offline
                if catalog.VPSDB_CACHE_FILE.is_file():
                    try:
                        releases = catalog.load_cached_catalog()
                        GLib.idle_add(
                            self._on_catalog_loaded,
                            releases,
                            f"Sin conexión ({exc}); usando caché local.",
                        )
                        return
                    except Exception:
                        pass
                GLib.idle_add(self._on_catalog_loaded, [], f"Error cargando catálogo: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def _on_catalog_loaded(self, releases: List[catalog.CatalogRelease], warn: Optional[str]) -> None:
        self.busy = False
        self.spinner.stop()
        self.btn_refresh.set_sensitive(True)
        self.all_releases = releases
        self.catalog_loaded = len(releases) > 0
        if warn:
            self.lbl_status.set_text(warn)
        else:
            meta = catalog.get_cache_info()
            ts = int(meta.get("fetched_at", 0) or 0)
            date_str = time.strftime("%d/%m/%Y %H:%M", time.localtime(ts)) if ts else "ahora"
            self.lbl_status.set_text(f"Catálogo VPSdb cargado ({len(releases)} versiones • actualizado {date_str}).")
        self._apply_filter()

    def _on_search_changed(self, _entry: Gtk.Entry) -> None:
        if self._search_timer_id is not None:
            GLib.source_remove(self._search_timer_id)
        self._search_timer_id = GLib.timeout_add(180, self._debounced_filter)

    def _debounced_filter(self) -> bool:
        self._search_timer_id = None
        self._apply_filter()
        return False

    @staticmethod
    def _fmt_req(r: catalog.CatalogRelease) -> str:
        parts = []
        if r.is_vpx:
            parts.append('<span foreground="#a4d007"><b>VPX</b></span>')
        else:
            parts.append(f'<span foreground="#e06c75">{GLib.markup_escape_text(r.table_format or "?")}</span>')
        if r.is_vpw:
            parts.append('<span foreground="#66c0f4"><b>VPW</b></span>')
        if r.has_direct_download:
            parts.append('<span foreground="#98c379">Directa</span>')
        hint = r.rom_hint
        if hint == "yes":
            parts.append('<span foreground="#e5c07b">ROM</span>')
        elif hint == "maybe":
            parts.append('<span foreground="#d19a66">ROM?</span>')
        else:
            parts.append('<span foreground="#9bb0c4">Sin ROM</span>')
        if r.needs_pup:
            parts.append('<span foreground="#d19a66">PuP</span>')
        return " · ".join(parts)

    def _apply_filter(self) -> None:
        q = self.search_entry.get_text()
        site = self.cmb_site.get_active_text() or "Todas"
        sort_by = self.cmb_sort.get_active_id() or "updated"
        results, total = catalog.search_releases(
            self.all_releases,
            query=q,
            only_vpx=self.chk_only_vpx.get_active(),
            hide_broken=True,
            site_filter=site,
            only_vpw=self.chk_vpw.get_active(),
            only_no_pup=self.chk_no_pup.get_active(),
            only_no_rom=self.chk_no_rom.get_active(),
            only_direct=self.chk_direct.get_active(),
            sort_by=sort_by,
            limit=300,
        )
        self.filtered_releases = results
        self.store.clear()
        for idx, r in enumerate(results):
            ym = f"{r.year} {r.manufacturer}".strip() or "—"
            self.store.append(
                [
                    r.game_name,
                    ym,
                    r.version or "—",
                    r.authors_str or "—",
                    r.primary_site,
                    self._fmt_req(r),
                    idx,
                ]
            )
        shown = len(results)
        if total > shown:
            self.lbl_count.set_text(
                f"Mostrando {shown} de {total} mesas coincidentes (afina la búsqueda para ver más)."
            )
        else:
            self.lbl_count.set_text(f"{total} mesa(s) encontrada(s).")
        self._on_release_selected(self.tree.get_selection())

    def _get_selected_release(self) -> Optional[catalog.CatalogRelease]:
        model, it = self.tree.get_selection().get_selected()
        if it is None:
            return None
        idx = model[it][6]
        if 0 <= idx < len(self.filtered_releases):
            return self.filtered_releases[idx]
        return None

    def _on_release_selected(self, _selection: Gtk.TreeSelection) -> None:
        r = self._get_selected_release()
        if r is None:
            self.lbl_det_title.set_markup("Selecciona una mesa del listado para ver detalles y descargar")
            self.lbl_det_meta.set_markup("")
            self.lbl_det_comment.set_text("")
            self.preview_img.set_from_icon_name("applications-games", Gtk.IconSize.DIALOG)
            for b in (self.btn_dl_direct, self.btn_open_table, self.btn_open_rom, self.btn_open_b2s):
                b.set_sensitive(False)
            return

        title = GLib.markup_escape_text(r.game_name)
        ym = GLib.markup_escape_text(f"{r.manufacturer} {r.year}".strip())
        ver = GLib.markup_escape_text(r.version or "s/v")
        self.lbl_det_title.set_markup(
            f"<b>{title}</b>  <span foreground='#8f98a0'>({ym}) — v{ver}</span>"
        )

        notes = []
        if r.authors:
            notes.append(f"<b>Autores:</b> {GLib.markup_escape_text(r.authors_str)}")
        if r.features:
            notes.append(f"<b>Extras:</b> {GLib.markup_escape_text(', '.join(r.features[:8]))}")
        notes.append(f"<b>Webs:</b> {GLib.markup_escape_text(', '.join(r.sites))}")

        warnings = []
        if not r.is_vpx:
            warnings.append(f'<span foreground="#e06c75"><b>⚠ Formato {GLib.markup_escape_text(r.table_format)} (no VPX)</b></span>')
        if r.rom_hint == "yes":
            names = GLib.markup_escape_text(", ".join(r.rom_names[:4]) or "")
            warnings.append(
                f'<span foreground="#e5c07b"><b>Requiere ROM PinMAME</b> {names}</span>'
                + ' <span foreground="#8f98a0">(se instala sola la exacta)</span>'
            )
        elif r.rom_hint == "maybe":
            warnings.append(
                '<span foreground="#d19a66"><b>Puede necesitar ROM</b> (se comprueba al descargar)</span>'
            )
        if r.needs_pup:
            warnings.append('<span foreground="#d19a66"><b>Usa PuP-Pack</b></span>')
        if warnings:
            notes.append("  •  ".join(warnings))

        self.lbl_det_meta.set_markup("\n".join(notes))
        self.lbl_det_comment.set_text(r.comment or "")

        self.btn_dl_direct.set_sensitive((not self.busy) and self._pick_table_link(r) is not None)
        self.btn_open_table.set_sensitive(len(r.valid_links) > 0)
        self.btn_open_rom.set_sensitive((not self.busy) and len(r.valid_rom_links) > 0)
        self.btn_open_b2s.set_sensitive((not self.busy) and len(r.valid_b2s_links) > 0)

        self._load_preview_async(r.img_url)

    def _load_preview_async(self, img_url: str) -> None:
        self._thumb_token += 1
        tok = self._thumb_token
        self.preview_img.set_from_icon_name("applications-games", Gtk.IconSize.DIALOG)
        if not img_url or not img_url.startswith(("http://", "https://")):
            return

        def worker() -> None:
            try:
                req = urllib.request.Request(img_url, headers={"User-Agent": catalog.USER_AGENT})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    raw = resp.read()
                pb = art.load_pixbuf_from_bytes(raw)
                sw, sh = pb.get_width(), pb.get_height()
                scale = min(150 / max(1, sw), 105 / max(1, sh))
                scaled = pb.scale_simple(
                    max(1, int(sw * scale)),
                    max(1, int(sh * scale)),
                    GdkPixbuf.InterpType.BILINEAR,
                )
                GLib.idle_add(self._apply_preview, tok, scaled)
            except Exception:
                pass

        threading.Thread(target=worker, daemon=True).start()

    def _apply_preview(self, tok: int, pb: GdkPixbuf.Pixbuf) -> None:
        if tok == self._thumb_token and pb is not None:
            self.preview_img.set_from_pixbuf(pb)

    def _on_open_table_clicked(self, _btn: Gtk.Button) -> None:
        r = self._get_selected_release()
        if r and r.valid_links:
            url = r.valid_links[0].url
            importer.open_url_in_browser(url)
            self.lbl_status.set_text(
                f"Abierto en navegador ({r.valid_links[0].site}). Cuando acabe la descarga, ve a 'Importar de Descargas'."
            )

    # ------------------------------------------------------------------
    # Downloads (direct links + logged-in VPUniverse / VPForums)
    # ------------------------------------------------------------------

    @staticmethod
    def _pick_link(links: List[catalog.CatalogLink]) -> Optional[catalog.CatalogLink]:
        return pick_fetchable_link(links)

    def _pick_table_link(self, r: catalog.CatalogRelease) -> Optional[catalog.CatalogLink]:
        return self._pick_link(r.valid_links)

    @staticmethod
    def _folder_label(r: catalog.CatalogRelease) -> str:
        if r.manufacturer or r.year:
            return f"{r.game_name} ({r.manufacturer} {r.year})".replace("( ", "(").replace(" )", ")").strip()
        return r.game_name

    def _existing_table_dir(self, r: catalog.CatalogRelease) -> Optional[Path]:
        d = core.DEFAULT_TABLES_DIR / importer.sanitize_folder_name(self._folder_label(r))
        return d if d.is_dir() else None

    def _ensure_credentials(self, links: List[Optional[catalog.CatalogLink]]) -> bool:
        needed = sorted({l.site for l in links if l is not None and l.site in sites.SUPPORTED_SITES})
        missing = [s for s in needed if not sites.has_credentials(s)]
        if not missing:
            return True
        self.parent_win.open_accounts_dialog(
            highlight=missing,
            reason=f"Para descargar desde {', '.join(missing)} sin abrir la web, introduce tu cuenta:",
        )
        return all(sites.has_credentials(s) for s in missing)

    def _on_open_rom_clicked(self, _btn: Gtk.Button) -> None:
        r = self._get_selected_release()
        if not (r and r.valid_rom_links):
            return
        target = self._existing_table_dir(r)
        if target is None:
            importer.open_url_in_browser(r.valid_rom_links[0].url)
            self.lbl_status.set_text("ROM abierta en el navegador (instala primero la mesa para hacerlo automático).")
            return
        if not self._ensure_credentials([self._pick_link(r.valid_rom_links)]):
            return
        self._start_download(r, None, [], target_dir=target, rom_only=True)

    def _on_open_b2s_clicked(self, _btn: Gtk.Button) -> None:
        r = self._get_selected_release()
        if r and r.valid_b2s_links:
            self._download_extra(r, r.valid_b2s_links, "Backglass")

    def _download_extra(self, r: catalog.CatalogRelease, links: List[catalog.CatalogLink], what: str) -> None:
        link = self._pick_link(links)
        target = self._existing_table_dir(r)
        if link is None or target is None:
            importer.open_url_in_browser(links[0].url)
            why = "instala primero la mesa" if target is None and link is not None else "esta web no admite descarga directa"
            self.lbl_status.set_text(f"{what} abierto en el navegador ({why}). Impórtalo en 'Importar de Descargas'.")
            return
        if not self._ensure_credentials([link]):
            return
        self._start_download(r, None, [(what, link)], target_dir=target)

    def _on_direct_download_clicked(self, _btn: Gtk.Button) -> None:
        r = self._get_selected_release()
        if r is None or self.busy:
            return
        table_link = self._pick_table_link(r)
        if table_link is None:
            return
        extras: List[Tuple[str, catalog.CatalogLink]] = []
        rom = self._pick_link(r.valid_rom_links)  # only to ask for credentials up-front
        b2s = self._pick_link(r.valid_b2s_links)
        if b2s is not None:
            extras.append(("Backglass", b2s))
        if not self._ensure_credentials([table_link, rom] + [l for _, l in extras]):
            return
        self._start_download(r, table_link, extras)

    def _start_download(
        self,
        r: catalog.CatalogRelease,
        table_link: Optional[catalog.CatalogLink],
        extras: List[Tuple[str, catalog.CatalogLink]],
        target_dir: Optional[Path] = None,
        rom_only: bool = False,
    ) -> None:
        self.busy = True
        for b in (self.btn_dl_direct, self.btn_open_rom, self.btn_open_b2s):
            b.set_sensitive(False)
        self.btn_refresh.set_sensitive(False)
        self.spinner.start()
        self.progress.set_fraction(0.0)
        self.progress.set_text("Conectando...")
        self._start_pulse()
        folder_label = self._folder_label(r)
        status = lambda m: GLib.idle_add(self.lbl_status.set_text, m)  # noqa: E731

        def make_prog(label: str):
            last = [0.0, time.monotonic(), 0]

            def ui(done: int, total: int, speed: float) -> bool:
                spd = f" · {speed / 1048576:.1f} MB/s" if speed > 0 else ""
                if total > 0:
                    self._stop_pulse()
                    frac = min(1.0, done / total)
                    self.progress.set_fraction(frac)
                    self.progress.set_text(
                        f"{label}: {done / 1048576:.1f} / {total / 1048576:.1f} MB ({frac * 100:.0f}%){spd}"
                    )
                else:
                    self._start_pulse()
                    self.progress.set_text(f"{label}: {done / 1048576:.1f} MB{spd}")
                return False

            def on_prog(done: int, total: int) -> None:
                now = time.monotonic()
                if now - last[0] < 0.15 and done != total:
                    return
                dt = now - last[1]
                speed = (done - last[2]) / dt if dt > 0.5 else 0.0
                if dt > 0.5:
                    last[1], last[2] = now, done
                last[0] = now
                GLib.idle_add(ui, done, total, speed)
            return on_prog

        def fetch(link: catalog.CatalogLink, dest: Path, label: str) -> List[Path]:
            return fetch_link(link, dest, progress=make_prog(label), log=status)

        def worker() -> None:
            installed: List[Path] = []
            extras_done = 0
            warnings: List[str] = []
            err: Optional[str] = None
            fail_url = table_link.url if table_link else (extras[0][1].url if extras else "")
            try:
                with tempfile.TemporaryDirectory(prefix="vpx_dl_") as td:
                    tdir = target_dir
                    if table_link is not None:
                        files = fetch(table_link, Path(td) / "table", f"Mesa {r.game_name}")
                        installed, n, skipped = importer.install_downloaded_files(
                            files, core.DEFAULT_TABLES_DIR, folder_name=folder_label, log=status
                        )
                        extras_done += n
                        if not installed:
                            raise RuntimeError(
                                "La descarga no contenía ninguna mesa .vpx"
                                + (f" (archivos: {', '.join(skipped)})" if skipped else "")
                            )
                        tdir = installed[0].parent
                    for i, (what, link) in enumerate(extras):
                        try:
                            files = fetch(link, Path(td) / f"extra{i}", what)
                            _v, n, skipped = importer.install_downloaded_files(
                                files, core.DEFAULT_TABLES_DIR, folder_name=folder_label,
                                target_table_dir=tdir, log=status,
                            )
                            extras_done += n
                            if n == 0:
                                warnings.append(f"{what}: no se reconoció el archivo ({', '.join(skipped)})")
                        except Exception as exc:  # extras never cancel a good table install
                            warnings.append(f"{what}: {exc}")

                # ROM: read the exact name from the table script and install only that one.
                vpxs = installed or (sorted(tdir.glob("*.vpx")) if tdir else [])
                if vpxs:
                    status("Comprobando qué ROM necesita la mesa...")
                    fixed, unresolved = fix_missing_roms(
                        vpxs, core.DEFAULT_TABLES_DIR, self.all_releases,
                        preferred_links=r.valid_rom_links, progress=make_prog("ROM"), log=status,
                    )
                    extras_done += len(fixed)
                    warnings.extend(f"ROM {u}" for u in unresolved)
                    if rom_only and not fixed and not unresolved:
                        warnings.append("la mesa no necesita ROM o ya la tiene")
            except Exception as exc:
                err = str(exc)
            GLib.idle_add(self._on_direct_done, installed, extras_done, warnings, err, fail_url)

        threading.Thread(target=worker, daemon=True).start()

    def _start_pulse(self) -> None:
        if self._pulse_id is None:
            def tick() -> bool:
                self.progress.pulse()
                return True
            self._pulse_id = GLib.timeout_add(120, tick)

    def _stop_pulse(self) -> None:
        if self._pulse_id is not None:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = None

    def _on_direct_done(
        self, installed: List[Path], extras_done: int, warnings: List[str], err: Optional[str], url: str
    ) -> None:
        self._stop_pulse()
        self.busy = False
        self.spinner.stop()
        self.btn_refresh.set_sensitive(True)
        self._on_release_selected(self.tree.get_selection())

        if err:
            self.progress.set_fraction(0.0)
            self.progress.set_text("Error")
            self.lbl_status.set_text(f"No se pudo descargar: {err}")
            dlg = Gtk.MessageDialog(
                transient_for=self.parent_win,
                flags=0,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.YES_NO,
                text="No se pudo descargar automáticamente",
            )
            dlg.format_secondary_text(f"{err}\n\n¿Quieres abrir el enlace en el navegador?")
            resp = dlg.run()
            dlg.destroy()
            if resp == Gtk.ResponseType.YES:
                importer.open_url_in_browser(url)
            return

        self.progress.set_fraction(1.0)
        parts = []
        if installed:
            parts.append(f"¡Mesa instalada! ({len(installed)} .vpx)")
        if extras_done:
            parts.append(f"{extras_done} extra(s) (ROM/backglass) instalados")
        msg = " + ".join(parts) or "Descarga terminada"
        self.progress.set_text("Completado")
        if warnings:
            msg += "  ⚠ " + " | ".join(warnings)
        self.lbl_status.set_text(msg)
        if installed:
            self.on_table_installed(installed)


# ---------------------------------------------------------------------------
# Tab 3: Local Downloads Auto-Importer
# ---------------------------------------------------------------------------

class ImporterTab(Gtk.Box):
    """Scan ~/Downloads (or any folder/file) for valid .vpx tables, archives, ROMs, and B2S."""

    def __init__(
        self,
        parent_win: "PinballManagerWindow",
        on_table_installed: Callable[[List[Path]], None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.parent_win = parent_win
        self.on_table_installed = on_table_installed
        self.source_dir = importer.DEFAULT_DOWNLOADS_DIR
        self.candidates: List[importer.ImportCandidate] = []
        self.table_dirs: List[Path] = []
        self.busy = False

        self._build_ui()

    def _build_ui(self) -> None:
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.get_style_context().add_class("toolbar-box")
        self.pack_start(top, False, False, 0)

        top.pack_start(Gtk.Label(label="Carpeta de descargas:"), False, False, 0)
        self.dir_entry = Gtk.Entry()
        self.dir_entry.set_text(str(self.source_dir))
        self.dir_entry.connect("activate", lambda *_: self.rescan())
        top.pack_start(self.dir_entry, True, True, 0)

        btn_browse = Gtk.Button(label="Elegir carpeta...")
        btn_browse.connect("clicked", self._on_choose_dir)
        top.pack_start(btn_browse, False, False, 0)

        self.btn_scan = Gtk.Button(label="Escanear")
        self.btn_scan.connect("clicked", lambda *_: self.rescan())
        top.pack_start(self.btn_scan, False, False, 0)

        self.btn_pick_file = Gtk.Button(label="Importar archivo...")
        self.btn_pick_file.connect("clicked", self._on_pick_single_file)
        top.pack_start(self.btn_pick_file, False, False, 0)

        sbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sbar.get_style_context().add_class("toolbar-box")
        self.pack_start(sbar, False, False, 0)

        self.lbl_summary = Gtk.Label(
            label="Filtra automáticamente solo mesas .vpx, archivos .zip/.7z/.rar con .vpx, ROMs PinMAME y .directB2S.",
            xalign=0,
        )
        self.lbl_summary.get_style_context().add_class("summary-label")
        sbar.pack_start(self.lbl_summary, True, True, 0)

        # TreeView: 0=sel, 1=kind_markup, 2=filename, 3=size, 4=summary, 5=dest_folder, 6=idx
        self.store = Gtk.ListStore(bool, str, str, str, str, str, int)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.set_grid_lines(Gtk.TreeViewGridLines.HORIZONTAL)

        r_tog = Gtk.CellRendererToggle()
        r_tog.set_property("xpad", 8)
        r_tog.connect("toggled", self._on_toggled)
        c_sel = Gtk.TreeViewColumn("Sel.", r_tog, active=0)
        c_sel.set_fixed_width(50)
        self.tree.append_column(c_sel)

        for title, cidx, min_w, expand, is_markup in [
            ("Tipo", 1, 130, False, True),
            ("Archivo detectado", 2, 260, True, False),
            ("Tamaño", 3, 85, False, False),
            ("Contenido válido", 4, 240, True, False),
            ("Carpeta destino en Tables/", 5, 220, True, False),
        ]:
            ren = Gtk.CellRendererText()
            ren.set_property("ellipsize", Pango.EllipsizeMode.END)
            col = Gtk.TreeViewColumn(title, ren, markup=cidx) if is_markup else Gtk.TreeViewColumn(title, ren, text=cidx)
            col.set_min_width(min_w)
            col.set_expand(expand)
            self.tree.append_column(col)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        self.pack_start(scroll, True, True, 0)

        # Bottom controls
        opt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        opt.get_style_context().add_class("options-box")
        self.pack_start(opt, False, False, 0)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        opt.pack_start(row1, False, False, 0)

        row1.pack_start(Gtk.Label(label="Mesa destino (para ROMs / Backglass):"), False, False, 0)
        self.cmb_target_table = Gtk.ComboBoxText()
        row1.pack_start(self.cmb_target_table, True, True, 0)

        self.chk_delete = Gtk.CheckButton(label="Eliminar archivo original de Descargas tras importar")
        self.chk_delete.set_active(False)
        row1.pack_end(self.chk_delete, False, False, 0)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        opt.pack_start(row2, False, False, 0)

        self.spinner = Gtk.Spinner()
        row2.pack_start(self.spinner, False, False, 0)

        self.lbl_status = Gtk.Label(
            label=f"Destino de mesas: {core.DEFAULT_TABLES_DIR}",
            xalign=0,
        )
        self.lbl_status.get_style_context().add_class("app-subtitle")
        row2.pack_start(self.lbl_status, True, True, 0)

        self.btn_import = Gtk.Button(label="Importar seleccionados a VPinballX")
        self.btn_import.get_style_context().add_class("primary-btn")
        self.btn_import.set_sensitive(False)
        self.btn_import.connect("clicked", self._on_import_clicked)
        row2.pack_end(self.btn_import, False, False, 0)

    def _refresh_target_tables_combo(self) -> None:
        self.cmb_target_table.remove_all()
        self.table_dirs = []
        if core.DEFAULT_TABLES_DIR.is_dir():
            for d in sorted(core.DEFAULT_TABLES_DIR.iterdir(), key=lambda p: p.name.lower()):
                if d.is_dir():
                    self.table_dirs.append(d)
                    self.cmb_target_table.append_text(d.name)
        if self.table_dirs:
            self.cmb_target_table.set_active(0)

    def _on_choose_dir(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Seleccionar carpeta de descargas",
            parent=self.parent_win,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Seleccionar", Gtk.ResponseType.OK)
        if self.source_dir.is_dir():
            dlg.set_current_folder(str(self.source_dir))
        resp = dlg.run()
        chosen = dlg.get_filename()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and chosen:
            self.dir_entry.set_text(chosen)
            self.rescan()

    @staticmethod
    def _fmt_kind(kind: str) -> str:
        if kind == "vpx":
            return '<span foreground="#a4d007"><b>Mesa .vpx</b></span>'
        if kind == "table_archive":
            return '<span foreground="#66c0f4"><b>Archivo VPX</b></span>'
        if kind == "rom_zip":
            return '<span foreground="#e5c07b"><b>ROM PinMAME</b></span>'
        return '<span foreground="#c678dd"><b>Backglass B2S</b></span>'

    def rescan(self) -> None:
        self._refresh_target_tables_combo()
        p = Path(self.dir_entry.get_text().strip()).expanduser()
        self.source_dir = p
        self.candidates = importer.scan_importable_downloads(p)
        self.store.clear()
        for idx, c in enumerate(self.candidates):
            dest_str = c.suggested_folder if c.kind in ("vpx", "table_archive") else "(según mesa destino)"
            self.store.append(
                [
                    c.selected,
                    self._fmt_kind(c.kind),
                    c.source_path.name,
                    c.size_mb_str,
                    c.summary,
                    dest_str,
                    idx,
                ]
            )
        self._update_btn()
        self.lbl_summary.set_text(
            f"Detectados {len(self.candidates)} archivo(s) válidos de pinball en {p}."
        )

    def _on_toggled(self, _ren: Gtk.CellRendererToggle, path: str) -> None:
        row = self.store[path]
        val = not row[0]
        row[0] = val
        self.candidates[row[6]].selected = val
        self._update_btn()

    def _update_btn(self) -> None:
        cnt = sum(1 for c in self.candidates if c.selected)
        self.btn_import.set_label(f"Importar seleccionados a VPinballX ({cnt})")
        self.btn_import.set_sensitive((not self.busy) and cnt > 0)

    def _on_pick_single_file(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.FileChooserDialog(
            title="Seleccionar mesa (.vpx / .zip / .7z / .rar) o ROM",
            parent=self.parent_win,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Importar", Gtk.ResponseType.OK)
        dlg.add_filter(_make_table_file_filter())
        if self.source_dir.is_dir():
            dlg.set_current_folder(str(self.source_dir))
        resp = dlg.run()
        chosen = dlg.get_filename()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK and chosen:
            cand = importer.inspect_candidate(Path(chosen))
            if cand is None:
                self.lbl_status.set_text("El archivo seleccionado no es una mesa VPX, ROM ni Backglass válido.")
                return
            cand.selected = True
            self._run_import([cand])

    def _on_import_clicked(self, _btn: Gtk.Button) -> None:
        chosen = [c for c in self.candidates if c.selected]
        if chosen:
            self._run_import(chosen)

    def _run_import(self, chosen: List[importer.ImportCandidate]) -> None:
        if self.busy:
            return
        self.busy = True
        self.btn_import.set_sensitive(False)
        self.btn_scan.set_sensitive(False)
        self.btn_pick_file.set_sensitive(False)
        self.spinner.start()

        del_src = self.chk_delete.get_active()
        t_idx = self.cmb_target_table.get_active()
        target_dir = self.table_dirs[t_idx] if (0 <= t_idx < len(self.table_dirs)) else None

        def worker() -> None:
            installed_vpx: List[Path] = []
            extras_done = 0
            errors: List[str] = []
            for c in chosen:
                try:
                    if c.kind in ("vpx", "table_archive"):
                        vpxs = importer.import_table_file(
                            c.source_path,
                            core.DEFAULT_TABLES_DIR,
                            folder_name=c.suggested_folder or None,
                            delete_source=del_src,
                            log=lambda m: GLib.idle_add(self.lbl_status.set_text, m),
                        )
                        installed_vpx.extend(vpxs)
                        if vpxs:
                            target_dir_local = vpxs[0].parent
                            if target_dir is None:
                                non_local_target = target_dir_local
                            else:
                                non_local_target = target_dir
                    elif c.kind == "rom_zip":
                        dest_t = installed_vpx[0].parent if installed_vpx else target_dir
                        if dest_t is None:
                            raise RuntimeError("Selecciona primero una mesa destino para la ROM.")
                        importer.install_rom_zip(
                            c.source_path,
                            dest_t,
                            delete_source=del_src,
                            log=lambda m: GLib.idle_add(self.lbl_status.set_text, m),
                        )
                        extras_done += 1
                    elif c.kind == "b2s":
                        dest_t = installed_vpx[0].parent if installed_vpx else target_dir
                        if dest_t is None:
                            raise RuntimeError("Selecciona primero una mesa destino para el Backglass.")
                        importer.install_b2s_file(
                            c.source_path,
                            dest_t,
                            delete_source=del_src,
                            log=lambda m: GLib.idle_add(self.lbl_status.set_text, m),
                        )
                        extras_done += 1
                except Exception as exc:
                    errors.append(f"{c.source_path.name}: {exc}")
            GLib.idle_add(self._on_import_done, installed_vpx, extras_done, errors)

        threading.Thread(target=worker, daemon=True).start()

    def _on_import_done(self, installed_vpx: List[Path], extras_done: int, errors: List[str]) -> None:
        self.busy = False
        self.spinner.stop()
        self.btn_scan.set_sensitive(True)
        self.btn_pick_file.set_sensitive(True)
        self.rescan()

        if errors:
            self.lbl_status.set_text("Errores: " + " | ".join(errors))
            dlg = Gtk.MessageDialog(
                transient_for=self.parent_win,
                flags=0,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text="Error al importar algunos archivos",
            )
            dlg.format_secondary_text("\n".join(errors))
            dlg.run()
            dlg.destroy()
        else:
            self.lbl_status.set_text(
                f"Importación completada: {len(installed_vpx)} mesa(s) VPX, {extras_done} ROM/B2S."
            )

        if installed_vpx:
            self.on_table_installed(installed_vpx)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

class PinballManagerWindow(Gtk.Window):
    # ListStore columns:
    # 0: selected (bool)
    # 1: status_markup (str)
    # 2: display_name (str)
    # 3: rel_path (str)
    # 4: steam_str (str)
    # 5: col_str (str)
    # 6: ctrl_str (str)
    # 7: rot_str (str)
    # 8: art_str (str)
    # 9: entry_index (int)
    # 10: name_editable (bool)

    def __init__(self, initial_dir: Optional[Path] = None) -> None:
        super().__init__(title="Pinball Manager — VPinballX & Steam")
        self.set_default_size(1200, 740)
        self.set_position(Gtk.WindowPosition.CENTER)

        if core.VPINBALL_ICON.is_file():
            try:
                self.set_icon_from_file(str(core.VPINBALL_ICON))
            except Exception:
                pass

        self.cfg: Dict[str, str] = load_config()
        self.tables_dir: Path = initial_dir or load_saved_dir(self.cfg)
        self.entries: List[core.TableEntry] = []
        self.rom_states: Dict[str, romdet.RomStatus] = {}
        self._rom_scan_token = 0
        self.busy: bool = False

        self._apply_css()
        self._build_ui()
        self.rescan()
        GLib.timeout_add_seconds(3, self._refresh_steam_badge)

    def _apply_css(self) -> None:
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        screen = Gdk.Screen.get_default()
        if screen is not None:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # --- Header ---
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.get_style_context().add_class("header-box")
        root.pack_start(header, False, False, 0)

        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl_title = Gtk.Label(label="Pinball Manager (VPinballX + Steam Deck)", xalign=0)
        lbl_title.get_style_context().add_class("app-title")
        lbl_sub = Gtk.Label(
            label="Busca mesas VPX válidas, impórtalas y configúralas en Steam (portada, póster, colección Pinball, R4/R5 y rotación vertical)",
            xalign=0,
        )
        lbl_sub.get_style_context().add_class("app-subtitle")
        title_box.pack_start(lbl_title, False, False, 0)
        title_box.pack_start(lbl_sub, False, False, 0)
        header.pack_start(title_box, True, True, 0)

        self.btn_sgdb = Gtk.Button(label="API SteamGridDB...")
        self.btn_sgdb.set_tooltip_text(
            "Opcional: añade tu API key gratuita de steamgriddb.com para mejores portadas y pósters"
        )
        self.btn_sgdb.connect("clicked", self._on_configure_sgdb_key)
        header.pack_end(self.btn_sgdb, False, False, 0)

        self.btn_accounts = Gtk.Button(label="Cuentas webs...")
        self.btn_accounts.set_tooltip_text(
            "Tu usuario de VPUniverse y VPForums para descargar mesas y ROMs sin abrir el navegador"
        )
        self.btn_accounts.connect("clicked", lambda *_: self.open_accounts_dialog())
        header.pack_end(self.btn_accounts, False, False, 0)

        self.steam_badge = Gtk.Label(label="Steam: ...")
        self.steam_badge.set_valign(Gtk.Align.CENTER)
        header.pack_end(self.steam_badge, False, False, 0)
        self._refresh_steam_badge()

        # --- Notebook with 3 tabs ---
        self.notebook = Gtk.Notebook()
        self.notebook.connect("switch-page", self._on_tab_switched)
        root.pack_start(self.notebook, True, True, 0)

        # Tab 1: Installed tables & Steam setup
        tab1 = self._build_installed_tab()
        self.notebook.append_page(tab1, Gtk.Label(label="Mis mesas (Steam)"))

        # Tab 2: Online catalog search (VPSdb)
        self.catalog_tab = CatalogTab(self, self._on_external_tables_installed)
        self.notebook.append_page(self.catalog_tab, Gtk.Label(label="Buscar mesas (Online)"))

        # Tab 3: Local Downloads Auto-Importer
        self.importer_tab = ImporterTab(self, self._on_external_tables_installed)
        self.notebook.append_page(self.importer_tab, Gtk.Label(label="Importar de Descargas"))

    def _build_installed_tab(self) -> Gtk.Box:
        tab = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Folder selector bar
        folder_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        folder_bar.get_style_context().add_class("toolbar-box")
        tab.pack_start(folder_bar, False, False, 0)

        folder_bar.pack_start(Gtk.Label(label="Carpeta de mesas:"), False, False, 0)
        self.dir_entry = Gtk.Entry()
        self.dir_entry.set_text(str(self.tables_dir))
        self.dir_entry.connect("activate", lambda *_: self._on_dir_changed())
        folder_bar.pack_start(self.dir_entry, True, True, 0)

        self.btn_default_dir = Gtk.Button(label="Carpeta VPinballX")
        self.btn_default_dir.set_tooltip_text(str(core.DEFAULT_TABLES_DIR))
        self.btn_default_dir.connect("clicked", self._on_reset_default_dir)
        folder_bar.pack_start(self.btn_default_dir, False, False, 0)

        self.btn_browse = Gtk.Button(label="Elegir carpeta...")
        self.btn_browse.connect("clicked", self._on_choose_folder)
        folder_bar.pack_start(self.btn_browse, False, False, 0)

        self.btn_scan = Gtk.Button(label="Escanear")
        self.btn_scan.connect("clicked", lambda *_: self._on_dir_changed())
        folder_bar.pack_start(self.btn_scan, False, False, 0)

        # Selection & filter bar
        filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        filter_bar.get_style_context().add_class("toolbar-box")
        tab.pack_start(filter_bar, False, False, 0)

        self.lbl_summary = Gtk.Label(label="", xalign=0)
        self.lbl_summary.get_style_context().add_class("summary-label")
        filter_bar.pack_start(self.lbl_summary, True, True, 0)

        self.chk_show_existing = Gtk.CheckButton(label="Mostrar listas")
        self.chk_show_existing.set_active(True)
        self.chk_show_existing.connect("toggled", lambda *_: self._populate_store())
        filter_bar.pack_start(self.chk_show_existing, False, False, 4)

        self.btn_art = Gtk.Button(label="Imágenes...")
        self.btn_art.set_tooltip_text("Ver, descargar o elegir póster, portada horizontal, banner, logo e icono")
        self.btn_art.set_sensitive(False)
        self.btn_art.connect("clicked", self._on_edit_artwork_clicked)
        filter_bar.pack_start(self.btn_art, False, False, 0)

        btn_sel_new = Gtk.Button(label="Solo nuevas")
        btn_sel_new.connect("clicked", lambda *_: self._select_mode("new"))
        filter_bar.pack_start(btn_sel_new, False, False, 0)

        btn_sel_inc = Gtk.Button(label="Nuevas + incompletas")
        btn_sel_inc.connect("clicked", lambda *_: self._select_mode("missing"))
        filter_bar.pack_start(btn_sel_inc, False, False, 0)

        btn_sel_all = Gtk.Button(label="Todas")
        btn_sel_all.connect("clicked", lambda *_: self._select_mode("all"))
        filter_bar.pack_start(btn_sel_all, False, False, 0)

        btn_sel_none = Gtk.Button(label="Ninguna")
        btn_sel_none.connect("clicked", lambda *_: self._select_mode("none"))
        filter_bar.pack_start(btn_sel_none, False, False, 0)

        # Table TreeView
        self.store = Gtk.ListStore(bool, str, str, str, str, str, str, str, str, int, bool, str)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.set_grid_lines(Gtk.TreeViewGridLines.HORIZONTAL)
        self.tree.set_enable_search(True)
        self.tree.set_search_column(2)
        self.tree.get_selection().connect("changed", self._on_selection_changed)

        r_toggle = Gtk.CellRendererToggle()
        r_toggle.set_property("xpad", 8)
        r_toggle.connect("toggled", self._on_row_toggled)
        col_sel = Gtk.TreeViewColumn("Sel.", r_toggle, active=0)
        col_sel.set_fixed_width(50)
        self.tree.append_column(col_sel)

        r_status = Gtk.CellRendererText()
        col_status = Gtk.TreeViewColumn("Estado", r_status, markup=1)
        col_status.set_min_width(110)
        self.tree.append_column(col_status)

        r_name = Gtk.CellRendererText()
        r_name.set_property("ellipsize", Pango.EllipsizeMode.END)
        r_name.connect("edited", self._on_name_edited)
        col_name = Gtk.TreeViewColumn("Nombre en Steam (doble clic para editar)", r_name, text=2, editable=10)
        col_name.set_expand(True)
        col_name.set_min_width(220)
        self.tree.append_column(col_name)

        r_file = Gtk.CellRendererText()
        r_file.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
        r_file.set_property("foreground", "#9bb0c4")
        col_file = Gtk.TreeViewColumn("Archivo .vpx", r_file, text=3)
        col_file.set_expand(True)
        col_file.set_min_width(210)
        self.tree.append_column(col_file)

        for title, col_idx in [
            ("Steam", 4),
            ("Colección", 5),
            ("R4/R5", 6),
            ("Rotación", 7),
            ("Imágenes", 8),
        ]:
            r_flag = Gtk.CellRendererText()
            r_flag.set_property("xalign", 0.5)
            col_f = Gtk.TreeViewColumn(title, r_flag, markup=col_idx)
            col_f.set_min_width(76)
            col_f.set_alignment(0.5)
            self.tree.append_column(col_f)

        r_rom = Gtk.CellRendererText()
        col_rom = Gtk.TreeViewColumn("ROM", r_rom, markup=11)
        col_rom.set_min_width(96)
        self.tree.append_column(col_rom)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        tab.pack_start(scroll, True, True, 0)

        # Options & Action panel
        opt_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        opt_panel.get_style_context().add_class("options-box")
        tab.pack_start(opt_panel, False, False, 0)

        opt_grid = Gtk.Grid(column_spacing=20, row_spacing=4)
        opt_panel.pack_start(opt_grid, False, False, 0)

        self.chk_steam_col = Gtk.CheckButton(label='Añadir a Steam y colección "Pinball"')
        self.chk_steam_col.set_active(True)
        opt_grid.attach(self.chk_steam_col, 0, 0, 1, 1)

        self.chk_artwork = Gtk.CheckButton(label="Imágenes Steam (póster, portada, banner e icono)")
        self.chk_artwork.set_active(True)
        opt_grid.attach(self.chk_artwork, 1, 0, 1, 1)

        self.chk_controls = Gtk.CheckButton(label="Controles verticales (R4/R5 flippers)")
        self.chk_controls.set_active(True)
        opt_grid.attach(self.chk_controls, 2, 0, 1, 1)

        self.chk_rotation = Gtk.CheckButton(label="Rotación vertical y .ini")
        self.chk_rotation.set_active(True)
        opt_grid.attach(self.chk_rotation, 0, 1, 1, 1)

        self.chk_restart = Gtk.CheckButton(label="Cerrar y reabrir Steam automáticamente")
        self.chk_restart.set_active(True)
        opt_grid.attach(self.chk_restart, 1, 1, 2, 1)

        act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        opt_panel.pack_start(act_row, False, False, 0)

        self.spinner = Gtk.Spinner()
        act_row.pack_start(self.spinner, False, False, 0)

        self.lbl_hint = Gtk.Label(
            label="Consejo: selecciona una mesa y pulsa 'Imágenes...' para editar su póster/portada, o usa 'Buscar mesas' para añadir nuevas.",
            xalign=0,
        )
        self.lbl_hint.get_style_context().add_class("app-subtitle")
        act_row.pack_start(self.lbl_hint, True, True, 0)

        self.btn_fix_roms = Gtk.Button(label="Arreglar ROMs que faltan")
        self.btn_fix_roms.set_tooltip_text(
            "Instala la ROM exacta que pide cada mesa: la copia de otra mesa si ya la tienes "
            "o la descarga de VPForums/VPUniverse con tu cuenta"
        )
        self.btn_fix_roms.set_sensitive(False)
        self.btn_fix_roms.connect("clicked", self._on_fix_roms_clicked)
        act_row.pack_end(self.btn_fix_roms, False, False, 0)

        self.btn_apply = Gtk.Button(label="Aplicar a mesas seleccionadas")
        self.btn_apply.get_style_context().add_class("primary-btn")
        self.btn_apply.connect("clicked", self._on_apply_clicked)
        act_row.pack_end(self.btn_apply, False, False, 0)

        self.log_buf = Gtk.TextBuffer()
        log_view = Gtk.TextView(buffer=self.log_buf)
        log_view.set_editable(False)
        log_view.set_cursor_visible(False)
        log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        log_scroll = Gtk.ScrolledWindow()
        log_scroll.set_size_request(-1, 115)
        log_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        log_scroll.add(log_view)
        self.log_view = log_view
        opt_panel.pack_start(log_scroll, False, False, 0)

        return tab

    # ------------------------------------------------------------------
    # Tab coordination
    # ------------------------------------------------------------------

    def _on_tab_switched(self, _nb: Gtk.Notebook, _page: Gtk.Widget, page_num: int) -> None:
        if page_num == 1:
            self.catalog_tab.ensure_loaded()
        elif page_num == 2:
            self.importer_tab.rescan()

    def _on_external_tables_installed(self, installed_vpx: List[Path]) -> None:
        """Called after direct download or local import finishes: jump to Tab 1 & select new tables."""
        self.tables_dir = core.DEFAULT_TABLES_DIR
        self.dir_entry.set_text(str(self.tables_dir))
        self.rescan()
        resolved_new = set()
        for p in installed_vpx:
            try:
                resolved_new.add(p.resolve())
            except OSError:
                resolved_new.add(p)
        for e in self.entries:
            try:
                rp = e.vpx_path.resolve()
            except OSError:
                rp = e.vpx_path
            if rp in resolved_new:
                e.selected = True
        self._populate_store()
        self.notebook.set_current_page(0)
        self._log(
            f"Importadas {len(installed_vpx)} mesa(s) nuevas en {core.DEFAULT_TABLES_DIR}. "
            "Pulsa 'Aplicar a mesas seleccionadas' para añadirlas a Steam con sus imágenes."
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _log(self, msg: str) -> None:
        end_iter = self.log_buf.get_end_iter()
        self.log_buf.insert(end_iter, msg + "\n")
        mark = self.log_buf.create_mark(None, self.log_buf.get_end_iter(), False)
        self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 0.0)

    def _log_async(self, msg: str) -> None:
        GLib.idle_add(self._log, msg)

    def _refresh_steam_badge(self) -> bool:
        running = core.is_steam_running()
        ctx = self.steam_badge.get_style_context()
        ctx.remove_class("steam-badge-on")
        ctx.remove_class("steam-badge-off")
        if running:
            self.steam_badge.set_text("● Steam abierto")
            ctx.add_class("steam-badge-on")
        else:
            self.steam_badge.set_text("○ Steam cerrado")
            ctx.add_class("steam-badge-off")
        return True

    def _on_configure_sgdb_key(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.Dialog(
            title="API Key de SteamGridDB (opcional)",
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL,
            Gtk.ResponseType.CANCEL,
            "Guardar",
            Gtk.ResponseType.OK,
        )
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)

        lbl = Gtk.Label(
            label=(
                "Pinball Manager descarga imágenes automáticamente usando Steam Store, Wikipedia y los archivos locales.\n"
                "Si quieres las portadas y pósters comunitarios de SteamGridDB, pega tu API Key gratuita\n"
                "(consíguela en steamgriddb.com → Preferences → API):"
            ),
            xalign=0,
        )
        lbl.set_line_wrap(True)
        box.pack_start(lbl, False, False, 0)

        ent = Gtk.Entry()
        ent.set_width_chars(46)
        ent.set_text(self.cfg.get("steamgriddb_api_key", ""))
        ent.set_placeholder_text("Pega aquí tu SteamGridDB API Key (o déjalo vacío)")
        box.pack_start(ent, False, False, 0)

        dlg.show_all()
        resp = dlg.run()
        val = ent.get_text().strip()
        dlg.destroy()
        if resp == Gtk.ResponseType.OK:
            self.cfg["steamgriddb_api_key"] = val
            save_config(self.cfg)
            if val:
                self._log("API Key de SteamGridDB guardada.")
            else:
                self._log("API Key de SteamGridDB eliminada (se usarán fuentes públicas).")

    def open_accounts_dialog(self, highlight: Optional[List[str]] = None, reason: str = "") -> None:
        """Ask for VPUniverse / VPForums credentials, save them (chmod 600) and test the login."""
        dlg = Gtk.Dialog(
            title="Cuentas de VPUniverse y VPForums",
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL | Gtk.DialogFlags.DESTROY_WITH_PARENT,
        )
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Guardar y probar", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(10)
        box.set_border_width(14)

        lbl = Gtk.Label(
            label=(reason + "\n\n" if reason else "")
            + "Pinball Manager inicia sesión por ti para descargar mesas, ROMs y backglasses.\n"
            "Los datos se guardan solo en esta Steam Deck (credentials.json, permisos 600) y\n"
            "solo se envían a la web a la que pertenecen. Deja vacío para borrar una cuenta.",
            xalign=0,
        )
        lbl.set_line_wrap(True)
        box.pack_start(lbl, False, False, 0)

        creds = sites.load_credentials()
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        box.pack_start(grid, False, False, 0)
        entries: Dict[str, Tuple[Gtk.Entry, Gtk.Entry]] = {}
        first_focus: Optional[Gtk.Entry] = None
        for row, site in enumerate(sites.SUPPORTED_SITES):
            name_lbl = Gtk.Label(xalign=0)
            mark = " ⚠" if highlight and site in highlight else ""
            name_lbl.set_markup(f"<b>{site}</b>{mark}")
            e_user = Gtk.Entry()
            e_user.set_placeholder_text("Nombre de usuario" if site == "VPForums" else "Usuario o email")
            e_user.set_width_chars(24)
            e_user.set_text(creds.get(site, {}).get("user", ""))
            e_pass = Gtk.Entry()
            e_pass.set_placeholder_text("Contraseña")
            e_pass.set_visibility(False)
            e_pass.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            e_pass.set_width_chars(20)
            e_pass.set_text(creds.get(site, {}).get("password", ""))
            e_pass.set_activates_default(True)
            grid.attach(name_lbl, 0, row, 1, 1)
            grid.attach(e_user, 1, row, 1, 1)
            grid.attach(e_pass, 2, row, 1, 1)
            entries[site] = (e_user, e_pass)
            if first_focus is None and highlight and site in highlight:
                first_focus = e_user if not e_user.get_text() else e_pass

        show = Gtk.CheckButton(label="Mostrar contraseñas")
        show.connect("toggled", lambda b: [p.set_visibility(b.get_active()) for _u, p in entries.values()])
        box.pack_start(show, False, False, 0)

        dlg.show_all()
        if first_focus is not None:
            first_focus.grab_focus()
        resp = dlg.run()
        new_creds = {
            site: {"user": u.get_text().strip(), "password": p.get_text()}
            for site, (u, p) in entries.items()
        }
        dlg.destroy()
        if resp != Gtk.ResponseType.OK:
            return

        changed = [s for s in sites.SUPPORTED_SITES if new_creds.get(s) != creds.get(s)]
        sites.save_credentials(new_creds)
        to_test = [s for s in changed if new_creds[s]["user"] and new_creds[s]["password"]]
        if not to_test or reason:
            # Called right before a download: the download itself logs in, so don't race it.
            self._log("Cuentas guardadas.")
            return

        # Test logins with a modal "please wait" so the user knows if their password works
        # before starting a download.
        wait = Gtk.MessageDialog(
            transient_for=self, flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.NONE,
            text="Comprobando inicio de sesión...",
        )
        wait.format_secondary_text(", ".join(to_test))
        wait.show_all()
        results: List[str] = []

        def worker() -> None:
            for site in to_test:
                client = sites.client_for_site(site)
                try:
                    client.login(log=lambda _m: None)
                    ok = client.check_session()
                    results.append(f"✔ {site}: sesión iniciada" if ok else f"✘ {site}: la sesión no se mantuvo")
                except Exception as exc:  # noqa: BLE001
                    results.append(f"✘ {exc}")
            GLib.idle_add(done)

        def done() -> bool:
            wait.destroy()
            ok_all = all(r.startswith("✔") for r in results)
            for r in results:
                self._log(r)
            md = Gtk.MessageDialog(
                transient_for=self, flags=0,
                message_type=Gtk.MessageType.INFO if ok_all else Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.OK,
                text="Cuentas listas" if ok_all else "Problema al iniciar sesión",
            )
            md.format_secondary_text("\n".join(results))
            md.run()
            md.destroy()
            return False

        threading.Thread(target=worker, daemon=True).start()

    def _on_reset_default_dir(self, _btn: Gtk.Button) -> None:
        self.dir_entry.set_text(str(core.DEFAULT_TABLES_DIR))
        self._on_dir_changed()

    def _on_choose_folder(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Seleccionar carpeta con mesas .vpx",
            parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL,
            Gtk.ResponseType.CANCEL,
            "Seleccionar",
            Gtk.ResponseType.OK,
        )
        if self.tables_dir.is_dir():
            dialog.set_current_folder(str(self.tables_dir))
        resp = dialog.run()
        chosen = dialog.get_filename()
        dialog.destroy()
        if resp == Gtk.ResponseType.OK and chosen:
            self.dir_entry.set_text(chosen)
            self._on_dir_changed()

    def _on_dir_changed(self) -> None:
        p = Path(self.dir_entry.get_text().strip()).expanduser()
        if not p.is_dir():
            self._log(f"Error: la carpeta no existe: {p}")
            return
        self.tables_dir = p
        self.cfg["tables_dir"] = str(p)
        save_config(self.cfg)
        self.rescan()

    def rescan(self) -> None:
        self.entries = core.scan_tables(self.tables_dir)
        order = {"new": 0, "incomplete": 1, "ready": 2}
        self.entries.sort(key=lambda e: (order[e.status], e.display_name.lower()))
        self._populate_store()
        self._start_rom_scan()
        new_cnt = sum(1 for e in self.entries if e.status == "new")
        inc_cnt = sum(1 for e in self.entries if e.status == "incomplete")
        self._log(
            f"Escaneado {self.tables_dir}: {len(self.entries)} mesas "
            f"({new_cnt} nuevas, {inc_cnt} incompletas)."
        )

    @staticmethod
    def _fmt_flag(ok: bool) -> str:
        return '<span foreground="#a4d007"><b>✓</b></span>' if ok else '<span foreground="#e06c75">—</span>'

    @staticmethod
    def _fmt_art(artwork: art.TableArtworkStatus) -> str:
        if artwork.has_essential:
            return '<span foreground="#a4d007"><b>✓</b></span>'
        if artwork.present_count > 0:
            return f'<span foreground="#e5c07b"><b>{artwork.present_count}/4</b></span>'
        return '<span foreground="#e06c75">—</span>'

    @staticmethod
    def _fmt_status(status: str) -> str:
        if status == "new":
            return '<span foreground="#66c0f4"><b>★ Nueva</b></span>'
        if status == "incomplete":
            return '<span foreground="#e5c07b"><b>▲ Incompleta</b></span>'
        return '<span foreground="#a4d007">✓ Lista</span>'

    def _populate_store(self) -> None:
        self.store.clear()
        show_existing = self.chk_show_existing.get_active()
        for idx, e in enumerate(self.entries):
            if not show_existing and e.status == "ready":
                continue
            try:
                rel = str(e.vpx_path.relative_to(self.tables_dir))
            except ValueError:
                rel = str(e.vpx_path)
            self.store.append(
                [
                    e.selected,
                    self._fmt_status(e.status),
                    e.display_name,
                    rel,
                    self._fmt_flag(e.in_steam),
                    self._fmt_flag(e.in_collection),
                    self._fmt_flag(e.controls_ok),
                    self._fmt_flag(e.rotation_ok),
                    self._fmt_art(e.artwork),
                    idx,
                    not e.in_steam,
                    fmt_rom_status(self.rom_states.get(str(e.vpx_path))),
                ]
            )
        self._update_summary()
        self._on_selection_changed(self.tree.get_selection())

    # ------------------------------------------------------------------
    # ROM detection (background: first read of a big .vpx takes ~1 s, then cached)
    # ------------------------------------------------------------------

    def _start_rom_scan(self) -> None:
        self._rom_scan_token += 1
        tok = self._rom_scan_token
        vpxs = [e.vpx_path for e in self.entries]

        def worker() -> None:
            for v in vpxs:
                if tok != self._rom_scan_token:
                    return
                try:
                    st = romdet.rom_status(v)
                except Exception:  # noqa: BLE001
                    st = romdet.RomStatus(romdet.UNKNOWN)
                GLib.idle_add(self._on_rom_state, tok, str(v), st)
            GLib.idle_add(self._on_rom_scan_done, tok)

        threading.Thread(target=worker, daemon=True).start()

    def _on_rom_state(self, tok: int, key: str, st: romdet.RomStatus) -> bool:
        if tok != self._rom_scan_token:
            return False
        self.rom_states[key] = st
        for row in self.store:
            idx = row[9]
            if 0 <= idx < len(self.entries) and str(self.entries[idx].vpx_path) == key:
                row[11] = fmt_rom_status(st)
        return False

    def _on_rom_scan_done(self, tok: int) -> bool:
        if tok != self._rom_scan_token:
            return False
        missing = [s for s in self.rom_states.values() if s.status == romdet.MISSING]
        self.btn_fix_roms.set_label(
            f"Arreglar ROMs que faltan ({len(missing)})" if missing else "ROMs al día"
        )
        self.btn_fix_roms.set_sensitive((not self.busy) and bool(missing))
        if missing:
            self._log(
                f"⚠ {len(missing)} mesa(s) sin su ROM: "
                + ", ".join(sorted({s.rom for s in missing}))
                + ". Pulsa 'Arreglar ROMs que faltan'."
            )
        return False

    def _on_fix_roms_clicked(self, _btn: Gtk.Button) -> None:
        if self.busy:
            return
        vpxs = [e.vpx_path for e in self.entries
                if (st := self.rom_states.get(str(e.vpx_path))) and st.status == romdet.MISSING]
        if not vpxs:
            return
        releases = self.catalog_tab.all_releases or []
        if not releases:
            try:
                releases = catalog.load_cached_catalog()
            except Exception:  # noqa: BLE001
                releases = []
        self.busy = True
        self.btn_fix_roms.set_sensitive(False)
        self._set_controls_sensitive(False)
        self.spinner.start()
        self._log(f"Buscando {len(vpxs)} ROM(s)...")

        def worker() -> None:
            try:
                fixed, unresolved = fix_missing_roms(
                    vpxs, core.DEFAULT_TABLES_DIR, releases, log=self._log_async
                )
            except Exception as exc:  # noqa: BLE001
                fixed, unresolved = [], [str(exc)]
            GLib.idle_add(done, fixed, unresolved)

        def done(fixed: List[str], unresolved: List[str]) -> bool:
            self.busy = False
            self.spinner.stop()
            self._set_controls_sensitive(True)
            for f in fixed:
                self._log(f"✔ ROM {f}")
            for u in unresolved:
                self._log(f"✘ ROM {u}")
            if any("Faltan el usuario" in u for u in unresolved):
                self._log("Configura tus cuentas en 'Cuentas webs...' y vuelve a pulsar el botón.")
            self._start_rom_scan()
            return False

        threading.Thread(target=worker, daemon=True).start()

    def _update_summary(self) -> None:
        total = len(self.entries)
        new_cnt = sum(1 for e in self.entries if e.status == "new")
        inc_cnt = sum(1 for e in self.entries if e.status == "incomplete")
        ready_cnt = sum(1 for e in self.entries if e.status == "ready")
        sel_cnt = sum(1 for e in self.entries if e.selected)
        self.lbl_summary.set_text(
            f"Total: {total}   •   Nuevas: {new_cnt}   •   Incompletas: {inc_cnt}   •   Listas: {ready_cnt}   •   Seleccionadas: {sel_cnt}"
        )
        self.btn_apply.set_label(f"Aplicar a mesas seleccionadas ({sel_cnt})")
        self.btn_apply.set_sensitive((not self.busy) and sel_cnt > 0)

    def _get_focused_entry(self) -> Optional[core.TableEntry]:
        model, it = self.tree.get_selection().get_selected()
        if it is None:
            return None
        idx = model[it][9]
        if 0 <= idx < len(self.entries):
            return self.entries[idx]
        return None

    def _on_selection_changed(self, _selection: Gtk.TreeSelection) -> None:
        self.btn_art.set_sensitive((not self.busy) and (self._get_focused_entry() is not None))

    def _on_edit_artwork_clicked(self, _btn: Gtk.Button) -> None:
        entry = self._get_focused_entry()
        if entry is None:
            return
        paths = core.get_steam_paths()
        dlg = ArtworkDialog(
            parent=self,
            entry=entry,
            grid_dir=paths["grid_dir"],
            api_key=self.cfg.get("steamgriddb_api_key", ""),
            on_changed=self._populate_store,
        )
        dlg.run()
        modified = dlg.modified
        dlg.destroy()
        if modified:
            self.rescan()

    def _select_mode(self, mode: str) -> None:
        for e in self.entries:
            if mode == "new":
                e.selected = e.status == "new"
            elif mode == "missing":
                e.selected = e.status in ("new", "incomplete")
            elif mode == "all":
                e.selected = True
            else:
                e.selected = False
        self._populate_store()

    def _on_row_toggled(self, _renderer: Gtk.CellRendererToggle, path: str) -> None:
        row = self.store[path]
        new_val = not row[0]
        row[0] = new_val
        self.entries[row[9]].selected = new_val
        self._update_summary()

    def _on_name_edited(self, _renderer: Gtk.CellRendererText, path: str, new_text: str) -> None:
        cleaned = new_text.strip()
        if not cleaned:
            return
        row = self.store[path]
        entry = self.entries[row[9]]
        entry.display_name = cleaned
        entry.appid_u32, entry.appid_s32 = core.compute_shortcut_appid(
            core.quoted_vpinball_exe(), cleaned
        )
        paths = core.get_steam_paths()
        entry.artwork = art.inspect_table_artwork(paths["grid_dir"], entry.appid_u32)
        row[2] = cleaned
        row[8] = self._fmt_art(entry.artwork)

    def _set_controls_sensitive(self, enabled: bool) -> None:
        for w in (
            self.btn_scan,
            self.btn_browse,
            self.btn_default_dir,
            self.btn_sgdb,
            self.dir_entry,
            self.chk_steam_col,
            self.chk_artwork,
            self.chk_controls,
            self.chk_rotation,
            self.chk_restart,
        ):
            w.set_sensitive(enabled)
        self.btn_art.set_sensitive(enabled and (self._get_focused_entry() is not None))

    def _on_apply_clicked(self, _btn: Gtk.Button) -> None:
        selected = [e for e in self.entries if e.selected]
        if not selected:
            return

        self.busy = True
        self.btn_apply.set_sensitive(False)
        self._set_controls_sensitive(False)
        self.spinner.start()

        add_steam = self.chk_steam_col.get_active()
        do_art = self.chk_artwork.get_active()
        do_ctrl = self.chk_controls.get_active()
        do_rot = self.chk_rotation.get_active()
        do_restart = self.chk_restart.get_active()
        api_key = self.cfg.get("steamgriddb_api_key", "")

        self._log("—" * 55)
        self._log(f"Aplicando configuración a {len(selected)} mesa(s)...")

        def worker() -> None:
            try:
                result = core.apply_tables(
                    selected,
                    add_to_steam_and_collection=add_steam,
                    configure_artwork=do_art,
                    configure_controls=do_ctrl,
                    configure_rotation=do_rot,
                    auto_restart_steam=do_restart,
                    steamgriddb_api_key=api_key,
                    log=self._log_async,
                )
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
                self._log_async(f"ERROR: {exc}")
            GLib.idle_add(self._on_apply_done, result)

        threading.Thread(target=worker, daemon=True).start()

    def _on_apply_done(self, result: dict) -> None:
        self.busy = False
        self.spinner.stop()
        self._set_controls_sensitive(True)
        self._refresh_steam_badge()
        self.rescan()

        if result.get("ok"):
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.INFO,
                buttons=Gtk.ButtonsType.OK,
                text="Mesas configuradas correctamente",
            )
            dlg.format_secondary_text(
                f"Procesadas: {result.get('processed', 0)} mesa(s).\n"
                f"Accesos directos nuevos: {result.get('added_shortcuts', 0)}.\n"
                f"Imágenes de Steam guardadas: {result.get('art_files_written', 0)}.\n"
                f"Copia de seguridad: {result.get('backup_dir', '')}"
            )
            dlg.run()
            dlg.destroy()
        else:
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.OK,
                text="Error al aplicar cambios",
            )
            dlg.format_secondary_text(str(result.get("error", "Error desconocido")))
            dlg.run()
            dlg.destroy()


def main() -> None:
    initial_dir = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else None
    win = PinballManagerWindow(initial_dir=initial_dir)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
