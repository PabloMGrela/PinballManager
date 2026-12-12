# Cómo instalar Visual Pinball X (VPinballX 10.9 BGFX) en Steam Deck

Esta guía explica paso a paso cómo instalar el juego base (**Visual Pinball X Standalone**) en **Steam Deck (SteamOS)** en la ruta exacta que espera **Pinball Manager**, listo para jugar mesas `.vpx` en **modo vertical** con los flippers en **R4 / R5**.

---

## 1. Requisitos previos
- Una **Steam Deck** en **Modo Escritorio** (*Desktop Mode*: botón `STEAM` → *Inicio/Apagado* → *Cambiar a escritorio*).
- Conexión a internet.
- Haber iniciado sesión en **Steam** al menos una vez.

---

## 2. Descargar VPinballX 10.9 (BGFX Linux 64-bit)

1. Abre el navegador en Modo Escritorio y entra en las releases oficiales de Visual Pinball X:
   **https://github.com/vpinball/vpinball/releases**
2. Busca la versión **10.9** (Beta / Pre-release o superior) y descarga el paquete para **Linux x64 BGFX** (por ejemplo: `VPinballX_BGFX-10.9.x-...-linux-x64-Release.zip` o `.tar.gz`).
   > **Importante:** elige la variante **BGFX** para **Linux x64** (`VPinballX_BGFX`). Incluye de serie los plugins nativos de **PinMAME**, **FlexDMD**, **B2S**, **AltSound**, **Serum** y **PUP**.

---

## 3. Extraer VPinballX en la carpeta correcta

Pinball Manager busca el ejecutable en `~/Applications/VPinballX/VPinballX_BGFX` y tus mesas en `~/Games/VPinballX/Tables`.

Abre **Konsole** (terminal) y ejecuta:

```bash
# Crear las carpetas base
mkdir -p ~/Applications/VPinballX ~/Games/VPinballX/Tables
```

Ahora extrae el archivo descargado dentro de `~/Applications/VPinballX`:

- **Si descargaste un `.zip`:**
  ```bash
  unzip ~/Downloads/VPinballX_BGFX*linux-x64*.zip -d ~/Applications/VPinballX
  ```
- **Si descargaste un `.tar.gz`:**
  ```bash
  tar -xzf ~/Downloads/VPinballX_BGFX*linux-x64*.tar.gz -C ~/Applications/VPinballX
  ```

> **Comprobación rápida:** si al descomprimir se creó una subcarpeta intermedia (por ejemplo `~/Applications/VPinballX/VPinballX_BGFX-.../`), mueve su contenido directamente a `~/Applications/VPinballX/` para que el ejecutable quede exactamente en:
>
> `~/Applications/VPinballX/VPinballX_BGFX`

Dale permiso de ejecución y verifica que arranca:

```bash
chmod +x ~/Applications/VPinballX/VPinballX_BGFX
~/Applications/VPinballX/VPinballX_BGFX -v
```

---

## 4. Generar el archivo de configuración inicial (`VPinballX.ini`)

Ejecuta VPinballX una primera vez (puedes cerrarlo en cuanto abra) para que cree su archivo de configuración en `~/.local/share/VPinballX/10.9/VPinballX.ini`:

```bash
~/Applications/VPinballX/VPinballX_BGFX
```

También puedes crear el acceso directo de escritorio (opcional):

```bash
cat > ~/.local/share/applications/VPinballX.desktop <<EOF
[Desktop Entry]
Type=Application
Name=Visual Pinball X
Comment=Visual Pinball X 10.9 (BGFX)
Exec=$HOME/Applications/VPinballX/VPinballX_BGFX %f
Path=$HOME/Applications/VPinballX
Icon=$HOME/Applications/VPinballX/docs/img/VisualPinball.svg
Terminal=false
Categories=Game;
StartupNotify=true
EOF
chmod +x ~/.local/share/applications/VPinballX.desktop
```

---

## 5. Estructura recomendada de carpetas para mesas

Cada mesa funciona mejor en su propia subcarpeta dentro de `~/Games/VPinballX/Tables/`:

```text
~/Games/VPinballX/Tables/
└── Medieval Madness (Williams 1997)/
    ├── Medieval Madness (Williams 1997).vpx      ← Archivo de la mesa
    ├── Medieval Madness (Williams 1997).ini      ← Rotación vertical (lo crea Pinball Manager)
    ├── Medieval Madness (Williams 1997).directB2S ← Backglass (opcional)
    └── pinmame/
        └── roms/
            └── mm_109c.zip                       ← ROM PinMAME sin descomprimir (si la mesa usa ROM)
```

- **Mesas con ROM (Williams, Bally, Stern, Sega, Data East, Gottlieb...)**: la ROM siempre se deja en formato `.zip` (sin descomprimir) dentro de `pinmame/roms/` de la carpeta de la mesa (o en `~/.pinmame/roms/` para compartirlas entre mesas).
- **Mesas Originales (sin ROM)**: no necesitan carpeta `pinmame/roms/`.
- **Mesas con PuP-Pack**: si la mesa requiere vídeos PuP, la carpeta del PuP-Pack va en `pupvideos/<NombreJuego>/` dentro de la carpeta de la mesa.

> **Consejo:** no necesitas organizar esto a mano. La pestaña **Importar de Descargas** de **Pinball Manager** detecta archivos `.vpx`, `.zip`, `.7z`, `.rar`, ROMs y `.directB2S` y los coloca automáticamente en esta estructura.

---

## 6. Configuración de modo vertical y controles (automático con Pinball Manager)

Cuando ejecutes **Pinball Manager** y apliques tus mesas, configurará automáticamente:

1. **`VPinballX.ini` global en modo vertical / cabinet**:
   - `BGSet = 1`
   - `CabinetAutofitMode = 2`
   - `CabinetAutofitPos = 0.05`
   - `ScoreViewOutput = 2` (muestra el marcador DMD integrado en pantalla)
   - `ViewCabMode = 2` y `ViewCabRotation = 0.0`
2. **Archivo `.ini` por mesa** para que la cámara se muestre en vertical sin conflictos.
3. **Plantilla de mando vertical en Steam Input** (`Pinball Vertical (R4/R5 Flippers)`):
   - Al sujetar la Steam Deck en vertical, **R4** actúa como **Flipper derecho (R1)** y **R5** como **Flipper izquierdo (L1)**, manteniendo además el resto de botones estándar:
     - **L1 / L2 / R5**: Flipper izquierdo
     - **R1 / R2 / R4**: Flipper derecho
     - **B** o **Stick derecho**: Lanzar bola (*Plunger*)
     - **X**: Insertar moneda (*Credit*)
     - **Start (☰)**: Iniciar partida
     - **Stick izquierdo**: Empujón (*Nudge*)
     - **Select / R3**: Menú en juego de VPinballX (*LiveUI* para ajustar volumen, cámara o salir)

---

## 7. Siguiente paso: instalar Pinball Manager

Una vez instalado VPinballX, abre `README.md` y ejecuta `./install.sh` dentro de la carpeta de **Pinball Manager**.
