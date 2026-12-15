"""Model Context Protocol (MCP) server for PXL Print & Cut.

Supports two transports with identical full-parity tools & resources:
1. Built-in Streamable HTTP endpoint mounted in FastAPI at `/mcp`
2. Local stdio server (`python -m app.mcp_server` or `pxl-mcp`), targeting either:
   - a remote PXL Print & Cut server via `--url https://romeo.home.gab89.net` (or `PXL_URL`), OR
   - the local in-process FastAPI backend when no URL is specified.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.version import APP_VERSION

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "pxl-print-cut", "version": APP_VERSION}

# Complete JobRequest JSON Schema shared across layout, preview, export, print, cut, and save_project.
JOB_CONFIG_PROPERTIES: Dict[str, Any] = {
    "job_name": {"type": "string", "description": "Job / file name (default 'labels')."},
    "sheet_w": {"type": "number", "description": "Sheet width in inches (e.g. 13, 11). Default 13."},
    "sheet_h": {"type": "number", "description": "Sheet height in inches (e.g. 19, 17, 8.5). Default 19."},
    "top_band": {
        "type": "number",
        "description": "Top non-print matless roller grip band in inches (default 1.5). Keeps sheet under rear pinch rollers.",
    },
    "margin_left": {"type": "number", "description": "Left printable margin in inches (default 0.15; keep >=0.12 for ET-8550)."},
    "margin_right": {"type": "number", "description": "Right printable margin in inches (default 0.15)."},
    "margin_bottom": {"type": "number", "description": "Bottom printable margin in inches (default 0.15)."},
    "mark_buffer_mm": {"type": "number", "description": "Clearance between L-marks and labels in mm (default 0.5)."},
    "mark_length_mm": {"type": "number", "description": "Registration L-mark arm length in mm (default 7.0)."},
    "mark_stroke_mm": {"type": "number", "description": "Registration L-mark stroke thickness in mm (default 1.0)."},
    "show_corner_arrow": {"type": "boolean", "description": "Draw Corner 1 orientation arrow at bottom-left mark (default true)."},
    "split_mode": {
        "type": "string",
        "enum": ["none", "manual", "box"],
        "description": "Shipping sheet split mode: 'none' (full sheet), 'manual' (split_rows x split_cols), or 'box' (auto-fit target box_w x box_h).",
    },
    "split_rows": {"type": "integer", "description": "Manual split horizontal pieces (1-6, default 1)."},
    "split_cols": {"type": "integer", "description": "Manual split vertical pieces (1-6, default 1)."},
    "gutter_in": {"type": "number", "description": "Paper-trimmer gutter between split panels in inches (default 0.25)."},
    "box_w": {"type": "number", "description": "Target shipping box width in inches when split_mode='box' (default 14)."},
    "box_h": {"type": "number", "description": "Target shipping box height in inches when split_mode='box' (default 10)."},
    "box_clearance": {"type": "number", "description": "Target box clearance allowance in inches (default 0.25)."},
    "trim_ticks": {"type": "boolean", "description": "Print faint edge trimmer ticks along split cut lines (default true)."},
    "shape": {
        "type": "string",
        "enum": ["circle", "oval", "rect", "rounded_rect"],
        "description": "Cut contour shape (default 'circle').",
    },
    "width": {"type": "number", "description": "Label width (or diameter for circle) in inches (default 3.1)."},
    "height": {"type": "number", "description": "Label height in inches (ignored for circle, default 3.1)."},
    "corner_radius": {"type": "number", "description": "Corner radius in inches for rounded_rect (default 0.25)."},
    "bleed": {"type": "number", "description": "Artwork bleed outside cut line in inches (default 0.0)."},
    "gap": {"type": "number", "description": "Minimum gap between adjacent cut lines in inches (default 0.06)."},
    "pack_mode": {
        "type": "string",
        "enum": ["auto", "grid", "grid_rot", "hex_h", "hex_v"],
        "description": "Packing strategy: 'auto' (max yield), 'grid', 'grid_rot' (90 deg), 'hex_h' (hex rows), 'hex_v' (hex cols).",
    },
    "disabled_indices": {
        "type": "array",
        "items": {"type": "integer"},
        "description": "Zero-based slot indices to skip (neither printed nor cut).",
    },
    "slot_art_map": {
        "type": "object",
        "additionalProperties": {"type": "string"},
        "description": "Map of string slot index (e.g. '0', '1') -> artwork ID for mixing multiple designs on one sheet.",
    },
    "default_art_id": {"type": "string", "description": "Default artwork ID for all slots not overridden in slot_art_map."},
    "art_transforms": {
        "type": "object",
        "description": "Per-artwork framing map: { art_id: { fit: 'cover'|'contain', zoom: 1.0 (0.7..2.5), rotation: 0|90|180|270, pan_x: -1..1, pan_y: -1..1 } }.",
        "additionalProperties": {
            "type": "object",
            "properties": {
                "fit": {"type": "string", "enum": ["cover", "contain"]},
                "zoom": {"type": "number"},
                "rotation": {"type": "integer", "enum": [0, 90, 180, 270]},
                "pan_x": {"type": "number"},
                "pan_y": {"type": "number"},
            },
        },
    },
    "show_cut_lines": {"type": "boolean", "description": "Draw cyan cut lines on printed PDF (proofing only, default false)."},
    "scale_x": {"type": "number", "description": "Cutter X calibration scale factor (default 1.0)."},
    "scale_y": {"type": "number", "description": "Cutter Y calibration scale factor (default 1.0)."},
    "offset_x_mm": {"type": "number", "description": "Cutter X calibration nudge in mm (default 0.0)."},
    "offset_y_mm": {"type": "number", "description": "Cutter Y calibration nudge in mm (default 0.0)."},
    "overcut_mm": {"type": "number", "description": "Blade loop overcut in mm for clean weeding (default 0.5)."},
    "romeo_ip": {"type": "string", "description": "Override Siser cutter LAN IP."},
    "romeo_port": {"type": "integer", "description": "Override Siser cutter TCP port (default 8080)."},
    "printer_ip": {"type": "string", "description": "Override IPP printer LAN IP."},
    "printer_port": {"type": "integer", "description": "Override IPP printer port (default 631)."},
    "printer_media_source": {
        "type": "string",
        "enum": ["rear", "auto", "main", "photo", "manual"],
        "description": "Paper tray (default 'rear').",
    },
    "printer_media_type": {
        "type": "string",
        "enum": [
            "photographic-glossy",
            "photographic-matte",
            "photographic-semi-gloss",
            "photographic-high-gloss",
            "com.epson-luster",
            "stationery-coated",
            "stationery",
        ],
        "description": "Paper/media type (default 'photographic-glossy').",
    },
    "printer_quality": {
        "type": "integer",
        "enum": [4, 5],
        "description": "IPP print quality: 4=Normal (fast, 360 DPI), 5=High Quality.",
    },
    "printer_copies": {"type": "integer", "description": "Number of copies to print (1-50, default 1)."},
}

JOB_CONFIG_KEYS = set(JOB_CONFIG_PROPERTIES.keys())


def _extract_job_config(args: Dict[str, Any]) -> Dict[str, Any]:
    """Allow passing job fields either nested under `config` or directly at top level."""
    cfg: Dict[str, Any] = {}
    if isinstance(args.get("config"), dict):
        for k, v in args["config"].items():
            if k in JOB_CONFIG_KEYS and v is not None:
                cfg[k] = v
    for k in JOB_CONFIG_KEYS:
        if k in args and args[k] is not None:
            cfg[k] = args[k]
    return cfg


def get_tool_definitions() -> List[Dict[str, Any]]:
    return [
        {
            "name": "get_studio_status",
            "description": (
                "Get complete current status of PXL Print & Cut: server version, saved defaults/settings, "
                "LAN printer status + supported media types/trays, Siser Romeo/Juliet status, active print queue, "
                "and uploaded artworks."
            ),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "discover_devices",
            "description": "Scan the local network (mDNS + LAN subnet) for IPP/AirPrint printers and Siser Romeo/Juliet cutters.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subnet": {"type": "string", "description": "Optional CIDR or IP hint (e.g. '192.168.8.0/24')."},
                    "printer_ip": {"type": "string", "description": "Optional printer IP hint to probe."},
                    "romeo_ip": {"type": "string", "description": "Optional cutter IP hint to probe."},
                },
            },
        },
        {
            "name": "get_settings",
            "description": "Read persistent server default settings (printer/cutter IPs, default tray/media/quality, artwork_dpi, margins, top_band, calibration).",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "update_settings",
            "description": "Update persistent server defaults (any subset of settings keys returned by get_settings).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "settings": {
                        "type": "object",
                        "description": "Key-value settings to save (e.g. printer_ip, romeo_ip, artwork_dpi, auto_size_dpi, top_band, margin_left/right/bottom, scale_x/y, offset_x_mm/y_mm, overcut_mm).",
                    }
                },
                "required": ["settings"],
            },
        },
        {
            "name": "list_artworks",
            "description": "List all uploaded artworks with their IDs, filenames, pixel dimensions, and auto-detected shapes (circle, rounded_rect, rect).",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "upload_artwork",
            "description": (
                "Upload a PNG, JPG, WebP, PDF, or PDF-compatible .AI artwork file. "
                "Provide either `file_path` (local path when using local/stdio MCP) OR `content_base64` + `filename`."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": "Local filesystem path to the image/PDF/.AI file."},
                    "content_base64": {"type": "string", "description": "Base64-encoded file bytes (for remote HTTP MCP calls)."},
                    "filename": {"type": "string", "description": "Filename with extension (e.g. 'label.png'). Required when using content_base64."},
                },
            },
        },
        {
            "name": "delete_artwork",
            "description": "Delete an uploaded artwork by ID (fails with 409 if referenced by a saved Library project).",
            "inputSchema": {
                "type": "object",
                "properties": {"art_id": {"type": "string", "description": "Artwork ID to delete."}},
                "required": ["art_id"],
            },
        },
        {
            "name": "auto_size_artwork",
            "description": (
                "Compute exact physical inches (pixels / DPI, default 300 DPI), compatible shape, and maximized sheet packing "
                "for an uploaded artwork. Automatically scales down only if the artwork exceeds the sheet's usable area."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "art_id": {"type": "string", "description": "Uploaded artwork ID."},
                    "dpi": {"type": "number", "description": "Target print DPI (default 300)."},
                    "shape": {
                        "type": "string",
                        "enum": ["circle", "oval", "rect", "rounded_rect"],
                        "description": "Optional shape override instead of auto-detected shape.",
                    },
                    "sheet_w": {"type": "number", "description": "Sheet width in inches (default 13)."},
                    "sheet_h": {"type": "number", "description": "Sheet height in inches (default 19)."},
                    "top_band": {"type": "number", "description": "Matless top roller band in inches (default 1.5)."},
                    "margin_left": {"type": "number"},
                    "margin_right": {"type": "number"},
                    "margin_bottom": {"type": "number"},
                    "mark_buffer_mm": {"type": "number"},
                    "bleed": {"type": "number"},
                    "gap": {"type": "number"},
                    "split_mode": {"type": "string", "enum": ["none", "manual", "box"]},
                    "split_rows": {"type": "integer"},
                    "split_cols": {"type": "integer"},
                    "gutter_in": {"type": "number"},
                    "box_w": {"type": "number"},
                    "box_h": {"type": "number"},
                    "box_clearance": {"type": "number"},
                },
                "required": ["art_id"],
            },
        },
        {
            "name": "plan_layout",
            "description": (
                "Compute exact sheet layout, packing yield candidates, registration mark coordinates (TB26), "
                "shipping split pieces, and every slot position for any full sheet/label configuration."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "config": {
                        "type": "object",
                        "description": "Optional nested JobRequest config object (fields may also be passed directly at top level).",
                        "properties": JOB_CONFIG_PROPERTIES,
                    },
                    **JOB_CONFIG_PROPERTIES,
                },
            },
        },
        {
            "name": "preview_sheet",
            "description": (
                "Render a visual PNG preview of the exact sheet (matching what will print, plus optional matless roller band, "
                "split trim lines, cyan cut outlines, and #slot numbers) so you can visually inspect framing, margins, and layout "
                "before printing or cutting."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "config": {"type": "object", "properties": JOB_CONFIG_PROPERTIES},
                    "dpi": {"type": "integer", "description": "Preview raster DPI (36-200, default 96)."},
                    "show_overlays": {"type": "boolean", "description": "Show amber roller band, rose split trim lines, and skipped slot markers (default true)."},
                    "show_slot_numbers": {"type": "boolean", "description": "Overlay #0, #1... slot indices for easy slot_art_map / disabled_indices targeting (default true)."},
                    "output_path": {"type": "string", "description": "Optional local path to also save the preview PNG (local/stdio mode)."},
                    **JOB_CONFIG_PROPERTIES,
                },
            },
        },
        {
            "name": "export_sheet_files",
            "description": (
                "Generate exact 1:1 PRINT.pdf and/or Siser HPGL CUT.plt for a sheet design. "
                "Saves to `output_dir` if provided (local/stdio mode) or returns base64 + metadata."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "config": {"type": "object", "properties": JOB_CONFIG_PROPERTIES},
                    "include_pdf": {"type": "boolean", "description": "Generate PRINT.pdf (default true)."},
                    "include_plt": {"type": "boolean", "description": "Generate CUT.plt (default true)."},
                    "output_dir": {"type": "string", "description": "Optional local directory to write files to (local/stdio mode)."},
                    "return_base64": {"type": "boolean", "description": "Include base64 payloads in response (default true if output_dir omitted)."},
                    **JOB_CONFIG_PROPERTIES,
                },
            },
        },
        {
            "name": "print_sheet",
            "description": (
                "Queue a direct 1:1 LAN print job (exact 360 DPI PWG Raster or PDF, zero scaling, 3 mm bordered margins) "
                "onto the printer's FIFO print queue. Accepts either a full sheet configuration OR a saved `project_id`. "
                "Physical action: uses paper and ink."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Optional saved Library project ID to print instead of inline config."},
                    "config": {"type": "object", "properties": JOB_CONFIG_PROPERTIES},
                    "wait": {"type": "boolean", "description": "If true, wait until streaming finishes (or fails) before returning. Default false (returns job_token & queue_position immediately)."},
                    "wait_timeout_s": {"type": "number", "description": "Max seconds to wait when wait=true (default 300)."},
                    **JOB_CONFIG_PROPERTIES,
                },
            },
        },
        {
            "name": "get_print_queue",
            "description": "Inspect the live FIFO print queue (currently printing job with %/MB progress, queued jobs with positions, and recent completed/failed jobs).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_token": {"type": "string", "description": "Optional specific job_token to fetch instead of the full queue."},
                },
            },
        },
        {
            "name": "cancel_print_job",
            "description": "Cancel a queued or pre-stream print job by `job_token`.",
            "inputSchema": {
                "type": "object",
                "properties": {"job_token": {"type": "string", "description": "Job token from print_sheet or get_print_queue."}},
                "required": ["job_token"],
            },
        },
        {
            "name": "cut_sheet",
            "description": (
                "Stream exact HPGL cut contours (TB26 registration scan + overcut) over Wi-Fi straight to the Siser Romeo/Juliet cutter. "
                "Accepts either a full sheet configuration OR a saved `project_id`. "
                "Physical action: immediately starts the cutter's camera scan and blade cut."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Optional saved Library project ID to cut instead of inline config."},
                    "config": {"type": "object", "properties": JOB_CONFIG_PROPERTIES},
                    **JOB_CONFIG_PROPERTIES,
                },
            },
        },
        {
            "name": "list_projects",
            "description": "List saved projects in the SQLite Project Library, optionally filtered by folder, tag, or search query.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "folder": {"type": "string"},
                    "tag": {"type": "string"},
                    "q": {"type": "string", "description": "Substring search across project name, folder, tags, notes, and summary."},
                },
            },
        },
        {
            "name": "get_project",
            "description": "Fetch full saved configuration for a project by `project_id`.",
            "inputSchema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": ["project_id"],
            },
        },
        {
            "name": "save_project",
            "description": "Save a new project (or update an existing `project_id`) in the Project Library with folder, tags, notes, and full sheet config.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string", "description": "Existing project ID to overwrite/update (omit to create new)."},
                    "name": {"type": "string", "description": "Project display name."},
                    "folder": {"type": "string", "description": "Folder name (default 'General')."},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "List of tags."},
                    "notes": {"type": "string", "description": "Optional production notes (paper, blade force/speed, etc.)."},
                    "config": {"type": "object", "properties": JOB_CONFIG_PROPERTIES},
                    **JOB_CONFIG_PROPERTIES,
                },
                "required": ["name"],
            },
        },
        {
            "name": "delete_project",
            "description": "Delete a saved project from the Library by `project_id`.",
            "inputSchema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}},
                "required": ["project_id"],
            },
        },
    ]


def get_resource_definitions() -> List[Dict[str, Any]]:
    return [
        {"uri": "pxl://status", "name": "Studio Status", "description": "Live status of printer, Siser cutter, queue, and settings.", "mimeType": "application/json"},
        {"uri": "pxl://settings", "name": "Studio Settings", "description": "Saved default device IPs, DPI, margins, and calibration.", "mimeType": "application/json"},
        {"uri": "pxl://artworks", "name": "Uploaded Artworks", "description": "Catalog of uploaded artworks with IDs, dimensions, and shapes.", "mimeType": "application/json"},
        {"uri": "pxl://projects", "name": "Project Library", "description": "All saved label projects with folders, tags, and summaries.", "mimeType": "application/json"},
        {"uri": "pxl://queue", "name": "Print Queue", "description": "Live FIFO print queue status.", "mimeType": "application/json"},
    ]


class _RemoteBackend:
    """Forwards MCP tool/resource calls over HTTP(S) to a running PXL Print & Cut server."""

    def __init__(self, base_url: str, insecure: bool = False):
        self.base_url = base_url.rstrip("/")
        self.ssl_ctx = ssl._create_unverified_context() if insecure else None

    def _request(
        self,
        method: str,
        path: str,
        json_body: Optional[Dict[str, Any]] = None,
        timeout: float = 60.0,
    ) -> Tuple[int, Dict[str, str], bytes]:
        url = f"{self.base_url}{path}"
        headers: Dict[str, str] = {}
        data: Optional[bytes] = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ssl_ctx, timeout=timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return resp.status, hdrs, resp.read()
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(err_body).get("detail", err_body)
            except Exception:
                detail = err_body
            raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc

    def json_req(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 60.0) -> Any:
        _, _, raw = self._request(method, path, body, timeout=timeout)
        return json.loads(raw.decode("utf-8"))

    def bytes_req(self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 120.0) -> Tuple[Dict[str, str], bytes]:
        _, hdrs, raw = self._request(method, path, body, timeout=timeout)
        return hdrs, raw


class MCPDispatcher:
    """Protocol-agnostic MCP JSON-RPC 2.0 dispatcher usable from FastAPI or stdio."""

    def __init__(self, remote_url: Optional[str] = None, allow_local_fs: bool = False, insecure: bool = False):
        self.remote = _RemoteBackend(remote_url, insecure=insecure) if remote_url else None
        self.allow_local_fs = allow_local_fs

    # --- Backend helpers (direct Python vs remote HTTP) ---

    def _direct(self):
        import app.main as main_mod  # local import avoids circular import on startup
        return main_mod

    def _get_settings(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/settings")
        return dict(self._direct().get_settings())

    def _update_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/settings", settings)
        return dict(self._direct().update_settings(settings))

    def _list_artworks(self) -> List[Dict[str, Any]]:
        if self.remote:
            return self.remote.json_req("GET", "/api/artworks")
        return self._direct().list_artworks()

    def _upload_artwork(self, filename: str, content_b64: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req(
                "POST",
                "/api/artworks/base64",
                {"filename": filename, "content_base64": content_b64},
            )
        m = self._direct()
        return m.upload_artwork_base64(m.Base64ArtworkRequest(filename=filename, content_base64=content_b64))

    def _delete_artwork(self, art_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/artworks/{urllib.parse.quote(art_id)}")
        return self._direct().delete_artwork(art_id)

    def _discover(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/discover", payload, timeout=30.0)
        return self._direct().discover_devices(payload)

    def _printer_status(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/printer/status")
        res = self._direct().printer_status()
        if hasattr(res, "body"):
            return json.loads(res.body.decode("utf-8"))
        return res

    def _romeo_status(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/romeo/status")
        res = self._direct().romeo_status()
        if hasattr(res, "body"):
            return json.loads(res.body.decode("utf-8"))
        return res

    def _get_queue(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/printer/queue")
        return self._direct().get_printer_queue()

    def _get_job(self, token: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", f"/api/printer/job/{urllib.parse.quote(token)}")
        return self._direct().get_printer_job(token)

    def _cancel_job(self, token: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/printer/job/{urllib.parse.quote(token)}")
        return self._direct().cancel_printer_job(token)

    def _auto_size(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/layout/auto-size", payload)
        m = self._direct()
        return m.auto_size_layout(m.AutoSizeRequest(**payload))

    def _plan_layout(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/layout", cfg)
        m = self._direct()
        return m.preview_layout(m.JobRequest(**cfg))

    def _preview_png(self, payload: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/preview/png", payload)
            return raw
        m = self._direct()
        resp = m.export_preview_png(m.PreviewRequest(**payload))
        return bytes(resp.body)

    def _export_pdf(self, cfg: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/export/pdf", cfg)
            return raw
        m = self._direct()
        return bytes(m.export_pdf(m.JobRequest(**cfg)).body)

    def _export_plt(self, cfg: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/export/plt", cfg)
            return raw
        m = self._direct()
        return bytes(m.export_plt(m.JobRequest(**cfg)).body)

    def _print_sheet(self, cfg: Dict[str, Any], project_id: Optional[str] = None) -> Dict[str, Any]:
        if project_id:
            qs = {}
            if cfg.get("printer_ip"):
                qs["ip"] = str(cfg["printer_ip"])
            if cfg.get("printer_port"):
                qs["port"] = str(cfg["printer_port"])
            if cfg.get("printer_media_source"):
                qs["media_source"] = str(cfg["printer_media_source"])
            if cfg.get("printer_media_type"):
                qs["media_type"] = str(cfg["printer_media_type"])
            if cfg.get("printer_quality") is not None:
                qs["quality"] = str(cfg["printer_quality"])
            if cfg.get("printer_copies") is not None:
                qs["copies"] = str(cfg["printer_copies"])
            if self.remote:
                qstr = ("?" + urllib.parse.urlencode(qs)) if qs else ""
                return self.remote.json_req("POST", f"/api/projects/{urllib.parse.quote(project_id)}/print{qstr}")
            m = self._direct()
            return m.print_saved_project(
                project_id=project_id,
                ip=cfg.get("printer_ip"),
                port=cfg.get("printer_port"),
                media_source=cfg.get("printer_media_source"),
                media_type=cfg.get("printer_media_type"),
                quality=cfg.get("printer_quality"),
                copies=int(cfg.get("printer_copies") or 1),
            )
        if self.remote:
            return self.remote.json_req("POST", "/api/printer/print", cfg)
        m = self._direct()
        return m.print_on_lan_printer(m.JobRequest(**cfg))

    def _cut_sheet(self, cfg: Dict[str, Any], project_id: Optional[str] = None) -> Dict[str, Any]:
        if project_id:
            qs = {}
            if cfg.get("romeo_ip"):
                qs["ip"] = str(cfg["romeo_ip"])
            if cfg.get("romeo_port"):
                qs["port"] = str(cfg["romeo_port"])
            if self.remote:
                qstr = ("?" + urllib.parse.urlencode(qs)) if qs else ""
                return self.remote.json_req("POST", f"/api/projects/{urllib.parse.quote(project_id)}/cut{qstr}")
            m = self._direct()
            return m.cut_saved_project(
                project_id=project_id,
                ip=cfg.get("romeo_ip"),
                port=cfg.get("romeo_port"),
            )
        if self.remote:
            return self.remote.json_req("POST", "/api/romeo/cut", cfg)
        m = self._direct()
        return m.cut_on_romeo(m.JobRequest(**cfg))

    def _list_projects(self, folder: Optional[str], tag: Optional[str], q: Optional[str]) -> Dict[str, Any]:
        if self.remote:
            params = {k: v for k, v in (("folder", folder), ("tag", tag), ("q", q)) if v}
            qstr = ("?" + urllib.parse.urlencode(params)) if params else ""
            return self.remote.json_req("GET", f"/api/projects{qstr}")
        return self._direct().list_projects(folder=folder, tag=tag, q=q)

    def _get_project(self, project_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", f"/api/projects/{urllib.parse.quote(project_id)}")
        return self._direct().get_project(project_id)

    def _save_project(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/projects", payload)
        m = self._direct()
        return m.save_project(m.SaveProjectRequest(**payload))

    def _delete_project(self, project_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/projects/{urllib.parse.quote(project_id)}")
        return self._direct().delete_project(project_id)

    def _studio_status(self) -> Dict[str, Any]:
        health = self.remote.json_req("GET", "/health") if self.remote else self._direct().health()
        return {
            "server": health,
            "settings": self._get_settings(),
            "printer": self._printer_status(),
            "cutter": self._romeo_status(),
            "queue": self._get_queue(),
            "artworks": self._list_artworks(),
        }

    # --- Tool execution ---

    def call_tool(self, name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        args = args or {}
        try:
            if name == "get_studio_status":
                return self._text_result(self._studio_status())

            if name == "discover_devices":
                return self._text_result(self._discover(args))

            if name == "get_settings":
                return self._text_result(self._get_settings())

            if name == "update_settings":
                settings = args.get("settings")
                if not isinstance(settings, dict):
                    raise ValueError("`settings` must be an object.")
                return self._text_result(self._update_settings(settings))

            if name == "list_artworks":
                arts = self._list_artworks()
                return self._text_result({"count": len(arts), "artworks": arts})

            if name == "upload_artwork":
                file_path = args.get("file_path")
                content_b64 = args.get("content_base64")
                filename = args.get("filename")
                if file_path:
                    if not self.allow_local_fs:
                        raise ValueError(
                            "Local file_path uploads are only available via stdio MCP or CLI. "
                            "Over remote HTTP /mcp, pass `content_base64` and `filename`."
                        )
                    p = Path(str(file_path)).expanduser().resolve()
                    if not p.is_file():
                        raise FileNotFoundError(f"File not found: {p}")
                    content_b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                    filename = filename or p.name
                if not content_b64 or not filename:
                    raise ValueError("Provide either `file_path` (stdio) or both `content_base64` and `filename`.")
                art = self._upload_artwork(str(filename), str(content_b64))
                w_in = round(art["width"] / 300.0, 3)
                h_in = round(art["height"] / 300.0, 3)
                art["size_at_300_dpi_in"] = {"width": w_in, "height": h_in}
                return self._text_result(art)

            if name == "delete_artwork":
                return self._text_result(self._delete_artwork(str(args["art_id"])))

            if name == "auto_size_artwork":
                return self._text_result(self._auto_size(args))

            if name == "plan_layout":
                cfg = _extract_job_config(args)
                return self._text_result(self._plan_layout(cfg))

            if name == "preview_sheet":
                cfg = _extract_job_config(args)
                layout = self._plan_layout(cfg)
                prev_payload = {
                    **cfg,
                    "dpi": int(args.get("dpi") or 96),
                    "show_overlays": bool(args.get("show_overlays", True)),
                    "show_slot_numbers": bool(args.get("show_slot_numbers", True)),
                    "show_cut_lines": bool(cfg.get("show_cut_lines", True)),
                }
                png_bytes = self._preview_png(prev_payload)
                saved_path = None
                if args.get("output_path"):
                    if not self.allow_local_fs:
                        raise ValueError("`output_path` is only available via local/stdio MCP.")
                    out_p = Path(str(args["output_path"])).expanduser().resolve()
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    out_p.write_bytes(png_bytes)
                    saved_path = str(out_p)
                summary = {
                    "active_count": layout["active_count"],
                    "total_count": layout["total_count"],
                    "mode_used": layout["mode_used"],
                    "candidates": layout["candidates"],
                    "marks": layout["marks"],
                    "split": {k: v for k, v in layout["split"].items() if k != "panels"},
                    "png_bytes": len(png_bytes),
                }
                if saved_path:
                    summary["saved_path"] = saved_path
                return {
                    "content": [
                        {"type": "image", "data": base64.b64encode(png_bytes).decode("ascii"), "mimeType": "image/png"},
                        {"type": "text", "text": json.dumps(summary, indent=2)},
                    ]
                }

            if name == "export_sheet_files":
                cfg = _extract_job_config(args)
                include_pdf = bool(args.get("include_pdf", True))
                include_plt = bool(args.get("include_plt", True))
                output_dir = args.get("output_dir")
                return_b64 = bool(args.get("return_base64", not bool(output_dir)))
                base_name = str(cfg.get("job_name") or "labels").strip() or "labels"
                out: Dict[str, Any] = {"ok": True, "files": {}}

                if output_dir:
                    if not self.allow_local_fs:
                        raise ValueError("`output_dir` is only available via local/stdio MCP.")
                    out_dir_p = Path(str(output_dir)).expanduser().resolve()
                    out_dir_p.mkdir(parents=True, exist_ok=True)
                else:
                    out_dir_p = None

                if include_pdf:
                    pdf_bytes = self._export_pdf(cfg)
                    info: Dict[str, Any] = {"bytes": len(pdf_bytes), "filename": f"{base_name}_PRINT.pdf"}
                    if out_dir_p is not None:
                        fp = out_dir_p / info["filename"]
                        fp.write_bytes(pdf_bytes)
                        info["path"] = str(fp)
                    if return_b64:
                        info["base64"] = base64.b64encode(pdf_bytes).decode("ascii")
                    out["files"]["pdf"] = info

                if include_plt:
                    plt_bytes = self._export_plt(cfg)
                    info = {"bytes": len(plt_bytes), "filename": f"{base_name}_CUT.plt"}
                    if out_dir_p is not None:
                        fp = out_dir_p / info["filename"]
                        fp.write_bytes(plt_bytes)
                        info["path"] = str(fp)
                    if return_b64:
                        info["base64"] = base64.b64encode(plt_bytes).decode("ascii")
                    out["files"]["plt"] = info

                return self._text_result(out)

            if name == "print_sheet":
                cfg = _extract_job_config(args)
                project_id = args.get("project_id")
                res = self._print_sheet(cfg, project_id=str(project_id) if project_id else None)
                if args.get("wait") and res.get("job_token"):
                    token = str(res["job_token"])
                    deadline = time.monotonic() + float(args.get("wait_timeout_s") or 300.0)
                    while time.monotonic() < deadline:
                        job = self._get_job(token)
                        if job.get("status") not in ("queued", "running"):
                            res["final_job"] = job
                            break
                        time.sleep(1.0)
                    else:
                        res["wait_timed_out"] = True
                        res["latest_job"] = self._get_job(token)
                return self._text_result(res)

            if name == "get_print_queue":
                if args.get("job_token"):
                    return self._text_result(self._get_job(str(args["job_token"])))
                return self._text_result(self._get_queue())

            if name == "cancel_print_job":
                return self._text_result(self._cancel_job(str(args["job_token"])))

            if name == "cut_sheet":
                cfg = _extract_job_config(args)
                project_id = args.get("project_id")
                return self._text_result(self._cut_sheet(cfg, project_id=str(project_id) if project_id else None))

            if name == "list_projects":
                return self._text_result(
                    self._list_projects(args.get("folder"), args.get("tag"), args.get("q"))
                )

            if name == "get_project":
                return self._text_result(self._get_project(str(args["project_id"])))

            if name == "save_project":
                cfg = _extract_job_config(args)
                payload = {
                    "id": args.get("project_id"),
                    "name": str(args["name"]),
                    "folder": str(args.get("folder") or "General"),
                    "tags": list(args.get("tags") or []),
                    "notes": str(args.get("notes") or ""),
                    "config": cfg,
                }
                return self._text_result(self._save_project(payload))

            if name == "delete_project":
                return self._text_result(self._delete_project(str(args["project_id"])))

            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            }
        except Exception as exc:
            detail = getattr(exc, "detail", None) or str(exc)
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Error: {detail}"}],
            }

    def read_resource(self, uri: str) -> Dict[str, Any]:
        if uri == "pxl://status":
            data = self._studio_status()
        elif uri == "pxl://settings":
            data = self._get_settings()
        elif uri == "pxl://artworks":
            data = self._list_artworks()
        elif uri == "pxl://projects":
            data = self._list_projects(None, None, None)
        elif uri == "pxl://queue":
            data = self._get_queue()
        else:
            raise ValueError(f"Unknown resource URI: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(data, indent=2),
                }
            ]
        }

    def _text_result(self, data: Any) -> Dict[str, Any]:
        return {"content": [{"type": "text", "text": json.dumps(data, indent=2)}]}

    # --- JSON-RPC 2.0 handler ---

    def handle_jsonrpc(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Process one JSON-RPC 2.0 message. Returns None for notifications."""
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}
        is_notification = "id" not in msg

        if method == "notifications/initialized" or method == "notifications/cancelled":
            return None

        try:
            if method == "initialize":
                req_ver = params.get("protocolVersion")
                proto = req_ver if req_ver in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
                result = {
                    "protocolVersion": proto,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": SERVER_INFO,
                    "instructions": (
                        "PXL Print & Cut controls a Siser Romeo/Juliet cutting plotter and LAN IPP printer. "
                        "Workflow: 1) list_artworks or upload_artwork, 2) auto_size_artwork (300 DPI default) or plan_layout "
                        "to configure paper, matless band, margins, shape, packing, shipping splits, slot mapping, and photo pan/zoom, "
                        "3) preview_sheet to visually verify the sheet PNG, 4) save_project / export_sheet_files / print_sheet / cut_sheet."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": get_tool_definitions()}
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") or {}
                result = self.call_tool(tname, targs)
            elif method == "resources/list":
                result = {"resources": get_resource_definitions()}
            elif method == "resources/read":
                result = self.read_resource(str(params.get("uri") or ""))
            else:
                if is_notification:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            if is_notification:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as exc:
            if is_notification:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": str(exc)},
            }


def run_stdio_server(remote_url: Optional[str] = None, insecure: bool = False) -> None:
    """Run MCP server over stdin/stdout (newline-delimited JSON-RPC 2.0)."""
    dispatcher = MCPDispatcher(remote_url=remote_url, allow_local_fs=True, insecure=insecure)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        if isinstance(msg, list):
            replies = [r for m in msg if (r := dispatcher.handle_jsonrpc(m)) is not None]
            if replies:
                sys.stdout.write(json.dumps(replies) + "\n")
                sys.stdout.flush()
        elif isinstance(msg, dict):
            reply = dispatcher.handle_jsonrpc(msg)
            if reply is not None:
                sys.stdout.write(json.dumps(reply) + "\n")
                sys.stdout.flush()


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="pxl-mcp",
        description="PXL Print & Cut MCP Server (stdio transport).",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("PXL_URL", "").strip() or None,
        help="Remote PXL Print & Cut URL (e.g. https://romeo.home.gab89.net). Omit to run against local data dir.",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Skip TLS certificate verification when connecting to --url.",
    )
    ns = parser.parse_args(argv)
    run_stdio_server(remote_url=ns.url, insecure=ns.insecure)


if __name__ == "__main__":
    main()
