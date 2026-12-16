"""Backup and restore: keep a copy of the songs and data on another drive, and bring it
back on a new machine when this one fails.

A backup is a folder `karaoke-backup/` on the drive the host picks:

    karaoke-backup/
      backup.json        what was backed up, when, from which machine
      cache/             a copy of .cache/ (videos, lyrics, library, playlists, settings)

Each backup copies only files that are new or changed since the last one, so after the
first (long) run it takes seconds. Nothing is ever deleted from a backup: a song pruned
from this machine stays there, and a failing disk can't empty the copy.

Not copied: tls/ (this machine's HTTPS keys; a new machine makes its own, and the Stage
installs the new ca.crt), the host PIN and login keys (host_pin, host_session.key,
host_remember.key: a new machine makes its own PIN), and files still being written.

    karaoke backup /Volumes/MyDrive         from the command line
    karaoke restore /Volumes/MyDrive        on the new machine (stops the server first)
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

BACKUP_DIR_NAME = "karaoke-backup"
MANIFEST_NAME = "backup.json"

# Never copied: this machine's secrets, and work in progress.
_SKIP_DIRS = {"tls", "logs", "youtube_cookies.in_use"}
_SKIP_NAMES = {
    "host_remember.key", "host_session.key", "host_pin", "youtube_cookies.txt",
    "host_remember.tmp", "host_session.tmp", "host_pin.tmp", "room.tmp", "settings.tmp",
}
_SKIP_SUFFIXES = (".part", ".tmp", ".ytdl", ".lock", ".temp")
# Small files that hold what can't be downloaded again: the data-only zip takes these.
_DATA_SUFFIXES = (".json", ".lrc", ".txt")
_FREE_SPACE_MARGIN = 200 * 1024 * 1024


class BackupError(Exception):
    """A backup or restore that can't go ahead, with the reason in Thai for the host."""


@dataclass
class Progress:
    running: bool = False
    action: str = ""  # "backup" | "restore"
    done_files: int = 0
    total_files: int = 0
    done_bytes: int = 0
    total_bytes: int = 0
    started_at: float = 0.0
    error: str = ""
    result: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "action": self.action,
            "done_files": self.done_files,
            "total_files": self.total_files,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "error": self.error,
            "result": self.result,
        }


progress = Progress()
_lock = threading.Lock()


def _skipped(rel: Path) -> bool:
    if rel.parts and rel.parts[0] in _SKIP_DIRS:
        return True
    return rel.name in _SKIP_NAMES or rel.name.endswith(_SKIP_SUFFIXES) or rel.name.startswith(".")


def _files(root: Path) -> Iterator[tuple[Path, os.stat_result]]:
    """(path relative to root, stat) of every file worth copying under root."""
    if not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        rel_dir = here.relative_to(root)
        dirnames[:] = [d for d in dirnames if not _skipped(rel_dir / d)]
        for name in filenames:
            rel = rel_dir / name
            if _skipped(rel):
                continue
            try:
                yield rel, (here / name).stat()
            except OSError:
                continue  # gone meanwhile


def _needs_copy(src: os.stat_result, dst: Path, newer_only: bool) -> bool:
    try:
        d = dst.stat()
    except OSError:
        return True
    # copy2 keeps the time, so a file copied before compares equal
    if newer_only:  # restore: a file changed here since the backup stays
        return src.st_mtime > d.st_mtime + 1
    return d.st_size != src.st_size or abs(src.st_mtime - d.st_mtime) > 1


