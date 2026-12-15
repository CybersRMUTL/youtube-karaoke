"""Subtitle checks start sooner without asking YouTube more: details are kept as soon as a
download reads them, and every song in the room gets a first answer from disk or LRCLIB."""
from __future__ import annotations

import asyncio
import json

import yt_dlp

from app import main
from app import youtube_service as ys


def test_details_are_kept_before_the_video_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_remember_song_language", lambda *_: None)
    ys._fresh_details.discard("abcdefghijk")
    info = {
        "id": "abcdefghijk",
        "title": "เพลง",
        "duration": 200,
        "extractor": "youtube",
        "extractor_key": "Youtube",
        "webpage_url": "https://www.youtube.com/watch?v=abcdefghijk",
        "subtitles": {"th": [{"ext": "json3", "url": "https://example.invalid/th"}]},
        "formats": [{"format_id": "18", "url": "https://example.invalid/v", "ext": "mp4"}],
    }
    with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True}) as ydl:
        ydl.add_post_processor(ys._KeepDetailsEarly("abcdefghijk"), when="pre_process")
        ydl.process_ie_result(info, download=False)  # nothing is fetched

    assert ys.details_ready("abcdefghijk")
    kept = json.loads(ys._info_path("abcdefghijk").read_text())
    assert kept["duration"] == 200
    assert kept["subtitles"]["th"][0]["ext"] == "json3"
    assert "formats" not in kept
    ys._fresh_details.discard("abcdefghijk")


def _room(songs):
    main.state.current_song = None
    main.state.queue.clear()
    main.state.queue.extend(songs)
    main.state.subtitle_status.clear()
    main.state.subtitle_hint.clear()
    main._hint_pending.clear()
    main._hint_retry_at.clear()
    main._lyrics_found.clear()


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_every_queued_song_gets_a_first_answer(monkeypatch):
    kept = {"vid0000000a": {"has_subtitles": True, "source": "youtube_manual"}}
    monkeypatch.setattr(ys, "saved_lyrics", lambda v: kept.get(v))
    asked = []

    async def fake_search(title, **_):
        asked.append(title)
        return [{"id": 1}] if title == "มีเนื้อ" else []

    monkeypatch.setattr(main, "search_lrclib", fake_search)
    _room([
        {"video_id": "vid0000000a", "title": "เคยเล่น"},
        {"video_id": "vid0000000b", "title": "มีเนื้อ", "duration": 210},
        {"video_id": "vid0000000c", "title": "ไม่มีเนื้อ"},
    ])

    async def run():
        await main._hint_room_lyrics()
        await _settle()
        await main._hint_room_lyrics()  # nothing asked twice
        await _settle()

    asyncio.run(run())
    assert main.state.subtitle_hint == {"vid0000000a": "yt", "vid0000000b": "lrc", "vid0000000c": "none"}
    assert sorted(asked) == ["มีเนื้อ", "ไม่มีเนื้อ"]  # the kept one isn't searched
    _room([])


def test_lrclib_failure_waits_before_asking_again(monkeypatch):
    monkeypatch.setattr(ys, "saved_lyrics", lambda v: None)
    asked = []

    async def failing(title, **_):
        asked.append(title)
        raise OSError("offline")

    monkeypatch.setattr(main, "search_lrclib", failing)
    _room([{"video_id": "vid0000000d", "title": "เงียบ"}])

    async def run():
        for _ in range(3):
            await main._hint_room_lyrics()
            await _settle()

    asyncio.run(run())
    assert asked == ["เงียบ"]
    assert "vid0000000d" not in main.state.subtitle_hint
    assert main._hint_retry_at["vid0000000d"] > 0
    _room([])
