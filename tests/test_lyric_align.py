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


# --- align_near: each line looked for near where it already is (live recordings) ---

def _guide(starts_ms, texts):
    return [
        {"start_ms": s, "end_ms": s + 5000, "text": t, "words": []}
        for s, t in zip(starts_ms, texts)
    ]


NEAR_TEXTS = ["กามาหาปา", "ดีจีลีมีตี", "นอนบอกรอสอ", "เลไลโลแว", "ทาบาพาวา", "โดโบโรโท"]


def test_near_follows_drift_and_moves_unheard_lines_with_neighbours():
    # Guide every 6 s; the singer drifts later (+1 s, +2 s, ...) and line 3 is the crowd
    # singing (not heard).
    guide = _guide([10000 + 6000 * i for i in range(6)], NEAR_TEXTS)
    sung = [(t, (10000 + 6000 * i + 1000 * i) // 20) for i, t in enumerate(NEAR_TEXTS) if i != 3]
    e = _emissions(4000, sung)
    out, info = la.align_near(guide, e)
    assert info["lines"] == 5 and info["near"]
    by_text = {ln["text"]: ln for ln in out}
    for text, frame in sung:
        assert by_text[text]["timing"] == "ctc"
        assert abs(by_text[text]["start_ms"] - frame * 20) <= 40
    # Unheard line 3 moves like its neighbours (+3 s), not left at the guide.
    assert abs(by_text["เลไลโลแว"]["start_ms"] - (10000 + 18000 + 3000)) <= 600
    assert by_text["เลไลโลแว"].get("timing") != "ctc"
    starts = [ln["start_ms"] for ln in out]
    assert starts == sorted(starts)
    assert all(a["end_ms"] <= b["start_ms"] for a, b in zip(out, out[1:]))


def test_near_needs_enough_lines_heard():
    guide = _guide([10000 + 6000 * i for i in range(6)], NEAR_TEXTS)
    e = _emissions(4000, [(NEAR_TEXTS[0], 500)])
    assert la.align_near(guide, e) is None


def test_near_does_not_reach_far_from_the_guide():
    # A repeated line 30 s away from where the guide puts it is not taken.
    guide = _guide([10000 + 6000 * i for i in range(6)], NEAR_TEXTS)
    sung = [(t, (10000 + 6000 * i) // 20) for i, t in enumerate(NEAR_TEXTS) if i != 2]
    sung.append((NEAR_TEXTS[2], (22000 + 30000) // 20))
    e = _emissions(4000, sung)
    out, _info = la.align_near(guide, e)
    line2 = next(ln for ln in out if ln["text"] == NEAR_TEXTS[2])
    assert line2.get("timing") != "ctc"
    assert abs(line2["start_ms"] - 22000) <= 600


def test_near_start_skips_characters_stretched_over_silence():
    # Only the first two characters sound 2 s early; the rest after: the line starts late.
    guide = _guide([10000 + 6000 * i for i in range(6)], NEAR_TEXTS)
    sung = [(t, (10000 + 6000 * i) // 20) for i, t in enumerate(NEAR_TEXTS) if i != 1]
    e = _emissions(4000, sung)
    head, rest = NEAR_TEXTS[1][:2], NEAR_TEXTS[1][2:]
    late = (16000 + 2000) // 20
    for k, ch in enumerate(head):
        e[late - 100 + 6 * k : late - 100 + 6 * k + 4, :] = -12.0
        e[late - 100 + 6 * k : late - 100 + 6 * k + 4, VOCAB[ch]] = 0.0
    f = late
    for ch in rest:
        e[f : f + 4, :] = -12.0
        e[f : f + 4, VOCAB[ch]] = 0.0
        f += 6
    out, _info = la.align_near(guide, e)
    line1 = next(ln for ln in out if ln["text"] == NEAR_TEXTS[1])
    assert line1["timing"] == "ctc"
    assert line1["start_ms"] >= late * 20 - 40
