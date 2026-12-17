"""Run the karaoke server on this machine's main network address.

Phones and tablets reach it at that address (the one used for the internet, e.g.
192.168.1.203), and every link and QR code points there. localhost is opened as well,
only so the Stage on this machine can use key shifting: browsers allow the audio worklet
it needs on localhost or HTTPS, not on a plain LAN address.

HTTPS is served too, on its own port (8443), with a certificate made on this machine
(app/tls.py): a Stage on another machine opens https://<address>:8443/stage and can shift
the key. Everything else (guests, control, QR codes) stays on plain HTTP, so phones never
see a certificate warning.

    python -m app.serve [--port 8000] [--https-port 8443] [--host 192.168.1.50] [--guest-port 80]
    --https-port 0 (or KARAOKE_HTTPS_PORT=0) turns HTTPS off.
    --guest-port (or KARAOKE_GUEST_PORT, or Control > settings) opens one more port for
    guests only: the QR code then gives http://<address>/join, with no :8000 to type.

A port another program holds is not taken over: the server moves to the next free one
(8001, 8002, ... and 8444, ...), says so in Thai, and every link and QR code follows.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from app import server_log
from app.netinfo import primary_ip


PORT_SPAN = 20  # how far a busy port moves; app/cli.py looks this far for a server to stop


def _listen(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt":
        # SO_REUSEADDR on Windows lets a socket share a port another program listens on.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError:
        sock.close()
        raise
    sock.set_inheritable(True)
    return sock


def _bind(hosts: list[str], port: int) -> list[socket.socket]:
    """One listening socket per host on this port, or OSError (and none left open)."""
    sockets: list[socket.socket] = []
    try:
        for h in hosts:
            sockets.append(_listen(h, port))
    except OSError:
        for sock in sockets:
            sock.close()
        raise
    return sockets


def pick_port(
    hosts: list[str], first: int, taken: dict[int, set[int]], avoid: int = 0
) -> tuple[int, list[socket.socket]] | None:
    """The first port from `first` (up to PORT_SPAN ports) that nothing listens on and that
    binds on every host, with its sockets. `taken` is app.cli.listeners(): a bind alone can
    succeed next to another program's wildcard listener on macOS."""
    for port in range(first, first + PORT_SPAN):
        if port == avoid or port in taken or port > 65535:
            continue
        try:
            return port, _bind(hosts, port)
        except OSError:
            continue
    return None


def _who(port: int, taken: dict[int, set[int]]) -> str:
    from app.cli import describe

    return describe(taken.get(port, set()))


