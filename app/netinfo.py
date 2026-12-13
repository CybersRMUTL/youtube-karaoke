"""This machine's main network address: the one its internet traffic leaves from."""

from __future__ import annotations

import socket


def primary_ip() -> str | None:
    """IPv4 address of the interface holding the default route (Wi-Fi or Ethernet), or
    None when there is no network. Connecting a UDP socket sends nothing; it only asks
    the OS which local address it would use to reach the internet."""
    for target in ("8.8.8.8", "1.1.1.1"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect((target, 80))
                ip = s.getsockname()[0]
        except OSError:
            continue
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            return ip
    return None
