#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "=== Installing Linux Desktop Cat Pet ==="

if [[ ! -d "$DIR/.venv" ]]; then
  python3 -m venv --system-site-packages "$DIR/.venv"
fi

"$DIR/.venv/bin/pip" install --upgrade pip >/dev/null
"$DIR/.venv/bin/pip" install PySide6

chmod +x "$DIR/run.sh"

# Optional desktop launcher & autostart entry
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
AUTOSTART_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/autostart"
mkdir -p "$APP_DIR" "$AUTOSTART_DIR"

cat > "$APP_DIR/linux-cat-pet.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Miku — Desktop Cat
Comment=Interactive cat Miku living on your Linux desktop
Exec=$DIR/run.sh
Icon=$DIR/assets/tray_icon.png
Terminal=false
Categories=Utility;Amusement;
StartupNotify=false
EOF

echo "Installed application launcher: $APP_DIR/linux-cat-pet.desktop"

if [[ -e "$AUTOSTART_DIR/linux-cat-pet.desktop" || -L "$AUTOSTART_DIR/linux-cat-pet.desktop" ]]; then
  rm -f "$AUTOSTART_DIR/linux-cat-pet.desktop"
  echo "Removed legacy autostart entry: $AUTOSTART_DIR/linux-cat-pet.desktop"
fi

read -r -p "Launch automatically on login? [y/N]: " ans || true
if [[ "${ans:-}" =~ ^[Yy]$ ]]; then
  cp "$APP_DIR/linux-cat-pet.desktop" "$AUTOSTART_DIR/miku.desktop"
  printf 'X-GNOME-Autostart-enabled=true\n' >> "$AUTOSTART_DIR/miku.desktop"
  echo "Enabled autostart: $AUTOSTART_DIR/miku.desktop"
fi

echo "Done! Start now with: $DIR/run.sh"
