"""Geometry, sheet/panel auto-packing, box targeting, vector PDF, and Siser Romeo PLT generation."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass, field
from typing import Dict, List, Literal, Optional, Tuple

from PIL import Image, ImageOps
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas

# Physical constants
PT_PER_IN = 72.0
MM_PER_IN = 25.4
HPGL_PER_IN = 1016.0  # 40 units/mm * 25.4 mm/in

ShapeType = Literal["circle", "oval", "rect", "rounded_rect", "custom"]
PackMode = Literal["auto", "grid", "grid_rot", "hex_h", "hex_v"]
SplitMode = Literal["none", "manual", "box"]


@dataclass
class SheetSpec:
    sheet_w: float = 13.0
    sheet_h: float = 19.0
    top_band: float = 0.85       # Matless top roller grip zone (in)
    margin_left: float = 0.15    # Printable/safe left margin (in)
    margin_right: float = 0.15   # Printable/safe right margin (in)
    margin_bottom: float = 0.15  # Printable/safe bottom margin (in)
    mark_buffer_mm: float = 0.5  # Buffer between bleed/cut bbox and L-mark centerline (mm)
    mark_length_mm: float = 7.0  # Siser Romeo L-mark arm length (mm)
    mark_stroke_mm: float = 1.0  # Siser Romeo L-mark stroke thickness (mm)
    show_corner_arrow: bool = True


@dataclass
class SplitSpec:
    mode: SplitMode = "none"
    split_rows: int = 1          # Horizontal panels (1 = unsplit, 2 = 2 halves, 3 = 3 strips)
    split_cols: int = 1          # Vertical panels (1 = unsplit, 2 = 2 columns)
    gutter_in: float = 0.25      # Trimmer gutter gap between adjacent panels (in)
    box_w: float = 14.0          # Target box inside width (in)
    box_h: float = 10.0          # Target box inside height (in)
    box_clearance: float = 0.25  # Slide-in clearance per dimension (in)
    trim_ticks: bool = True      # Draw faint gray edge trim ticks along gutter centerlines


@dataclass
class LabelSpec:
    shape: ShapeType = "circle"
    width: float = 3.1           # Finished cut width (in) — diameter for circle
    height: float = 3.1          # Finished cut height (in) — ignored for circle
    corner_radius: float = 0.25  # Rounded rect corner radius (in)
    bleed: float = 0.0           # Bleed outside cut line (in)
    gap: float = 0.06            # Minimum gap between finished cut lines (in)
    pack_mode: PackMode = "auto"
    custom_contours: List[List[Tuple[float, float]]] = field(default_factory=list)
    art_contours: Dict[str, List[List[Tuple[float, float]]]] = field(default_factory=dict)
    kiss_cut_card: bool = False  # Print full rectangular card while cutting only inner custom contour(s)
    card_trim_ticks: bool = True # Faint sheet-edge trim ticks aligned to card boundaries in kiss-cut card mode
    cut_outer_card: bool = False # Also kiss-cut outer card rectangle so white webbing peels off cleanly
    outer_card_radius: float = 0.0    # Optional rounded corner radius for outer card cut (in)
    outer_card_inset_mm: float = 0.0  # Optional inward inset for outer card cut (mm, prevents white hairline)


@dataclass
class CalibrationSpec:
    scale_x: float = 1.0         # Width scale multiplier (carriage axis)
    scale_y: float = 1.0         # Height scale multiplier (feed axis)
    offset_x_mm: float = 0.0     # Fine cut shift along carriage axis (mm)
    offset_y_mm: float = 0.0     # Fine cut shift along feed axis (mm)
    overcut_mm: float = 0.5      # Blade loop overcut (mm)


@dataclass
class PanelRect:
    row: int
    col: int
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class Slot:
    index: int
    cx: float       # Center X from sheet left (in)
    cy: float       # Center Y from sheet bottom (in)
    w: float        # Effective finished width on sheet (in)
    h: float        # Effective finished height on sheet (in)
    rotated: bool   # True if label was rotated 90 deg for packing
    enabled: bool = True
    art_id: Optional[str] = None
    panel_row: int = 0
    panel_col: int = 0


@dataclass
class SplitResult:
    mode_used: str
    rows: int
    cols: int
    gutter_in: float
    panels: List[PanelRect]
    horiz_cuts: List[float]   # Y coords (in from bottom) for horizontal trimmer slices
    vert_cuts: List[float]    # X coords (in from left) for vertical trimmer slices
    piece_w: float            # Resulting trimmed piece width (in)
    piece_h: float            # Resulting trimmed piece height (in)
    trim_top_band: bool       # True if top roller band should be trimmed to hit piece_h
    summary: str


@dataclass
class LayoutResult:
    mode_used: str
    candidates: List[Dict[str, object]]
    slots: List[Slot]
    # Registration mark centerline box (in inches from sheet bottom-left)
    mark_left: float
    mark_bottom: float
    mark_right: float
    mark_top: float
    usable_left: float
    usable_bottom: float
    usable_right: float
    usable_top: float
    split: SplitResult

    @property
    def mark_w(self) -> float:
        return max(0.0, self.mark_right - self.mark_left)

    @property
    def mark_h(self) -> float:
        return max(0.0, self.mark_top - self.mark_bottom)


def _effective_dims(label: LabelSpec, rotated: bool = False) -> Tuple[float, float]:
    if label.shape == "circle":
        return (label.width, label.width)
    if rotated:
        return (label.height, label.width)
    return (label.width, label.height)


def _pack_grid(
    usable_w: float, usable_h: float, w: float, h: float, gap: float, rotated: bool
) -> List[Tuple[float, float, float, float, bool]]:
    if w <= 0 or h <= 0 or w > usable_w + 1e-6 or h > usable_h + 1e-6:
        return []
    cols = max(0, int(math.floor((usable_w + gap + 1e-6) / (w + gap))))
    rows = max(0, int(math.floor((usable_h + gap + 1e-6) / (h + gap))))
    if cols == 0 or rows == 0:
        return []
    total_w = cols * w + (cols - 1) * gap
    total_h = rows * h + (rows - 1) * gap
    ox = (usable_w - total_w) / 2.0
    oy = (usable_h - total_h) / 2.0
    pts = []
    for r in range(rows):
        for c in range(cols):
            cx = ox + c * (w + gap) + w / 2.0
            cy = oy + r * (h + gap) + h / 2.0
            pts.append((cx, cy, w, h, rotated))
    return pts


def _pack_hex_horizontal(
    usable_w: float, usable_h: float, w: float, h: float, gap: float, rotated: bool
) -> List[Tuple[float, float, float, float, bool]]:
    """Staggered horizontal rows (great for circles/ovals)."""
    if w <= 0 or h <= 0 or w > usable_w + 1e-6 or h > usable_h + 1e-6:
        return []
    dx = w + gap
    dy = (h + gap) * (math.sqrt(3.0) / 2.0)

    best: List[Tuple[float, float, float, float, bool]] = []
    for stagger_parity in (1, 0):
        pts: List[Tuple[float, float, float, float, bool]] = []
        r = 0
        while True:
            cy = h / 2.0 + r * dy
            if cy + h / 2.0 > usable_h + 1e-6:
                break
            offset_x = (dx / 2.0) if (r % 2 == stagger_parity) else 0.0
            c = 0
            while True:
                cx = w / 2.0 + offset_x + c * dx
                if cx + w / 2.0 > usable_w + 1e-6:
                    break
                pts.append((cx, cy, w, h, rotated))
                c += 1
            r += 1
        if len(pts) > len(best):
            best = pts

    if not best:
        return []
    min_x = min(p[0] - p[2] / 2.0 for p in best)
    max_x = max(p[0] + p[2] / 2.0 for p in best)
    min_y = min(p[1] - p[3] / 2.0 for p in best)
    max_y = max(p[1] + p[3] / 2.0 for p in best)
    sx = (usable_w - (max_x - min_x)) / 2.0 - min_x
    sy = (usable_h - (max_y - min_y)) / 2.0 - min_y
    return [(cx + sx, cy + sy, cw, ch, rot) for (cx, cy, cw, ch, rot) in best]


def _pack_hex_vertical(
    usable_w: float, usable_h: float, w: float, h: float, gap: float, rotated: bool
) -> List[Tuple[float, float, float, float, bool]]:
    """Staggered vertical columns (often maximizes tall-sheet circle yield)."""
    if w <= 0 or h <= 0 or w > usable_w + 1e-6 or h > usable_h + 1e-6:
        return []
    dy = h + gap
    dx = (w + gap) * (math.sqrt(3.0) / 2.0)

    best: List[Tuple[float, float, float, float, bool]] = []
    for stagger_parity in (1, 0):
        pts: List[Tuple[float, float, float, float, bool]] = []
        c = 0
        while True:
            cx = w / 2.0 + c * dx
            if cx + w / 2.0 > usable_w + 1e-6:
                break
            offset_y = (dy / 2.0) if (c % 2 == stagger_parity) else 0.0
            r = 0
            while True:
                cy = h / 2.0 + offset_y + r * dy
                if cy + h / 2.0 > usable_h + 1e-6:
                    break
                pts.append((cx, cy, w, h, rotated))
                r += 1
            c += 1
        if len(pts) > len(best):
            best = pts

    if not best:
        return []
    min_x = min(p[0] - p[2] / 2.0 for p in best)
    max_x = max(p[0] + p[2] / 2.0 for p in best)
    min_y = min(p[1] - p[3] / 2.0 for p in best)
    max_y = max(p[1] + p[3] / 2.0 for p in best)
    sx = (usable_w - (max_x - min_x)) / 2.0 - min_x
    sy = (usable_h - (max_y - min_y)) / 2.0 - min_y
    return [(cx + sx, cy + sy, cw, ch, rot) for (cx, cy, cw, ch, rot) in best]


def _pack_panel_candidates(
    panel_w: float, panel_h: float, label: LabelSpec
) -> Dict[str, Tuple[str, List[Tuple[float, float, float, float, bool]]]]:
    eff_gap = max(0.0, label.gap)
    w0, h0 = _effective_dims(label, rotated=False)
    w90, h90 = _effective_dims(label, rotated=True)

    cands: Dict[str, Tuple[str, List[Tuple[float, float, float, float, bool]]]] = {}
    cands["grid"] = ("Grid", _pack_grid(panel_w, panel_h, w0, h0, eff_gap, False))

    if label.shape != "circle" and abs(w0 - h0) > 1e-4:
        cands["grid_rot"] = ("Grid (90°)", _pack_grid(panel_w, panel_h, w90, h90, eff_gap, True))

    if label.shape in ("circle", "oval"):
        cands["hex_h"] = ("Hex (Rows)", _pack_hex_horizontal(panel_w, panel_h, w0, h0, eff_gap, False))
        cands["hex_v"] = ("Hex (Columns)", _pack_hex_vertical(panel_w, panel_h, w0, h0, eff_gap, False))
        if label.shape == "oval" and abs(w0 - h0) > 1e-4:
            hex_h_rot = _pack_hex_horizontal(panel_w, panel_h, w90, h90, eff_gap, True)
            if len(hex_h_rot) > len(cands["hex_h"][1]):
                cands["hex_h"] = ("Hex Rows (90°)", hex_h_rot)
            hex_v_rot = _pack_hex_vertical(panel_w, panel_h, w90, h90, eff_gap, True)
            if len(hex_v_rot) > len(cands["hex_v"][1]):
                cands["hex_v"] = ("Hex Cols (90°)", hex_v_rot)
    return cands


def _choose_pack_mode(
    cands: Dict[str, Tuple[str, List[Tuple[float, float, float, float, bool]]]],
    requested_mode: str,
) -> str:
    if requested_mode != "auto" and requested_mode in cands:
        return requested_mode
    tie_order = {"grid": 0, "grid_rot": 1, "hex_v": 2, "hex_h": 3}
    return max(cands.keys(), key=lambda k: (len(cands[k][1]), -tie_order.get(k, 9)))


def _build_grid_panels(
    usable_left: float,
    usable_bottom: float,
    usable_w: float,
    usable_h: float,
    rows: int,
    cols: int,
    gutter: float,
    sheet: SheetSpec,
    trim_right_x: Optional[float] = None,
    trim_top_y: Optional[float] = None,
) -> SplitResult:
    rows = max(1, rows)
    cols = max(1, cols)
    eff_gutter = max(0.0, gutter) if (rows > 1 or cols > 1) else 0.0

    panel_w = max(0.0, (usable_w - (cols - 1) * eff_gutter) / cols)
    panel_h = max(0.0, (usable_h - (rows - 1) * eff_gutter) / rows)

    panels: List[PanelRect] = []
    for r in range(rows):
        y0 = usable_bottom + r * (panel_h + eff_gutter)
        y1 = y0 + panel_h
        for c in range(cols):
            x0 = usable_left + c * (panel_w + eff_gutter)
            x1 = x0 + panel_w
            panels.append(PanelRect(row=r, col=c, x0=x0, y0=y0, x1=x1, y1=y1))

    horiz_cuts: List[float] = []
    for r in range(1, rows):
        y_cut = usable_bottom + r * panel_h + (r - 0.5) * eff_gutter
        horiz_cuts.append(y_cut)

    vert_cuts: List[float] = []
    for c in range(1, cols):
        x_cut = usable_left + c * panel_w + (c - 0.5) * eff_gutter
        vert_cuts.append(x_cut)

    if trim_right_x is not None and trim_right_x < sheet.sheet_w - 0.05:
        vert_cuts.append(trim_right_x)
    trim_top_band = False
    if trim_top_y is not None and trim_top_y < sheet.sheet_h - 0.05:
        horiz_cuts.append(trim_top_y)
        trim_top_band = True

    # Calculate max physical cut piece size
    x_bounds = [0.0] + sorted(vert_cuts) + ([sheet.sheet_w] if trim_right_x is None else [])
    y_bounds = [0.0] + sorted(horiz_cuts) + ([sheet.sheet_h] if trim_top_y is None else [])
    piece_w = max(x_bounds[i + 1] - x_bounds[i] for i in range(len(x_bounds) - 1)) if len(x_bounds) > 1 else sheet.sheet_w
    piece_h = max(y_bounds[i + 1] - y_bounds[i] for i in range(len(y_bounds) - 1)) if len(y_bounds) > 1 else sheet.sheet_h

    piece_count = rows * cols
    if piece_count == 1 and not horiz_cuts and not vert_cuts:
        summary = f'Full sheet ({sheet.sheet_w:.2f}" × {sheet.sheet_h:.2f}")'
    else:
        cuts_desc = f"{len(horiz_cuts)}H/{len(vert_cuts)}V trim"
        summary = f'{piece_count} pieces @ {piece_w:.2f}" × {piece_h:.2f}" ({cuts_desc})'

    return SplitResult(
        mode_used="manual" if piece_count > 1 else "none",
        rows=rows,
        cols=cols,
        gutter_in=eff_gutter,
        panels=panels,
        horiz_cuts=sorted(horiz_cuts),
        vert_cuts=sorted(vert_cuts),
        piece_w=piece_w,
        piece_h=piece_h,
        trim_top_band=trim_top_band,
        summary=summary,
    )


def _solve_box_splits(
    sheet: SheetSpec,
    label: LabelSpec,
    split: SplitSpec,
    usable_left: float,
    usable_bottom: float,
    usable_w: float,
    usable_h: float,
) -> SplitResult:
    """Find optimal horizontal/vertical trimmer splits so every cut piece fits inside target box."""
    lim_a = max(1.0, split.box_w - split.box_clearance)
    lim_b = max(1.0, split.box_h - split.box_clearance)
    gutter = max(0.0, split.gutter_in)

    inset_x_left = usable_left
    inset_x_right = sheet.sheet_w - (usable_left + usable_w)
    inset_y_bottom = usable_bottom
    usable_top = usable_bottom + usable_h

    # Try both box orientations (W x H and H x W)
    orientations = [(lim_a, lim_b)]
    if abs(lim_a - lim_b) > 1e-4:
        orientations.append((lim_b, lim_a))

    best_score = None
    best_result: Optional[SplitResult] = None

    for max_pw, max_ph in orientations:
        for cols in range(1, 5):
            # Physical width per col without outer trim = sheet.sheet_w / cols
            if sheet.sheet_w / cols <= max_pw + 1e-4:
                eff_usable_w = usable_w
                trim_right_x = None
                extra_trim_w = 0
            else:
                # Cap total physical width to cols * max_pw (trim excess off right side)
                capped_phys_w = min(sheet.sheet_w, cols * max_pw)
                eff_usable_w = capped_phys_w - inset_x_left - max(0.12, inset_x_right)
                if eff_usable_w <= 0.5:
                    continue
                trim_right_x = capped_phys_w
                extra_trim_w = 1

            for rows in range(1, 5):
                # Option A: Don't trim top roller band if full sheet / rows fits in max_ph
                # Option B: Trim top roller band at y = usable_top + 0.12" so active height fits in rows * max_ph
                top_trim_line = min(sheet.sheet_h, usable_top + 0.12)
                height_options = []
                if sheet.sheet_h / rows <= max_ph + 1e-4:
                    height_options.append((usable_h, None, 0))
                if top_trim_line / rows <= max_ph + 1e-4:
                    height_options.append((usable_h, top_trim_line, 1))
                elif rows * max_ph > inset_y_bottom + 0.5:
                    capped_phys_h = min(top_trim_line, rows * max_ph)
                    eff_h = capped_phys_h - inset_y_bottom - 0.12
                    if eff_h > 0.5:
                        height_options.append((eff_h, capped_phys_h, 1))

                for eff_usable_h, trim_top_y, extra_trim_h in height_options:
                    sr = _build_grid_panels(
                        usable_left=usable_left,
                        usable_bottom=usable_bottom,
                        usable_w=eff_usable_w,
                        usable_h=eff_usable_h,
                        rows=rows,
                        cols=cols,
                        gutter=gutter,
                        sheet=sheet,
                        trim_right_x=trim_right_x,
                        trim_top_y=trim_top_y,
                    )
                    # Verify every physical cut piece fits inside (max_pw, max_ph)
                    if sr.piece_w > max_pw + 0.02 or sr.piece_h > max_ph + 0.02:
                        continue

                    pw = sr.panels[0].x1 - sr.panels[0].x0
                    ph = sr.panels[0].y1 - sr.panels[0].y0
                    cands = _pack_panel_candidates(pw, ph, label)
                    chosen_mode = _choose_pack_mode(cands, label.pack_mode)
                    per_panel = len(cands[chosen_mode][1])
                    if per_panel == 0:
                        continue
                    total_labels = per_panel * rows * cols
                    total_cuts = len(sr.horiz_cuts) + len(sr.vert_cuts)
                    extra_trims = extra_trim_w + extra_trim_h
                    # Maximize total labels, then minimize cuts, then minimize extra edge trims
                    score = (total_labels, -total_cuts, -extra_trims, -(rows * cols))
                    if best_score is None or score > best_score:
                        best_score = score
                        sr.mode_used = "box"
                        sr.summary = (
                            f'Fits {split.box_w:g}"×{split.box_h:g}" box → '
                            f'{rows * cols} pcs @ {sr.piece_w:.2f}"×{sr.piece_h:.2f}" '
                            f'({len(sr.horiz_cuts)}H/{len(sr.vert_cuts)}V cuts)'
                        )
                        best_result = sr

    if best_result is not None:
        return best_result

    # Fallback if target box is smaller than a single label
    fb = _build_grid_panels(usable_left, usable_bottom, usable_w, usable_h, 1, 1, 0.0, sheet)
    fb.mode_used = "box"
    fb.summary = f'Label exceeds {split.box_w:g}"×{split.box_h:g}" target box'
    return fb


def compute_layout(
    sheet: SheetSpec,
    label: LabelSpec,
    disabled_indices: Optional[List[int]] = None,
    slot_art_map: Optional[Dict[int, str]] = None,
    default_art_id: Optional[str] = None,
    split: Optional[SplitSpec] = None,
    distribute_art_ids: Optional[List[str]] = None,
    distribute_style: str = "grouped",
) -> LayoutResult:
    """Compute optimal label placement (across 1 or more split panels) and exact L-mark box."""
    split = split or SplitSpec()
    mark_buf_in = sheet.mark_buffer_mm / MM_PER_IN
    half_stroke_in = (sheet.mark_stroke_mm / 2.0) / MM_PER_IN

    inset_x_left = sheet.margin_left + half_stroke_in + mark_buf_in + label.bleed
    inset_x_right = sheet.margin_right + half_stroke_in + mark_buf_in + label.bleed
    inset_y_bottom = sheet.margin_bottom + half_stroke_in + mark_buf_in + label.bleed
    inset_y_top = sheet.top_band + half_stroke_in + mark_buf_in + label.bleed

    usable_left = inset_x_left
    usable_right = max(usable_left, sheet.sheet_w - inset_x_right)
    usable_bottom = inset_y_bottom
    usable_top = max(usable_bottom, sheet.sheet_h - inset_y_top)

    usable_w = max(0.0, usable_right - usable_left)
    usable_h = max(0.0, usable_top - usable_bottom)

    if split.mode == "box":
        split_res = _solve_box_splits(sheet, label, split, usable_left, usable_bottom, usable_w, usable_h)
    elif split.mode == "manual" and (split.split_rows > 1 or split.split_cols > 1):
        split_res = _build_grid_panels(
            usable_left=usable_left,
            usable_bottom=usable_bottom,
            usable_w=usable_w,
            usable_h=usable_h,
            rows=split.split_rows,
            cols=split.split_cols,
            gutter=split.gutter_in,
            sheet=sheet,
        )
    else:
        split_res = _build_grid_panels(
            usable_left=usable_left,
            usable_bottom=usable_bottom,
            usable_w=usable_w,
            usable_h=usable_h,
            rows=1,
            cols=1,
            gutter=0.0,
            sheet=sheet,
        )

    # All panels share the same dimensions; evaluate candidates on panel 0 and multiply by panel count
    p0 = split_res.panels[0]
    pw = max(0.0, p0.x1 - p0.x0)
    ph = max(0.0, p0.y1 - p0.y0)
    panel_count = len(split_res.panels)

    cands = _pack_panel_candidates(pw, ph, label)
    mode_used = _choose_pack_mode(cands, label.pack_mode)

    candidate_summary = [
        {"mode": k, "label": name, "count": len(pts) * panel_count}
        for k, (name, pts) in cands.items()
    ]

    local_pts = list(cands[mode_used][1])
    local_pts.sort(key=lambda p: (round(p[1], 3), round(p[0], 3)))

    disabled_set = set(disabled_indices or [])
    art_map = slot_art_map or {}

    slots: List[Slot] = []
    idx = 0
    for panel in split_res.panels:
        for (lx, ly, cw, ch, rot) in local_pts:
            slots.append(
                Slot(
                    index=idx,
                    cx=panel.x0 + lx,
                    cy=panel.y0 + ly,
                    w=cw,
                    h=ch,
                    rotated=rot,
                    enabled=(idx not in disabled_set),
                    art_id=art_map.get(idx, default_art_id),
                    panel_row=panel.row,
                    panel_col=panel.col,
                )
            )
            idx += 1

    # Even multi-artwork distribution across active slots (explicit slot_art_map overrides still win)
    dist_ids = [aid for aid in (distribute_art_ids or []) if aid]
    if dist_ids:
        enabled_slots = [s for s in slots if s.enabled]
        # Visual reading order: top-to-bottom, left-to-right (respecting split panels)
        enabled_slots.sort(key=lambda s: (-s.panel_row, s.panel_col, -round(s.cy, 2), round(s.cx, 2)))
        n_active = len(enabled_slots)
        k_arts = len(dist_ids)
        if n_active > 0 and k_arts > 0:
            if distribute_style == "alternating":
                for pos, s in enumerate(enabled_slots):
                    if s.index not in art_map:
                        s.art_id = dist_ids[pos % k_arts]
            else:
                # Grouped contiguous blocks: base + 1 for first (n % k) artworks, base for the rest
                base, rem = divmod(n_active, k_arts)
                cursor = 0
                for a_idx, aid in enumerate(dist_ids):
                    quota = base + (1 if a_idx < rem else 0)
                    for s in enabled_slots[cursor : cursor + quota]:
                        if s.index not in art_map:
                            s.art_id = aid
                    cursor += quota

    active_slots = [s for s in slots if s.enabled] or slots
    if active_slots:
        min_x = min(s.cx - s.w / 2.0 - label.bleed for s in active_slots)
        max_x = max(s.cx + s.w / 2.0 + label.bleed for s in active_slots)
        min_y = min(s.cy - s.h / 2.0 - label.bleed for s in active_slots)
        max_y = max(s.cy + s.h / 2.0 + label.bleed for s in active_slots)

        mark_left = max(sheet.margin_left + half_stroke_in, min_x - mark_buf_in)
        mark_right = min(sheet.sheet_w - sheet.margin_right - half_stroke_in, max_x + mark_buf_in)
        mark_bottom = max(sheet.margin_bottom + half_stroke_in, min_y - mark_buf_in)
        mark_top = min(sheet.sheet_h - sheet.top_band - half_stroke_in, max_y + mark_buf_in)
    else:
        mark_left = sheet.margin_left + half_stroke_in
        mark_right = sheet.sheet_w - sheet.margin_right - half_stroke_in
        mark_bottom = sheet.margin_bottom + half_stroke_in
        mark_top = sheet.sheet_h - sheet.top_band - half_stroke_in

    return LayoutResult(
        mode_used=mode_used,
        candidates=candidate_summary,
        slots=slots,
        mark_left=mark_left,
        mark_bottom=mark_bottom,
        mark_right=mark_right,
        mark_top=mark_top,
        usable_left=usable_left,
        usable_bottom=usable_bottom,
        usable_right=usable_right,
        usable_top=usable_top,
        split=split_res,
    )


def compute_yield_suggestions(
    sheet: SheetSpec,
    label: LabelSpec,
    split: Optional[SplitSpec] = None,
    current_count: Optional[int] = None,
    max_shrink_pct: float = 25.0,
    max_grow_pct: float = 35.0,
) -> List[Dict[str, Any]]:
    """Compute exact proportional scale breakpoints for gaining/losing labels on the sheet.

    Returns clickable suggestions:
      - kind="shrink_more": up to 2 smallest % shrinks that increase label yield (e.g. -1.9% -> +1 label)
      - kind="grow_max_same": largest % growth that keeps the exact same label count (if >= +0.5%)
      - kind="grow_fewer": next bigger tier where yield drops (with drop threshold % and max size at that tier)
    """
    base_w = float(label.width)
    base_h = float(label.width if label.shape == "circle" else label.height)
    base_r = float(label.corner_radius)
    if base_w < 0.25 or base_h < 0.25:
        return []

    def _make_label(w_in: float, h_in: float, r_in: float) -> LabelSpec:
        cw = max(0.25, w_in)
        ch = cw if label.shape == "circle" else max(0.25, h_in)
        cr = min(max(0.0, r_in), min(cw, ch) / 2.0)
        return LabelSpec(
            shape=label.shape,
            width=cw,
            height=ch,
            corner_radius=cr,
            bleed=label.bleed,
            gap=label.gap,
            pack_mode=label.pack_mode,
            custom_contours=label.custom_contours,
            kiss_cut_card=label.kiss_cut_card,
            cut_outer_card=label.cut_outer_card,
            outer_card_radius=label.outer_card_radius,
            outer_card_inset_mm=label.outer_card_inset_mm,
            card_trim_ticks=label.card_trim_ticks,
        )

    def _count_dims(w_in: float, h_in: float, r_in: float) -> int:
        res = compute_layout(sheet, _make_label(w_in, h_in, r_in), split=split)
        return len(res.slots)

    def _count_scale(s: float) -> int:
        return _count_dims(base_w * s, base_h * s, base_r * s)

    if current_count is None:
        current_count = _count_dims(base_w, base_h, base_r)

    def _snap_dims(s: float, want_count: int, mode: str) -> Optional[Tuple[float, float, float, int]]:
        """Pick clean 2-decimal (or floor 3-decimal) dims verified to produce want_count."""
        candidates_dims = [
            (
                round(base_w * s, 2),
                round(base_w * s, 2) if label.shape == "circle" else round(base_h * s, 2),
                round(base_r * s, 3),
            ),
            (
                math.floor(base_w * s * 1000.0) / 1000.0,
                (math.floor(base_w * s * 1000.0) / 1000.0)
                if label.shape == "circle"
                else (math.floor(base_h * s * 1000.0) / 1000.0),
                math.floor(base_r * s * 1000.0) / 1000.0,
            ),
            (
                round(base_w * s, 4),
                round(base_w * s, 4) if label.shape == "circle" else round(base_h * s, 4),
                round(base_r * s, 4),
            ),
        ]
        for w_c, h_c, r_c in candidates_dims:
            if w_c < 0.25 or h_c < 0.25:
                continue
            if mode == "shrink" and w_c >= base_w - 1e-4:
                continue
            if mode == "grow" and w_c <= base_w + 1e-4:
                continue
            c = _count_dims(w_c, h_c, r_c)
            if (mode == "shrink" and c >= want_count) or (mode != "shrink" and c == want_count):
                return w_c, h_c, r_c, c
        return None

    suggestions: List[Dict[str, Any]] = []

    # 1. Smaller -> MORE labels (up to 2 distinct yield jumps within max_shrink_pct)
    min_s = max(0.5, 1.0 - max_shrink_pct / 100.0)
    probe_scales = [
        0.995, 0.99, 0.985, 0.98, 0.975, 0.97, 0.96, 0.95, 0.94,
        0.93, 0.92, 0.90, 0.88, 0.86, 0.84, 0.82, 0.80, 0.78, 0.75,
    ]
    probe_scales = [s for s in probe_scales if s >= min_s]
    if not probe_scales or probe_scales[-1] > min_s:
        probe_scales.append(min_s)

    seen_counts = {current_count}
    prev_s = 1.0
    prev_c = current_count
    found_shrinks = 0
    for s in probe_scales:
        c = _count_scale(s)
        if c > prev_c and c not in seen_counts:
            # Binary search [s, prev_s] for LARGEST scale achieving >= c
            lo, hi = s, prev_s
            for _ in range(10):
                mid = (lo + hi) / 2.0
                if _count_scale(mid) >= c:
                    lo = mid
                else:
                    hi = mid
            snapped = _snap_dims(lo, c, "shrink")
            if snapped:
                w_out, h_out, r_out, exact_c = snapped
                eff_s = w_out / base_w
                delta_pct = round((eff_s - 1.0) * 100.0, 1)
                if delta_pct <= -0.1 and exact_c > current_count and exact_c not in seen_counts:
                    seen_counts.add(exact_c)
                    suggestions.append(
                        {
                            "kind": "shrink_more",
                            "delta_pct": delta_pct,
                            "scale_pct": round(eff_s * 100.0, 1),
                            "count": exact_c,
                            "delta_count": exact_c - current_count,
                            "width": w_out,
                            "height": h_out,
                            "corner_radius": r_out,
                        }
                    )
                    found_shrinks += 1
                    if found_shrinks >= 2:
                        break
        prev_s = s
        prev_c = max(prev_c, c)

    # 2. Max free growth at current_count (how much bigger you can go with ZERO lost labels)
    max_s = 1.0 + max_grow_pct / 100.0
    max_same_s = 1.0
    if current_count > 0:
        # Check if even +0.5% stays at current_count
        if _count_scale(1.005) == current_count:
            # Expand upper bound up to max_s
            lo, hi = 1.005, max_s
            if _count_scale(hi) == current_count:
                lo = hi
            else:
                for _ in range(11):
                    mid = (lo + hi) / 2.0
                    if _count_scale(mid) == current_count:
                        lo = mid
                    else:
                        hi = mid
            max_same_s = lo
            snapped = _snap_dims(lo, current_count, "grow")
            if snapped:
                w_out, h_out, r_out, exact_c = snapped
                eff_s = w_out / base_w
                delta_pct = round((eff_s - 1.0) * 100.0, 1)
                if delta_pct >= 0.5:
                    suggestions.append(
                        {
                            "kind": "grow_max_same",
                            "delta_pct": delta_pct,
                            "scale_pct": round(eff_s * 100.0, 1),
                            "count": exact_c,
                            "delta_count": 0,
                            "width": w_out,
                            "height": h_out,
                            "corner_radius": r_out,
                        }
                    )

        # 3. Bigger -> FEWER labels (exact drop point & max size at the next-lower yield tier)
        if current_count > 1:
            drop_probe_start = max_same_s + 0.004
            drop_s = None
            lower_c = None
            step_s = drop_probe_start
            while step_s <= max_s + 1e-6:
                c = _count_scale(step_s)
                if 0 < c < current_count:
                    drop_s = step_s
                    lower_c = c
                    break
                step_s += 0.015
            if drop_s is not None and lower_c is not None:
                # Find the max size that still fits lower_c (so clicking gives the biggest possible sticker at that tier!)
                lo, hi = drop_s, min(max_s, drop_s + 0.25)
                if _count_scale(hi) == lower_c:
                    lo = hi
                else:
                    for _ in range(10):
                        mid = (lo + hi) / 2.0
                        if _count_scale(mid) >= lower_c:
                            lo = mid
                        else:
                            hi = mid
                snapped = _snap_dims(lo, lower_c, "grow")
                if snapped:
                    w_out, h_out, r_out, exact_c = snapped
                    eff_s = w_out / base_w
                    delta_pct = round((eff_s - 1.0) * 100.0, 1)
                    thr_pct = round(max(0.1, (drop_s - 1.0) * 100.0), 1)
                    if delta_pct >= 0.5 and exact_c < current_count:
                        suggestions.append(
                            {
                                "kind": "grow_fewer",
                                "delta_pct": delta_pct,
                                "threshold_pct": thr_pct,
                                "scale_pct": round(eff_s * 100.0, 1),
                                "count": exact_c,
                                "delta_count": exact_c - current_count,
                                "width": w_out,
                                "height": h_out,
                                "corner_radius": r_out,
                            }
                        )

    return suggestions


def _sample_shape_points(
    shape: ShapeType,
    cx: float,
    cy: float,
    w: float,
    h: float,
    corner_radius: float = 0.0,
    segments: int = 96,
) -> List[Tuple[float, float]]:
    """Return closed polyline points (in inches, sheet bottom-left origin) for a cut contour."""
    pts: List[Tuple[float, float]] = []
    rx = w / 2.0
    ry = h / 2.0

    if shape in ("circle", "oval"):
        for i in range(segments):
            theta = (2.0 * math.pi * i) / segments
            pts.append((cx + rx * math.cos(theta), cy + ry * math.sin(theta)))
        pts.append(pts[0])
        return pts

    if shape == "rect" or corner_radius <= 1e-4:
        x0, x1 = cx - rx, cx + rx
        y0, y1 = cy - ry, cy + ry
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]

    r = min(corner_radius, rx - 1e-4, ry - 1e-4)
    x0, x1 = cx - rx, cx + rx
    y0, y1 = cy - ry, cy + ry
    arc_steps = max(8, segments // 8)
    corners = [
        (x1 - r, y0 + r, -math.pi / 2.0, 0.0),
        (x1 - r, y1 - r, 0.0, math.pi / 2.0),
        (x0 + r, y1 - r, math.pi / 2.0, math.pi),
        (x0 + r, y0 + r, math.pi, 1.5 * math.pi),
    ]
    for acx, acy, a0, a1 in corners:
        for i in range(arc_steps + 1):
            a = a0 + (a1 - a0) * (i / arc_steps)
            pts.append((acx + r * math.cos(a), acy + r * math.sin(a)))
    pts.append(pts[0])
    return pts


def _apply_overcut(pts: List[Tuple[float, float]], overcut_in: float) -> List[Tuple[float, float]]:
    """Extend a closed polyline past its starting point by overcut_in for clean weed/release."""
    if overcut_in <= 1e-5 or len(pts) < 3:
        return pts
    out = list(pts)
    remaining = overcut_in
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-6:
            continue
        if seg_len >= remaining:
            t = remaining / seg_len
            out.append((x0 + (x1 - x0) * t, y0 + (y1 - y0) * t))
            break
        out.append((x1, y1))
        remaining -= seg_len
    return out


def _slot_custom_contours_in(slot: Slot, label: LabelSpec) -> List[List[Tuple[float, float]]]:
    """Map normalized [0..1, 0..1] custom contour loop(s) for `slot` into exact sheet inches."""
    raw_loops: List[List[Tuple[float, float]]] = []
    if slot.art_id and slot.art_id in label.art_contours and label.art_contours[slot.art_id]:
        raw_loops = label.art_contours[slot.art_id]
    elif label.custom_contours:
        raw_loops = label.custom_contours
    if not raw_loops:
        return []

    unrot_w = label.width
    unrot_h = label.height
    out: List[List[Tuple[float, float]]] = []
    for loop in raw_loops:
        if len(loop) < 3:
            continue
        pts: List[Tuple[float, float]] = []
        for nx, ny in loop:
            lx = (float(nx) - 0.5) * unrot_w
            ly = (float(ny) - 0.5) * unrot_h
            if slot.rotated:
                # Matches ReportLab c.rotate(90) (90 deg CCW)
                rx, ry = -ly, lx
            else:
                rx, ry = lx, ly
            pts.append((slot.cx + rx, slot.cy + ry))
        if pts[0] != pts[-1]:
            pts.append(pts[0])
        out.append(pts)
    return out


def generate_plt(
    layout: LayoutResult,
    label: LabelSpec,
    cal: CalibrationSpec,
) -> str:
    """Generate Siser Romeo / Skycut HPGL .plt payload matching Leonardo's exact format."""
    tb_h = int(round(layout.mark_h * HPGL_PER_IN * cal.scale_y))
    tb_w = int(round(layout.mark_w * HPGL_PER_IN * cal.scale_x))

    off_x_hpgl = (cal.offset_x_mm / MM_PER_IN) * HPGL_PER_IN
    off_y_hpgl = (cal.offset_y_mm / MM_PER_IN) * HPGL_PER_IN
    overcut_in = max(0.0, cal.overcut_mm / MM_PER_IN)

    def to_hpgl(x_in: float, y_in: float) -> Tuple[int, int]:
        x_plt = int(round((y_in - layout.mark_bottom) * HPGL_PER_IN * cal.scale_y + off_y_hpgl))
        y_plt = int(round((x_in - layout.mark_left) * HPGL_PER_IN * cal.scale_x + off_x_hpgl))
        return (x_plt, y_plt)

    line1 = f"IN;PA;BD:103,0;IN;US10;TB26,{tb_h},{tb_w};CT1;IN;PU;U "
    cmds: List[str] = ["TID:2;U20,0", "D21,1", "D20,0", "D-9,0"]

    active_slots = [s for s in layout.slots if s.enabled]
    outer_polys_pass2: List[List[Tuple[float, float]]] = []
    inset_in = max(0.0, label.outer_card_inset_mm / MM_PER_IN)

    def emit_poly(poly: List[Tuple[float, float]]) -> None:
        p = _apply_overcut(poly, overcut_in)
        if not p:
            return
        px0, py0 = to_hpgl(*p[0])
        cmds.append(f"U{px0},{py0}")
        last = (px0, py0)
        for pt in p[1:]:
            px, py = to_hpgl(*pt)
            if (px, py) != last:
                cmds.append(f"D{px},{py}")
                last = (px, py)

    # Pass 1: Cut all inner custom contours (or standard shapes) first while vinyl is fully anchored
    for slot in active_slots:
        if label.shape == "custom":
            polys = _slot_custom_contours_in(slot, label)
            if not polys:
                polys = [_sample_shape_points("rect", slot.cx, slot.cy, slot.w, slot.h, 0.0)]
            if label.kiss_cut_card and label.cut_outer_card:
                ow = max(0.1, slot.w - 2.0 * inset_in)
                oh = max(0.1, slot.h - 2.0 * inset_in)
                oshape: ShapeType = "rounded_rect" if label.outer_card_radius > 1e-4 else "rect"
                outer_polys_pass2.append(
                    _sample_shape_points(oshape, slot.cx, slot.cy, ow, oh, label.outer_card_radius)
                )
        else:
            polys = [
                _sample_shape_points(
                    label.shape, slot.cx, slot.cy, slot.w, slot.h, label.corner_radius
                )
            ]

        for poly in polys:
            emit_poly(poly)

    # Pass 2: Cut outer card borders last so white webbing peels off cleanly without shifting inner cuts
    for opoly in outer_polys_pass2:
        emit_poly(opoly)

    line2 = " ".join(cmds) + " "
    line3 = "TID:0;U0,0 U !PG;!PG;    "
    return "\r\n".join([line1, line2, line3])


