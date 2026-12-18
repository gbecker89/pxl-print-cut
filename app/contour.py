"""Custom contour extraction engine for PXL Print & Cut.

Extracts smooth, closed normalized vector contours (x, y in [0..1], origin bottom-left)
from:
1. Transparent PNGs (alpha silhouette tracing)
2. Flattened sticker cards / emblems on dark or light backgrounds (auto-trace central emblem)
3. Separate mask PNGs (transparent emblem or B&W silhouette)
4. Vector SVG files (<path>, <polygon>, <polyline>, <rect>, <circle>, <ellipse>)
5. Vector PDF / PDF-compatible .AI files (extracting CutContour or outer vector paths)

Pure Python + Pillow + PyMuPDF (zero heavy native dependencies).
"""

from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET
from collections import deque
from typing import Any, Dict, List, Optional, Sequence, Tuple

import fitz  # PyMuPDF
from PIL import Image, ImageFilter, ImageOps

Point = Tuple[float, float]
Contour = List[Point]


# --- Polygon Geometry & Smoothing Helpers ---


def _polygon_area_signed(pts: Sequence[Point]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return 0.5 * acc


def _rdp_open(pts: Sequence[Point], eps: float) -> List[Point]:
    if len(pts) <= 2 or eps <= 0:
        return list(pts)
    x1, y1 = pts[0]
    x2, y2 = pts[-1]
    dx, dy = x2 - x1, y2 - y1
    denom = math.hypot(dx, dy)
    max_d = -1.0
    max_i = 0
    for i in range(1, len(pts) - 1):
        px, py = pts[i]
        if denom < 1e-12:
            d = math.hypot(px - x1, py - y1)
        else:
            d = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / denom
        if d > max_d:
            max_d = d
            max_i = i
    if max_d > eps:
        left = _rdp_open(pts[: max_i + 1], eps)
        right = _rdp_open(pts[max_i:], eps)
        return left[:-1] + right
    return [pts[0], pts[-1]]


def _simplify_closed_polygon(pts: Sequence[Point], eps: float) -> Contour:
    n = len(pts)
    if n <= 4 or eps <= 0:
        return list(pts)
    # Split closed loop at the two most distant points for symmetric RDP simplification
    p0 = pts[0]
    far_idx = max(range(1, n), key=lambda i: (pts[i][0] - p0[0]) ** 2 + (pts[i][1] - p0[1]) ** 2)
    h1 = _rdp_open(list(pts[: far_idx + 1]), eps)
    h2 = _rdp_open(list(pts[far_idx:]) + [pts[0]], eps)
    out = h1[:-1] + h2[:-1]
    return out if len(out) >= 3 else list(pts)


def _chaikin_smooth_closed(pts: Sequence[Point], iterations: int = 2) -> Contour:
    cur = list(pts)
    for _ in range(max(0, iterations)):
        n = len(cur)
        if n < 3:
            break
        nxt: Contour = []
        for i in range(n):
            x0, y0 = cur[i]
            x1, y1 = cur[(i + 1) % n]
            nxt.append((0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1))
            nxt.append((0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1))
        cur = nxt
    return cur


# --- Binary Mask Morphology & Exact Euclidean Distance Offset ---


def _morph_open(mask: Image.Image, radius: int) -> Image.Image:
    if radius <= 0:
        return mask
    k = radius * 2 + 1
    return mask.filter(ImageFilter.MinFilter(k)).filter(ImageFilter.MaxFilter(k))


def _morph_close(mask: Image.Image, radius: int) -> Image.Image:
    if radius <= 0:
        return mask
    k = radius * 2 + 1
    return mask.filter(ImageFilter.MaxFilter(k)).filter(ImageFilter.MinFilter(k))


def _offset_binary_mask(mask: Image.Image, offset_px: float) -> Image.Image:
    """Apply smooth circular dilation (offset_px > 0) or erosion (offset_px < 0).

    Uses iterative small circular/octagonal Pillow rank/min/max steps + Gaussian blur threshold
    for smooth, isotropic (non-square!) rounded offsets with zero self-intersections.
    """
    if abs(offset_px) < 0.4:
        return mask
    r = abs(offset_px)
    expand = offset_px > 0
    # Gaussian blur + re-threshold creates a genuinely circular isotropic offset!
    # For large offsets, iterate in steps of <= 8px to keep the boundary crisp.
    cur = mask
    rem = r
    while rem > 0.35:
        step = min(rem, 6.0)
        # Apply blur of radius `step * 1.15` and threshold at ~20% (expand) or ~80% (shrink)
        blurred = cur.filter(ImageFilter.GaussianBlur(radius=step * 1.05))
        thresh = 52 if expand else 204
        cur = blurred.point(lambda v, t=thresh: 255 if v >= t else 0, mode="L")
        rem -= step
    return cur


def _fill_holes(mask_bytes: bytearray, w: int, h: int) -> bytearray:
    """Fill all interior holes in a 0/255 mask via BFS flood-fill from the outer border."""
    ext = bytearray(w * h)
    q: deque[int] = deque()

    def try_seed(idx: int) -> None:
        if mask_bytes[idx] == 0 and ext[idx] == 0:
            ext[idx] = 1
            q.append(idx)

    for x in range(w):
        try_seed(x)
        try_seed((h - 1) * w + x)
    for y in range(h):
        try_seed(y * w)
        try_seed(y * w + (w - 1))

    while q:
        idx = q.popleft()
        x = idx % w
        y = idx // w
        if x > 0:
            n = idx - 1
            if mask_bytes[n] == 0 and ext[n] == 0:
                ext[n] = 1
                q.append(n)
        if x + 1 < w:
            n = idx + 1
            if mask_bytes[n] == 0 and ext[n] == 0:
                ext[n] = 1
                q.append(n)
        if y > 0:
            n = idx - w
            if mask_bytes[n] == 0 and ext[n] == 0:
                ext[n] = 1
                q.append(n)
        if y + 1 < h:
            n = idx + w
            if mask_bytes[n] == 0 and ext[n] == 0:
                ext[n] = 1
                q.append(n)

    out = bytearray(w * h)
    for i in range(w * h):
        out[i] = 0 if ext[i] else 255
    return out


def _connected_components(mask_bytes: bytearray, w: int, h: int) -> List[Dict[str, Any]]:
    """Find 4-connected foreground components with area, bbox, border touch, and pixel indices."""
    visited = bytearray(w * h)
    comps: List[Dict[str, Any]] = []
    for start in range(w * h):
        if mask_bytes[start] == 0 or visited[start]:
            continue
        q: deque[int] = deque([start])
        visited[start] = 1
        pixels: List[int] = []
        min_x, max_x = w, 0
        min_y, max_y = h, 0
        touches_top = False
        touches_bottom = False
        touches_left = False
        touches_right = False
        while q:
            idx = q.popleft()
            pixels.append(idx)
            x = idx % w
            y = idx // w
            if x < min_x:
                min_x = x
            if x > max_x:
                max_x = x
            if y < min_y:
                min_y = y
            if y > max_y:
                max_y = y
            if y == 0:
                touches_top = True
            if y == h - 1:
                touches_bottom = True
            if x == 0:
                touches_left = True
            if x == w - 1:
                touches_right = True
            if x > 0 and mask_bytes[idx - 1] and not visited[idx - 1]:
                visited[idx - 1] = 1
                q.append(idx - 1)
            if x + 1 < w and mask_bytes[idx + 1] and not visited[idx + 1]:
                visited[idx + 1] = 1
                q.append(idx + 1)
            if y > 0 and mask_bytes[idx - w] and not visited[idx - w]:
                visited[idx - w] = 1
                q.append(idx - w)
            if y + 1 < h and mask_bytes[idx + w] and not visited[idx + w]:
                visited[idx + w] = 1
                q.append(idx + w)
        comps.append(
            {
                "area": len(pixels),
                "pixels": pixels,
                "bbox": (min_x, min_y, max_x, max_y),
                "cx": (min_x + max_x) / (2.0 * w),
                "cy": (min_y + max_y) / (2.0 * h),
                "touches_top": touches_top,
                "touches_bottom": touches_bottom,
                "touches_left": touches_left,
                "touches_right": touches_right,
            }
        )
    comps.sort(key=lambda c: c["area"], reverse=True)
    return comps


# --- Marching Squares Contour Tracer (clean closed loops on binary mask) ---


def _trace_mask_contours(mask: Image.Image) -> List[Contour]:
    """Extract all closed outer contours from a 0/255 L-mode mask using Marching Squares.

    Returns contours in pixel coordinates (x right, y down).
    """
    w, h = mask.size
    # Pad by 2px of 0 around entire image so contours touching edges still close cleanly
    pw, ph = w + 4, h + 4
    padded = Image.new("L", (pw, ph), 0)
    padded.paste(mask, (2, 2))
    data = padded.tobytes()

    # Build directed boundary segments on the half-integer grid (doubled to integers: 0..2*pw)
    # Using exact marching squares edge table for cell (x, y) with corners:
    #   tl=(x,y), tr=(x+1,y), br=(x+1,y+1), bl=(x,y+1)
    # Midpoints in doubled coords:
    #   top=(2x+1, 2y), right=(2x+2, 2y+1), bottom=(2x+1, 2y+2), left=(2x, 2y+1)
    adj: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}

    def add_seg(a: Tuple[int, int], b: Tuple[int, int]) -> None:
        adj.setdefault(a, []).append(b)

    for y in range(ph - 1):
        row0 = y * pw
        row1 = (y + 1) * pw
        y2 = y * 2
        for x in range(pw - 1):
            tl = 1 if data[row0 + x] >= 128 else 0
            tr = 1 if data[row0 + x + 1] >= 128 else 0
            br = 1 if data[row1 + x + 1] >= 128 else 0
            bl = 1 if data[row1 + x] >= 128 else 0
            code = (tl << 3) | (tr << 2) | (br << 1) | bl
            if code == 0 or code == 15:
                continue
            x2 = x * 2
            top = (x2 + 1, y2)
            right = (x2 + 2, y2 + 1)
            bottom = (x2 + 1, y2 + 2)
            left = (x2, y2 + 1)

            # Consistently orient segments with foreground on the right (CW in image coords)
            if code == 1:
                add_seg(left, bottom)
            elif code == 2:
                add_seg(bottom, right)
            elif code == 3:
                add_seg(left, right)
            elif code == 4:
                add_seg(right, top)
            elif code == 5:
                add_seg(left, top)
                add_seg(right, bottom)
            elif code == 6:
                add_seg(bottom, top)
            elif code == 7:
                add_seg(left, top)
            elif code == 8:
                add_seg(top, left)
            elif code == 9:
                add_seg(top, bottom)
            elif code == 10:
                add_seg(top, right)
                add_seg(bottom, left)
            elif code == 11:
                add_seg(top, right)
            elif code == 12:
                add_seg(right, left)
            elif code == 13:
                add_seg(right, bottom)
            elif code == 14:
                add_seg(bottom, left)

    # Walk directed segments into closed loops
    loops: List[Contour] = []
    while adj:
        start = next(iter(adj))
        loop: Contour = []
        cur = start
        guard = 0
        while True:
            nxts = adj.get(cur)
            if not nxts:
                break
            nxt = nxts.pop()
            if not nxts:
                del adj[cur]
            # Convert doubled padded coords back to original pixel coords
            px = max(0.0, min(float(w), (cur[0] / 2.0) - 2.0))
            py = max(0.0, min(float(h), (cur[1] / 2.0) - 2.0))
            loop.append((px, py))
            cur = nxt
            guard += 1
            if cur == start or guard > pw * ph * 2:
                break
        if len(loop) >= 6:
            loops.append(loop)

    loops.sort(key=lambda pts: abs(_polygon_area_signed(pts)), reverse=True)
    return loops


