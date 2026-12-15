"""The program's own update (Control > settings > ระบบ): new commits on the remote are listed,
a plain fast-forward is pulled with one click, and a checkout with its own edits or
commits is never touched. Works on throwaway local repositories, never GitHub."""
from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from app import app_update


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", message)


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """origin (bare), the installed checkout, and a second clone that pushes updates."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True, capture_output=True)
    git(seed, "checkout", "-q", "-b", "main")
    commit(seed, "requirements.txt", "a\n", "First version")
    git(seed, "push", "-q", "origin", "main")
    installed = tmp_path / "installed"
    subprocess.run(["git", "clone", "-q", str(origin), str(installed)], check=True, capture_output=True)

    monkeypatch.setattr(app_update, "REPO", installed)
    monkeypatch.setattr(app_update, "_started_head", git(installed, "rev-parse", "HEAD"))
    monkeypatch.setattr(app_update, "_last_fetch", 0.0)
    monkeypatch.setattr(app_update, "_restarter", None)
    return seed, installed


def push(seed: Path, name: str, text: str, message: str) -> None:
    commit(seed, name, text, message)
    git(seed, "push", "-q", "origin", "main")


def test_up_to_date(repos):
    st = asyncio.run(app_update.status(force=True))
    assert st["available"] and st["behind"] == 0 and st["changes"] == []
    assert not st["restart_needed"]


def test_new_commits_are_listed_newest_first(repos):
    seed, _ = repos
    push(seed, "a.txt", "1", "Lyrics come sooner")
    push(seed, "b.txt", "2", "EQ preset for punchy bass")
    st = asyncio.run(app_update.status(force=True))
    assert st["behind"] == 2
    assert [c["title"] for c in st["changes"]] == ["EQ preset for punchy bass", "Lyrics come sooner"]
    assert all(c["commit"] and c["date"] for c in st["changes"])


def test_update_pulls_and_asks_for_a_restart(repos, monkeypatch):
    seed, installed = repos
    push(seed, "a.txt", "1", "Something new")
    pip_runs = []
    monkeypatch.setattr(app_update.subprocess, "run", _spy_pip(pip_runs))
    result = asyncio.run(app_update.update())
    assert result["ok"] and result["pulled"]
    assert (installed / "a.txt").exists()
    assert result["behind"] == 0 and result["restart_needed"]
    assert pip_runs == []  # requirements unchanged: no library install


def test_changed_requirements_install_the_libraries(repos, monkeypatch):
    seed, _ = repos
    push(seed, "requirements.txt", "a\nb\n", "New library")
    pip_runs = []
    monkeypatch.setattr(app_update.subprocess, "run", _spy_pip(pip_runs))
    result = asyncio.run(app_update.update())
    assert result["ok"]
    assert len(pip_runs) == 1 and pip_runs[0][-1].endswith("requirements.txt")


def test_local_edits_are_never_updated_over(repos):
    seed, installed = repos
    push(seed, "a.txt", "1", "Something new")
    (installed / "requirements.txt").write_text("edited here\n")
    st = asyncio.run(app_update.status(force=True))
    assert st["behind"] == 1 and st["edited"] == ["requirements.txt"]
    result = asyncio.run(app_update.update())
    assert not result["ok"]
    assert not (installed / "a.txt").exists()
    assert (installed / "requirements.txt").read_text() == "edited here\n"


def test_local_commits_are_never_updated_over(repos):
    seed, installed = repos
    push(seed, "a.txt", "1", "Something new")
    commit(installed, "mine.txt", "x", "Made on this machine")
    result = asyncio.run(app_update.update())
    assert not result["ok"] and result["ahead"] == 1
    assert not (installed / "a.txt").exists()


def test_not_a_git_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(app_update, "REPO", tmp_path)
    st = asyncio.run(app_update.status(force=True))
    assert st == {"available": False, "reason": "not_git"}


def test_restart_needs_a_restarter(repos):
    async def run():
        return app_update.restart_soon(0)

    assert asyncio.run(run()) is False
    called = []

    async def run_with():
        app_update.set_restarter(lambda: called.append(1))
        ok = app_update.restart_soon(0)
        await asyncio.sleep(0.01)
        return ok

    assert asyncio.run(run_with()) is True and called == [1]
    app_update.set_restarter(None)


def _spy_pip(runs: list):
    real = subprocess.run

    def run(cmd, *a, **kw):
        if "pip" in cmd:
            runs.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real(cmd, *a, **kw)

    return run


def test_restart_handoff_keeps_pin_and_sessions(tmp_path, monkeypatch):
    from app import auth

    path = tmp_path / "handoff.json"
    auth.write_restart_handoff(path)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    got = auth._take_restart_handoff(path)
    assert got == {"pin": auth.get_host_pin(), "secret": auth._SECRET_KEY.hex()}
    assert not path.exists()  # taken once
    assert auth._take_restart_handoff(path) == {}


def test_stale_restart_handoff_is_ignored(tmp_path, monkeypatch):
    import json
    import time

    from app import auth

    path = tmp_path / "handoff.json"
    path.write_text(json.dumps({"at": time.time() - 600, "pin": "123456", "secret": "00" * 32}))
    assert auth._take_restart_handoff(path) == {}
    assert not path.exists()
