"""Persistent configuration for the desktop cat pet."""

from __future__ import annotations

import datetime
import json
import math
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path


ROAM_MODES = ("fullscreen", "taskbar")
CURSOR_MODES = ("playful", "chase", "ignore")
BACKENDS = ("auto", "qt", "wayland")
POMODORO_INTERVALS = (0, 25, 45)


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
    perch_on_windows: bool = True
    mpris_reactive: bool = True
    sound_enabled: bool = True
    sound_volume: float = 0.35
    pomodoro_minutes: int = 0
    head_tracking: bool = True
    hide_hotkey: str = "Ctrl+Alt+M"
    portal_animation: bool = True
    portal_monitor_hop: bool = True
    spawn_near_cursor_on_unhide: bool = True
    auto_hide_fullscreen: bool = True
    auto_check_updates: bool = True
    auto_install_updates: bool = False
    last_update_check_ts: float = 0.0
    afk_sleep_enabled: bool = True
    ground_shadow_enabled: bool = True
    days_together: int = 1
    last_seen_date: str = ""
    treats_fed: int = 0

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
        self.perch_on_windows = bool(self.perch_on_windows)
        self.mpris_reactive = bool(self.mpris_reactive)
        self.sound_enabled = bool(self.sound_enabled)
        try:
            vol = float(self.sound_volume)
        except (TypeError, ValueError):
            vol = 0.35
        if not math.isfinite(vol):
            vol = 0.35
        self.sound_volume = max(0.0, min(1.0, vol))
        try:
            if isinstance(self.pomodoro_minutes, bool):
                pm = 0
            elif isinstance(self.pomodoro_minutes, float):
                pm = int(self.pomodoro_minutes) if self.pomodoro_minutes.is_integer() else 0
            else:
                pm = int(self.pomodoro_minutes)
        except (TypeError, ValueError):
            pm = 0
        self.pomodoro_minutes = pm if pm in POMODORO_INTERVALS else 0
        self.head_tracking = bool(self.head_tracking)
        if isinstance(self.hide_hotkey, str):
            hotkey = self.hide_hotkey.strip()[:40].strip()
        else:
            hotkey = ""
        self.hide_hotkey = hotkey or "Ctrl+Alt+M"
        self.portal_animation = bool(self.portal_animation)
        self.portal_monitor_hop = bool(self.portal_monitor_hop)
        self.spawn_near_cursor_on_unhide = bool(self.spawn_near_cursor_on_unhide)
        self.auto_hide_fullscreen = bool(self.auto_hide_fullscreen)
        self.auto_check_updates = bool(self.auto_check_updates)
        self.auto_install_updates = bool(self.auto_install_updates)
        if isinstance(self.last_update_check_ts, bool):
            check_ts = 0.0
        else:
            try:
                check_ts = float(self.last_update_check_ts)
            except (TypeError, ValueError):
                check_ts = 0.0
        if not math.isfinite(check_ts) or check_ts <= 0.0:
            check_ts = 0.0
        self.last_update_check_ts = check_ts
        self.afk_sleep_enabled = bool(self.afk_sleep_enabled)
        self.ground_shadow_enabled = bool(self.ground_shadow_enabled)
        try:
            self.days_together = max(1, int(self.days_together))
        except (TypeError, ValueError):
            self.days_together = 1
        self.last_seen_date = str(self.last_seen_date or "")[:16].strip()
        try:
            self.treats_fed = max(0, int(self.treats_fed))
        except (TypeError, ValueError):
            self.treats_fed = 0


def record_daily_visit(cfg: PetConfig, today: str | None = None) -> bool:
    """Increment `days_together` once per calendar day; returns True if updated."""
    today_str = today or datetime.date.today().isoformat()
    if cfg.last_seen_date == today_str:
        return False
    if cfg.last_seen_date:
        cfg.days_together = max(1, int(cfg.days_together) + 1)
    else:
        cfg.days_together = max(1, int(cfg.days_together))
    cfg.last_seen_date = today_str
    return True


def get_config_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "linux-cat-pet" / "config.json"
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "").strip()
        base = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return base / "linux-cat-pet" / "config.json"
    return Path.home() / ".config" / "linux-cat-pet" / "config.json"


def load_config(path: Path | None = None) -> PetConfig:
    cfg_path = path or get_config_path()
    cfg = PetConfig()
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                valid_fields = {f.name for f in fields(PetConfig)}
                for key, val in raw.items():
                    if key in valid_fields:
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