def _draw_l_marks(c: pdf_canvas.Canvas, sheet: SheetSpec, layout: LayoutResult) -> None:
    """Draw razor-sharp 7mm x 1mm solid black L-shaped registration marks at exact corners."""
    arm = (sheet.mark_length_mm / MM_PER_IN) * PT_PER_IN
    thick = (sheet.mark_stroke_mm / MM_PER_IN) * PT_PER_IN
    half = thick / 2.0

    x0 = layout.mark_left * PT_PER_IN
    x1 = layout.mark_right * PT_PER_IN
    y0 = layout.mark_bottom * PT_PER_IN
    y1 = layout.mark_top * PT_PER_IN

    c.saveState()
    c.setFillColorRGB(0, 0, 0)
    c.setStrokeColorRGB(0, 0, 0)

    c.rect(x0 - half, y0 - half, arm + half, thick, stroke=0, fill=1)
    c.rect(x0 - half, y0 - half, thick, arm + half, stroke=0, fill=1)

    c.rect(x1 - arm, y0 - half, arm + half, thick, stroke=0, fill=1)
    c.rect(x1 - half, y0 - half, thick, arm + half, stroke=0, fill=1)

    c.rect(x1 - arm, y1 - half, arm + half, thick, stroke=0, fill=1)
    c.rect(x1 - half, y1 - arm, thick, arm + half, stroke=0, fill=1)

    c.rect(x0 - half, y1 - half, arm + half, thick, stroke=0, fill=1)
    c.rect(x0 - half, y1 - arm, thick, arm + half, stroke=0, fill=1)

    if sheet.show_corner_arrow:
        tri_w = (2.4 / MM_PER_IN) * PT_PER_IN
        tri_h = (2.0 / MM_PER_IN) * PT_PER_IN
        tx = x0 + (3.5 / MM_PER_IN) * PT_PER_IN
        ty = y0 - half - (1.8 / MM_PER_IN) * PT_PER_IN - tri_h
        if ty > 2.0:
            p = c.beginPath()
            p.moveTo(tx, ty + tri_h)
            p.lineTo(tx - tri_w / 2.0, ty)
            p.lineTo(tx + tri_w / 2.0, ty)
            p.close()
            c.drawPath(p, stroke=0, fill=1)

    c.restoreState()


