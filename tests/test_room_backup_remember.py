"""The queue survives a restart, backups copy only what changed and come back on a new
machine, and a device that remembers the passcode is forgotten when the PIN changes."""
from __future__ import annotations

import asyncio
import io
import json
import os
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, backup_service
from app import main as app_main
from app.auth import REMEMBER_COOKIE_NAME, SESSION_COOKIE_NAME, get_host_pin
from app.state_manager import KaraokeStateManager


def _song(vid: str, who: str = "ต้น") -> dict:
    return {"video_id": vid, "title": f"เพลง {vid}", "duration": 200, "requested_by": who}


# --- The queue on disk ----------------------------------------------------------------


def test_queue_and_song_on_stage_come_back_after_a_restart(tmp_path):
    path = tmp_path / "room.json"
    first = KaraokeStateManager()
    first.restore_room(path)  # nothing there yet
    asyncio.run(first.enqueue(_song("aaaaaaaaaaa"), play_now=True))
    asyncio.run(first.enqueue(_song("bbbbbbbbbbb", "มิ้นท์")))
    asyncio.run(first.enqueue(_song("ccccccccccc")))
    first.playback["position"] = 73.0
    first.playback["is_playing"] = False
    first.save_room(force=True)
    kept_ids = [q["queue_id"] for q in first.queue]

    second = KaraokeStateManager()
    assert second.restore_room(path) == 3
    # The song left on stage waits at the top of the queue; the stage starts empty.
    assert second.current_song is None
    assert [q["video_id"] for q in second.queue] == ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]
    assert [q["queue_id"] for q in second.queue[1:]] == kept_ids  # guests still own their songs
    assert second.queue[1]["requested_by"] == "มิ้นท์"
    assert second.playback["is_playing"] is False
    # Play starts it from the beginning.
    asyncio.run(second.update_playback(is_playing=True))
    assert second.current_song["video_id"] == "aaaaaaaaaaa"
    assert second.playback["position"] == 0.0


def test_queue_is_written_when_it_changes_and_not_otherwise(tmp_path):
    path = tmp_path / "room.json"
    st = KaraokeStateManager()
    st.restore_room(path)
    asyncio.run(st.enqueue(_song("aaaaaaaaaaa")))
    assert json.loads(path.read_text())["queue"][0]["video_id"] == "aaaaaaaaaaa"
    before = path.stat().st_mtime_ns
    time.sleep(0.01)
    st.save_room()  # nothing changed
    assert path.stat().st_mtime_ns == before
    asyncio.run(st.clear_queue())
    assert json.loads(path.read_text())["queue"] == []


def test_a_broken_or_strange_room_file_is_ignored(tmp_path):
    path = tmp_path / "room.json"
    path.write_text("{not json")
    st = KaraokeStateManager()
    assert st.restore_room(path) == 0
    path.write_text(json.dumps({"queue": [{"title": "no id"}, "x", _song("ddddddddddd")]}))
    assert st.restore_room(path) == 1
    assert st.queue[0]["video_id"] == "ddddddddddd"


def test_a_state_manager_without_a_room_file_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    st = KaraokeStateManager()
    asyncio.run(st.enqueue(_song("aaaaaaaaaaa")))
    assert not list(tmp_path.iterdir())


# --- Remember the passcode ------------------------------------------------------------


def test_remembered_device_stays_signed_in_until_the_pin_changes(monkeypatch):
    client = TestClient(app_main.app)
    res = client.post("/api/auth/login", json={"pin": get_host_pin(), "remember": True})
    assert res.status_code == 200
    assert client.cookies.get(REMEMBER_COOKIE_NAME)

    # The session ends (or the server restarts): the remembered device still gets in
    client.cookies.delete(SESSION_COOKIE_NAME)
    assert "HOST ONLY" not in client.get("/control").text
    assert client.get("/api/auth/remember").json()["remembered"] is True
    assert client.post("/api/queue/next").status_code == 200

    # A new PIN: the device is forgotten and its cookie removed
    monkeypatch.setattr(auth, "_HOST_PIN", "975310")
    page = client.get("/control")
    assert "HOST ONLY" in page.text
    assert REMEMBER_COOKIE_NAME in page.headers.get("set-cookie", "")
    assert client.post("/api/queue/next").status_code == 401


