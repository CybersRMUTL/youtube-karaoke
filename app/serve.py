"""Run the karaoke server on this machine's main network address.

Phones and tablets reach it at that address (the one used for the internet, e.g.
192.168.1.203), and every link and QR code points there. localhost is opened as well,
only so the Stage on this machine can use key shifting: browsers allow the audio worklet
it needs on localhost or HTTPS, not on a plain LAN address.

HTTPS is served too, on its own port (8443), with a certificate made on this machine
(app/tls.py): a Stage on another machine opens https://<address>:8443/stage and can shift
the key. Everything else (guests, control, QR codes) stays on plain HTTP, so phones never
see a certificate warning.

    python -m app.serve [--port 8000] [--https-port 8443] [--host 192.168.1.50]
    --https-port 0 (or KARAOKE_HTTPS_PORT=0) turns HTTPS off.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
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
    parser.add_argument(
        "--https-port",
        type=int,
        default=int(os.environ.get("KARAOKE_HTTPS_PORT") or 8443),
        help="HTTPS port for a Stage on another machine (0: no HTTPS)",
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

    https = _https_server(hosts, args.https_port) if args.https_port else None

    os.environ["KARAOKE_SERVE_HOST"] = host  # links, QR codes and the startup banner
    os.environ["KARAOKE_PORT"] = str(args.port)
    os.environ["KARAOKE_HTTPS_PORT"] = str(args.https_port if https else 0)
    config = uvicorn.Config("app.main:app", port=args.port, log_level="info")
    server = _Main(config)
    if https is None:
        try:
            server.run(sockets=sockets)
        except KeyboardInterrupt:
            pass  # Ctrl+C: uvicorn already shut down cleanly and passes the signal on
        return
    server.partner = https[0]

    async def both() -> None:
        # One process, one app: the room state is in memory and both ports must see it.
        https_server, https_sockets = https
        task = asyncio.create_task(https_server.serve(sockets=https_sockets))
        try:
            await server.serve(sockets=sockets)  # owns Ctrl+C and the app's startup/shutdown
        finally:
            https_server.should_exit = True
            await task

    loop_factory = getattr(config, "get_loop_factory", lambda: None)()
    try:
        if loop_factory is not None and sys.version_info >= (3, 12):
            asyncio.run(both(), loop_factory=loop_factory)  # uvloop when installed, as uvicorn does
        else:
            asyncio.run(both())
    except KeyboardInterrupt:
        pass  # Ctrl+C: both servers already shut down; uvicorn passes the signal on


class _Main(uvicorn.Server):
    """The server that owns Ctrl+C / TERM: it also tells the HTTPS server to stop."""

    partner: uvicorn.Server | None = None

    def handle_exit(self, sig, frame) -> None:  # type: ignore[override]
        super().handle_exit(sig, frame)
        if self.partner is not None:
            self.partner.should_exit = True


class _NoSignals(uvicorn.Server):
    """A second server in the same process: the main one handles Ctrl+C and stops it."""

    def capture_signals(self):  # type: ignore[override]
        return contextlib.nullcontext()


def _https_server(hosts: list[str], port: int) -> tuple[uvicorn.Server, list[socket.socket]] | None:
    """The HTTPS server for the Stage, or None (with the reason) when it can't run."""
    try:
        from app import tls
        from app.tls import ensure_server_cert
    except ImportError:
        print(
            "karaoke: HTTPS off: the 'cryptography' package is missing "
            "(pip install -r requirements.txt)",
            file=sys.stderr,
        )
        return None
    try:
        cert, key = ensure_server_cert(hosts + [primary_ip() or ""])
        sockets = [_listen(h, port) for h in hosts]
    except (OSError, ValueError) as exc:
        print(f"karaoke: HTTPS off: can't serve on port {port}: {exc}", file=sys.stderr)
        return None
    config = uvicorn.Config(
        "app.main:app",
        port=port,
        log_level="info",
        lifespan="off",  # the HTTP server already runs the app's startup work
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
    )
    config.load()  # builds the TLS context now, so a new certificate can be loaded into it
    tls.set_live(config.ssl, hosts + [primary_ip() or ""])
    return _NoSignals(config), sockets


if __name__ == "__main__":
    main()
