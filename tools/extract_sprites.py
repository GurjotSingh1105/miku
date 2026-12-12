#!/usr/bin/env python3
"""
Extracts, cleans, scale-normalizes, and baseline-aligns every high-resolution
animation frame from the Nano Banana 3 cel-shaded source sheets into crisp
2x-supersampled transparent RGBA PNGs + manifest.json (render_scale=0.5).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage


RENDER_SCALE = 0.5  # Store 2x supersampled HD PNGs rendered cleanly at 0.5x logical size


@dataclass(frozen=True)
class SheetLayout:
    filename: str
    row_counts: Tuple[int, ...]


SHEET_LAYOUTS: Dict[str, SheetLayout] = {
    "idle_blink": SheetLayout("cat_sheet_idle_blink.jpg", (4, 4)),
    "turn_expr": SheetLayout("cat_sheet_turn_expr.jpg", (5, 5)),
    "walk": SheetLayout("cat_sheet_walk.jpg", (6,)),
    "run_jump": SheetLayout("cat_sheet_run_jump.jpg", (5, 5)),
    "stretch_sleep": SheetLayout("cat_sheet_stretch_sleep.jpg", (4, 4)),
    "play_miku": SheetLayout("cat_sheet_play_miku.jpg", (4, 4)),
    "extra": SheetLayout("cat_sheet_extra.jpg", (6,)),
    "portal": SheetLayout("portal_sheet.jpg", (6,)),
}


@dataclass(frozen=True)
class FrameSpec:
    sheet: str
    row: int
    col: int
    flip_x: bool = False
    keep_disconnected_props: bool = False
    anchor_mode: str = "bottom"  # "bottom" (paws on floor) or "center" (mid-air / portal)
    extract_ball_only: bool = False
    is_portal: bool = False


# Scale factors applied to source HD crops so every group sits at consistent
# 2x-supersampled anatomical proportions (~245px sitting height -> ~122px logical).
GROUP_SCALES: Dict[str, float] = {
    "idle": 0.80,         # ~245px PNG -> ~122px logical
    "blink": 0.80,        # matches idle
    "walk": 0.96,         # ~165px PNG -> ~82px logical walk height (head matches idle!)
    "run": 0.94,          # ~155px PNG -> ~78px logical
    "trot": 0.94,         # matches run/walk
    "jump": 0.94,         # matches run proportions cleanly
    "turn": 0.80,         # ~240px PNG -> ~120px logical
    "sleep": 0.90,        # cozy ~135px curled/sleeping height
    "play": 0.82,         # playful yarn-batting (~190-210px PNG)
    "prop_ball": 0.82,    # red yarn ball matching play scale (~38px PNG -> ~19px logical)
    "stretch": 0.90,      # matches walk/idle shoulder height
    "expressions": 0.80,  # matches idle/turn sitting height
    "extra": 1.02,        # normalizes 6-col sitting poses to ~240px PNG
    "miku": 0.94,         # matches idle/turn sitting height (~244px PNG)
    "portal": 0.92,       # ~290px tall glowing Miku-teal vortex (~145px logical)
}


FRAME_SPECS: Dict[str, List[FrameSpec]] = {
    "idle": [FrameSpec("idle_blink", 0, c) for c in range(4)],
    "blink": [FrameSpec("idle_blink", 1, c) for c in range(4)],
    "turn": [FrameSpec("turn_expr", 0, c) for c in range(5)],
    "expressions": [
        FrameSpec("turn_expr", 1, c, keep_disconnected_props=True) for c in range(5)
    ],
    "walk": [FrameSpec("walk", 0, c) for c in range(6)],
    "run": [FrameSpec("run_jump", 0, c) for c in range(4)],
    "trot": [FrameSpec("run_jump", 0, 4)],
    "jump": [
        FrameSpec("run_jump", 1, 0, anchor_mode="bottom"),
        FrameSpec("run_jump", 1, 1, anchor_mode="bottom"),
        FrameSpec("run_jump", 1, 2, anchor_mode="center"),
        FrameSpec("run_jump", 1, 3, anchor_mode="center"),
        FrameSpec("run_jump", 1, 4, anchor_mode="bottom"),
    ],
    "stretch": [FrameSpec("stretch_sleep", 0, c) for c in range(4)],
    "sleep": [FrameSpec("stretch_sleep", 1, c) for c in range(4)],
    "play": [
        FrameSpec("play_miku", 0, c, keep_disconnected_props=True) for c in range(4)
    ],
    "prop_ball": [
        FrameSpec("play_miku", 0, 0, anchor_mode="center", extract_ball_only=True),
    ],
    "miku": [
        FrameSpec("play_miku", 1, 0, keep_disconnected_props=True),
        FrameSpec("play_miku", 1, 1, flip_x=True, keep_disconnected_props=True),
        FrameSpec("play_miku", 1, 2, keep_disconnected_props=True),
        FrameSpec("play_miku", 1, 3, keep_disconnected_props=True),
    ],
    "extra": [FrameSpec("extra", 0, c) for c in range(6)],
    "portal": [
        FrameSpec(
            "portal", 0, c, keep_disconnected_props=True, anchor_mode="center", is_portal=True
        )
        for c in range(6)
    ],
}


def estimate_sheet_bg(arr: np.ndarray) -> np.ndarray:
    """Estimate uniform dark slate background RGB from border samples."""
    border = np.concatenate([arr[0], arr[-1], arr[:, 0], arr[:, -1]], axis=0).astype(np.float32)
    dark = border[border.max(axis=1) < 68.0]
    if len(dark) >= 16:
        return np.median(dark, axis=0)
    return np.array([22.0, 27.0, 38.0], dtype=np.float32)


def find_row_splits(arr: np.ndarray, expected_rows: int, bg: np.ndarray) -> List[Tuple[int, int]]:
    if expected_rows <= 1:
        return [(0, arr.shape[0])]
    diff = np.linalg.norm(arr.astype(np.float32) - bg[None, None, :], axis=2)
    row_energy = (diff > 24.0).sum(axis=1)
    h = arr.shape[0]
    splits = [0]
    for r in range(1, expected_rows):
        lo = int(h * (r / expected_rows - 0.12))
        hi = int(h * (r / expected_rows + 0.12))
        splits.append(lo + int(np.argmin(row_energy[lo:hi])))
    splits.append(h)
    return [(splits[i], splits[i + 1]) for i in range(expected_rows)]


def find_col_splits(row_arr: np.ndarray, expected_cols: int, bg: np.ndarray) -> List[Tuple[int, int]]:
    if expected_cols <= 1:
        return [(0, row_arr.shape[1])]
    diff = np.linalg.norm(row_arr.astype(np.float32) - bg[None, None, :], axis=2)
    col_energy = (diff > 24.0).sum(axis=0)
    w = row_arr.shape[1]
    splits = [0]
    for c in range(1, expected_cols):
        lo = int(w * (c / expected_cols - 0.10))
        hi = int(w * (c / expected_cols + 0.10))
        splits.append(lo + int(np.argmin(col_energy[lo:hi])))
    splits.append(w)
    return [(splits[i], splits[i + 1]) for i in range(expected_cols)]


def extract_hq_rgba(
    rgb: np.ndarray,
    bg: np.ndarray,
    *,
    keep_disconnected_props: bool = False,
    extract_ball_only: bool = False,
    is_portal: bool = False,
) -> Tuple[Image.Image, int]:
    """
    Flood-fill background removal with smooth anti-aliased edge feathering,
    color decontamination, and disconnected-prop preservation.
    """
    arr = rgb.astype(np.float32)
    diff = np.linalg.norm(arr - bg[None, None, :], axis=2)

    bg_seed_mask = diff < (16.0 if is_portal else 20.0)
    labeled_bg, _ = ndimage.label(bg_seed_mask)
    border_labels = np.unique(
        np.concatenate([labeled_bg[0], labeled_bg[-1], labeled_bg[:, 0], labeled_bg[:, -1]])
    )
    border_labels = border_labels[border_labels > 0]
    ext_bg = np.isin(labeled_bg, border_labels)

    if not is_portal:
        # Also remove dark slate background pockets trapped behind whiskers or legs
        cool_pocket = (diff < 26.0) & (~ext_bg) & ((arr[:, :, 2] - arr[:, :, 0]) >= 2.0) & (arr.max(axis=2) < 64.0)
        p_lab, p_n = ndimage.label(cool_pocket)
        if p_n > 0:
            p_counts = np.bincount(p_lab.ravel())
            p_ids = [i for i in range(1, p_n + 1) if p_counts[i] >= 3]
            if p_ids:
                ext_bg |= np.isin(p_lab, p_ids)

    dil_iters = 4 if is_portal else 2
    dilated_bg = ndimage.binary_dilation(ext_bg, iterations=dil_iters)
    edge_band = dilated_bg & (~ext_bg)

    alpha = np.where(ext_bg, 0.0, 255.0)
    edge_diff = diff[edge_band]
    edge_max = arr[edge_band].max(axis=1)

    if is_portal:
        # Feather glowing teal aura smoothly into transparency
        ramp = np.clip((edge_diff - 6.0) / 48.0, 0.0, 1.0)
    else:
        ramp = np.clip((edge_diff - 10.0) / (40.0 - 10.0), 0.0, 1.0)
        outline_protect = edge_max < 22.0
        ramp = np.where(outline_protect & (edge_diff > 8.0), np.maximum(ramp, 0.80), ramp)
    alpha[edge_band] = ramp * 255.0

    # Extra outer feather on portal halos just outside hard seed boundary
    if is_portal:
        outer_halo = ndimage.binary_dilation(ext_bg, iterations=1) & (~ext_bg)
        halo_diff = diff[outer_halo]
        alpha[outer_halo] = np.minimum(alpha[outer_halo], np.clip((halo_diff - 5.0) * 4.5, 0.0, 255.0))

    out_rgb = arr.copy()
    semi = (alpha > 1.0) & (alpha < 250.0)
    a_frac = np.clip(alpha[semi] / 255.0, 0.18, 1.0)[:, None]
    out_rgb[semi] = np.clip((out_rgb[semi] - bg[None, :] * (1.0 - a_frac)) / a_frac, 0.0, 255.0)

    rgba = np.dstack([np.clip(out_rgb, 0, 255).astype(np.uint8), np.clip(alpha, 0, 255).astype(np.uint8)])

    # Connected component filtering on foreground
    fg = rgba[:, :, 3] > 20
    lab, n = ndimage.label(ndimage.binary_dilation(fg, iterations=2))
    if n == 0:
        raise ValueError("Empty sprite crop — no foreground found")
    counts = np.bincount(lab.ravel())
    counts[0] = 0
    main_id = int(np.argmax(counts))

    if extract_ball_only:
        # Isolate the separated red yarn ball (smaller warm-red component in upper region)
        best_id: Optional[int] = None
        best_score = -1.0
        for cid in range(1, n + 1):
            if cid == main_id or counts[cid] < 200 or counts[cid] > 15000:
                continue
            mask = (lab == cid) & fg
            warm_red = float((arr[mask, 0] - arr[mask, 2]).mean())
            if warm_red > 30.0 and warm_red > best_score:
                best_score = warm_red
                best_id = cid
        if best_id is None:
            raise ValueError("Could not isolate yarn ball component from play[0]")
        keep_mask = lab == best_id
    elif keep_disconnected_props:
        min_area = 16 if is_portal else 28
        keep_ids = [i for i in range(1, n + 1) if counts[i] >= min_area]
        keep_mask = np.isin(lab, keep_ids) if keep_ids else (lab == main_id)
    else:
        keep_mask = lab == main_id

    rgba[~keep_mask, 3] = 0

    ys, xs = np.where(rgba[:, :, 3] > 16)
    y_min, y_max = int(ys.min()), int(ys.max()) + 1
    x_min, x_max = int(xs.min()), int(xs.max()) + 1

    solid_mask = (rgba[:, :, 3] > 120) & (lab == (best_id if extract_ball_only else main_id))
    solid_ys, _ = np.where(solid_mask)
    baseline_y = int(solid_ys.max()) - y_min + 2

    sub = rgba[y_min:y_max, x_min:x_max]
    padded = np.zeros((sub.shape[0] + 4, sub.shape[1] + 4, 4), dtype=np.uint8)
    padded[2:-2, 2:-2] = sub
    return Image.fromarray(padded, mode="RGBA"), baseline_y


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


def compute_input_rects(alpha: np.ndarray, band_height: int = 12, pad: int = 6) -> List[List[int]]:
    """Compute compact [x, y, w, h] horizontal bands for click-through masks."""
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

    # Load and split each HQ sheet into clean cell crops
    sheet_cells: Dict[str, List[List[np.ndarray]]] = {}
    sheet_bgs: Dict[str, np.ndarray] = {}
    for sheet_key, layout in SHEET_LAYOUTS.items():
        arr = np.array(Image.open(sources_dir / layout.filename).convert("RGB"))
        bg = estimate_sheet_bg(arr)
        sheet_bgs[sheet_key] = bg
        row_ranges = find_row_splits(arr, len(layout.row_counts), bg)
        rows_list: List[List[np.ndarray]] = []
        for r_idx, n_cols in enumerate(layout.row_counts):
            y0, y1 = row_ranges[r_idx]
            row_arr = arr[y0:y1]
            col_ranges = find_col_splits(row_arr, n_cols, bg)
            rows_list.append([row_arr[:, x0:x1] for x0, x1 in col_ranges])
        sheet_cells[sheet_key] = rows_list

    manifest: Dict[str, object] = {
        "version": 2,
        "render_scale": RENDER_SCALE,
        "base_walk_height_px": 77,
        "groups": {},
    }

    extracted_images: Dict[str, List[Tuple[Image.Image, int]]] = {}

    for group_name, specs in FRAME_SPECS.items():
        scale = GROUP_SCALES[group_name]
        group_entries = []
        extracted_images[group_name] = []

        for idx, spec in enumerate(specs):
            cell = sheet_cells[spec.sheet][spec.row][spec.col]
            bg = sheet_bgs[spec.sheet]

            rgba, raw_baseline_y = extract_hq_rgba(
                cell,
                bg,
                keep_disconnected_props=spec.keep_disconnected_props,
                extract_ball_only=spec.extract_ball_only,
                is_portal=spec.is_portal,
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
                "render_scale": RENDER_SCALE,
                "default_facing": "left",
                "input_rects": input_rects,
            })
            extracted_images[group_name].append((scaled, baseline_y))

        manifest["groups"][group_name] = group_entries

    manifest_path = frames_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="\n")

    # Save crisp 128x128 system tray & settings icon cropped cleanly onto Miku's HD bust
    tray_src = extracted_images["idle"][0][0]
    bw = tray_src.width
    bh = min(tray_src.height, int(round(bw * 1.02)))
    bust = tray_src.crop((0, 0, bw, bh))
    side = max(bust.width, bust.height)
    tray_sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    tray_sq.alpha_composite(bust, ((side - bust.width) // 2, (side - bust.height) // 2))
    tray_icon = premultiplied_resize(tray_sq, 128.0 / side)
    tray_icon.save(project_root / "assets" / "tray_icon.png", format="PNG")

    render_preview_sheet(extracted_images, project_root / "assets" / "preview_sheet.png")
    return manifest


def render_preview_sheet(
    extracted: Dict[str, List[Tuple[Image.Image, int]]],
    out_path: Path,
) -> None:
    """Render every extracted frame (scaled to 0.5x logical size) over light/dark strips."""
    cols = max(len(v) for v in extracted.values())
    cell_w, cell_h = 205, 175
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

            disp = premultiplied_resize(spr, RENDER_SCALE)
            disp_base = int(round(base_y * RENDER_SCALE))

            target_base_y = y_top + cell_h - 14
            draw.line([(x_left + 8, target_base_y), (x_left + cell_w - 8, target_base_y)], fill=(255, 100, 120, 140), width=1)

            px = x_left + (cell_w - disp.width) // 2
            py = target_base_y - disp_base
            canvas.alpha_composite(disp, (px, py))

    canvas.save(out_path, format="PNG")


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    manifest = build_sprites(root)
    total = sum(len(v) for v in manifest["groups"].values())
    print(f"Extracted {total} HD frames across {len(manifest['groups'])} groups into {root / 'assets' / 'frames'}")
