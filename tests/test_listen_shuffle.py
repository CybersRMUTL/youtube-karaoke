"""Listen mode can play the queue in a random order."""
from __future__ import annotations

import asyncio
import random

from app.state_manager import KaraokeStateManager


def _song(i: int) -> dict:
    return {"video_id": f"vid{i:08d}", "title": f"song {i}", "duration": 200}


def _ids(state: KaraokeStateManager) -> list[str]:
    return [q["video_id"] for q in state.queue]


def _run(coro):
    return asyncio.run(coro)


def _filled(n: int = 20) -> KaraokeStateManager:
    state = KaraokeStateManager()
    for i in range(n):
        _run(state.enqueue(_song(i)))
    return state


def test_shuffle_mixes_the_queue_only_in_listen_mode():
    random.seed(1)
    state = _filled()
    in_order = _ids(state)
    _run(state.set_listen_shuffle(True))
    assert _ids(state) == in_order  # karaoke mode: the order guests asked for stays
    _run(state.set_listen_mode(True))
    assert sorted(_ids(state)) == sorted(in_order) and _ids(state) != in_order
    assert state.snapshot()["listen_shuffle"] is True


def test_turning_it_on_in_listen_mode_mixes_now_and_off_keeps_the_order():
    random.seed(2)
    state = _filled()
    _run(state.set_listen_mode(True))
    in_order = _ids(state)
    _run(state.set_listen_shuffle(True))
    mixed = _ids(state)
    assert mixed != in_order
    _run(state.set_listen_shuffle(False))
    assert _ids(state) == mixed


def test_songs_added_while_shuffling_go_to_random_places():
    random.seed(3)
    state = _filled(5)
    _run(state.set_listen_mode(True))
    _run(state.set_listen_shuffle(True))
    places = set()
    for i in range(100, 120):
        _run(state.enqueue(_song(i)))
        places.add(_ids(state).index(f"vid{i:08d}"))
    assert len(places) > 3 and len(state.queue) == 25


def test_next_plays_what_control_shows_next():
    random.seed(4)
    state = _filled()
    _run(state.set_listen_mode(True))
    _run(state.set_listen_shuffle(True))
    shown_next = state.queue[0]["video_id"]
    _run(state.next_song())
    assert state.current_song["video_id"] == shown_next


def test_a_playlist_starts_with_a_random_song_while_shuffling():
    firsts = set()
    for seed in range(8):
        random.seed(seed)
        state = KaraokeStateManager()
        state.listen_shuffle = True
        _run(state.load_playlist_songs([_song(i) for i in range(10)], listen_mode=True))
        firsts.add(state.current_song["video_id"])
    assert len(firsts) > 1