def _copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".part")
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def check_backup_place(place: str | Path) -> Path:
    """The folder a backup goes into, checked: it must exist and take files."""
    raw = str(place or "").strip()
    if not raw:
        raise BackupError("ยังไม่ได้เลือกที่เก็บสำรอง")
    root = Path(raw).expanduser()
    if not root.is_absolute():
        raise BackupError("ที่เก็บสำรองต้องเป็นตำแหน่งเต็ม เช่น /Volumes/MyDrive หรือ E:\\")
    if not root.is_dir():
        raise BackupError(f"ไม่พบโฟลเดอร์ {root} (เสียบไดรฟ์แล้วหรือยัง?)")
    target = root if root.name == BACKUP_DIR_NAME else root / BACKUP_DIR_NAME
    try:
        target.mkdir(exist_ok=True)
        probe = target / ".write-test"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        raise BackupError(f"เขียนไฟล์ลง {root} ไม่ได้ ({exc.strerror or exc})") from exc
    return target


def find_backup(place: str | Path) -> Path:
    """The karaoke-backup folder at `place` (the folder itself or the drive holding it)."""
    root = Path(str(place or "").strip()).expanduser()
    for candidate in (root, root / BACKUP_DIR_NAME):
        if (candidate / MANIFEST_NAME).is_file() and (candidate / "cache").is_dir():
            return candidate
    raise BackupError(f"ไม่พบข้อมูลสำรองที่ {root} (ต้องมีโฟลเดอร์ {BACKUP_DIR_NAME} ที่มี {MANIFEST_NAME})")


