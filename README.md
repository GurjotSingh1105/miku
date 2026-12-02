# Miku — Desktop Cat Pet (Linux & Windows)

An interactive, lightweight desktop pet named **Miku** for Linux (X11 & Wayland) and Windows 10/11, powered by the extracted frames from your custom tabby cat sprite sheets (`cat_sheet_main.jpg`, `cat_sheet_walk.jpg`, `cat_sheet_stretch.jpg`) paired with custom rotary-gallop running & 5-stage jumping sprites (`cat_sheet_run_jump.jpg`) and Miku easter-egg sprites (`cat_sheet_miku.jpg`).

## Direct Downloads (No CLI Required)

- **Windows Portable Bundle (`.zip`, x86_64, zero Python needed):**
  - x86_64: [Download miku-windows-x86_64.zip](https://github.com/GurjotSingh1105/miku/releases/latest/download/miku-windows-x86_64.zip)
  *(Extract the zip and double-click `Miku.exe`! Supports **Launch on Login**, `Ctrl+Alt+M` global hotkey, and **1-click Updates** automatically.)*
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
  - No visible window borders, no title bar, and hidden from taskbars and alt-tab switchers (`SkipTaskbar` / `SkipPager` / `Sticky` on Linux; layered topmost tool window on Windows 10/11).
  - Never steals keyboard focus (`WindowDoesNotAcceptFocus` on Qt; `KeyboardMode.NONE` on Wayland `wlr-layer-shell`).
  - **Pixel-accurate click-through**: Qt `WA_TranslucentBackground` on Windows, X11 `ShapeInput` (`XShapeCombineRectangles`), and Wayland `input_shape_combine_region` restrict mouse input strictly to the cat's silhouette—clicking anywhere around the cat passes directly through to your apps.
- **Portal Hide / Unhide & Monitor Portal-Hop (v1.2.0)**
  - **Glowing Miku-Teal Pixel Portal**: Hide or summon Miku through a glowing Miku-teal pixel portal animation (with `portal_in` / `portal_out` warp chimes) via hotkey, menu, or CLI IPC (`--toggle-hide`, `--hide`, `--show`).
  - **Spawn Near Cursor on Unhide**: When summoned back with `--toggle-hide` / `--show` or the global hotkey, Miku emerges from a portal onto the monitor taskbar near your pointer.
  - **Fullscreen Auto-Hide**: Automatically slips into her portal whenever a fullscreen window covers a monitor (games, videos, presentations) and returns smoothly once fullscreen exits.
  - **Monitor Portal-Hop**: On multi-monitor setups, instead of abruptly snapping across mismatched taskbar heights or wide display gaps, Miku opens a portal and hops cleanly onto the target display.
- **Hide/Unhide Global Hotkey (Windows, X11 & Wayland)**
  - Toggle Miku in and out of her portal anytime with the customizable global hotkey (default `Ctrl+Alt+M`).
  - **Native Windows & X11**: Built-in Win32 `RegisterHotKey` on Windows and `XGrabKey` on X11 handle hotkey bindings and shortcut conflicts safely out of the box.
  - **Wayland Setup Helper**: In **Settings → Hotkeys & Portal**, auto-detects your compositor (`Hyprland`, `Sway`, `GNOME`, `KDE Plasma`), builds the exact `--toggle-hide` shortcut snippet for your WM config, and supports 1-click GNOME custom shortcut registration.
- **Tabbed Settings & Preferences Window (`--settings`)**
  - Open **Settings & Preferences** from the right-click/system tray menu or `--settings`, organized across 5 tabs:
    - **General**: Pet name, display scale (`0.6x`–`2.2x`), FPS, **Launch on Login (Autostart)** (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` on Windows; `~/.config/autostart/miku.desktop` on Linux), Debug HUD, and a live **9th / 39th Miku pet milestone counter** showing total pets and progress toward the next `Miku~ ♪` (9th) and `Miku! 39 ♪` (39th) celebration.
    - **Behavior**: Roam mode (`fullscreen` / `taskbar`), cursor interaction (`playful` / `chase` / `ignore`), **Perch on Windows**, **Head Tracks Cursor**, taskbar napping, **Calm Mode**, and **Pomodoro Stretch** (`Off` / `25 min` / `45 min`).
    - **Sound & Music**: Soft synthesized cat & portal SFX toggle, master volume slider, and **Music Reactive (MPRIS ♪)** toggle.
    - **Hotkeys & Portal**: Global hide/unhide hotkey, Wayland shortcut helper, portal animation toggle, monitor portal-hop, spawn near cursor on unhide, and fullscreen auto-hide.
    - **Updates & About**: Detected install type & architecture, automatic check and optional silent auto-install toggles, 1-click updater progress, version info, plus **Reset to Defaults** and **Remove Autostart & Config** one-click cleanup.
- **In-Device Auto-Updater (`SHA256SUMS.txt`-Verified)**
  - Checks GitHub Releases for new versions and supports **1-click update & relaunch**—plus optional silent background updates—for writable Windows `.zip` bundles (`Miku.exe`), Linux `AppImage`, and `.tar.gz` installations.
  - Every downloaded release asset is strictly verified against the release `SHA256SUMS.txt` checksum before staging or swapping files (aborting and removing partial downloads on any mismatch), while preserving your config (`%APPDATA%\linux-cat-pet\config.json` on Windows, `~/.config/linux-cat-pet/config.json` on Linux) and autostart entry.
- **Lifelike Cat Behaviors & Smooth Transitions**
  - **Multi-Monitor Roaming & Taskbar Napping**: Walks, runs, and leaps across multiple displays with per-monitor taskbar heights (`availableGeometry` / `_NET_WORKAREA`), settling into curled or stretched naps with floating `z`/`Z` particles.
  - **Active Window Perching**: Jumps onto the top edge of focused windows (`Perch on Windows`) on Windows (DWM/Win32), X11, Hyprland, Sway, or GNOME Wayland (with the optional companion extension) and drops smoothly if the window moves or closes.
  - **Throwable Red Yarn Ball & Plays**: Click **Toss Red Yarn Ball 🧶** (or `--toss-ball`) to send a bouncing yarn ball across your screen for Miku to chase and bat, or double-click Miku to play.
  - **Cursor Head Tracking & Smart Chase**: Smoothly turns her head to watch your pointer (`Head Tracks Cursor`) or chases it to a polite side offset so she never blocks your clicks.
  - **MPRIS Music Sync & Gentle Cat Sounds**: Reacts with floating teal `♪` notes when your music player is playing on Linux (`Music Reactive`), and plays soft synthesized purrs, meows, chirps, `39` chimes, and portal warp effects via `winsound` on Windows or `pw-play` / `paplay` / `aplay` on Linux (adjustable or mutable anytime in **Settings → Sound & Music** or the tray menu).
  - **Pomodoro Stretch Breaks & Time-of-Day Rhythm**: Optional `25 min` / `45 min` **Pomodoro Stretch** reminders (`--pomodoro`), livelier morning stretches, and sleepier late-night naps.
  - **Interactive Clicks, Drag & Miku Easter Eggs**:
    - **Single click**: Happy smile (`^_^`) or paw wave + floating `♥` particles (and soft whispers like `mew~` or `purr...`).
    - **Rapid poking (5+ clicks)**: Annoyed `💢` reaction, then turns away or sprints off.
    - **Drag & drop**: Pick Miku up mid-air and drop her onto a taskbar or window titlebar.
    - **"Call 'Miku!' ♪" & `39` Easter Eggs**: Call Miku from the menu or hotkey (`--call`) to have her bound over; petting Miku triggers a mini `Miku~ ♪` chime every 9th pet and the full **`39` ("Mi-ku") ♪** celebration every 39th pet (and on March 9!).
  - **Right-Click / System Tray Menu & Auto-Start**:
    - Quick access to mood, pet count, actions, **Settings & Preferences**, **Hide / Unhide** portal toggle, roam/cursor/size/behavior toggles, **Pomodoro Stretch**, **Sound Effects**, **Check for Updates...**, and **Quit**.
    - **Launch on Login (Autostart)**: Enable **Launch on Login (Autostart)** in **Settings → General**, in Miku's menu, or via `install.sh` (`~/.config/autostart/miku.desktop`) so she comes back automatically after reboot or shutdown.

## Quick Setup on Windows 10/11

Download and extract [miku-windows-x86_64.zip](https://github.com/GurjotSingh1105/miku/releases/latest/download/miku-windows-x86_64.zip), then double-click `Miku.exe` — no Python installation needed.

Or run from source with Python 3.10+:

```powershell
cd linux-cat-pet
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install PySide6
python -m cat_pet.main
```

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

Trigger actions on a running Miku instance via local IPC (UNIX socket on Linux, loopback TCP on Windows), or start Miku with the action queued:

```bash
python3 -m cat_pet.main --toggle-hide  # Toggle portal hide / unhide (spawns near cursor on unhide)
python3 -m cat_pet.main --hide         # Hide Miku into a portal
python3 -m cat_pet.main --show         # Summon Miku back out of a portal
python3 -m cat_pet.main --settings     # Open the tabbed Settings & Preferences window
python3 -m cat_pet.main --call         # Call Miku to your cursor
python3 -m cat_pet.main --toss-ball    # Toss a bouncy red yarn ball
python3 -m cat_pet.main --jam          # Trigger Miku 39 ♪ celebration
python3 -m cat_pet.main --stretch      # Make Miku stretch
```

*(On Windows and X11, the built-in `Ctrl+Alt+M` global hotkey uses native Win32 `RegisterHotKey` / `XGrabKey` automatically; on Wayland, use **Settings → Hotkeys & Portal** to copy or apply a compositor binding pointing to `--toggle-hide`. Windows `.zip`, AppImage, and `.tar.gz` users can pass these same flags directly to `Miku.exe`, `Miku-*.AppImage`, or `start-miku.sh`.)*

## Re-Extracting Sprites

All cleaned RGBA sprite frames are pre-extracted in `assets/frames/` with `manifest.json`. To re-generate them from `assets/sources/` (requires `Pillow`, `numpy`, `scipy`):

```bash
python3 tools/extract_sprites.py
```