def test_login_without_remember_and_the_toggle_in_control():
    client = TestClient(app_main.app)
    client.post("/api/auth/login", json={"pin": get_host_pin()})
    assert client.cookies.get(REMEMBER_COOKIE_NAME) is None
    assert client.get("/api/auth/remember").json()["remembered"] is False

    assert client.post("/api/auth/remember", json={"remember": True}).json()["remembered"] is True
    assert client.get("/api/auth/remember").json()["remembered"] is True
    assert client.post("/api/auth/remember", json={"remember": False}).json()["remembered"] is False
    assert client.cookies.get(REMEMBER_COOKIE_NAME) is None


def test_logging_out_forgets_the_device_and_guests_cant_remember():
    client = TestClient(app_main.app)
    client.post("/api/auth/login", json={"pin": get_host_pin(), "remember": True})
    client.post("/api/auth/logout")
    assert client.cookies.get(REMEMBER_COOKIE_NAME) is None
    assert "HOST ONLY" in client.get("/control").text
    assert TestClient(app_main.app).post("/api/auth/remember", json={"remember": True}).status_code == 401


def test_a_forged_or_expired_remember_cookie_is_refused(tmp_path, monkeypatch):
    key = tmp_path / "k.key"
    good = auth.create_remember_token(key)
    assert auth.verify_remember_token(good, key)
    issued, sig = good.split(".")
    assert not auth.verify_remember_token(f"{issued}.{'0' * len(sig)}", key)
    assert not auth.verify_remember_token("abc.def", key)
    monkeypatch.setattr(auth, "REMEMBER_TTL_SEC", -1)
    assert not auth.verify_remember_token(good, key)


# --- Backup and restore ---------------------------------------------------------------


def _fake_cache(root: Path) -> Path:
    cache = root / ".cache"
    (cache / "tls").mkdir(parents=True)
    (cache / "tls" / "ca.key").write_text("secret")
    (cache / "abcdefghijk.mp4").write_bytes(b"v" * 1000)
    (cache / "abcdefghijk.lyrics.json").write_text('{"lines": []}')
    (cache / "abcdefghijk.ai").mkdir()
    (cache / "abcdefghijk.ai" / "inst.npy").write_bytes(b"i" * 10)
    (cache / "library.json").write_text('{"songs": []}')
    (cache / "settings.json").write_text("{}")
    (cache / "host_remember.key").write_bytes(b"k" * 32)
    (cache / "half.mp4.part").write_bytes(b"p")
    return cache


def test_backup_copies_everything_but_secrets_then_only_what_changed(tmp_path):
    cache = _fake_cache(tmp_path)
    drive = tmp_path / "drive"
    drive.mkdir()

    first = backup_service.backup(cache, drive)
    saved = drive / "karaoke-backup" / "cache"
    assert first["copied"] == 5 and first["failed"] == 0
    assert (saved / "abcdefghijk.mp4").read_bytes() == b"v" * 1000
    assert (saved / "abcdefghijk.ai" / "inst.npy").exists()
    assert not (saved / "tls").exists()
    assert not (saved / "host_remember.key").exists()
    assert not (saved / "half.mp4.part").exists()
    manifest = json.loads((drive / "karaoke-backup" / "backup.json").read_text())
    assert manifest["files"] == 5

    again = backup_service.backup(cache, drive)
    assert again["copied"] == 0 and again["kept"] == 5

    (cache / "library.json").write_text('{"songs": [1]}')
    (cache / "abcdefghijk.mp4").unlink()  # pruned here: stays in the backup
    third = backup_service.backup(cache, drive)
    assert third["copied"] == 1
    assert (saved / "library.json").read_text() == '{"songs": [1]}'
    assert (saved / "abcdefghijk.mp4").exists()


def test_restore_on_a_new_machine_brings_it_all_back(tmp_path):
    cache = _fake_cache(tmp_path / "old")
    drive = tmp_path / "drive"
    drive.mkdir()
    backup_service.backup(cache, drive)

    new_cache = tmp_path / "new" / ".cache"
    result = backup_service.restore(new_cache, drive)  # the drive, or the folder itself
    assert result["copied"] == 5
    assert (new_cache / "abcdefghijk.mp4").read_bytes() == b"v" * 1000
    assert (new_cache / "library.json").exists()
    assert not (new_cache / "tls").exists()
    assert backup_service.restore(new_cache, drive / "karaoke-backup")["copied"] == 0

    # newer data on this machine is not overwritten by an older backup
    (new_cache / "settings.json").write_text('{"newer": true}')
    future = time.time() + 100
    os.utime(new_cache / "settings.json", (future, future))
    backup_service.restore(new_cache, drive)
    assert json.loads((new_cache / "settings.json").read_text()) == {"newer": True}


