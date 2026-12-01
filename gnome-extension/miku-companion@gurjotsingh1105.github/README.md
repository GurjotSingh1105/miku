# Miku GNOME Shell Companion Extension (Optional, Wayland)

Optional companion extension for **GNOME Shell 45–48** on Wayland.

Because GNOME Shell (Mutter) does not support `wlr-layer-shell` and isolates XWayland windows from global cursor/window queries, this lightweight extension adds two things when enabled:

1. **Always-on-top & Sticky Miku window:** Automatically marks newly mapped `miku` / `linux-cat-pet` windows as above (`make_above()`) and visible across all workspaces (`stick()`).
2. **Session D-Bus Bridge (`org.miku.DesktopCompanion` at `/org/miku/DesktopCompanion`):**
   - `GetCursorPos() -> (ii)` via `global.get_pointer()`
   - `GetActiveWindow() -> (iiiibs)` via `global.display.focus_window.get_frame_rect()`

## 1-Step Install

Copy the extension directory into `~/.local/share/gnome-shell/extensions/miku-companion@gurjotsingh1105.github`:

```bash
mkdir -p ~/.local/share/gnome-shell/extensions && cp -r gnome-extension/miku-companion@gurjotsingh1105.github ~/.local/share/gnome-shell/extensions/
```

On Wayland, **log out and log back in** once so GNOME Shell discovers the newly copied extension, then enable it:

```bash
gnome-extensions enable miku-companion@gurjotsingh1105.github
```

## Verify

```bash
gnome-extensions info miku-companion@gurjotsingh1105.github
gdbus call --session \
  --dest org.miku.DesktopCompanion \
  --object-path /org/miku/DesktopCompanion \
  --method org.miku.DesktopCompanion.GetCursorPos
```

## Disable / Uninstall

```bash
gnome-extensions disable miku-companion@gurjotsingh1105.github
rm -rf ~/.local/share/gnome-shell/extensions/miku-companion@gurjotsingh1105.github
```
