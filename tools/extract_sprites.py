#!/usr/bin/env python3
"""
Extracts, cleans, scale-normalizes, and baseline-aligns every animation frame
from the source cat sprite sheets into crisp transparent RGBA PNGs + manifest.json.

Fixes applied automatically during extraction:
- Removes dark navy backgrounds, JPEG halos, and muddy baked-in floor shadows
  while preserving dark 1-2px pixel-art outlines, whiskers, and floating props
  (red yarn ball, '!', anger mark, 'Zzz').
- Surgically removes the stray floating forehead-tail artifact on STRETCHING frame 2
  and reconstructs a clean dark outline on the left ear tip.
- Normalizes scale across all animation groups so the cat keeps consistent
  anatomical proportions across idle, walk, run, jump, stretch, play, and sleep.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage


@dataclass(frozen=True)
class FrameSpec:
    source: str  # "main", "run_jump", "miku", "stretch_sheet", "walk_sheet", or "portal"
    bbox: Tuple[int, int, int, int]  # (x0, y0, x1, y1)
    flip_x: bool = False
    clean_fn: Optional[str] = None
    keep_disconnected_props: bool = False
    anchor_mode: str = "bottom"  # "bottom" (paws on floor) or "center" (mid-air)
    reclaim_thick_outline: bool = False


# Canonical base scale:
# In main sheet, WALK height is ~47px -> target ~71px walking height at scale=1.0
# (so IDLE sitting height ~108px — crisp, charming, and comfortable on 1080p-4K).
GROUP_SCALES: Dict[str, float] = {
    "idle": 1.32,          # matches blink/turn sitting height (~123px)
    "blink": 1.385,        # ~122px sitting height
    "walk": 0.80,          # clean 6-frame high-res walk cycle (~85px tall, ~115px wide)
    "run": 0.55,           # from 1376x768 sheet (~75px tall)
    "trot": 0.55,          # transitional run/walk frame from run_jump sheet
    "jump": 0.55,          # from 1376x768 sheet
    "turn": 1.38,          # PORTRAIT head-turn row (~117px)
    "sleep": 1.38,         # curled ~85px, stretched ~175px wide
    "play": 1.24,          # balanced with sleep/walk
    "prop_ball": 1.24,     # red yarn ball prop extracted from play[0]
    "stretch": 0.58,       # from clean 1024x571 stretch sheet (~113px tall)
    "expressions": 1.28,
    "extra": 1.28,         # matches sitting/sleep body proportions cleanly
    "miku": 0.385,         # custom 1376x768 Miku easter-egg sheet (~122px sitting height)
    "portal": 0.49,        # 6-frame glowing Miku-teal vortex portal (~140px tall)
}


# Exact verified bounding boxes (x0, y0, x1, y1)
FRAME_SPECS: Dict[str, List[FrameSpec]] = {
    "idle": [
        # Use unclipped sitting poses (4 subtle idle variations; blink[0] is front center)
        FrameSpec("main", (359, 20, 430, 114)),
        FrameSpec("main", (433, 20, 506, 114)),
        FrameSpec("main", (507, 20, 581, 114)),
        FrameSpec("main", (589, 20, 661, 114)),
    ],
    "blink": [
        FrameSpec("main", (678, 30, 769, 118)),
        FrameSpec("main", (776, 30, 849, 119)),
        FrameSpec("main", (856, 30, 931, 119)),
        FrameSpec("main", (938, 30, 1011, 119)),
    ],
    "walk": [
        # Clean 6-frame high-res walk cycle from walk_sheet (all face LEFT)
        FrameSpec("walk_sheet", (22, 215, 168, 345)),
        FrameSpec("walk_sheet", (180, 215, 338, 345)),
        FrameSpec("walk_sheet", (346, 215, 508, 345)),
        FrameSpec("walk_sheet", (518, 215, 672, 345)),
        FrameSpec("walk_sheet", (680, 215, 849, 345)),
        FrameSpec("walk_sheet", (854, 215, 1006, 345)),
    ],
    "run": [
        # From generated run_jump sheet: flip frames 1,2,3 so ALL run frames face LEFT!
        # Ordered as true rotary gallop cycle: full extend -> touchdown -> gather -> push-off
        FrameSpec("run_jump", (275, 100, 568, 252), flip_x=True),   # full extension
        FrameSpec("run_jump", (584, 110, 838, 260), flip_x=True),   # front paw touchdown
        FrameSpec("run_jump", (868, 108, 1116, 260), flip_x=True),  # tucked arched gather
        FrameSpec("run_jump", (22, 114, 262, 260), flip_x=False),   # push-off drive (already left)
    ],
    "trot": [
        FrameSpec("run_jump", (1140, 82, 1352, 260), flip_x=True),  # brisk trot transition
    ],
    "jump": [
        # All 5 generated jump frames flipped so ALL face LEFT (matching walk/run)
        FrameSpec("run_jump", (22, 595, 272, 720), flip_x=True, anchor_mode="bottom"),    # 0: coil crouch
        FrameSpec("run_jump", (296, 468, 530, 722), flip_x=True, anchor_mode="bottom"),   # 1: launch push-off
        FrameSpec("run_jump", (560, 415, 822, 602), flip_x=True, anchor_mode="center"),   # 2: mid-air leap
        FrameSpec("run_jump", (858, 432, 1084, 702), flip_x=True, anchor_mode="center"),  # 3: landing reach
        FrameSpec("run_jump", (1120, 600, 1328, 720), flip_x=True, anchor_mode="bottom"), # 4: cushioned land
    ],
    "turn": [
        # PORTRAIT row: smooth sitting turn front -> 3/4 left -> profile left
        FrameSpec("main", (33, 250, 106, 336)),
        FrameSpec("main", (121, 250, 195, 336)),
        FrameSpec("main", (208, 250, 302, 336)),
        FrameSpec("main", (309, 250, 391, 336)),
        FrameSpec("main", (407, 250, 508, 336)),
    ],
    "sleep": [
        FrameSpec("main", (538, 266, 630, 330)),
        FrameSpec("main", (649, 265, 756, 329)),
        FrameSpec("main", (769, 266, 880, 330)),
        FrameSpec("main", (888, 270, 1015, 326)),
    ],
    "play": [
        FrameSpec("main", (512, 362, 630, 440), keep_disconnected_props=True),
        FrameSpec("main", (631, 362, 741, 440), keep_disconnected_props=True),
        FrameSpec("main", (758, 362, 872, 438), keep_disconnected_props=True),
        FrameSpec("main", (887, 362, 1011, 438), keep_disconnected_props=True),
    ],
    "prop_ball": [
        FrameSpec("main", (605, 363, 623, 379)),
    ],
    "stretch": [
        # Clean 4-frame stretch sequence from stretch_sheet Row 2 (all face LEFT)
        FrameSpec("stretch_sheet", (10, 368, 258, 571)),                                    # 0: high bow stretch
        FrameSpec("stretch_sheet", (256, 382, 510, 571)),                                   # 1: low forward stretch
        FrameSpec("stretch_sheet", (536, 358, 760, 571)),                                   # 2: happy back-arch stretch
        FrameSpec("stretch_sheet", (778, 364, 1008, 571), clean_fn="clean_stretch4_sparkle"),# 3: standing settle
    ],
    "expressions": [
        FrameSpec("main", (515, 466, 602, 569), keep_disconnected_props=True),  # 0: neutral
        FrameSpec("main", (608, 466, 707, 569), keep_disconnected_props=True),  # 1: happy ^_^
        FrameSpec("main", (716, 466, 814, 569), keep_disconnected_props=True),  # 2: surprised !
        FrameSpec("main", (821, 466, 920, 569), keep_disconnected_props=True),  # 3: annoyed anger
        FrameSpec("main", (921, 466, 1014, 569), keep_disconnected_props=True), # 4: sleepy Zzz
    ],
    "extra": [
        FrameSpec("main", (13, 596, 169, 672)),                # 0: lie relaxed (faces left)
        FrameSpec("main", (183, 578, 265, 672), flip_x=True),  # 1: look up (source faces right -> flip left)
        FrameSpec("main", (271, 578, 336, 672)),               # 2: back view
        FrameSpec("main", (354, 578, 426, 672)),               # 3: wave paw
        FrameSpec("main", (433, 578, 508, 672), flip_x=True),  # 4: groom paw (source faces right -> flip left)
        FrameSpec("main", (524, 596, 619, 672)),               # 5: loaf awake (faces left)
    ],
    "miku": [
        # Custom generated Miku easter-egg poses (1376x768; normalized to face LEFT)
        FrameSpec("miku", (25, 235, 345, 582), flip_x=True, keep_disconnected_props=True),    # 0: singing ^_^ + ♪
        FrameSpec("miku", (346, 235, 672, 582), flip_x=True, keep_disconnected_props=True),   # 1: wink + wave + ♪
        FrameSpec("miku", (685, 305, 1008, 582), flip_x=True, keep_disconnected_props=True),  # 2: cozy vibing loaf + ♫
        FrameSpec("miku", (1022, 210, 1326, 584), keep_disconnected_props=True),              # 3: happy bow stretch
    ],
    "portal": [
        # Custom 6-frame glowing Miku-teal vortex portal strip (1376x768); non-overlapping column crops
        FrameSpec("portal", (45, 228, 248, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
        FrameSpec("portal", (262, 228, 465, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
        FrameSpec("portal", (480, 228, 684, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
        FrameSpec("portal", (692, 228, 896, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
        FrameSpec("portal", (910, 228, 1120, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
        FrameSpec("portal", (1127, 228, 1331, 540), keep_disconnected_props=True, anchor_mode="center", reclaim_thick_outline=True),
    ],
}


def clean_stretch2_ear(rgb: np.ndarray, bbox: Tuple[int, int, int, int]) -> np.ndarray:
    """
    Removes the stray second tail rising out of STRETCHING frame 2's left ear
    while preserving the natural pointed ear triangle and crisp dark outline.
    Global coordinates of stray tail in main sheet: x~230..255, y~460..483.
    """
    out = rgb.copy()
    x0, y0, _, _ = bbox
    bg = np.array([17, 21, 36], dtype=np.uint8)
    outline = np.array([10, 10, 12], dtype=np.uint8)

    h, w, _ = out.shape
    for ly in range(h):
        gy = y0 + ly
        if gy > 484:
            break
        for lx in range(w):
            gx = x0 + lx
            if gx < 228 or gx > 258:
                continue
            # Keep ear peak around (gx=241, gy=475), sloping down left to (237,481)
            # and sloping down right to (251,483)
            if gx <= 241:
                ear_top_y = 475 + (241 - gx) * 1.4
            else:
                ear_top_y = 475 + (gx - 241) * 0.85

            if gy < ear_top_y - 1.5:
                out[ly, lx] = bg
            elif gy < ear_top_y + 0.6 and gy >= 474:
                out[ly, lx] = outline
    return out


def clean_stretch4_sparkle(rgb: np.ndarray, bbox: Tuple[int, int, int, int]) -> np.ndarray:
    """Removes the bottom-right corner watermark sparkle next to frame 4's hind paw."""
    out = rgb.copy()
    x0, y0, _, _ = bbox
    bg = np.array([15, 21, 35], dtype=np.uint8)
    h, w, _ = out.shape
    for ly in range(h):
        if y0 + ly < 510:
            continue
        for lx in range(w):
            if x0 + lx >= 971:
                out[ly, lx] = bg
    return out


