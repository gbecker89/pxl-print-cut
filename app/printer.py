"""Direct IPPS (IPP over TLS) & PWG Raster 5102.4 client for LAN printers (e.g. Epson ET-8550)."""

from __future__ import annotations

import http.client
import ipaddress
import logging
import socket
import ssl
import struct
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

import fitz  # PyMuPDF

logger = logging.getLogger(__name__)


class PrinterBusyError(RuntimeError):
    """Raised when an IPP printer returns 0x0507 (server-error-busy)."""


class PrintJobCancelledError(RuntimeError):
    """Raised when a queued or waiting print job is cancelled by the user."""

# PWG Raster header layout matching cups_page_header2_t (exact 1796 bytes, big-endian 'RaS2')
# 4 x 64s (256) + 25 x I (100) + 13 x I (52) + 7 x f (28) + 16 x I (64) + 16 x f (64)
# + 16 x 64s (1024) + 3 x 64s (192) = 1780? Let's count carefully from raster.h!
# Wait: let's count exact fields in cups_page_header2_t:
# 4 strings (4*64 = 256)
# AdvanceDistance(1), AdvanceMedia(1), Collate(1), CutMedia(1), Duplex(1),
# HWResolution[2](2), ImagingBoundingBox[4](4), InsertSheet(1), Jog(1), LeadingEdge(1),
# Margins[2](2), ManualFeed(1), MediaPosition(1), MediaWeight(1), MirrorPrint(1),
# NegativePrint(1), NumCopies(1), Orientation(1), OutputFaceUp(1), PageSize[2](2),
# Separations(1), TraySwitch(1), Tumble(1) => 29 uint32 (116 bytes) -> offset 372
# cupsWidth(1), cupsHeight(1), cupsMediaType(1), cupsBitsPerColor(1), cupsBitsPerPixel(1),
# cupsBytesPerLine(1), cupsColorOrder(1), cupsColorSpace(1), cupsCompression(1),
# cupsRowCount(1), cupsRowFeed(1), cupsRowStep(1), cupsNumColors(1) => 13 uint32 (52 bytes) -> offset 424
# cupsBorderlessScalingFactor(1), cupsPageSize[2](2), cupsImagingBBox[4](4) => 7 float (28 bytes) -> offset 452
# cupsInteger[16](64) -> offset 516
# cupsReal[16](64) -> offset 580
# cupsString[16][64](1024) -> offset 1604
# cupsMarkerType[64](64), cupsRenderingIntent[64](64), cupsPageSizeName[64](64) -> offset 1796! EXACT!

PWG_HEADER_FMT = ">4s"  # sync handled separately
CUPS_HEADER2_FMT = ">64s64s64s64s29I13I7f16I16f1024s64s64s64s"
assert struct.calcsize(CUPS_HEADER2_FMT) == 1796

CUPS_CSPACE_SRGB = 19
IPP_STATES = {3: "Idle", 4: "Printing", 5: "Stopped"}

MEDIA_TYPE_LABELS = [
    ("photographic-glossy", "Photo Glossy Paper"),
    ("photographic-matte", "Photo Matte / Presentation"),
    ("photographic-semi-gloss", "Semi-Gloss Photo"),
    ("photographic-high-gloss", "Ultra Premium Glossy"),
    ("com.epson-luster", "Epson Luster"),
    ("stationery-coated", "Coated / Matte Vinyl"),
    ("stationery", "Plain Paper"),
]

MEDIA_SOURCE_LABELS = [
    ("rear", "Rear Tray"),
    ("auto", "Auto Select"),
    ("main", "Main Cassette"),
    ("photo", "Photo Tray"),
    ("manual", "Rear Manual Slot"),
]


