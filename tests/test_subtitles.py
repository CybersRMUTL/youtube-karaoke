"""Tests for karaoke classification and subtitle parsing."""

import asyncio
import json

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
                "syncedLyrics": "[00:05.00]เนื้อเพลงของศิลปินอื่น",
            },
            {
                "id": 202,
                "trackName": "รออยู่ตรงนี้",
                "artistName": "Hum",
                "duration": 250,
                "syncedLyrics": "[00:05.00]เนื้อเพลงของศิลปินที่ถูก",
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


# --- Per-line refinement against the vocal track -------------------------------------

from app.lyrics_service import refine_lines_with_vocals  # noqa: E402


def _phrase_db(phrases, total_ms=60000, frame_ms=20, breaths=()):
    """Singing at -3 dB in the given (start, end) ms phrases, bleed at -20 dB elsewhere;
    optional short breaths (start, end) inside phrases."""
    n = total_ms // frame_ms
    db = [-20.0] * n
    for a, b in phrases:
        for i in range(a // frame_ms, b // frame_ms):
            db[i] = -3.0
    for a, b in breaths:
        for i in range(a // frame_ms, b // frame_ms):
            db[i] = -20.0
    return db


def test_refine_snaps_late_lines_to_vocal_onsets():
    phrases = [(5000, 9000), (10000, 14000), (15500, 19000), (20000, 24000), (25000, 29000)]
    db = _phrase_db(phrases)
    # Lyric file is ~600 ms late on every line.
    lines = [
        {"start_ms": a + 600, "end_ms": phrases[i + 1][0] + 600 if i + 1 < len(phrases) else b + 600,
         "text": f"line {i}", "words": []}
        for i, (a, b) in enumerate(phrases)
    ]
    new, info = refine_lines_with_vocals(lines, db, 20)
    for ln, (a, _b) in zip(new, phrases):
        assert abs(ln["start_ms"] - a) <= 40
    assert info["snapped"] == len(phrases)
    # Lines never overlap and stay in order.
    for cur, nxt in zip(new, new[1:]):
        assert cur["end_ms"] <= nxt["start_ms"]


def test_refine_sweep_pauses_on_breath_and_ends_with_the_singing():
    phrases = [(5000, 9000), (12000, 16000), (17000, 21000)]
    db = _phrase_db(phrases, breaths=[(6000, 7000)])  # 1 s breath inside line 0
    lines = [
        {"start_ms": 5000, "end_ms": 12000, "text": "a", "words": []},
        {"start_ms": 12000, "end_ms": 17000, "text": "b", "words": []},
        {"start_ms": 17000, "end_ms": 22000, "text": "c", "words": []},
    ]
    new, _info = refine_lines_with_vocals(lines, db, 20)
    sweep = new[0]["sweep"]
    fr = [f for _t, f in sweep]
    assert fr == sorted(fr) and fr[0] == 0 and fr[-1] == 1.0
    # Sung 1 s, breath 1 s, sung 2 s: the sweep holds at 1/3 during the breath ...
    at = {t: f for t, f in sweep}
    assert abs(at[6000] - 1 / 3) < 0.02 and abs(at[7000] - 1 / 3) < 0.02
    # ... and is complete when the singing stops at 9 s, not at the next line (12 s).
    assert sweep[-1][0] == 9000


def test_refine_clears_screen_before_a_long_break():
    phrases = [(5000, 9000), (30000, 34000), (35000, 39000)]
    db = _phrase_db(phrases)
    lines = [
        {"start_ms": 5000, "end_ms": 30000, "text": "a", "words": []},
        {"start_ms": 30000, "end_ms": 35000, "text": "b", "words": []},
        {"start_ms": 35000, "end_ms": 40000, "text": "c", "words": []},
    ]
    new, _info = refine_lines_with_vocals(lines, db, 20)
    assert new[0]["end_ms"] < 12000  # not held through the 21 s instrumental break


def test_refine_keeps_word_timed_lines():
    phrases = [(5000, 9000), (10000, 14000), (15000, 19000)]
    db = _phrase_db(phrases)
    words = [{"start_ms": 5600, "end_ms": 6000, "text": "x"}]
    lines = [
        {"start_ms": 5600, "end_ms": 10000, "text": "x", "words": words},
        {"start_ms": 10600, "end_ms": 15000, "text": "y", "words": []},
        {"start_ms": 15600, "end_ms": 20000, "text": "z", "words": []},
    ]
    new, _info = refine_lines_with_vocals(lines, db, 20)
    assert new[0] == lines[0]
    assert abs(new[1]["start_ms"] - 10000) <= 40


def test_refine_needs_vocal_evidence():
    lines = [{"start_ms": 1000 * i, "end_ms": 1000 * i + 900, "text": "t", "words": []} for i in range(5)]
    assert refine_lines_with_vocals(lines, [-20.0] * 3000, 20) is None


from app.lyrics_service import estimate_syllables  # noqa: E402


@pytest.mark.parametrize(
    "text,count",
    [
        ("ดูคอนเสิร์ตมา", 4),
        ("กลับมาที่บ้าน ดูตัวเราหนา", 8),
        ("เฮ้อดุ๊กก็ดูเท่ยังไม่พอ", 8),
        ("ก็ดำเหลือเกินถ้าเทียบกับเรา", 8),
        ("เห็นแล้วยังไม่หล่อเท่าเรา", 7),
        ("หัวใจฉันแทบบ้า", 5),
    ],
)
def test_estimate_thai_syllables(text, count):
    assert estimate_syllables(text) == count


def test_refine_lights_each_syllable_at_its_attack():
    # One legato phrase 5.0-9.0 s with 4 syllable attacks (dips then rises), the last held.
    db = _phrase_db([(5000, 9000), (12000, 16000), (17000, 21000)])
    for dip in (5480, 5980, 6480):  # short dips before attacks at ~5.5, 6.0, 6.5 s
        for i in range(dip // 20, dip // 20 + 3):
            db[i] = -12.0
    lines = [
        {"start_ms": 5000, "end_ms": 12000, "text": "ดูคอนเสิร์ตมา", "words": []},
        {"start_ms": 12000, "end_ms": 17000, "text": "b", "words": []},
        {"start_ms": 17000, "end_ms": 22000, "text": "c", "words": []},
    ]
    new, _info = refine_lines_with_vocals(lines, db, 20)
    sweep = new[0]["sweep"]
    lit_at = [t for t, f in sweep[::2]]
    assert len(lit_at) == 4
    for got, want in zip(lit_at, (5000, 5540, 6040, 6540)):
        assert abs(got - want) <= 60
    # The held last syllable is fully lit long before the note ends (9 s).
    assert sweep[-1][1] == 1.0 and sweep[-1][0] <= 6540 + 400


def test_lrclib_ignores_artist_named_in_another_songs_feat_credit(monkeypatch):
    # "Artist - Title" video; LRCLIB only has a different song featuring that artist.
    async def fake_query_lrclib(q, client):
        return [
            {
                "id": 303,
                "trackName": "ทุกด้านทุกมุม (feat. ปู พงษ์สิทธิ์ คำภีร์)",
                "artistName": "Potato",
                "duration": 312,
                "syncedLyrics": "[00:05.00]เนื้อเพลงอื่น",
            },
        ]

    monkeypatch.setattr(lyrics_service, "_query_lrclib", fake_query_lrclib)
    results = asyncio.run(
        search_lrclib("พงษ์สิทธิ์ คำภีร์ - หนุ่มน้อย【Official Audio】", target_duration=309)
    )
    assert results == []


def test_lrclib_keeps_romanised_title_when_artist_and_length_match(monkeypatch):
    async def fake_query_lrclib(q, client):
        return [
            {
                "id": 404,
                "trackName": "Num Noi",
                "artistName": "พงษ์สิทธิ์ คำภีร์",
                "duration": 309,
                "syncedLyrics": "[00:05.00]เนื้อเพลงที่ถูกต้อง",
            },
        ]

    monkeypatch.setattr(lyrics_service, "_query_lrclib", fake_query_lrclib)
    results = asyncio.run(
        search_lrclib("พงษ์สิทธิ์ คำภีร์ - หนุ่มน้อย", target_duration=309, target_artist="พงษ์สิทธิ์ คำภีร์")
    )
    assert [r["id"] for r in results] == [404]


def test_lrclib_never_swaps_in_another_song_of_the_same_length(monkeypatch):
    async def fake_query_lrclib(q, client):
        return [
            {
                "id": 505,
                "trackName": "เหงา...ไม่เข้าใจ",
                "artistName": "คาราบาว",
                "duration": 289,
                "syncedLyrics": "[00:05.00]เนื้อเพลงอื่น",
            },
        ]

    monkeypatch.setattr(lyrics_service, "_query_lrclib", fake_query_lrclib)
    results = asyncio.run(
        search_lrclib("คาราบาว - หลงวัฒน์ (คอนเสิร์ต 35 ปี)", target_duration=288, target_artist="คาราบาว")
    )
    assert results == []


def test_cache_pruning_keeps_songs_in_the_room(monkeypatch, tmp_path):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_cache_limit_bytes", lambda: 2)  # room for two 1-byte songs
    monkeypatch.setattr("app.ai_vocal_service.remove_ai_cache", lambda _v: None)
    import os, time as _t

    for i, vid in enumerate(["queued00001", "oldsong0001", "played00001"]):
        p = tmp_path / f"{vid}.mp4"
        p.write_bytes(b"x")
        os.utime(p, (_t.time() - 100 + i, _t.time() - 100 + i))
    monkeypatch.setattr(ys, "_cache_protector", lambda: {"queued00001"})

    class FakeYDL:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def add_post_processor(self, pp, when="post_process"):
            pass

        def extract_info(self, url, download=False):
            (tmp_path / "newsong0001.part.mp4").write_bytes(b"y")
            return {"title": "เพลงใหม่", "duration": 200, "formats": [{"url": "stream"}]}

    monkeypatch.setattr(ys.yt_dlp, "YoutubeDL", FakeYDL)
    monkeypatch.setattr(ys, "_remember_song_language", lambda *_a: None)
    ys._download_media_sync("newsong0001", tmp_path / "newsong0001.mp4")
    # The download keeps the song's details, so its lyrics don't ask YouTube again.
    assert ys._load_saved_info("newsong0001")["title"] == "เพลงใหม่"
    left = sorted(p.stem for p in tmp_path.glob("*.mp4"))
    # Oldest unprotected files go first; the queued song stays although it is the oldest.
    assert left == ["newsong0001", "queued00001"]


def test_cache_limit_counts_disk_space_of_everything_a_song_made(monkeypatch, tmp_path):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    removed_ai: list[str] = []
    monkeypatch.setattr("app.ai_vocal_service.remove_ai_cache", removed_ai.append)
    import os, time as _t

    sizes = {"oldbig00001": 600, "inplaylist1": 300, "recent00001": 100}
    for i, (vid, n) in enumerate(sizes.items()):
        p = tmp_path / f"{vid}.mp4"
        p.write_bytes(b"x" * 10)
        (tmp_path / f"{vid}.ai").mkdir()
        (tmp_path / f"{vid}.ai" / "c0.flac").write_bytes(b"x" * n)  # stems count too
        os.utime(p, (_t.time() - 100 + i, _t.time() - 100 + i))
    monkeypatch.setattr(ys, "_cache_protector", lambda: {"inplaylist1"})
    monkeypatch.setattr(ys, "_cache_limit_bytes", lambda: 700)
    # 1030 bytes in use: removing the big old song is enough; the playlist song stays.
    assert ys.prune_cache() == ["oldbig00001"]
    assert removed_ai == ["oldbig00001"]
    assert ys.prune_cache() == []  # under the limit now


def test_description_lyrics_skip_blurbs_credits_and_links():
    from app.youtube_service import description_lyric_lines, is_official_channel

    desc = """"เพลงดัง" บทเพลงจากศิลปินขวัญใจ
【เนื้อเพลง】
เขาเดินเข้าออก ในซอยทุกวัน
เพื่อนฝูงทุกคนต่างรักใคร่เขา

ทุกๆตอนเช้า แต่งตัวไปเรียน

คำร้อง : ใครสักคน
ทำนอง/เรียบเรียง: อีกคน
ติดตามได้ที่ https://example.com
#เพลงไทย
Spotify: https://example.com/x
"""
    lines = description_lyric_lines(desc)
    texts = [t for t, _p in lines]
    assert texts[1:] == [
        "เขาเดินเข้าออก ในซอยทุกวัน",
        "เพื่อนฝูงทุกคนต่างรักใคร่เขา",
        "ทุกๆตอนเช้า แต่งตัวไปเรียน",
    ]
    # Paragraphs: the blurb and first verse share one, the next verse has its own.
    paras = [p for _t, p in lines]
    assert paras[1] == paras[2] < paras[3]
    assert is_official_channel({"channel": "Carabao Official"})
    assert is_official_channel({"channel": "Someone", "channel_is_verified": True})
    assert not is_official_channel({"channel": "Lyrics Fan 99 Thai"})


def test_description_lyrics_write_out_repeated_choruses():
    from app.youtube_service import description_lyric_lines

    desc = """Lyrics

ท่อนแรกบรรทัดหนึ่ง
ท่อนแรกบรรทัดสอง

* ก่อนฮุคบรรทัดหนึ่ง
ก่อนฮุคบรรทัดสอง

** ฮุคบรรทัดหนึ่ง
ฮุคบรรทัดสอง

ท่อนสองบรรทัดหนึ่ง

( * , ** )

สะพานบรรทัดหนึ่ง

(ซ้ำ ** x2)
#เพลงไทย
"""
    lines = description_lyric_lines(desc)
    assert [t for t, _p in lines] == [
        "ท่อนแรกบรรทัดหนึ่ง", "ท่อนแรกบรรทัดสอง",
        "ก่อนฮุคบรรทัดหนึ่ง", "ก่อนฮุคบรรทัดสอง",
        "ฮุคบรรทัดหนึ่ง", "ฮุคบรรทัดสอง",
        "ท่อนสองบรรทัดหนึ่ง",
        "ก่อนฮุคบรรทัดหนึ่ง", "ก่อนฮุคบรรทัดสอง",
        "ฮุคบรรทัดหนึ่ง", "ฮุคบรรทัดสอง",
        "สะพานบรรทัดหนึ่ง",
        "ฮุคบรรทัดหนึ่ง", "ฮุคบรรทัดสอง",
        "ฮุคบรรทัดหนึ่ง", "ฮุคบรรทัดสอง",
    ]
    # Each repeated chorus is its own paragraph, so each is kept only if it is sung.
    paras = [p for _t, p in lines]
    assert paras[7] == paras[8] != paras[9] == paras[10]
    assert paras[12] != paras[14]


def test_lyrics_script_rules():
    from app.lyrics_service import lyrics_are_thai, text_in_script

    assert lyrics_are_thai("[00:01.00]ฉันไม่ได้อยากให้เธอเข้าใจผิด\n[00:05.00]oh baby")
    assert not lyrics_are_thai("[00:01.00]Chun mai dai yak hai ter kao jai pid")
    assert text_in_script("Hello from the other side", "latin")
    assert not text_in_script("사랑해 너를 정말 사랑해", "latin")
    assert text_in_script("사랑해", None)


def test_thai_song_never_takes_romanised_or_foreign_lyrics(monkeypatch):
    async def fake_query_lrclib(q, client):
        return [
            {"id": 1, "trackName": "อย่าเข้าใจฉันผิด", "artistName": "Triumphs Kingdom",
             "duration": 227, "syncedLyrics": "[00:05.00]Chun mai dai yak hai ter\n[00:09.00]Lae gor mai"},
            {"id": 2, "trackName": "อย่าเข้าใจฉันผิด", "artistName": "Triumphs Kingdom",
             "duration": 228, "syncedLyrics": "[00:05.00]ฉันไม่ได้อยากให้เธอ\n[00:09.00]และก็ไม่อยาก"},
        ]

    monkeypatch.setattr(lyrics_service, "_query_lrclib", fake_query_lrclib)
    results = asyncio.run(
        search_lrclib("Triumphs Kingdom - อย่าเข้าใจฉันผิด", target_duration=227, target_artist="TK")
    )
    assert [r["id"] for r in results] == [2]


def test_song_language_decides_lyrics_script():
    from app import youtube_service as ys

    assert ys.lyrics_script_for({"title": "หมวยนี่คะ - China Dolls"}) == "thai"
    assert ys.lyrics_script_for({"title": "Love Love Love", "language": "th"}) == "thai"
    assert ys.lyrics_script_for({"title": "Tom Odell - China Dolls", "language": "en"}) == "latin"
    ys.set_foreign_lyrics_mode("original")
    try:
        assert ys.lyrics_script_for({"title": "BTS - Spring Day", "language": "ko"}) is None
        assert ys.lyrics_script_for({"title": "ใจ - ศิลปิน"}) == "thai"
    finally:
        ys.set_foreign_lyrics_mode("en")


def test_failed_prefetch_waits_before_retrying(monkeypatch):
    from app import youtube_service as ys

    calls = []

    async def failing(video_id):
        calls.append(video_id)
        raise RuntimeError("Sign in to confirm you're not a bot")

    monkeypatch.setattr(ys, "ensure_media_cached", failing)
    ys._prefetch_failures.clear()

    async def run():
        ys.prefetch_media("botcheck001")
        await asyncio.sleep(0.05)
        for _ in range(5):  # the room watcher asks again every couple of seconds
            ys.prefetch_media("botcheck001")
            await asyncio.sleep(0.01)

    asyncio.run(run())
    assert calls == ["botcheck001"]
    assert ys._prefetch_failures["botcheck001"][0] == 1
    ys._prefetch_failures.clear()


def test_duet_marks_tag_lines_and_leave_clean_text():
    from app.lyrics_service import parse_lrc, split_singer_mark

    assert split_singer_mark("(ช) ฉันยังรอ") == ("m", "ฉันยังรอ")
    assert split_singer_mark("หญิง: เธออยู่ไหน") == ("f", "เธออยู่ไหน")
    assert split_singer_mark("( พร้อม )") == ("both", "")
    assert split_singer_mark("[M] hello") == ("m", "hello")
    assert split_singer_mark("(ซ้ำ *)")[0] is None
    assert split_singer_mark("ทำนอง: ใครสักคน")[0] is None  # a credit, not a singer

    lrc = """[00:01.00](ช) บรรทัดแรกของผู้ชาย
[00:05.00]บรรทัดสองของผู้ชาย
[00:09.00](ญ)
[00:10.00]บรรทัดของผู้หญิง
[00:14.00]พร้อม: ร้องด้วยกัน"""
    lines = parse_lrc(lrc)
    assert [(ln["text"], ln.get("singer")) for ln in lines] == [
        ("บรรทัดแรกของผู้ชาย", "m"),
        ("บรรทัดสองของผู้ชาย", "m"),
        ("บรรทัดของผู้หญิง", "f"),
        ("ร้องด้วยกัน", "both"),
    ]
    # A solo song is untouched.
    assert "singer" not in parse_lrc("[00:01.00]เพลงเดี่ยว")[0]


def test_description_keeps_duet_marks():
    from app.youtube_service import description_lyric_lines

    desc = """ชาย: ท่อนแรกของผู้ชาย
ท่อนต่อของผู้ชาย
(ญ)
ท่อนของผู้หญิง
คำร้อง: ใครสักคน"""
    texts = [t for t, _p in description_lyric_lines(desc)]
    assert texts == ["ชาย: ท่อนแรกของผู้ชาย", "ท่อนต่อของผู้ชาย", "(ญ)", "ท่อนของผู้หญิง"]


def test_a_line_written_whole_where_it_is_split_elsewhere_becomes_its_parts():
    from app.lyric_align_service import _split_joined_lines

    lines = [
        {"start_ms": 5000, "end_ms": 11000, "text": "ฉันจะไป"},
        {"start_ms": 11000, "end_ms": 20000, "text": "กับเธอ"},
        {"start_ms": 30000, "end_ms": 36000, "text": "ท่อนอื่นของเพลง"},
        {"start_ms": 40000, "end_ms": 46000, "text": "ฉันจะไป กับเธอ"},
        {"start_ms": 46000, "end_ms": 50000, "text": "บรรทัดถัดไป"},
    ]
    out = _split_joined_lines(lines)
    assert [ln["text"] for ln in out] == [
        "ฉันจะไป", "กับเธอ", "ท่อนอื่นของเพลง", "ฉันจะไป", "กับเธอ", "บรรทัดถัดไป",
    ]
    # The split line keeps its time span, shared by the parts' lengths.
    assert out[3]["start_ms"] == 40000 and out[4]["end_ms"] == 46000
    assert out[3]["end_ms"] == out[4]["start_ms"] == 40000 + 6000 * len("ฉันจะไป") // len("ฉันจะไปกับเธอ")
    # Nothing to split: unchanged.
    assert _split_joined_lines(lines[:3]) == lines[:3]


def test_hard_songs_keep_only_found_lines_that_agree_and_use_the_nearest_repeat():
    from app.lyric_align_service import _consistent_anchors

    # File: a verse at 40-50 s, the same verse again at 100-110 s.
    texts = ["หนึ่งสองสาม", "สี่ห้าหก", "เจ็ดแปดเก้า", "สิบสิบเอ็ด"]
    lines = [{"start_ms": 40000 + k * 3000, "text": t} for k, t in enumerate(texts)]
    lines += [{"start_ms": 100000 + k * 3000, "text": t} for k, t in enumerate(texts)]
    lines.append({"start_ms": 200000, "text": "ท่อนจบ"})

    def found(at, idx):
        return {"start_ms": at, "text": lines[idx]["text"], "lrc_index": idx}

    # The MV stops the song for a scene: the second verse comes 8 s early. The matcher
    # labelled it with the first verse's lines (same words); one stray match too.
    got = [found(40500, 0), found(43500, 1), found(46400, 2),
           found(52000, 8),  # stray: a lone match far from the file's timing
           found(92100, 0), found(95000, 1), found(100800, 3)]
    kept = _consistent_anchors(got, lines)
    assert [(k["start_ms"], k["lrc_index"]) for k in kept] == [
        (40500, 0), (43500, 1), (46400, 2), (92100, 4), (95000, 5), (100800, 7),
    ]



def test_lyrics_that_cant_be_checked_by_ear_need_the_videos_artist():
    from app.youtube_service import _lrc_artist_confirmed

    topic = {"title": "Ding Dong", "channel": "Anan Anwar - Topic", "artist": "Anan Anwar",
             "tags": ["Anan Anwar", "อนัน อันวา", "Ding Dong"]}
    assert not _lrc_artist_confirmed({"artist_name": "Amarion", "artist_score": 0}, topic)
    assert _lrc_artist_confirmed({"artist_name": "อนัน อันวา", "artist_score": 0}, topic)
    # Artist only in the title ("Song : Artist") or in the tags, under another spelling.
    mv = {"title": "SHA-LA-LA-LA : Pookie [Official MV]", "channel": "RSMUSIC-X",
          "tags": ["Pookie", "ปุ๊กกี้"]}
    # A stage name that is the first word of the full name: only for the same title.
    pookie = {"artist_name": "ปุ๊กกี้ ปริศนา พรายแสง", "artist_score": 0}
    assert _lrc_artist_confirmed({**pookie, "title_score": 1.0}, mv)
    assert not _lrc_artist_confirmed({**pookie, "title_score": 0.6}, mv)
    # A short name inside someone else's: LISA is not Lisa McHugh or Gina-Lisa.
    lisa = {"title": "LISA - 'MONEY' EXCLUSIVE PERFORMANCE VIDEO", "channel": "LLOUD Official"}
    assert not _lrc_artist_confirmed({"artist_name": "Lisa McHugh", "artist_score": 0, "title_score": 0.5}, lisa)
    assert not _lrc_artist_confirmed({"artist_name": "Gina-Lisa", "artist_score": 0, "title_score": 1.0}, lisa)
    assert _lrc_artist_confirmed({"artist_name": "LISA", "artist_score": 0, "title_score": 1.0}, lisa)
    assert _lrc_artist_confirmed({"artist_name": "Pookie", "artist_score": 0}, {"title": "X : Pookie"})


def test_performance_video_words_and_quotes_are_not_searched_for():
    from app.lyrics_service import clean_song_title

    assert clean_song_title("LISA - 'MONEY' EXCLUSIVE PERFORMANCE VIDEO") == "LISA - MONEY"
    assert clean_song_title("BLACKPINK - ‘How You Like That’ DANCE PERFORMANCE VIDEO") == (
        "BLACKPINK - How You Like That"
    )
    assert clean_song_title("IU - Love wins all M/V") == "IU - Love wins all"
    assert clean_song_title("Don't Stop Me Now - Queen") == "Don't Stop Me Now - Queen"


def test_cover_titles_are_searched_by_the_song():
    from app.lyrics_service import clean_song_title

    assert clean_song_title("ผีเสื้อราตรี - แคทรียา อิงลิช (Cover) | Nont Tanont") == "ผีเสื้อราตรี - แคทรียา อิงลิช"
    assert clean_song_title("MONEY - LISA cover by Jane") == "MONEY - LISA"
    assert clean_song_title("Cover | ขาหมู - ตูน บอดี้แสลม") == "ขาหมู - ตูน บอดี้แสลม"
    assert clean_song_title("Cover: Shape of You - Ed Sheeran") == "Shape of You - Ed Sheeran"
    assert clean_song_title("บอดี้การ์ด - เต๋า สมชาย | Official MV") == "บอดี้การ์ด - เต๋า สมชาย"
    assert clean_song_title("Undercover - Kehlani") == "Undercover - Kehlani"


def test_youtubes_song_credit_is_searched_before_the_title(monkeypatch):
    import asyncio

    from app import youtube_service as ys

    asked: list[tuple[str, str]] = []

    async def fake_search(query, target_duration=None, target_artist="", script="auto"):
        asked.append((query, target_artist))
        if query == "Jane - MONEY":
            return [{"id": 1}, {"id": 2}]
        return [{"id": 2}, {"id": 3}]

    monkeypatch.setattr(ys, "search_lrclib", fake_search)
    cover = {"title": "MONEY (LISA) cover by Jane | Jane Sings", "channel": "Jane Sings",
             "track": "MONEY", "artist": "Jane"}
    hits = asyncio.run(ys._search_lrclib_for_video(cover, 171, None))
    assert asked == [("Jane - MONEY", "Jane"), (cover["title"], "Jane Sings")]
    assert [h["id"] for h in hits] == [1, 2, 3]
    # No credit: the title alone, as before.
    asked.clear()
    asyncio.run(ys._search_lrclib_for_video({"title": "X - Y", "channel": "C"}, None, None))
    assert asked == [("X - Y", "C")]


def test_of_two_heard_lyrics_the_one_with_every_chorus_written_out_wins(monkeypatch, tmp_path):
    """One upload writes each chorus out, another only once: both are heard ("ok"), and
    the fuller one times more of the singing. Shorter ones after an "ok" aren't checked."""
    import asyncio

    from app import lyric_align_service as la
    from app import youtube_service as ys

    def lrc(n):
        return "\n".join(f"[00:{10 + 2 * i:02d}.00]ท่อนที่ {i}" for i in range(n))

    hits = [
        {"id": 1, "track_name": "เพลง", "artist_name": "ก", "duration_match": "exact", "synced_lyrics": lrc(20)},
        {"id": 2, "track_name": "เพลง", "artist_name": "ก", "duration_match": "exact", "synced_lyrics": lrc(15)},
        {"id": 3, "track_name": "เพลง", "artist_name": "ก", "duration_match": "exact", "synced_lyrics": lrc(25)},
    ]
    checked: list[int] = []

    def fake_align(video_id, lines, emissions=None, lang=None):
        checked.append(len(lines))
        return (lines, {"lines": len(lines) - 1}), "ok"

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)

    async def fake_info(video_id, saved_ok=False):
        return {"title": "เพลง - ก", "channel": "ก", "duration": 120}

    async def fake_search(info, duration, script):
        return hits

    async def no_vocal_map(video_id, lines):
        return None

    async def no_anchor(fmts):
        return [], 200

    monkeypatch.setattr(ys, "get_video_info", fake_info)
    monkeypatch.setattr(ys, "_search_lrclib_for_video", fake_search)
    monkeypatch.setattr(ys, "_align_with_vocal_map", no_vocal_map)
    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", no_anchor)
    monkeypatch.setattr(la, "is_available", lambda: True)
    monkeypatch.setattr(la, "load_emissions", lambda video_id, lang=None: object())
    monkeypatch.setattr(la, "align_for_video", fake_align)
    r = asyncio.run(ys._fetch_subtitles_uncached("fullchorus1"))
    assert len(r["lines"]) == 25
    assert checked == [20, 25]  # the 15-line one could not have beaten the first


def test_videos_are_downloaded_sharp_not_as_youtubes_360p_single_file():
    from app import youtube_service as ys

    fmt = ys._video_format(1080)
    first = fmt.split("/")[0]
    assert first == "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]"
    assert fmt.index("best[ext=mp4][vcodec!=none][acodec!=none]") > fmt.index("bestvideo[height<=1080]+bestaudio")
    assert ys._video_format(720).startswith("bestvideo[height<=720]")
    # 2K/4K: YouTube has only VP9/AV1 above 1080p; H.264 1080p is the fallback.
    four_k = ys._video_format(2160).split("/")
    assert four_k[0].startswith("bestvideo[height<=2160][height>1080][vcodec^=vp09]")
    assert "bestvideo[height<=1080][vcodec^=avc1]+bestaudio[ext=m4a]" in four_k


def test_the_chosen_picture_quality_is_kept_across_restarts(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_video_height", 1080)
    ys.set_video_height(2160)
    assert ys.get_video_height() == 2160
    assert ys._initial_video_height() == 2160
    import pytest

    with pytest.raises(ValueError):
        ys.set_video_height(900)


def test_only_songs_below_the_chosen_quality_that_youtube_has_sharper_are_upgraded(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_video_height", 1080)
    monkeypatch.setattr(ys, "_picture_upgrades", True)  # off by default; the host turned it on
    for vid, h in (("lowlow1", 360), ("sharp01", 1080)):
        (tmp_path / f"{vid}.mp4").write_bytes(b"x")
        ys._write_video_sidecar(vid, h)
    assert ys.wants_sharper_picture("lowlow1")
    assert not ys.wants_sharper_picture("sharp01")
    assert not ys.wants_sharper_picture("missing1")
    # YouTube was asked once and has nothing sharper than 360p: not asked again.
    ys._write_video_sidecar("lowlow1", 360, best_at={"1080": 360})
    assert not ys.wants_sharper_picture("lowlow1")
    # Raised to 4K later: worth asking again.
    monkeypatch.setattr(ys, "_video_height", 2160)
    assert ys.wants_sharper_picture("lowlow1")
    info = {"formats": [{"vcodec": "vp09", "height": 2160}, {"vcodec": "avc1", "height": 1080}, {"vcodec": "none", "height": None}]}
    assert ys.best_height_available(info, 1440) == 1080
    assert ys.best_height_available(info) == 2160


def test_a_picture_upgrade_is_tried_once_not_again_and_again(tmp_path, monkeypatch):
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_video_height", 1080)
    monkeypatch.setattr(ys, "_picture_upgrades", True)
    # YouTube's tallest is a 1070p VP9; at 1080 the download takes the 804p H.264.
    info = {"formats": [
        {"vcodec": "vp09.00.40.08", "height": 1070},
        {"vcodec": "avc1.4d401f", "height": 804, "ext": "mp4"},
    ]}
    assert ys.best_height_available(info, 1080) == 804
    assert ys.best_height_available(info, 2160) == 804  # VP9 is taken only above 1080p
    (tmp_path / "loopvid1.mp4").write_bytes(b"x")
    ys._write_video_sidecar("loopvid1", 804, best_at={"1080": 1070})
    assert not ys.wants_sharper_picture("loopvid1")  # tried at 1080 already
    ys._write_video_sidecar("loopvid1", 804, best_at={})
    monkeypatch.setattr(ys, "_upgrade_retry_at", {"loopvid1": ys.time.monotonic() + 60})
    assert not ys.wants_sharper_picture("loopvid1")  # failed a moment ago: waits


def test_a_verse_written_on_one_description_line_is_cut_into_sung_phrases():
    from app.youtube_service import description_lyric_lines, split_long_lyric

    phrases = ["ก" * 20, "ข" * 25, "ค" * 18, "ง" * 22, "จ" * 30, "ฉ" * 5]
    verse = " ".join(phrases)
    parts = split_long_lyric(verse)
    assert len(parts) > 1 and all(len(p) <= 60 for p in parts)
    assert " ".join(parts) == verse  # nothing lost or reordered
    assert not parts[-1].startswith("ฉ")  # a 5-letter tail joins the phrase before it
    assert split_long_lyric("สั้นๆ ไม่ต้องตัด") == ["สั้นๆ ไม่ต้องตัด"]
    lines = description_lyric_lines(f"เนื้อเพลง\n\n{verse}\nบรรทัดถัดไปของเพลง")
    assert [t for t, _ in lines][-1] == "บรรทัดถัดไปของเพลง"
    assert len(lines) == len(parts) + 1  # the "เนื้อเพลง" heading is not a lyric


def test_a_subtitle_source_marked_wrong_is_skipped_for_that_song(tmp_path, monkeypatch):
    import asyncio
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_BAD_SUBS_PATH", tmp_path / "bad.json")
    monkeypatch.setattr(ys, "_bad_subs", None)
    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    info = {
        "title": "เพลงทดสอบ", "channel": "ช่อง", "duration": 200, "description": "",
        "subtitles": {"th": [{"ext": "json3", "url": "manual"}]},
        "automatic_captions": {"th": [{"ext": "json3", "url": "auto"}]},
    }

    async def fake_info(_vid, saved_ok=False):
        return info

    async def fake_lines(fmts):
        kind = fmts[0]["url"]
        return [{"start_ms": i * 5000, "end_ms": i * 5000 + 4000, "text": f"{kind} เนื้อเพลง {i}", "words": []} for i in range(8)], 200

    async def no_lrc(*_a, **_k):
        return []

    async def no_desc(*_a, **_k):
        return None

    async def same(_vid, result):
        return result

    monkeypatch.setattr(ys, "get_video_info", fake_info)
    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", fake_lines)
    monkeypatch.setattr(ys, "_search_lrclib_for_video", no_lrc)
    monkeypatch.setattr(ys, "_lyrics_from_official_description", no_desc)
    monkeypatch.setattr(ys, "_refine_with_vocals", same)

    first = asyncio.run(ys.get_subtitles("vidbad00001"))
    assert first["source_key"] == "youtube_manual:th" and first["bad_sources"] == 0
    ys.mark_subtitles_bad("vidbad00001", first["source_key"])
    second = asyncio.run(ys.get_subtitles("vidbad00001"))
    assert second["source_key"] == "youtube_auto:th" and second["bad_sources"] == 1
    monkeypatch.setattr(ys, "_bad_subs", None)  # read back from disk, as after a restart
    ys.mark_subtitles_bad("vidbad00001", second["source_key"])
    third = asyncio.run(ys.get_subtitles("vidbad00001"))
    assert not third["has_subtitles"]  # better none than ones marked wrong
    ys.clear_bad_subtitles("vidbad00001")
    assert asyncio.run(ys.get_subtitles("vidbad00001"))["source_key"] == "youtube_manual:th"


def test_youtubes_limited_reply_is_not_taken_as_no_lyrics(monkeypatch, tmp_path):
    import asyncio
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    calls = []

    async def limited_info(_vid, saved_ok=False):
        calls.append(1)
        return {"title": "Song", "description": "translated", "subtitles": {}, "_limited": True}

    async def same(_vid, result):
        return result

    monkeypatch.setattr(ys, "get_video_info", limited_info)
    monkeypatch.setattr(ys, "_refine_with_vocals", same)
    res = asyncio.run(ys.get_subtitles("limited0001"))
    assert res["limited"] and not res["has_subtitles"]
    asyncio.run(ys.get_subtitles("limited0001"))
    assert len(calls) == 1  # kept for a few minutes, then asked again (not for 15)
    t, cached = ys._sub_cache[("limited0001", None, None, ys._foreign_lyrics_mode)]
    ys._sub_cache[("limited0001", None, None, ys._foreign_lyrics_mode)] = (t - ys._LIMITED_RETRY_S - 1, cached)
    asyncio.run(ys.get_subtitles("limited0001"))
    assert len(calls) == 2


def test_a_song_played_before_gets_its_lyrics_without_asking_youtube(monkeypatch, tmp_path):
    """Song details, YouTube subtitle tracks and the chosen lyrics are kept on disk, so a
    song played again (after the 15-minute memory or a restart) doesn't ask YouTube."""
    import asyncio
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "_info_cache", {})
    monkeypatch.setattr(ys, "_remember_song_language", lambda *_a: None)
    calls = {"info": 0, "track": 0}

    def fake_extract(_vid):
        calls["info"] += 1
        return {
            "title": "เพลงทดสอบ", "channel": "ช่อง", "duration": 200, "description": "",
            "language": "th", "formats": [{"url": "stream"}],
            "subtitles": {"th": [{"ext": "json3", "url": "m"}, {"ext": "srv1", "url": "x"}]},
            "automatic_captions": {},
        }

    async def fake_lines(fmts):
        calls["track"] += 1
        return [{"start_ms": i * 5000, "end_ms": i * 5000 + 4000, "text": f"เนื้อเพลง {i}", "words": []} for i in range(8)], 200

    async def same(_vid, result):
        return result

    monkeypatch.setattr(ys, "_extract_info_sync", fake_extract)
    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", fake_lines)
    monkeypatch.setattr(ys, "_refine_with_vocals", same)

    first = asyncio.run(ys.get_subtitles("again000001"))
    assert first["source"] == "youtube_manual" and calls == {"info": 1, "track": 1}
    saved = json.loads((tmp_path / "again000001.info.json").read_text())
    assert "formats" not in saved and saved["subtitles"]["th"] == [{"ext": "json3", "url": "m"}]

    # As after a restart: nothing in memory.
    monkeypatch.setattr(ys, "_sub_cache", {})
    monkeypatch.setattr(ys, "_info_cache", {})
    again = asyncio.run(ys.get_subtitles("again000001"))
    assert again["lines"] == first["lines"] and calls == {"info": 1, "track": 1}

    # Lyrics re-made (e.g. the vocal map is ready): the kept details and track are used.
    ys.invalidate_subtitles("again000001")
    remade = asyncio.run(ys.get_subtitles("again000001"))
    assert remade["lines"] == first["lines"] and calls == {"info": 1, "track": 1}


def test_an_expired_kept_track_address_is_refreshed_once(monkeypatch, tmp_path):
    import asyncio
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    urls = []

    async def fake_lines(fmts):
        urls.append(fmts[0]["url"])
        return ([{"start_ms": 0, "end_ms": 1000, "text": "x", "words": []}], 200) if fmts[0]["url"] == "new" else ([], 403)

    async def fresh_info(_vid, saved_ok=False):
        return {"subtitles": {"th": [{"ext": "json3", "url": "new"}]}}

    monkeypatch.setattr(ys, "_download_yt_subtitle_lines", fake_lines)
    monkeypatch.setattr(ys, "get_video_info", fresh_info)
    old = {"_saved": True, "_saved_at": 0}  # kept long ago: its addresses have expired
    lines = asyncio.run(ys._yt_track_lines("expired0001", old, ("th", "manual", [{"ext": "json3", "url": "old"}])))
    assert lines and urls == ["old", "new"]
    asyncio.run(ys._yt_track_lines("expired0001", old, ("th", "manual", [{"ext": "json3", "url": "old"}])))
    assert urls == ["old", "new"]  # kept on disk now


def test_lyrics_wait_for_a_download_in_progress_instead_of_asking_youtube(monkeypatch, tmp_path):
    """The download keeps the song's details; lyrics asked for meanwhile wait for it."""
    import asyncio
    from app import youtube_service as ys

    monkeypatch.setattr(ys, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(ys, "_info_cache", {})
    monkeypatch.setattr(ys, "_download_locks", {})
    asked = []
    monkeypatch.setattr(ys, "_extract_info_sync", lambda vid: asked.append(vid) or {"title": "x", "duration": 1})

    async def run():
        lock = ys._download_locks.setdefault("waiting0001", asyncio.Lock())
        await lock.acquire()
        task = asyncio.create_task(ys.get_video_info("waiting0001", saved_ok=True))
        await asyncio.sleep(0.05)
        ys._save_info("waiting0001", {"title": "เพลง", "duration": 200, "formats": [1]})
        lock.release()
        return await task

    info = asyncio.run(run())
    assert info["title"] == "เพลง" and info["_saved"] and asked == []