def main(argv: list[str] | None = None) -> None:
    # Before uvicorn sets up its logging: its handlers write to the streams set here.
    server_log.start()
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
    parser.add_argument(
        "--guest-port",
        type=int,
        default=None,
        help="one more port for the guests' request page only, e.g. 80 (0: none)",
    )
    args = parser.parse_args(argv)
    # Set by the command (--guest-port or KARAOKE_GUEST_PORT), so Control's setting
    # doesn't apply: Control says so.
    os.environ["KARAOKE_GUEST_PORT_FIXED"] = (
        "1" if args.guest_port is not None or os.environ.get("KARAOKE_GUEST_PORT") else ""
    )
    if args.guest_port is None:
        args.guest_port = saved_guest_port()

    host = args.host or primary_ip()
    if not host:
        print("karaoke: no network address found; serving on localhost only", file=sys.stderr)
        host = "127.0.0.1"
    hosts = [host]
    if host not in ("127.0.0.1", "0.0.0.0"):
        hosts.append("127.0.0.1")  # the Stage on this machine (key shifting)

    from app.cli import listeners

    taken = listeners()
    picked = pick_port(hosts, args.port, taken)
    if picked is None:
        print(
            f"\nkaraoke: เปิดระบบไม่ได้ พอร์ต {args.port} ถึง {args.port + PORT_SPAN - 1} ถูกใช้หมด\n"
            f"  พอร์ต {args.port} ใช้โดย {_who(args.port, taken)}\n"
            f"  สิ่งที่ต้องทำ: ปิดโปรแกรมที่ไม่ใช้ แล้วสั่ง karaoke อีกครั้ง หรือเลือกพอร์ตอื่น เช่น  karaoke --port 9000",
            file=sys.stderr,
        )
        sys.exit(1)
    port, sockets = picked
    if port != args.port:
        print(
            f"\nkaraoke: พอร์ต {args.port} ถูกโปรแกรมอื่นใช้อยู่ ({_who(args.port, taken)})\n"
            f"  ไม่เป็นไร ระบบเปิดที่พอร์ต {port} แทน ลิงก์และ QR บนจอเปลี่ยนตามแล้ว\n"
            f"  แขกและหน้าเวทีบนเครื่องอื่นที่เคยเปิดลิงก์เดิมไว้ ให้สแกน QR หรือเปิดลิงก์ใหม่\n"
            f"  ถ้าต้องการใช้พอร์ต {args.port} เหมือนเดิม ให้ปิดโปรแกรมนั้น แล้วสั่ง karaoke อีกครั้ง\n"
        )
    args.port = port

    https = _https_server(hosts, args.https_port, taken, avoid=port) if args.https_port else None
    guest = (
        _guest_server(hosts, args.guest_port, taken, avoid={port, https[2] if https else 0})
        if args.guest_port
        else None
    )

    os.environ["KARAOKE_SERVE_HOST"] = host  # links, QR codes and the startup banner
    os.environ["KARAOKE_PORT"] = str(args.port)
    os.environ["KARAOKE_HTTPS_PORT"] = str(https[2] if https else 0)
    os.environ["KARAOKE_GUEST_PORT_OPEN"] = str(guest[2] if guest else 0)
    config = uvicorn.Config(
        "app.main:app",
        port=args.port,
        log_level="info",
        # Stop within seconds even while a Stage is still reading a video.
        timeout_graceful_shutdown=_GRACEFUL_S,
    )
    server = _Main(config)
    extras = [x for x in (https, guest) if x]
    server.ports = [args.port] + [x[2] for x in extras]
    logging.getLogger("uvicorn.error").addFilter(_QuietCutOffAtShutdown(server))
    from app import app_update

    app_update.set_restarter(server.restart)
    if not extras:
        try:
            server.run(sockets=sockets)
        except KeyboardInterrupt:
            pass  # Ctrl+C: uvicorn already shut down cleanly and passes the signal on
        finally:
            server.say_closed()
        _restart_if_asked(server, sockets)
        return
    server.partners = [x[0] for x in extras]

    async def both() -> None:
        # One process, one app: the room state is in memory and every port must see it.
        # The main server owns Ctrl+C for all. uvicorn passes the signal on once a
        # server's own shutdown is done; held until the others are done too, or it would
        # cut the HTTPS server off mid-shutdown (a video still going to a Stage on another
        # machine ended with "Exception in ASGI application").
        with server.capture_signals():
            tasks = [asyncio.create_task(srv.serve(sockets=socks)) for srv, socks, _ in extras]
            try:
                await server._serve(sockets)  # the app's startup/shutdown; no signals of its own
            finally:
                for srv, _, _ in extras:
                    srv.should_exit = True
                await asyncio.gather(*tasks, return_exceptions=True)

    loop_factory = getattr(config, "get_loop_factory", lambda: None)()
    try:
        if loop_factory is not None and sys.version_info >= (3, 12):
            asyncio.run(both(), loop_factory=loop_factory)  # uvloop when installed, as uvicorn does
        else:
            asyncio.run(both())
    except KeyboardInterrupt:
        pass  # Ctrl+C: both servers already shut down; uvicorn passes the signal on
    finally:
        server.say_closed()
    _restart_if_asked(server, sockets + [s for x in extras for s in x[1]])


_GRACEFUL_S = 5
# Ctrl+C always ends the server: if it is still running this long after, it is stopped
# hard (after noting in the log what held it up).
_HARD_STOP_S = 15


def _restart_if_asked(server: "_Main", sockets: list[socket.socket]) -> None:
    """After an update from Control: start again in this same terminal, with the same
    options, so the new code runs. The ports are let go first, or the new server would
    find them taken and move up."""
    if not server.restart_requested:
        return
    for sock in sockets:
        with contextlib.suppress(OSError):
            sock.close()
    cmd = [sys.executable, "-m", "app.serve", *sys.argv[1:]]
    print("\nkaraoke: รีสตาร์ทเพื่อใช้รุ่นใหม่...\n", flush=True)
    if os.name == "nt":
        # exec on Windows starts a new process and lets this one end, which would hand the
        # console back to karaoke.cmd: run the new server as a child and wait for it.
        import subprocess

        sys.exit(subprocess.call(cmd))
    os.execv(sys.executable, cmd)


