"""FastAPI application for Siser Romeo Print & Cut Studio."""

from __future__ import annotations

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
from pathlib import Path
from typing import Any, Dict, List, Optional

import fitz  # PyMuPDF
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from app.discovery import discover_lan_devices
from app.geometry import (
    HPGL_PER_IN,
    CalibrationSpec,
    LabelSpec,
    SheetSpec,
    SplitSpec,
    compute_layout,
    generate_calibration_pair,
    generate_plt,
    generate_print_pdf,
)
from app.library import ProjectLibrary
from app.printer import (
    MEDIA_SOURCE_LABELS,
    MEDIA_TYPE_LABELS,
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

app = FastAPI(title="PXL Print & Cut", version=APP_VERSION)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

logger = logging.getLogger("pxl-print-cut")

ARTWORKS: Dict[str, Dict[str, object]] = {}
_PRINT_JOBS_LOCK = threading.Lock()
_PRINT_JOBS: Dict[str, Dict[str, Any]] = {}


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
        "scale_x": 1.0,
        "scale_y": 1.0,
        "offset_x_mm": 0.0,
        "offset_y_mm": 0.0,
        "overcut_mm": 0.5,
        "top_band": 1.5,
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
                meta["bytes"] = img_path.read_bytes()
                ARTWORKS[art_id] = meta
        except Exception:
            continue


_load_artworks_from_disk()


class JobRequest(BaseModel):
    job_name: str = "labels"
    # Sheet
    sheet_w: float = Field(13.0, gt=2.0, le=30.0)
    sheet_h: float = Field(19.0, gt=2.0, le=48.0)
    top_band: float = Field(1.5, ge=0.0, le=8.0)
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
    # Slots & artworks
    disabled_indices: List[int] = Field(default_factory=list)
    slot_art_map: Dict[str, str] = Field(default_factory=dict)
    default_art_id: Optional[str] = None
    art_transforms: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    show_cut_lines: bool = False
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
    label = LabelSpec(
        shape=req.shape,  # type: ignore[arg-type]
        width=req.width,
        height=req.height,
        corner_radius=req.corner_radius,
        bleed=req.bleed,
        gap=req.gap,
        pack_mode=req.pack_mode,  # type: ignore[arg-type]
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


@app.get("/api/artworks")
def list_artworks():
    return [
        {
            "id": a["id"],
            "name": a["name"],
            "width": a["width"],
            "height": a["height"],
            "url": f"/api/artworks/{a['id']}/image",
        }
        for a in ARTWORKS.values()
    ]


@app.post("/api/artworks")
async def upload_artwork(file: UploadFile = File(...)):
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty file.")
    filename = file.filename or "artwork.png"
    ext = Path(filename).suffix.lower()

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
    meta = {
        "id": art_id,
        "name": Path(filename).stem,
        "width": w,
        "height": h,
    }
    (ARTWORK_DIR / f"{art_id}.png").write_bytes(img_bytes)
    (ARTWORK_DIR / f"{art_id}.json").write_text(json.dumps(meta), encoding="utf-8")

    ARTWORKS[art_id] = {**meta, "bytes": img_bytes}
    return {**meta, "url": f"/api/artworks/{art_id}/image"}


@app.get("/api/artworks/{art_id}/image")
def get_artwork_image(art_id: str):
    art = ARTWORKS.get(art_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artwork not found.")
    return Response(content=art["bytes"], media_type="image/png")  # type: ignore[arg-type]


@app.delete("/api/artworks/{art_id}")
def delete_artwork(art_id: str):
    if art_id in LIBRARY.referenced_artwork_ids():
        raise HTTPException(
            status_code=409,
            detail="This artwork is used by a saved project in your Library. Delete or update that project first.",
        )
    if art_id in ARTWORKS:
        del ARTWORKS[art_id]
    for suffix in (".png", ".json"):
        p = ARTWORK_DIR / f"{art_id}{suffix}"
        if p.exists():
            p.unlink()
    return {"ok": True}


@app.post("/api/layout")
def preview_layout(req: JobRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    tb_h = int(round(layout.mark_h * HPGL_PER_IN * cal.scale_y))
    tb_w = int(round(layout.mark_w * HPGL_PER_IN * cal.scale_x))
    sr = layout.split
    return {
        "mode_used": layout.mode_used,
        "candidates": layout.candidates,
        "active_count": sum(1 for s in layout.slots if s.enabled),
        "total_count": len(layout.slots),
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


@app.post("/api/export/pdf")
def export_pdf(req: JobRequest):
    sheet, split, label, cal, layout = _specs_from_req(req)
    pdf_bytes = generate_print_pdf(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=_merged_artworks(req),
        show_cut_lines=req.show_cut_lines,
        draw_trim_ticks=split.trim_ticks,
    )
    fname = _safe_filename(f"{req.job_name}_PRINT", "pdf")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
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
) -> Dict[str, Any]:
    token = uuid.uuid4().hex[:12]
    started = time.monotonic()
    entry: Dict[str, Any] = {
        "job_token": token,
        "host": ip,
        "port": port,
        "status": "running",
        "stage": "preparing",
        "progress": 2,
        "message": f"Starting print job to {ip}…",
        "bytes_sent": 0,
        "total_bytes": 0,
        "started_at": started,
        "elapsed_s": 0.0,
        "result": None,
        "error": None,
    }
    with _PRINT_JOBS_LOCK:
        # Keep memory bounded: prune oldest finished jobs beyond 20
        finished = [k for k, v in _PRINT_JOBS.items() if v["status"] != "running"]
        for old_k in finished[:-20]:
            _PRINT_JOBS.pop(old_k, None)
        _PRINT_JOBS[token] = entry

    def _on_progress(stage: str, pct: int, msg: str, sent: int, total: int) -> None:
        with _PRINT_JOBS_LOCK:
            j = _PRINT_JOBS.get(token)
            if j is not None:
                j["stage"] = stage
                j["progress"] = pct
                j["message"] = msg
                j["bytes_sent"] = sent
                j["total_bytes"] = total
                j["elapsed_s"] = round(time.monotonic() - started, 1)

    def _worker() -> None:
        try:
            res = print_pdf_to_ipp(
                host=ip,
                port=port,
                pdf_bytes=pdf_bytes,
                sheet_w_in=sheet_w_in,
                sheet_h_in=sheet_h_in,
                job_name=job_name,
                media_source=media_source,
                media_type=media_type,
                print_quality=print_quality,
                copies=copies,
                progress_cb=_on_progress,
            )
            with _PRINT_JOBS_LOCK:
                j = _PRINT_JOBS.get(token)
                if j is not None:
                    j["status"] = "done"
                    j["stage"] = "done"
                    j["progress"] = 100
                    j["elapsed_s"] = res.get("elapsed_s", round(time.monotonic() - started, 1))
                    j["result"] = res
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

    threading.Thread(target=_worker, name=f"ipp-print-{token}", daemon=True).start()
    return {
        "ok": True,
        "async": True,
        "job_token": token,
        "host": ip,
        "port": port,
    }


@app.get("/api/printer/job/{token}")
def get_printer_job(token: str):
    with _PRINT_JOBS_LOCK:
        j = _PRINT_JOBS.get(token)
        if j is None:
            raise HTTPException(status_code=404, detail="Print job not found.")
        snap = dict(j)
    if snap["status"] == "running":
        snap["elapsed_s"] = round(time.monotonic() - snap["started_at"], 1)
    snap.pop("started_at", None)
    return snap


@app.post("/api/printer/print")
def print_on_lan_printer(req: JobRequest):
    settings = _load_saved_settings()
    ip = (req.printer_ip or str(settings["printer_ip"])).strip()
    if not ip:
        raise HTTPException(status_code=400, detail="No printer IP configured. Open Step 5 and click Scan LAN or enter your printer IP.")
    port = req.printer_port or int(settings["printer_port"])
    sheet, split, label, cal, layout = _specs_from_req(req)
    pdf_bytes = generate_print_pdf(
        sheet=sheet,
        label=label,
        layout=layout,
        artworks=_merged_artworks(req),
        show_cut_lines=req.show_cut_lines,
        draw_trim_ticks=split.trim_ticks,
    )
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
    )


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
