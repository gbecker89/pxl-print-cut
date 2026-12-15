# PXL Print & Cut

A fast, self-hosted, cross-platform Print & Cut studio for **Siser Romeo (24")** and **Siser Juliet (12")** cutting plotters — built to run cleanly on **Linux, macOS, and Windows** without Leonardo Design Studio, cloud logins, or USB flash drive shuffling.

> **Disclaimer:** Independent open-source community project by PXL Built. Not affiliated with, endorsed by, or sponsored by Siser.

## Key Features

- **Direct Wi-Fi Cutting (No `.plt` / USB Shuffle):** Streams native HPGL cut paths (`TB26,<H>,<W>;` + `0.5 mm` loop overcut) directly to your Siser Romeo or Juliet over your local network (`TCP :8080`), with `.plt` download always available as a fallback.
- **Direct 1:1 LAN Printing (IPP / AirPrint):** Prints straight to any IPP/AirPrint printer on your Wi-Fi with `print-scaling=none` and exact 3 mm bordered margins — automatically sending native vector `application/pdf` when supported or native-DPI **PWG Raster (5102.4)** (e.g., 360 DPI for Epson EcoTank ET-8550, 300 DPI for Canon/HP/Brother).
- **One-Click LAN Discovery:** Automatically discovers IPP printers (mDNS + LAN scan) and Siser Romeo/Juliet cutters (`RSVER;` probe on `:8080`).
- **Matless Cutting & Max Sheet Yield:**
  - Adjustable **Top Non-Print Roller Band** (default `1.50"`) so matless sheets never roll out from under the rear pinch rollers.
  - Tight printable edge margins with automatic hardware-margin and Juliet 12" width warnings.
  - Auto-packs **Circles, Ovals, Rectangles, and Rounded Rectangles** across Grid, 90° Grid, Hex Rows, and Hex Columns to maximize labels per sheet (`11"×8.5"`, `11"×17"`, `13"×19"`, or custom).
- **Shipping Split & Target Box Solver:** Split sheets into clean halves/quarters/strips with an adjustable paper-trimmer gutter (`0.25"` default), or type in an **exact shipping box size** (e.g., `14"×10"`, `12"×9"`) and let the solver maximize yield while drawing optional faint edge trim ticks on the printed sheet.
- **Drag-to-Frame Artwork:** Upload multiple **PNG, JPG, WebP, PDF, or PDF-compatible `.AI`** files, zoom (`70%–250%`), rotate, and **drag directly** in the crop preview or on any label on the sheet to frame faces/subjects cleanly.
- **Project Library:** SQLite-backed library with **Folders**, **Tags**, instant search, and 1-click **Load / Print / Cut**.
- **Color-Coded UI, Themes & Auto-Updates:** Step colors match the live canvas overlays, with selectable **System / Light / Dark** mode, 5 accent palettes, and built-in 1-click self-updating on macOS and Windows desktop builds via GitHub Releases.
- **LLM Agent Ready (MCP Server + CLI + REST API):** Full-parity **Model Context Protocol (MCP)** server built right in (both remote Streamable HTTP at `/mcp` and local stdio `pxl-mcp`), a scriptable `pxl` CLI, and OpenAPI docs at `/docs` — including visual `preview_sheet` PNG rendering so multimodal agents can inspect framing, margins, splits, and slot numbers before printing or cutting.

---

## LLM Agent Integration (MCP Server, CLI & REST API)

Every sheet, label, packing, shipping-split, crop/pan/zoom, slot-mix, calibration, library, print-queue, and Siser cut option available in the UI is exposed identically over **MCP**, **CLI**, and **REST API**.

### 1. Remote Streamable HTTP MCP (`/mcp`)

Powered by the official **`mcp>=2.3.0`** Python SDK (`MCPServer`, protocol `2026-07-28` with backward compatibility for `2025-11-25` / `2025-06-18` / `2025-03-26` / `2024-11-05`), featuring typed Pydantic `SheetConfig` schemas, `structuredContent` + `outputSchema`, `ToolAnnotations` (`readOnlyHint` / `destructiveHint`), and live MCP progress notifications while streaming prints.

Any MCP client that supports remote Streamable HTTP MCP (Antigravity, Claude Code, Cursor, OpenAI Agents, etc.) can connect directly to your running container:

```json
{
  "mcpServers": {
    "pxl-print-cut": {
      "url": "http://localhost:8120/mcp"
    }
  }
}
```

### 2. Local Stdio MCP (`pxl-mcp` / `python -m app.mcp_server`)

For local stdio MCP clients (and to allow agents to upload local image/PDF/`.AI` files by `file_path` or save exported files directly to disk):

```bash
pip install -e .
```

```json
{
  "mcpServers": {
    "pxl-print-cut": {
      "command": "pxl-mcp",
      "args": ["--url", "http://localhost:8120"]
    }
  }
}
```

*(Omit `--url` to run directly against your local PXL data directory without a separate server.)*

