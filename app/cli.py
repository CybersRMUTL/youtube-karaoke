"""The `karaoke` command, the same on macOS, Linux and Windows.

    karaoke                   stop the karaoke server already on the port, then start a new one
    karaoke stop              only stop it
    karaoke --port 8080       start on another port (KARAOKE_PORT works too)
    karaoke stop --port 8080
    karaoke --https-port 0    no HTTPS for the Stage (default: HTTPS on 8443)
    karaoke --reload          other options go to uvicorn itself

Only a karaoke server (app.serve or app.main:app) is ever stopped: a port used by another
program is reported and left alone. The wrappers (scripts/karaoke, karaoke.cmd from
install.ps1) run this with the project's own Python.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OURS = ("app.serve", "app.main:app")
WINDOWS = os.name == "nt"


def port_from(args: list[str], default: int) -> int:
    """The port this run uses: --port N / --port=N in args (last wins), else default."""
    port = default
    for i, a in enumerate(args):
        if a.startswith("--port="):
            port = int(a.split("=", 1)[1])
        elif a == "--port" and i + 1 < len(args):
            port = int(args[i + 1])
    return port


def only_serve_options(args: list[str]) -> bool:
    """True when every option is one app.serve understands (--port / --host / --https-port);
    anything else (e.g. --reload) means running uvicorn directly."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--port", "--host", "--https-port"):
            i += 2
            continue
        if not a.startswith(("--port=", "--host=", "--https-port=")):
            return False
        i += 1
    return True


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def listening_pids(port: int) -> set[int]:
    """Processes listening on this TCP port."""
    if WINDOWS:
        pids = set()
        for line in _run(["netstat", "-ano", "-p", "TCP"]).splitlines():
            parts = line.split()
            # Proto  Local Address  Foreign Address  State  PID
            if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].rsplit(":", 1)[-1] == str(port):
                if parts[4].isdigit():
                    pids.add(int(parts[4]))
        return pids
    out = _run(["lsof", "-nP", f"-tiTCP:{port}", "-sTCP:LISTEN"])
    return {int(p) for p in out.split() if p.isdigit()}


def command_line(pid: int) -> str:
    if WINDOWS:
        return _run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"]
        ).strip()
    return _run(["ps", "-o", "command=", "-p", str(pid)]).strip()


def parent_pid(pid: int) -> int | None:
    if WINDOWS:
        out = _run(
            ["powershell", "-NoProfile", "-Command",
             f"(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').ParentProcessId"]
        ).strip()
    else:
        out = _run(["ps", "-o", "ppid=", "-p", str(pid)]).strip()
    return int(out) if out.isdigit() else None


def is_ours(cmd: str) -> bool:
    return any(mark in cmd for mark in OURS)


def _port_busy(port: int) -> bool:
    return bool(listening_pids(port))


def _kill(pids: list[int], force: bool) -> None:
    for pid in pids:
        if WINDOWS:
            # A console program can't be asked to quit from outside: end it (and its children).
            _run(["taskkill", "/PID", str(pid), "/T", "/F"])
        else:
            try:
                os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass


def stop_server(port: int) -> bool:
    """Stop the karaoke server on this port. False (and nothing stopped) when the port
    belongs to another program."""
    pids = listening_pids(port)
    if not pids:
        return True
    ours: list[int] = []
    other: list[str] = []
    for pid in sorted(pids):
        cmd = command_line(pid)
        if is_ours(cmd):
            ours.append(pid)
            # With --reload the listening worker has a reloader parent: stop that too.
            ppid = parent_pid(pid)
            if ppid and ppid not in ours and is_ours(command_line(ppid)):
                ours.append(ppid)
        else:
            other.append(f"{pid}: {cmd or '?'}")
    if other:
        print(f"karaoke: port {port} is used by another program, not stopping it:", file=sys.stderr)
        for line in other:
            print(f"  {line}", file=sys.stderr)
        return False
    print(f"karaoke: stopping the server on port {port} (pid {' '.join(map(str, ours))})")
    _kill(ours, force=False)
    for _ in range(50):  # up to 10 s for a clean shutdown
        if not _port_busy(port):
            return True
        time.sleep(0.2)
    print("karaoke: still running after 10 s, forcing it to stop", file=sys.stderr)
    _kill(ours, force=True)
    time.sleep(0.5)
    return True


def _start(args: list[str], port: int) -> int:
    os.chdir(REPO)  # app imports and .cache/ are relative to the project folder
    if only_serve_options(args):
        cmd = [sys.executable, "-m", "app.serve", "--port", str(port), *args]
        env = None
    else:
        from app.netinfo import primary_ip

        host = os.environ.get("KARAOKE_HOST") or primary_ip() or "0.0.0.0"
        env = {**os.environ, "KARAOKE_SERVE_HOST": host, "KARAOKE_PORT": str(port)}
        cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", host, "--port", str(port), *args]
    if WINDOWS:
        # Windows has no exec: run it and pass Ctrl+C through as its exit.
        try:
            return subprocess.call(cmd, env=env)
        except KeyboardInterrupt:
            return 0
    if env is not None:
        os.environ.update(env)
    os.execv(sys.executable, cmd)
    return 0  # not reached


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    action = "start"
    if args and args[0] == "stop":
        action = "stop"
        args = args[1:]
    if args and args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    try:
        port = port_from(args, int(os.environ.get("KARAOKE_PORT") or 8000))
    except ValueError:
        print("karaoke: --port needs a number", file=sys.stderr)
        return 2
    if not stop_server(port):
        return 1
    if action == "stop":
        return 0
    return _start(args, port)


if __name__ == "__main__":
    sys.exit(main())
