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


# --- Loop: listen mode keeps every song, and none repeats before all have played ------


def _looping(n: int, shuffle: bool = False) -> KaraokeStateManager:
    state = _filled(n)
    _run(state.set_listen_mode(True))
    _run(state.set_listen_loop(True))
    if shuffle:
        _run(state.set_listen_shuffle(True))
    _run(state.next_song())  # the first song goes on stage
    return state


def _play(state: KaraokeStateManager, times: int) -> list[str]:
    played = [state.current_song["video_id"]]
    for _ in range(times - 1):
        _run(state.next_song())
        played.append(state.current_song["video_id"])
    return played


def test_loop_keeps_every_song_and_plays_them_in_turn():
    state = _looping(4)
    played = _play(state, 12)
    assert played == [f"vid{i:08d}" for i in range(4)] * 3
    assert len(state.queue) == 3  # nothing was removed


def test_shuffled_loop_plays_every_song_once_per_round_and_never_twice_in_a_row():
    for seed in range(20):
        random.seed(seed)
        state = _looping(5, shuffle=True)
        played = _play(state, 30)
        for r in range(6):
            assert sorted(played[r * 5:(r + 1) * 5]) == [f"vid{i:08d}" for i in range(5)]
        assert all(a != b for a, b in zip(played, played[1:]))


def test_a_song_added_mid_round_plays_before_any_repeat():
    state = _looping(4)
    _play(state, 3)  # songs 0, 1, 2 played; 2 is on stage
    _run(state.enqueue(_song(99)))
    rest = _play(state, 4)[1:]
    assert rest == ["vid00000003", "vid00000099", "vid00000000"]


def test_one_song_loops_by_itself():
    state = _looping(1)
    assert _play(state, 3) == ["vid00000000"] * 3


def test_without_loop_songs_leave_the_queue_and_turning_it_off_clears_the_marks():
    state = _looping(3)
    _play(state, 2)
    assert any(q.get("played") for q in state.queue)
    _run(state.set_listen_loop(False))
    assert not any(q.get("played") for q in state.queue)
    _run(state.next_song())
    assert len(state.queue) == 1  # the song that left the stage is gone


def test_karaoke_mode_never_loops():
    state = _filled(3)
    _run(state.set_listen_loop(True))
    for _ in range(3):
        _run(state.next_song())
    assert state.current_song["video_id"] == "vid00000002"
    assert state.queue == [] and state.snapshot()["listen_loop"] is True
