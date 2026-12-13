"""Run the karaoke server on this machine's main network address.

Phones and tablets reach it at that address (the one used for the internet, e.g.
192.168.1.203), and every link and QR code points there. localhost is opened as well,
only so the Stage on this machine can use key shifting: browsers allow the audio worklet
it needs on localhost or HTTPS, not on a plain LAN address.

    python -m app.serve [--port 8000] [--host 192.168.1.50]
"""

from __future__ import annotations

import argparse
import os
import socket
import sys

import uvicorn

from app.netinfo import primary_ip


def _listen(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.set_inheritable(True)
    return sock


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=int(os.environ.get("KARAOKE_PORT") or 8000))
    parser.add_argument(
        "--host",
        default=os.environ.get("KARAOKE_HOST") or None,
        help="address to serve on (default: the main network address)",
    )
    args = parser.parse_args(argv)

    host = args.host or primary_ip()
    if not host:
        print("karaoke: no network address found; serving on localhost only", file=sys.stderr)
        host = "127.0.0.1"
    hosts = [host]
    if host not in ("127.0.0.1", "0.0.0.0"):
        hosts.append("127.0.0.1")  # the Stage on this machine (key shifting)

    try:
        sockets = [_listen(h, args.port) for h in hosts]
    except OSError as exc:
        print(f"karaoke: can't listen on port {args.port}: {exc}", file=sys.stderr)
        sys.exit(1)

    os.environ["KARAOKE_SERVE_HOST"] = host  # links, QR codes and the startup banner
    os.environ["KARAOKE_PORT"] = str(args.port)
    config = uvicorn.Config("app.main:app", port=args.port, log_level="info")
    uvicorn.Server(config).run(sockets=sockets)


if __name__ == "__main__":
    main()
