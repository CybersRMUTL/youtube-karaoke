"""Tests for Whisper vocal transcription filtering and Hybrid Lyrics Fusion."""

from app.whisper_align_service import (
    _is_hallucination,
    _phonetic_sim,
    fuse_lyrics_with_whisper,
    whisper_only_lines,
)


def test_phonetic_sim_tolerates_thai_singing_typos():
    assert _phonetic_sim("ลมอ่อนพัดโชยมา", "ล้มอ่อนพัฒโชยมา") >= 0.8
    assert _phonetic_sim("ทิ้งไว้เพียงอดีตที่ไม่เคยหวนมา", "ทิ้งไว้เพียงอดีที่ไม่เคยควรมา") >= 0.8
    assert _phonetic_sim("ซ่อนเธอไว้ในใจ", "คนละเพลงเลยครับ") < 0.35


def test_hallucination_filter():
    assert _is_hallucination("ขอบคุณครับ")
    assert _is_hallucination("โปรดติดตามช่องของเรา")
    assert _is_hallucination("Thank you for watching.")
    assert _is_hallucination("กินกันกันกันกันกันกันกันกันกัน")
    assert _is_hallucination("รอมันยังรอมันยังรอมันยังรอมันยัง")
    assert not _is_hallucination("ลมอ่อนพัดโชยมา น้ำตาก็ไหลริน")
    assert not _is_hallucination("oh baby only you")


def test_fuse_repairs_missed_lines_and_fills_gaps():
    downloaded = [
        {
            "start_ms": 40920,
            "end_ms": 43600,
            "text": "ลมอ่อนพัดโชยมา",
            "timing": "ctc",
            "sweep": [[40920, 0.0], [43000, 1.0]],
        },
        # Missed by CTC, drifted 3 seconds late in file
        {
            "start_ms": 47000,
            "end_ms": 50000,
            "text": "เหลือเพียงกลิ่นหัวใจ",
        },
        # Next CTC line at 62s — leaves a huge gap at 53.6-59.8s where LRCLIB omitted a line
        {
            "start_ms": 62000,
            "end_ms": 65000,
            "text": "เคยแอบแนบเคียงกาย",
            "timing": "ctc",
            "sweep": [[62000, 0.0], [64500, 1.0]],
        },
    ]
    whisper_segs = [
        {"start_ms": 40800, "end_ms": 43500, "text": "ล้มอ่อนพัฒโชยมา"},
        {"start_ms": 45900, "end_ms": 48500, "text": "เหลือเพียงกลิ่นหัวใจ"},
        # Missing line not in LRCLIB at all
        {"start_ms": 53700, "end_ms": 59800, "text": "ตรึงติดชิดดวงใจ ยังหอมรัญจวนชวนให้ฝัน"},
        # Repeated chorus at end of song not in LRCLIB
        {"start_ms": 90000, "end_ms": 93500, "text": "ล้มอ่อนพัฒโชยมา"},
    ]

    res = fuse_lyrics_with_whisper(downloaded, whisper_segs)
    assert res is not None
    fused, info = res

    assert info["fused"] == 1
    assert info["asr_filled"] == 1
    assert info["repeats_filled"] == 1

    # CTC line kept intact
    assert fused[0]["text"] == "ลมอ่อนพัดโชยมา"
    assert fused[0]["start_ms"] == 40920
    assert fused[0]["timing"] == "ctc"

    # Missed line repaired to Whisper time with clean downloaded text
    assert fused[1]["text"] == "เหลือเพียงกลิ่นหัวใจ"
    assert fused[1]["start_ms"] == 45900
    assert fused[1]["timing"] == "whisper_fused"

    # Missing verse filled from Whisper so screen is not blank
    assert fused[2]["timing"] == "whisper_asr"
    assert "ตรึงติดชิดดวงใจ" in fused[2]["text"]
    assert fused[2]["start_ms"] == 53700

    # Omitted repeated chorus filled using clean downloaded text!
    assert fused[-1]["timing"] == "whisper_repeat"
    assert fused[-1]["text"] == "ลมอ่อนพัดโชยมา"
    assert fused[-1]["start_ms"] == 90000

    # Strictly non-overlapping
    for a, b in zip(fused, fused[1:]):
        assert a["end_ms"] <= b["start_ms"]


def test_whisper_only_lines():
    segs = [
        {"start_ms": 1000, "end_ms": 3500, "text": "ท่อนแรกของเพลง"},
        {"start_ms": 3200, "end_ms": 6000, "text": "ท่อนสองของเพลง"},
        {"start_ms": 6100, "end_ms": 6200, "text": "สั้นเกิน"},
    ]
    lines = whisper_only_lines(segs)
    assert len(lines) == 2
    assert lines[0]["end_ms"] == 3200
    assert lines[1]["start_ms"] == 3200