def validate_printer_host(host: str) -> str:
    host = host.strip()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("Printer IP must be a valid private IPv4 address.") from exc
    if not (ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")):
        raise ValueError("Refusing to connect to a non-private printer IP.")
    return str(ip)


def _ipp_attr(tag: int, name: str, val: bytes) -> bytes:
    nb = name.encode("utf-8")
    return struct.pack(">BH", tag, len(nb)) + nb + struct.pack(">H", len(val)) + val


def _ipp_str(tag: int, name: str, val: str) -> bytes:
    return _ipp_attr(tag, name, val.encode("utf-8"))


def _ipp_int(tag: int, name: str, val: int) -> bytes:
    return _ipp_attr(tag, name, struct.pack(">i", val))


def _ipp_collection(name: str, members: List[Tuple[int, str, bytes]]) -> bytes:
    out = _ipp_attr(0x34, name, b"")  # begCollection
    for mtag, mname, mval in members:
        out += _ipp_str(0x4A, "", mname)  # memberAttrName
        out += _ipp_attr(mtag, "", mval)
    out += _ipp_attr(0x37, "", b"")  # endCollection
    return out


def _configure_stream_socket(sock: Optional[socket.socket]) -> None:
    """Tune socket for long-lived, backpressured LAN printer streaming."""
    if sock is None:
        return
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass
    # Keep send buffer modest (128 KB) so progress tracks printer intake closely
    # and the printer drains chunks smoothly without large kernel stalls.
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 131072)
    except OSError:
        pass
    for opt_name, val in (
        ("TCP_KEEPIDLE", 30),
        ("TCP_KEEPINTVL", 10),
        ("TCP_KEEPCNT", 6),
    ):
        opt = getattr(socket, opt_name, None)
        if opt is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, opt, val)
            except OSError:
                pass


def _ipp_post(ip: str, port: int, path: str, body: bytes, timeout: float = 10.0) -> bytes:
    """Short-request IPP POST (used for read-only attribute probes)."""
    ctx = ssl._create_unverified_context()
    path = path if path.startswith("/") else "/" + path
    url = f"https://{ip}:{port}{path}"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/ipp"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as resp:
            return resp.read()
    except (ssl.SSLError, urllib.error.URLError) as exc:
        # Only fall back to plain HTTP IPP if TLS itself isn't supported; never mask timeouts
        if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError):
            raise
        http_url = f"http://{ip}:{port}{path}"
        req2 = urllib.request.Request(
            http_url,
            data=body,
            headers={"Content-Type": "application/ipp"},
            method="POST",
        )
        with urllib.request.urlopen(req2, timeout=timeout) as resp:
            return resp.read()


def _ipp_post_stream(
    ip: str,
    port: int,
    path: str,
    ipp_header: bytes,
    doc_payload: bytes,
    timeout: float = 600.0,
    chunk_size: int = 32768,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> bytes:
    """Stream an IPP Print-Job request over IPPS (TLS) with plain-HTTP fallback on handshake only.

    Inkjet printers like the Epson ET-8550 have small receive buffers and TCP-backpressure
    the upload socket in real time as the printhead advances (a High Quality 13x19 sheet can
    take 2–4+ minutes). Streaming in 32 KB chunks with a generous 600s socket timeout and
    TCP keepalive prevents mid-page EOF truncation, and avoids duplicating doc_payload in RAM.
    """
    path = path if path.startswith("/") else "/" + path
    total_doc = len(doc_payload)
    total_len = len(ipp_header) + total_doc

    conn: Optional[http.client.HTTPConnection] = None
    ctx = ssl._create_unverified_context()
    try:
        tls_conn = http.client.HTTPSConnection(ip, port, timeout=timeout, context=ctx)
        tls_conn.connect()
        conn = tls_conn
    except (ssl.SSLError, ConnectionResetError, ConnectionAbortedError, OSError) as tls_exc:
        # TLS handshake failed before any bytes were sent — try plain HTTP IPP
        logger.info("IPPS TLS connect to %s:%s failed (%s); trying plain HTTP IPP", ip, port, tls_exc)
        plain_conn = http.client.HTTPConnection(ip, port, timeout=timeout)
        plain_conn.connect()
        conn = plain_conn

    try:
        _configure_stream_socket(conn.sock)
        conn.putrequest("POST", path)
        conn.putheader("Content-Type", "application/ipp")
        conn.putheader("Content-Length", str(total_len))
        conn.putheader("Connection", "close")
        conn.endheaders()

        conn.send(ipp_header)

        mv = memoryview(doc_payload)
        sent = 0
        if progress_cb:
            progress_cb(0, total_doc)
        while sent < total_doc:
            end = min(sent + chunk_size, total_doc)
            conn.send(mv[sent:end])
            sent = end
            if progress_cb:
                progress_cb(sent, total_doc)

        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"Printer HTTP {resp.status} {resp.reason}")
        return raw
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _parse_ipp_response(raw: bytes) -> Tuple[int, Dict[str, List[Any]]]:
    if len(raw) < 8:
        raise ValueError("Truncated IPP response.")
    _, _, status, _ = struct.unpack(">BBHI", raw[:8])
    i = 8
    cur_name: Optional[str] = None
    attrs: Dict[str, List[Any]] = {}
    while i < len(raw):
        tag = raw[i]
        i += 1
        if tag == 0x03:
            break
        if tag < 0x10:
            continue
        if i + 2 > len(raw):
            break
        nlen = struct.unpack(">H", raw[i : i + 2])[0]
        i += 2
        name = raw[i : i + nlen].decode("utf-8", errors="replace")
        i += nlen
        if i + 2 > len(raw):
            break
        vlen = struct.unpack(">H", raw[i : i + 2])[0]
        i += 2
        val_raw = raw[i : i + vlen]
        i += vlen
        if name:
            cur_name = name
        if tag in (0x21, 0x23) and vlen == 4:
            val: Any = struct.unpack(">i", val_raw)[0]
        elif tag == 0x22 and vlen == 1:
            val = bool(val_raw[0])
        elif tag == 0x32 and vlen == 9:
            rx, ry, u = struct.unpack(">iiB", val_raw)
            val = f"{rx}x{ry} {'dpi' if u == 3 else 'dpcm'}"
        elif tag == 0x33 and vlen == 8:
            val = struct.unpack(">ii", val_raw)
        else:
            val = val_raw.decode("utf-8", errors="replace")
        if cur_name:
            attrs.setdefault(cur_name, []).append(val)
    return status, attrs


