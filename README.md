# Pinball Manager (VPinballX + Steam Deck)

Aplicación gráfica ligera (GTK3 + Python) para **Steam Deck** que automatiza todo el flujo de gestión de mesas **Visual Pinball X (`.vpx`)** en Steam:

- **Añade mesas a Steam** como juegos que no son de Steam y las agrupa automáticamente en la colección **Pinball**.
- **Descarga y ajusta las imágenes de Steam** automáticamente en `config/grid/`:
  - **Póster vertical** (`600×900`, `{appid}p.png`)
  - **Portada horizontal** (`920×430`, `{appid}.png`)
  - **Banner / Hero** (`1920×620`, `{appid}_hero.png`)
  - **Logo transparente** (`{appid}_logo.png`)
  - **Icono** (`256×256`, `{appid}_icon.png`, vinculado también en `shortcuts.vdf`)
- **Configura la rotación vertical** global y el `.ini` de cada mesa para jugar en vertical en Steam Deck.
- **Aplica automáticamente la plantilla de controles verticales (R4/R5 flippers)** en Steam Input.
- **Buscador online integrado (VPSdb)** para buscar mesas de VPUniverse, VPForums, Pinball Nirvana y GitHub filtrando únicamente formatos **VPX válidos**, con avisos de ROM / PuP-Pack.
- **Importador inteligente desde `~/Downloads`** que filtra y descomprime `.vpx`, `.zip`, `.7z`, `.rar`, ROMs PinMAME y `.directB2S` directamente en `~/Games/VPinballX/Tables/`.
- **Copia de seguridad automática** antes de modificar cualquier archivo de Steam (`backups/`).

---

## 1. Requisitos

1. Tener instalado **VPinballX 10.9 (BGFX)** siguiendo [INSTALAR_VPINBALLX.md](INSTALAR_VPINBALLX.md).
2. SteamOS (Steam Deck) ya trae todo lo necesario de serie (`python3`, `GTK3`, `GdkPixbuf`, `7z`, `unzip`, `unrar`). No hace falta instalar paquetes con `pip`.

---

## 2. Instalación

En tu Steam Deck (Modo Escritorio), abre **Konsole** y ejecuta:

```bash
git clone https://github.com/PabloMGrela/PinballManager.git
cd PinballManager
./install.sh
```

(O descarga el zip desde GitHub → *Code → Download ZIP*, descomprímelo y ejecuta `./install.sh` dentro de la carpeta.)

El instalador hace automáticamente:
- Copia la aplicación en `~/Applications/PinballManager`.
- Instala la plantilla de controles verticales (`vpinballx_neptune_vertical.vdf`) en Steam.
- Crea la carpeta `~/Games/VPinballX/Tables` si no existe.
- Añade **Pinball Manager** al menú de aplicaciones de SteamOS.

También puedes lanzarlo en cualquier momento desde terminal con:

```bash
~/Applications/PinballManager/run.sh
```

---

## 3. Cómo usarlo

### Pestaña 1: *Mis mesas (Steam)*
- Muestra todas las mesas `.vpx` detectadas y su estado (**Nueva**, **Incompleta** o **Lista**) con columnas para **Steam**, **Colección**, **R4/R5**, **Rotación** e **Imágenes**.
- Puedes hacer **doble clic en el nombre** de una mesa nueva para editar cómo aparecerá en Steam.
- Marca las mesas (o usa **Solo nuevas** / **Nuevas + incompletas**) y pulsa **Aplicar a mesas seleccionadas**.
  - Si Steam está abierto y la casilla de reinicio automático está marcada, lo cerrará de forma segura, aplicará los cambios y volverá a abrirlo.
- Selecciona cualquier mesa y pulsa **Imágenes...** para ver sus 5 huecos de arte de Steam, descargarlas de nuevo o elegir imágenes locales (o generar los 4 formatos esenciales a partir de una sola imagen).
- **Opcional — API Key de SteamGridDB**: sin clave ya descarga imágenes desde Steam Store, Wikipedia y los archivos locales/B2S de la mesa. Si quieres las portadas y pósters comunitarios de SteamGridDB, pulsa **API SteamGridDB...** arriba a la derecha y pega tu clave gratuita de `steamgriddb.com → Preferences → API`.

### ROMs: cómo sabe qué mesa necesita cuál
- Las mesas que usan PinMAME llaman a `LoadVPM` en su script y dicen el nombre exacto de la ROM en `cGameName = "ij_l7"`. Pinball Manager lee eso directamente del `.vpx` (los originales que solo usan `cGameName` para guardar récords se ignoran).
- La columna **ROM** de *Mis mesas* muestra `✓ ij_l7` (instalada), `✘ mm_109c` (falta) o `No usa`.
- **Arreglar ROMs que faltan** instala la ROM exacta: primero la copia de otra mesa tuya que ya la tenga y si no, la baja de VPForums/VPUniverse con tu cuenta.
- En el buscador: **ROM** = VPSdb lista ROMs, **ROM?** = mesa de estado sólido sin ROM en VPSdb (se comprueba al descargar), **Sin ROM** = electromecánica u original.
- Desde terminal: `python3 pinball_rom.py` lista el estado de ROM de todas tus mesas.

