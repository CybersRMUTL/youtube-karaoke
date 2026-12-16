"""Every request to YouTube waits its turn, and all of them rest together after YouTube
blocks this address; the rest and the hour's downloads survive a restart."""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app import youtube_gate as gate
from app import youtube_service as ys


def restart():
    """What a new server process sees: only the file."""
    gate._state = None
    gate._turn = None


def test_a_block_makes_every_request_rest_longer_each_time():
    first = gate.note_blocked("Sign in to confirm you're not a bot")
    assert 0.7 * 120 <= first <= 1.3 * 120
    assert gate.note_blocked("HTTP Error 429") == pytest.approx(first, abs=1)  # same block: no stacking
    for kind in ("info", "download", "subtitles"):
        with pytest.raises(gate.YouTubeResting):
            asyncio.run(gate.wait_turn(kind))

    gate._load()["rest_until"] = time.time() - 1  # that rest is over
    second = gate.note_blocked("HTTP Error 429")
    assert 0.7 * 300 <= second <= 1.3 * 300


def test_the_rest_survives_a_restart():
    gate.note_blocked("Too Many Requests")
    restart()
    assert gate.is_resting()
    with pytest.raises(gate.YouTubeResting):
        asyncio.run(gate.wait_turn("download"))


def test_a_song_needed_now_does_not_wait_out_the_rest():
    gate.note_blocked("HTTP Error 429")
    asyncio.run(gate.wait_turn("download", urgent=True))


def test_a_request_that_works_shortens_the_next_rest():
    gate._load().update(rest_level=3, rest_until=time.time() - 1)
    gate.note_ok()
    assert gate._load()["rest_level"] == 2


def test_requests_take_turns_with_a_gap(monkeypatch):
    monkeypatch.setattr(gate, "_GAPS", {k: (0.15, 0.15) for k in gate._GAPS})
    stamps = []

    async def run():
        async def one():
            await gate.wait_turn("info")
            stamps.append(time.monotonic())

        await asyncio.gather(one(), one(), one())

    asyncio.run(run())
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert all(g >= 0.14 for g in gaps)


def test_downloads_of_the_hour_survive_a_restart():
    for _ in range(3):
        asyncio.run(gate.wait_turn("download"))
    asyncio.run(gate.wait_turn("search"))  # not a download
    restart()
    assert gate.downloads_last_hour() == 3 == ys.downloads_last_hour()


def test_block_messages_are_recognised():
    for text in (
        "Sign in to confirm you’re not a bot. Use --cookies-from-browser",
        "HTTP Error 429: Too Many Requests",
        "This content isn't available, try again later.",
    ):
        assert gate.looks_blocked(text), text
    assert not gate.looks_blocked("Requested format is not available")


def test_a_bot_check_reported_by_yt_dlp_starts_the_rest():
    ys._YtDlpLog().error("ERROR: [youtube] abc: Sign in to confirm you're not a bot")
    assert gate.is_resting()


def test_a_download_refused_as_a_bot_starts_the_rest(monkeypatch, tmp_path):
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_download_locks", {})

    def refused(_vid, _dest):
        raise RuntimeError("ERROR: [youtube] abcdefghijk: Sign in to confirm you're not a bot")

    monkeypatch.setattr(ys, "_download_media_sync", refused)
    with pytest.raises(RuntimeError):
        asyncio.run(ys.ensure_media_cached("abcdefghijk"))
    assert gate.is_resting()
    assert ys.downloads_backing_off()
    assert ys.download_state("abcdefghijk")[0] == "retry"


def test_background_downloads_wait_for_the_rest_without_counting_a_failure(monkeypatch):
    gate.note_blocked("HTTP Error 429")
    monkeypatch.setattr(ys, "_prefetch_failures", {})
    ys.prefetch_media("abcdefghijk")  # no running loop needed: it returns before starting
    assert ys._prefetch_failures == {}


def _client_answering(status: int, body: str = '{"events": []}'):
    real = httpx.AsyncClient

    def make(*args, **kwargs):
        seen_headers.update(kwargs.get("headers") or {})
        return real(transport=httpx.MockTransport(lambda req: httpx.Response(status, text=body)))

    seen_headers: dict[str, str] = {}
    return make, seen_headers


def test_a_subtitle_429_rests_everything_and_is_not_no_subtitles(monkeypatch):
    make, headers = _client_answering(429)
    monkeypatch.setattr(ys.httpx, "AsyncClient", make)
    lines, status = asyncio.run(ys._download_yt_subtitle_lines([{"ext": "json3", "url": "https://x/t"}]))
    assert (lines, status) == ([], 429)
    assert gate.is_resting()
    assert "python-httpx" not in headers.get("User-Agent", "") and headers.get("User-Agent")