def _draw_trim_ticks(c: pdf_canvas.Canvas, sheet: SheetSpec, layout: LayoutResult) -> None:
    """Draw faint gray edge trim ticks along horizontal/vertical split gutters (safe from L-marks)."""
    sr = layout.split
    if not sr.horiz_cuts and not sr.vert_cuts:
        return

    tick_len = (4.5 / MM_PER_IN) * PT_PER_IN
    edge_inset = max(0.14, min(sheet.margin_left, sheet.margin_right, sheet.margin_bottom)) * PT_PER_IN
    page_w = sheet.sheet_w * PT_PER_IN
    page_h = sheet.sheet_h * PT_PER_IN
    safe_radius = (11.0 / MM_PER_IN) * PT_PER_IN

    corners = [
        (layout.mark_left * PT_PER_IN, layout.mark_bottom * PT_PER_IN),
        (layout.mark_right * PT_PER_IN, layout.mark_bottom * PT_PER_IN),
        (layout.mark_right * PT_PER_IN, layout.mark_top * PT_PER_IN),
        (layout.mark_left * PT_PER_IN, layout.mark_top * PT_PER_IN),
    ]

    def far_from_marks(px: float, py: float) -> bool:
        return all(math.hypot(px - cx, py - cy) > safe_radius for cx, cy in corners)

    c.saveState()
    c.setStrokeColorRGB(0.45, 0.45, 0.45)
    c.setLineWidth(0.55)

    for y_in in sr.horiz_cuts:
        y = y_in * PT_PER_IN
        # Left edge tick
        if far_from_marks(edge_inset + tick_len / 2.0, y):
            c.line(edge_inset, y, edge_inset + tick_len, y)
        # Right edge tick
        if far_from_marks(page_w - edge_inset - tick_len / 2.0, y):
            c.line(page_w - edge_inset - tick_len, y, page_w - edge_inset, y)

    for x_in in sr.vert_cuts:
        x = x_in * PT_PER_IN
        # Bottom edge tick
        if far_from_marks(x, edge_inset + tick_len / 2.0):
            c.line(x, edge_inset, x, edge_inset + tick_len)
        # Top tick (just below the top roller band edge or near mark_top)
        top_y = min(page_h - edge_inset, (sheet.sheet_h - sheet.top_band + 0.15) * PT_PER_IN)
        if far_from_marks(x, top_y - tick_len / 2.0):
            c.line(x, top_y - tick_len, x, top_y)

    # Small faint crosshair at internal intersections (e.g. 2x2 quarters)
    cross = (2.5 / MM_PER_IN) * PT_PER_IN
    for y_in in sr.horiz_cuts:
        for x_in in sr.vert_cuts:
            x, y = x_in * PT_PER_IN, y_in * PT_PER_IN
            if far_from_marks(x, y):
                c.line(x - cross, y, x + cross, y)
                c.line(x, y - cross, x, y + cross)

    c.restoreState()


