"""Tests for v1.5.0 HD companion features: treat toss, AFK sleep, shadow toggle, daily streak & CLI."""

from __future__ import annotations

import random
import sys
from pathlib import Path

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cat_pet import __version__
from cat_pet import main as cat_main
from cat_pet.brain import CatBrain, CatState, ScreenBounds
from cat_pet.config import PetConfig, record_daily_visit


def test_version_and_hd_tray_icon() -> None:
    assert __version__ == "1.5.0"
    tray_path = PROJECT_ROOT / "assets" / "tray_icon.png"
    assert tray_path.is_file()
    with Image.open(tray_path) as im:
        assert im.mode == "RGBA"
        assert im.size == (128, 128)
        assert im.getpixel((0, 0))[3] < 16
        assert im.getpixel((127, 0))[3] < 16


def test_config_v15_fields_clamping_and_daily_streak() -> None:
    cfg = PetConfig(afk_sleep_enabled=False, ground_shadow_enabled=False, days_together=0, treats_fed=-5)
    cfg.clamp()
    assert cfg.afk_sleep_enabled is False
    assert cfg.ground_shadow_enabled is False
    assert cfg.days_together == 1
    assert cfg.treats_fed == 0

    assert record_daily_visit(cfg, today="2026-12-12") is True
    assert cfg.days_together == 1 and cfg.last_seen_date == "2026-12-12"
    # Same day does not double-count
    assert record_daily_visit(cfg, today="2026-12-12") is False
    assert cfg.days_together == 1
    # Next day increments cleanly
    assert record_daily_visit(cfg, today="2026-12-13") is True
    assert cfg.days_together == 2 and cfg.last_seen_date == "2026-12-13"


def test_brain_toss_treat_chase_eat_and_counters() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1036)
    cfg = PetConfig(scale=1.0, cursor_mode="ignore")
    brain = CatBrain(bounds, cfg, rng=random.Random(7))
    brain.x = 400.0
    brain.y = 1036.0
    trophies: list[int] = []
    brain._on_treat_callback = lambda: trophies.append(1)

    brain.toss_treat(start_x=520.0, start_y=980.0, vx=0.0, vy=0.0)
    assert brain.treat.active is True
    snap = brain.step(0.03)
    assert snap.treat_pos is not None

    ate = False
    purr_seen = False
    for _ in range(180):
        snap = brain.step(0.04)
        if "purr" in snap.sound_events:
            purr_seen = True
        if not brain.treat.active and cfg.treats_fed == 1:
            ate = True
            break

    assert ate is True
    assert purr_seen is True
    assert trophies == [1]
    assert snap.treat_pos is None
    assert brain.speech_text == "nom~ ♪"


def test_brain_afk_auto_sleep_and_wakeup() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1036)
    cfg_off = PetConfig(afk_sleep_enabled=False, cursor_mode="ignore")
    brain_off = CatBrain(bounds, cfg_off, rng=random.Random(2))
    brain_off.afk_seconds = CatBrain.AFK_SLEEP_THRESHOLD + 5.0
    brain_off._enter_state(CatState.SIT_IDLE, duration=10.0)
    brain_off.step(0.05)
    assert brain_off._afk_sleeping is False

    cfg = PetConfig(afk_sleep_enabled=True, allow_sleep_on_taskbar=True, cursor_mode="ignore")
    brain = CatBrain(bounds, cfg, rng=random.Random(2))
    brain._enter_state(CatState.SIT_IDLE, duration=10.0)
    brain.afk_seconds = CatBrain.AFK_SLEEP_THRESHOLD + 1.0
    brain.step(0.05)
    assert brain._afk_sleeping is True
    assert brain.state in (CatState.SLEEP_SETTLE, CatState.SLEEP)
    assert brain.speech_text == "afk nap~"

    # Step past settle into deep sleep
    for _ in range(80):
        brain.step(0.05)
    assert brain.state == CatState.SLEEP

    # Moving mouse wakes Miku cleanly
    brain.set_cursor_pos(brain.cursor_x + 40.0, brain.cursor_y, 0.033)
    assert brain._afk_sleeping is False
    assert brain.afk_seconds == 0.0
    assert brain.state == CatState.SLEEP_WAKE
    assert brain.speech_text == "welcome back~"


def test_brain_ground_shadow_toggle_greeting_and_treat_ipc() -> None:
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1036)
    cfg = PetConfig(ground_shadow_enabled=False)
    brain = CatBrain(bounds, cfg, rng=random.Random(9))
    snap_no_shadow = brain.step(0.033)
    assert snap_no_shadow.shadow_alpha == 0.0

    cfg.ground_shadow_enabled = True
    snap_shadow = brain.step(0.033)
    assert snap_shadow.shadow_alpha > 0.1

    brain.set_local_hour(8)
    brain.greet_on_launch()
    assert brain.speech_text == "morning~ ♪"

    brain.set_local_hour(1)
    brain.greet_on_launch()
    assert brain.speech_text == "late night~"

    args = cat_main.parse_args(["--treat"])
    assert args.treat is True
    assert cat_main._collect_ipc_commands(args) == ["treat"]
    brain.handle_ipc_command("treat")
    assert brain.treat.active is True