# --- Auto-Trace Foreground Mask Builder ---


def trace_contour_from_image(
    img_bytes: bytes,
    *,
    mode: str = "auto",  # "auto" | "alpha" | "light_on_dark" | "dark_on_light" | "mask"
    threshold: int = 120,  # 10..245
    offset_mm: float = 0.0,
    smoothing: float = 1.0,  # 0.0..3.0
    label_w_in: float = 4.0,
    label_h_in: float = 4.5,
    keep_all_islands: bool = False,
) -> Dict[str, Any]:
    """Trace smooth closed normalized contour(s) from an artwork or mask image.

    Returns normalized contours where x in [0..1] (left->right) and y in [0..1] (bottom->top).
    """
    pil = Image.open(io.BytesIO(img_bytes))
    pil = ImageOps.exif_transpose(pil)
    orig_w, orig_h = pil.size

    # Work at ~560px max dimension for sub-100ms tracing & crisp ~0.2mm resolution
    max_dim = 560
    scale = min(1.0, max_dim / max(orig_w, orig_h, 1))
    tw = max(32, int(round(orig_w * scale)))
    th = max(32, int(round(orig_h * scale)))
    work = pil.resize((tw, th), Image.Resampling.BILINEAR)

    has_alpha = work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info)
    rgba = work.convert("RGBA")
    alpha_band = rgba.getchannel("A")
    a_bytes = alpha_band.tobytes()

    # Check if image actually has meaningful transparency (>3% transparent pixels)
    trans_count = sum(1 for v in a_bytes if v < 128)
    has_real_alpha = has_alpha and (trans_count / max(1, tw * th) > 0.03)

    eff_mode = mode
    if eff_mode == "auto":
        if has_real_alpha:
            eff_mode = "alpha"
        else:
            # Sample ring inside the middle 70% margins to see whether the card field is dark or light
            gray = rgba.convert("L")
            g_bytes = gray.tobytes()
            samples = []
            for y_frac in (0.18, 0.30, 0.50, 0.70, 0.82):
                yy = int(y_frac * (th - 1))
                for x_frac in (0.04, 0.08, 0.92, 0.96):
                    xx = int(x_frac * (tw - 1))
                    samples.append(g_bytes[yy * tw + xx])
            median_bg = sorted(samples)[len(samples) // 2] if samples else 128
            eff_mode = "light_on_dark" if median_bg < 135 else "dark_on_light"

    thr = max(10, min(245, int(threshold)))

    if eff_mode == "alpha" or (eff_mode == "mask" and has_real_alpha):
        raw_mask = bytearray(255 if v >= min(240, max(16, thr)) else 0 for v in a_bytes)
        mask_img = Image.frombytes("L", (tw, th), bytes(raw_mask))
        mask_img = _morph_open(mask_img, 1)
    elif eff_mode == "mask":
        # Non-alpha B&W mask: assume bright (or dark if corners are bright) is foreground
        gray = rgba.convert("L")
        gb = gray.tobytes()
        corners = [gb[0], gb[tw - 1], gb[(th - 1) * tw], gb[th * tw - 1]]
        bg_bright = sum(corners) / 4.0 > 128
        if bg_bright:
            raw_mask = bytearray(255 if v < (255 - thr) else 0 for v in gb)
        else:
            raw_mask = bytearray(255 if v >= thr else 0 for v in gb)
        mask_img = Image.frombytes("L", (tw, th), bytes(raw_mask))
        mask_img = _morph_open(mask_img, 1)
    elif eff_mode == "light_on_dark":
        # Emblem with bright edge/body or vivid color on a dark neutral background
        # (e.g. collector sticker card with dark charcoal field, gray halftone dots & corner marks).
        # Including RGB chroma prevents dark vivid art (like purple belts/tires) from dropping out
        # while strictly rejecting neutral gray background texture & corner brackets.
        rgb = rgba.convert("RGB")
        rb = rgb.tobytes()
        raw_mask = bytearray(tw * th)
        chroma_thr = 45
        for i in range(tw * th):
            off = i * 3
            r = rb[off]
            g = rb[off + 1]
            b = rb[off + 2]
            lum = (77 * r + 150 * g + 29 * b) >> 8
            if lum >= thr:
                raw_mask[i] = 255
            elif lum >= 35:
                mx = r if r >= g and r >= b else (g if g >= b else b)
                mn = r if r <= g and r <= b else (g if g <= b else b)
                if (mx - mn) >= chroma_thr:
                    raw_mask[i] = 255
        mask_img = Image.frombytes("L", (tw, th), bytes(raw_mask))
        # Open radius 1 erases 1px specks & thin decorative corner marks without erasing 2-4px sticker borders;
        # close radius 2 bridges narrow dark creases inside the emblem without bridging to outer card bars.
        mask_img = _morph_open(mask_img, 1)
        mask_img = _morph_close(mask_img, 2)
    else:
        # dark_on_light: colored/dark emblem on a light/white background
        rgb = rgba.convert("RGB")
        rb = rgb.tobytes()
        # Estimate background color from outer left/right middle edges
        bg_r, bg_g, bg_b = 255, 255, 255
        sr, sg, sb = [], [], []
        for y_frac in (0.18, 0.35, 0.50, 0.65, 0.82):
            yy = int(y_frac * (th - 1))
            for x_frac in (0.03, 0.97):
                xx = int(x_frac * (tw - 1))
                off = (yy * tw + xx) * 3
                sr.append(rb[off])
                sg.append(rb[off + 1])
                sb.append(rb[off + 2])
        if sr:
            sr.sort(); sg.sort(); sb.sort()
            m = len(sr) // 2
            bg_r, bg_g, bg_b = sr[m], sg[m], sb[m]
        # Color distance from background
        dist_thr = max(12, 255 - thr)
        raw_mask = bytearray(tw * th)
        for i in range(tw * th):
            off = i * 3
            dr = abs(rb[off] - bg_r)
            dg = abs(rb[off + 1] - bg_g)
            db = abs(rb[off + 2] - bg_b)
            if max(dr, dg, db) >= dist_thr:
                raw_mask[i] = 255
        mask_img = Image.frombytes("L", (tw, th), bytes(raw_mask))
        mask_img = _morph_open(mask_img, 1)
        mask_img = _morph_close(mask_img, 2)

    # Select foreground component(s)
    mb = bytearray(mask_img.tobytes())
    comps = _connected_components(mb, tw, th)
    if not comps:
        raise ValueError("No foreground emblem found. Try adjusting the Trace Threshold or Mode.")

    total_area = tw * th
    min_island_area = max(60, int(total_area * 0.008))

    if eff_mode in ("light_on_dark", "dark_on_light") and not keep_all_islands:
        # Prefer components that do NOT span the full top/bottom banner edges,
        # scoring by area and centrality so the main center emblem wins cleanly!
        interior = [
            c
            for c in comps
            if c["area"] >= min_island_area and not (c["touches_top"] or c["touches_bottom"])
        ]
        pool = interior if interior else [c for c in comps if c["area"] >= min_island_area] or comps[:1]

        def score_comp(c: Dict[str, Any]) -> float:
            dist_center = math.hypot(c["cx"] - 0.5, c["cy"] - 0.5)
            return c["area"] * max(0.15, 1.2 - dist_center * 1.4)

        best = max(pool, key=score_comp)
        selected_comps = [best]
    elif keep_all_islands:
        selected_comps = [c for c in comps if c["area"] >= min_island_area] or comps[:1]
    else:
        # Alpha / mask mode: keep primary component (or all significant islands if multi-sticker sheet)
        selected_comps = [c for c in comps if c["area"] >= min_island_area] or comps[:1]

    # Rebuild clean mask from selected component(s) and fill all interior holes!
    clean_mb = bytearray(tw * th)
    for c in selected_comps:
        for idx in c["pixels"]:
            clean_mb[idx] = 255
    filled_mb = _fill_holes(clean_mb, tw, th)
    filled_img = Image.frombytes("L", (tw, th), bytes(filled_mb))

    # Apply physical offset in mm converted to trace-grid pixels
    px_per_in_avg = ((tw / max(0.25, label_w_in)) + (th / max(0.25, label_h_in))) / 2.0
    offset_px = (float(offset_mm) / 25.4) * px_per_in_avg
    if abs(offset_px) >= 0.4:
        filled_img = _offset_binary_mask(filled_img, offset_px)

    # Trace closed contours via Marching Squares
    raw_loops = _trace_mask_contours(filled_img)
    if not raw_loops:
        raise ValueError("Contour disappeared after negative offset — try a smaller negative offset.")

    # Convert to normalized [0..1, 0..1] with bottom-left origin, smooth & simplify
    sm = max(0.0, min(3.0, float(smoothing)))
    rdp_eps_norm = (0.0012 + sm * 0.0014)  # gentle simplification in normalized units
    chaikin_iters = 2 if sm >= 0.4 else (1 if sm > 0.05 else 0)

    contours_out: List[Contour] = []
    min_norm_area = 0.003
    for loop in raw_loops:
        norm_pts: Contour = [(px / tw, 1.0 - (py / th)) for (px, py) in loop]
        if abs(_polygon_area_signed(norm_pts)) < min_norm_area and contours_out:
            continue
        # Simplify raw stair-step edges first, then apply Chaikin corner smoothing, then final light simplify
        simp = _simplify_closed_polygon(norm_pts, rdp_eps_norm)
        if chaikin_iters > 0:
            simp = _chaikin_smooth_closed(simp, iterations=chaikin_iters)
            simp = _simplify_closed_polygon(simp, rdp_eps_norm * 0.45)
        if len(simp) >= 3:
            contours_out.append([(round(x, 5), round(y, 5)) for (x, y) in simp])

    if not contours_out:
        raise ValueError("Could not extract a valid contour. Try adjusting threshold or smoothing.")

    # Compute bounding box of traced contour(s) in normalized space
    all_pts = [p for c in contours_out for p in c]
    bx0 = min(p[0] for p in all_pts)
    bx1 = max(p[0] for p in all_pts)
    by0 = min(p[1] for p in all_pts)
    by1 = max(p[1] for p in all_pts)

    return {
        "mode_used": eff_mode,
        "threshold": thr,
        "offset_mm": round(float(offset_mm), 2),
        "smoothing": round(sm, 2),
        "contour_count": len(contours_out),
        "point_count": sum(len(c) for c in contours_out),
        "bbox_norm": {"x0": round(bx0, 4), "y0": round(by0, 4), "x1": round(bx1, 4), "y1": round(by1, 4)},
        "contours": [[[x, y] for (x, y) in c] for c in contours_out],
    }


# --- Vector SVG & PDF/.AI CutContour Parsers ---


def _sample_cubic(p0: Point, p1: Point, p2: Point, p3: Point, steps: int = 12) -> List[Point]:
    pts: List[Point] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _sample_quad(p0: Point, p1: Point, p2: Point, steps: int = 10) -> List[Point]:
    pts: List[Point] = []
    for i in range(1, steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**2 * p0[0] + 2 * mt * t * p1[0] + t**2 * p2[0]
        y = mt**2 * p0[1] + 2 * mt * t * p1[1] + t**2 * p2[1]
        pts.append((x, y))
    return pts


def _parse_svg_path_d(d: str) -> List[Contour]:
    """Parse an SVG path `d` attribute into flattened polyline subpaths."""
    tokens = re.findall(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d)
    loops: List[Contour] = []
    cur_loop: Contour = []
    cx, cy = 0.0, 0.0
    sx, sy = 0.0, 0.0
    last_ctrl: Optional[Point] = None
    cmd = ""
    i = 0

    def next_f() -> float:
        nonlocal i
        v = float(tokens[i])
        i += 1
        return v

    def is_num() -> bool:
        return i < len(tokens) and not tokens[i].isalpha()

    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
        if cmd in ("M", "m"):
            if len(cur_loop) >= 3:
                loops.append(cur_loop)
            cur_loop = []
            first = True
            while is_num():
                x, y = next_f(), next_f()
                if cmd == "m":
                    x += cx
                    y += cy
                cx, cy = x, y
                if first:
                    sx, sy = cx, cy
                    cur_loop.append((cx, cy))
                    first = False
                    cmd = "l" if cmd == "m" else "L"
                else:
                    cur_loop.append((cx, cy))
            last_ctrl = None
        elif cmd in ("L", "l"):
            while is_num():
                x, y = next_f(), next_f()
                if cmd == "l":
                    x += cx
                    y += cy
                cx, cy = x, y
                cur_loop.append((cx, cy))
            last_ctrl = None
        elif cmd in ("H", "h"):
            while is_num():
                x = next_f()
                cx = cx + x if cmd == "h" else x
                cur_loop.append((cx, cy))
            last_ctrl = None
        elif cmd in ("V", "v"):
            while is_num():
                y = next_f()
                cy = cy + y if cmd == "v" else y
                cur_loop.append((cx, cy))
            last_ctrl = None
        elif cmd in ("C", "c"):
            while is_num():
                x1, y1, x2, y2, x, y = next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
                if cmd == "c":
                    x1 += cx; y1 += cy; x2 += cx; y2 += cy; x += cx; y += cy
                cur_loop.extend(_sample_cubic((cx, cy), (x1, y1), (x2, y2), (x, y)))
                last_ctrl = (x2, y2)
                cx, cy = x, y
        elif cmd in ("S", "s"):
            while is_num():
                x2, y2, x, y = next_f(), next_f(), next_f(), next_f()
                if cmd == "s":
                    x2 += cx; y2 += cy; x += cx; y += cy
                if last_ctrl is not None:
                    x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
                else:
                    x1, y1 = cx, cy
                cur_loop.extend(_sample_cubic((cx, cy), (x1, y1), (x2, y2), (x, y)))
                last_ctrl = (x2, y2)
                cx, cy = x, y
        elif cmd in ("Q", "q"):
            while is_num():
                x1, y1, x, y = next_f(), next_f(), next_f(), next_f()
                if cmd == "q":
                    x1 += cx; y1 += cy; x += cx; y += cy
                cur_loop.extend(_sample_quad((cx, cy), (x1, y1), (x, y)))
                last_ctrl = (x1, y1)
                cx, cy = x, y
        elif cmd in ("T", "t"):
            while is_num():
                x, y = next_f(), next_f()
                if cmd == "t":
                    x += cx; y += cy
                if last_ctrl is not None:
                    x1, y1 = 2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]
                else:
                    x1, y1 = cx, cy
                cur_loop.extend(_sample_quad((cx, cy), (x1, y1), (x, y)))
                last_ctrl = (x1, y1)
                cx, cy = x, y
        elif cmd in ("A", "a"):
            while is_num():
                _rx, _ry, _rot, _large, _sweep, x, y = (
                    next_f(), next_f(), next_f(), next_f(), next_f(), next_f(), next_f()
                )
                if cmd == "a":
                    x += cx; y += cy
                cx, cy = x, y
                cur_loop.append((cx, cy))
            last_ctrl = None
        elif cmd in ("Z", "z"):
            cx, cy = sx, sy
            if len(cur_loop) >= 3:
                loops.append(cur_loop)
            cur_loop = []
            last_ctrl = None
        else:
            break

    if len(cur_loop) >= 3:
        loops.append(cur_loop)
    return loops


def extract_contour_from_svg(svg_bytes: bytes) -> Dict[str, Any]:
    """Extract normalized closed contour(s) from an SVG cut file."""
    root = ET.fromstring(svg_bytes)
    vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    if vb:
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", vb)]
        vx, vy, vw, vh = nums[0], nums[1], nums[2], nums[3]
    else:
        vx, vy = 0.0, 0.0
        w_m = re.findall(r"[\d.]+", root.attrib.get("width", "100"))
        h_m = re.findall(r"[\d.]+", root.attrib.get("height", "100"))
        vw = float(w_m[0]) if w_m else 100.0
        vh = float(h_m[0]) if h_m else 100.0

    raw_loops: List[Contour] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag == "path" and elem.attrib.get("d"):
            raw_loops.extend(_parse_svg_path_d(elem.attrib["d"]))
        elif tag in ("polygon", "polyline") and elem.attrib.get("points"):
            nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", elem.attrib["points"])]
            pts = [(nums[j], nums[j + 1]) for j in range(0, len(nums) - 1, 2)]
            if len(pts) >= 3:
                raw_loops.append(pts)
        elif tag == "circle":
            cx = float(elem.attrib.get("cx", 0))
            cy = float(elem.attrib.get("cy", 0))
            r = float(elem.attrib.get("r", 0))
            if r > 0:
                raw_loops.append([(cx + r * math.cos(2 * math.pi * k / 72), cy + r * math.sin(2 * math.pi * k / 72)) for k in range(72)])
        elif tag == "ellipse":
            cx = float(elem.attrib.get("cx", 0))
            cy = float(elem.attrib.get("cy", 0))
            rx = float(elem.attrib.get("rx", 0))
            ry = float(elem.attrib.get("ry", 0))
            if rx > 0 and ry > 0:
                raw_loops.append([(cx + rx * math.cos(2 * math.pi * k / 72), cy + ry * math.sin(2 * math.pi * k / 72)) for k in range(72)])
        elif tag == "rect":
            x = float(elem.attrib.get("x", 0))
            y = float(elem.attrib.get("y", 0))
            rw = float(elem.attrib.get("width", 0))
            rh = float(elem.attrib.get("height", 0))
            if rw > 0 and rh > 0:
                raw_loops.append([(x, y), (x + rw, y), (x + rw, y + rh), (x, y + rh)])

    if not raw_loops:
        raise ValueError("No vector paths or shapes found in SVG file.")

    # Normalize to [0..1, 0..1] (bottom-left origin)
    contours_out: List[Contour] = []
    for loop in raw_loops:
        norm = [(round((px - vx) / max(1e-6, vw), 5), round(1.0 - (py - vy) / max(1e-6, vh), 5)) for (px, py) in loop]
        if len(norm) >= 3:
            contours_out.append(norm)

    all_pts = [p for c in contours_out for p in c]
    return {
        "mode_used": "svg",
        "contour_count": len(contours_out),
        "point_count": sum(len(c) for c in contours_out),
        "bbox_norm": {
            "x0": round(min(p[0] for p in all_pts), 4),
            "y0": round(min(p[1] for p in all_pts), 4),
            "x1": round(max(p[0] for p in all_pts), 4),
            "y1": round(max(p[1] for p in all_pts), 4),
        },
        "contours": [[[x, y] for (x, y) in c] for c in contours_out],
    }


def extract_contour_from_pdf(pdf_bytes: bytes) -> Dict[str, Any]:
    """Extract vector cut contour paths from a PDF or PDF-compatible .AI file.

    Prefers stroked vector paths (especially magenta/cyan CutContour spot strokes)
    or falls back to the largest non-page-border closed vector path.
    """
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if doc.page_count == 0:
            raise ValueError("PDF/AI file has no pages.")
        page = doc[0]
        rect = page.rect
        pw, ph = max(1.0, rect.width), max(1.0, rect.height)
        drawings = page.get_drawings()

        scored: List[Tuple[int, float, Contour]] = []
        for d in drawings:
            pts: Contour = []
            for item in d.get("items", []):
                kind = item[0]
                if kind == "l":
                    p0, p1 = item[1], item[2]
                    if not pts:
                        pts.append((p0.x, p0.y))
                    pts.append((p1.x, p1.y))
                elif kind == "c":
                    p0, p1, p2, p3 = item[1], item[2], item[3], item[4]
                    if not pts:
                        pts.append((p0.x, p0.y))
                    pts.extend(_sample_cubic((p0.x, p0.y), (p1.x, p1.y), (p2.x, p2.y), (p3.x, p3.y), steps=10))
                elif kind == "re":
                    r = item[1]
                    pts = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
            if len(pts) < 3:
                continue
            norm = [(round((px - rect.x0) / pw, 5), round(1.0 - (py - rect.y0) / ph, 5)) for (px, py) in pts]
            area = abs(_polygon_area_signed(norm))
            if area < 0.005 or area > 0.98:
                continue  # skip tiny speckles and full-page artboard boxes
            # Boost stroked, unfilled paths (classic CutContour / dieline style!)
            col = d.get("color")
            fill = d.get("fill")
            priority = 0
            if col is not None and fill is None:
                priority += 2
                # Magenta/Pink/Cyan cutline strokes get highest priority
                if isinstance(col, (tuple, list)) and len(col) == 3:
                    r, g, b = col
                    if (r > 0.7 and b > 0.5 and g < 0.4) or (b > 0.7 and g > 0.6 and r < 0.4):
                        priority += 3
            scored.append((priority, area, norm))
    finally:
        doc.close()

    if not scored:
        raise ValueError("No vector cut paths found in PDF/AI. Try Auto-Trace instead.")

    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    top_pri = scored[0][0]
    chosen = [c for (p, _a, c) in scored if p == top_pri][:12]
    all_pts = [pt for c in chosen for pt in c]
    return {
        "mode_used": "pdf_vector",
        "contour_count": len(chosen),
        "point_count": sum(len(c) for c in chosen),
        "bbox_norm": {
            "x0": round(min(p[0] for p in all_pts), 4),
            "y0": round(min(p[1] for p in all_pts), 4),
            "x1": round(max(p[0] for p in all_pts), 4),
            "y1": round(max(p[1] for p in all_pts), 4),
        },
        "contours": [[[x, y] for (x, y) in c] for c in chosen],
    }
