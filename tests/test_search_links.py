"""Pasting a YouTube link into search, and search results kept for 10 minutes."""
from __future__ import annotations

import asyncio

import pytest

from app import youtube_service as ys

VID = "dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "text",
    [
        f"https://www.youtube.com/watch?v={VID}",
        f"https://youtu.be/{VID}?si=abc&t=30",
        f"youtube.com/watch?v={VID}&list=PL123&index=2",
        f"https://m.youtube.com/watch?v={VID}",
        f"https://music.youtube.com/watch?v={VID}&feature=share",
        f"https://www.youtube.com/shorts/{VID}?feature=share",
        f"https://www.youtube.com/live/{VID}",
        f"https://www.youtube.com/embed/{VID}",
        f"  https://youtu.be/{VID}  ",
    ],
)
def test_links_give_the_video_id(text):
    assert ys.video_id_from_link(text) == VID


@pytest.mark.parametrize(
    "text",
    [
        f"https://youtube.com.evil.com/watch?v={VID}",
        "https://www.youtube.com/playlist?list=PL123",
        "ขอใจเธอแลกเบอร์โทร",
        VID,  # a bare id is a search word, not a link
        "https://youtu.be/short",
        f"https://example.com/watch?v={VID}",
    ],
)
def test_other_text_is_not_a_link(text):
    assert ys.video_id_from_link(text) is None


def test_link_skips_youtube_search(monkeypatch):
    def no_search(*_a, **_k):
        raise AssertionError("a pasted link must not search YouTube")

    async def fake_song(vid):
        return {"video_id": vid, "title": "T", "channel": "C", "duration": 0,
                "duration_text": "", "thumbnail": "", "is_karaoke": False}

    monkeypatch.setattr(ys, "_yt_search_sync", no_search)
    monkeypatch.setattr(ys, "_song_from_link", fake_song)
    out = asyncio.run(ys.search_songs(f"https://youtu.be/{VID}"))
    assert out["from_link"] is True
    assert [r["video_id"] for r in out["results"]] == [VID]


def test_search_results_are_kept(monkeypatch, tmp_path):
    calls = []

    def fake_search(q, limit=8):
        calls.append(q)
        return [{"video_id": VID, "title": "x karaoke", "channel": "c", "duration": 1,
                 "duration_text": "0:01", "thumbnail": "", "is_karaoke": True}]

    monkeypatch.setattr(ys, "_yt_search_sync", fake_search)
    monkeypatch.setattr(ys, "_search_cache", {})
    monkeypatch.setattr(ys, "_SEARCH_CACHE_PATH", tmp_path / "search_cache.json")
    first = asyncio.run(ys.search_songs("Some  Song"))
    n = len(calls)
    again = asyncio.run(ys.search_songs("some song"))
    assert len(calls) == n  # same words, other case and spacing: no new request
    assert again["cached"] is True and again["results"] == first["results"]
    asyncio.run(ys.search_songs("some song", mode="original"))
    assert len(calls) == n + 1  # another mode is another search


def test_empty_results_are_not_kept(monkeypatch, tmp_path):
    calls = []

    def fake_search(q, limit=8):
        calls.append(q)
        return []

    monkeypatch.setattr(ys, "_yt_search_sync", fake_search)
    monkeypatch.setattr(ys, "_search_cache", {})
    monkeypatch.setattr(ys, "_SEARCH_CACHE_PATH", tmp_path / "search_cache.json")
    asyncio.run(ys.search_songs("nothing", mode="karaoke"))
    asyncio.run(ys.search_songs("nothing", mode="karaoke"))
    assert len(calls) == 2


def test_search_results_last_across_a_restart(monkeypatch, tmp_path):
    calls = []

    def fake_search(q, limit=8):
        calls.append(q)
        return [{"video_id": VID, "title": "x karaoke", "channel": "c", "duration": 1,
                 "duration_text": "0:01", "thumbnail": "", "is_karaoke": True}]

    monkeypatch.setattr(ys, "_yt_search_sync", fake_search)
    monkeypatch.setattr(ys, "_SEARCH_CACHE_PATH", tmp_path / "search_cache.json")
    monkeypatch.setattr(ys, "_search_cache", {})
    first = asyncio.run(ys.search_songs("song", mode="karaoke"))
    monkeypatch.setattr(ys, "_search_cache", None)  # as after a restart: read from disk
    again = asyncio.run(ys.search_songs("song", mode="karaoke"))
    assert len(calls) == 1 and again["results"] == first["results"]


def test_auto_search_asks_for_karaoke_and_original_clips_alike(monkeypatch, tmp_path):
    asked = []

    def fake_search(q, limit=8):
        asked.append((q, limit))
        kind = "karaoke" if q.endswith("karaoke") else "mv"
        return [{"video_id": f"{kind}{i:07d}"[:11], "title": f"x {kind} {i}", "channel": "c", "duration": 1,
                 "duration_text": "0:01", "thumbnail": "", "is_karaoke": kind == "karaoke"} for i in range(limit)]

    monkeypatch.setattr(ys, "_yt_search_sync", fake_search)
    monkeypatch.setattr(ys, "_search_cache", {})
    monkeypatch.setattr(ys, "_SEARCH_CACHE_PATH", tmp_path / "search_cache.json")
    r = asyncio.run(ys.search_songs("song"))
    assert asked == [("song karaoke", 10), ("song", 10)]  # two requests, as before
    assert len(r["results"]) == 20 and all(x["is_karaoke"] for x in r["results"][:10])
    asked.clear()
    assert len(asyncio.run(ys.search_songs("song", mode="karaoke"))["results"]) == 20
    assert asked == [("song karaoke", 20)]
