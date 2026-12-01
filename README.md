# Miku — Linux Desktop Cat Pet

An interactive, lightweight Linux desktop pet named **Miku**, powered by the extracted frames from your custom tabby cat sprite sheets (`cat_sheet_main.jpg`, `cat_sheet_walk.jpg`, `cat_sheet_stretch.jpg`) paired with custom rotary-gallop running & 5-stage jumping sprites (`cat_sheet_run_jump.jpg`) and Miku easter-egg sprites (`cat_sheet_miku.jpg`).

## Direct Downloads (No CLI Required)

- **Standalone Linux AppImage (Zero dependencies, no Python needed):**
  [Download Miku-x86_64.AppImage](https://github.com/GurjotSingh1105/miku/releases/latest/download/Miku-x86_64.AppImage)
  *(Right-click → **Properties** → **Executable as Program** → Double-click to run!)*
- **Portable Linux Bundle (`.tar.gz`, preserves executable permissions):**
  [Download miku-linux-x86_64.tar.gz](https://github.com/GurjotSingh1105/miku/releases/latest/download/miku-linux-x86_64.tar.gz)
  *(Extract and double-click `start-miku.sh` or `miku`.)*
- **Direct Source Archive (`.zip`):**
  [Download Source ZIP](https://github.com/GurjotSingh1105/miku/archive/refs/heads/main.zip) | [Download Source TAR.GZ](https://github.com/GurjotSingh1105/miku/archive/refs/heads/main.tar.gz)

## Features

- **Transparent, Borderless, Always-On-Top & Non-Intrusive**
  - No visible window borders, no title bar, and hidden from taskbars and alt-tab switchers (`SkipTaskbar` / `SkipPager` / `Sticky`).
  - Never steals keyboard focus (`WindowDoesNotAcceptFocus` on Qt/X11; `KeyboardMode.NONE` on Wayland `wlr-layer-shell`).
  - **Pixel-accurate click-through**: X11 `ShapeInput` (`XShapeCombineRectangles`) and Wayland `input_shape_combine_region` restrict mouse input strictly to the cat's silhouette—clicking anywhere around the cat passes directly through to your apps.
- **Lifelike Cat Behaviors & Smooth Transitions**
  - **Walks & Roams**: Smoothly accelerates/decelerates across the taskbar or anywhere across your screen (`Full Screen + Taskbar` or `Taskbar Only`).
  - **Runs**: 4-frame rotary gallop with trot bridge transitions and subtle stride bounce.
  - **Jumps**: 5-stage coiled crouch → launch → airborne stretch → descent → cushioned landing with parabolic gravity physics.
  - **Sleeps on the Taskbar**: Automatically detects your taskbar/panel edge (`availableGeometry` / `_NET_WORKAREA`), settles into a loaf → sleepy `Zzz` → curled or stretched sleep with gentle breathing and floating `z`/`Z` particles.
  - **Stretches & Plays**: Morning stretches after naps, rolling on its back batting a bouncing red yarn ball, grooming its paw, looking up at your cursor, and turning its head to watch you work.
  - **Mouse Cursor Chase**: Watches your cursor or chases it to a respectful side offset so it never sits directly on top of your click target.
  - **Interactive Clicks, Drag & Miku Easter Eggs**:
    - **Single click**: Happy smile (`^_^`) or paw wave + floating `♥` particles (and occasional soft whispers like `mew~` or `purr...`).
    - **Double click**: Rolls over to play with the red yarn ball.
    - **Rapid poking (4+ clicks)**: Annoyed `💢` reaction, then turns away or sprints off.
    - **Drag & drop**: Pick Miku up mid-air and drop her back onto your taskbar.
    - **"Call 'Miku!' ♪" & `39` Easter Egg**: Call Miku from the tray/right-click menu to have her bound over and greet you; petting Miku tracks your pet count and triggers a special **`39` ("Mi-ku") ♪** musical celebration every 39th pet (and on March 9!).
    - **Right-click / System Tray Icon**: Quick menu showing Miku's current mood, actions, roam mode, cursor behavior, size (`0.75x`–`1.6x`), calm mode, pause/hide, and quit.

## Quick Setup on Linux

### 1. X11 (XFCE, KDE X11, Cinnamon, MATE, i3, Openbox, GNOME X11) or XWayland

```bash
cd linux-cat-pet
chmod +x install.sh run.sh
./install.sh
./run.sh
```

Or run manually in any Python 3.10+ environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install PySide6
python3 -m cat_pet.main
```

*(System packages also work out of the box, e.g. `sudo apt install python3-pyqt6` or `sudo pacman -S pyside6`.)*

### 2. Native Wayland (Hyprland, Sway, Labwc, Wayfire, KDE Plasma Wayland)

Install GTK3 + `gtk-layer-shell` introspection bindings:

- **Arch**: `sudo pacman -S python-gobject gtk3 gtk-layer-shell`
- **Ubuntu / Debian**: `sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1`
- **Fedora**: `sudo dnf install python3-gobject gtk3 gtk-layer-shell`

Then launch with auto-detection (or force native Wayland):

```bash
./run.sh
# or explicitly:
python3 -m cat_pet.main --backend wayland
```

> **Note for GNOME Wayland**: GNOME Shell (Mutter) does not implement `wlr-layer-shell` and restricts unprivileged Wayland clients from positioning themselves globally. `run.sh` automatically selects `QT_QPA_PLATFORM=xcb` (XWayland); if GNOME keeps XWayland windows behind native windows, right-clicking your desktop/window rule or running an X11 session gives full always-on-top behavior.

## CLI Options

```bash
python3 -m cat_pet.main --scale 1.2 --roam fullscreen --cursor-mode playful
python3 -m cat_pet.main --roam taskbar --calm
python3 -m cat_pet.main --debug-hud
```

## Re-Extracting Sprites

All 57 cleaned RGBA frames are pre-extracted in `assets/frames/` with `manifest.json`. To re-generate them from `assets/sources/` (requires `Pillow`, `numpy`, `scipy`):

```bash
python3 tools/extract_sprites.py
```
