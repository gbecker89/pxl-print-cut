"""Local launcher for PXL Print & Cut (used by desktop bundles and `python run_local.py`)."""

from __future__ import annotations

import os
import socket
import threading
import time
import webbrowser

import uvicorn

from app.main import app


def _pick_port(preferred: int = 8120) -> int:
    for port in (preferred, preferred + 1, preferred + 2, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 8120


def main() -> None:
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", str(_pick_port(8120))))
    url = f"http://{host}:{port}"

    if os.environ.get("NO_BROWSER", "").lower() not in ("1", "true", "yes"):
        def _open() -> None:
            time.sleep(0.8)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

    print(f"PXL Print & Cut running at {url}")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
