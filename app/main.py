"""FastAPI application for Siser Romeo Print & Cut Studio."""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import platform
import re
import sys
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import fitz  # PyMuPDF
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.contour import (
    extract_contour_from_pdf,
    extract_contour_from_svg,
    trace_contour_from_image,
)
from app.discovery import discover_lan_devices
from app.geometry import (
    HPGL_PER_IN,
    CalibrationSpec,
    LabelSpec,
    SheetSpec,
    SplitSpec,
    compute_auto_size_for_artwork,
    compute_layout,
    compute_yield_suggestions,
    generate_calibration_pair,
    generate_plt,
    generate_print_pdf,
    render_preview_png,
)
from app.library import ProjectLibrary
from app.mcp_server import build_http_mcp_app
from app.printer import (
    MEDIA_SOURCE_LABELS,
    MEDIA_TYPE_LABELS,
    PrintJobCancelledError,
    print_pdf_to_ipp,
    probe_printer,
)
from app.romeo import probe_romeo, send_plt_to_romeo
from app.updater import check_for_update, get_update_progress, start_update_install
from app.version import APP_VERSION


def _resolve_data_dir() -> Path:
    env = os.environ.get("DATA_DIR", "").strip()
    if env:
        return Path(env)
    if Path("/app/data").exists():
        return Path("/app/data")
    sys_name = platform.system()
    if sys_name == "Darwin":
        return Path.home() / "Library" / "Application Support" / "PXLPrintCut"
    if sys_name == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home()))
        return base / "PXLPrintCut"
    return Path.home() / ".local" / "share" / "pxl-print-cut"


APP_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    STATIC_DIR = Path(sys._MEIPASS) / "app" / "static"
else:
    STATIC_DIR = APP_DIR / "static"
DATA_DIR = _resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA_DIR / "settings.json"
ARTWORK_DIR = DATA_DIR / "artworks"
ARTWORK_DIR.mkdir(parents=True, exist_ok=True)
LIBRARY = ProjectLibrary(DATA_DIR / "library.db")

DEFAULT_ROMEO_IP = os.environ.get("ROMEO_DEFAULT_IP", "").strip()
DEFAULT_ROMEO_PORT = int(os.environ.get("ROMEO_DEFAULT_PORT", "8080"))
DEFAULT_PRINTER_IP = os.environ.get("PRINTER_DEFAULT_IP", "").strip()
DEFAULT_PRINTER_PORT = int(os.environ.get("PRINTER_DEFAULT_PORT", "631"))

_MCP_SERVER, _MCP_HTTP_APP = build_http_mcp_app()


@asynccontextmanager
async def _app_lifespan(_app: FastAPI):
    async with _MCP_SERVER.session_manager.run():
        yield


