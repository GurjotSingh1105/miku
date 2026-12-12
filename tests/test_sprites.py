"""Tests for extracted sprite assets, manifest integrity, and geometry helpers."""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from cat_pet.sprites import SpriteLibrary


EXPECTED_COUNTS = {
    "idle": 4,
    "blink": 4,
    "walk": 6,
    "run": 4,
    "trot": 1,
    "jump": 5,
    "turn": 5,
    "sleep": 4,
    "play": 4,
    "prop_ball": 1,
    "stretch": 4,
    "expressions": 5,
    "extra": 6,
    "miku": 4,
    "portal": 6,
}


def test_all_sprite_groups_and_frames_exist() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    assert set(lib.groups.keys()) == set(EXPECTED_COUNTS.keys())
    total = 0
    for group, expected_n in EXPECTED_COUNTS.items():
        frames = lib.groups[group]
        assert len(frames) == expected_n, f"Group {group} count mismatch"
        total += len(frames)
        for meta in frames:
            assert meta.path.exists(), f"Missing frame file {meta.path}"
            with Image.open(meta.path) as im:
                assert im.mode == "RGBA"
                assert im.size == (meta.width, meta.height)
                # Corner pixel should be transparent (no dark box background!)
                assert im.getpixel((0, 0))[3] < 32
                assert im.getpixel((meta.width - 1, 0))[3] < 32
            assert 0 < meta.baseline_y < meta.height
            assert 0 < meta.pivot_x < meta.width
            assert len(meta.input_rects) >= 1
    assert total == 63
    assert lib.tray_icon_path.exists()


def test_portal_frames_anchor_mode_corners_and_input_rects() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    assert lib.count("portal") == 6
    portal_frames = lib.groups["portal"]
    assert [m.path.name for m in portal_frames] == [f"portal_{i:02d}.png" for i in range(6)]
    for meta in portal_frames:
        assert meta.anchor_mode == "center"
        with Image.open(meta.path) as im:
            assert im.mode == "RGBA"
            for cx, cy in (
                (0, 0),
                (meta.width - 1, 0),
                (0, meta.height - 1),
                (meta.width - 1, meta.height - 1),
            ):
                assert im.getpixel((cx, cy))[3] < 32, f"Non-transparent corner {(cx, cy)} in {meta.path.name}"
        assert len(meta.input_rects) >= 1
        for x, y, w, h in meta.input_rects:
            assert 0 <= x < meta.width
            assert 0 <= y < meta.height
            assert w > 0 and h > 0
            assert x + w <= meta.width
            assert y + h <= meta.height


def test_input_rects_flip_within_bounds() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    for frames in lib.groups.values():
        for meta in frames:
            for facing_right in (False, True):
                for x, y, w, h in meta.get_input_rects(facing_right):
                    assert 0 <= x < meta.width
                    assert 0 <= y < meta.height
                    assert w > 0 and h > 0
                    assert x + w <= meta.width
                    assert y + h <= meta.height


def test_draw_origin_aligns_baseline_and_center() -> None:
    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    walk0 = lib.get("walk", 0)
    assert walk0.render_scale == 0.5
    left, top, dw, dh = walk0.draw_origin(500.0, 1000.0, facing_right=False, scale=1.0)
    assert dw == round(walk0.logical_width) and dh == round(walk0.logical_height)
    # Baseline aligns at anchor_y=1000 cleanly in logical coordinates
    assert abs((top + round(walk0.baseline_y * walk0.render_scale)) - 1000) <= 1

    # Center anchor (drag mode) centers vertically
    _, top_c, _, _ = walk0.draw_origin(500.0, 500.0, facing_right=True, scale=1.0, center_anchor=True)
    assert abs((top_c + dh // 2) - 500) <= 1


def test_prop_ball_turn_miku_frames_and_scaled_draw_origin() -> None:
    import pytest

    lib = SpriteLibrary(PROJECT_ROOT / "assets")
    assert lib.count("prop_ball") == 1
    ball = lib.get("prop_ball", 0)
    assert ball.width > 0 and ball.height > 0

    # Turn frames 0..4 used by head tracking & look-around should wrap cleanly and mirror pivot
    assert lib.count("turn") == 5
    for idx in range(5):
        meta = lib.get("turn", idx)
        assert meta.get_pivot_x(False) == meta.pivot_x
        assert meta.get_pivot_x(True) == meta.width - meta.pivot_x
    assert lib.get("turn", 7) == lib.get("turn", 2)

    # Scaled + squashed draw_origin keeps baseline aligned (2x supersampled logical scale)
    walk0 = lib.get("walk", 0)
    eff = 1.5 * walk0.render_scale
    left, top, dw, dh = walk0.draw_origin(
        400.0, 900.0, facing_right=True, scale=1.5, squash_x=1.1, squash_y=0.9
    )
    assert dw == round(walk0.width * eff * 1.1)
    assert dh == round(walk0.height * eff * 0.9)
    assert abs((top + round(walk0.baseline_y * eff * 0.9)) - 900) <= 1
    assert left < 400

    with pytest.raises(FileNotFoundError):
        SpriteLibrary(PROJECT_ROOT / "nonexistent_assets_dir")


def test_look_up_groom_miku_default_facing_left_and_ui_icons() -> None:
    import random

    from cat_pet.brain import CatBrain, CatState, ScreenBounds
    from cat_pet.config import PetConfig

    def _mean_x(im: Image.Image, *, max_y_frac: float = 1.0) -> float:
        rgba = im.convert("RGBA")
        w, h = rgba.size
        y_lim = int(h * max_y_frac)
        px = rgba.load()
        total_x = 0
        count = 0
        for y in range(y_lim):
            for x in range(w):
                if px[x, y][3] > 90:
                    total_x += x
                    count += 1
        assert count > 0
        return total_x / count

    lib = SpriteLibrary(PROJECT_ROOT / "assets")

    # Directional frames must have head/front oriented consistently left
    for grp, idx in (("extra", 1), ("extra", 4), ("miku", 0), ("miku", 1)):
        meta = lib.get(grp, idx)
        with Image.open(meta.path) as im:
            assert _mean_x(im, max_y_frac=0.45) < im.width * 0.5, f"{grp}_{idx:02d} not facing left"

    # Brain LOOK_UP tracks cursor direction accurately without inversion
    bounds = ScreenBounds(0, 0, 1920, 1080, taskbar_y=1038)
    brain = CatBrain(bounds, PetConfig(cursor_mode="playful", scale=1.0), rng=random.Random(3))
    brain.x, brain.y = 960.0, 1038.0
    brain._enter_state(CatState.LOOK_UP, duration=2.0)

    brain.set_cursor_pos(820.0, 600.0, 0.033)
    snap_l = brain.step(0.033)
    assert snap_l.group == "extra" and snap_l.frame_index == 1 and snap_l.facing_right is False

    brain.set_cursor_pos(1100.0, 600.0, 0.033)
    snap_r = brain.step(0.033)
    assert snap_r.group == "extra" and snap_r.frame_index == 1 and snap_r.facing_right is True

    # Crisp dark-theme UI icons exist in assets/ for Qt QCheckBox / QComboBox
    for icon_name in ("ui_check.png", "ui_chevron_down.png"):
        icon_p = PROJECT_ROOT / "assets" / icon_name
        assert icon_p.is_file()
        with Image.open(icon_p) as ic:
            assert ic.mode == "RGBA" and ic.size[0] >= 14 and ic.size[1] >= 14