def _draw_card_trim_ticks(c: pdf_canvas.Canvas, sheet: SheetSpec, layout: LayoutResult) -> None:
    """Draw faint gray sheet-edge trim ticks aligned to rectangular card edges for paper-trimmer slicing."""
    active = [s for s in layout.slots if s.enabled]
    if not active:
        return

    # Collect unique card boundary coordinates (quantized to 0.005 in)
    xs_set = set()
    ys_set = set()
    for s in active:
        xs_set.add(round(s.cx - s.w / 2.0, 3))
        xs_set.add(round(s.cx + s.w / 2.0, 3))
        ys_set.add(round(s.cy - s.h / 2.0, 3))
        ys_set.add(round(s.cy + s.h / 2.0, 3))

    tick_len = (3.5 / MM_PER_IN) * PT_PER_IN
    edge_inset = max(0.13, min(sheet.margin_left, sheet.margin_right, sheet.margin_bottom)) * PT_PER_IN
    page_w = sheet.sheet_w * PT_PER_IN
    top_y_lim = (sheet.sheet_h - sheet.top_band - 0.05) * PT_PER_IN
    mark_guard = (sheet.mark_length_mm + 2.5) / MM_PER_IN * PT_PER_IN
    mx0 = layout.mark_left * PT_PER_IN
    mx1 = layout.mark_right * PT_PER_IN
    my0 = layout.mark_bottom * PT_PER_IN
    my1 = layout.mark_top * PT_PER_IN

    c.saveState()
    c.setStrokeColorRGB(0.55, 0.55, 0.55)
    c.setLineWidth(0.4)
    for y_in in sorted(ys_set):
        y_pt = y_in * PT_PER_IN
        if abs(y_pt - my0) < mark_guard or abs(y_pt - my1) < mark_guard:
            continue
        c.line(edge_inset, y_pt, edge_inset + tick_len, y_pt)
        c.line(page_w - edge_inset - tick_len, y_pt, page_w - edge_inset, y_pt)
    for x_in in sorted(xs_set):
        x_pt = x_in * PT_PER_IN
        if abs(x_pt - mx0) < mark_guard or abs(x_pt - mx1) < mark_guard:
            continue
        c.line(x_pt, edge_inset, x_pt, edge_inset + tick_len)
        c.line(x_pt, top_y_lim - tick_len, x_pt, top_y_lim)
    c.restoreState()