CLEAN_FNS: Dict[str, Callable[[np.ndarray, Tuple[int, int, int, int]], np.ndarray]] = {
    "clean_stretch2_ear": clean_stretch2_ear,
    "clean_stretch4_sparkle": clean_stretch4_sparkle,
}


def estimate_local_bg(rgb: np.ndarray) -> np.ndarray:
    """Estimate smooth local background RGB from dark border samples."""
    border = np.concatenate([
        rgb[0, :, :],
        rgb[-1, :, :],
        rgb[:, 0, :],
        rgb[:, -1, :],
    ], axis=0)
    dark = border[border.max(axis=1) < 62]
    if len(dark) < 10:
        dark = rgb[rgb.max(axis=2) < 60]
    if len(dark) == 0:
        return np.array([16.0, 20.0, 36.0], dtype=np.float32)
    return np.median(dark, axis=0).astype(np.float32)


def _apply_thick_outline(
    arr: np.ndarray,
    bg: np.ndarray,
    main_mask: np.ndarray,
    kept_core: np.ndarray,
) -> Tuple[np.ndarray, np.ndarray]:
    """
    Reclaim full 5-6px pixel-art dark outlines connected to the main sprite
    plus clean 1px anti-aliasing around both dark rims and glowing cyan sparkles.
    """
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    max_rgb = arr.max(axis=2)
    luma = 0.299 * r + 0.587 * g + 0.114 * b

    # Bridge dark-teal transition pixels (g - r >= 12, b - r >= 12, g > 24) between teal rim and black outline
    is_dark_outline_px = ((b < 28.0) & (max_rgb < 30.0) & (luma < 18.0)) | (
        (g - r >= 12.0) & (b - r >= 12.0) & (g > 24.0)
    )
    near_main = ndimage.binary_dilation(main_mask, structure=np.ones((3, 3), dtype=bool), iterations=8)
    outline_cand = main_mask | (is_dark_outline_px & near_main)
    dlbl, _ = ndimage.label(outline_cand, structure=np.ones((3, 3), dtype=int))
    keep_outline = np.zeros_like(main_mask)
    for lid in np.unique(dlbl[main_mask]):
        if lid > 0:
            keep_outline |= dlbl == lid
    keep_outline = ndimage.binary_fill_holes(keep_outline)
    dark_outline = keep_outline & (~kept_core)

    solid_base = kept_core | dark_outline
    d1 = ndimage.binary_dilation(
        solid_base,
        structure=np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool),
    )
    edge1 = d1 & (~solid_base)
    is_aa_dark = (b < 34.0) & (luma < 20.0)
    is_aa_cyan = (g - r >= 8.0) & (g > 28.0) & (~is_aa_dark)

    alpha = np.zeros(arr.shape[:2], dtype=np.float32)
    alpha[kept_core] = 255.0
    alpha[dark_outline] = 255.0
    out_rgb = arr.copy()

    b_excess = np.maximum(0.0, out_rgb[:, :, 2] - np.maximum(out_rgb[:, :, 0], out_rgb[:, :, 1]))
    out_rgb[:, :, 2] = np.where(
        dark_outline,
        np.maximum(0.0, out_rgb[:, :, 2] - b_excess * 0.9),
        out_rgb[:, :, 2],
    )

    aa_dark_mask = edge1 & is_aa_dark
    alpha[aa_dark_mask] = np.clip((35.0 - b[aa_dark_mask]) * 11.0, 35.0, 210.0)
    out_rgb[aa_dark_mask] = np.clip(out_rgb[aa_dark_mask] * 0.25, 0.0, 255.0)

    aa_cyan_mask = edge1 & is_aa_cyan
    alpha[aa_cyan_mask] = np.clip((g[aa_cyan_mask] - bg[1]) * 5.0, 25.0, 190.0)
    out_rgb[aa_cyan_mask] = np.clip(out_rgb[aa_cyan_mask] - np.array([bg[0], 0.0, 0.0]), 0.0, 255.0)
    return out_rgb, alpha


