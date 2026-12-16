"""What the server prints also goes to a file: .cache/logs/karaoke.log.

The terminal still shows everything as before (and Ctrl+C still shows the server
closing); the file is there to look back at later, e.g. when YouTube blocked a
download an hour ago. It is started again from empty past 5 MB, the old one kept as
karaoke.log.1, so it never grows without end.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import TextIO

LOG_DIR = Path(__file__).resolve().parent.parent / ".cache" / "logs"
LOG_PATH = LOG_DIR / "karaoke.log"
_MAX_BYTES = 5 * 1024 * 1024


class _Both:
    """A stream that writes to the terminal and to the log file."""

    def __init__(self, screen: TextIO, file: TextIO, lock: threading.Lock) -> None:
        self._screen = screen
        self._file = file
        self._lock = lock

    def write(self, text: str) -> int:
        n = self._screen.write(text)
        with self._lock:
            try:
                self._file.write(text)
                self._file.flush()
            except (OSError, ValueError):
                pass  # the disk is full or the file was closed: the terminal still works
        return n

    def flush(self) -> None:
        self._screen.flush()

    def isatty(self) -> bool:
        return self._screen.isatty()

    def fileno(self) -> int:
        return self._screen.fileno()

    def __getattr__(self, name: str):
        return getattr(self._screen, name)


def start(path: Path | None = None) -> Path | None:
    """Copy stdout and stderr to the log file from now on. Returns its path, or None if
    it could not be opened (the server runs as before, terminal only)."""
    path = path or LOG_PATH
    if isinstance(sys.stdout, _Both):
        return path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > _MAX_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        file = open(path, "a", encoding="utf-8", buffering=1)
        file.write(f"\n===== karaoke started {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    except OSError as exc:
        print(f"karaoke: cannot write the log file {path}: {exc}", file=sys.stderr)
        return None
    lock = threading.Lock()
    sys.stdout = _Both(sys.stdout, file, lock)
    sys.stderr = _Both(sys.stderr, file, lock)
    return path