def _polygon_path_pt(c: pdf_canvas.Canvas, polys_in: List[List[Tuple[float, float]]]):
    p = c.beginPath()
    for poly in polys_in:
        if len(poly) < 3:
            continue
        p.moveTo(poly[0][0] * PT_PER_IN, poly[0][1] * PT_PER_IN)
        for x_in, y_in in poly[1:]:
            p.lineTo(x_in * PT_PER_IN, y_in * PT_PER_IN)
        p.close()
    return p


def _clip_shape_path(
    c: pdf_canvas.Canvas,
    shape: ShapeType,
    cx_pt: float,
    cy_pt: float,
    w_pt: float,
    h_pt: float,
    radius_pt: float,
    custom_polys_in: Optional[List[List[Tuple[float, float]]]] = None,
):
    if shape == "custom" and custom_polys_in:
        return _polygon_path_pt(c, custom_polys_in)
    p = c.beginPath()
    if shape == "circle":
        p.circle(cx_pt, cy_pt, w_pt / 2.0)
    elif shape == "oval":
        p.ellipse(cx_pt - w_pt / 2.0, cy_pt - h_pt / 2.0, w_pt, h_pt)
    elif shape == "rounded_rect" and radius_pt > 0.1:
        r = min(radius_pt, w_pt / 2.0, h_pt / 2.0)
        p.roundRect(cx_pt - w_pt / 2.0, cy_pt - h_pt / 2.0, w_pt, h_pt, r)
    else:
        p.rect(cx_pt - w_pt / 2.0, cy_pt - h_pt / 2.0, w_pt, h_pt)
    return p