def extract_rgba_sprite(
    rgb: np.ndarray,
    keep_disconnected_props: bool = False,
    reclaim_thick_outline: bool = False,
) -> Tuple[Image.Image, int]:
    """
    Convert a dark-background JPEG sprite crop into crisp transparent RGBA,
    preserving 1-2px (or full pixel-art) dark outlines, whiskers, and interior
    dark markings while removing navy background, JPEG ringing, and floor shadows.

    Returns (rgba_image, baseline_y_from_top_of_returned_image).
    """
    arr = rgb.astype(np.float32)
    bg = estimate_local_bg(rgb)
    diff = arr - bg[None, None, :]
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    max_rgb = arr.max(axis=2)
    max_diff = diff.max(axis=2)
    luma = 0.299 * r + 0.587 * g + 0.114 * b

    # Preserve Miku cyan/teal ribbons, ♪/♫ notes, and portal vortex/sparkles cleanly
    is_cyan_teal = (g - r >= 12.0) & (b - r >= 12.0) & (g > 42.0)

    # Detect cool bluish floor shadow (dark bluish smudge near bottom with no warm/bright/cyan core)
    is_cool_shadow = (b - r >= 6.0) & (max_rgb < 88.0) & (max_diff < 52.0) & (~is_cyan_teal)

    # Core interior foreground pixels:
    # - bright fur/white/eyes/highlights/Zzz/!
    # - warm brown/tan tabby fur or pink nose/ears or red ball/anger mark
    # - Miku cyan/teal ribbon, notes & portal rim/sparkles
    core = (
        (max_rgb > 76.0)
        | ((r - b >= 8.0) & (max_rgb > 44.0))
        | ((r - g >= 10.0) & (max_rgb > 44.0))
        | is_cyan_teal
        | (max_diff > 48.0)
    ) & (~is_cool_shadow)

    labeled, n = ndimage.label(core, structure=np.ones((3, 3), dtype=int))
    if n == 0:
        raise ValueError("Empty sprite crop — no foreground found")

    sizes = ndimage.sum(core, labeled, range(1, n + 1))
    main_id = int(np.argmax(sizes)) + 1
    main_mask = labeled == main_id

    kept_core = main_mask.copy()
    if n > 1:
        main_dist = ndimage.distance_transform_edt(~main_mask)
        for cid in range(1, n + 1):
            if cid == main_id:
                continue
            sz = float(sizes[cid - 1])
            comp = labeled == cid
            min_d = float(main_dist[comp].min())
            comp_max_rgb = float(max_rgb[comp].max())
            comp_warm = float((r[comp] - b[comp]).max())
            comp_cyan = float(np.minimum(g[comp] - r[comp], b[comp] - r[comp]).max())
            ys_c, _ = np.where(comp)
            near_edge = (ys_c.min() <= 1 or ys_c.max() >= rgb.shape[0] - 2) and sz < 60
            if near_edge and comp_warm < 15 and comp_cyan < 25:
                continue
            if keep_disconnected_props:
                if (
                    (sz >= 5 and (comp_max_rgb > 110 or comp_warm > 25 or min_d < 16))
                    or (sz >= 3 and comp_cyan >= 25 and comp_max_rgb > 90 and min_d <= 28.0)
                ):
                    kept_core |= comp
            else:
                if sz >= 4 and min_d <= 8.0 and (comp_max_rgb > 85 or comp_warm > 15):
                    kept_core |= comp

    # Fill internal dark holes (eyes/pupils/dark tabby stripes)
    kept_core = ndimage.binary_fill_holes(kept_core)

    if reclaim_thick_outline:
        out_rgb, alpha = _apply_thick_outline(arr, bg, main_mask, kept_core)
    else:
        # Reclaim crisp 1-2px dark outline around interior sprite
        d1 = ndimage.binary_dilation(kept_core, structure=np.ones((3, 3), dtype=bool))
        outline_1 = d1 & (~kept_core)

        d2 = ndimage.binary_dilation(d1, structure=np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool))
        outline_2 = (
            d2
            & (~d1)
            & (luma < 52.0)
            & (~is_cool_shadow)
            & ((max_rgb < 36.0) | (r - b >= -6.0))
        )

        fg_solid = kept_core | outline_1
        alpha = np.zeros(rgb.shape[:2], dtype=np.float32)
        alpha[kept_core] = 255.0

        out_rgb = arr.copy()
        dark_o1 = outline_1 & (max_rgb < 65.0)
        alpha[outline_1] = 248.0
        b_excess = np.maximum(0.0, out_rgb[:, :, 2] - np.maximum(out_rgb[:, :, 0], out_rgb[:, :, 1]))
        out_rgb[:, :, 2] = np.where(dark_o1, out_rgb[:, :, 2] - b_excess * 0.85, out_rgb[:, :, 2])

        alpha[outline_2] = np.clip((58.0 - luma[outline_2]) * 4.2, 70.0, 210.0)
        out_rgb[outline_2] = np.clip(out_rgb[outline_2] * 0.45, 0.0, 255.0)

        outer_halo = ndimage.binary_dilation(
            fg_solid | outline_2,
            structure=np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]], dtype=bool),
        )
        outer_halo = outer_halo & (~fg_solid) & (~outline_2)
        halo_strength = np.clip((max_diff - 10.0) / 35.0, 0.0, 1.0) * (~is_cool_shadow)
        alpha[outer_halo] = halo_strength[outer_halo] * 75.0
        out_rgb[outer_halo] = np.clip(out_rgb[outer_halo] - bg[None, None, :] * 0.8, 0.0, 255.0)

    rgba = np.dstack([
        np.clip(out_rgb, 0, 255).astype(np.uint8),
        np.clip(alpha, 0, 255).astype(np.uint8),
    ])

    ys, xs = np.where(rgba[:, :, 3] > 16)
    y_min = int(ys.min())
    y_max = int(ys.max()) + 1
    x_min = int(xs.min())
    x_max = int(xs.max()) + 1

    solid_ys, _ = np.where(kept_core)
    baseline_y = int(solid_ys.max()) - y_min + 2

    # Always keep a clean 2px transparent border around the sprite so Lanczos resizing
    # never touches the outer edge pixels.
    sub = rgba[y_min:y_max, x_min:x_max]
    padded = np.zeros((sub.shape[0] + 4, sub.shape[1] + 4, 4), dtype=np.uint8)
    padded[2:-2, 2:-2] = sub

    cropped = Image.fromarray(padded, mode="RGBA")
    return cropped, baseline_y


