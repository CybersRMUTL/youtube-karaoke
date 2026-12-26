"""Hybrid vocal transcription & lyrics fusion using Whisper (MLX on Apple Silicon).

Transcribes ONLY voiced regions of the separated AI vocal stem (using the 20 ms vocal
loudness map to skip instrumental intros/solos and prevent hallucinations), then fuses
the result with downloaded lyrics (LRCLIB / YouTube / description):

1. Lines missed by CTC alignment (or in unaligned songs) are anchored to Whisper's exact
   video timestamps using phonetic-tolerant Thai/English matching, keeping the clean
   spelling from the downloaded lyrics.
2. Singing sections missing from the downloaded lyrics (omitted repeated choruses, MV
   extra verses, rap sections) are filled: first by matching against known chorus lines
   (clean text), otherwise using the Whisper transcript directly so the screen never goes
   blank while the singer is singing.
3. Songs with no external lyrics at all can fall back to the Whisper transcript.
"""

from __future__ import annotations

import difflib
import importlib.util
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from app.youtube_service import CACHE_DIR, validate_video_id

MODEL_NAME = os.environ.get("KARAOKE_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo")
WHISPER_SR = 16000
_MAX_WIN_S = 26.0
_WIN_PAD_S = 0.4
_MERGE_GAP_S = 2.0

_transcribe_lock = threading.Lock()

# Known Whisper boilerplate hallucinations on music / quiet Thai & English audio.
_HALLUCINATION_RE = re.compile(
    r"^(?:"
    r"ขอบคุณ(?:ครับ|ค่ะ|มาก|ที่รับชม|ทุกท่าน)?|"
    r"โปรดติดตาม.*|กดติดตาม.*|อย่าลืมกด.*|ซับไทยโดย.*|บรรยายไทย.*|"
    r"thank\s+you(?:\s+for\s+watching)?\.?|thanks\s+for\s+watching\.?|"
    r"please\s+subscribe.*|subscribe.*|subtitles?\s+by.*|"
    r"music|ดนตรี|เพลง|ปรบมือ|applause"
    r")[\s.!?…]*$",
    re.IGNORECASE,
)

# Phonetic folding for Thai singing: Whisper often swaps aspirated/unaspirated pairs,
# tone marks, and r/l on sung vocals. Folding makes lyrics matching much more robust.
_THAI_TONES_RE = re.compile(r"[่้๊๋์็]")
_PUNCT_SPACE_RE = re.compile(r"[\s\-_.,!?'\"()\[\]【】…♪♫🎵🎶:;/\\]+")
_THAI_FOLD = str.maketrans(
    {
        "ข": "ก", "ฃ": "ก", "ค": "ก", "ฅ": "ก", "ฆ": "ก",
        "ฉ": "จ", "ช": "จ", "ฌ": "จ",
        "ฎ": "ด", "ฏ": "ต", "ฐ": "ต", "ฑ": "ต", "ฒ": "ต", "ถ": "ต", "ท": "ต", "ธ": "ต",
        "ณ": "น", "ญ": "ย",
        "ผ": "ป", "พ": "ป", "ภ": "ป", "ฝ": "ฟ",
        "ศ": "ส", "ษ": "ส", "ซ": "ส",
        "ล": "ร", "ฬ": "ร",
        "ฮ": "ห",
        "ใ": "ไ",
    }
)


def is_available() -> bool:
    """True when mlx-whisper is installed and not disabled via KARAOKE_WHISPER_ALIGN=0."""
    if os.environ.get("KARAOKE_WHISPER_ALIGN", "1") == "0":
        return False
    return importlib.util.find_spec("mlx_whisper") is not None


def get_transcript_path(video_id: str) -> Path:
    validate_video_id(video_id)
    return CACHE_DIR / f"{video_id}.whisper.json"


def remove_transcript_cache(video_id: str) -> None:
    try:
        get_transcript_path(video_id).unlink(missing_ok=True)
    except ValueError:
        pass


def load_transcript(video_id: str) -> list[dict[str, Any]] | None:
    """Load cached Whisper vocal segments [{start_ms, end_ms, text}, ...] or None."""
    try:
        path = get_transcript_path(video_id)
    except ValueError:
        return None
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        segs = data.get("segments") if isinstance(data, dict) else None
        if isinstance(segs, list):
            return segs
    except (OSError, ValueError):
        pass
    return None