def read_manifest(backup: Path) -> dict[str, Any]:
    try:
        data = json.loads((backup / MANIFEST_NAME).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _start(action: str) -> None:
    with _lock:
        if progress.running:
            raise BackupError("กำลังสำรองหรือกู้คืนอยู่ รอให้เสร็จก่อน")
        progress.running = True
        progress.action = action
        progress.done_files = progress.total_files = 0
        progress.done_bytes = progress.total_bytes = 0
        progress.started_at = time.time()
        progress.error = ""
        progress.result = {}


def _copy_all(
    src_root: Path,
    dst_root: Path,
    newer_only: bool,
    on_file: Callable[[], None] | None,
    free_check: Path | None,
) -> dict[str, int]:
    todo: list[tuple[Path, int]] = []
    kept = 0
    for rel, st in _files(src_root):
        if _needs_copy(st, dst_root / rel, newer_only):
            todo.append((rel, st.st_size))
        else:
            kept += 1
    need = sum(size for _rel, size in todo)
    progress.total_files = len(todo)
    progress.total_bytes = need
    if free_check is not None and need:
        free = shutil.disk_usage(free_check).free
        if free < need + _FREE_SPACE_MARGIN:
            raise BackupError(
                f"พื้นที่ไม่พอ: ต้องใช้อีก {need / 1e9:.1f} GB แต่ว่างอยู่ {free / 1e9:.1f} GB"
            )
    copied = failed = 0
    for rel, size in todo:
        try:
            _copy_file(src_root / rel, dst_root / rel)
            copied += 1
        except OSError as exc:
            failed += 1
            print(f"[Backup] copying {rel} failed: {exc}", flush=True)
        progress.done_files += 1
        progress.done_bytes += size
        if on_file:
            on_file()
    return {"copied": copied, "kept": kept, "failed": failed, "bytes": need}


def backup(cache_dir: Path, place: str | Path, on_file: Callable[[], None] | None = None) -> dict[str, Any]:
    """Copy what is new or changed in cache_dir to the backup at `place`."""
    target = check_backup_place(place)
    _start("backup")
    try:
        counts = _copy_all(cache_dir, target / "cache", newer_only=False, on_file=on_file, free_check=target)
        files = sizes = 0
        for _rel, st in _files(target / "cache"):
            files += 1
            sizes += st.st_size
        manifest = {
            "version": 1,
            "made_at": int(time.time()),
            "machine": socket.gethostname(),
            "files": files,
            "bytes": sizes,
        }
        (target / MANIFEST_NAME).write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        result = {**counts, **manifest, "place": str(target)}
        progress.result = result
        return result
    except BackupError as exc:
        progress.error = str(exc)
        raise
    except OSError as exc:
        progress.error = f"สำรองไม่สำเร็จ: {exc.strerror or exc}"
        raise BackupError(progress.error) from exc
    finally:
        progress.running = False


def restore(cache_dir: Path, place: str | Path, on_file: Callable[[], None] | None = None) -> dict[str, Any]:
    """Bring a backup (folder or data-only zip) back into cache_dir. Run it while the
    server is stopped: the library and settings are read when it starts."""
    src = Path(str(place or "").strip()).expanduser()
    if src.is_file() and src.suffix.lower() == ".zip":
        return restore_zip(cache_dir, src)
    backup_dir = find_backup(src)
    _start("restore")
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        counts = _copy_all(backup_dir / "cache", cache_dir, newer_only=True, on_file=on_file, free_check=cache_dir)
        result = {**counts, **read_manifest(backup_dir), "place": str(backup_dir)}
        progress.result = result
        return result
    except BackupError as exc:
        progress.error = str(exc)
        raise
    except OSError as exc:
        progress.error = f"กู้คืนไม่สำเร็จ: {exc.strerror or exc}"
        raise BackupError(progress.error) from exc
    finally:
        progress.running = False


def data_zip_bytes(cache_dir: Path) -> bytes:
    """A zip of the small files that can't be downloaded again (library, playlists,
    settings, lyrics and their timing), without the videos. A few MB."""
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, _st in _files(cache_dir):
            if rel.parts and rel.parts[0] == "models":
                continue
            if rel.name.endswith(_DATA_SUFFIXES):
                zf.write(cache_dir / rel, f"cache/{rel.as_posix()}")
        zf.writestr(MANIFEST_NAME, json.dumps(
            {"version": 1, "made_at": int(time.time()), "machine": socket.gethostname(), "data_only": True},
            ensure_ascii=False,
        ))
    return buf.getvalue()


def restore_zip(cache_dir: Path, zip_path: Path) -> dict[str, Any]:
    """Bring back a data-only zip: its files replace the ones here."""
    copied = 0
    cache_dir.mkdir(parents=True, exist_ok=True)
    root = cache_dir.resolve()
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = info.filename
                if info.is_dir() or not name.startswith("cache/"):
                    continue
                rel = Path(name[len("cache/"):])
                dst = (cache_dir / rel).resolve()
                if root not in dst.parents or _skipped(rel):
                    continue  # nothing outside .cache, nothing secret
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp = dst.with_name(dst.name + ".part")
                with zf.open(info) as fin, open(tmp, "wb") as fout:
                    shutil.copyfileobj(fin, fout)
                os.replace(tmp, dst)
                copied += 1
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(f"อ่านไฟล์ {zip_path.name} ไม่ได้: {exc}") from exc
    return {"copied": copied, "kept": 0, "failed": 0, "place": str(zip_path), "data_only": True}


def places() -> list[dict[str, str]]:
    """Drives that could hold a backup: external drives first, then the home folder."""
    out: list[dict[str, str]] = []
    if os.name == "nt":
        import string

        system = (os.environ.get("SystemDrive") or "C:").upper()
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.isdir(root) and not root.upper().startswith(system):
                out.append({"path": root, "label": f"ไดรฟ์ {letter}:"})
    else:
        volumes = Path("/Volumes")
        if volumes.is_dir():  # macOS
            for v in sorted(volumes.iterdir()):
                if v.is_dir() and not v.is_symlink() and v.name not in ("Macintosh HD", "Recovery"):
                    out.append({"path": str(v), "label": v.name})
        for base in (Path("/media") / os.environ.get("USER", ""), Path("/mnt")):  # Linux
            if base.is_dir():
                for v in sorted(base.iterdir()):
                    if v.is_dir():
                        out.append({"path": str(v), "label": v.name})
    home = Path.home()
    out.append({"path": str(home), "label": "โฟลเดอร์ผู้ใช้ (เครื่องนี้ ใช้ได้เมื่อย้ายไฟล์เอง)"})
    return out