def premultiplied_resize(img: Image.Image, scale: float) -> Image.Image:
    """Resize RGBA image cleanly with premultiplied alpha so dark outlines never halo."""
    if abs(scale - 1.0) < 1e-4:
        return img
    new_w = max(1, int(round(img.width * scale)))
    new_h = max(1, int(round(img.height * scale)))
    arr = np.array(img, dtype=np.float32)
    a = arr[:, :, 3:4] / 255.0
    premul = np.concatenate([arr[:, :, :3] * a, arr[:, :, 3:4]], axis=2)
    chans = [
        Image.fromarray(premul[:, :, c], mode="F").resize((new_w, new_h), Image.Resampling.LANCZOS)
        for c in range(4)
    ]
    out_pre = np.stack([np.array(ch) for ch in chans], axis=2)
    out_a = np.clip(out_pre[:, :, 3:4], 0.0, 255.0)
    safe_a = np.maximum(out_a / 255.0, 1e-4)
    out_rgb = np.where(out_a > 1.0, out_pre[:, :, :3] / safe_a, 0.0)
    out = np.dstack([
        np.clip(out_rgb, 0.0, 255.0).astype(np.uint8),
        np.clip(out_a[:, :, 0], 0.0, 255.0).astype(np.uint8),
    ])
    return Image.fromarray(out, mode="RGBA")