def _is_hallucination(text: str) -> bool:
    t = text.strip()
    if len(t) < 2:
        return True
    if _HALLUCINATION_RE.match(t):
        return True
    # Detect degenerate repetition loops anywhere in the text, e.g. "กินกันกันกันกัน"
    compact = _PUNCT_SPACE_RE.sub("", t)
    if len(compact) >= 12 and re.search(r"(.{2,10})\1{3,}", compact):
        return True
    return False


def _voiced_windows(video_id: str, audio_len_s: float) -> list[tuple[float, float]]:
    """Group voiced regions from the 20 ms vocal loudness map into <=26 s windows."""
    import numpy as np
    from app.ai_vocal_service import load_fine_vocal_db
    from app.lyrics_service import _voiced_segments

    data = load_fine_vocal_db(video_id)
    if not data or not data.get("db"):
        return [(0.0, audio_len_s)]
    db = np.asarray(data["db"], dtype=np.float64)
    fms = int(data.get("frame_ms") or 20)
    segs = _voiced_segments(db, fms)
    if not segs:
        return [(0.0, audio_len_s)]

    merged: list[tuple[float, float]] = []
    cur_a = max(0.0, segs[0][0] * fms / 1000.0 - _WIN_PAD_S)
    cur_b = min(audio_len_s, segs[0][1] * fms / 1000.0 + _WIN_PAD_S)
    for a_f, b_f in segs[1:]:
        a = max(0.0, a_f * fms / 1000.0 - _WIN_PAD_S)
        b = min(audio_len_s, b_f * fms / 1000.0 + _WIN_PAD_S)
        if a - cur_b <= _MERGE_GAP_S and (b - cur_a) <= _MAX_WIN_S:
            cur_b = max(cur_b, b)
        else:
            merged.append((cur_a, cur_b))
            cur_a, cur_b = a, b
    merged.append((cur_a, cur_b))

    out: list[tuple[float, float]] = []
    for a, b in merged:
        while b - a > _MAX_WIN_S:
            out.append((a, a + _MAX_WIN_S))
            a += _MAX_WIN_S - 0.5
        if b - a >= 0.35:
            out.append((a, b))
    return out


def transcribe_vocals(video_id: str, lang: str | None = None) -> bool:
    """Transcribe voiced segments of a separated song with mlx-whisper and cache to disk.

    Blocking (run in asyncio.to_thread). Returns True when the transcript is saved.
    """
    if not is_available():
        return False
    path = get_transcript_path(video_id)
    if path.exists():
        return True

    import numpy as np
    from scipy.signal import resample_poly
    from app.ai_vocal_service import SAMPLE_RATE, load_vocal_prefix
    from app import lyric_align_service as la

    mono, complete = load_vocal_prefix(video_id)
    if not complete or mono is None or len(mono) == 0:
        return False

    # Let Whisper auto-detect language per window unless explicitly forced, so English
    # songs on Thai channels (e.g. "SHA-LA-LA-LA : Pookie") are transcribed as English
    # rather than hallucinated as Thai.
    whisper_lang = lang  # None = auto-detect
    audio_16k = resample_poly(mono, WHISPER_SR // 100, SAMPLE_RATE // 100).astype(np.float32)
    dur_s = len(audio_16k) / float(WHISPER_SR)
    windows = _voiced_windows(video_id, dur_s)

    with _transcribe_lock:
        if path.exists():
            return True
        started = time.monotonic()
        import mlx_whisper

        # Thai UTF-8 uses 3 bytes per char (all sharing 0xE0 0xB8/0xB9), so zlib compresses
        # normal Thai lyrics to ratio ~2.3-3.1. Use 3.8 so Thai singing isn't dropped,
        # and rely on _is_hallucination() to catch repetition loops in any language.
        detected_langs: list[str] = []
        segments: list[dict[str, Any]] = []
        for a, b in windows:
            clip = audio_16k[int(a * WHISPER_SR) : int(b * WHISPER_SR)]
            if len(clip) < WHISPER_SR // 4:
                continue
            res = mlx_whisper.transcribe(
                clip,
                path_or_hf_repo=MODEL_NAME,
                language=whisper_lang,
                temperature=(0.0, 0.2),
                word_timestamps=False,
                condition_on_previous_text=False,
                no_speech_threshold=0.92,
                compression_ratio_threshold=3.8,
            )
            win_lang = str(res.get("language") or whisper_lang or "th")
            detected_langs.append(win_lang)
            seg_cr_limit = 3.8 if win_lang == "th" else 2.6
            for s in res.get("segments") or []:
                txt = re.sub(r"\s+", " ", (s.get("text") or "")).strip()
                if not txt or _is_hallucination(txt):
                    continue
                if float(s.get("compression_ratio") or 0.0) >= seg_cr_limit:
                    continue
                s0 = int(round((a + float(s.get("start") or 0.0)) * 1000))
                s1 = int(round((a + float(s.get("end") or 0.0)) * 1000))
                s0 = max(0, s0)
                s1 = min(int(dur_s * 1000), max(s0 + 200, s1))
                # Drop overlapping duplicate across split window boundary
                if segments and s0 < segments[-1]["end_ms"] - 200:
                    if _phonetic_sim(txt, segments[-1]["text"]) >= 0.6:
                        continue
                    s0 = segments[-1]["end_ms"]
                    if s1 <= s0 + 200:
                        continue
                segments.append({"start_ms": s0, "end_ms": s1, "text": txt})

        main_lang = (
            max(set(detected_langs), key=detected_langs.count)
            if detected_langs
            else (lang or "auto")
        )
        payload = {
            "model": MODEL_NAME,
            "lang": main_lang,
            "segments": segments,
        }
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp.json")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        print(
            f"[Whisper Align] {video_id} ({main_lang}): {len(segments)} segments in "
            f"{time.monotonic() - started:.1f}s ({len(windows)} voiced windows)",
            flush=True,
        )
        return True


