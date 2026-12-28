"""Full-parity CLI for PXL Print & Cut (for humans, scripts, and shell-capable LLM agents)."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.mcp_server import _RemoteBackend, run_stdio_server


def _parse_pair(text: str, sep_chars: str = "xX×,") -> Tuple[float, float]:
    for ch in sep_chars:
        if ch in text:
            a, b = text.split(ch, 1)
            return float(a.strip()), float(b.strip())
    v = float(text.strip())
    return v, v


def _parse_transform(spec: str) -> Tuple[str, Dict[str, Any]]:
    """Parse 'art_id:fit=cover,zoom=1.3,rot=90,pan=0.1,-0.2'."""
    if ":" not in spec:
        raise ValueError("Transform format: <art_id>:fit=cover,zoom=1.2,rot=0,pan=0.1,-0.1")
    art_id, rest = spec.split(":", 1)
    art_id = art_id.strip()
    out: Dict[str, Any] = {}
    parts = rest.split(",")
    i = 0
    while i < len(parts):
        tok = parts[i].strip()
        i += 1
        if not tok or "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "fit":
            out["fit"] = v
        elif k == "zoom":
            out["zoom"] = float(v)
        elif k in ("rot", "rotation"):
            out["rotation"] = int(v)
        elif k == "pan":
            # Support pan=X,Y (consumes next comma token if no '=')
            px = float(v)
            py = 0.0
            if i < len(parts) and "=" not in parts[i]:
                py = float(parts[i].strip())
                i += 1
            out["pan_x"] = px
            out["pan_y"] = py
        elif k == "pan_x":
            out["pan_x"] = float(v)
        elif k == "pan_y":
            out["pan_y"] = float(v)
    return art_id, out


def _add_design_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="Path to a JobRequest JSON file (or '-' for stdin). CLI flags override fields.")
    p.add_argument("--art", help="Artwork ID OR local image/PDF/.AI path (local files are uploaded automatically).")
    p.add_argument("--dpi", type=float, help="Auto-size --art at this DPI (e.g. 300) and maximize sheet packing.")
    p.add_argument("--name", dest="job_name", help="Job name.")
    p.add_argument("--sheet", help="Sheet size WxH in inches (e.g. 13x19, 11x17, 11x8.5).")
    p.add_argument("--top-band", type=float, help="Matless top roller band in inches (default 1.5).")
    p.add_argument("--margins", help="Printable margins L,R,B in inches (or single value, e.g. 0.15).")
    p.add_argument("--mark-arm", type=float, help="L-mark arm length in mm (default 7).")
    p.add_argument("--mark-stroke", type=float, help="L-mark stroke thickness in mm (default 1).")
    p.add_argument("--mark-buffer", type=float, help="L-mark clearance buffer in mm (default 0.5).")
    p.add_argument("--no-corner-arrow", action="store_true", help="Hide Corner 1 arrow at bottom-left mark.")
    p.add_argument("--shape", choices=["circle", "oval", "rect", "rounded_rect", "custom"], help="Label cut contour shape.")
    p.add_argument("--kiss-cut-card", action="store_true", help="With --shape custom: print full rectangular card while cutting only inner emblem contour.")
    p.add_argument("--no-card-trim-ticks", action="store_true", help="Disable faint outer card trim ticks in kiss-cut card mode.")
    p.add_argument("--cut-outer-card", action="store_true", help="Also kiss-cut outer card border so white vinyl webbing peels off cleanly.")
    p.add_argument("--outer-card-radius", type=float, help="Optional corner radius (in) for outer card cut.")
    p.add_argument("--outer-card-inset-mm", type=float, help="Optional inward inset (mm) for outer card cut (prevents white edges).")
    p.add_argument("--trace-mode", choices=["auto", "alpha", "light_on_dark", "dark_on_light", "mask"], help="Auto-trace custom contour from --art.")
    p.add_argument("--trace-threshold", type=int, default=120, help="Auto-trace threshold (10-245, default 120).")
    p.add_argument("--trace-offset-mm", type=float, default=-0.3, help="Contour offset in mm (negative insets inside border, default -0.3).")
    p.add_argument("--trace-smoothing", type=float, default=1.0, help="Contour smoothing (0.0-3.0, default 1.0).")
    p.add_argument("--size", help="Label size in inches: D (circle) or WxH (e.g. 3.1 or 6x7.5).")
    p.add_argument("--corner-radius", type=float, help="Corner radius in inches for rounded_rect.")
    p.add_argument("--bleed", type=float, help="Artwork bleed outside cut line in inches.")
    p.add_argument("--gap", type=float, help="Gap between adjacent cut lines in inches.")
    p.add_argument("--pack", choices=["auto", "grid", "grid_rot", "hex_h", "hex_v"], help="Packing mode.")
    p.add_argument("--split", help="Shipping split: 'none', 'manual:RxC' (e.g. manual:2x1), or 'box:WxH' (e.g. box:14x10).")
    p.add_argument("--gutter", type=float, help="Trimmer gutter between split panels in inches.")
    p.add_argument("--box-clearance", type=float, help="Target shipping box clearance in inches.")
    p.add_argument("--no-trim-ticks", action="store_true", help="Disable edge trimmer ticks on split sheets.")
    p.add_argument("--skip", help="Comma-separated zero-based slot indices to skip (e.g. 0,3,5).")
    p.add_argument("--slot", action="append", default=[], help="Assign slot index to art ID: IDX=ART_ID (repeatable).")
    p.add_argument("--distribute", help="Comma-separated artwork IDs or local files to evenly distribute across the sheet.")
    p.add_argument("--distribute-style", choices=["grouped", "alternating"], help="Distribution style: grouped (blocks) or alternating.")
    p.add_argument("--transform", action="append", default=[], help="Framing: ART_ID:fit=cover,zoom=1.2,rot=0,pan=0.1,-0.1 (repeatable).")
    p.add_argument("--cut-lines", action="store_true", help="Draw cyan proofing cut lines on printed PDF.")
    p.add_argument("--scale", help="Cutter calibration scale X,Y (e.g. 1.0,1.0).")
    p.add_argument("--offset-mm", help="Cutter calibration offset X,Y in mm (e.g. 0.0,0.0).")
    p.add_argument("--overcut-mm", type=float, help="Blade loop overcut in mm (default 0.5).")
    p.add_argument("--printer-ip", help="Override LAN printer IP.")
    p.add_argument("--printer-port", type=int, help="Override LAN printer IPP port.")
    p.add_argument("--tray", choices=["rear", "auto", "main", "photo", "manual"], help="Paper tray.")
    p.add_argument(
        "--media",
        choices=[
            "photographic-glossy",
            "photographic-matte",
            "photographic-semi-gloss",
            "photographic-high-gloss",
            "com.epson-luster",
            "stationery-coated",
            "stationery",
        ],
        help="Printer media type.",
    )
    p.add_argument("--quality", help="Print quality: normal (4) or high (5).")
    p.add_argument("--copies", type=int, help="Number of copies (1-50).")
    p.add_argument("--romeo-ip", help="Override Siser cutter LAN IP.")
    p.add_argument("--romeo-port", type=int, help="Override Siser cutter TCP port.")


def _resolve_artwork_arg(api: _RemoteBackend, art_arg: str) -> Dict[str, Any]:
    """If art_arg is an existing local file, upload it; otherwise treat as an existing art_id."""
    p = Path(art_arg).expanduser()
    if p.is_file():
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return api.json_req("POST", "/api/artworks/base64", {"filename": p.name, "content_base64": b64})
    return {"id": art_arg}


def _build_job_config(api: _RemoteBackend, ns: argparse.Namespace) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    if getattr(ns, "config", None):
        raw_text = sys.stdin.read() if ns.config == "-" else Path(ns.config).read_text(encoding="utf-8")
        loaded = json.loads(raw_text)
        if not isinstance(loaded, dict):
            raise ValueError("--config must contain a JSON object.")
        cfg.update(loaded)

    uploaded_art: Optional[Dict[str, Any]] = None
    if getattr(ns, "art", None):
        uploaded_art = _resolve_artwork_arg(api, ns.art)
        cfg["default_art_id"] = uploaded_art["id"]
        if uploaded_art.get("name") and not getattr(ns, "job_name", None) and "job_name" not in cfg:
            cfg["job_name"] = uploaded_art["name"]

    if getattr(ns, "job_name", None):
        cfg["job_name"] = ns.job_name
    if getattr(ns, "sheet", None):
        sw, sh = _parse_pair(ns.sheet)
        cfg["sheet_w"], cfg["sheet_h"] = sw, sh
    if getattr(ns, "top_band", None) is not None:
        cfg["top_band"] = ns.top_band
    if getattr(ns, "margins", None):
        parts = [float(x.strip()) for x in ns.margins.split(",")]
        if len(parts) == 1:
            cfg["margin_left"] = cfg["margin_right"] = cfg["margin_bottom"] = parts[0]
        elif len(parts) == 3:
            cfg["margin_left"], cfg["margin_right"], cfg["margin_bottom"] = parts
        else:
            raise ValueError("--margins must be a single number or L,R,B")
    if getattr(ns, "mark_arm", None) is not None:
        cfg["mark_length_mm"] = ns.mark_arm
    if getattr(ns, "mark_stroke", None) is not None:
        cfg["mark_stroke_mm"] = ns.mark_stroke
    if getattr(ns, "mark_buffer", None) is not None:
        cfg["mark_buffer_mm"] = ns.mark_buffer
    if getattr(ns, "no_corner_arrow", False):
        cfg["show_corner_arrow"] = False
    if getattr(ns, "shape", None):
        cfg["shape"] = ns.shape
    if getattr(ns, "kiss_cut_card", False):
        cfg["kiss_cut_card"] = True
    if getattr(ns, "no_card_trim_ticks", False):
        cfg["card_trim_ticks"] = False
    if getattr(ns, "cut_outer_card", False):
        cfg["cut_outer_card"] = True
    if getattr(ns, "outer_card_radius", None) is not None:
        cfg["outer_card_radius"] = ns.outer_card_radius
    if getattr(ns, "outer_card_inset_mm", None) is not None:
        cfg["outer_card_inset_mm"] = ns.outer_card_inset_mm
    if getattr(ns, "size", None):
        lw, lh = _parse_pair(ns.size)
        cfg["width"], cfg["height"] = lw, lh
    if getattr(ns, "corner_radius", None) is not None:
        cfg["corner_radius"] = ns.corner_radius
    if getattr(ns, "bleed", None) is not None:
        cfg["bleed"] = ns.bleed
    if getattr(ns, "gap", None) is not None:
        cfg["gap"] = ns.gap
    if getattr(ns, "pack", None):
        cfg["pack_mode"] = ns.pack
    if getattr(ns, "split", None):
        sp = ns.split.strip().lower()
        if sp == "none":
            cfg["split_mode"] = "none"
        elif sp.startswith("manual:"):
            r, c = _parse_pair(sp.split(":", 1)[1])
            cfg["split_mode"] = "manual"
            cfg["split_rows"] = int(r)
            cfg["split_cols"] = int(c)
        elif sp.startswith("box:"):
            bw, bh = _parse_pair(sp.split(":", 1)[1])
            cfg["split_mode"] = "box"
            cfg["box_w"] = bw
            cfg["box_h"] = bh
        else:
            raise ValueError("--split must be 'none', 'manual:RxC', or 'box:WxH'")
    if getattr(ns, "gutter", None) is not None:
        cfg["gutter_in"] = ns.gutter
    if getattr(ns, "box_clearance", None) is not None:
        cfg["box_clearance"] = ns.box_clearance
    if getattr(ns, "no_trim_ticks", False):
        cfg["trim_ticks"] = False
    if getattr(ns, "skip", None):
        cfg["disabled_indices"] = [int(x.strip()) for x in ns.skip.split(",") if x.strip()]
    if getattr(ns, "slot", None):
        smap = dict(cfg.get("slot_art_map") or {})
        for item in ns.slot:
            idx_s, aid = item.split("=", 1)
            resolved = _resolve_artwork_arg(api, aid.strip())
            smap[str(int(idx_s.strip()))] = resolved["id"]
        cfg["slot_art_map"] = smap
    if getattr(ns, "distribute", None):
        dist_ids = []
        for item in ns.distribute.split(","):
            tok = item.strip()
            if not tok:
                continue
            resolved = _resolve_artwork_arg(api, tok)
            dist_ids.append(resolved["id"])
        cfg["distribute_art_ids"] = dist_ids
        if dist_ids and not cfg.get("default_art_id"):
            cfg["default_art_id"] = dist_ids[0]
    if getattr(ns, "distribute_style", None):
        cfg["distribute_style"] = ns.distribute_style
    if getattr(ns, "transform", None):
        tmap = dict(cfg.get("art_transforms") or {})
        for item in ns.transform:
            aid, tr = _parse_transform(item)
            tmap[aid] = {**(tmap.get(aid) or {}), **tr}
        cfg["art_transforms"] = tmap
    if getattr(ns, "cut_lines", False):
        cfg["show_cut_lines"] = True
    if getattr(ns, "scale", None):
        sx, sy = _parse_pair(ns.scale)
        cfg["scale_x"], cfg["scale_y"] = sx, sy
    if getattr(ns, "offset_mm", None):
        ox, oy = _parse_pair(ns.offset_mm)
        cfg["offset_x_mm"], cfg["offset_y_mm"] = ox, oy
    if getattr(ns, "overcut_mm", None) is not None:
        cfg["overcut_mm"] = ns.overcut_mm
    if getattr(ns, "printer_ip", None):
        cfg["printer_ip"] = ns.printer_ip
    if getattr(ns, "printer_port", None) is not None:
        cfg["printer_port"] = ns.printer_port
    if getattr(ns, "tray", None):
        cfg["printer_media_source"] = ns.tray
    if getattr(ns, "media", None):
        cfg["printer_media_type"] = ns.media
    if getattr(ns, "quality", None):
        q = str(ns.quality).strip().lower()
        cfg["printer_quality"] = 5 if q in ("5", "high") else 4
    if getattr(ns, "copies", None) is not None:
        cfg["printer_copies"] = ns.copies
    if getattr(ns, "romeo_ip", None):
        cfg["romeo_ip"] = ns.romeo_ip
    if getattr(ns, "romeo_port", None) is not None:
        cfg["romeo_port"] = ns.romeo_port

    # Auto-size via server if --dpi was passed (or local file uploaded without explicit --size)
    should_auto_size = (
        cfg.get("default_art_id")
        and not getattr(ns, "size", None)
        and (getattr(ns, "dpi", None) is not None or (uploaded_art is not None and "width" not in cfg))
    )
    if should_auto_size:
        auto_req = {
            "art_id": cfg["default_art_id"],
            "dpi": float(getattr(ns, "dpi", None) or 300.0),
        }
        for k in (
            "shape", "sheet_w", "sheet_h", "top_band", "margin_left", "margin_right",
            "margin_bottom", "mark_buffer_mm", "bleed", "gap", "corner_radius",
            "split_mode", "split_rows", "split_cols", "gutter_in", "box_w", "box_h", "box_clearance",
        ):
            if k in cfg:
                auto_req[k] = cfg[k]
        sized = api.json_req("POST", "/api/layout/auto-size", auto_req)
        rec = sized["recommended_config"]
        cfg["shape"] = rec["shape"]
        cfg["width"] = rec["width"]
        cfg["height"] = rec["height"]
        cfg.setdefault("pack_mode", "auto")

    if getattr(ns, "trace_mode", None) and cfg.get("default_art_id"):
        tr = api.json_req(
            "POST",
            "/api/contour/trace",
            {
                "art_id": cfg["default_art_id"],
                "mode": ns.trace_mode,
                "threshold": int(getattr(ns, "trace_threshold", 120)),
                "offset_mm": float(getattr(ns, "trace_offset_mm", -0.3)),
                "smoothing": float(getattr(ns, "trace_smoothing", 1.0)),
                "label_w_in": float(cfg.get("width") or 4.0),
                "label_h_in": float(cfg.get("height") or 4.5),
            },
        )
        cfg["shape"] = "custom"
        cfg["custom_contours"] = tr["contours"]

    return cfg


def _emit(data: Any, as_json: bool) -> None:
    if as_json or isinstance(data, (dict, list)):
        print(json.dumps(data, indent=2))
    else:
        print(data)


def _parse_kv_value(val: str) -> Any:
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    try:
        return int(val)
    except ValueError:
        pass
    try:
        return float(val)
    except ValueError:
        pass
    return val


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pxl",
        description="PXL Print & Cut CLI — design, preview, export, print, and cut labels from terminal or LLM agents.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("PXL_URL", "http://127.0.0.1:8120").strip(),
        help="PXL Print & Cut server URL (default $PXL_URL or http://127.0.0.1:8120).",
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Always output raw JSON.")
    parser.add_argument("--insecure", action="store_true", help="Skip TLS verification.")

    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show server, printer, cutter, queue, and artworks status.")

    p_disc = sub.add_parser("discover", help="Scan LAN for IPP printers and Siser cutters.")
    p_disc.add_argument("--subnet", help="Optional CIDR hint (e.g. 192.168.8.0/24).")

    # settings
    p_set = sub.add_parser("settings", help="Read or update persistent defaults.")
    sub_set = p_set.add_subparsers(dest="settings_cmd", required=True)
    sub_set.add_parser("get", help="Print current saved defaults.")
    p_set_u = sub_set.add_parser("set", help="Update one or more key=value defaults.")
    p_set_u.add_argument("pairs", nargs="+", help="key=value pairs (e.g. artwork_dpi=300 top_band=0.85).")

    # artworks
    p_art = sub.add_parser("artworks", help="Manage uploaded artworks.")
    sub_art = p_art.add_subparsers(dest="art_cmd", required=True)
    sub_art.add_parser("list", help="List uploaded artworks.")
    p_art_up = sub_art.add_parser("upload", help="Upload a PNG/JPG/WebP/PDF/.AI file.")
    p_art_up.add_argument("file", help="Path to local file.")
    p_art_del = sub_art.add_parser("delete", help="Delete an artwork by ID.")
    p_art_del.add_argument("art_id")

    # auto-size
    p_auto = sub.add_parser("auto-size", help="Auto-size an artwork at 300 DPI (or custom DPI) & maximize sheet yield.")
    p_auto.add_argument("art", help="Artwork ID or local file path.")
    _add_design_flags(p_auto)

    # layout
    p_lay = sub.add_parser("layout", help="Compute sheet layout, yield, mark box, and slots.")
    _add_design_flags(p_lay)

    # preview
    p_prev = sub.add_parser("preview", help="Render visual PNG preview of a sheet.")
    _add_design_flags(p_prev)
    p_prev.add_argument("-o", "--output", required=True, help="Output PNG path.")
    p_prev.add_argument("--preview-dpi", type=int, default=96, help="Preview DPI (36-200, default 96).")
    p_prev.add_argument("--no-overlays", action="store_true", help="Hide roller band / split overlays.")
    p_prev.add_argument("--no-slot-numbers", action="store_true", help="Hide #slot index labels.")

    # export
    p_exp = sub.add_parser("export", help="Export exact 1:1 PRINT.pdf and/or Siser CUT.plt.")
    _add_design_flags(p_exp)
    p_exp.add_argument("--pdf", help="Output path for PRINT.pdf.")
    p_exp.add_argument("--plt", help="Output path for CUT.plt.")

    # print
    p_prt = sub.add_parser("print", help="Queue a direct 1:1 print job on the LAN printer.")
    _add_design_flags(p_prt)
    p_prt.add_argument("--project", help="Saved Library project ID to print instead of inline layout.")
    p_prt.add_argument("--wait", action="store_true", help="Wait until streaming completes or errors.")
    p_prt.add_argument("--wait-timeout", type=float, default=300.0, help="Wait timeout in seconds (default 300).")

    # queue
    p_q = sub.add_parser("queue", help="Inspect or manage the FIFO print queue.")
    sub_q = p_q.add_subparsers(dest="queue_cmd", required=True)
    sub_q.add_parser("list", help="Show active, queued, and recent print jobs.")
    p_qs = sub_q.add_parser("status", help="Inspect a single print job token.")
    p_qs.add_argument("token")
    p_qc = sub_q.add_parser("cancel", help="Cancel a queued print job.")
    p_qc.add_argument("token")
    sub_q.add_parser("clear", help="Clear completed/failed/cancelled history.")

    # cut
    p_cut = sub.add_parser("cut", help="Stream HPGL cut contours straight to Siser Romeo/Juliet over Wi-Fi.")
    _add_design_flags(p_cut)
    p_cut.add_argument("--project", help="Saved Library project ID to cut instead of inline layout.")

    # projects
    p_proj = sub.add_parser("projects", help="Manage the SQLite Project Library.")
    sub_proj = p_proj.add_subparsers(dest="proj_cmd", required=True)
    p_pl = sub_proj.add_parser("list", help="List saved projects.")
    p_pl.add_argument("--folder")
    p_pl.add_argument("--tag")
    p_pl.add_argument("-q", "--query")
    p_pg = sub_proj.add_parser("get", help="Get full project JSON by ID.")
    p_pg.add_argument("project_id")
    p_ps = sub_proj.add_parser("save", help="Save or update a project in the Library.")
    p_ps.add_argument("--project-name", required=True, help="Project display name.")
    p_ps.add_argument("--project-id", help="Existing project ID to update.")
    p_ps.add_argument("--folder", default="General")
    p_ps.add_argument("--tags", default="", help="Comma-separated tags.")
    p_ps.add_argument("--notes", default="")
    _add_design_flags(p_ps)
    p_pd = sub_proj.add_parser("delete", help="Delete a saved project by ID.")
    p_pd.add_argument("project_id")

    # mcp
    sub.add_parser("mcp", help="Run the stdio MCP server connected to --url.")

    ns = parser.parse_args(argv)

    if ns.cmd == "mcp":
        run_stdio_server(remote_url=ns.url, insecure=ns.insecure)
        return 0

    api = _RemoteBackend(ns.url, insecure=ns.insecure)

    try:
        if ns.cmd == "status":
            data = {
                "server": api.json_req("GET", "/health"),
                "settings": api.json_req("GET", "/api/settings"),
                "printer": api.json_req("GET", "/api/printer/status"),
                "cutter": api.json_req("GET", "/api/romeo/status"),
                "queue": api.json_req("GET", "/api/printer/queue"),
                "artworks": api.json_req("GET", "/api/artworks"),
            }
            _emit(data, ns.as_json)
            return 0

        if ns.cmd == "discover":
            body = {"subnet": ns.subnet} if ns.subnet else {}
            _emit(api.json_req("POST", "/api/discover", body, timeout=30.0), ns.as_json)
            return 0

        if ns.cmd == "settings":
            if ns.settings_cmd == "get":
                _emit(api.json_req("GET", "/api/settings"), ns.as_json)
            else:
                updates = {}
                for pair in ns.pairs:
                    if "=" not in pair:
                        raise ValueError(f"Expected key=value, got: {pair}")
                    k, v = pair.split("=", 1)
                    updates[k.strip()] = _parse_kv_value(v.strip())
                _emit(api.json_req("POST", "/api/settings", updates), ns.as_json)
            return 0

        if ns.cmd == "artworks":
            if ns.art_cmd == "list":
                _emit(api.json_req("GET", "/api/artworks"), ns.as_json)
            elif ns.art_cmd == "upload":
                p = Path(ns.file).expanduser().resolve()
                b64 = base64.b64encode(p.read_bytes()).decode("ascii")
                _emit(api.json_req("POST", "/api/artworks/base64", {"filename": p.name, "content_base64": b64}), ns.as_json)
            elif ns.art_cmd == "delete":
                _emit(api.json_req("DELETE", f"/api/artworks/{urllib.parse.quote(ns.art_id)}"), ns.as_json)
            return 0

        if ns.cmd == "auto-size":
            art = _resolve_artwork_arg(api, ns.art)
            ns_copy = argparse.Namespace(**vars(ns))
            ns_copy.art = art["id"]
            cfg = _build_job_config(api, ns_copy)
            auto_req = {"art_id": art["id"], "dpi": float(ns.dpi or 300.0)}
            for k in (
                "shape", "sheet_w", "sheet_h", "top_band", "margin_left", "margin_right",
                "margin_bottom", "mark_buffer_mm", "bleed", "gap", "corner_radius",
                "split_mode", "split_rows", "split_cols", "gutter_in", "box_w", "box_h", "box_clearance",
            ):
                if k in cfg:
                    auto_req[k] = cfg[k]
            _emit(api.json_req("POST", "/api/layout/auto-size", auto_req), ns.as_json)
            return 0

        if ns.cmd == "layout":
            cfg = _build_job_config(api, ns)
            _emit(api.json_req("POST", "/api/layout", cfg), ns.as_json)
            return 0

        if ns.cmd == "preview":
            cfg = _build_job_config(api, ns)
            payload = {
                **cfg,
                "dpi": ns.preview_dpi,
                "show_overlays": not ns.no_overlays,
                "show_slot_numbers": not ns.no_slot_numbers,
                "show_cut_lines": bool(cfg.get("show_cut_lines", True)),
            }
            hdrs, png = api.bytes_req("POST", "/api/preview/png", payload)
            out_p = Path(ns.output).expanduser().resolve()
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_bytes(png)
            _emit(
                {
                    "ok": True,
                    "path": str(out_p),
                    "bytes": len(png),
                    "active_labels": int(hdrs.get("x-pxl-active-labels", "0")),
                    "pack_mode": hdrs.get("x-pxl-pack-mode", ""),
                    "mark_box_in": hdrs.get("x-pxl-mark-box", ""),
                },
                ns.as_json,
            )
            return 0

        if ns.cmd == "export":
            if not ns.pdf and not ns.plt:
                raise ValueError("Specify at least one of --pdf or --plt.")
            cfg = _build_job_config(api, ns)
            out: Dict[str, Any] = {"ok": True, "files": {}}
            if ns.pdf:
                _, pdf_bytes = api.bytes_req("POST", "/api/export/pdf", cfg)
                p = Path(ns.pdf).expanduser().resolve()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(pdf_bytes)
                out["files"]["pdf"] = {"path": str(p), "bytes": len(pdf_bytes)}
            if ns.plt:
                _, plt_bytes = api.bytes_req("POST", "/api/export/plt", cfg)
                p = Path(ns.plt).expanduser().resolve()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(plt_bytes)
                out["files"]["plt"] = {"path": str(p), "bytes": len(plt_bytes)}
            _emit(out, ns.as_json)
            return 0

        if ns.cmd == "print":
            cfg = _build_job_config(api, ns)
            if ns.project:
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
                qstr = ("?" + urllib.parse.urlencode(qs)) if qs else ""
                res = api.json_req("POST", f"/api/projects/{urllib.parse.quote(ns.project)}/print{qstr}")
            else:
                res = api.json_req("POST", "/api/printer/print", cfg)

            if ns.wait and res.get("job_token"):
                tok = str(res["job_token"])
                deadline = time.monotonic() + float(ns.wait_timeout)
                while time.monotonic() < deadline:
                    job = api.json_req("GET", f"/api/printer/job/{urllib.parse.quote(tok)}")
                    if not ns.as_json:
                        sys.stderr.write(f"\r[{job.get('progress', 0):3d}%] {job.get('message', '')}   ")
                        sys.stderr.flush()
                    if job.get("status") not in ("queued", "running"):
                        if not ns.as_json:
                            sys.stderr.write("\n")
                        res["final_job"] = job
                        break
                    time.sleep(0.8)
            _emit(res, ns.as_json)
            return 0

        if ns.cmd == "queue":
            if ns.queue_cmd == "list":
                _emit(api.json_req("GET", "/api/printer/queue"), ns.as_json)
            elif ns.queue_cmd == "status":
                _emit(api.json_req("GET", f"/api/printer/job/{urllib.parse.quote(ns.token)}"), ns.as_json)
            elif ns.queue_cmd == "cancel":
                _emit(api.json_req("DELETE", f"/api/printer/job/{urllib.parse.quote(ns.token)}"), ns.as_json)
            elif ns.queue_cmd == "clear":
                _emit(api.json_req("DELETE", "/api/printer/queue/completed"), ns.as_json)
            return 0

        if ns.cmd == "cut":
            cfg = _build_job_config(api, ns)
            if ns.project:
                qs = {}
                if cfg.get("romeo_ip"):
                    qs["ip"] = str(cfg["romeo_ip"])
                if cfg.get("romeo_port"):
                    qs["port"] = str(cfg["romeo_port"])
                qstr = ("?" + urllib.parse.urlencode(qs)) if qs else ""
                res = api.json_req("POST", f"/api/projects/{urllib.parse.quote(ns.project)}/cut{qstr}")
            else:
                res = api.json_req("POST", "/api/romeo/cut", cfg)
            _emit(res, ns.as_json)
            return 0

        if ns.cmd == "projects":
            if ns.proj_cmd == "list":
                params = {k: v for k, v in (("folder", ns.folder), ("tag", ns.tag), ("q", ns.query)) if v}
                qstr = ("?" + urllib.parse.urlencode(params)) if params else ""
                _emit(api.json_req("GET", f"/api/projects{qstr}"), ns.as_json)
            elif ns.proj_cmd == "get":
                _emit(api.json_req("GET", f"/api/projects/{urllib.parse.quote(ns.project_id)}"), ns.as_json)
            elif ns.proj_cmd == "save":
                cfg = _build_job_config(api, ns)
                tags = [t.strip() for t in (ns.tags or "").split(",") if t.strip()]
                payload = {
                    "id": ns.project_id,
                    "name": ns.project_name,
                    "folder": ns.folder,
                    "tags": tags,
                    "notes": ns.notes,
                    "config": cfg,
                }
                _emit(api.json_req("POST", "/api/projects", payload), ns.as_json)
            elif ns.proj_cmd == "delete":
                _emit(api.json_req("DELETE", f"/api/projects/{urllib.parse.quote(ns.project_id)}"), ns.as_json)
            return 0

        return 1
    except Exception as exc:
        err = {"ok": False, "error": str(exc)}
        if ns.as_json:
            print(json.dumps(err, indent=2))
        else:
            sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
