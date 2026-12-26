"""This machine's main LAN network address: preferring Wi-Fi/Ethernet over VPN tunnels."""

from __future__ import annotations

import ipaddress
import re
import socket
import subprocess
import sys

_VPN_IFACE_PREFIXES = ("utun", "tun", "tap", "ppp", "wg", "tailscale", "zt", "nordlynx", "ipsec")


def _lan_ip_from_ifconfig() -> str | None:
    """On macOS/Linux, find the active non-VPN IPv4 address (preferring en0/eth0/wlan0)."""
    if sys.platform == "win32":
        return None
    try:
        out = subprocess.check_output(["ifconfig"], text=True, stderr=subprocess.DEVNULL, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    candidates: list[tuple[int, str]] = []
    iface: str | None = None
    is_up = False
    for line in out.splitlines():
        if not line.startswith(("\t", " ")) and ":" in line:
            iface = line.split(":", 1)[0].strip()
            is_up = "UP" in line and "RUNNING" in line and "LOOPBACK" not in line
        elif iface and is_up and "inet " in line:
            m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", line)
            if not m:
                continue
            ip = m.group(1)
            if ip.startswith(("127.", "169.254.")) or ip == "0.0.0.0":
                continue
            low = iface.lower()
            if low.startswith(_VPN_IFACE_PREFIXES):
                continue
            # Prefer private LAN addresses (192.168.x.x / 10.x.x.x / 172.16-31.x.x) and en0/wlan0
            try:
                priv = ipaddress.ip_address(ip).is_private
            except ValueError:
                priv = False
            prio = 0
            if low in ("en0", "eth0", "wlan0"):
                prio += 20
            elif low.startswith(("en", "eth", "wl")):
                prio += 10
            if ip.startswith("192.168."):
                prio += 5
            elif priv:
                prio += 2
            candidates.append((prio, ip))
    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1]


def _ip_is_on_vpn(ip: str) -> bool:
    """True when `ip` belongs to a VPN tunnel interface on macOS/Linux."""
    if sys.platform == "win32":
        return False
    try:
        out = subprocess.check_output(["ifconfig"], text=True, stderr=subprocess.DEVNULL, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return False
    iface: str | None = None
    for line in out.splitlines():
        if not line.startswith(("\t", " ")) and ":" in line:
            iface = line.split(":", 1)[0].strip().lower()
        elif iface and f"inet {ip} " in line:
            return iface.startswith(_VPN_IFACE_PREFIXES)
    return False


def primary_ip() -> str | None:
    """IPv4 address of the LAN interface (Wi-Fi or Ethernet), skipping VPN tunnels so
    Stage/Control/Guest devices on the local network can always reach the server."""
    for target in ("8.8.8.8", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                ip = s.getsockname()[0]
        except OSError:
            continue
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            if _ip_is_on_vpn(ip):
                lan = _lan_ip_from_ifconfig()
                if lan:
                    return lan
            return ip
    return _lan_ip_from_ifconfig()
