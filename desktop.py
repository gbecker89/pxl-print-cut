"""Native desktop application entrypoint for PXL Print & Cut (macOS, Windows, Linux)."""

from __future__ import annotations

import base64
import os
import platform
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional

import uvicorn
import webview

from app.main import app
from app.updater import register_shutdown_hook


def _pick_port(preferred: int = 8120) -> int:
    for port in (preferred, preferred + 1, preferred + 2, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 8120


def _wait_for_server(url: str, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=0.5) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.1)
    return False


class DesktopBridge:
    """JS-to-Python bridge exposed as window.pywebview.api inside the native desktop window."""

    def __init__(self) -> None:
        self.window: Optional[webview.Window] = None

    def save_file(self, filename: str, b64_data: str) -> Dict[str, Any]:
        """Prompt native OS Save dialog and write binary file bytes."""
        if not self.window:
            return {"ok": False, "error": "Window not ready"}

        downloads = Path.home() / "Downloads"
        start_dir = str(downloads if downloads.exists() else Path.home())
        ext = Path(filename).suffix.lower()
        if ext == ".pdf":
            file_types = ("PDF Document (*.pdf)", "All files (*.*)")
        elif ext == ".plt":
            file_types = ("Plotter Cut File (*.plt)", "All files (*.*)")
        else:
            file_types = ("All files (*.*)",)

        result = self.window.create_file_dialog(
            webview.SAVE_DIALOG,
            directory=start_dir,
            save_filename=filename,
            file_types=file_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}

        target = Path(result[0] if isinstance(result, (list, tuple)) else str(result))
        raw = base64.b64decode(b64_data)
        target.write_bytes(raw)
        return {"ok": True, "path": str(target), "filename": target.name}

    def open_pdf_external(self, filename: str, b64_data: str) -> Dict[str, Any]:
        """Save PDF to a temp file and open it in macOS Preview / OS default PDF viewer."""
        raw = base64.b64decode(b64_data)
        tmp_dir = Path(tempfile.gettempdir()) / "pxl-print-cut"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out_path = tmp_dir / filename
        out_path.write_bytes(raw)

        sys_name = platform.system()
        try:
            if sys_name == "Darwin":
                subprocess.Popen(["open", "-a", "Preview", str(out_path)])
            elif sys_name == "Windows":
                os.startfile(str(out_path))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(out_path)])
            return {"ok": True, "path": str(out_path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_url(self, url: str) -> Dict[str, Any]:
        """Open an external http(s) URL in the user's default web browser."""
        if url.startswith(("https://", "http://")):
            webbrowser.open(url)
            return {"ok": True}
        return {"ok": False, "error": "Invalid URL"}


def main() -> None:
    host = "127.0.0.1"
    port = _pick_port(8120)
    url = f"http://{host}:{port}"

    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    _wait_for_server(url)

    bridge = DesktopBridge()
    win = webview.create_window(
        title="PXL Print & Cut",
        url=url,
        js_api=bridge,
        width=1380,
        height=880,
        min_size=(960, 660),
        background_color="#0e1117",
    )
    bridge.window = win

    def _request_close() -> None:
        try:
            win.destroy()
        except Exception:
            os._exit(0)

    register_shutdown_hook(_request_close)

    try:
        webview.start(debug=False)
    finally:
        server.should_exit = True
        t.join(timeout=2.0)


if __name__ == "__main__":
    main()
