"""Official Model Context Protocol (MCP) SDK v2 server for PXL Print & Cut.

Built on `mcp>=2.3.0` (`MCPServer`), supporting protocol revision `2026-07-28` as well as
backward compatibility for `2025-11-25`, `2025-06-18`, `2025-03-26`, and `2024-11-05`.

Transports:
1. Built-in Streamable HTTP mounted into FastAPI at `/mcp` (`streamable_http_app()`).
2. Local stdio server (`pxl-mcp` / `python -m app.mcp_server`), targeting either:
   - a remote PXL Print & Cut server via `--url https://romeo.home.gab89.net` (or `PXL_URL`), OR
   - the local in-process backend when no URL is specified.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import anyio
import mcp.types as types
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field

from app.version import APP_VERSION

# --- Typed Pydantic Schemas (shared across tools for automatic inputSchema & validation) ---


class ArtTransformConfig(BaseModel):
    fit: Literal["cover", "contain"] = Field("cover", description="Image scaling mode inside the label shape.")
    zoom: float = Field(1.0, ge=0.7, le=2.5, description="Zoom factor (0.7 to 2.5, default 1.0).")
    rotation: Literal[0, 90, 180, 270] = Field(0, description="Clockwise artwork rotation in degrees.")
    pan_x: float = Field(0.0, ge=-1.5, le=1.5, description="Horizontal focal pan offset (-1.0 to 1.0).")
    pan_y: float = Field(0.0, ge=-1.5, le=1.5, description="Vertical focal pan offset (-1.0 to 1.0).")


class SheetConfig(BaseModel):
    """Complete Print & Cut sheet configuration with 100% parity with the Web UI."""

    job_name: str = Field("labels", description="Job / output file name.")
    # Paper & matless zone
    sheet_w: float = Field(13.0, gt=2.0, le=30.0, description="Sheet width in inches (e.g. 13, 11).")
    sheet_h: float = Field(19.0, gt=2.0, le=48.0, description="Sheet height in inches (e.g. 19, 17, 8.5).")
    top_band: float = Field(
        0.85, ge=0.0, le=8.0, description="Top non-print matless roller grip band in inches (default 0.85)."
    )
    margin_left: float = Field(
        0.15, ge=0.0, le=3.0, description="Left printable margin in inches (keep >=0.12 for ET-8550)."
    )
    margin_right: float = Field(0.15, ge=0.0, le=3.0, description="Right printable margin in inches.")
    margin_bottom: float = Field(0.15, ge=0.0, le=3.0, description="Bottom printable margin in inches.")
    # Registration marks
    mark_buffer_mm: float = Field(0.5, ge=0.0, le=20.0, description="Clearance between L-marks and labels in mm.")
    mark_length_mm: float = Field(7.0, ge=4.0, le=15.0, description="Registration L-mark arm length in mm.")
    mark_stroke_mm: float = Field(1.0, ge=0.4, le=2.5, description="Registration L-mark stroke thickness in mm.")
    show_corner_arrow: bool = Field(True, description="Draw Corner 1 orientation arrow at bottom-left mark.")
    # Shipping splits & target box
    split_mode: Literal["none", "manual", "box"] = Field(
        "none",
        description="Shipping split mode: 'none' (full sheet), 'manual' (split_rows x split_cols), or 'box' (auto-fit target box_w x box_h).",
    )
    split_rows: int = Field(1, ge=1, le=6, description="Manual split horizontal pieces (1-6).")
    split_cols: int = Field(1, ge=1, le=6, description="Manual split vertical pieces (1-6).")
    gutter_in: float = Field(0.25, ge=0.0, le=2.0, description="Paper-trimmer gutter between split panels in inches.")
    box_w: float = Field(14.0, gt=1.0, le=36.0, description="Target shipping box width in inches (split_mode='box').")
    box_h: float = Field(10.0, gt=1.0, le=36.0, description="Target shipping box height in inches (split_mode='box').")
    box_clearance: float = Field(0.25, ge=0.0, le=2.0, description="Target shipping box clearance allowance in inches.")
    trim_ticks: bool = Field(True, description="Draw faint edge trimmer ticks along split lines on printed PDF.")
    # Label shape & packing
    shape: Literal["circle", "oval", "rect", "rounded_rect", "custom"] = Field(
        "circle", description="Cut contour shape ('custom' uses custom_contours / art_contours)."
    )
    width: float = Field(3.1, gt=0.25, le=24.0, description="Label width (or diameter for circle) in inches.")
    height: float = Field(3.1, gt=0.25, le=24.0, description="Label height in inches (ignored for circle).")
    corner_radius: float = Field(0.25, ge=0.0, le=6.0, description="Corner radius in inches for rounded_rect.")
    bleed: float = Field(0.0, ge=0.0, le=0.5, description="Artwork bleed outside cut line in inches.")
    gap: float = Field(0.06, ge=0.0, le=2.0, description="Minimum gap between adjacent cut contours in inches.")
    pack_mode: Literal["auto", "grid", "grid_rot", "hex_h", "hex_v"] = Field(
        "auto",
        description="Packing strategy: 'auto' (max yield), 'grid', 'grid_rot' (90 deg), 'hex_h' (hex rows), 'hex_v' (hex cols).",
    )
    custom_contours: List[List[List[float]]] = Field(
        default_factory=list,
        description="Closed normalized custom cut contour loop(s) [[x, y], ...] in [0..1, 0..1] (bottom-left origin) when shape='custom'.",
    )
    art_contours: Dict[str, List[List[List[float]]]] = Field(
        default_factory=dict,
        description="Optional per-artwork custom cut contour loops keyed by artwork ID (for sheets with multiple different custom emblems).",
    )
    kiss_cut_card: bool = Field(
        False,
        description="When true with shape='custom', prints the entire rectangular card unclipped while cutting only the inner custom emblem contour(s).",
    )
    card_trim_ticks: bool = Field(
        True,
        description="Draw faint sheet-edge trimmer ticks aligned to outer card edges in kiss_cut_card mode.",
    )
    cut_outer_card: bool = Field(
        False,
        description="When true with kiss_cut_card=True, also kiss-cuts the outer rectangular card border (after inner emblems) so the white vinyl webbing peels off cleanly.",
    )
    outer_card_radius: float = Field(
        0.0, ge=0.0, le=2.0, description="Optional rounded corner radius in inches for the outer card border cut."
    )
    outer_card_inset_mm: float = Field(
        0.0, ge=0.0, le=5.0, description="Optional inward inset in mm for the outer card border cut so dark card artwork bleeds cleanly past the cut."
    )
    # Slots & artwork transforms
    disabled_indices: List[int] = Field(
        default_factory=list, description="Zero-based slot indices to skip (neither printed nor cut)."
    )
    slot_art_map: Dict[str, str] = Field(
        default_factory=dict,
        description="Map of string slot index (e.g. '0', '1') to artwork ID for mixing designs on one sheet.",
    )
    default_art_id: Optional[str] = Field(
        None, description="Default artwork ID for all slots not overridden in slot_art_map."
    )
    distribute_art_ids: List[str] = Field(
        default_factory=list,
        description="List of artwork IDs to evenly distribute across all active slots on the sheet (e.g. 3 IDs across 21 slots -> 7 each).",
    )
    distribute_style: Literal["grouped", "alternating"] = Field(
        "grouped",
        description="Multi-artwork distribution pattern: 'grouped' (contiguous top-to-bottom blocks per artwork) or 'alternating' (round-robin).",
    )
    art_transforms: Dict[str, ArtTransformConfig] = Field(
        default_factory=dict, description="Per-artwork framing/crop settings keyed by artwork ID."
    )
    show_cut_lines: bool = Field(False, description="Draw cyan proofing cut lines on printed PDF.")
    print_recall_code: bool = Field(
        True, description="Print tiny 6-char cut recall code (e.g. CUT: K7M-4Q2) centered in the top strip."
    )
    # Cutter calibration
    scale_x: float = Field(1.0, gt=0.8, lt=1.2, description="Cutter X calibration scale factor.")
    scale_y: float = Field(1.0, gt=0.8, lt=1.2, description="Cutter Y calibration scale factor.")
    offset_x_mm: float = Field(0.0, ge=-15.0, le=15.0, description="Cutter X calibration nudge in mm.")
    offset_y_mm: float = Field(0.0, ge=-15.0, le=15.0, description="Cutter Y calibration nudge in mm.")
    overcut_mm: float = Field(0.5, ge=0.0, le=3.0, description="Blade loop overcut in mm for clean weeding.")
    # Device overrides & printer media
    romeo_ip: Optional[str] = Field(None, description="Override Siser cutter LAN IP.")
    romeo_port: Optional[int] = Field(None, description="Override Siser cutter TCP port (default 8080).")
    printer_ip: Optional[str] = Field(None, description="Override IPP printer LAN IP.")
    printer_port: Optional[int] = Field(None, description="Override IPP printer port (default 631).")
    printer_media_source: Literal["rear", "auto", "main", "photo", "manual"] = Field(
        "rear", description="Paper tray."
    )
    printer_media_type: Literal[
        "photographic-glossy",
        "photographic-matte",
        "photographic-semi-gloss",
        "photographic-high-gloss",
        "com.epson-luster",
        "stationery-coated",
        "stationery",
    ] = Field("photographic-glossy", description="Paper / media type.")
    printer_quality: Literal[4, 5] = Field(4, description="Print quality: 4=Normal (fast, 360 DPI), 5=High Quality.")
    printer_copies: int = Field(1, ge=1, le=50, description="Number of copies to print (1-50).")


# --- Reusable HTTP Client (used by remote stdio MCP and `pxl` CLI) ---


class _RemoteBackend:
    """Forwards API calls over HTTP(S) to a running PXL Print & Cut server."""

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

    def bytes_req(
        self, method: str, path: str, body: Optional[Dict[str, Any]] = None, timeout: float = 120.0
    ) -> Tuple[Dict[str, str], bytes]:
        _, hdrs, raw = self._request(method, path, body, timeout=timeout)
        return hdrs, raw


class _StudioBackend:
    """Thin adapter calling either in-process FastAPI handlers or a remote PXL server."""

    def __init__(self, remote_url: Optional[str] = None, insecure: bool = False):
        self.remote = _RemoteBackend(remote_url, insecure=insecure) if remote_url else None

    def _direct(self):
        import app.main as main_mod  # lazy import avoids circular init
        return main_mod

    def health(self) -> Dict[str, Any]:
        return self.remote.json_req("GET", "/health") if self.remote else self._direct().health()

    def get_settings(self) -> Dict[str, Any]:
        return self.remote.json_req("GET", "/api/settings") if self.remote else dict(self._direct().get_settings())

    def update_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/settings", settings)
        return dict(self._direct().update_settings(settings))

    def list_artworks(self) -> List[Dict[str, Any]]:
        return self.remote.json_req("GET", "/api/artworks") if self.remote else self._direct().list_artworks()

    def upload_artwork(self, filename: str, content_b64: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req(
                "POST", "/api/artworks/base64", {"filename": filename, "content_base64": content_b64}
            )
        m = self._direct()
        return m.upload_artwork_base64(m.Base64ArtworkRequest(filename=filename, content_base64=content_b64))

    def delete_artwork(self, art_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/artworks/{urllib.parse.quote(art_id)}")
        return self._direct().delete_artwork(art_id)

    def discover(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/discover", payload, timeout=30.0)
        return self._direct().discover_devices(payload)

    def printer_status(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/printer/status")
        res = self._direct().printer_status()
        return json.loads(res.body.decode("utf-8")) if hasattr(res, "body") else res

    def romeo_status(self) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", "/api/romeo/status")
        res = self._direct().romeo_status()
        return json.loads(res.body.decode("utf-8")) if hasattr(res, "body") else res

    def get_queue(self) -> Dict[str, Any]:
        return self.remote.json_req("GET", "/api/printer/queue") if self.remote else self._direct().get_printer_queue()

    def get_job(self, token: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", f"/api/printer/job/{urllib.parse.quote(token)}")
        return self._direct().get_printer_job(token)

    def cancel_job(self, token: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/printer/job/{urllib.parse.quote(token)}")
        return self._direct().cancel_printer_job(token)

    def auto_size(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/layout/auto-size", payload)
        m = self._direct()
        return m.auto_size_layout(m.AutoSizeRequest(**payload))

    def trace_contour(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/contour/trace", payload)
        m = self._direct()
        return m.trace_artwork_contour(m.TraceContourRequest(**payload))

    def plan_layout(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/layout", cfg)
        m = self._direct()
        return m.preview_layout(m.JobRequest(**cfg))

    def preview_png(self, payload: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/preview/png", payload)
            return raw
        m = self._direct()
        return bytes(m.export_preview_png(m.PreviewRequest(**payload)).body)

    def export_pdf(self, cfg: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/export/pdf", cfg)
            return raw
        m = self._direct()
        return bytes(m.export_pdf(m.JobRequest(**cfg)).body)

    def export_plt(self, cfg: Dict[str, Any]) -> bytes:
        if self.remote:
            _, raw = self.remote.bytes_req("POST", "/api/export/plt", cfg)
            return raw
        m = self._direct()
        return bytes(m.export_plt(m.JobRequest(**cfg)).body)

    def print_sheet(self, cfg: Dict[str, Any], project_id: Optional[str] = None) -> Dict[str, Any]:
        if project_id:
            qs = {}
            for ck, qk in (
                ("printer_ip", "ip"),
                ("printer_port", "port"),
                ("printer_media_source", "media_source"),
                ("printer_media_type", "media_type"),
                ("printer_quality", "quality"),
                ("printer_copies", "copies"),
            ):
                if cfg.get(ck) is not None:
                    qs[qk] = str(cfg[ck])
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

    def cut_sheet(self, cfg: Dict[str, Any], project_id: Optional[str] = None) -> Dict[str, Any]:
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

    def list_projects(self, folder: Optional[str], tag: Optional[str], q: Optional[str]) -> Dict[str, Any]:
        if self.remote:
            params = {k: v for k, v in (("folder", folder), ("tag", tag), ("q", q)) if v}
            qstr = ("?" + urllib.parse.urlencode(params)) if params else ""
            return self.remote.json_req("GET", f"/api/projects{qstr}")
        return self._direct().list_projects(folder=folder, tag=tag, q=q)

    def get_project(self, project_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", f"/api/projects/{urllib.parse.quote(project_id)}")
        return self._direct().get_project(project_id)

    def save_project(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("POST", "/api/projects", payload)
        m = self._direct()
        return m.save_project(m.SaveProjectRequest(**payload))

    def delete_project(self, project_id: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("DELETE", f"/api/projects/{urllib.parse.quote(project_id)}")
        return self._direct().delete_project(project_id)

    def list_print_records(self, q: Optional[str] = None, limit: int = 40) -> Dict[str, Any]:
        if self.remote:
            params: Dict[str, Any] = {"limit": limit}
            if q:
                params["q"] = q
            return self.remote.json_req("GET", f"/api/print-records?{urllib.parse.urlencode(params)}")
        return self._direct().list_print_records(q=q, limit=limit)

    def get_print_record(self, code: str) -> Dict[str, Any]:
        if self.remote:
            return self.remote.json_req("GET", f"/api/print-records/{urllib.parse.quote(code)}")
        return self._direct().get_print_record(code)

    def cut_print_record(self, code: str, ip: Optional[str] = None, port: Optional[int] = None) -> Dict[str, Any]:
        if self.remote:
            qs = {k: str(v) for k, v in (("ip", ip), ("port", port)) if v is not None}
            qstr = ("?" + urllib.parse.urlencode(qs)) if qs else ""
            return self.remote.json_req("POST", f"/api/print-records/{urllib.parse.quote(code)}/cut{qstr}")
        return self._direct().cut_print_record(code, ip=ip, port=port)

    def studio_status(self) -> Dict[str, Any]:
        return {
            "server": self.health(),
            "settings": self.get_settings(),
            "printer": self.printer_status(),
            "cutter": self.romeo_status(),
            "queue": self.get_queue(),
            "artworks": self.list_artworks(),
        }


# --- Tool Annotations Presets ---

_ANN_READ_LOCAL = types.ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_ANN_READ_LAN = types.ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
)
_ANN_WRITE_SAFE = types.ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False
)
_ANN_WRITE_IDEMPOTENT = types.ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_ANN_DELETE = types.ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)
_ANN_HARDWARE = types.ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True
)


def build_mcp_server(
    *,
    remote_url: Optional[str] = None,
    allow_local_fs: bool = False,
    insecure: bool = False,
) -> MCPServer:
    """Create a fully configured official MCP v2 server with all 19 tools & 5 resources."""
    backend = _StudioBackend(remote_url=remote_url, insecure=insecure)

    mcp = MCPServer(
        name="pxl-print-cut",
        title="PXL Print & Cut",
        version=APP_VERSION,
        description=(
            "Full-parity Print & Cut studio for Siser Romeo/Juliet cutting plotters and LAN IPP printers "
            "(direct 1:1 360 DPI PWG Raster printing with FIFO queue, matless sheet packing, shipping box splits, "
            "drag/pan photo framing, and direct Wi-Fi HPGL cutting)."
        ),
        instructions=(
            "Workflow: 1) Call `list_artworks` or `upload_artwork`, 2) call `auto_size_artwork` (default 300 DPI) "
            "or `plan_layout` to configure sheet size, matless roller band, margins, shape, bleed, gap, packing, "
            "shipping splits, slot mapping, and framing transforms, 3) call `preview_sheet` to visually inspect the "
            "rendered PNG before printing/cutting, 4) call `save_project`, `export_sheet_files`, `print_sheet` "
            "(uses paper & ink), or `cut_sheet` (physically moves the cutter blade)."
        ),
    )

    def _cfg_dict(config: Optional[SheetConfig]) -> Dict[str, Any]:
        return config.model_dump(mode="json") if config is not None else SheetConfig().model_dump(mode="json")

    # --- 1. Status, Discovery & Settings ---

    @mcp.tool(title="Get Studio Status", annotations=_ANN_READ_LAN)
    async def get_studio_status() -> Dict[str, Any]:
        """Get live server version, saved defaults, LAN printer status & supported media, Siser cutter status, active print queue, and uploaded artworks."""
        return await anyio.to_thread.run_sync(backend.studio_status)

    @mcp.tool(title="Discover LAN Devices", annotations=_ANN_READ_LAN)
    async def discover_devices(
        subnet: Optional[str] = None,
        printer_ip: Optional[str] = None,
        romeo_ip: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Scan the local network (mDNS + LAN subnet) for IPP/AirPrint printers and Siser Romeo/Juliet cutters."""
        payload = {k: v for k, v in (("subnet", subnet), ("printer_ip", printer_ip), ("romeo_ip", romeo_ip)) if v}
        return await anyio.to_thread.run_sync(backend.discover, payload)

    @mcp.tool(title="Get Studio Settings", annotations=_ANN_READ_LOCAL)
    async def get_settings() -> Dict[str, Any]:
        """Read persistent default settings (printer/cutter IPs, default tray/media/quality, artwork_dpi, margins, top_band, calibration)."""
        return await anyio.to_thread.run_sync(backend.get_settings)

    @mcp.tool(title="Update Studio Settings", annotations=_ANN_WRITE_IDEMPOTENT)
    async def update_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
        """Update persistent server defaults (any subset of keys returned by get_settings)."""
        return await anyio.to_thread.run_sync(backend.update_settings, settings)

    # --- 2. Artwork Management ---

    @mcp.tool(title="List Artworks", annotations=_ANN_READ_LOCAL)
    async def list_artworks() -> Dict[str, Any]:
        """List all uploaded artworks with IDs, filenames, pixel dimensions, and auto-detected shapes."""
        arts = await anyio.to_thread.run_sync(backend.list_artworks)
        return {"count": len(arts), "artworks": arts}

    @mcp.tool(title="Upload Artwork", annotations=_ANN_WRITE_SAFE)
    async def upload_artwork(
        file_path: Optional[str] = None,
        content_base64: Optional[str] = None,
        filename: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Upload a PNG, JPG, WebP, PDF, or PDF-compatible .AI artwork. Pass `file_path` (local/stdio MCP) OR `content_base64` + `filename` (HTTP MCP)."""
        if file_path:
            if not allow_local_fs:
                raise ValueError(
                    "Local `file_path` uploads are only available via stdio MCP (`pxl-mcp`) or CLI (`pxl`). "
                    "Over remote HTTP `/mcp`, pass `content_base64` and `filename`."
                )
            p = Path(file_path).expanduser().resolve()
            if not p.is_file():
                raise FileNotFoundError(f"File not found: {p}")
            content_base64 = base64.b64encode(p.read_bytes()).decode("ascii")
            filename = filename or p.name
        if not content_base64 or not filename:
            raise ValueError("Provide either `file_path` (stdio) or both `content_base64` and `filename`.")
        art = await anyio.to_thread.run_sync(backend.upload_artwork, filename, content_base64)
        art["size_at_300_dpi_in"] = {
            "width": round(art["width"] / 300.0, 3),
            "height": round(art["height"] / 300.0, 3),
        }
        return art

    @mcp.tool(title="Delete Artwork", annotations=_ANN_DELETE)
    async def delete_artwork(art_id: str) -> Dict[str, Any]:
        """Permanently delete an uploaded artwork by ID (fails if referenced by a saved Library project)."""
        return await anyio.to_thread.run_sync(backend.delete_artwork, art_id)

    # --- 3. Layout, Auto-Sizing, Visual Preview & Export ---

    @mcp.tool(title="Auto-Size Artwork at DPI", annotations=_ANN_READ_LOCAL)
    async def auto_size_artwork(
        art_id: str,
        dpi: float = 300.0,
        shape: Optional[Literal["circle", "oval", "rect", "rounded_rect"]] = None,
        sheet_w: float = 13.0,
        sheet_h: float = 19.0,
        top_band: float = 0.85,
        margin_left: float = 0.15,
        margin_right: float = 0.15,
        margin_bottom: float = 0.15,
        mark_buffer_mm: float = 0.5,
        bleed: float = 0.0,
        gap: float = 0.06,
        corner_radius: float = 0.25,
        split_mode: Literal["none", "manual", "box"] = "none",
        split_rows: int = 1,
        split_cols: int = 1,
        gutter_in: float = 0.25,
        box_w: float = 14.0,
        box_h: float = 10.0,
        box_clearance: float = 0.25,
    ) -> Dict[str, Any]:
        """Compute exact physical inches (pixels / DPI, default 300 DPI), compatible shape, maximized sheet packing, and a ready-to-use `recommended_config`."""
        payload: Dict[str, Any] = {
            "art_id": art_id,
            "dpi": dpi,
            "sheet_w": sheet_w,
            "sheet_h": sheet_h,
            "top_band": top_band,
            "margin_left": margin_left,
            "margin_right": margin_right,
            "margin_bottom": margin_bottom,
            "mark_buffer_mm": mark_buffer_mm,
            "bleed": bleed,
            "gap": gap,
            "corner_radius": corner_radius,
            "split_mode": split_mode,
            "split_rows": split_rows,
            "split_cols": split_cols,
            "gutter_in": gutter_in,
            "box_w": box_w,
            "box_h": box_h,
            "box_clearance": box_clearance,
        }
        if shape is not None:
            payload["shape"] = shape
        return await anyio.to_thread.run_sync(backend.auto_size, payload)

    @mcp.tool(title="Trace Custom Contour", annotations=_ANN_READ_LOCAL)
    async def trace_contour(
        art_id: str,
        mode: Literal["auto", "alpha", "light_on_dark", "dark_on_light", "mask"] = "auto",
        threshold: int = 120,
        offset_mm: float = -0.3,
        smoothing: float = 1.0,
        label_w_in: float = 4.0,
        label_h_in: float = 4.5,
        keep_all_islands: bool = False,
    ) -> Dict[str, Any]:
        """Auto-trace custom emblem cut contour(s) from an uploaded artwork (transparent PNG or flattened sticker card). Pass the returned `contours` into SheetConfig(shape='custom', custom_contours=..., kiss_cut_card=True)."""
        payload = {
            "art_id": art_id,
            "mode": mode,
            "threshold": threshold,
            "offset_mm": offset_mm,
            "smoothing": smoothing,
            "label_w_in": label_w_in,
            "label_h_in": label_h_in,
            "keep_all_islands": keep_all_islands,
        }
        return await anyio.to_thread.run_sync(backend.trace_contour, payload)

    @mcp.tool(title="Plan Sheet Layout", annotations=_ANN_READ_LOCAL)
    async def plan_layout(config: SheetConfig) -> Dict[str, Any]:
        """Compute exact sheet layout, packing yield candidates, TB26 registration mark box, shipping split dimensions, and every slot coordinate."""
        return await anyio.to_thread.run_sync(backend.plan_layout, _cfg_dict(config))

    @mcp.tool(title="Preview Sheet (PNG)", annotations=_ANN_READ_LOCAL, structured_output=False)
    async def preview_sheet(
        config: SheetConfig,
        dpi: int = 96,
        show_overlays: bool = True,
        show_slot_numbers: bool = True,
        output_path: Optional[str] = None,
    ) -> types.CallToolResult:
        """Render a visual PNG preview of the exact sheet (matching print output, plus optional matless roller band, split trim lines, cyan cut outlines, and #slot numbers)."""
        cfg = _cfg_dict(config)
        layout = await anyio.to_thread.run_sync(backend.plan_layout, cfg)
        prev_payload = {
            **cfg,
            "dpi": max(36, min(200, int(dpi))),
            "show_overlays": show_overlays,
            "show_slot_numbers": show_slot_numbers,
            "show_cut_lines": True if config.show_cut_lines else True,
        }
        png_bytes = await anyio.to_thread.run_sync(backend.preview_png, prev_payload)
        saved_path = None
        if output_path:
            if not allow_local_fs:
                raise ValueError("`output_path` is only available via local/stdio MCP (`pxl-mcp`).")
            out_p = Path(output_path).expanduser().resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(png_bytes)
            saved_path = str(out_p)
        summary: Dict[str, Any] = {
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
        return types.CallToolResult(
            content=[
                types.ImageContent(
                    type="image",
                    data=base64.b64encode(png_bytes).decode("ascii"),
                    mime_type="image/png",
                ),
                types.TextContent(type="text", text=json.dumps(summary, indent=2)),
            ],
            structured_content=summary,
        )

    @mcp.tool(title="Export PRINT.pdf / CUT.plt", annotations=_ANN_WRITE_SAFE)
    async def export_sheet_files(
        config: SheetConfig,
        include_pdf: bool = True,
        include_plt: bool = True,
        output_dir: Optional[str] = None,
        return_base64: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Generate exact 1:1 PRINT.pdf and/or Siser HPGL CUT.plt. Writes to `output_dir` (stdio) or returns base64 + metadata."""
        cfg = _cfg_dict(config)
        emit_b64 = (not bool(output_dir)) if return_base64 is None else bool(return_base64)
        base_name = (cfg.get("job_name") or "labels").strip() or "labels"
        out: Dict[str, Any] = {"ok": True, "files": {}}

        out_dir_p: Optional[Path] = None
        if output_dir:
            if not allow_local_fs:
                raise ValueError("`output_dir` is only available via local/stdio MCP (`pxl-mcp`).")
            out_dir_p = Path(output_dir).expanduser().resolve()
            out_dir_p.mkdir(parents=True, exist_ok=True)

        if include_pdf:
            pdf_bytes = await anyio.to_thread.run_sync(backend.export_pdf, cfg)
            info: Dict[str, Any] = {"bytes": len(pdf_bytes), "filename": f"{base_name}_PRINT.pdf"}
            if out_dir_p is not None:
                fp = out_dir_p / info["filename"]
                fp.write_bytes(pdf_bytes)
                info["path"] = str(fp)
            if emit_b64:
                info["base64"] = base64.b64encode(pdf_bytes).decode("ascii")
            out["files"]["pdf"] = info

        if include_plt:
            plt_bytes = await anyio.to_thread.run_sync(backend.export_plt, cfg)
            info = {"bytes": len(plt_bytes), "filename": f"{base_name}_CUT.plt"}
            if out_dir_p is not None:
                fp = out_dir_p / info["filename"]
                fp.write_bytes(plt_bytes)
                info["path"] = str(fp)
            if emit_b64:
                info["base64"] = base64.b64encode(plt_bytes).decode("ascii")
            out["files"]["plt"] = info

        return out

    # --- 4. Direct LAN Printing & FIFO Queue ---

    @mcp.tool(title="Print Sheet on LAN Printer", annotations=_ANN_HARDWARE)
    async def print_sheet(
        ctx: Context,
        config: Optional[SheetConfig] = None,
        project_id: Optional[str] = None,
        wait: bool = False,
        wait_timeout_s: float = 300.0,
    ) -> Dict[str, Any]:
        """PHYSICAL HARDWARE ACTION (uses paper & ink): Queue a direct 1:1 print job on the LAN printer's FIFO queue. Pass `config` OR a saved `project_id`. Set `wait=True` to stream live MCP progress updates until done."""
        cfg = _cfg_dict(config)
        res = await anyio.to_thread.run_sync(backend.print_sheet, cfg, project_id)
        if wait and res.get("job_token"):
            token = str(res["job_token"])
            deadline = time.monotonic() + float(wait_timeout_s)
            last_report: Tuple[int, str] = (-1, "")
            while time.monotonic() < deadline:
                job = await anyio.to_thread.run_sync(backend.get_job, token)
                pct = int(job.get("progress") or 0)
                msg = str(job.get("message") or job.get("stage") or "Printing…")
                if (pct, msg) != last_report:
                    await ctx.report_progress(progress=float(pct), total=100.0, message=msg)
                    last_report = (pct, msg)
                if job.get("status") not in ("queued", "running"):
                    res["final_job"] = job
                    break
                await asyncio.sleep(0.8)
            else:
                res["wait_timed_out"] = True
                res["latest_job"] = await anyio.to_thread.run_sync(backend.get_job, token)
        return res

    @mcp.tool(title="Get Print Queue", annotations=_ANN_READ_LOCAL)
    async def get_print_queue(job_token: Optional[str] = None) -> Dict[str, Any]:
        """Inspect the live FIFO print queue (or a single `job_token`) with live %/MB progress, queue positions, and errors."""
        if job_token:
            return await anyio.to_thread.run_sync(backend.get_job, job_token)
        return await anyio.to_thread.run_sync(backend.get_queue)

    @mcp.tool(title="Cancel Queued Print Job", annotations=_ANN_WRITE_IDEMPOTENT)
    async def cancel_print_job(job_token: str) -> Dict[str, Any]:
        """Cancel a queued or pre-stream print job by `job_token`."""
        return await anyio.to_thread.run_sync(backend.cancel_job, job_token)

    # --- 5. Direct Siser Wi-Fi Cutting ---

    @mcp.tool(title="Cut Sheet on Siser Romeo/Juliet", annotations=_ANN_HARDWARE)
    async def cut_sheet(
        config: Optional[SheetConfig] = None,
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """PHYSICAL HARDWARE ACTION (moves blade & cuts media): Stream exact HPGL cut contours (TB26 registration scan + overcut) over Wi-Fi straight to the Siser Romeo/Juliet. Pass `config` OR a saved `project_id`."""
        cfg = _cfg_dict(config)
        return await anyio.to_thread.run_sync(backend.cut_sheet, cfg, project_id)

    # --- 6. Project Library ---

    @mcp.tool(title="List Saved Projects", annotations=_ANN_READ_LOCAL)
    async def list_projects(
        folder: Optional[str] = None,
        tag: Optional[str] = None,
        q: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List saved projects in the SQLite Project Library, optionally filtered by folder, tag, or search query."""
        return await anyio.to_thread.run_sync(backend.list_projects, folder, tag, q)

    @mcp.tool(title="Get Saved Project", annotations=_ANN_READ_LOCAL)
    async def get_project(project_id: str) -> Dict[str, Any]:
        """Fetch full saved configuration for a Library project by `project_id`."""
        return await anyio.to_thread.run_sync(backend.get_project, project_id)

    @mcp.tool(title="Save Project to Library", annotations=_ANN_WRITE_IDEMPOTENT)
    async def save_project(
        name: str,
        config: SheetConfig,
        folder: str = "General",
        tags: Optional[List[str]] = None,
        notes: str = "",
        project_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Save a new project (or update an existing `project_id`) in the Project Library with folder, tags, notes, and full sheet config."""
        payload = {
            "id": project_id,
            "name": name,
            "folder": folder,
            "tags": list(tags or []),
            "notes": notes,
            "config": _cfg_dict(config),
        }
        return await anyio.to_thread.run_sync(backend.save_project, payload)

    @mcp.tool(title="Delete Saved Project", annotations=_ANN_DELETE)
    async def delete_project(project_id: str) -> Dict[str, Any]:
        """Permanently delete a saved project from the Library by `project_id`."""
        return await anyio.to_thread.run_sync(backend.delete_project, project_id)

    # --- 7. Printed Sheet Recall Records ---

    @mcp.tool(title="List Printed Sheet Recall Records", annotations=_ANN_READ_LOCAL)
    async def list_print_records(
        q: Optional[str] = None,
        limit: int = 40,
    ) -> Dict[str, Any]:
        """List recent printed sheets and their 6-character CUT recall codes (e.g. K7M-4Q2)."""
        return await anyio.to_thread.run_sync(backend.list_print_records, q, limit)

    @mcp.tool(title="Recall Printed Sheet Setup by Code", annotations=_ANN_READ_LOCAL)
    async def recall_print_record(code: str) -> Dict[str, Any]:
        """Fetch the exact printed configuration & cut contours recorded under a 6-char recall code (or unique >=3-char prefix)."""
        return await anyio.to_thread.run_sync(backend.get_print_record, code)

    @mcp.tool(title="Cut Recalled Sheet on Siser Romeo/Juliet", annotations=_ANN_HARDWARE)
    async def cut_print_record(
        code: str,
        romeo_ip: Optional[str] = None,
        romeo_port: Optional[int] = None,
    ) -> Dict[str, Any]:
        """PHYSICAL HARDWARE ACTION (moves blade & cuts media): Send the exact HPGL cut job for a previously printed sheet identified by its printed CUT recall code (e.g. K7M-4Q2)."""
        return await anyio.to_thread.run_sync(backend.cut_print_record, code, romeo_ip, romeo_port)

    # --- MCP Resources ---

    @mcp.resource("pxl://status", name="Studio Status", mime_type="application/json")
    async def res_status() -> str:
        """Live status of printer, Siser cutter, queue, and settings."""
        return json.dumps(await anyio.to_thread.run_sync(backend.studio_status), indent=2)

    @mcp.resource("pxl://settings", name="Studio Settings", mime_type="application/json")
    async def res_settings() -> str:
        """Saved default device IPs, DPI, margins, and calibration."""
        return json.dumps(await anyio.to_thread.run_sync(backend.get_settings), indent=2)

    @mcp.resource("pxl://artworks", name="Uploaded Artworks", mime_type="application/json")
    async def res_artworks() -> str:
        """Catalog of uploaded artworks with IDs, pixel dimensions, and shapes."""
        return json.dumps(await anyio.to_thread.run_sync(backend.list_artworks), indent=2)

    @mcp.resource("pxl://projects", name="Project Library", mime_type="application/json")
    async def res_projects() -> str:
        """All saved label projects with folders, tags, and summaries."""
        return json.dumps(await anyio.to_thread.run_sync(backend.list_projects, None, None, None), indent=2)

    @mcp.resource("pxl://queue", name="Print Queue", mime_type="application/json")
    async def res_queue() -> str:
        """Live FIFO print queue status."""
        return json.dumps(await anyio.to_thread.run_sync(backend.get_queue), indent=2)

    return mcp


def build_http_mcp_app() -> Tuple[MCPServer, Any]:
    """Build the Streamable HTTP Starlette sub-app for mounting into FastAPI at `/mcp`."""
    server = build_mcp_server(remote_url=None, allow_local_fs=False)
    http_app = server.streamable_http_app(
        streamable_http_path="/mcp",
        max_request_body_size=32 * 1024 * 1024,  # 32 MB for base64 artwork uploads
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        host="0.0.0.0",
    )
    return server, http_app


def run_stdio_server(remote_url: Optional[str] = None, insecure: bool = False) -> None:
    """Run the official MCP SDK v2 server over stdin/stdout."""
    server = build_mcp_server(remote_url=remote_url, allow_local_fs=True, insecure=insecure)
    server.run(transport="stdio")


def main(argv: Optional[List[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="pxl-mcp",
        description="PXL Print & Cut Official MCP Server (stdio transport).",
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
