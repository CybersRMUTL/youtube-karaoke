"""Line spotting against synthetic CTC emissions (no model download needed)."""

import numpy as np
import pytest

from app import lyric_align_service as la

THAI = "กขคงจฉชซดตถทนบปผพฟมยรลวสหอะาิีึืุู่้เแโไใ"
VOCAB = {ch: i for i, ch in enumerate(THAI)}
VOCAB["|"] = len(VOCAB)
VOCAB["[PAD]"] = len(VOCAB)
BLANK = VOCAB["[PAD]"]


@pytest.fixture(autouse=True)
def _small_vocab(monkeypatch):
    monkeypatch.setattr(la, "get_vocab", lambda lang="th": VOCAB)


def _emissions(total_frames, sung):
    """Blank everywhere; each (text, start_frame) is 'heard' 6 frames per character."""
    e = np.full((total_frames, len(VOCAB)), -12.0, dtype=np.float32)
    e[:, BLANK] = 0.0
    for text, start in sung:
        f = start
        for ch in text:
            if ch in VOCAB and ch != " ":
                e[f : f + 4, :] = -12.0
                e[f : f + 4, VOCAB[ch]] = 0.0
                f += 6
    return e


LINES = [
    {"start_ms": 10000, "end_ms": 16000, "text": "กามาหาปา", "words": []},
    {"start_ms": 16000, "end_ms": 22000, "text": "ดีจีลีมีตี", "words": []},
    {"start_ms": 22000, "end_ms": 28000, "text": "นอนบอกรอสอ", "words": []},
    {"start_ms": 28000, "end_ms": 34000, "text": "เลไลโลแว", "words": []},
]


def test_follows_the_audio_order_with_a_skit_and_a_repeated_chorus():
    # The MV: line 0, a long skit, line 1, line 2, line 1 again (extra chorus), line 3.
    sung = [
        ("กามาหาปา", 500),
        ("ดีจีลีมีตี", 1500),
        ("นอนบอกรอสอ", 1800),
        ("ดีจีลีมีตี", 2100),
        ("เลไลโลแว", 2400),
    ]
    e = _emissions(3000, sung)
    new, info = la.align_lines_ctc(LINES, e)
    timed = [(ln["text"], ln["start_ms"]) for ln in new if ln.get("timing") == "ctc"]
    assert [t for t, _ in timed] == [s for s, _ in sung]
    for (_t, ms), (_s, frame) in zip(timed, sung):
        assert abs(ms - frame * 20) <= 40
    # Per-character sweep starts at 0 on the first character and ends at 1.
    sw = new[0]["sweep"]
    assert sw[0] == [new[0]["start_ms"], 0.0] and sw[-1][1] == 1.0
    fr = [f for _t, f in sw]
    assert fr == sorted(fr)


def test_lines_the_audio_does_not_settle_are_placed_between_neighbours():
    # Line 1 is shouted unintelligibly: not heard, but sung between lines 0 and 2.
    e = _emissions(2500, [("กามาหาปา", 500), ("นอนบอกรอสอ", 1100), ("เลไลโลแว", 1400)])
    new, _info = la.align_lines_ctc(LINES, e)
    texts = [ln["text"] for ln in new]
    assert texts == [ln["text"] for ln in LINES]
    assert new[0]["start_ms"] < new[1]["start_ms"] < new[2]["start_ms"]
    assert new[1].get("timing") != "ctc"


def test_backing_vocals_in_brackets_are_not_required():
    lines = [dict(ln) for ln in LINES]
    lines[0]["text"] = "กามาหาปา (โอโอ)"
    e = _emissions(2500, [("กามาหาปา", 500), ("ดีจีลีมีตี", 900), ("นอนบอกรอสอ", 1300), ("เลไลโลแว", 1700)])
    new, _info = la.align_lines_ctc(lines, e)
    assert new[0]["timing"] == "ctc" and abs(new[0]["start_ms"] - 10000) <= 40


def test_unrelated_audio_returns_none():
    e = _emissions(2500, [("สุสุสุสุ", 300), ("หูหูหูหู", 900)])
    assert la.align_lines_ctc(LINES, e) is None


def test_status_tells_wrong_song_from_hard_to_hear():
    # Plenty of clearly sung words, none of them these lyrics: another song.
    other = [("สุหูซูยูวูฟู", 40 * k + 20) for k in range(60)]
    e = _emissions(2500, other)
    assert la.align_with_status(LINES, e) == (None, "no_match")
    # Hardly anything heard (heavy effects): can't judge, keep the lyrics.
    e = _emissions(2500, [("สุสุสุสุ", 300), ("หูหูหูหู", 900)])
    assert la.align_with_status(LINES, e) == (None, "weak")
    english = [{"start_ms": i * 1000, "end_ms": i * 1000 + 900, "text": "hello there", "words": []} for i in range(6)]
    assert la.align_with_status(english, e) == (None, "not_thai")
