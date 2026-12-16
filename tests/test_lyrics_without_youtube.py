"""Hybrid lyrics: while YouTube blocks us, lyrics are looked for on LRCLIB at once, with
the song's title from the room, and nothing more is asked of YouTube."""
from __future__ import annotations

import asyncio

import pytest

from app import youtube_gate as gate
from app import youtube_service as ys


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "_info_cache", {})
    monkeypatch.setattr(ys, "_load_saved_lyrics", lambda key: None)
    monkeypatch.setattr(ys, "_save_lyrics", lambda key, result: None)
    monkeypatch.setattr(ys, "_song_hint", lambda vid: {
        "video_id": vid, "title": "ขาดเธอไม่ได้ - POTATO", "channel": "POTATO", "duration": 243,
    })


def _watch(monkeypatch):
    seen = {"searched": [], "tracks": 0, "urgent": []}

    async def info(video_id, saved_ok=False):
        seen["urgent"].append(ys._urgent.get())
        await gate.wait_turn("info", urgent=ys._urgent.get())
        return {"title": "should not be used", "duration": 1}

    async def search(info, duration, script):
        seen["searched"].append((info.get("title"), duration))
        return []

    async def tracks(fmts):
        seen["tracks"] += 1
        return [], 200

    monkeypatch.setattr(ys, "get_video_info", info)
    monkeypatch.setattr(ys, "_search_lrclib_for_video", search)
    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", tracks)
    return seen


def test_while_youtube_blocks_lyrics_are_searched_with_the_rooms_title(monkeypatch):
    seen = _watch(monkeypatch)
    gate.note_blocked("HTTP Error 429")
    result = asyncio.run(ys.get_subtitles("abcdefghijk", urgent=True))
    assert seen["urgent"] == [False]  # not even the song on stage asks YouTube now
    assert seen["searched"] == [("ขาดเธอไม่ได้ - POTATO", 243)]
    assert seen["tracks"] == 0
    assert result["limited"] is True  # nothing found now: asked again after the rest


def test_a_limited_reply_also_turns_to_lrclib(monkeypatch):
    seen = _watch(monkeypatch)

    async def limited(video_id, saved_ok=False):
        return {"_limited": True, "title": "ขาดเธอไม่ได้"}

    monkeypatch.setattr(ys, "get_video_info", limited)
    asyncio.run(ys.get_subtitles("abcdefghijk"))
    assert seen["searched"] == [("ขาดเธอไม่ได้ - POTATO", 243)]


def test_without_a_title_it_waits_for_youtube(monkeypatch):
    seen = _watch(monkeypatch)
    monkeypatch.setattr(ys, "_song_hint", lambda vid: None)
    gate.note_blocked("HTTP Error 429")
    result = asyncio.run(ys.get_subtitles("abcdefghijk"))
    assert seen["searched"] == [] and result["limited"] is True


def test_when_youtube_lets_us_it_is_asked_as_before(monkeypatch):
    seen = _watch(monkeypatch)
    asyncio.run(ys.get_subtitles("abcdefghijk", urgent=True))
    assert seen["urgent"] == [True]
    assert seen["searched"] == [("should not be used", 1)]


def test_the_room_gives_the_title(monkeypatch):
    from app import main

    monkeypatch.setattr(main.state, "queue", [{"video_id": "abcdefghijk", "title": "เพลงในคิว", "duration": 200}])
    monkeypatch.setattr(main.state, "current_song", None)
    assert main._song_hint("abcdefghijk")["title"] == "เพลงในคิว"
