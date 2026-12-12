#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$HOME/Applications/PinballManager"
TABLES_DIR="$HOME/Games/VPinballX/Tables"
STEAM_TEMPLATES_DIR="$HOME/.local/share/Steam/controller_base/templates"
DESKTOP_DIR="$HOME/.local/share/applications"
VPX_BIN="$HOME/Applications/VPinballX/VPinballX_BGFX"
VPX_ICON="$HOME/Applications/VPinballX/docs/img/VisualPinball.svg"

echo "==> Instalando Pinball Manager en $INSTALL_DIR..."
mkdir -p "$INSTALL_DIR/templates" "$TABLES_DIR" "$DESKTOP_DIR"

if [ "$SRC_DIR" != "$INSTALL_DIR" ]; then
    for f in pinball_manager.py pinball_core.py pinball_art.py pinball_catalog.py pinball_importer.py pinball_sites.py pinball_rom.py run.sh install.sh README.md INSTALAR_VPINBALLX.md; do
        if [ -f "$SRC_DIR/$f" ]; then
            cp -f "$SRC_DIR/$f" "$INSTALL_DIR/$f"
        fi
    done
    if [ -f "$SRC_DIR/templates/vpinballx_neptune_vertical.vdf" ]; then
        cp -f "$SRC_DIR/templates/vpinballx_neptune_vertical.vdf" "$INSTALL_DIR/templates/vpinballx_neptune_vertical.vdf"
    fi
fi

chmod +x "$INSTALL_DIR/run.sh" "$INSTALL_DIR/install.sh" "$INSTALL_DIR/"*.py

if [ -f "$INSTALL_DIR/templates/vpinballx_neptune_vertical.vdf" ]; then
    mkdir -p "$STEAM_TEMPLATES_DIR"
    cp -f "$INSTALL_DIR/templates/vpinballx_neptune_vertical.vdf" "$STEAM_TEMPLATES_DIR/vpinballx_neptune_vertical.vdf"
    echo "==> Plantilla de controles verticales (R4/R5) instalada en Steam."
fi

ICON_LINE="applications-games"
if [ -f "$VPX_ICON" ]; then
    ICON_LINE="$VPX_ICON"
fi

cat > "$DESKTOP_DIR/pinball-manager.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Pinball Manager
GenericName=Gestor de mesas VPinballX
Comment=Busca mesas VPX, impórtalas y añádelas a Steam con portada, póster, colección Pinball y controles verticales R4/R5
Exec=$INSTALL_DIR/run.sh
Path=$INSTALL_DIR
Icon=$ICON_LINE
Terminal=false
Categories=Game;Utility;
StartupNotify=true
EOF
chmod +x "$DESKTOP_DIR/pinball-manager.desktop"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi

echo ""
echo "¡Pinball Manager instalado correctamente!"
echo "  - Acceso directo en el menú de aplicaciones: Pinball Manager"
echo "  - Carpeta de mesas: $TABLES_DIR"
echo "  - Para abrirlo desde terminal: $INSTALL_DIR/run.sh"

if [ ! -x "$VPX_BIN" ]; then
    echo ""
    echo "AVISO: Aún no se ha detectado VPinballX en $VPX_BIN."
    echo "Sigue la guía $INSTALL_DIR/INSTALAR_VPINBALLX.md para instalar el juego base primero."
fi