class _Main(uvicorn.Server):
    """The server that owns Ctrl+C / TERM: it also tells the HTTPS and guest servers to
    stop."""

    partners: list[uvicorn.Server] = []
    restart_requested = False
    ports: list[int] = []
    _closing_said = False
    _closed_said = False

    def handle_exit(self, sig, frame) -> None:  # type: ignore[override]
        first = not self.should_exit
        super().handle_exit(sig, frame)
        for partner in self.partners:
            partner.should_exit = True
        if first:
            # Said at once, whatever the server is busy with, and kept in the log.
            print(f"\nkaraoke: กำลังปิดระบบ (พอร์ต {self._ports_text()})…", flush=True)
            threading.Thread(target=self._stop_hard_if_stuck, name="karaoke-stop", daemon=True).start()

    def _ports_text(self) -> str:
        return " และ ".join(str(p) for p in self.ports) or "-"

    def _stop_hard_if_stuck(self) -> None:
        time.sleep(_HARD_STOP_S)
        if self.restart_requested:
            return
        server_log.dump_threads(f"still running {_HARD_STOP_S} s after Ctrl+C")
        print(
            f"karaoke: ปิดไม่เสร็จใน {_HARD_STOP_S} วินาที จึงบังคับปิด (ปล่อยพอร์ต {self._ports_text()} แล้ว)"
            " — รายละเอียดอยู่ใน .cache/logs/karaoke.log",
            flush=True,
        )
        os._exit(0)

    def say_closed(self) -> None:
        if self._closed_said or self.restart_requested:
            return
        self._closed_said = True
        print(f"karaoke: ปิดระบบแล้ว ปล่อยพอร์ต {self._ports_text()} แล้ว", flush=True)

    def restart(self) -> None:
        """Stop every server; main() then starts this program again (app/app_update.py)."""
        self.restart_requested = True
        self.should_exit = True
        for partner in self.partners:
            partner.should_exit = True


class _QuietCutOffAtShutdown(logging.Filter):
    """While closing, a video a Stage is still downloading is cut off after the grace
    period: uvicorn reports that as a long "Exception in ASGI application" trace. It is
    expected then, so one plain line says it instead."""

    def __init__(self, server: uvicorn.Server) -> None:
        super().__init__()
        self.server = server

    def filter(self, record: logging.LogRecord) -> bool:
        if not self.server.should_exit:
            return True
        text = record.getMessage().strip()
        if text.endswith("timeout graceful shutdown exceeded"):
            return False  # said by the line below, for each video cut off
        if text != "Exception in ASGI application":
            return True
        exc = record.exc_info[1] if record.exc_info else None
        if not isinstance(exc, asyncio.CancelledError):
            return True
        print("karaoke: ตัดการส่งวิดีโอที่ยังค้างอยู่ (จอเวทีที่ยังโหลดไม่เสร็จ) — ปกติเมื่อปิดระบบ", flush=True)
        return False


class _NoSignals(uvicorn.Server):
    """A second server in the same process: the main one handles Ctrl+C and stops it."""

    def capture_signals(self):  # type: ignore[override]
        return contextlib.nullcontext()