def probe_printer(host: str, port: int = 631, path: str = "/ipp/print", timeout: float = 3.0) -> Dict[str, Any]:
    """Read-only IPPS Get-Printer-Attributes query."""
    ip = validate_printer_host(host)
    uri = f"ipps://{ip}:{port}{path}"
    body = struct.pack(">BBHI", 2, 0, 0x000B, 1) + b"\x01"
    body += _ipp_str(0x47, "attributes-charset", "utf-8")
    body += _ipp_str(0x48, "attributes-natural-language", "en")
    body += _ipp_str(0x45, "printer-uri", uri)
    for req in (
        "printer-state",
        "printer-state-reasons",
        "printer-make-and-model",
        "document-format-supported",
        "media-source-supported",
        "media-type-supported",
        "print-quality-supported",
        "pwg-raster-document-resolution-supported",
    ):
        body += _ipp_str(0x44, "requested-attributes", req)
    body += b"\x03"

    t0 = time.monotonic()
    try:
        raw = _ipp_post(ip, port, path, body, timeout=timeout)
        status, attrs = _parse_ipp_response(raw)
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        state_code = attrs.get("printer-state", [3])[0]
        reasons = [r for r in attrs.get("printer-state-reasons", []) if r != "none"]
        formats = attrs.get("document-format-supported", [])
        pwg_res = attrs.get("pwg-raster-document-resolution-supported", [])
        # Extract integer DPI from e.g. '360x360 dpi' or '300x300 dpi'
        dpi = 300
        for rstr in pwg_res:
            try:
                val = int(str(rstr).split("x")[0])
                if 150 <= val <= 720:
                    dpi = val
                    break
            except Exception:
                pass
        return {
            "online": status < 0x0400,
            "host": ip,
            "port": port,
            "model": attrs.get("printer-make-and-model", ["IPP Printer"])[0],
            "state": IPP_STATES.get(state_code, "Ready"),
            "reasons": reasons,
            "formats": formats,
            "supports_pdf": "application/pdf" in formats,
            "pwg_dpi": dpi,
            "media_sources": attrs.get("media-source-supported", []),
            "media_types": attrs.get("media-type-supported", []),
            "latency_ms": ms,
        }
    except Exception as exc:
        return {
            "online": False,
            "host": ip,
            "port": port,
            "error": str(exc),
        }


