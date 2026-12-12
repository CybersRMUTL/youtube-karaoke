"""Tests for karaoke classification and subtitle parsing."""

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