app = FastAPI(title="PXL Print & Cut", version=APP_VERSION, lifespan=_app_lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

logger = logging.getLogger("pxl-print-cut")

ARTWORKS: Dict[str, Dict[str, object]] = {}
_PRINT_JOBS_LOCK = threading.Lock()
_PRINT_JOBS: Dict[str, Dict[str, Any]] = {}
_PRINT_JOB_ORDER: List[str] = []
_PRINT_JOB_PAYLOADS: Dict[str, Dict[str, Any]] = {}
_PRINT_JOB_CANCEL: Dict[str, threading.Event] = {}
_PRINTER_QUEUES: Dict[Tuple[str, int], Deque[str]] = {}
_PRINTER_WORKERS: Dict[Tuple[str, int], threading.Thread] = {}


def _load_saved_settings() -> Dict[str, object]:
    defaults = {
        "machine_model": "romeo",
        "romeo_ip": DEFAULT_ROMEO_IP,
        "romeo_port": DEFAULT_ROMEO_PORT,
        "printer_ip": DEFAULT_PRINTER_IP,
        "printer_port": DEFAULT_PRINTER_PORT,
        "printer_media_source": "rear",
        "printer_media_type": "photographic-glossy",
        "printer_quality": 4,
        "artwork_dpi": 300,
        "auto_size_dpi": True,
        "scale_x": 1.0,
        "scale_y": 1.0,
        "offset_x_mm": 0.0,
        "offset_y_mm": 0.0,
        "overcut_mm": 0.5,
        "top_band": 0.85,
        "margin_left": 0.15,
        "margin_right": 0.15,
        "margin_bottom": 0.15,
        "mark_buffer_mm": 0.5,
        "mark_length_mm": 7.0,
        "mark_stroke_mm": 1.0,
    }
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            defaults.update(saved)
        except Exception:
            pass
    return defaults


def _save_settings(data: Dict[str, object]) -> None:
    SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _load_artworks_from_disk() -> None:
    for meta_path in sorted(ARTWORK_DIR.glob("*.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            art_id = meta["id"]
            img_path = ARTWORK_DIR / f"{art_id}.png"
            if img_path.exists():
                raw = img_path.read_bytes()
                if "suggested_shape" not in meta:
                    try:
                        with Image.open(io.BytesIO(raw)) as pil:
                            meta["suggested_shape"] = _detect_suggested_shape(pil)
                        meta_path.write_text(json.dumps(meta), encoding="utf-8")
                    except Exception:
                        meta["suggested_shape"] = "rect"
                meta["bytes"] = raw
                ARTWORKS[art_id] = meta
        except Exception:
            continue


_load_artworks_from_disk()


class JobRequest(BaseModel):
    job_name: str = "labels"
    # Sheet
    sheet_w: float = Field(13.0, gt=2.0, le=30.0)
    sheet_h: float = Field(19.0, gt=2.0, le=48.0)
    top_band: float = Field(0.85, ge=0.0, le=8.0)
    margin_left: float = Field(0.15, ge=0.0, le=3.0)
    margin_right: float = Field(0.15, ge=0.0, le=3.0)
    margin_bottom: float = Field(0.15, ge=0.0, le=3.0)
    mark_buffer_mm: float = Field(0.5, ge=0.0, le=20.0)
    mark_length_mm: float = Field(7.0, ge=4.0, le=15.0)
    mark_stroke_mm: float = Field(1.0, ge=0.4, le=2.5)
    show_corner_arrow: bool = True
    # Sheet splitting & target box
    split_mode: str = "none"  # "none" | "manual" | "box"
    split_rows: int = Field(1, ge=1, le=6)
    split_cols: int = Field(1, ge=1, le=6)
    gutter_in: float = Field(0.25, ge=0.0, le=2.0)
    box_w: float = Field(14.0, gt=1.0, le=36.0)
    box_h: float = Field(10.0, gt=1.0, le=36.0)
    box_clearance: float = Field(0.25, ge=0.0, le=2.0)
    trim_ticks: bool = True
    # Label
    shape: str = "circle"
    width: float = Field(3.1, gt=0.25, le=24.0)
    height: float = Field(3.1, gt=0.25, le=24.0)
    corner_radius: float = Field(0.25, ge=0.0, le=6.0)
    bleed: float = Field(0.0, ge=0.0, le=0.5)
    gap: float = Field(0.06, ge=0.0, le=2.0)
    pack_mode: str = "auto"
    custom_contours: List[List[List[float]]] = Field(default_factory=list)
    art_contours: Dict[str, List[List[List[float]]]] = Field(default_factory=dict)
    kiss_cut_card: bool = False
    card_trim_ticks: bool = True
    cut_outer_card: bool = False
    outer_card_radius: float = Field(0.0, ge=0.0, le=2.0)
    outer_card_inset_mm: float = Field(0.0, ge=0.0, le=5.0)
    # Slots & artworks
    disabled_indices: List[int] = Field(default_factory=list)
    slot_art_map: Dict[str, str] = Field(default_factory=dict)
    default_art_id: Optional[str] = None
    distribute_art_ids: List[str] = Field(default_factory=list)
    distribute_style: str = "grouped"  # "grouped" | "alternating"
    art_transforms: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    show_cut_lines: bool = False
    print_recall_code: bool = True
    # Calibration
    scale_x: float = Field(1.0, gt=0.8, lt=1.2)
    scale_y: float = Field(1.0, gt=0.8, lt=1.2)
    offset_x_mm: float = Field(0.0, ge=-15.0, le=15.0)
    offset_y_mm: float = Field(0.0, ge=-15.0, le=15.0)
    overcut_mm: float = Field(0.5, ge=0.0, le=3.0)
    # Romeo & Printer targets
    romeo_ip: Optional[str] = None
    romeo_port: Optional[int] = None
    printer_ip: Optional[str] = None
    printer_port: Optional[int] = None
    printer_media_source: str = "rear"
    printer_media_type: str = "photographic-glossy"
    printer_quality: int = 4
    printer_copies: int = 1


class SaveProjectRequest(BaseModel):
    id: Optional[str] = None
    name: str
    folder: str = "General"
    tags: List[str] = Field(default_factory=list)
    notes: str = ""
    config: JobRequest


class Base64ArtworkRequest(BaseModel):
    filename: str = "artwork.png"
    content_base64: str


class AutoSizeRequest(BaseModel):
    art_id: str
    dpi: float = Field(300.0, ge=36.0, le=2400.0)
    shape: Optional[str] = None
    sheet_w: float = Field(13.0, gt=2.0, le=30.0)
    sheet_h: float = Field(19.0, gt=2.0, le=48.0)
    top_band: float = Field(0.85, ge=0.0, le=8.0)
    margin_left: float = Field(0.15, ge=0.0, le=3.0)
    margin_right: float = Field(0.15, ge=0.0, le=3.0)
    margin_bottom: float = Field(0.15, ge=0.0, le=3.0)
    mark_buffer_mm: float = Field(0.5, ge=0.0, le=20.0)
    mark_length_mm: float = Field(7.0, ge=4.0, le=15.0)
    mark_stroke_mm: float = Field(1.0, ge=0.4, le=2.5)
    bleed: float = Field(0.0, ge=0.0, le=0.5)
    gap: float = Field(0.06, ge=0.0, le=2.0)
    corner_radius: float = Field(0.25, ge=0.0, le=6.0)
    split_mode: str = "none"
    split_rows: int = Field(1, ge=1, le=6)
    split_cols: int = Field(1, ge=1, le=6)
    gutter_in: float = Field(0.25, ge=0.0, le=2.0)
    box_w: float = Field(14.0, gt=1.0, le=36.0)
    box_h: float = Field(10.0, gt=1.0, le=36.0)
    box_clearance: float = Field(0.25, ge=0.0, le=2.0)


class PreviewRequest(JobRequest):
    dpi: int = Field(96, ge=36, le=200)
    show_overlays: bool = True
    show_slot_numbers: bool = True


class TraceContourRequest(BaseModel):
    art_id: str
    mode: str = "auto"  # "auto" | "alpha" | "light_on_dark" | "dark_on_light" | "mask"
    threshold: int = Field(120, ge=10, le=245)
    offset_mm: float = Field(-0.3, ge=-10.0, le=10.0)
    smoothing: float = Field(1.0, ge=0.0, le=3.0)
    label_w_in: float = Field(4.0, gt=0.25, le=24.0)
    label_h_in: float = Field(4.5, gt=0.25, le=24.0)
    keep_all_islands: bool = False


def _specs_from_req(req: JobRequest):
    sheet = SheetSpec(
        sheet_w=req.sheet_w,
        sheet_h=req.sheet_h,
        top_band=req.top_band,
        margin_left=req.margin_left,
        margin_right=req.margin_right,
        margin_bottom=req.margin_bottom,
        mark_buffer_mm=req.mark_buffer_mm,
        mark_length_mm=req.mark_length_mm,
        mark_stroke_mm=req.mark_stroke_mm,
        show_corner_arrow=req.show_corner_arrow,
    )
    split = SplitSpec(
        mode=req.split_mode if req.split_mode in ("none", "manual", "box") else "none",  # type: ignore[arg-type]
        split_rows=req.split_rows,
        split_cols=req.split_cols,
        gutter_in=req.gutter_in,
        box_w=req.box_w,
        box_h=req.box_h,
        box_clearance=req.box_clearance,
        trim_ticks=req.trim_ticks,
    )
    def _norm_loops(raw_loops: List[List[List[float]]]) -> List[List[Tuple[float, float]]]:
        out: List[List[Tuple[float, float]]] = []
        for loop in raw_loops or []:
            pts = [(float(p[0]), float(p[1])) for p in loop if len(p) >= 2]
            if len(pts) >= 3:
                out.append(pts)
        return out

    label = LabelSpec(
        shape=req.shape,  # type: ignore[arg-type]
        width=req.width,
        height=req.height,
        corner_radius=req.corner_radius,
        bleed=req.bleed,
        gap=req.gap,
        pack_mode=req.pack_mode,  # type: ignore[arg-type]
        custom_contours=_norm_loops(req.custom_contours),
        art_contours={aid: _norm_loops(loops) for aid, loops in (req.art_contours or {}).items()},
        kiss_cut_card=req.kiss_cut_card,
        card_trim_ticks=req.card_trim_ticks,
        cut_outer_card=req.cut_outer_card,
        outer_card_radius=req.outer_card_radius,
        outer_card_inset_mm=req.outer_card_inset_mm,
    )
    cal = CalibrationSpec(
        scale_x=req.scale_x,
        scale_y=req.scale_y,
        offset_x_mm=req.offset_x_mm,
        offset_y_mm=req.offset_y_mm,
        overcut_mm=req.overcut_mm,
    )
    slot_map = {int(k): v for k, v in req.slot_art_map.items()}
    layout = compute_layout(
        sheet=sheet,
        label=label,
        disabled_indices=req.disabled_indices,
        slot_art_map=slot_map,
        default_art_id=req.default_art_id,
        split=split,
        distribute_art_ids=req.distribute_art_ids,
        distribute_style=req.distribute_style if req.distribute_style in ("grouped", "alternating") else "grouped",
    )
    return sheet, split, label, cal, layout


def _safe_filename(name: str, ext: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("_") or "labels"
    return f"{cleaned}.{ext}"


def _merged_artworks(req: JobRequest) -> Dict[str, Dict[str, object]]:
    out: Dict[str, Dict[str, object]] = {}
    for art_id, art in ARTWORKS.items():
        tr = req.art_transforms.get(art_id, {})
        out[art_id] = {
            "bytes": art["bytes"],
            "fit": tr.get("fit", "cover"),
            "zoom": float(tr.get("zoom", 1.0)),
            "rotation": int(tr.get("rotation", 0)),
            "pan_x": float(tr.get("pan_x", 0.0)),
            "pan_y": float(tr.get("pan_y", 0.0)),
        }
    return out


def _project_summary(req: JobRequest) -> str:
    sheet, split, label, cal, layout = _specs_from_req(req)
    active = sum(1 for s in layout.slots if s.enabled)
    shape_desc = (
        f'{req.width:g}" circle'
        if req.shape == "circle"
        else f'{req.width:g}"×{req.height:g}" {req.shape.replace("_", " ")}'
    )
    split_note = ""
    if layout.split.rows > 1 or layout.split.cols > 1 or layout.split.horiz_cuts or layout.split.vert_cuts:
        split_note = f' · {layout.split.rows}×{layout.split.cols} ({layout.split.piece_w:.1f}"×{layout.split.piece_h:.1f}")'
    return f'{active} labels · {req.sheet_w:g}"×{req.sheet_h:g}" · {shape_desc}{split_note}'


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/health")
def health():
    return {"ok": True, "version": APP_VERSION}


@app.get("/api/update/check")
def api_update_check():
    return check_for_update()


@app.post("/api/update/install")
def api_update_install():
    try:
        return start_update_install()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/update/progress")
def api_update_progress():
    return get_update_progress()


@app.get("/api/settings")
def get_settings():
    return _load_saved_settings()


@app.post("/api/settings")
def update_settings(payload: Dict[str, object]):
    current = _load_saved_settings()
    allowed = set(current.keys())
    for k, v in payload.items():
        if k in allowed:
            current[k] = v
    _save_settings(current)
    return current


def _detect_suggested_shape(pil: Image.Image) -> str:
    """Detect whether an uploaded image is likely a circle, rounded_rect, or rect."""
    w, h = pil.size
    if w <= 0 or h <= 0:
        return "rect"
    is_square = abs(w - h) / max(w, h) <= 0.02
    has_alpha = pil.mode in ("RGBA", "LA") or (pil.mode == "P" and "transparency" in pil.info)
    if has_alpha:
        rgba = pil.convert("RGBA")
        corners = [
            rgba.getpixel((0, 0))[3],
            rgba.getpixel((w - 1, 0))[3],
            rgba.getpixel((0, h - 1))[3],
            rgba.getpixel((w - 1, h - 1))[3],
        ]
        if all(a < 128 for a in corners):
            # Sample 11% inward on all 4 diagonals: outside an inscribed circle, inside typical rounded rects
            dx = max(1, int(w * 0.11))
            dy = max(1, int(h * 0.11))
            diags = [
                rgba.getpixel((dx, dy))[3],
                rgba.getpixel((w - 1 - dx, dy))[3],
                rgba.getpixel((dx, h - 1 - dy))[3],
                rgba.getpixel((w - 1 - dx, h - 1 - dy))[3],
            ]
            if is_square and all(a < 128 for a in diags):
                return "circle"
            return "rounded_rect"
    return "rect"


@app.get("/api/artworks")
def list_artworks(include_hidden: bool = False):
    return [
        {
            "id": a["id"],
            "name": a["name"],
            "width": a["width"],
            "height": a["height"],
            "suggested_shape": a.get("suggested_shape", "rect"),
            "in_tray": a.get("in_tray", True),
            "url": f"/api/artworks/{a['id']}/image",
        }
        for a in ARTWORKS.values()
        if include_hidden or a.get("in_tray", True)
    ]


def _ingest_artwork_bytes(raw: bytes, filename: str) -> Dict[str, Any]:
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file.")
    ext = Path(filename or "artwork.png").suffix.lower()

    try:
        if ext in (".pdf", ".ai"):
            doc = fitz.open(stream=raw, filetype="pdf")
            if doc.page_count == 0:
                raise ValueError("PDF/AI file has no pages.")
            page = doc[0]
            pix = page.get_pixmap(dpi=300, alpha=True)
            img_bytes = pix.tobytes("png")
            pil = Image.open(io.BytesIO(img_bytes))
            doc.close()
        else:
            pil = Image.open(io.BytesIO(raw))
            pil = ImageOps.exif_transpose(pil)
            buf = io.BytesIO()
            pil.save(buf, format="PNG")
            img_bytes = buf.getvalue()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not read image/PDF/AI file: {exc}")

    art_id = uuid.uuid4().hex[:10]
    w, h = pil.size
    suggested_shape = _detect_suggested_shape(pil)
    meta = {
        "id": art_id,
        "name": Path(filename or "artwork.png").stem,
        "width": w,
        "height": h,
        "suggested_shape": suggested_shape,
        "in_tray": True,
    }
    (ARTWORK_DIR / f"{art_id}.png").write_bytes(img_bytes)
    (ARTWORK_DIR / f"{art_id}.json").write_text(json.dumps(meta), encoding="utf-8")

    ARTWORKS[art_id] = {**meta, "bytes": img_bytes}
    return {**meta, "url": f"/api/artworks/{art_id}/image"}


@app.post("/api/artworks")
async def upload_artwork(file: UploadFile = File(...)):
    raw = await file.read()
    return _ingest_artwork_bytes(raw, file.filename or "artwork.png")


@app.post("/api/artworks/batch")
async def upload_artworks_batch(files: List[UploadFile] = File(...)):
    """Upload multiple artwork files in a single request."""
    uploaded: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for f in files:
        fname = f.filename or "artwork.png"
        try:
            raw = await f.read()
            uploaded.append(_ingest_artwork_bytes(raw, fname))
        except HTTPException as exc:
            errors.append({"filename": fname, "error": str(exc.detail)})
        except Exception as exc:
            errors.append({"filename": fname, "error": str(exc)})
    if not uploaded and errors:
        raise HTTPException(status_code=400, detail=f"All uploads failed: {errors[0]['error']}")
    return {"uploaded": uploaded, "errors": errors, "count": len(uploaded)}


@app.post("/api/artworks/base64")
def upload_artwork_base64(req: Base64ArtworkRequest):
    b64 = req.content_base64.strip()
    if "," in b64 and b64.lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(b64, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 payload: {exc}")
    return _ingest_artwork_bytes(raw, req.filename)


@app.get("/api/artworks/{art_id}/image")
def get_artwork_image(art_id: str):
    art = ARTWORKS.get(art_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artwork not found.")
    return Response(content=art["bytes"], media_type="image/png")  # type: ignore[arg-type]


def _remove_or_hide_artwork(art_id: str, referenced: Optional[set] = None) -> Dict[str, Any]:
    ref_ids = referenced if referenced is not None else LIBRARY.referenced_artwork_ids()
    if art_id in ref_ids:
        # Keep file on disk so saved Library projects stay intact, but remove it from the active tray
        art = ARTWORKS.get(art_id)
        if art is not None:
            art["in_tray"] = False
            meta_path = ARTWORK_DIR / f"{art_id}.json"
            meta = {k: v for k, v in art.items() if k != "bytes"}
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return {"ok": True, "action": "removed_from_tray", "kept_for_library": True}
    if art_id in ARTWORKS:
        del ARTWORKS[art_id]
    for suffix in (".png", ".json"):
        p = ARTWORK_DIR / f"{art_id}{suffix}"
        if p.exists():
            p.unlink()
    return {"ok": True, "action": "deleted", "kept_for_library": False}


@app.post("/api/artworks/clear-tray")
def clear_artwork_tray():
    """Remove all artworks from the active workspace tray (deleting unreferenced ones, keeping Library-used ones on disk)."""
    ref_ids = LIBRARY.referenced_artwork_ids()
    deleted = 0
    hidden = 0
    for art_id in list(ARTWORKS.keys()):
        if not ARTWORKS[art_id].get("in_tray", True):
            continue
        res = _remove_or_hide_artwork(art_id, referenced=ref_ids)
        if res["action"] == "deleted":
            deleted += 1
        else:
            hidden += 1
    return {"ok": True, "deleted": deleted, "kept_for_library": hidden}


@app.delete("/api/artworks/{art_id}")
def delete_artwork(art_id: str):
    return _remove_or_hide_artwork(art_id)


@app.post("/api/contour/trace")
def trace_artwork_contour(req: TraceContourRequest):
    """Auto-trace custom cut contour(s) from an uploaded artwork (transparent PNG or card emblem)."""
    art = ARTWORKS.get(req.art_id)
    if not art:
        raise HTTPException(status_code=404, detail=f"Artwork '{req.art_id}' not found.")
    try:
        res = trace_contour_from_image(
            art["bytes"],  # type: ignore[arg-type]
            mode=req.mode,
            threshold=req.threshold,
            offset_mm=req.offset_mm,
            smoothing=req.smoothing,
            label_w_in=req.label_w_in,
            label_h_in=req.label_h_in,
            keep_all_islands=req.keep_all_islands,
        )
        res["art_id"] = req.art_id
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/contour/upload")
async def upload_custom_contour(
    file: UploadFile = File(...),
    threshold: int = Form(120),
    offset_mm: float = Form(0.0),
    smoothing: float = Form(1.0),
    label_w_in: float = Form(4.0),
    label_h_in: float = Form(4.5),
    keep_all_islands: bool = Form(False),
):
    """Extract custom cut contour(s) from an SVG, PDF/.AI CutContour, or mask/emblem PNG."""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty contour file.")
    filename = file.filename or "contour.svg"
    ext = Path(filename).suffix.lower()
    try:
        if ext == ".svg":
            res = extract_contour_from_svg(raw)
        elif ext in (".pdf", ".ai"):
            res = extract_contour_from_pdf(raw)
        else:
            res = trace_contour_from_image(
                raw,
                mode="mask",
                threshold=threshold,
                offset_mm=offset_mm,
                smoothing=smoothing,
                label_w_in=label_w_in,
                label_h_in=label_h_in,
                keep_all_islands=keep_all_islands,
            )
        res["filename"] = filename
        return res
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not extract contour from {filename}: {exc}")


@app.post("/api/layout")
def preview_layout(req: JobRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    tb_h = int(round(layout.mark_h * HPGL_PER_IN * cal.scale_y))
    tb_w = int(round(layout.mark_w * HPGL_PER_IN * cal.scale_x))
    sr = layout.split
    art_counts: Dict[str, int] = {}
    for s in layout.slots:
        if s.enabled and s.art_id:
            art_counts[s.art_id] = art_counts.get(s.art_id, 0) + 1
    yield_suggestions = compute_yield_suggestions(
        sheet=sheet,
        label=label,
        split=split,
        current_count=len(layout.slots),
    )
    return {
        "mode_used": layout.mode_used,
        "candidates": layout.candidates,
        "active_count": sum(1 for s in layout.slots if s.enabled),
        "total_count": len(layout.slots),
        "artwork_counts": art_counts,
        "yield_suggestions": yield_suggestions,
        "marks": {
            "left": round(layout.mark_left, 4),
            "bottom": round(layout.mark_bottom, 4),
            "right": round(layout.mark_right, 4),
            "top": round(layout.mark_top, 4),
            "width_in": round(layout.mark_w, 4),
            "height_in": round(layout.mark_h, 4),
            "tb26_h": tb_h,
            "tb26_w": tb_w,
        },
        "usable": {
            "left": round(layout.usable_left, 4),
            "bottom": round(layout.usable_bottom, 4),
            "right": round(layout.usable_right, 4),
            "top": round(layout.usable_top, 4),
        },
        "split": {
            "mode_used": sr.mode_used,
            "rows": sr.rows,
            "cols": sr.cols,
            "gutter_in": round(sr.gutter_in, 4),
            "horiz_cuts": [round(y, 4) for y in sr.horiz_cuts],
            "vert_cuts": [round(x, 4) for x in sr.vert_cuts],
            "piece_w": round(sr.piece_w, 3),
            "piece_h": round(sr.piece_h, 3),
            "trim_top_band": sr.trim_top_band,
            "summary": sr.summary,
            "panels": [
                {"row": p.row, "col": p.col, "x0": round(p.x0, 4), "y0": round(p.y0, 4), "x1": round(p.x1, 4), "y1": round(p.y1, 4)}
                for p in sr.panels
            ],
        },
        "slots": [
            {
                "index": s.index,
                "cx": round(s.cx, 4),
                "cy": round(s.cy, 4),
                "w": round(s.w, 4),
                "h": round(s.h, 4),
                "rotated": s.rotated,
                "enabled": s.enabled,
                "art_id": s.art_id,
                "panel_row": s.panel_row,
                "panel_col": s.panel_col,
            }
            for s in layout.slots
        ],
    }


@app.post("/api/layout/auto-size")
def auto_size_layout(req: AutoSizeRequest):
    art = ARTWORKS.get(req.art_id)
    if not art:
        raise HTTPException(status_code=404, detail=f"Artwork '{req.art_id}' not found.")
    sheet = SheetSpec(
        sheet_w=req.sheet_w,
        sheet_h=req.sheet_h,
        top_band=req.top_band,
        margin_left=req.margin_left,
        margin_right=req.margin_right,
        margin_bottom=req.margin_bottom,
        mark_buffer_mm=req.mark_buffer_mm,
        mark_length_mm=req.mark_length_mm,
        mark_stroke_mm=req.mark_stroke_mm,
    )
    sized = compute_auto_size_for_artwork(
        width_px=int(art["width"]),
        height_px=int(art["height"]),
        suggested_shape=str(art.get("suggested_shape", "rect")),
        sheet=sheet,
        bleed=req.bleed,
        dpi=req.dpi,
        shape_override=req.shape,
    )
    job_req = JobRequest(
        job_name=str(art["name"]),
        sheet_w=req.sheet_w,
        sheet_h=req.sheet_h,
        top_band=req.top_band,
        margin_left=req.margin_left,
        margin_right=req.margin_right,
        margin_bottom=req.margin_bottom,
        mark_buffer_mm=req.mark_buffer_mm,
        mark_length_mm=req.mark_length_mm,
        mark_stroke_mm=req.mark_stroke_mm,
        split_mode=req.split_mode,
        split_rows=req.split_rows,
        split_cols=req.split_cols,
        gutter_in=req.gutter_in,
        box_w=req.box_w,
        box_h=req.box_h,
        box_clearance=req.box_clearance,
        shape=str(sized["shape"]),
        width=float(sized["width"]),
        height=float(sized["height"]),
        corner_radius=req.corner_radius,
        bleed=req.bleed,
        gap=req.gap,
        pack_mode="auto",
        default_art_id=req.art_id,
    )
    layout_data = preview_layout(job_req)
    return {
        "art_id": req.art_id,
        "art_name": art["name"],
        "art_px": {"width": art["width"], "height": art["height"]},
        "sizing": sized,
        "recommended_config": job_req.model_dump(),
        "layout": layout_data,
    }


@app.post("/api/preview/png")
def export_preview_png(req: PreviewRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    png_bytes = render_preview_png(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=_merged_artworks(req),
        show_cut_lines=req.show_cut_lines,
        draw_trim_ticks=split.trim_ticks,
        show_overlays=req.show_overlays,
        show_slot_numbers=req.show_slot_numbers,
        dpi=req.dpi,
    )
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "X-PXL-Active-Labels": str(sum(1 for s in layout.slots if s.enabled)),
            "X-PXL-Pack-Mode": layout.mode_used,
            "X-PXL-Mark-Box": f"{layout.mark_w:.3f}x{layout.mark_h:.3f}",
        },
    )


def _record_and_format_recall(
    req: JobRequest,
    sheet: SheetSpec,
    label: LabelSpec,
    layout: Any,
    *,
    action: str = "print",
) -> Tuple[Dict[str, Any], str]:
    """Persist an exact printed sheet snapshot and return (record_dict, stamp_meta_text)."""
    active = sum(1 for s in layout.slots if s.enabled)
    thumb_id = next((s.art_id for s in layout.slots if s.enabled and s.art_id), req.default_art_id)
    dim_txt = (
        f'{label.width:g}"'
        if label.shape == "circle"
        else f'{label.width:g}×{label.height:g}"'
    )
    summary = f'{active} label{"s" if active != 1 else ""} · {sheet.sheet_w:g}"×{sheet.sheet_h:g}" · {dim_txt}'
    rec = LIBRARY.record_print_snapshot(
        job_name=req.job_name or "labels",
        summary=summary,
        label_count=active,
        thumb_art_id=thumb_id,
        config=req.model_dump(),
        action=action,
    )
    date_tag = time.strftime("%m/%d")
    jname = (req.job_name or "labels").strip()[:36]
    recall_meta = f"{jname} ({active}× {dim_txt}) · {date_tag}"
    return rec, recall_meta


@app.post("/api/export/pdf")
def export_pdf(req: JobRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    rec, recall_meta = _record_and_format_recall(req, sheet, label, layout, action="pdf")
    pdf_bytes = generate_print_pdf(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=_merged_artworks(req),
        show_cut_lines=req.show_cut_lines,
        draw_trim_ticks=split.trim_ticks,
        recall_code=rec["display_code"] if req.print_recall_code else None,
        recall_meta=recall_meta,
    )
    fname = _safe_filename(f"{req.job_name}_PRINT", "pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-PXL-Recall-Code": rec["display_code"],
            "Access-Control-Expose-Headers": "Content-Disposition, X-PXL-Recall-Code",
        },
    )


@app.post("/api/export/plt")
def export_plt(req: JobRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    if not any(s.enabled for s in layout.slots):
        raise HTTPException(status_code=400, detail="No active labels to cut.")
    plt_text = generate_plt(layout=layout, label=label, cal=cal)
    fname = _safe_filename(f"{req.job_name}_CUT", "plt")
    return Response(
        content=plt_text.encode("ascii"),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# --- Project Library Endpoints ---

@app.get("/api/projects")
def list_projects(
    folder: Optional[str] = None,
    tag: Optional[str] = None,
    q: Optional[str] = None,
):
    return LIBRARY.list_projects(folder=folder, tag=tag, q=q)


@app.post("/api/projects")
def save_project(req: SaveProjectRequest):
    cfg = req.config
    thumb = cfg.default_art_id
    if not thumb and cfg.slot_art_map:
        thumb = next((v for v in cfg.slot_art_map.values() if v), None)
    if thumb and thumb not in ARTWORKS:
        thumb = None
    summary = _project_summary(cfg)
    return LIBRARY.save_project(
        name=req.name,
        folder=req.folder,
        tags=req.tags,
        notes=req.notes,
        config=cfg.model_dump(),
        summary=summary,
        thumb_art_id=thumb,
        project_id=req.id,
    )


@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    proj = LIBRARY.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    return proj


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str):
    ok = LIBRARY.delete_project(project_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"ok": True}


@app.get("/api/projects/{project_id}/pdf")
def download_project_pdf(project_id: str):
    proj = LIBRARY.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    req = JobRequest(**proj["config"])
    req.job_name = proj["name"]
    return export_pdf(req)


@app.get("/api/projects/{project_id}/plt")
def download_project_plt(project_id: str):
    proj = LIBRARY.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    req = JobRequest(**proj["config"])
    req.job_name = proj["name"]
    return export_plt(req)


@app.post("/api/projects/{project_id}/cut")
def cut_saved_project(project_id: str, ip: Optional[str] = None, port: Optional[int] = None):
    proj = LIBRARY.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    req = JobRequest(**proj["config"])
    if ip:
        req.romeo_ip = ip
    if port:
        req.romeo_port = port
    return cut_on_romeo(req)


@app.post("/api/projects/{project_id}/print")
def print_saved_project(
    project_id: str,
    ip: Optional[str] = None,
    port: Optional[int] = None,
    media_source: Optional[str] = None,
    media_type: Optional[str] = None,
    quality: Optional[int] = None,
    copies: int = 1,
):
    proj = LIBRARY.get_project(project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found.")
    settings = _load_saved_settings()
    req = JobRequest(**proj["config"])
    req.job_name = proj["name"]
    req.printer_ip = ip or str(settings["printer_ip"])
    req.printer_port = port or int(settings["printer_port"])
    req.printer_media_source = media_source or str(settings["printer_media_source"])
    req.printer_media_type = media_type or str(settings["printer_media_type"])
    req.printer_quality = quality if quality is not None else int(settings["printer_quality"])
    req.printer_copies = copies
    return print_on_lan_printer(req)


# --- LAN Auto-Discovery (Printers & Siser Cutters) ---

@app.post("/api/discover")
def discover_devices(payload: Optional[Dict[str, Any]] = None):
    settings = _load_saved_settings()
    hints: List[str] = []
    for key in ("romeo_ip", "printer_ip"):
        v = str(settings.get(key) or "").strip()
        if v:
            hints.append(v)
    if payload:
        for key in ("subnet", "romeo_ip", "printer_ip"):
            v = str(payload.get(key) or "").strip()
            if v:
                hints.append(v)
    return discover_lan_devices(hints=hints, scan_subnet=True)


# --- Direct LAN Printer (IPPS / PWG Raster / Native PDF) ---

@app.get("/api/printer/status")
def printer_status(ip: Optional[str] = None, port: Optional[int] = None):
    settings = _load_saved_settings()
    target_ip = (ip if ip is not None else str(settings["printer_ip"])).strip()
    target_port = port or int(settings["printer_port"])
    if not target_ip:
        return {
            "online": False,
            "unconfigured": True,
            "media_source_options": [{"id": k, "label": v} for k, v in MEDIA_SOURCE_LABELS],
            "media_type_options": [{"id": k, "label": v} for k, v in MEDIA_TYPE_LABELS],
        }
    try:
        res = probe_printer(target_ip, target_port)
        res["media_source_options"] = [{"id": k, "label": v} for k, v in MEDIA_SOURCE_LABELS]
        res["media_type_options"] = [{"id": k, "label": v} for k, v in MEDIA_TYPE_LABELS]
        return res
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"online": False, "error": str(exc)})


def _serialize_print_job_locked(token: str) -> Optional[Dict[str, Any]]:
    j = _PRINT_JOBS.get(token)
    if j is None:
        return None
    snap = dict(j)
    if snap["status"] == "running" and snap.get("started_at"):
        snap["elapsed_s"] = round(time.monotonic() - snap["started_at"], 1)
    # Compute 1-based queue position among active+queued jobs on the same printer
    key = (snap["host"], snap["port"])
    q = _PRINTER_QUEUES.get(key)
    pos = 0
    if snap["status"] == "running":
        pos = 1
    elif snap["status"] == "queued" and q is not None:
        # Count if a job is currently running on this printer
        running_on_printer = any(
            v["status"] == "running" and v["host"] == snap["host"] and v["port"] == snap["port"]
            for v in _PRINT_JOBS.values()
        )
        try:
            idx = list(q).index(token)
            pos = idx + (2 if running_on_printer else 1)
        except ValueError:
            pos = 0
    snap["queue_position"] = pos
    snap.pop("started_at", None)
    snap.pop("created_at", None)
    return snap


def _printer_queue_worker(printer_key: Tuple[str, int]) -> None:
    ip, port = printer_key
    ran_any = False
    while True:
        with _PRINT_JOBS_LOCK:
            q = _PRINTER_QUEUES.get(printer_key)
            token = None
            while q:
                cand = q.popleft()
                j = _PRINT_JOBS.get(cand)
                ev = _PRINT_JOB_CANCEL.get(cand)
                if j is None or j["status"] != "queued" or (ev and ev.is_set()):
                    _PRINT_JOB_PAYLOADS.pop(cand, None)
                    _PRINT_JOB_CANCEL.pop(cand, None)
                    continue
                token = cand
                j["status"] = "running"
                j["stage"] = "preparing"
                j["progress"] = 3
                j["started_at"] = time.monotonic()
                j["message"] = f"Starting '{j['job_name']}' on {ip}…"
                payload = _PRINT_JOB_PAYLOADS.pop(cand, None)
                cancel_ev = ev
                break
            if token is None:
                _PRINTER_WORKERS.pop(printer_key, None)
                return

        if payload is None:
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(token)
                if j is not None:
                    j["status"] = "error"
                    j["stage"] = "error"
                    j["error"] = "Missing print payload."
                    j["message"] = j["error"]
            continue

        # Brief cooldown between back-to-back sheets so the printer clears the previous job
        if ran_any:
            if cancel_ev is not None:
                if cancel_ev.wait(2.0):
                    with _PRINT_JOBS_LOCK:
                        j = _PRINT_JOBS.get(token)
                        if j is not None:
                            j["status"] = "cancelled"
                            j["stage"] = "cancelled"
                            j["message"] = "Cancelled before printing."
                        _PRINT_JOB_CANCEL.pop(token, None)
                    continue
            else:
                time.sleep(2.0)

        started = time.monotonic()

        def _on_progress(stage: str, pct: int, msg: str, sent: int, total: int, _tok: str = token, _st: float = started) -> None:
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(_tok)
                if j is not None:
                    j["stage"] = stage
                    j["progress"] = pct
                    j["message"] = msg
                    j["bytes_sent"] = sent
                    j["total_bytes"] = total
                    j["elapsed_s"] = round(time.monotonic() - _st, 1)

        try:
            res = print_pdf_to_ipp(
                host=ip,
                port=port,
                pdf_bytes=payload["pdf_bytes"],
                sheet_w_in=payload["sheet_w_in"],
                sheet_h_in=payload["sheet_h_in"],
                job_name=payload["job_name"],
                media_source=payload["media_source"],
                media_type=payload["media_type"],
                print_quality=payload["print_quality"],
                copies=payload["copies"],
                progress_cb=_on_progress,
                cancel_event=cancel_ev,
            )
            ran_any = True
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(token)
                if j is not None:
                    j["status"] = "done"
                    j["stage"] = "done"
                    j["progress"] = 100
                    j["elapsed_s"] = res.get("elapsed_s", round(time.monotonic() - started, 1))
                    j["result"] = res
        except PrintJobCancelledError as exc:
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(token)
                if j is not None:
                    j["status"] = "cancelled"
                    j["stage"] = "cancelled"
                    j["message"] = str(exc) or "Cancelled before streaming."
                    j["elapsed_s"] = round(time.monotonic() - started, 1)
        except Exception as exc:
            logger.exception("Direct print job %s to %s:%s failed", token, ip, port)
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(token)
                if j is not None:
                    j["status"] = "error"
                    j["stage"] = "error"
                    j["error"] = f"Failed to print to {ip}:{port}: {exc}"
                    j["message"] = j["error"]
                    j["elapsed_s"] = round(time.monotonic() - started, 1)
        finally:
            with _PRINT_JOBS_LOCK:
                _PRINT_JOB_CANCEL.pop(token, None)


def _start_background_print(
    *,
    ip: str,
    port: int,
    pdf_bytes: bytes,
    sheet_w_in: float,
    sheet_h_in: float,
    job_name: str,
    media_source: str,
    media_type: str,
    print_quality: int,
    copies: int,
    summary: str = "",
    recall_code: Optional[str] = None,
    recall_display_code: Optional[str] = None,
) -> Dict[str, Any]:
    token = uuid.uuid4().hex[:12]
    now = time.monotonic()
    printer_key = (ip, port)
    qual_lbl = "High" if int(print_quality) >= 5 else "Normal"
    copies_lbl = f" ×{copies}" if int(copies) > 1 else ""
    auto_summary = summary or f'{sheet_w_in:g}"×{sheet_h_in:g}" · {qual_lbl}{copies_lbl}'

    entry: Dict[str, Any] = {
        "job_token": token,
        "job_name": job_name,
        "summary": auto_summary,
        "host": ip,
        "port": port,
        "copies": copies,
        "print_quality": print_quality,
        "media_type": media_type,
        "recall_code": recall_code,
        "recall_display_code": recall_display_code,
        "status": "queued",
        "stage": "queued",
        "progress": 0,
        "message": f"Queued for {ip}…",
        "bytes_sent": 0,
        "total_bytes": 0,
        "created_at": now,
        "started_at": None,
        "elapsed_s": 0.0,
        "result": None,
        "error": None,
    }
    payload = {
        "pdf_bytes": pdf_bytes,
        "sheet_w_in": sheet_w_in,
        "sheet_h_in": sheet_h_in,
        "job_name": job_name,
        "media_source": media_source,
        "media_type": media_type,
        "print_quality": print_quality,
        "copies": copies,
    }

    with _PRINT_JOBS_LOCK:
        # Keep memory bounded: prune oldest finished jobs beyond 25
        finished = [k for k in _PRINT_JOB_ORDER if k in _PRINT_JOBS and _PRINT_JOBS[k]["status"] not in ("running", "queued")]
        for old_k in finished[:-25]:
            _PRINT_JOBS.pop(old_k, None)
            if old_k in _PRINT_JOB_ORDER:
                _PRINT_JOB_ORDER.remove(old_k)

        _PRINT_JOBS[token] = entry
        _PRINT_JOB_ORDER.append(token)
        _PRINT_JOB_PAYLOADS[token] = payload
        _PRINT_JOB_CANCEL[token] = threading.Event()

        q = _PRINTER_QUEUES.setdefault(printer_key, deque())
        q.append(token)

        worker = _PRINTER_WORKERS.get(printer_key)
        if worker is None or not worker.is_alive():
            worker = threading.Thread(
                target=_printer_queue_worker,
                args=(printer_key,),
                name=f"ipp-queue-{ip}-{port}",
                daemon=True,
            )
            _PRINTER_WORKERS[printer_key] = worker
            worker.start()

        snap = _serialize_print_job_locked(token) or {}
        q_pos = snap.get("queue_position", 1)

    return {
        "ok": True,
        "async": True,
        "queued": q_pos > 1,
        "queue_position": q_pos,
        "job_token": token,
        "host": ip,
        "port": port,
        "recall_code": recall_code,
        "recall_display_code": recall_display_code,
    }


@app.get("/api/printer/queue")
def get_printer_queue():
    with _PRINT_JOBS_LOCK:
        jobs = []
        running_count = 0
        queued_count = 0
        for tok in _PRINT_JOB_ORDER:
            snap = _serialize_print_job_locked(tok)
            if snap is None:
                continue
            if snap["status"] == "running":
                running_count += 1
            elif snap["status"] == "queued":
                queued_count += 1
            jobs.append(snap)
    # Show running first, then queued in FIFO order, then recent finished newest-first
    running = [j for j in jobs if j["status"] == "running"]
    queued = [j for j in jobs if j["status"] == "queued"]
    finished = list(reversed([j for j in jobs if j["status"] not in ("running", "queued")]))[:12]
    return {
        "running_count": running_count,
        "queued_count": queued_count,
        "active_count": running_count + queued_count,
        "jobs": running + queued + finished,
    }


@app.delete("/api/printer/queue/completed")
def clear_completed_print_jobs():
    with _PRINT_JOBS_LOCK:
        removed = 0
        for tok in list(_PRINT_JOB_ORDER):
            j = _PRINT_JOBS.get(tok)
            if j and j["status"] not in ("running", "queued"):
                _PRINT_JOBS.pop(tok, None)
                _PRINT_JOB_ORDER.remove(tok)
                removed += 1
    return {"ok": True, "removed": removed}


@app.get("/api/printer/job/{token}")
def get_printer_job(token: str):
    with _PRINT_JOBS_LOCK:
        snap = _serialize_print_job_locked(token)
    if snap is None:
        raise HTTPException(status_code=404, detail="Print job not found.")
    return snap


@app.delete("/api/printer/job/{token}")
def cancel_printer_job(token: str):
    with _PRINT_JOBS_LOCK:
        j = _PRINT_JOBS.get(token)
        if j is None:
            raise HTTPException(status_code=404, detail="Print job not found.")
        if j["status"] == "queued":
            j["status"] = "cancelled"
            j["stage"] = "cancelled"
            j["message"] = "Removed from print queue."
            _PRINT_JOB_PAYLOADS.pop(token, None)
            ev = _PRINT_JOB_CANCEL.pop(token, None)
            if ev:
                ev.set()
            q = _PRINTER_QUEUES.get((j["host"], j["port"]))
            if q and token in q:
                q.remove(token)
            return {"ok": True, "status": "cancelled"}
        if j["status"] == "running" and j["stage"] in ("preparing", "probing", "rasterizing", "waiting_printer"):
            ev = _PRINT_JOB_CANCEL.get(token)
            if ev:
                ev.set()
            j["message"] = "Cancelling…"
            return {"ok": True, "status": "cancelling", "message": "Cancelling print job…"}
        if j["status"] == "running" and int(j.get("copies", 1)) > 1:
            ev = _PRINT_JOB_CANCEL.get(token)
            if ev:
                ev.set()
            j["message"] = "Stopping after current copy finishes…"
            return {
                "ok": True,
                "status": "cancelling",
                "message": "Will stop remaining copies after the current sheet finishes.",
            }
        if j["status"] == "running":
            raise HTTPException(
                status_code=409,
                detail="This sheet is already streaming to the printer. Cancel it on the printer screen if needed.",
            )
        return {"ok": True, "status": j["status"]}


@app.post("/api/printer/print")
def print_on_lan_printer(req: JobRequest):
    settings = _load_saved_settings()
    ip = (req.printer_ip or str(settings["printer_ip"])).strip()
    if not ip:
        raise HTTPException(status_code=400, detail="No printer IP configured. Open Step 5 and click Scan LAN or enter your printer IP.")
    port = req.printer_port or int(settings["printer_port"])
    sheet, split, label, cal, layout = _specs_from_req(req)
    rec, recall_meta = _record_and_format_recall(req, sheet, label, layout, action="print")
    pdf_bytes = generate_print_pdf(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=_merged_artworks(req),
        show_cut_lines=req.show_cut_lines,
        draw_trim_ticks=split.trim_ticks,
        recall_code=rec["display_code"] if req.print_recall_code else None,
        recall_meta=recall_meta,
    )
    active = sum(1 for s in layout.slots if s.enabled)
    qual_lbl = "High" if int(req.printer_quality) >= 5 else "Normal"
    copies_lbl = f" ×{req.printer_copies}" if int(req.printer_copies) > 1 else ""
    summary = f'{active} labels · {sheet.sheet_w:g}"×{sheet.sheet_h:g}" · {qual_lbl}{copies_lbl} · CUT: {rec["display_code"]}'
    return _start_background_print(
        ip=ip,
        port=port,
        pdf_bytes=pdf_bytes,
        sheet_w_in=sheet.sheet_w,
        sheet_h_in=sheet.sheet_h,
        job_name=req.job_name or "Romeo Sheet",
        media_source=req.printer_media_source,
        media_type=req.printer_media_type,
        print_quality=req.printer_quality,
        copies=req.printer_copies,
        summary=summary,
        recall_code=rec["code"],
        recall_display_code=rec["display_code"],
    )


# --- Printed Sheet Recall Records (type printed code -> exact cut setup) ---


def _artworks_for_config(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    ids: List[str] = []
    def _add(aid: Any) -> None:
        if isinstance(aid, str) and aid and aid not in ids:
            ids.append(aid)
    _add(cfg.get("default_art_id"))
    for v in (cfg.get("slot_art_map") or {}).values():
        _add(v)
    for v in (cfg.get("distribute_art_ids") or []):
        _add(v)
    out: List[Dict[str, Any]] = []
    for aid in ids:
        art = ARTWORKS.get(aid)
        if art is not None:
            out.append(_artwork_public(art))
    return out


@app.get("/api/print-records")
def list_print_records(q: Optional[str] = None, limit: int = 60):
    items = LIBRARY.list_print_records(q=q, limit=limit)
    return {"records": items, "count": len(items)}


@app.get("/api/print-records/{code}")
def get_print_record(code: str):
    try:
        rec = LIBRARY.get_print_record(code)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not rec:
        raise HTTPException(status_code=404, detail=f"No printed setup found for code '{code}'.")
    rec["artworks"] = _artworks_for_config(rec.get("config") or {})
    return rec


@app.post("/api/print-records/{code}/cut")
def cut_print_record(code: str, ip: Optional[str] = None, port: Optional[int] = None):
    try:
        rec = LIBRARY.get_print_record(code)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if not rec:
        raise HTTPException(status_code=404, detail=f"No printed setup found for code '{code}'.")
    settings = _load_saved_settings()
    req = JobRequest(**rec["config"])
    req.romeo_ip = ip or str(settings["romeo_ip"])
    req.romeo_port = port or int(settings["romeo_port"])
    res = cut_on_romeo(req)
    res["recall_code"] = rec["code"]
    res["recall_display_code"] = rec["display_code"]
    return res


@app.delete("/api/print-records/{code}")
def delete_print_record(code: str):
    if not LIBRARY.delete_print_record(code):
        raise HTTPException(status_code=404, detail="Print record not found.")
    return {"ok": True}


# --- Calibration & Romeo Direct Wi-Fi ---

@app.post("/api/calibration/pdf")
def export_calibration_pdf(req: JobRequest):
    sheet, _, _, cal, _ = _specs_from_req(req)
    pdf_bytes, _ = generate_calibration_pair(sheet, cal)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="romeo_calibration_PRINT.pdf"'},
    )


@app.post("/api/calibration/plt")
def export_calibration_plt(req: JobRequest):
    sheet, _, _, cal, _ = _specs_from_req(req)
    _, plt_text = generate_calibration_pair(sheet, cal)
    return Response(
        content=plt_text.encode("ascii"),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="romeo_calibration_CUT.plt"'},
    )


@app.post("/api/calibration/cut")
def send_calibration_cut(req: JobRequest):
    settings = _load_saved_settings()
    ip = req.romeo_ip or str(settings["romeo_ip"])
    port = req.romeo_port or int(settings["romeo_port"])
    sheet, _, _, cal, _ = _specs_from_req(req)
    _, plt_text = generate_calibration_pair(sheet, cal)
    try:
        return send_plt_to_romeo(ip, port, plt_text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to send to Romeo ({ip}:{port}): {exc}")


@app.get("/api/romeo/status")
def romeo_status(ip: Optional[str] = None, port: Optional[int] = None):
    settings = _load_saved_settings()
    target_ip = (ip if ip is not None else str(settings["romeo_ip"])).strip()
    target_port = port or int(settings["romeo_port"])
    if not target_ip:
        return {"online": False, "unconfigured": True}
    try:
        return probe_romeo(target_ip, target_port)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"online": False, "error": str(exc)})


@app.post("/api/romeo/cut")
def cut_on_romeo(req: JobRequest):
    settings = _load_saved_settings()
    ip = (req.romeo_ip or str(settings["romeo_ip"])).strip()
    if not ip:
        raise HTTPException(status_code=400, detail="No Siser cutter IP configured. Open Step 5 and click Scan LAN or enter your cutter IP.")
    port = req.romeo_port or int(settings["romeo_port"])
    sheet, _, label, cal, layout = _specs_from_req(req)
    if not any(s.enabled for s in layout.slots):
        raise HTTPException(status_code=400, detail="No active labels to cut.")
    plt_text = generate_plt(layout=layout, label=label, cal=cal)
    try:
        res = send_plt_to_romeo(ip, port, plt_text)
        res["tb26"] = f"TB26,{int(round(layout.mark_h * HPGL_PER_IN * cal.scale_y))},{int(round(layout.mark_w * HPGL_PER_IN * cal.scale_x))}"
        res["active_labels"] = sum(1 for s in layout.slots if s.enabled)
        return res
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to send to Romeo ({ip}:{port}): {exc}")


@app.post("/api/romeo/send-raw-plt")
async def send_raw_plt(
    file: UploadFile = File(...),
    ip: Optional[str] = Form(None),
    port: Optional[int] = Form(None),
    delta_w_in: float = Form(0.0),
    delta_h_in: float = Form(0.0),
    download_only: bool = Form(False),
):
    raw = await file.read()
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="PLT file must be ASCII HPGL text.")

    m = re.search(r"TB26,(\d+),(\d+);", text)
    if m and (abs(delta_w_in) > 1e-6 or abs(delta_h_in) > 1e-6):
        old_h, old_w = int(m.group(1)), int(m.group(2))
        new_h = max(100, int(round(old_h + delta_h_in * HPGL_PER_IN)))
        new_w = max(100, int(round(old_w + delta_w_in * HPGL_PER_IN)))
        sh, sw = new_h / old_h, new_w / old_w
        lines = text.split("\r\n") if "\r\n" in text else text.splitlines()
        sep = "\r\n" if "\r\n" in text else "\n"
        lines[0] = lines[0].replace(f"TB26,{old_h},{old_w};", f"TB26,{new_h},{new_w};", 1)
        if len(lines) >= 2:
            tick = "TID:2;U20,0 D21,1 D20,0 D-9,0 "
            if lines[1].startswith(tick):
                head, body = tick, lines[1][len(tick):]
            else:
                head, body = "", lines[1]
            body = re.sub(
                r"([UD])(-?\d+),(-?\d+)",
                lambda mm: f"{mm.group(1)}{int(round(int(mm.group(2))*sh))},{int(round(int(mm.group(3))*sw))}",
                body,
            )
            lines[1] = head + body
        text = sep.join(lines)

    if download_only:
        fname = _safe_filename(Path(file.filename or "adjusted").stem + "_adjusted", "plt")
        return Response(
            content=text.encode("ascii"),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    settings = _load_saved_settings()
    target_ip = ip or str(settings["romeo_ip"])
    target_port = port or int(settings["romeo_port"])
    try:
        return send_plt_to_romeo(target_ip, target_port, text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to send to Romeo ({target_ip}:{target_port}): {exc}")


# --- Official MCP SDK v2 Streamable HTTP App mounted at /mcp ---
# Mounted last so explicit FastAPI routes (/, /static, /api/*, /docs) take priority,
# while POST/GET/DELETE /mcp hit the SDK app directly with zero 307 trailing-slash redirect.
app.mount("/", _MCP_HTTP_APP)
