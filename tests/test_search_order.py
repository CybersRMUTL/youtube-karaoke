"""Search 'auto' mode: originals first, then karaoke versions (app/youtube_service.py)."""
from __future__ import annotations

import asyncio

from app import youtube_service as yt


def _song(vid, karaoke):
    return {"video_id": vid, "title": vid, "channel": "c", "is_karaoke": karaoke}


def test_originals_first_then_karaoke_each_once():
    original = [_song("mv", False), _song("k-in-original", True), _song("live", False)]
    karaoke = [_song("k1", True), _song("mv", False), _song("k2", True), _song("cover", False)]
    ids = [s["video_id"] for s in yt.merge_original_first(original, karaoke)]
    assert ids == ["mv", "live", "k1", "k2", "k-in-original", "cover"]


def test_auto_mode_runs_both_searches(monkeypatch):
    calls = []

    def fake(query, limit):
        calls.append(query)
        return [_song("k", True)] if query.endswith(" karaoke") else [_song("o", False)]

    monkeypatch.setattr(yt, "_yt_search_sync", fake)
    out = asyncio.run(yt._search_youtube("เพลง", "auto"))
    assert [s["video_id"] for s in out["results"]] == ["o", "k"]
    assert sorted(calls) == ["เพลง", "เพลง karaoke"]
    assert out["mode"] == "auto" and out["has_karaoke_match"]
