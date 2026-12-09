"""LAN auto-discovery for IPP/AirPrint printers and Siser Romeo / Juliet cutters."""

from __future__ import annotations

import concurrent.futures
import ipaddress
import os
import socket
import time
from typing import Any, Dict, List, Optional

from app.printer import probe_printer
from app.romeo import probe_romeo


def _detect_local_subnets(hints: Optional[List[str]] = None) -> List[ipaddress.IPv4Network]:
    """Identify candidate /24 private LAN subnets for gentle device discovery."""
    subnets: List[ipaddress.IPv4Network] = []
    seen = set()

    def add_ip_or_net(raw: str) -> None:
        raw = (raw or "").strip()
        if not raw:
            return
        try:
            if "/" in raw:
                net = ipaddress.IPv4Network(raw, strict=False)
            else:
                ip = ipaddress.IPv4Address(raw)
                if not ip.is_private or ip.is_loopback:
                    return
                net = ipaddress.IPv4Network(f"{ip}/24", strict=False)
            if net.prefixlen < 24:
                return
            key = str(net)
            if key not in seen:
                seen.add(key)
                subnets.append(net)
        except ValueError:
            pass

    env_subnet = os.environ.get("LAN_SUBNET", "")
    for item in env_subnet.split(","):
        add_ip_or_net(item)

    for h in hints or []:
        add_ip_or_net(h)

    if not subnets:
        # Detect local machine's primary LAN IP (useful on macOS/Linux native & host-network Docker)
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("1.1.1.1", 80))
            local_ip = s.getsockname()[0]
            s.close()
            add_ip_or_net(local_ip)
        except OSError:
            pass

    return subnets[:2]


def _discover_mdns_printers(timeout: float = 2.0) -> List[Dict[str, Any]]:
    """Browse _ipp._tcp and _ipps._tcp via Zeroconf (works on native macOS/Linux & host-net Docker)."""
    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        return []

    found: Dict[str, Dict[str, Any]] = {}

    class _Listener(ServiceListener):
        def add_service(self, zc: Zeroconf, stype: str, name: str) -> None:
            info = zc.get_service_info(stype, name, timeout=800)
            if not info:
                return
            addrs = info.parsed_addresses()
            ipv4 = next((a for a in addrs if "." in a), None)
            if not ipv4:
                return
            props = {
                (k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)): (
                    v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
                )
                for k, v in (info.properties or {}).items()
            }
            rp = props.get("rp", "ipp/print").lstrip("/")
            found[ipv4] = {
                "ip": ipv4,
                "port": info.port or 631,
                "path": "/" + rp,
                "model": props.get("ty") or name.split("._")[0],
                "source": "mdns",
            }

        def update_service(self, zc: Zeroconf, stype: str, name: str) -> None:
            pass

        def remove_service(self, zc: Zeroconf, stype: str, name: str) -> None:
            pass

    zc = None
    try:
        zc = Zeroconf()
        listener = _Listener()
        ServiceBrowser(zc, "_ipp._tcp.local.", listener)
        ServiceBrowser(zc, "_ipps._tcp.local.", listener)
        time.sleep(timeout)
    except Exception:
        return []
    finally:
        if zc is not None:
            try:
                zc.close()
            except Exception:
                pass

    return list(found.values())


def _tcp_open(ip: str, port: int, timeout: float = 0.3) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        return True
    except OSError:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def discover_lan_devices(
    hints: Optional[List[str]] = None,
    scan_subnet: bool = True,
) -> Dict[str, Any]:
    """Discover LAN IPP printers and Siser Romeo/Juliet cutters (port 8080 RSVER;)."""
    printers_by_ip: Dict[str, Dict[str, Any]] = {}
    cutters_by_ip: Dict[str, Dict[str, Any]] = {}

    # 1. Start mDNS browse for printers (fast, zero packet scan)
    for p in _discover_mdns_printers(timeout=1.8):
        printers_by_ip[p["ip"]] = p

    # 2. Gentle /24 subnet scan for Siser cutters (:8080 -> RSVER;) & IPP printers (:631)
    subnets = _detect_local_subnets(hints=hints)
    scanned_subnets = [str(n) for n in subnets]

    if scan_subnet and subnets:
        hosts = [str(ip) for net in subnets for ip in net.hosts()]

        def check_cutter(ip: str) -> Optional[Dict[str, Any]]:
            # ESP32 Wi-Fi modem-sleep on Siser Romeo/Juliet can take 200-400ms to wake on first SYN
            if not _tcp_open(ip, 8080, timeout=0.65):
                return None
            res = probe_romeo(ip, 8080, timeout=1.8)
            raw = str(res.get("raw_reply") or "")
            if res.get("online") and raw.startswith("SVER="):
                return {
                    "ip": ip,
                    "port": 8080,
                    "version": res.get("version", ""),
                    "model": "Siser Romeo / Juliet",
                }
            return None

        def check_printer(ip: str) -> Optional[Dict[str, Any]]:
            if ip in printers_by_ip:
                return None
            if not _tcp_open(ip, 631, timeout=0.55):
                return None
            res = probe_printer(ip, 631, timeout=1.8)
            if res.get("online"):
                return {
                    "ip": ip,
                    "port": 631,
                    "path": "/ipp/print",
                    "model": res.get("model", "IPP Printer"),
                    "state": res.get("state", "Ready"),
                    "source": "lan-scan",
                }
            return None

        with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
            cutter_futs = [ex.submit(check_cutter, ip) for ip in hosts]
            printer_futs = [ex.submit(check_printer, ip) for ip in hosts]

            for fut in concurrent.futures.as_completed(cutter_futs):
                item = fut.result()
                if item:
                    cutters_by_ip[item["ip"]] = item

            for fut in concurrent.futures.as_completed(printer_futs):
                item = fut.result()
                if item:
                    printers_by_ip[item["ip"]] = item

    # Enrich mDNS printers with live state
    for ip, p in list(printers_by_ip.items()):
        if "state" not in p:
            res = probe_printer(ip, int(p.get("port", 631)), path=str(p.get("path", "/ipp/print")), timeout=1.5)
            if res.get("online"):
                p["state"] = res.get("state", "Ready")
                p["model"] = res.get("model") or p.get("model")

    return {
        "subnets_scanned": scanned_subnets,
        "printers": sorted(printers_by_ip.values(), key=lambda x: x["ip"]),
        "cutters": sorted(cutters_by_ip.values(), key=lambda x: x["ip"]),
    }