def _draw_recall_stamp(
    c: pdf_canvas.Canvas,
    sheet: SheetSpec,
    layout: LayoutResult,
    recall_code: str,
    recall_meta: str = "",
) -> None:
    """Draw a tiny, camera-safe cut recall code centered in the top matless strip (or safe edge).

    Always horizontally centered far away from all four 7mm L-marks so Siser Romeo's optical
    sensor never mistakes the text for a registration mark.
    """
    code_txt = f"CUT: {recall_code}"
    meta_txt = f"  ·  {recall_meta}" if recall_meta else ""
    page_w = sheet.sheet_w * PT_PER_IN
    cx = page_w / 2.0

    # Keep at least 1.15" away from both left and right L-marks
    max_w_pt = max(90.0, (layout.mark_w - 2.3) * PT_PER_IN)

    # Choose safe vertical position inside printable area, outside labels & L-marks
    if sheet.top_band >= 0.38:
        # Matless mode: centered cleanly in the top waste strip above the registration box
        y_in = min(sheet.sheet_h - 0.24, max(layout.mark_top + 0.16, sheet.sheet_h - sheet.top_band + 0.18))
    elif layout.mark_bottom >= 0.30:
        # Mat mode with bottom clearance
        y_in = max(0.18, layout.mark_bottom - 0.14)
    else:
        y_in = sheet.sheet_h - 0.20
    y_pt = y_in * PT_PER_IN

    c.saveState()
    code_font_sz = 7.0
    meta_font_sz = 6.2
    code_w = c.stringWidth(code_txt, "Helvetica-Bold", code_font_sz)
    meta_w = c.stringWidth(meta_txt, "Helvetica", meta_font_sz) if meta_txt else 0.0

    # Trim metadata if sheet is narrow so we never creep near the corner L-marks
    if meta_txt and (code_w + meta_w) > max_w_pt:
        avail_meta = max(0.0, max_w_pt - code_w)
        trimmed = meta_txt
        while len(trimmed) > 6 and c.stringWidth(trimmed + "…", "Helvetica", meta_font_sz) > avail_meta:
            trimmed = trimmed[:-1]
        meta_txt = (trimmed.rstrip(" ·-") + "…") if len(trimmed) > 6 else ""
        meta_w = c.stringWidth(meta_txt, "Helvetica", meta_font_sz) if meta_txt else 0.0

    total_w = code_w + meta_w
    start_x = cx - total_w / 2.0

    c.setFillColorRGB(0.28, 0.33, 0.40)
    c.setFont("Helvetica-Bold", code_font_sz)
    c.drawString(start_x, y_pt, code_txt)
    if meta_txt:
        c.setFillColorRGB(0.45, 0.50, 0.56)
        c.setFont("Helvetica", meta_font_sz)
        c.drawString(start_x + code_w, y_pt, meta_txt)
    c.restoreState()