def _pack_pwg_scanline_rgb(line: bytes, width_px: int) -> bytes:
    """Encode one 24-bit sRGB scanline using PWG 5102.4 PackBits pixel RLE.

    PWG 5102.4 Section 4.3:
      0..127 (n): repeat the next 1 pixel (3 bytes) n+1 times (1..128)
      129..255 (257-c): copy the next c literal pixels (2..128)
    """
    out = bytearray()
    mv = memoryview(line)
    i = 0
    while i < width_px:
        # Check for a run of identical 3-byte pixels
        p0 = mv[i * 3 : i * 3 + 3]
        run = 1
        while run < 128 and (i + run) < width_px and mv[(i + run) * 3 : (i + run) * 3 + 3] == p0:
            run += 1

        if run >= 2 or i + 1 == width_px:
            out.append(run - 1)
            out.extend(p0)
            i += run
            continue

        # Collect literal non-repeating pixels (2..128)
        lit_start = i
        i += 1
        while (i - lit_start) < 128 and i < width_px:
            # Stop literal run if the next 2+ pixels repeat
            if (i + 1) < width_px and mv[i * 3 : i * 3 + 3] == mv[(i + 1) * 3 : (i + 1) * 3 + 3]:
                break
            i += 1
        lit_len = i - lit_start
        if lit_len == 1:
            out.append(0)
            out.extend(mv[lit_start * 3 : lit_start * 3 + 3])
        else:
            out.append(257 - lit_len)
            out.extend(mv[lit_start * 3 : i * 3])
    return bytes(out)


