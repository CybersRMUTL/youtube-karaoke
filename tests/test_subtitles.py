"""Tests for karaoke classification and subtitle parsing."""

import asyncio

from app import lyrics_service
from app.lyrics_service import (
    _artist_match_score,
    _title_match_score,
    clean_song_title,
    compute_auto_offset_ms,
    parse_lrc,
    search_lrclib,
)
from app.youtube_service import (
    is_karaoke_video,
    parse_json3_subtitles,
    parse_vtt_subtitles,
    validate_video_id,
)
import pytest


def test_validate_video_id_accepts_valid():
    assert validate_video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert validate_video_id("abc_123-XYZ") == "abc_123-XYZ"


@pytest.mark.parametrize("bad_id", ["", "short", "../etc/passwd", "abc def", "id?foo=bar"])
def test_validate_video_id_rejects_invalid(bad_id):
    with pytest.raises(ValueError):
        validate_video_id(bad_id)


def test_is_karaoke_video_detection():
    assert is_karaoke_video("Bodyslam - แสงสุดท้าย (Karaoke)") is True
    assert is_karaoke_video("เพลงดัง คาราโอเกะ ไม่มีเสียงร้อง") is True
    assert is_karaoke_video("Artist - Song Title (Official MV)") is False


def test_parse_json3_with_word_timings():
    sample = {
        "events": [
            {
                "tStartMs": 1000,
                "dDurationMs": 2500,
                "segs": [
                    {"utf8": "สวัสดี", "tOffsetMs": 0},
                    {"utf8": "ครับ", "tOffsetMs": 900},
                ],
            },
            {
                "tStartMs": 3200,
                "dDurationMs": 2000,
                "segs": [{"utf8": "ร้องเพลงกัน"}],
            },
        ]
    }
    lines = parse_json3_subtitles(sample)
    assert len(lines) == 2
    assert lines[0]["text"] == "สวัสดีครับ"
    assert lines[0]["start_ms"] == 1000
    # Clamped to next line start_ms (3200)
    assert lines[0]["end_ms"] == 3200
    assert len(lines[0]["words"]) == 2
    assert lines[0]["words"][0]["start_ms"] == 1000
    assert lines[0]["words"][1]["start_ms"] == 1900


def test_parse_vtt_subtitles():
    vtt = """WEBVTT

00:01.000 --> 00:04.500
Line one <b>karaoke</b>

00:05.000 --> 00:08.000
Line two
"""
    lines = parse_vtt_subtitles(vtt)
    assert len(lines) == 2
    assert lines[0]["text"] == "Line one karaoke"
    assert lines[0]["start_ms"] == 1000
    assert lines[0]["end_ms"] == 4500
    assert lines[1]["start_ms"] == 5000


def test_clean_song_title_and_parse_lrc():
    assert clean_song_title("Bodyslam - แสงสุดท้าย (Official MV) [4K]") == "Bodyslam - แสงสุดท้าย"

    lrc = "[00:10.50]ท่อนที่หนึ่ง\n[00:15.00]ท่อนที่สอง\n"
    parsed = parse_lrc(lrc)
    assert len(parsed) == 2
    assert parsed[0]["start_ms"] == 10500
    assert parsed[0]["end_ms"] == 15000
    assert parsed[0]["text"] == "ท่อนที่หนึ่ง"
    assert parsed[1]["start_ms"] == 15000


def test_compute_auto_offset_ms():
    lrc_lines = [{"start_ms": 5000, "text": "Hello"}]
    yt_lines = [{"start_ms": 500, "text": "[Music]"}, {"start_ms": 17000, "text": "Hello"}]
    # Exact duration match -> 0 offset
    assert compute_auto_offset_ms(lrc_lines, yt_lines, 200, 201) == 0
    # MV has 12s longer intro -> negative offset (-12000ms) so nowMs waits for intro
    assert compute_auto_offset_ms(lrc_lines, yt_lines, 212, 200) == -12000


def test_title_match_score_prevents_wrong_song():
    parts = ["18 ฝน - เสือ ธนพล", "18 ฝน", "เสือ ธนพล"]
    assert _title_match_score(parts, "18 ฝน", "ธนพล อินทฤทธิ์") == 1.0
    assert _title_match_score(parts, "04 เสือ ธนพล - หัวใจเดียวกัน_01", "เสือ ธนพล") < 0.5


