"""Persistent configuration for the desktop cat pet."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path


ROAM_MODES = ("fullscreen", "taskbar")
CURSOR_MODES = ("playful", "chase", "ignore")
BACKENDS = ("auto", "qt", "wayland")


@dataclass
class PetConfig:
    pet_name: str = "Miku"
    total_pets: int = 0
    scale: float = 1.0
    fps: int = 30
    roam_mode: str = "fullscreen"         # "fullscreen" or "taskbar"
    cursor_mode: str = "playful"          # "playful", "chase", or "ignore"
    allow_sleep_on_taskbar: bool = True
    calm_mode: bool = False               # reduces zoomies, favors taskbar lounging/sleeping
    taskbar_offset_px: int = 3            # pixels overlapping top edge of taskbar so cat perches naturally
    backend: str = "auto"                 # "auto", "qt", or "wayland"
    debug_hud: bool = False

    def clamp(self) -> None:
        self.pet_name = (str(self.pet_name).strip() or "Miku")[:24]
        self.total_pets = max(0, int(self.total_pets))
        self.scale = max(0.6, min(2.2, float(self.scale)))
        self.fps = max(15, min(60, int(self.fps)))
        if self.roam_mode not in ROAM_MODES:
            self.roam_mode = "fullscreen"
        if self.cursor_mode not in CURSOR_MODES:
            self.cursor_mode = "playful"
        if self.backend not in BACKENDS:
            self.backend = "auto"
        self.taskbar_offset_px = max(-24, min(24, int(self.taskbar_offset_px)))


def get_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "linux-cat-pet" / "config.json"


def load_config(path: Path | None = None) -> PetConfig:
    cfg_path = path or get_config_path()
    cfg = PetConfig()
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            for key, val in raw.items():
                if hasattr(cfg, key):
                    setattr(cfg, key, val)
        except Exception:
            pass
    cfg.clamp()
    return cfg


def save_config(cfg: PetConfig, path: Path | None = None) -> None:
    cfg.clamp()
    cfg_path = path or get_config_path()
    try:
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
    except Exception:
        pass
