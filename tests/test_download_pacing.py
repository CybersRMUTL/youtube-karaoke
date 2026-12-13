"""YouTube download pacing: random waits, an hourly slowdown, pauses between requests."""
from __future__ import annotations

import time

from app import youtube_service as ys


def test_retry_waits_vary_around_the_same_average():
    waits = [ys._jittered(60) for _ in range(2000)]
    assert min(waits) >= 42 and max(waits) <= 78
    assert 57 < sum(waits) / len(waits) < 63
    assert len({round(w, 3) for w in waits}) > 1000  # not one fixed value


def test_background_gap_slows_after_many_downloads(monkeypatch):
    monkeypatch.setattr(ys, "_recent_downloads", [])
    lo, hi = ys._BACKGROUND_GAP_S
    assert lo <= ys._background_gap() <= hi
    now = time.monotonic()
    monkeypatch.setattr(ys, "_recent_downloads", [now - 10 * i for i in range(ys._HOURLY_DOWNLOADS)])
    blo, bhi = ys._BUSY_GAP_S
    assert blo <= ys._background_gap() <= bhi


def test_downloads_older_than_an_hour_do_not_count(monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(ys, "_recent_downloads", [now - 4000] * 40 + [now - 5])
    assert ys.downloads_last_hour() == 1
    ys._note_download()
    assert ys.downloads_last_hour() == 2
    assert len(ys._recent_downloads) == 2  # old entries dropped


def test_downloads_pause_between_requests():
    pauses = {ys._download_pacing()["sleep_interval_requests"] for _ in range(200)}
    lo, hi = ys._REQUEST_PAUSE_S
    assert all(lo <= p <= hi for p in pauses) and len(pauses) > 20