def _phonetic_norm(text: str) -> str:
    """Normalize Thai + Latin text for phonetic singing comparison.
    Strips parenthetical backing vocals when main text exists, but keeps the inner text
    if the entire line is wrapped in parentheses (e.g. '(ฮัลโหล แม่ให้วาง...)')."""
    raw = text or ""
    stripped = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", raw)
    s = stripped if _PUNCT_SPACE_RE.sub("", stripped) else raw
    s = _THAI_TONES_RE.sub("", s)
    s = s.translate(_THAI_FOLD)
    s = _PUNCT_SPACE_RE.sub("", s).lower()
    return s


def _phonetic_sim(a: str, b: str) -> float:
    """Similarity in [0, 1] between two lyric phrases (tolerant of singing typos)."""
    na, nb = _phonetic_norm(a), _phonetic_norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    sm = difflib.SequenceMatcher(None, na, nb)
    ratio = sm.ratio()
    # Partial containment bonus ONLY when a real phrase (>=8 chars) is contained inside a
    # moderately longer merged segment (<=2.5x length) via contiguous blocks (>=3 chars).
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    if len(shorter) >= 8 and 1.35 * len(shorter) < len(longer) <= 2.5 * len(shorter):
        blocks = sm.get_matching_blocks()
        matched = sum(bl.size for bl in blocks if bl.size >= 3)
        contain = matched / len(shorter)
        return max(ratio, contain * 0.85)
    return ratio


def _overlap_ratio(a0: int, a1: int, b0: int, b1: int) -> float:
    dur = max(1, a1 - a0)
    ov = max(0, min(a1, b1) - max(a0, b0))
    return ov / dur