def generate_print_pdf(
    sheet: SheetSpec,
    label: LabelSpec,
    layout: LayoutResult,
    artworks: Dict[str, Dict[str, object]],
    show_cut_lines: bool = False,
    draw_trim_ticks: bool = True,
    recall_code: Optional[str] = None,
    recall_meta: str = "",
) -> bytes:
    """Generate a true-scale vector Print PDF with embedded full-res artwork + 7mm x 1mm L-marks."""
    buf = io.BytesIO()
    page_w = sheet.sheet_w * PT_PER_IN
    page_h = sheet.sheet_h * PT_PER_IN
    c = pdf_canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle("PXL Print & Cut Sheet")

    readers: Dict[str, Tuple[ImageReader, int, int, Dict[str, object]]] = {}
    for art_id, art in artworks.items():
        img_bytes: bytes = art["bytes"]  # type: ignore[assignment]
        pil = Image.open(io.BytesIO(img_bytes))
        pil = ImageOps.exif_transpose(pil)
        rot_deg = int(art.get("rotation", 0)) % 360
        if rot_deg:
            pil = pil.rotate(-rot_deg, expand=True)
        if pil.mode in ("RGBA", "LA") or (pil.mode == "P" and "transparency" in pil.info):
            bg = Image.new("RGB", pil.size, (255, 255, 255))
            rgba = pil.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            pil = bg
        elif pil.mode != "RGB":
            pil = pil.convert("RGB")
        iw, ih = pil.size
        readers[art_id] = (ImageReader(pil), iw, ih, art)

    bleed_pt = label.bleed * PT_PER_IN
    for slot in layout.slots:
        if not slot.enabled:
            continue
        cx_pt = slot.cx * PT_PER_IN
        cy_pt = slot.cy * PT_PER_IN
        w_pt = slot.w * PT_PER_IN
        h_pt = slot.h * PT_PER_IN
        bw_pt = w_pt + 2.0 * bleed_pt
        bh_pt = h_pt + 2.0 * bleed_pt
        br_pt = (label.corner_radius * PT_PER_IN + bleed_pt) if label.shape == "rounded_rect" else 0.0

        custom_polys = _slot_custom_contours_in(slot, label) if label.shape == "custom" else []

        art_entry = readers.get(slot.art_id or "")
        if art_entry is not None:
            reader, iw, ih, art_meta = art_entry
            fit_mode = str(art_meta.get("fit", "cover"))
            zoom = float(art_meta.get("zoom", 1.0))
            pan_x = float(art_meta.get("pan_x", 0.0))
            pan_y = float(art_meta.get("pan_y", 0.0))

            c.saveState()
            # In Kiss-Cut Card mode, print the entire rectangular card unclipped!
            clip_shape: ShapeType = "rect" if (label.shape == "custom" and label.kiss_cut_card) else label.shape
            clip_p = _clip_shape_path(
                c,
                clip_shape,
                cx_pt,
                cy_pt,
                bw_pt,
                bh_pt,
                br_pt,
                custom_polys_in=custom_polys if clip_shape == "custom" else None,
            )
            c.clipPath(clip_p, stroke=0, fill=0)

            if slot.rotated:
                c.translate(cx_pt, cy_pt)
                c.rotate(90)
                target_w, target_h = bh_pt, bw_pt
                draw_cx, draw_cy = 0.0, 0.0
            else:
                target_w, target_h = bw_pt, bh_pt
                draw_cx, draw_cy = cx_pt, cy_pt

            scale_w = target_w / iw
            scale_h = target_h / ih
            base_scale = max(scale_w, scale_h) if fit_mode == "cover" else min(scale_w, scale_h)
            s = base_scale * zoom
            dw = iw * s
            dh = ih * s
            # pan_x (+ right), pan_y (+ down in browser -> - up in PDF coordinates)
            off_x = pan_x * target_w
            off_y = -pan_y * target_h
            c.drawImage(
                reader,
                draw_cx - dw / 2.0 + off_x,
                draw_cy - dh / 2.0 + off_y,
                width=dw,
                height=dh,
            )
            c.restoreState()

        if show_cut_lines:
            c.saveState()
            c.setStrokeColorRGB(0.0, 0.75, 1.0)
            c.setLineWidth(0.55)
            cut_p = _clip_shape_path(
                c,
                label.shape,
                cx_pt,
                cy_pt,
                w_pt,
                h_pt,
                label.corner_radius * PT_PER_IN,
                custom_polys_in=custom_polys if label.shape == "custom" else None,
            )
            c.drawPath(cut_p, stroke=1, fill=0)
            if label.shape == "custom" and label.kiss_cut_card and label.cut_outer_card:
                inset_pt = max(0.0, (label.outer_card_inset_mm / MM_PER_IN) * PT_PER_IN)
                ow_pt = max(2.0, w_pt - 2.0 * inset_pt)
                oh_pt = max(2.0, h_pt - 2.0 * inset_pt)
                oshape: ShapeType = "rounded_rect" if label.outer_card_radius > 1e-4 else "rect"
                outer_p = _clip_shape_path(
                    c, oshape, cx_pt, cy_pt, ow_pt, oh_pt, label.outer_card_radius * PT_PER_IN
                )
                c.drawPath(outer_p, stroke=1, fill=0)
            c.restoreState()

    if draw_trim_ticks:
        _draw_trim_ticks(c, sheet, layout)
    if label.shape == "custom" and label.kiss_cut_card and label.card_trim_ticks:
        _draw_card_trim_ticks(c, sheet, layout)

    _draw_l_marks(c, sheet, layout)
    if recall_code:
        _draw_recall_stamp(c, sheet, layout, recall_code=recall_code, recall_meta=recall_meta)
    c.showPage()
    c.save()
    return buf.getvalue()


def generate_calibration_pair(
    sheet: SheetSpec,
    cal: CalibrationSpec,
) -> Tuple[bytes, str]:
    """Generate a lightweight plain-paper calibration test sheet (PDF + PLT)."""
    test_label = LabelSpec(
        shape="circle",
        width=3.0,
        height=3.0,
        bleed=0.0,
        gap=0.5,
        pack_mode="grid",
    )
    half_stroke_in = (sheet.mark_stroke_mm / 2.0) / MM_PER_IN
    mark_left = sheet.margin_left + half_stroke_in + 0.15
    mark_right = sheet.sheet_w - sheet.margin_right - half_stroke_in - 0.15
    mark_bottom = sheet.margin_bottom + half_stroke_in + 0.15
    mark_top = sheet.sheet_h - sheet.top_band - half_stroke_in - 0.15

    cx = (mark_left + mark_right) / 2.0
    cy = (mark_bottom + mark_top) / 2.0

    slots = [
        Slot(index=0, cx=cx, cy=cy, w=3.0, h=3.0, rotated=False, enabled=True),
        Slot(index=1, cx=mark_left + 1.25, cy=mark_bottom + 1.25, w=1.5, h=1.5, rotated=False, enabled=True),
        Slot(index=2, cx=mark_right - 1.25, cy=mark_top - 1.25, w=1.5, h=1.5, rotated=False, enabled=True),
    ]
    split_res = _build_grid_panels(mark_left, mark_bottom, mark_right - mark_left, mark_top - mark_bottom, 1, 1, 0.0, sheet)
    layout = LayoutResult(
        mode_used="calibration",
        candidates=[],
        slots=slots,
        mark_left=mark_left,
        mark_bottom=mark_bottom,
        mark_right=mark_right,
        mark_top=mark_top,
        usable_left=mark_left,
        usable_bottom=mark_bottom,
        usable_right=mark_right,
        usable_top=mark_top,
        split=split_res,
    )

    buf = io.BytesIO()
    page_w = sheet.sheet_w * PT_PER_IN
    page_h = sheet.sheet_h * PT_PER_IN
    c = pdf_canvas.Canvas(buf, pagesize=(page_w, page_h))
    c.setTitle("Romeo Calibration Test Sheet")

    c.setFillColorRGB(0.45, 0.45, 0.45)
    c.setFont("Helvetica", 9)
    c.drawCentredString(
        page_w / 2.0,
        (mark_top + 0.25) * PT_PER_IN,
        f'ROMEO CALIBRATION TEST  |  Sheet: {sheet.sheet_w:.2f}" x {sheet.sheet_h:.2f}"  |  '
        f'Marks: {layout.mark_w:.3f}" W x {layout.mark_h:.3f}" H  |  Top Band: {sheet.top_band:.2f}"',
    )

    for s in slots:
        sx, sy, sr = s.cx * PT_PER_IN, s.cy * PT_PER_IN, (s.w / 2.0) * PT_PER_IN
        c.setStrokeColorRGB(0.0, 0.45, 0.9)
        c.setLineWidth(0.75)
        c.circle(sx, sy, sr, stroke=1, fill=0)
        mm_pt = (1.0 / MM_PER_IN) * PT_PER_IN
        c.setStrokeColorRGB(0.75, 0.75, 0.75)
        c.setLineWidth(0.35)
        c.circle(sx, sy, sr + mm_pt, stroke=1, fill=0)
        c.circle(sx, sy, sr - mm_pt, stroke=1, fill=0)
        c.line(sx - 10, sy, sx + 10, sy)
        c.line(sx, sy - 10, sx, sy + 10)

    _draw_l_marks(c, sheet, layout)
    c.showPage()
    c.save()

    plt_text = generate_plt(layout, test_label, cal)
    return buf.getvalue(), plt_text


