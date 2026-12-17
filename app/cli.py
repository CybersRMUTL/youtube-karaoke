"""The `karaoke` command, the same on macOS, Linux and Windows.

    karaoke                   stop the karaoke server already running, then start a new one
    karaoke stop              only stop it
    karaoke --port 8080       start on another port (KARAOKE_PORT works too)
    karaoke stop --port 8080
    karaoke --https-port 0    no HTTPS for the Stage (default: HTTPS on 8443)
    karaoke --guest-port 80   one more port, for the guests' request page only
    karaoke --reload          other options go to uvicorn itself
    karaoke backup <folder>   copy songs and data to a drive (only what is new)
    karaoke restore <folder>  on a new machine: bring a backup back (stops the server)

Only a karaoke server (app.serve or app.main:app) is ever stopped, never another program.
When another program holds the port, app.serve moves to the next free one (8001, 8002, ...)
and says so; `karaoke` and `karaoke stop` look for our server on those ports too. The wrappers (scripts/karaoke, karaoke.cmd from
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
PORT_SPAN = 20  # a busy port moves up to 19 ports up (app/serve.py), and stop looks there too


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
    """True when every option is one app.serve understands (--port / --host / --https-port /
    --guest-port);
    anything else (e.g. --reload) means running uvicorn directly."""
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("--port", "--host", "--https-port", "--guest-port"):
            i += 2
            continue
        if not a.startswith(("--port=", "--host=", "--https-port=", "--guest-port=")):
            return False
        i += 1
    return True


def _run(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def listeners() -> dict[int, set[int]]:
    """Every listening TCP port on this machine, with the processes listening on it."""
    found: dict[int, set[int]] = {}
    if WINDOWS:
        for line in _run(["netstat", "-ano", "-p", "TCP"]).splitlines():
            parts = line.split()
            # Proto  Local Address  Foreign Address  State  PID
            if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[4].isdigit():
                port = parts[1].rsplit(":", 1)[-1]
                if port.isdigit():
                    found.setdefault(int(port), set()).add(int(parts[4]))
        return found
    pid = None
    for line in _run(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fpn"]).splitlines():
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            port = line.rsplit(":", 1)[-1]
            if port.isdigit():
                found.setdefault(int(port), set()).add(pid)
    return found


def listening_pids(port: int) -> set[int]:
    """Processes listening on this TCP port."""
    return listeners().get(port, set())


def describe(pids: set[int]) -> str:
    """'pid: command' of the first process, for telling the user who holds a port."""
    if not pids:
        return "?"
    pid = min(pids)
    cmd = command_line(pid) or "?"
    return f"pid {pid}: {cmd[:80]}"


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
    """Stop our karaoke server, on this port or one it moved to (port .. port+19), and
    leave every other program alone. True when one was stopped."""
    span = range(port, port + PORT_SPAN)
    held = {p: pids for p, pids in listeners().items() if p in span}
    ours: list[int] = []
    ports: set[int] = set()
    for p, pids in held.items():
        for pid in sorted(pids):
            if pid in ours or not is_ours(command_line(pid)):
                continue
            ours.append(pid)
            ports.add(p)
            # With --reload the listening worker has a reloader parent: stop that too.
            ppid = parent_pid(pid)
            if ppid and ppid not in ours and is_ours(command_line(ppid)):
                ours.append(ppid)
    if not ours:
        return False
    where = ", ".join(map(str, sorted(ports)))
    print(f"karaoke: ปิดระบบคาราโอเกะที่เปิดอยู่ (พอร์ต {where})")
    _kill(ours, force=False)
    for _ in range(50):  # up to 10 s for a clean shutdown
        if not any(set(ours) & listening_pids(p) for p in ports):
            return True
        time.sleep(0.2)
    print("karaoke: ยังไม่ปิดหลังรอ 10 วินาที จึงบังคับปิด", file=sys.stderr)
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


def _progress_line(done: int, total: int) -> None:
    if total and (done == total or done % 25 == 0):
        print(f"\r  {done}/{total} ไฟล์", end="" if done < total else "\n", flush=True)


def backup_or_restore(action: str, args: list[str]) -> int:
    from app import backup_service

    if not args or args[0].startswith("-"):
        print(f"karaoke: ใช้แบบนี้  karaoke {action} <โฟลเดอร์หรือไดรฟ์>", file=sys.stderr)
        return 2
    place = args[0]
    cache = REPO / ".cache"
    p = backup_service.progress
    tick = lambda: _progress_line(p.done_files, p.total_files)  # noqa: E731
    try:
        if action == "backup":
            print(f"karaoke: สำรองไปที่ {place} (คัดลอกเฉพาะไฟล์ใหม่หรือที่เปลี่ยน)")
            r = backup_service.backup(cache, place, on_file=tick)
            print(f"karaoke: สำรองเสร็จ คัดลอก {r['copied']} ไฟล์ ข้อมูลสำรองมี {r['files']} ไฟล์"
                  f" ({r['bytes'] / 1e9:.1f} GB) ที่ {r['place']}")
        else:
            port = port_from(args[1:], int(os.environ.get("KARAOKE_PORT") or 8000))
            stop_server(port)  # the server reads the library and settings when it starts
            print(f"karaoke: กู้คืนจาก {place}")
            r = backup_service.restore(cache, place, on_file=tick)
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["made_at"])) if r.get("made_at") else "?"
            print(f"karaoke: กู้คืนเสร็จ คัดลอก {r['copied']} ไฟล์ (ข้อมูลสำรองจากเครื่อง"
                  f" {r.get('machine', '?')} เมื่อ {when})")
            print("karaoke: เปิดระบบด้วยคำสั่ง  karaoke  แล้วติดตั้ง ca.crt ใหม่บนเครื่องจอเวที"
                  " (ใบรับรอง HTTPS สร้างใหม่บนเครื่องนี้)")
        if r.get("failed"):
            print(f"karaoke: คัดลอกไม่ได้ {r['failed']} ไฟล์ (ดูรายชื่อด้านบน)", file=sys.stderr)
            return 1
        return 0
    except backup_service.BackupError as exc:
        print(f"\nkaraoke: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("backup", "restore"):
        return backup_or_restore(args[0], args[1:])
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
    stopped = stop_server(port)
    if action == "stop":
        if not stopped:
            print("karaoke: ไม่มีระบบคาราโอเกะเปิดอยู่")
        return 0
    if not only_serve_options(args):
        # uvicorn directly (e.g. --reload) can't move to another port: say what to do.
        pids = listening_pids(port)
        if pids:
            print(
                f"karaoke: พอร์ต {port} ถูกโปรแกรมอื่นใช้อยู่ ({describe(pids)})\n"
                f"         ปิดโปรแกรมนั้น หรือเลือกพอร์ตอื่น เช่น  karaoke --port {port + 80} ...",
                file=sys.stderr,
            )
            return 1
    return _start(args, port)


if __name__ == "__main__":
    sys.exit(main())