def test_parse_plain_lyrics_strips_headers_and_supports_lrc():
    from app.lyrics_service import parse_plain_lyrics

    plain = """
    [Verse 1]
    ลมอ่อนพัดโชยมา
    น้ำตาก็ไหลริน

    Chorus:
    เหลือเพียงกลิ่นหัวใจ
    """
    lines = parse_plain_lyrics(plain, total_duration_ms=120_000)
    assert [ln["text"] for ln in lines] == [
        "ลมอ่อนพัดโชยมา",
        "น้ำตาก็ไหลริน",
        "เหลือเพียงกลิ่นหัวใจ",
    ]
    assert lines[0]["start_ms"] < lines[1]["start_ms"] < lines[2]["start_ms"]

    # If host pastes LRC format, parse_plain_lyrics preserves exact timestamps
    lrc = "[00:10.00]บรรทัดหนึ่ง\n[00:15.50]บรรทัดสอง\n[00:20.00]บรรทัดสาม\n"
    lrc_lines = parse_plain_lyrics(lrc, total_duration_ms=120_000)
    assert lrc_lines[0]["start_ms"] == 10_000
    assert lrc_lines[1]["start_ms"] == 15_500


def test_netinfo_skips_vpn_interface(monkeypatch):
    from app import netinfo

    fake_ifconfig = (
        "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384\n"
        "\tinet 127.0.0.1 netmask 0xff000000\n"
        "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500\n"
        "\tinet 192.168.1.217 netmask 0xffffff00 broadcast 192.168.1.255\n"
        "utun8: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1340\n"
        "\tinet 10.212.134.151 --> 10.212.134.151 netmask 0xffffffff\n"
    )
    monkeypatch.setattr(netinfo.subprocess, "check_output", lambda *a, **kw: fake_ifconfig)
    assert netinfo._ip_is_on_vpn("10.212.134.151") is True
    assert netinfo._ip_is_on_vpn("192.168.1.217") is False
    assert netinfo._lan_ip_from_ifconfig() == "192.168.1.217"


def test_short_concert_shouts_do_not_match_long_lyrics():
    assert _phonetic_sim("ทุกชุด!", "แต่เจอกับเธอมันจังงัง เกิดอยากเอาใจเธอที่สุด") < 0.3
    assert _phonetic_sim("โยกได้โยก แดนได้โยก", "ยิ้มยังไงจะเท่ มันจะเท่ควรจะเท่ไหมเนี่ย") < 0.3
    downloaded = [
        {"start_ms": 36680, "end_ms": 38640, "text": "แต่ก่อนไม่เคยเอาใจใคร", "timing": "ctc"},
        {"start_ms": 44660, "end_ms": 48640, "text": "แต่เจอกับเธอมันจังงัง เกิดอยากเอาใจเธอที่สุด"},
    ]
    whisper_segs = [
        {"start_ms": 3000, "end_ms": 4800, "text": "ทุกชุด!"},
        {"start_ms": 6000, "end_ms": 8000, "text": "โยกได้โยก แดนได้โยก"},
        {"start_ms": 201000, "end_ms": 203000, "text": "เกิด"},
        {"start_ms": 203000, "end_ms": 205000, "text": "เกิด"},
    ]
    assert fuse_lyrics_with_whisper(downloaded, whisper_segs) is None


def test_duet_detect_splits_male_and_female_sine_waves():
    import numpy as np
    from app.duet_detect_service import detect_duet_singers, has_duet_hint

    assert has_duet_hint("Bodyslam - คิดฮอด feat.ศิริพร อำไพพงษ์")
    assert has_duet_hint("Song A x Artist B")
    assert has_duet_hint("มาทำไม - เบิร์ด ธงไชย, จินตหรา พูนลาภ 【OFFICIAL MV】")
    assert not has_duet_hint("ซ่อนกลิ่น - PALMY")

    sr = 16000
    t = np.arange(sr * 12, dtype=np.float32) / sr
    # 6 lines of 140 Hz (male), then 6 lines of 320 Hz (female)
    mono = np.where(t < 6.0, np.sin(2 * np.pi * 140.0 * t), np.sin(2 * np.pi * 320.0 * t)).astype(np.float32)
    lines = [{"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": f"line {i}"} for i in range(12)]
    res = detect_duet_singers(lines, mono, sr, duet_hint=True)
    assert res is not None
    tagged, info = res
    assert [ln["singer"] for ln in tagged[:6]] == ["m"] * 6
    assert [ln["singer"] for ln in tagged[6:]] == ["f"] * 6
    assert info["m"] == 6 and info["f"] == 6

    # Solo song (constant 160 Hz) must NOT be tagged
    solo = np.sin(2 * np.pi * 160.0 * t).astype(np.float32)
    assert detect_duet_singers(lines, solo, sr, duet_hint=False) is None
