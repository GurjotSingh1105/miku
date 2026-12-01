# Miku — Linux Desktop Cat Pet

An interactive, lightweight Linux desktop pet named **Miku**, powered by the extracted frames from your custom tabby cat sprite sheets (`cat_sheet_main.jpg`, `cat_sheet_walk.jpg`, `cat_sheet_stretch.jpg`) paired with custom rotary-gallop running & 5-stage jumping sprites (`cat_sheet_run_jump.jpg`) and Miku easter-egg sprites (`cat_sheet_miku.jpg`).

## Direct Downloads (No CLI Required)

- **Standalone Linux AppImage (Zero dependencies, no Python needed):**
  - x86_64: [Download Miku-x86_64.AppImage](https://github.com/GurjotSingh1105/miku/releases/latest/download/Miku-x86_64.AppImage)
  - ARM64 (`aarch64`): [Download Miku-aarch64.AppImage](https://github.com/GurjotSingh1105/miku/releases/latest/download/Miku-aarch64.AppImage)
  *(Right-click → **Properties** → **Executable as Program** → Double-click to run!)*
- **Portable Linux Bundle (`.tar.gz`, preserves executable permissions):**
  - x86_64: [Download miku-linux-x86_64.tar.gz](https://github.com/GurjotSingh1105/miku/releases/latest/download/miku-linux-x86_64.tar.gz)
  - ARM64 (`aarch64`): [Download miku-linux-aarch64.tar.gz](https://github.com/GurjotSingh1105/miku/releases/latest/download/miku-linux-aarch64.tar.gz)
  *(Extract and double-click `start-miku.sh` or `miku`.)*
- **Direct Source Archive (`.zip`):**
  [Download Source ZIP](https://github.com/GurjotSingh1105/miku/archive/refs/heads/main.zip) | [Download Source TAR.GZ](https://github.com/GurjotSingh1105/miku/archive/refs/heads/main.tar.gz)

## Features

- **Transparent, Borderless, Always-On-Top & Non-Intrusive**
  - No visible window borders, no title bar, and hidden from taskbars and alt-tab switchers (`SkipTaskbar` / `SkipPager` / `Sticky`).
  - Never steals keyboard focus (`WindowDoesNotAcceptFocus` on Qt/X11; `KeyboardMode.NONE` on Wayland `wlr-layer-shell`).
  - **Pixel-accurate click-through**: X11 `ShapeInput` (`XShapeCombineRectangles`) and Wayland `input_shape_combine_region` restrict mouse input strictly to the cat's silhouette—clicking anywhere around the cat passes directly through to your apps.
- **Lifelike Cat Behaviors & Smooth Transitions**
  - **Multi-Monitor Roaming & Taskbar Napping**: Walks, runs, and leaps across multiple displays with per-monitor taskbar heights (`availableGeometry` / `_NET_WORKAREA`), settling into curled or stretched naps with floating `z`/`Z` particles.
  - **Active Window Perching**: Jumps onto the top edge of focused windows (`Perch on Windows`) on X11, Hyprland, Sway, or GNOME Wayland (with the optional companion extension) and drops smoothly if the window moves or closes.
  - **Throwable Red Yarn Ball & Plays**: Click **Toss Red Yarn Ball 🧶** (or `--toss-ball`) to send a bouncing yarn ball across your screen for Miku to chase and bat, or double-click Miku to play.
  - **Cursor Head Tracking & Smart Chase**: Smoothly turns her head to watch your pointer (`Head Tracks Cursor`) or chases it to a polite side offset so she never blocks your clicks.
  - **MPRIS Music Sync & Gentle Cat Sounds**: Reacts with floating teal `♪` notes when your music player is playing (`Music Reactive`), and plays soft synthesized purrs, meows, chirps, and `39` chimes via `pw-play` / `paplay` / `aplay` (adjustable or mutable anytime in **Sound Effects**).
  - **Pomodoro Stretch Breaks & Time-of-Day Rhythm**: Optional `25 min` / `45 min` **Pomodoro Stretch** reminders (`--pomodoro`), livelier morning stretches, and sleepier late-night naps.
  - **Interactive Clicks, Drag & Miku Easter Eggs**:
    - **Single click**: Happy smile (`^_^`) or paw wave + floating `♥` particles (and soft whispers like `mew~` or `purr...`).
    - **Rapid poking (5+ clicks)**: Annoyed `💢` reaction, then turns away or sprints off.
    - **Drag & drop**: Pick Miku up mid-air and drop her onto a taskbar or window titlebar.
    - **"Call 'Miku!' ♪" & `39` Easter Eggs**: Call Miku from the menu or hotkey (`--call`) to have her bound over; petting Miku triggers a mini `Miku~ ♪` chime every 9th pet and the full **`39` ("Mi-ku") ♪** celebration every 39th pet (and on March 9!).
  - **Right-Click / System Tray Menu & Auto-Start**:
    - Quick access to mood, pet count, actions, roam/cursor/size/behavior toggles, **Pomodoro Stretch**, **Sound Effects**, **Check for Updates...**, **Pause / Hide Cat**, and **Quit**.
    - **Launch on Login (Autostart)**: Enable **Launch on Login (Autostart)** directly in Miku's right-click or system tray menu so she comes back automatically after reboot or shutdown!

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

Install GTK3 + `gtk-layer-shell` introspection bindings (and optionally `libayatana-appindicator` for the Wayland system tray icon):

- **Arch**: `sudo pacman -S python-gobject gtk3 gtk-layer-shell libayatana-appindicator`
- **Ubuntu / Debian**: `sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-gtklayershell-0.1 gir1.2-ayatanaappindicator3-0.1`
- **Fedora**: `sudo dnf install python3-gobject gtk3 gtk-layer-shell libayatana-appindicator-gtk3`

Then launch with auto-detection (or force native Wayland):

```bash
./run.sh
# or explicitly:
python3 -m cat_pet.main --backend wayland
```

### 3. Optional GNOME Shell Wayland Companion Extension

GNOME Shell (Mutter) does not implement `wlr-layer-shell` and isolates XWayland windows from global cursor/active-window queries. To enable always-on-top/sticky hints, cursor tracking, and active window perching on GNOME Wayland (45–48), install the optional companion extension in [gnome-extension/miku-companion@gurjotsingh1105.github/README.md](gnome-extension/miku-companion@gurjotsingh1105.github/README.md):

```bash
mkdir -p ~/.local/share/gnome-shell/extensions && cp -r gnome-extension/miku-companion@gurjotsingh1105.github ~/.local/share/gnome-shell/extensions/
# Log out & back in on Wayland, then:
gnome-extensions enable miku-companion@gurjotsingh1105.github
```

## CLI Options & Hotkey IPC

```bash
python3 -m cat_pet.main --scale 1.2 --roam fullscreen --cursor-mode playful
python3 -m cat_pet.main --roam taskbar --calm --sound --pomodoro 25
python3 -m cat_pet.main --debug-hud
```

Trigger actions on a running Miku instance via UNIX socket IPC (great for desktop global shortcuts), or start Miku with the action queued:

```bash
python3 -m cat_pet.main --call       # Call Miku to your cursor
python3 -m cat_pet.main --toss-ball  # Toss a bouncy red yarn ball
python3 -m cat_pet.main --jam        # Trigger Miku 39 ♪ celebration
python3 -m cat_pet.main --stretch    # Make Miku stretch
```

## Re-Extracting Sprites

All 57 cleaned RGBA frames are pre-extracted in `assets/frames/` with `manifest.json`. To re-generate them from `assets/sources/` (requires `Pillow`, `numpy`, `scipy`):

```bash
python3 tools/extract_sprites.py
```