def test_a_subtitle_429_on_fresh_details_does_not_ask_for_the_details_again(monkeypatch, tmp_path):
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    asked = []

    async def refused(fmts):
        return [], 429

    async def info(vid, saved_ok=False):
        asked.append(vid)
        return {}

    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", refused)
    monkeypatch.setattr(ys, "get_video_info", info)
    fresh = {"_saved": True, "_saved_at": time.time() - 60}
    asyncio.run(ys._yt_track_lines("fresh000001", fresh, ("th", "manual", [{"ext": "json3", "url": "u"}])))
    assert asked == []


def test_lyrics_checked_while_resting_are_asked_again_later(monkeypatch, tmp_path):
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_sub_cache", {})
    gate.note_blocked("HTTP Error 429")  # no kept details, and YouTube says rest
    result = asyncio.run(ys.get_subtitles("resting0001"))
    assert result["limited"] and not result["has_subtitles"]


def test_the_ai_worker_never_downloads_a_song_itself(monkeypatch, tmp_path):
    from app import ai_vocal_service as ai

    monkeypatch.setattr(ai, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ai, "_jobs", {"notyetdown1": {}, "downloaded1": {}})
    monkeypatch.setattr(ai, "_playhead", lambda: ("notyetdown1", 0.0))
    assert ai._pick_job() is None  # nothing is downloaded yet: wait for the queue's download
    (tmp_path / "downloaded1.mp4").write_bytes(b"x")
    assert ai._pick_job() == "downloaded1"


def test_lyrics_never_ask_youtube_during_a_rest_not_even_on_stage(monkeypatch, tmp_path):
    """Hybrid lyrics: while YouTube blocks us they come from elsewhere (LRCLIB)."""
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "_info_cache", {})
    monkeypatch.setattr(ys, "_remember_song_language", lambda *_a: None)
    asked = []
    monkeypatch.setattr(ys, "_extract_info_sync", lambda vid: asked.append(vid) or {"title": "x", "duration": 100, "formats": [{}]})

    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(ys, "_search_lrclib_for_video", nothing, raising=False)
    gate.note_blocked("HTTP Error 429")
    try:
        asyncio.run(ys.get_subtitles("onstage0001", urgent=True))
    except Exception:
        pass  # whatever the lyrics come to: YouTube was not asked
    assert asked == []


def test_a_video_block_leaves_search_working():
    """YouTube often refuses video pages while its search still answers."""
    gate.note_blocked("Unable to download webpage: HTTP Error 429")
    asyncio.run(gate.wait_turn("search"))
    asyncio.run(gate.wait_turn("link"))
    assert gate.is_resting("video") and not gate.is_resting("search")


def test_a_blocked_search_rests_everything():
    ys._YtDlpLog("search").error("ERROR: Sign in to confirm you're not a bot")
    assert gate.is_resting("search") and gate.is_resting("video")
    with pytest.raises(gate.YouTubeResting):
        asyncio.run(gate.wait_turn("search"))
    restart()
    assert gate.is_resting("search")  # kept across a restart too


def test_search_endpoint_says_why_while_search_rests():
    from fastapi.testclient import TestClient

    from app.main import app

    gate.note_blocked("HTTP Error 429", "search")
    res = TestClient(app).get("/api/search", params={"q": "เพลงที่ไม่มีในเครื่องแน่นอน zzqx"})
    assert res.status_code == 503 and "พัก" in res.json()["detail"]


def test_a_downloaded_song_is_not_shown_as_blocked_during_a_rest(monkeypatch):
    """Its video is here: only its lyrics may wait, and the row says it can be played."""
    from app import main

    monkeypatch.setattr(main, "download_state", lambda vid: None)
    monkeypatch.setattr(main, "is_ai_available", lambda: False)
    monkeypatch.setattr(main.state, "subtitle_status", {})
    gate.note_blocked("HTTP Error 429")
    step = main._prep_step({"video_id": "abcdefghijk", "is_karaoke": False}, 0)
    assert step["step"] == "lyrics" and step["wait"] > 0


def test_a_failed_download_whose_wait_is_over_is_waiting_not_retrying_in_1_second(monkeypatch, tmp_path):
    """A song far down the queue is not tried again until it comes near its turn: once
    its wait is over the row must not keep saying "retry in 1 second"."""
    import time

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_download_locks", {})
    monkeypatch.setattr(ys, "_waiting_download", set())
    monkeypatch.setattr(ys, "_prefetching", set())
    gate.end_rest()
    monkeypatch.setattr(ys, "_prefetch_failures", {"abcdefghijk": (1, time.monotonic() + 40)})
    kind, wait = ys.download_state("abcdefghijk")
    assert kind == "retry" and 39 <= wait <= 40
    monkeypatch.setattr(ys, "_prefetch_failures", {"abcdefghijk": (1, time.monotonic() - 300)})
    assert ys.download_state("abcdefghijk") == ("waiting", 0)