def compute_input_rects(alpha: np.ndarray, band_height: int = 8, pad: int = 4) -> List[List[int]]:
    """
    Compute compact [x, y, w, h] horizontal band rectangles covering non-transparent
    cat pixels (+ subtle click padding) for zero-overhead X11/Wayland click-through masks.
    """
    h, w = alpha.shape
    rects: List[List[int]] = []
    for y0 in range(0, h, band_height):
        y1 = min(h, y0 + band_height)
        band = alpha[y0:y1, :] > 40
        if not band.any():
            continue
        xs = np.where(band.any(axis=0))[0]
        rx0 = max(0, int(xs.min()) - pad)
        rx1 = min(w, int(xs.max()) + 1 + pad)
        ry0 = max(0, y0 - (pad if y0 == 0 else 0))
        ry1 = min(h, y1 + (pad if y1 == h else 0))
        rects.append([rx0, ry0, rx1 - rx0, ry1 - ry0])
    return rects


def build_sprites(project_root: Path) -> Dict[str, object]:
    sources_dir = project_root / "assets" / "sources"
    frames_dir = project_root / "assets" / "frames"
    if frames_dir.exists():
        for old_png in frames_dir.glob("*.png"):
            old_png.unlink()
    frames_dir.mkdir(parents=True, exist_ok=True)

    sources = {
        "main": np.array(Image.open(sources_dir / "cat_sheet_main.jpg").convert("RGB")),
        "run_jump": np.array(Image.open(sources_dir / "cat_sheet_run_jump.jpg").convert("RGB")),
        "miku": np.array(Image.open(sources_dir / "cat_sheet_miku.jpg").convert("RGB")),
        "stretch_sheet": np.array(Image.open(sources_dir / "cat_sheet_stretch.jpg").convert("RGB")),
        "walk_sheet": np.array(Image.open(sources_dir / "cat_sheet_walk.jpg").convert("RGB")),
        "portal": np.array(Image.open(sources_dir / "portal_sheet.jpg").convert("RGB")),
    }

    manifest: Dict[str, object] = {
        "version": 1,
        "base_walk_height_px": 71,
        "groups": {},
    }

    extracted_images: Dict[str, List[Tuple[Image.Image, int]]] = {}

    for group_name, specs in FRAME_SPECS.items():
        scale = GROUP_SCALES[group_name]
        group_entries = []
        extracted_images[group_name] = []

        for idx, spec in enumerate(specs):
            x0, y0, x1, y1 = spec.bbox
            crop = sources[spec.source][y0:y1, x0:x1].copy()
            if spec.clean_fn is not None:
                crop = CLEAN_FNS[spec.clean_fn](crop, spec.bbox)

            rgba, raw_baseline_y = extract_rgba_sprite(
                crop,
                keep_disconnected_props=spec.keep_disconnected_props,
                reclaim_thick_outline=spec.reclaim_thick_outline,
            )
            if spec.flip_x:
                rgba = rgba.transpose(Image.Transpose.FLIP_LEFT_RIGHT)

            scaled = premultiplied_resize(rgba, scale)
            baseline_y = int(round(raw_baseline_y * scale))
            baseline_y = min(scaled.height - 1, max(1, baseline_y))

            a_arr = np.array(scaled)[:, :, 3]
            _, xs_solid = np.where(a_arr > 90)
            pivot_x = int(round(float(xs_solid.mean()))) if len(xs_solid) else scaled.width // 2
            input_rects = compute_input_rects(a_arr)

            filename = f"{group_name}_{idx:02d}.png"
            scaled.save(frames_dir / filename, format="PNG", optimize=True)

            group_entries.append({
                "file": filename,
                "width": scaled.width,
                "height": scaled.height,
                "pivot_x": pivot_x,
                "baseline_y": baseline_y,
                "anchor_mode": spec.anchor_mode,
                "default_facing": "left",
                "input_rects": input_rects,
            })
            extracted_images[group_name].append((scaled, baseline_y))

        manifest["groups"][group_name] = group_entries

    manifest_path = frames_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="\n")

    # Save crisp 64x64 system tray icon from happy expression bust
    tray_src = extracted_images["expressions"][0][0]
    side = max(tray_src.width, tray_src.height)
    tray_sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    tray_sq.alpha_composite(tray_src, ((side - tray_src.width) // 2, (side - tray_src.height) // 2))
    tray_icon = tray_sq.resize((64, 64), Image.Resampling.LANCZOS)
    tray_icon.save(project_root / "assets" / "tray_icon.png", format="PNG")

    render_preview_sheet(extracted_images, project_root / "assets" / "preview_sheet.png")
    return manifest


def render_preview_sheet(
    extracted: Dict[str, List[Tuple[Image.Image, int]]],
    out_path: Path,
) -> None:
    """Render every extracted frame over split light & dark strips with baseline guides."""
    cols = max(len(v) for v in extracted.values())
    cell_w, cell_h = 205, 162
    label_w = 135
    rows_n = len(extracted)
    total_w = label_w + cols * cell_w
    total_h = rows_n * cell_h + 24

    canvas = Image.new("RGBA", (total_w, total_h), (24, 28, 38, 255))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    for r_idx, (group_name, items) in enumerate(extracted.items()):
        y_top = 12 + r_idx * cell_h
        draw.text((12, y_top + cell_h // 2 - 6), f"{group_name} ({len(items)})", fill=(230, 236, 250, 255), font=font)
        for c_idx, (spr, base_y) in enumerate(items):
            x_left = label_w + c_idx * cell_w
            draw.rectangle([x_left + 4, y_top + 4, x_left + cell_w // 2, y_top + cell_h - 6], fill=(242, 244, 248, 255))
            draw.rectangle([x_left + cell_w // 2, y_top + 4, x_left + cell_w - 4, y_top + cell_h - 6], fill=(22, 27, 38, 255))

            target_base_y = y_top + cell_h - 14
            draw.line([(x_left + 8, target_base_y), (x_left + cell_w - 8, target_base_y)], fill=(255, 100, 120, 140), width=1)

            px = x_left + (cell_w - spr.width) // 2
            py = target_base_y - base_y
            canvas.alpha_composite(spr, (px, py))

    canvas.save(out_path, format="PNG")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    manifest = build_sprites(root)
    total = sum(len(v) for v in manifest["groups"].values())
    print(f"Extracted {total} frames across {len(manifest['groups'])} groups into {root / 'assets' / 'frames'}")
