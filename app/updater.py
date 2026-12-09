"""Self-update engine for PXL Print & Cut desktop builds (macOS .dmg and Windows .zip)."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from app.version import APP_VERSION, GITHUB_REPO

ALLOWED_DOWNLOAD_PREFIXES = (
    f"https://github.com/{GITHUB_REPO}/",
    "https://objects.githubusercontent.com/",
    "https://release-assets.githubusercontent.com/",
)

_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {
    "status": "idle",  # idle | checking | downloading | installing | restarting | error
    "progress": 0,
    "message": "",
    "error": None,
}
_SHUTDOWN_HOOK: Optional[Callable[[], None]] = None


def register_shutdown_hook(fn: Callable[[], None]) -> None:
    """Register callback invoked by desktop.py to cleanly close the native window on update."""
    global _SHUTDOWN_HOOK
    _SHUTDOWN_HOOK = fn


def get_update_progress() -> Dict[str, Any]:
    with _LOCK:
        return dict(_STATE)


def _set_progress(status: str, progress: int, message: str, error: Optional[str] = None) -> None:
    with _LOCK:
        _STATE["status"] = status
        _STATE["progress"] = progress
        _STATE["message"] = message
        _STATE["error"] = error


def _parse_version(v: str) -> Tuple[int, ...]:
    cleaned = v.strip().lstrip("vV").split("-")[0]
    parts = []
    for seg in cleaned.split("."):
        try:
            parts.append(int(seg))
        except ValueError:
            parts.append(0)
    return tuple(parts or [0])


def _is_newer(latest: str, current: str) -> bool:
    a = _parse_version(latest)
    b = _parse_version(current)
    max_len = max(len(a), len(b))
    a = a + (0,) * (max_len - len(a))
    b = b + (0,) * (max_len - len(b))
    return a > b


def _detect_runtime() -> Dict[str, Any]:
    sys_name = platform.system()
    frozen = bool(getattr(sys, "frozen", False))
    in_docker = Path("/.dockerenv").exists()

    if frozen and sys_name == "Darwin":
        # Walk up from .../PXL Print & Cut.app/Contents/MacOS/PXL Print & Cut
        exe = Path(sys.executable).resolve()
        app_bundle = next((p for p in exe.parents if p.suffix == ".app"), None)
        writable = bool(app_bundle and os.access(app_bundle.parent, os.W_OK))
        return {
            "mode": "macos_app",
            "can_auto_install": bool(app_bundle and writable),
            "install_path": str(app_bundle) if app_bundle else None,
            "writable": writable,
        }

    if frozen and sys_name == "Windows":
        app_dir = Path(sys.executable).resolve().parent
        writable = os.access(app_dir, os.W_OK)
        return {
            "mode": "windows_app",
            "can_auto_install": bool(writable),
            "install_path": str(app_dir),
            "writable": writable,
        }

    if in_docker:
        return {"mode": "docker", "can_auto_install": False, "install_path": None, "writable": False}

    return {"mode": "source", "can_auto_install": False, "install_path": None, "writable": False}


def _pick_asset(assets: list, runtime_mode: str) -> Optional[Dict[str, Any]]:
    if runtime_mode == "macos_app":
        arch = platform.machine().lower()
        for a in assets:
            name = str(a.get("name", "")).lower()
            if name.endswith(".dmg") and (arch in name or "macos" in name):
                return a
        for a in assets:
            if str(a.get("name", "")).lower().endswith(".dmg"):
                return a
    elif runtime_mode == "windows_app":
        for a in assets:
            name = str(a.get("name", "")).lower()
            if "windows" in name and name.endswith(".zip"):
                return a
    return None


def check_for_update(timeout: float = 6.0) -> Dict[str, Any]:
    """Query GitHub latest release and compare against APP_VERSION."""
    rt = _detect_runtime()
    api_url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    req = urllib.request.Request(
        api_url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PXL-Print-Cut/{APP_VERSION}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        return {
            "ok": False,
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "update_available": False,
            "mode": rt["mode"],
            "can_auto_install": rt["can_auto_install"],
            "error": str(exc),
        }

    tag = str(data.get("tag_name") or "").strip()
    latest_ver = tag.lstrip("vV") or APP_VERSION
    update_available = _is_newer(latest_ver, APP_VERSION)
    assets = data.get("assets") or []
    picked = _pick_asset(assets, rt["mode"])

    return {
        "ok": True,
        "current_version": APP_VERSION,
        "latest_version": latest_ver,
        "tag": tag,
        "update_available": update_available,
        "mode": rt["mode"],
        "can_auto_install": bool(rt["can_auto_install"] and picked),
        "writable": rt["writable"],
        "asset_name": picked.get("name") if picked else None,
        "asset_size": picked.get("size") if picked else None,
        "download_url": picked.get("browser_download_url") if picked else None,
        "release_url": data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest",
        "release_notes": (data.get("body") or "").strip()[:2000],
    }


def _validate_download_url(url: str) -> None:
    if not any(url.startswith(p) for p in ALLOWED_DOWNLOAD_PREFIXES):
        raise ValueError("Refusing to download update from untrusted URL.")


def _download_with_progress(url: str, dest: Path) -> None:
    _validate_download_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": f"PXL-Print-Cut/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        # Verify final redirected URL is also GitHub-hosted
        final_url = resp.geturl()
        _validate_download_url(final_url)
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = min(85, int((done / total) * 85))
                    _set_progress("downloading", pct, f"Downloading update ({pct}%)…")


def _apply_macos_update(dmg_path: Path, app_bundle: Path, tmp_dir: Path) -> None:
    _set_progress("installing", 88, "Mounting installer disk image…")
    mnt_dir = tmp_dir / "mnt"
    mnt_dir.mkdir(parents=True, exist_ok=True)

    subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-quiet", "-mountpoint", str(mnt_dir), str(dmg_path)],
        check=True,
    )
    try:
        candidates = list(mnt_dir.glob("*.app"))
        if not candidates:
            raise RuntimeError("No .app bundle found inside downloaded DMG.")
        src_app = candidates[0]

        _set_progress("installing", 94, "Staging updated macOS app…")
        staged_app = app_bundle.parent / f".{app_bundle.name}.new"
        if staged_app.exists():
            shutil.rmtree(staged_app)
        subprocess.run(["ditto", str(src_app), str(staged_app)], check=True)
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", str(mnt_dir)], check=False)

    # Launch detached swap + relaunch script after our PID exits
    pid = os.getpid()
    backup_app = app_bundle.parent / f".{app_bundle.name}.old"
    script_path = tmp_dir / "apply_update.sh"
    script_path.write_text(
        f"""#!/bin/sh