### Pestaña 2: *Buscar mesas (Online)*
- Carga y cachea el catálogo de **VPSdb** (*Virtual Pinball Spreadsheet*).
- Filtra automáticamente **Solo VPX válidos** y oculta enlaces rotos.
- Puedes filtrar por web (**VPUniverse**, **VPForums**, **Pinball Nirvana**, **GitHub**, **Descarga directa**), **Solo VPW**, **Sin PuP-Pack** o **Sin ROM**.
- Pulsa **Descargar e instalar**: baja la mesa, la **ROM exacta que pide su script** y su **backglass** y lo instala todo en `~/Games/VPinballX/Tables/<Mesa>/` sin abrir el navegador.
  - Funciona con enlaces directos (GitHub, archive.org…) y con **VPUniverse** y **VPForums** usando tu cuenta.
  - La primera vez te pedirá tu usuario y contraseña de esas webs (también desde **Cuentas webs...** arriba a la derecha). Se guardan solo en tu Deck, en `credentials.json` con permisos `600`, y las cookies de sesión en `cache/cookies.txt`. **No compartas esos dos archivos ni los metas en el zip.**
  - Los botones **ROM** y **Backglass** bajan solo ese extra a la carpeta de la mesa ya instalada.
  - **Abrir en la web** sigue disponible para Pinball Nirvana, Mega, Drive o si una web cambia.
  - Si tu cuenta tiene verificación en dos pasos (2FA), el login automático no funcionará.

### Pestaña 3: *Importar de Descargas*
- Escanea `~/Downloads` mostrando solo archivos válidos de pinball (`.vpx`, `.zip`/`.7z`/`.rar` con `.vpx`, ROMs PinMAME `.zip` y `.directB2S`).
- Pulsa **Importar seleccionados a VPinballX**: coloca cada mesa en su carpeta dentro de `~/Games/VPinballX/Tables/`, coloca las ROMs en `pinmame/roms/` y salta a **Mis mesas (Steam)** dejándolas marcadas para aplicarlas en 1 clic.

---

## 4. Uso por línea de comandos (opcional)

```bash
# Ver estado de todas las mesas
python3 ~/Applications/PinballManager/pinball_core.py --scan

# Añadir y configurar solo mesas nuevas
python3 ~/Applications/PinballManager/pinball_core.py --apply-new

# Verificar y reparar todas las mesas (incluyendo imágenes faltantes)
python3 ~/Applications/PinballManager/pinball_core.py --fix-all

# Descargas con tu cuenta de VPUniverse / VPForums
python3 ~/Applications/PinballManager/pinball_sites.py --status
python3 ~/Applications/PinballManager/pinball_sites.py --download "https://vpuniverse.com/files/file/..." --dest ~/Downloads
```

---

## 5. Solución de problemas

- **No aparecen las portadas nuevas en Steam**: asegúrate de reiniciar Steam (o dejar marcada la opción *Cerrar y reabrir Steam automáticamente*).
- **Una mesa clásica no arranca o pide ROM**: comprueba que su `.zip` de ROM esté (sin descomprimir) dentro de `~/Games/VPinballX/Tables/<TuMesa>/pinmame/roms/`.
- **Una mesa pide PuP-Pack**: algunas mesas originales usan vídeos externos de PinUP Player (`pupvideos/`). Si no quieres instalar packs grandes, activa el filtro **Sin PuP-Pack** en el buscador.
- **Restaurar cambios de Steam**: cada vez que pulsas *Aplicar*, se guarda una copia completa de `shortcuts.vdf`, `localconfig.vdf`, `VPinballX.ini` y los `configset_*.vdf` en `~/Applications/PinballManager/backups/<fecha>/`.

---

## 6. Privacidad y aviso legal

- Tus credenciales de VPUniverse/VPForums (`credentials.json`), cookies (`cache/`), configuración (`config.json`) y copias de seguridad de Steam (`backups/`) se quedan en tu Deck y están excluidas del repositorio en `.gitignore`.
- Pinball Manager no incluye mesas, ROMs ni backglasses: solo descarga lo que tú eliges desde webs a las que tienes acceso con tu cuenta. Respeta las condiciones de cada web y los derechos de las ROMs.
- Proyecto no oficial, sin relación con Visual Pinball, VPUniverse, VPForums, VPSdb, SteamGridDB ni Valve.

## Licencia

[MIT](LICENSE)