def test_lrclib_prefers_matching_artist_over_duration(monkeypatch):
    assert _artist_match_score(["รออยู่ตรงนี้"], "GUNGUN Official", "GUNGUN", "รออยู่ตรงนี้") == 1.0

    async def fake_query_lrclib(q, client):
        return [
            {
                "id": 101,
                "trackName": "รออยู่ตรงนี้",
                "artistName": "Another Singer",
                "duration": 255,
                "syncedLyrics": "[00:05.00]Wrong artist lyrics",
            },
            {
                "id": 202,
                "trackName": "รออยู่ตรงนี้",
                "artistName": "Hum",
                "duration": 250,
                "syncedLyrics": "[00:05.00]Right artist lyrics",
            },
        ]

    monkeypatch.setattr(lyrics_service, "_query_lrclib", fake_query_lrclib)
    results = asyncio.run(
        search_lrclib("รออยู่ตรงนี้ - Hum [Official Audio]", target_duration=255, target_artist="GMM GRAMMY OFFICIAL")
    )
    assert results[0]["id"] == 202
    assert results[0]["artist_name"] == "Hum"


# ---------------------------------------------------------------------------
# Vocal-activity alignment
# ---------------------------------------------------------------------------

from app.lyrics_service import align_lines_to_vocals  # noqa: E402


def _two_verse_lines() -> list[dict]:
    lrc = "\n".join(
        [f"[00:{10 + 4 * i:02d}.00]verse one line {i}" for i in range(8)]
        + [f"[01:{10 + 4 * i:02d}.00]verse two line {i}" for i in range(8)]
    )
    return parse_lrc(lrc)


def _activity_for(lines: list[dict], scale: float, shifts: list[int], total_ms: int) -> list[float]:
    frame = 100
    act = [0.05] * (total_ms // frame)
    sec = 0
    for i, ln in enumerate(lines):
        if i and ln["start_ms"] - lines[i - 1]["end_ms"] > 3000:
            sec += 1
        a = int((scale * ln["start_ms"] + shifts[sec]) / frame) + 2
        b = int((scale * ln["end_ms"] + shifts[sec]) / frame) - 2
        for f in range(max(0, a), min(len(act), b)):
            act[f] = 0.95
    return act


def test_align_recovers_tempo_and_section_shifts():
    lines = _two_verse_lines()
    act = _activity_for(lines, scale=1.2, shifts=[6000, 15000], total_ms=150_000)
    result = align_lines_to_vocals(lines, act, 100)
    assert result is not None
    new_lines, info = result
    assert info["scale"] == pytest.approx(1.2, abs=0.02)
    for old, new in zip(lines, new_lines):
        sec_shift = 6000 if old["start_ms"] < 60_000 else 15000
        assert abs(new["start_ms"] - (1.2 * old["start_ms"] + sec_shift)) <= 700


def test_align_leaves_matching_timing_alone():
    lines = _two_verse_lines()
    act = _activity_for(lines, scale=1.0, shifts=[0, 0], total_ms=110_000)
    assert align_lines_to_vocals(lines, act, 100) is None


def test_align_rejects_flat_activity():
    lines = _two_verse_lines()
    assert align_lines_to_vocals(lines, [0.5] * 1500, 100) is None


# ---------------------------------------------------------------------------
# Subtitle track language selection
# ---------------------------------------------------------------------------

from app.youtube_service import _pick_subtitle_track  # noqa: E402

_F = [{"ext": "json3", "url": "x"}]


def _auto_with_translations(orig: str) -> dict:
    auto = {lang: _F for lang in ("ab", "th", "ja", "ko", "en", "fr")}
    auto[f"{orig}-orig"] = _F
    return auto


def test_pick_prefers_sung_language_over_translations():
    # Hotel California (Live 1977): manual en-US plus translated fil/ja/pt/es-419.
    info = {
        "language": "en",
        "subtitles": {"en-US": _F, "fil": _F, "ja": _F, "pt": _F, "es-419": _F},
        "automatic_captions": _auto_with_translations("en"),
    }
    assert _pick_subtitle_track(info, allow_auto=False)[:2] == ("en-US", "manual")


def test_pick_skips_translation_only_manual_tracks():
    # Thai song with only an English translation: no manual pick (LRCLIB/ASR instead).
    info = {
        "language": "th",
        "subtitles": {"en": _F},
        "automatic_captions": _auto_with_translations("th"),
    }
    assert _pick_subtitle_track(info, allow_auto=False) is None
    assert _pick_subtitle_track(info, allow_auto=True)[:2] == ("th-orig", "auto")


def test_pick_auto_uses_asr_not_machine_translation():
    info = {"language": None, "subtitles": {}, "automatic_captions": _auto_with_translations("en")}
    assert _pick_subtitle_track(info, allow_auto=True)[:2] == ("en-orig", "auto")


def test_pick_explicit_request_still_allowed():
    info = {
        "language": "en",
        "subtitles": {"en-US": _F, "ja": _F},
        "automatic_captions": _auto_with_translations("en"),
    }
    assert _pick_subtitle_track(info, "ja", allow_auto=False)[:2] == ("ja", "manual")