def fuse_lyrics_with_whisper(
    lines: list[dict[str, Any]],
    whisper_segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Fuse downloaded lyrics with Whisper vocal transcription.

    - Keeps CTC-aligned lines as-is (they already have per-character timing).
    - Re-times non-CTC lines by matching them to Whisper segments (keeping clean text).
    - Fills uncovered singing segments where no lyric line exists: first by matching
      against repeated choruses in `lines`, otherwise by inserting the Whisper text.
    """
    if not lines or not whisper_segments:
        return None

    out = [dict(ln) for ln in lines]
    has_ctc = any(ln.get("timing") == "ctc" for ln in out)
    fused_count = 0

    # Pass 1: Repair non-CTC lines using Whisper segments.
    # Group consecutive non-CTC lines that map to the same Whisper segment so we can
    # slice the segment proportionally when Whisper merged 2 short lines into 1.
    first_ctc_idx = next((i for i, ln in enumerate(out) if ln.get("timing") == "ctc"), len(out))
    seg_claims: dict[int, list[int]] = {}
    for i, ln in enumerate(out):
        if ln.get("timing") == "ctc":
            continue
        txt = ln.get("text") or ""
        if len(_phonetic_norm(txt)) < 3:
            continue
        exp_mid = (int(ln["start_ms"]) + int(ln["end_ms"])) // 2
        max_dist = 45000 if (not has_ctc or i < first_ctc_idx) else 12000
        best_j, best_score = -1, 0.0
        for j, seg in enumerate(whisper_segments):
            seg_mid = (int(seg["start_ms"]) + int(seg["end_ms"])) // 2
            dist = abs(seg_mid - exp_mid)
            if dist > max_dist:
                continue
            sim = _phonetic_sim(txt, seg["text"])
            thr = 0.36 if dist <= 5000 else (0.55 if dist > 12000 else 0.44)
            if sim < thr:
                continue
            # Prefer closer segment when similarity is similar
            score = sim - (dist / 100000.0)
            if score > best_score:
                best_score = score
                best_j = j
        if best_j >= 0:
            seg_claims.setdefault(best_j, []).append(i)

    for seg_idx, line_idxs in seg_claims.items():
        seg = whisper_segments[seg_idx]
        s0, s1 = int(seg["start_ms"]), int(seg["end_ms"])
        # Ignore implausibly long Whisper segments (e.g. stretched across a solo)
        if s1 - s0 > 14000 * len(line_idxs):
            continue
        line_idxs.sort()
        # Respect neighbouring CTC anchors so a fused line never jumps out of order
        first_i, last_i = line_idxs[0], line_idxs[-1]
        lo_bound = 0
        for p in range(first_i - 1, -1, -1):
            if out[p].get("timing") == "ctc":
                lo_bound = int(out[p]["end_ms"])
                break
        hi_bound = 10**9
        for n in range(last_i + 1, len(out)):
            if out[n].get("timing") == "ctc":
                hi_bound = int(out[n]["start_ms"])
                break
        s0 = max(s0, lo_bound)
        s1 = min(s1, hi_bound)
        if s1 - s0 < 350 * len(line_idxs):
            continue
        if len(line_idxs) == 1:
            idx = line_idxs[0]
            out[idx] = {
                **out[idx],
                "start_ms": s0,
                "end_ms": s1,
                "timing": "whisper_fused",
                "words": [],
            }
            out[idx].pop("sweep", None)
            fused_count += 1
        else:
            # Slice the Whisper segment proportionally by text length
            weights = [max(1, len(_phonetic_norm(out[k].get("text") or ""))) for k in line_idxs]
            total_w = sum(weights)
            pos = s0
            for k, w in zip(line_idxs, weights):
                span = int(round((s1 - s0) * w / total_w))
                end = s1 if k == line_idxs[-1] else max(pos + 250, pos + span)
                out[k] = {
                    **out[k],
                    "start_ms": pos,
                    "end_ms": end,
                    "timing": "whisper_fused",
                    "words": [],
                }
                out[k].pop("sweep", None)
                pos = end
                fused_count += 1

    # Pass 2: Fill uncovered singing gaps (missing choruses, extra MV verses, rap).
    # Build lookup of unique downloaded lines (and consecutive pairs) for repeat matching.
    unique_texts: list[str] = []
    seen_norm: set[str] = set()
    for ln in lines:
        t = (ln.get("text") or "").strip()
        n = _phonetic_norm(t)
        if len(n) >= 4 and n not in seen_norm:
            seen_norm.add(n)
            unique_texts.append(t)

    # Drop cross-segment consecutive duplicate loops (e.g. "เกิด", "เกิด", "เกิด" in a row)
    dedup_segs: list[dict[str, Any]] = []
    for seg in whisper_segments:
        norm_t = _phonetic_norm(seg.get("text") or "")
        if not norm_t:
            continue
        if dedup_segs and _phonetic_norm(dedup_segs[-1].get("text") or "") == norm_t:
            continue
        dedup_segs.append(seg)
    whisper_segments = dedup_segs

    repeats_filled = 0
    asr_filled = 0
    additions: list[dict[str, Any]] = []
    first_song_ms = min(int(ln["start_ms"]) for ln in out) if out else 0

    for seg in whisper_segments:
        ws, we = int(seg["start_ms"]), int(seg["end_ms"])
        wtxt = (seg.get("text") or "").strip()
        wnorm = _phonetic_norm(wtxt)
        if we - ws < 1000 or we - ws > 12000 or len(wnorm) < 8:
            continue
        # Don't turn pre-song concert banter/MC chatter into lyrics
        if first_song_ms > 15000 and we < first_song_ms - 5000:
            continue
        # Check how much of this sung segment is already covered by any existing line
        covered = sum(
            max(0, min(we, int(ln["end_ms"])) - max(ws, int(ln["start_ms"])))
            for ln in out
        )
        if covered / max(1, we - ws) >= 0.35:
            continue
        # Require a meaningful uncovered singing window (>= 1200 ms)
        if (we - ws) - covered < 1200:
            continue

        # Try matching against known downloaded lines (e.g. an omitted repeated chorus)
        best_txt, best_sim = None, 0.0
        for cand in unique_texts:
            sim = _phonetic_sim(wtxt, cand)
            if sim > best_sim:
                best_sim = sim
                best_txt = cand
        # Also check pairs of consecutive downloaded lines
        for idx in range(len(lines) - 1):
            pair_txt = f"{(lines[idx].get('text') or '').strip()} {(lines[idx + 1].get('text') or '').strip()}".strip()
            sim = _phonetic_sim(wtxt, pair_txt)
            if sim > best_sim:
                best_sim = sim
                best_txt = pair_txt

        if best_txt and best_sim >= 0.58:
            additions.append(
                {
                    "start_ms": ws,
                    "end_ms": we,
                    "text": best_txt,
                    "words": [],
                    "timing": "whisper_repeat",
                }
            )
            repeats_filled += 1
        elif len(wnorm) >= 10:
            additions.append(
                {
                    "start_ms": ws,
                    "end_ms": we,
                    "text": wtxt,
                    "words": [],
                    "timing": "whisper_asr",
                }
            )
            asr_filled += 1

    if fused_count == 0 and not additions:
        return None

    out.extend(additions)
    out.sort(key=lambda ln: (int(ln["start_ms"]), int(ln["end_ms"])))

    # Enforce strict non-overlap and keep sweep curves valid
    cleaned: list[dict[str, Any]] = []
    for ln in out:
        if cleaned:
            prev = cleaned[-1]
            if int(prev["end_ms"]) > int(ln["start_ms"]):
                prev["end_ms"] = int(ln["start_ms"])
                if prev.get("sweep") and prev["sweep"][-1][0] > prev["end_ms"]:
                    sw = [kn for kn in prev["sweep"] if kn[0] < prev["end_ms"]]
                    if sw:
                        sw.append([prev["end_ms"], 1.0])
                        prev["sweep"] = sw
        if int(ln["end_ms"]) - int(ln["start_ms"]) >= 250:
            cleaned.append(ln)

    info = {
        "fused": fused_count,
        "repeats_filled": repeats_filled,
        "asr_filled": asr_filled,
        "total": len(cleaned),
    }
    return cleaned, info


def whisper_only_lines(whisper_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert Whisper segments directly into karaoke lines (fallback when no lyrics exist)."""
    lines: list[dict[str, Any]] = []
    for seg in whisper_segments:
        txt = (seg.get("text") or "").strip()
        s0, s1 = int(seg.get("start_ms") or 0), int(seg.get("end_ms") or 0)
        if not txt or s1 - s0 < 300:
            continue
        lines.append(
            {
                "start_ms": s0,
                "end_ms": s1,
                "text": txt,
                "words": [],
                "timing": "whisper_asr",
            }
        )
    lines.sort(key=lambda ln: ln["start_ms"])
    for i in range(len(lines) - 1):
        if lines[i]["end_ms"] > lines[i + 1]["start_ms"]:
            lines[i]["end_ms"] = lines[i + 1]["start_ms"]
    return [ln for ln in lines if ln["end_ms"] - ln["start_ms"] >= 250]