def compute_auto_size_for_artwork(
    *,
    width_px: int,
    height_px: int,
    suggested_shape: str,
    sheet: SheetSpec,
    bleed: float = 0.0,
    dpi: float = 300.0,
    shape_override: Optional[str] = None,
) -> Dict[str, object]:
    """Compute physical inches & compatible shape for an artwork at a target DPI.

    Matches the UI's auto-size behavior: keeps exact pixels/DPI when it fits in either
    normal or 90-degree rotated orientation on the sheet; scales down proportionally
    only if the artwork is larger than the usable sheet area.
    """
    eff_dpi = max(36.0, min(2400.0, float(dpi or 300.0)))
    raw_w = max(0.25, width_px / eff_dpi)
    raw_h = max(0.25, height_px / eff_dpi)
    is_square = abs(width_px - height_px) / max(width_px, height_px, 1) <= 0.02

    if shape_override in ("circle", "oval", "rect", "rounded_rect"):
        shape = shape_override
    elif suggested_shape == "circle":
        shape = "circle"
    elif suggested_shape == "rounded_rect":
        shape = "rounded_rect"
    else:
        shape = "circle" if (suggested_shape == "circle" and is_square) else "rect"

    buf_in = sheet.mark_buffer_mm / MM_PER_IN
    usable_w = max(0.5, sheet.sheet_w - sheet.margin_left - sheet.margin_right - 2.0 * buf_in - 2.0 * bleed)
    usable_h = max(0.5, sheet.sheet_h - sheet.top_band - sheet.margin_bottom - 2.0 * buf_in - 2.0 * bleed)

    target_w, target_h = raw_w, raw_h
    clamped = False
    fits_normal = raw_w <= usable_w + 1e-4 and raw_h <= usable_h + 1e-4
    fits_rot = raw_h <= usable_w + 1e-4 and raw_w <= usable_h + 1e-4
    if not fits_normal and not fits_rot:
        s_norm = min(usable_w / raw_w, usable_h / raw_h)
        s_rot = min(usable_w / raw_h, usable_h / raw_w)
        scale = max(s_norm, s_rot) * 0.995
        target_w = max(0.5, raw_w * scale)
        target_h = max(0.5, raw_h * scale)
        clamped = True

    if shape == "circle":
        diam = round(min(target_w, target_h), 3)
        out_w = out_h = diam
    else:
        out_w = round(target_w, 3)
        out_h = round(target_h, 3)

    return {
        "dpi": eff_dpi,
        "raw_width_in": round(raw_w, 3),
        "raw_height_in": round(raw_h, 3),
        "width": out_w,
        "height": out_h,
        "shape": shape,
        "clamped": clamped,
    }


def render_preview_png(
    *,
    sheet: SheetSpec,
    label: LabelSpec,
    layout: LayoutResult,
    artworks: Dict[str, Dict[str, object]],
    show_cut_lines: bool = True,
    draw_trim_ticks: bool = True,
    show_overlays: bool = True,
    show_slot_numbers: bool = True,
    dpi: int = 96,
) -> bytes:
    """Render a visual PNG preview of the exact printed sheet for human or multimodal-LLM review."""
    import fitz  # PyMuPDF
    from PIL import ImageDraw

    eff_dpi = max(36, min(200, int(dpi or 96)))
    pdf_bytes = generate_print_pdf(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=artworks,
        show_cut_lines=show_cut_lines,
        draw_trim_ticks=draw_trim_ticks,
    )
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        pix = doc[0].get_pixmap(dpi=eff_dpi, colorspace=fitz.csRGB, alpha=False)
        base = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("RGBA")
    finally:
        doc.close()

    if show_overlays or show_slot_numbers:
        overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        w_px, h_px = base.size
        px_per_in_x = w_px / max(0.1, sheet.sheet_w)
        px_per_in_y = h_px / max(0.1, sheet.sheet_h)

        def to_xy(x_in: float, y_in: float) -> Tuple[float, float]:
            return x_in * px_per_in_x, (sheet.sheet_h - y_in) * px_per_in_y

        if show_overlays:
            # Top matless roller band
            if sheet.top_band > 0.01:
                band_h = int(round(sheet.top_band * px_per_in_y))
                draw.rectangle([(0, 0), (w_px, band_h)], fill=(245, 158, 11, 45))
                draw.line([(0, band_h), (w_px, band_h)], fill=(217, 119, 6, 220), width=2)
                draw.text(
                    (12, max(4, band_h // 2 - 6)),
                    f'MATLESS ROLLER ZONE ({sheet.top_band:.2f}" — NO PRINT / CUT)',
                    fill=(146, 64, 14, 235),
                )

            # Split trim lines & gutters
            sr = layout.split
            if sr and (sr.horiz_cuts or sr.vert_cuts):
                g_px_y = sr.gutter_in * px_per_in_y
                g_px_x = sr.gutter_in * px_per_in_x
                for y_in in sr.horiz_cuts:
                    _, py = to_xy(0.0, y_in)
                    if g_px_y > 1:
                        draw.rectangle([(0, py - g_px_y / 2), (w_px, py + g_px_y / 2)], fill=(236, 72, 153, 35))
                    draw.line([(0, py), (w_px, py)], fill=(219, 39, 119, 220), width=2)
                for x_in in sr.vert_cuts:
                    px, _ = to_xy(x_in, 0.0)
                    if g_px_x > 1:
                        draw.rectangle([(px - g_px_x / 2, 0), (px + g_px_x / 2, h_px)], fill=(236, 72, 153, 35))
                    draw.line([(px, 0), (px, h_px)], fill=(219, 39, 119, 220), width=2)

            # Skipped slots
            for s in layout.slots:
                if not s.enabled:
                    cx, cy = to_xy(s.cx, s.cy)
                    hw = (s.w * px_per_in_x) / 2.0
                    hh = (s.h * px_per_in_y) / 2.0
                    draw.rectangle([(cx - hw, cy - hh), (cx + hw, cy + hh)], outline=(148, 163, 184, 180), width=2)
                    draw.line([(cx - hw, cy - hh), (cx + hw, cy + hh)], fill=(148, 163, 184, 160), width=1)
                    draw.line([(cx + hw, cy - hh), (cx - hw, cy + hh)], fill=(148, 163, 184, 160), width=1)

        if show_slot_numbers:
            for s in layout.slots:
                cx, cy = to_xy(s.cx, s.cy)
                tag = f"#{s.index}" if s.enabled else f"#{s.index} (skip)"
                pad_x, pad_y = 6, 3
                tw = len(tag) * 6 + pad_x * 2
                th = 14 + pad_y * 2
                bg = (15, 23, 42, 185) if s.enabled else (100, 116, 139, 180)
                draw.rounded_rectangle(
                    [(cx - tw / 2, cy - th / 2), (cx + tw / 2, cy + th / 2)],
                    radius=4,
                    fill=bg,
                )
                draw.text((cx - tw / 2 + pad_x, cy - th / 2 + pad_y + 1), tag, fill=(255, 255, 255, 245))

        base = Image.alpha_composite(base, overlay)

    out = io.BytesIO()
    base.convert("RGB").save(out, format="PNG", optimize=True)
    return out.getvalue()