def test_backup_and_restore_say_what_is_wrong(tmp_path, monkeypatch):
    cache = _fake_cache(tmp_path)
    with pytest.raises(backup_service.BackupError, match="ไม่พบโฟลเดอร์"):
        backup_service.backup(cache, tmp_path / "unplugged")
    with pytest.raises(backup_service.BackupError, match="ตำแหน่งเต็ม"):
        backup_service.backup(cache, "relative/place")
    with pytest.raises(backup_service.BackupError, match="ไม่พบข้อมูลสำรอง"):
        backup_service.restore(cache, tmp_path)

    drive = tmp_path / "small"
    drive.mkdir()
    monkeypatch.setattr(backup_service.shutil, "disk_usage", lambda _p: type("U", (), {"free": 10})())
    with pytest.raises(backup_service.BackupError, match="พื้นที่ไม่พอ"):
        backup_service.backup(cache, drive)
    assert backup_service.progress.running is False


def test_data_zip_holds_the_small_files_and_restores_safely(tmp_path):
    cache = _fake_cache(tmp_path / "old")
    data = backup_service.data_zip_bytes(cache)
    names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
    assert "cache/library.json" in names and "cache/abcdefghijk.lyrics.json" in names
    assert not any(n.endswith(".mp4") or "tls" in n or "remember" in n for n in names)

    # a zip that tries to write outside .cache gets only its safe files restored
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("cache/../../evil.txt", "x")
        zf.writestr("cache/playlists.json", "[]")
    new_cache = tmp_path / "new" / ".cache"
    result = backup_service.restore(new_cache, bad)
    assert result["copied"] == 1
    assert (new_cache / "playlists.json").exists()
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "new" / "evil.txt").exists()

    good = tmp_path / "data.zip"
    good.write_bytes(data)
    assert backup_service.restore(new_cache, good)["copied"] == 3


def _wait_for_backup(timeout: float = 5.0) -> None:
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(0.05)
        if not backup_service.progress.running:
            return
    raise AssertionError("backup still running")


def test_backup_from_control(tmp_path, monkeypatch):
    cache = _fake_cache(tmp_path)
    monkeypatch.setattr(app_main.yt_settings, "CACHE_DIR", cache)
    drive = tmp_path / "drive"
    drive.mkdir()
    client = TestClient(app_main.app)
    assert client.get("/api/backup").status_code == 401
    client.post("/api/auth/login", json={"pin": get_host_pin()})

    bad = client.post("/api/backup/settings", json={"place": str(tmp_path / "nope"), "auto": True})
    assert bad.status_code == 400 and "ไม่พบโฟลเดอร์" in bad.json()["detail"]
    assert client.post("/api/backup/run").status_code == 400  # no place yet

    saved = client.post("/api/backup/settings", json={"place": str(drive), "auto": True}).json()
    assert saved["place"] == str(drive) and saved["auto"] is True
    assert client.post("/api/backup/run").status_code == 200
    _wait_for_backup()
    status = client.get("/api/backup").json()
    assert status["last"]["ok"] is True and status["last"]["copied"] == 5
    assert status["places"]  # drives to pick from
    assert (drive / "karaoke-backup" / "cache" / "abcdefghijk.mp4").exists()

    z = client.get("/api/backup/data.zip")
    assert z.status_code == 200 and z.headers["content-type"] == "application/zip"


def test_karaoke_backup_and_restore_commands(tmp_path, monkeypatch, capsys):
    from app import cli

    old = tmp_path / "old"
    _fake_cache(old)
    drive = tmp_path / "drive"
    drive.mkdir()
    monkeypatch.setattr(cli, "REPO", old)
    assert cli.main(["backup", str(drive)]) == 0
    assert "สำรองเสร็จ" in capsys.readouterr().out

    new = tmp_path / "new"
    new.mkdir()
    monkeypatch.setattr(cli, "REPO", new)
    stopped = []
    monkeypatch.setattr(cli, "stop_server", lambda port: stopped.append(port) or False)
    assert cli.main(["restore", str(drive)]) == 0
    assert stopped == [8000]
    assert (new / ".cache" / "abcdefghijk.mp4").exists()
    assert "กู้คืนเสร็จ" in capsys.readouterr().out
    assert cli.main(["restore"]) == 2
