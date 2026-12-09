"""Direct TCP Wi-Fi client for Siser Romeo / Skycut cutting plotters."""

from __future__ import annotations

import ipaddress
import socket
import time
from typing import Dict


def validate_host(host: str) -> str:
    """Restrict direct socket targets to private LAN / loopback / Tailscale IPs."""
    host = host.strip()
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("Romeo IP must be a valid IPv4 address on your local network.") from exc
    if not (ip.is_private or ip.is_loopback or ip in ipaddress.ip_network("100.64.0.0/10")):
        raise ValueError("Refusing to connect to a non-private IP address.")
    return str(ip)


def probe_romeo(host: str, port: int = 8080, timeout: float = 2.0) -> Dict[str, object]:
    """Query Siser Romeo firmware version with read-only RSVER; command."""
    ip = validate_host(host)
    if not (1 <= port <= 65535):
        raise ValueError("Port must be between 1 and 65535.")

    t0 = time.monotonic()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        s.sendall(b"RSVER;")
        reply = b""
        try:
            reply = s.recv(1024)
        except socket.timeout:
            pass
        ms = round((time.monotonic() - t0) * 1000.0, 1)
        text = reply.decode("ascii", errors="replace").strip()
        version = text.replace("SVER=", "").rstrip(";") if text else "connected"
        return {
            "online": True,
            "host": ip,
            "port": port,
            "version": version,
            "raw_reply": text,
            "latency_ms": ms,
        }
    except OSError as exc:
        return {
            "online": False,
            "host": ip,
            "port": port,
            "error": str(exc),
        }
    finally:
        try:
            s.close()
        except OSError:
            pass


def send_plt_to_romeo(
    host: str,
    port: int,
    plt_data: str | bytes,
    chunk_size: int = 2048,
    chunk_delay_s: float = 0.015,
    timeout: float = 10.0,
) -> Dict[str, object]:
    """Stream HPGL .plt payload directly to Siser Romeo over TCP with ESP32-safe pacing."""
    ip = validate_host(host)
    if not (1 <= port <= 65535):
        raise ValueError("Port must be between 1 and 65535.")

    payload = plt_data.encode("ascii") if isinstance(plt_data, str) else plt_data
    if not payload or len(payload) > 10 * 1024 * 1024:
        raise ValueError("PLT payload is empty or exceeds 10 MB safety limit.")

    t0 = time.monotonic()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        s.connect((ip, port))
        sent = 0
        for offset in range(0, len(payload), chunk_size):
            chunk = payload[offset : offset + chunk_size]
            s.sendall(chunk)
            sent += len(chunk)
            if offset + chunk_size < len(payload) and chunk_delay_s > 0:
                time.sleep(chunk_delay_s)

        # Brief non-fatal read for any immediate status response
        s.settimeout(0.5)
        reply = b""
        try:
            reply = s.recv(512)
        except socket.timeout:
            pass

        elapsed = round(time.monotonic() - t0, 2)
        return {
            "ok": True,
            "host": ip,
            "port": port,
            "bytes_sent": sent,
            "elapsed_s": elapsed,
            "reply": reply.decode("ascii", errors="replace").strip(),
        }
    finally:
        try:
            s.close()
        except OSError:
            pass
