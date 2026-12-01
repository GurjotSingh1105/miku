#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PYTHON_BIN="python3"
if [[ -x "$DIR/.venv/bin/python" ]]; then
  PYTHON_BIN="$DIR/.venv/bin/python"
fi

# Prefer native XWayland xcb for Qt if running under a Wayland compositor without gtk-layer-shell
if [[ "${XDG_SESSION_TYPE:-}" == "wayland" ]] && [[ -z "${QT_QPA_PLATFORM:-}" ]]; then
  export QT_QPA_PLATFORM=xcb
fi

exec "$PYTHON_BIN" -m cat_pet.main "$@"