**MCP Tools (19):** `get_studio_status`, `discover_devices`, `get_settings`, `update_settings`, `list_artworks`, `upload_artwork`, `delete_artwork`, `auto_size_artwork`, `plan_layout`, `preview_sheet` *(returns multimodal PNG + layout JSON)*, `export_sheet_files`, `print_sheet`, `get_print_queue`, `cancel_print_job`, `cut_sheet`, `list_projects`, `get_project`, `save_project`, `delete_project`.

**MCP Resources:** `pxl://status`, `pxl://settings`, `pxl://artworks`, `pxl://projects`, `pxl://queue`.

### 3. CLI (`pxl` / `python -m app.cli`)

Point `PXL_URL` at your server (defaults to `http://127.0.0.1:8120`) and add `--json` for strict machine-readable output:

```bash
export PXL_URL="http://localhost:8120"

# Auto-size a 300 DPI label, maximize yield on 13x19, and render a preview PNG
pxl preview --art ./my-label-300dpi.png --dpi 300 --sheet 13x19 -o preview.png

# Full design control: target 14x10 shipping box, mix artworks, skip slot 2, pan/zoom photo
pxl layout --art art1 --shape circle --size 3.1 --gap 0.06 --split box:14x10 \
  --gutter 0.25 --slot 0=art2 --skip 2 --transform art1:fit=cover,zoom=1.35,pan=0.1,-0.15 --json

# Queue direct 1:1 print on LAN printer (and wait for completion)
pxl print --art ./my-label-300dpi.png --dpi 300 --tray rear --media photographic-glossy --quality high --wait

# Inspect or cancel queued prints, or print/cut a saved Library project
pxl queue list
pxl print --project <project_id> --copies 2
pxl cut --project <project_id>
```

### 4. REST API & OpenAPI

Interactive Swagger docs live at `/docs` and the full schema at `/openapi.json`, including `/api/artworks/base64`, `/api/layout/auto-size`, `/api/preview/png`, `/api/printer/print`, `/api/printer/queue`, `/api/romeo/cut`, and `/api/projects`.

---

## Desktop App (macOS & Windows)

PXL Print & Cut can run as a native desktop window (via `pywebview` + PyInstaller) with native Save File dialogs, Preview/OS PDF opening, and automatic LAN printer/cutter discovery.

### Build macOS `.app` & `.dmg` Locally

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-desktop.txt
bash scripts/build_mac.sh
```

Output: `dist/PXL Print & Cut.app` and `dist/PXL-Print-Cut-macOS-arm64.dmg`.

### Automated macOS & Windows Releases

Push a version tag (e.g. `git tag v1.0.0 && git push origin v1.0.0`) or run the **Build Desktop Releases** GitHub Action manually to build and attach both `PXL-Print-Cut-macOS-arm64.dmg` and `PXL-Print-Cut-Windows-x64.zip` to a GitHub Release.

> **First-launch note (unsigned indie builds):**
> - **macOS:** If Gatekeeper blocks the first launch, go to **System Settings → Privacy & Security → Open Anyway** (or run `xattr -cr "/Applications/PXL Print & Cut.app"`).
> - **Windows:** If SmartScreen prompts, click **More info → Run anyway**.

---

## Quick Start (Docker)

```bash
docker compose up -d
```

Then open **http://localhost:8120**, expand **Step 5 (Devices, Marks & Calibration)**, and click **Scan LAN for Printer & Cutter** (or enter your printer/cutter IPs directly).

### Optional `.env` for Docker Compose

```env
ROMEO_DEFAULT_IP=192.168.1.175
PRINTER_DEFAULT_IP=192.168.1.55
# Helpful when running in bridged Docker so LAN discovery knows your host subnet:
LAN_SUBNET=192.168.1.0/24
```

### Pre-built Container Image (GHCR)

```bash
docker run -d \
  --name pxl-print-cut \
  -p 8120:8000 \
  -v ./data:/app/data \
  -e LAN_SUBNET=192.168.1.0/24 \
  ghcr.io/gbecker89/pxl-print-cut:latest
```

---

## Quick Start (Local Python — Linux / macOS / Windows)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python run_local.py
```

The server starts on `http://127.0.0.1:8120` and opens your browser automatically. Saved projects and settings persist in your OS user data directory (`~/Library/Application Support/PXLPrintCut` on macOS, `~/.local/share/pxl-print-cut` on Linux, `%APPDATA%\PXLPrintCut` on Windows).

---

## Recommended First Test

1. Expand **Step 5 → Test Sheet PDF** (try plain `11" × 8.5"` paper first).
2. Print at **100% scale** (or click **Print Sheet** directly).
3. Load the sheet on your Romeo/Juliet, align the blade over the **bottom-left L-mark (Corner 1, ▲)**, and click **Cut Test Sheet**.
4. If the cut is shifted by a fraction of a millimeter, enter the nudge in **Off X / Off Y (mm)** and click **Save Defaults**.

## License

MIT