def _https_server(
    hosts: list[str], wanted: int, taken: dict[int, set[int]], avoid: int
) -> tuple[uvicorn.Server, list[socket.socket], int] | None:
    """The HTTPS server for the Stage with its sockets and port, or None (with the reason)
    when it can't run. A busy port moves up like the HTTP one."""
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
    except (OSError, ValueError) as exc:
        print(f"karaoke: HTTPS off: can't make the certificate: {exc}", file=sys.stderr)
        return None
    picked = pick_port(hosts, wanted, taken, avoid=avoid)
    if picked is None:
        print(
            f"karaoke: ปิด HTTPS ไว้ เพราะพอร์ต {wanted} ถึง {wanted + PORT_SPAN - 1} ไม่ว่าง "
            "ระบบยังใช้ได้ตามปกติ แต่หน้าเวทีบนเครื่องอื่นจะเปลี่ยนคีย์เพลงไม่ได้",
            file=sys.stderr,
        )
        return None
    port, sockets = picked
    if port != wanted:
        print(
            f"karaoke: พอร์ต HTTPS {wanted} ถูกโปรแกรมอื่นใช้อยู่ ({_who(wanted, taken)}) "
            f"ใช้พอร์ต {port} แทน หน้าเวทีบนเครื่องอื่นให้เปิดลิงก์ใหม่ที่ขึ้นบนจอ\n"
        )
    config = uvicorn.Config(
        "app.main:app",
        port=port,
        log_level="info",
        lifespan="off",  # the HTTP server already runs the app's startup work
        timeout_graceful_shutdown=_GRACEFUL_S,
        ssl_certfile=str(cert),
        ssl_keyfile=str(key),
    )
    config.load()  # builds the TLS context now, so a new certificate can be loaded into it
    tls.set_live(config.ssl, hosts + [primary_ip() or ""])
    return _NoSignals(config), sockets, port


_SETTINGS = Path(__file__).resolve().parent.parent / ".cache" / "settings.json"


def saved_guest_port() -> int:
    """The guest port: KARAOKE_GUEST_PORT, else the one set in Control (0: none)."""
    env = os.environ.get("KARAOKE_GUEST_PORT")
    if env:
        try:
            return max(0, int(env))
        except ValueError:
            return 0
    try:
        import json

        port = json.loads(_SETTINGS.read_text(encoding="utf-8")).get("guest_port") or 0
        return int(port) if 0 < int(port) <= 65535 else 0
    except (OSError, ValueError, TypeError):
        return 0


def _bind_guest(hosts: list[str], port: int) -> list[socket.socket]:
    """The guest port's sockets. macOS lets a program open a port below 1024 (such as 80)
    without admin rights only on every network at once (0.0.0.0), so that is tried when
    the usual addresses are refused."""
    try:
        return _bind(hosts, port)
    except PermissionError:
        return _bind(["0.0.0.0"], port)


def _guest_server(
    hosts: list[str], wanted: int, taken: dict[int, set[int]], avoid: set[int]
) -> tuple[uvicorn.Server, list[socket.socket], int] | None:
    """A server on the guest port, or None (with the reason). The port doesn't move up
    when busy: the point of it is that guests type this one number."""
    skip = "ระบบยังใช้ได้ตามปกติ แขกใช้ลิงก์และ QR เดิม (พอร์ตหลัก)"
    if not 0 < wanted <= 65535:
        print(f"karaoke: พอร์ตสำหรับแขก {wanted} ใช้ไม่ได้ (ต้องอยู่ระหว่าง 1–65535) {skip}", file=sys.stderr)
        return None
    if wanted in avoid:
        print(f"karaoke: พอร์ตสำหรับแขก {wanted} ซ้ำกับพอร์ตของระบบ ไม่ต้องเปิดเพิ่ม", file=sys.stderr)
        return None
    if wanted in taken:
        print(
            f"karaoke: เปิดพอร์ตสำหรับแขก {wanted} ไม่ได้ เพราะถูกใช้โดย {_who(wanted, taken)} {skip}",
            file=sys.stderr,
        )
        return None
    try:
        sockets = _bind_guest(hosts, wanted)
    except PermissionError:
        print(
            f"karaoke: เปิดพอร์ตสำหรับแขก {wanted} ไม่ได้ เพราะพอร์ตต่ำกว่า 1024 ต้องใช้สิทธิ์ผู้ดูแลระบบ "
            f"(Linux: root หรือ setcap) {skip}",
            file=sys.stderr,
        )
        return None
    except OSError as exc:
        print(f"karaoke: เปิดพอร์ตสำหรับแขก {wanted} ไม่ได้ ({exc.strerror or exc}) {skip}", file=sys.stderr)
        return None
    config = uvicorn.Config(
        "app.main:app",
        port=wanted,
        log_level="info",
        lifespan="off",  # the main server already runs the app's startup work
        timeout_graceful_shutdown=_GRACEFUL_S,
    )
    return _NoSignals(config), sockets, wanted


if __name__ == "__main__":
    main()
