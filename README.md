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