PID={pid}
while kill -0 "$PID" 2>/dev/null; do
  sleep 0.25
done
sleep 0.4
rm -rf "{backup_app}"
if mv "{app_bundle}" "{backup_app}" && mv "{staged_app}" "{app_bundle}"; then
  xattr -dr com.apple.quarantine "{app_bundle}" 2>/dev/null || true
  rm -rf "{backup_app}"
  open "{app_bundle}"
else
  # Roll back if swap failed
  if [ ! -e "{app_bundle}" ] && [ -e "{backup_app}" ]; then
    mv "{backup_app}" "{app_bundle}"
  fi
fi
rm -rf "{tmp_dir}"
""",
        encoding="utf-8",
    )
    os.chmod(script_path, 0o700)
    subprocess.Popen(
        ["/bin/sh", str(script_path)],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _apply_windows_update(zip_path: Path, app_dir: Path, tmp_dir: Path) -> None:
    _set_progress("installing", 88, "Extracting updated Windows files…")
    extract_dir = tmp_dir / "extracted"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    # Locate the folder containing the .exe inside the zip
    exe_name = Path(sys.executable).name
    found_exe = next(extract_dir.rglob(exe_name), None)
    if not found_exe:
        found_exe = next(extract_dir.rglob("*.exe"), None)
    if not found_exe:
        raise RuntimeError("No executable found inside downloaded Windows update zip.")
    src_dir = found_exe.parent
    target_exe = app_dir / found_exe.name

    _set_progress("installing", 95, "Preparing restart…")
    pid = os.getpid()
    ps_script = tmp_dir / "apply_update.ps1"
    ps_script.write_text(
        f"""$pidToWait = {pid}
while (Get-Process -Id $pidToWait -ErrorAction SilentlyContinue) {{
    Start-Sleep -Milliseconds 300
}}
Start-Sleep -Milliseconds 500
robocopy "{src_dir}" "{app_dir}" /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS | Out-Null
Start-Process -FilePath "{target_exe}" -WorkingDirectory "{app_dir}"
Start-Sleep -Seconds 2
Remove-Item -Path "{tmp_dir}" -Recurse -Force -ErrorAction SilentlyContinue
""",
        encoding="utf-8",
    )
    creationflags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
        creationflags=creationflags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def start_update_install() -> Dict[str, Any]:
    """Kick off background download & atomic self-update for macOS/Windows desktop apps."""
    with _LOCK:
        if _STATE["status"] in ("downloading", "installing", "restarting"):
            return {"ok": True, "already_running": True, **dict(_STATE)}

    info = check_for_update()
    if not info.get("ok"):
        raise RuntimeError(f"Could not check GitHub releases: {info.get('error')}")
    if not info.get("update_available"):
        raise RuntimeError(f"Already on the latest version (v{APP_VERSION}).")
    if not info.get("can_auto_install") or not info.get("download_url"):
        raise RuntimeError(
            "Auto-install is only available in the writable macOS/Windows desktop app. "
            f"Download manually from {info.get('release_url')}"
        )

    rt = _detect_runtime()
    dl_url = str(info["download_url"])
    asset_name = str(info["asset_name"] or "update.bin")
    install_path = Path(str(rt["install_path"]))
    mode = str(rt["mode"])

    def _worker() -> None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="pxl-update-"))
        try:
            _set_progress("downloading", 5, f"Downloading {asset_name}…")
            dest = tmp_dir / asset_name
            _download_with_progress(dl_url, dest)

            if mode == "macos_app":
                _apply_macos_update(dest, install_path, tmp_dir)
            elif mode == "windows_app":
                _apply_windows_update(dest, install_path, tmp_dir)
            else:
                raise RuntimeError("Unsupported runtime for self-update.")

            _set_progress("restarting", 100, "Update ready — restarting PXL Print & Cut…")
            # Give the frontend 1.2s to render the "Restarting..." message before closing
            threading.Timer(1.2, _trigger_shutdown).start()
        except Exception as exc:
            _set_progress("error", 0, "Update failed", error=str(exc))
            shutil.rmtree(tmp_dir, ignore_errors=True)

    _set_progress("downloading", 1, "Starting download…")
    threading.Thread(target=_worker, daemon=True).start()
    return {"ok": True, "status": "downloading", "latest_version": info["latest_version"]}


def _trigger_shutdown() -> None:
    if _SHUTDOWN_HOOK is not None:
        try:
            _SHUTDOWN_HOOK()
            return
        except Exception:
            pass
    os._exit(0)
