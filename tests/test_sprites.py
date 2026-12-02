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
    left, top, dw, dh = walk0.draw_origin(500.0, 1000.0, facing_right=False, scale=1.0)
    assert dw == walk0.width and dh == walk0.height
    # Baseline aligns at anchor_y=1000
    assert top + walk0.baseline_y == 1000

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

    # Scaled + squashed draw_origin keeps baseline aligned
    walk0 = lib.get("walk", 0)
    left, top, dw, dh = walk0.draw_origin(
        400.0, 900.0, facing_right=True, scale=1.5, squash_x=1.1, squash_y=0.9
    )
    assert dw == round(walk0.width * 1.5 * 1.1)
    assert dh == round(walk0.height * 1.5 * 0.9)
    assert abs((top + round(walk0.baseline_y * 1.5 * 0.9)) - 900) <= 1
    assert left < 400

    with pytest.raises(FileNotFoundError):
        SpriteLibrary(PROJECT_ROOT / "nonexistent_assets_dir")