def pdf_to_pwg_raster(
    pdf_bytes: bytes,
    sheet_w_in: float,
    sheet_h_in: float,
    dpi: int = 360,
    media_type: str = "photographic-glossy",
    media_position: int = 0,
    print_quality: int = 4,
    progress_cb: Optional[Callable[[int, int], None]] = None,
) -> Tuple[bytes, int, int, float, float]:
    """Render a 1-page PDF at exact physical DPI into a PWG 5102.4 RaS2 sRGB raster stream.

    If sheet_w_in > sheet_h_in (landscape, e.g. 11" x 8.5"), rotates 90 deg CCW so paper
    feeds short-edge-first (portrait) matching standard Epson feed orientation.
    Returns (pwg_bytes, width_px, height_px, feed_w_in, feed_h_in).
    """
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        page = doc[0]
        rotate_90 = sheet_w_in > sheet_h_in
        mat = fitz.Matrix(dpi / 72.0, dpi / 72.0)
        if rotate_90:
            mat = mat.prerotate(90)
        pix = page.get_pixmap(matrix=mat, colorspace=fitz.csRGB, alpha=False)
        width_px = pix.width
        height_px = pix.height
        raw_rgb = pix.samples  # tightly packed RGB bytes (width_px * height_px * 3)
        del pix
    finally:
        doc.close()

    feed_w_in = sheet_h_in if rotate_90 else sheet_w_in
    feed_h_in = sheet_w_in if rotate_90 else sheet_h_in
    page_w_pt = feed_w_in * 72.0
    page_h_pt = feed_h_in * 72.0
    bytes_per_line = width_px * 3

    def pad64(s: str) -> bytes:
        return s.encode("utf-8")[:63].ljust(64, b"\x00")

    # Build 1796-byte PWG Raster v2 header
    uints_29 = [
        0,                  # AdvanceDistance
        0,                  # AdvanceMedia
        0,                  # Collate
        0,                  # CutMedia
        0,                  # Duplex
        dpi, dpi,           # HWResolution[2]
        0, 0, int(round(page_w_pt)), int(round(page_h_pt)),  # ImagingBoundingBox[4]
        0,                  # InsertSheet
        0,                  # Jog
        0,                  # LeadingEdge
        0, 0,               # Margins[2]
        0,                  # ManualFeed
        media_position,     # MediaPosition
        0,                  # MediaWeight
        0,                  # MirrorPrint
        0,                  # NegativePrint
        1,                  # NumCopies (copies handled at IPP job level)
        0,                  # Orientation
        0,                  # OutputFaceUp
        int(round(page_w_pt)), int(round(page_h_pt)),  # PageSize[2]
        0,                  # Separations
        0,                  # TraySwitch
        0,                  # Tumble
    ]
    cups_13 = [
        width_px,           # cupsWidth
        height_px,          # cupsHeight
        0,                  # cupsMediaType
        8,                  # cupsBitsPerColor
        24,                 # cupsBitsPerPixel
        bytes_per_line,     # cupsBytesPerLine
        0,                  # cupsColorOrder (0 = Chunked)
        CUPS_CSPACE_SRGB,   # cupsColorSpace (19 = sRGB)
        0,                  # cupsCompression
        0,                  # cupsRowCount
        0,                  # cupsRowFeed
        0,                  # cupsRowStep
        3,                  # cupsNumColors
    ]
    floats_7 = [
        1.0,                # cupsBorderlessScalingFactor
        page_w_pt, page_h_pt,
        0.0, 0.0, page_w_pt, page_h_pt,
    ]
    cups_int_16 = [0] * 16
    cups_int_16[0] = 1  # TotalPageCount = 1
    cups_int_16[1] = 1  # CrossFeedTransform = 1 (normal)
    cups_int_16[2] = 1  # FeedTransform = 1 (normal)
    cups_int_16[8] = print_quality  # PWG 5102.4 Table 6: PrintQuality (4=normal, 5=high)
    cups_real_16 = [0.0] * 16

    header = struct.pack(
        CUPS_HEADER2_FMT,
        pad64("PwgRaster"),         # MediaClass (PWG 5102.4 requires "PwgRaster")
        pad64(""),                  # MediaColor
        pad64(media_type),          # MediaType
        pad64(""),                  # OutputType
        *uints_29,
        *cups_13,
        *floats_7,
        *cups_int_16,
        *cups_real_16,
        b"\x00" * 1024,             # cupsString[16][64]
        pad64(""),                  # cupsMarkerType
        pad64("relative-colorimetric"),  # cupsRenderingIntent
        pad64(""),                  # cupsPageSizeName
    )

    out = bytearray(b"RaS2")
    out.extend(header)

    # Encode scanlines with vertical repeat coalescing (huge compression win on white margins!)
    y = 0
    step_report = max(1, height_px // 20)
    next_report = step_report
    while y < height_px:
        start = y * bytes_per_line
        line = raw_rgb[start : start + bytes_per_line]
        repeat = 1
        while repeat < 256 and (y + repeat) < height_px:
            nxt_start = (y + repeat) * bytes_per_line
            if raw_rgb[nxt_start : nxt_start + bytes_per_line] != line:
                break
            repeat += 1
        out.append(repeat - 1)
        out.extend(_pack_pwg_scanline_rgb(line, width_px))
        y += repeat
        if progress_cb and y >= next_report:
            progress_cb(y, height_px)
            next_report = y + step_report

    del raw_rgb
    if progress_cb:
        progress_cb(height_px, height_px)

    return bytes(out), width_px, height_px, feed_w_in, feed_h_in


def _probe_format_max_copies(
    ip: str,
    port: int,
    path: str,
    doc_format: str,
    timeout: float = 3.0,
) -> int:
    """Query copies-supported specifically for the chosen document-format.

    Inkjet PWG Raster printers (like the Epson ET-8550) report copies-supported=(1, 99)
    globally for JPEG/ESC-PR, but (1, 1) when document-format=image/pwg-raster because
    they stream scanlines without a full-page RAM buffer.
    """
    default_max = 1 if doc_format == "image/pwg-raster" else 99
    uri = f"ipps://{ip}:{port}{path}"
    body = struct.pack(">BBHI", 2, 0, 0x000B, 1) + b"\x01"
    body += _ipp_str(0x47, "attributes-charset", "utf-8")
    body += _ipp_str(0x48, "attributes-natural-language", "en")
    body += _ipp_str(0x45, "printer-uri", uri)
    body += _ipp_str(0x49, "document-format", doc_format)
    body += _ipp_str(0x44, "requested-attributes", "copies-supported")
    body += b"\x03"
    try:
        raw = _ipp_post(ip, port, path, body, timeout=timeout)
        status, attrs = _parse_ipp_response(raw)
        if status >= 0x0400:
            return default_max
        cs = attrs.get("copies-supported")
        if not cs:
            return default_max
        first = cs[0]
        if isinstance(first, tuple) and len(first) == 2:
            return max(1, int(first[1]))
        if isinstance(first, int):
            return max(1, first)
        return default_max
    except Exception:
        return default_max


def _media_keyword_for_size(w_in: float, h_in: float) -> Optional[str]:
    pair = (round(min(w_in, h_in), 2), round(max(w_in, h_in), 2))
    known = {
        (8.5, 11.0): "na_letter_8.5x11in",
        (11.0, 17.0): "na_ledger_11x17in",
        (13.0, 19.0): "na_super-b_13x19in",
        (4.0, 6.0): "na_index-4x6_4x6in",
        (5.0, 7.0): "na_5x7_5x7in",
        (8.5, 14.0): "na_legal_8.5x14in",
        (11.0, 14.0): "na_edp_11x14in",
    }
    return known.get(pair)


def print_pdf_to_ipp(
    host: str,
    port: int,
    pdf_bytes: bytes,
    sheet_w_in: float,
    sheet_h_in: float,
    job_name: str = "Romeo Sheet",
    media_source: str = "rear",
    media_type: str = "photographic-glossy",
    print_quality: int = 4,
    copies: int = 1,
    path: str = "/ipp/print",
    progress_cb: Optional[Callable[[str, int, str, int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    max_busy_wait_s: float = 600.0,
) -> Dict[str, Any]:
    """Submit exact 1:1 print job to any IPP/AirPrint printer (auto PDF or native-DPI PWG Raster)."""
    ip = validate_printer_host(host)
    copies = max(1, min(50, int(copies)))
    print_quality = 5 if int(print_quality) >= 5 else 4

    def check_cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PrintJobCancelledError("Print job cancelled before streaming.")

    def report(stage: str, pct: int, msg: str, sent: int = 0, total: int = 0) -> None:
        if progress_cb:
            progress_cb(stage, max(0, min(100, int(pct))), msg, sent, total)

    t0 = time.monotonic()
    check_cancelled()
    report("probing", 3, f"Checking printer {ip}…")
    caps = probe_printer(ip, port, path=path, timeout=4.0)
    use_pdf = bool(caps.get("supports_pdf")) and not (sheet_w_in > sheet_h_in)
    dpi = int(caps.get("pwg_dpi") or 360)
    short_model = str(caps.get("model") or ip).replace("EPSON ", "").replace(" Series", "")

    if use_pdf:
        doc_format = "application/pdf"
        doc_payload = pdf_bytes
        feed_w_in, feed_h_in = sheet_w_in, sheet_h_in
        raster_info = "vector PDF"
        report("rasterizing", 20, "Prepared vector PDF…", 0, len(doc_payload))
    else:
        doc_format = "image/pwg-raster"
        report("rasterizing", 5, f"Rasterizing {sheet_w_in:g}×{sheet_h_in:g}\" sheet at {dpi} DPI…")

        def _on_raster(done_rows: int, total_rows: int) -> None:
            check_cancelled()
            pct = 5 + int((done_rows / max(1, total_rows)) * 20)
            report("rasterizing", pct, f"Rasterizing {dpi} DPI ({int(done_rows * 100 / max(1, total_rows))}%)…")

        doc_payload, w_px, h_px, feed_w_in, feed_h_in = pdf_to_pwg_raster(
            pdf_bytes=pdf_bytes,
            sheet_w_in=sheet_w_in,
            sheet_h_in=sheet_h_in,
            dpi=dpi,
            media_type=media_type,
            print_quality=print_quality,
            progress_cb=_on_raster,
        )
        raster_info = f"{w_px}x{h_px} @ {dpi} DPI"

    check_cancelled()

    # Check whether the printer natively supports multi-copy for this exact document-format.
    # For example, Epson ET-8550 advertises copies-supported=(1, 1) for image/pwg-raster,
    # so sending copies=N in one IPP header silently prints only 1 sheet. In that case we
    # reuse the single already-rasterized doc_payload and stream N clean sequential sheets.
    max_hw_copies = _probe_format_max_copies(ip, port, path, doc_format) if copies > 1 else 1
    if copies > 1 and copies > max_hw_copies:
        num_submissions = copies
        ipp_copies = 1
        copy_mode = "sequential"
    else:
        num_submissions = 1
        ipp_copies = copies
        copy_mode = "native"

    # Exact sheet dimensions in hundredths of mm (standard IPP unit)
    x_dim = int(round(feed_w_in * 2540.0))
    y_dim = int(round(feed_h_in * 2540.0))

    uri = f"ipps://{ip}:{port}{path}"

    def _build_ipp_header(title: str, copies_attr: int, req_id: int) -> bytes:
        hdr = bytearray(struct.pack(">BBHI", 2, 0, 0x0002, req_id))  # Print-Job (0x0002)
        hdr += b"\x01"  # operation-attributes-tag
        hdr += _ipp_str(0x47, "attributes-charset", "utf-8")
        hdr += _ipp_str(0x48, "attributes-natural-language", "en")
        hdr += _ipp_str(0x45, "printer-uri", uri)
        hdr += _ipp_str(0x42, "requesting-user-name", "pxl-print-cut")
        hdr += _ipp_str(0x42, "job-name", title[:80])
        hdr += _ipp_str(0x49, "document-format", doc_format)

        hdr += b"\x02"  # job-attributes-tag
        hdr += _ipp_int(0x21, "copies", copies_attr)
        hdr += _ipp_int(0x23, "print-quality", print_quality)
        hdr += _ipp_str(0x44, "print-scaling", "none")
        hdr += _ipp_str(0x44, "print-color-mode", "color")

        # Assemble media-col with standard 3.00mm (300) bordered margins -> ZERO borderless expansion
        hdr += _ipp_attr(0x34, "media-col", b"")
        hdr += _ipp_str(0x4A, "", "media-size")
        hdr += _ipp_attr(0x34, "", b"")
        hdr += _ipp_str(0x4A, "", "x-dimension")
        hdr += _ipp_attr(0x21, "", struct.pack(">i", x_dim))
        hdr += _ipp_str(0x4A, "", "y-dimension")
        hdr += _ipp_attr(0x21, "", struct.pack(">i", y_dim))
        hdr += _ipp_attr(0x37, "", b"")  # end media-size
        for mside in ("media-bottom-margin", "media-left-margin", "media-right-margin", "media-top-margin"):
            hdr += _ipp_str(0x4A, "", mside)
            hdr += _ipp_attr(0x21, "", struct.pack(">i", 300))  # 3.00 mm standard bordered
        if media_source:
            hdr += _ipp_str(0x4A, "", "media-source")
            hdr += _ipp_attr(0x44, "", media_source.encode("utf-8"))
        if media_type:
            hdr += _ipp_str(0x4A, "", "media-type")
            hdr += _ipp_attr(0x44, "", media_type.encode("utf-8"))
        hdr += _ipp_attr(0x37, "", b"")  # end media-col

        hdr += b"\x03"  # end-of-attributes
        return bytes(hdr)

    total_bytes = len(doc_payload)
    total_mb = total_bytes / (1024 * 1024)

    def _sleep_cancellable(seconds: float, done_copies: int = 0) -> None:
        if cancel_event is not None:
            if cancel_event.wait(seconds):
                if done_copies > 0:
                    raise PrintJobCancelledError(f"Stopped after {done_copies}/{num_submissions} copies.")
                raise PrintJobCancelledError("Print job cancelled while waiting for printer.")
        else:
            time.sleep(seconds)

    job_ids: List[Any] = []
    last_status_msg = "successful-ok"
    copy_span = 72.0 / max(1, num_submissions)

    for copy_idx in range(1, num_submissions + 1):
        done_so_far = copy_idx - 1
        if cancel_event is not None and cancel_event.is_set():
            if done_so_far > 0:
                raise PrintJobCancelledError(f"Stopped after {done_so_far}/{num_submissions} copies.")
            raise PrintJobCancelledError("Print job cancelled before streaming.")

        copy_prefix = f"Copy {copy_idx}/{num_submissions} — " if num_submissions > 1 else ""
        copy_base_pct = 25.0 + done_so_far * copy_span
        copy_title = f"{job_name[:68]} ({copy_idx}/{num_submissions})" if num_submissions > 1 else job_name[:80]
        ipp_header_bytes = _build_ipp_header(copy_title, ipp_copies, req_id=1 + copy_idx)

        # Brief cooldown between back-to-back copies so the printer finishes ejecting the previous sheet
        if copy_idx > 1:
            report(
                "waiting_printer",
                int(copy_base_pct),
                f"{copy_prefix}Waiting for {short_model} to clear previous sheet…",
                0,
                total_bytes,
            )
            _sleep_cancellable(2.0, done_copies=done_so_far)

        # Wait for printer to finish any active sheet before streaming (avoids 0x0507 busy)
        wait_start = time.monotonic()
        while True:
            if cancel_event is not None and cancel_event.is_set():
                if done_so_far > 0:
                    raise PrintJobCancelledError(f"Stopped after {done_so_far}/{num_submissions} copies.")
                raise PrintJobCancelledError("Print job cancelled while waiting for printer.")
            st = probe_printer(ip, port, path=path, timeout=4.0)
            if not st.get("online") or st.get("state") != "Printing":
                break
            waited = time.monotonic() - wait_start
            if waited >= max_busy_wait_s:
                raise PrinterBusyError(f"{short_model} stayed busy printing for {int(waited)}s.")
            report(
                "waiting_printer",
                int(copy_base_pct),
                f"{copy_prefix}Waiting for {short_model} to finish current sheet ({int(waited)}s)…",
                0,
                total_bytes,
            )
            _sleep_cancellable(2.5, done_copies=done_so_far)

        def _on_stream(
            sent: int,
            total: int,
            _base: float = copy_base_pct,
            _prefix: str = copy_prefix,
        ) -> None:
            frac = sent / max(1, total)
            pct = int(_base + frac * copy_span)
            sent_mb = sent / (1024 * 1024)
            if sent >= total:
                report(
                    "finalizing",
                    min(97, pct),
                    f"{_prefix}Sent {total_mb:.1f} MB — waiting for {short_model} confirmation…",
                    sent,
                    total,
                )
            else:
                report(
                    "streaming",
                    min(97, pct),
                    f"{_prefix}Streaming to {short_model}: {sent_mb:.1f} / {total_mb:.1f} MB ({int(frac * 100)}%)…",
                    sent,
                    total,
                )

        # Stream sheet, retrying automatically if the printer momentarily reports 0x0507 (busy)
        attempt = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                if done_so_far > 0:
                    raise PrintJobCancelledError(f"Stopped after {done_so_far}/{num_submissions} copies.")
                raise PrintJobCancelledError("Print job cancelled before streaming.")
            attempt += 1
            logger.info(
                "Streaming print job '%s' (%d/%d) to %s:%s (attempt %d, %s, %.2f MB, quality=%d, ipp_copies=%d, media=%s/%s)",
                copy_title, copy_idx, num_submissions, ip, port, attempt, raster_info, total_mb,
                print_quality, ipp_copies, media_source, media_type,
            )
            raw_resp = _ipp_post_stream(
                ip=ip,
                port=port,
                path=path,
                ipp_header=ipp_header_bytes,
                doc_payload=doc_payload,
                timeout=600.0,
                chunk_size=32768,
                progress_cb=_on_stream,
            )
            status, attrs = _parse_ipp_response(raw_resp)
            if status == 0x0507:  # server-error-busy
                waited = time.monotonic() - wait_start
                if waited >= max_busy_wait_s:
                    raise PrinterBusyError(f"{short_model} remained busy (0x0507) after {int(waited)}s.")
                logger.info("Printer %s returned 0x0507 (busy) for '%s'; retrying in 3s…", ip, copy_title)
                report(
                    "waiting_printer",
                    int(copy_base_pct),
                    f"{copy_prefix}{short_model} is busy finishing the previous sheet — retrying shortly…",
                    0,
                    total_bytes,
                )
                _sleep_cancellable(3.0, done_copies=done_so_far)
                continue
            break

        if status >= 0x0400:
            msg = attrs.get("status-message", [f"IPP error 0x{status:04x}"])[0]
            if done_so_far > 0:
                raise RuntimeError(f"Copy {copy_idx}/{num_submissions} rejected (0x{status:04x}): {msg} ({done_so_far} already printed)")
            raise RuntimeError(f"Printer rejected job (0x{status:04x}): {msg}")

        jid = attrs.get("job-id", [None])[0]
        job_ids.append(jid)
        last_status_msg = attrs.get("status-message", ["successful-ok"])[0]
        logger.info(
            "Print job '%s' (%d/%d) accepted by %s (job_id=%s, %.2f MB)",
            copy_title, copy_idx, num_submissions, ip, jid, total_mb,
        )

    elapsed = round(time.monotonic() - t0, 2)
    job_id = job_ids[-1] if job_ids else None
    job_label = job_id if job_id is not None else "ok"
    if num_submissions > 1:
        done_msg = f"Sent all {num_submissions}/{num_submissions} copies ({total_mb:.1f} MB each) to {short_model}!"
    else:
        done_msg = f"Sent full {total_mb:.1f} MB job to {short_model} (Job #{job_label})!"
    report("done", 100, done_msg, total_bytes * num_submissions, total_bytes * num_submissions)

    return {
        "ok": True,
        "host": ip,
        "port": port,
        "job_id": job_id,
        "job_ids": job_ids,
        "status_message": last_status_msg,
        "format": doc_format,
        "raster_px": raster_info,
        "bytes_sent": total_bytes * num_submissions,
        "copies": copies,
        "copy_mode": copy_mode,
        "media_source": media_source,
        "media_type": media_type,
        "elapsed_s": elapsed,
    }
