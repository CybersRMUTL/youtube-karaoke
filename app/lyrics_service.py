"""Synced LRC lyrics lookup (LRCLIB), parsing, and auto-offset alignment."""

from __future__ import annotations

import difflib
import re
from typing import Any

import httpx

_NOISE_PATTERNS = (
    r"\[.*?\]",
    r"\(.*?(official|mv|music video|lyric|lyrics|audio|karaoke|คาราโอเกะ|ver\.|version|live|hd|4k|cover|คัฟเวอร์).*?\)",
    r"【.*?】",
    r"\b(official\s*(music\s*)?(video|mv|audio|lyric\s*video)|lyric\s*video|lyrics|karaoke|คาราโอเกะ|4k|hd)\b",
    r"\b((exclusive|special|official)\s+)?(dance\s+)?(performance|dance|stage)\s+(video|ver(sion|\.)?|practice|film)\b",
    r"\b(visuali[sz]er|m/v)(?!\w)",
    # Covers: "cover by Jane" names the cover singer, not the song; then the word itself.
    r"\bcover(ed)?\s+(by|โดย)\s*[^|\-–—()\[\]]*",
    r"\b(cover(\s+(version|song))?|คัฟเวอร์)(?!\w)",
)
# Quotes around a song name ("LISA - 'MONEY'"), not apostrophes inside words (Don't).
_QUOTES_RE = re.compile(r"[\"“”‘’「」『』]|(?<!\w)'|'(?!\w)")

_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_WORD_TIME_RE = re.compile(r"<(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?>")
_SKIP_VOCAL_RE = re.compile(r"^[\s\[(\♪♫🎵🎶\-\.]+(?:music|เพลง|ดนตรี|applause)?[\s\])\♪♫🎵🎶\-\.]*$", re.I)


def clean_song_title(raw_title: str) -> str:
    """Strip YouTube noise tags from a video title to improve LRC search matching."""
    cleaned = raw_title
    for pat in _NOISE_PATTERNS:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    cleaned = _QUOTES_RE.sub(" ", cleaned)
    # "Song - Artist | GMM Grammy": the part before "|" is the song, the rest the channel.
    # When nothing is left before it ("Cover | Song - Artist"), the song comes after.
    pieces = [p for p in cleaned.split("|") if re.search(r"\w", p)]
    cleaned = pieces[0] if pieces else cleaned
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|:")
    return cleaned or raw_title.strip()


def _ts_to_ms(minutes: str, seconds: str, frac: str | None) -> int:
    m = int(minutes)
    s = int(seconds)
    ms = 0
    if frac:
        if len(frac) == 1:
            ms = int(frac) * 100
        elif len(frac) == 2:
            ms = int(frac) * 10
        else:
            ms = int(frac[:3])
    return (m * 60 + s) * 1000 + ms


# Who sings a line in a duet, as lyric sheets mark it: "(ช)", "(ญ)", "(พร้อม)", "ชาย: ...",
# "หญิง: ...", "[M]", "F:", "(Both)" ... The mark holds for the following lines until the
# next one; a mark alone on a line only switches the singer.
_SINGER_WORDS = {
    "m": ("ช", "ชาย", "ผช", "ผู้ชาย", "m", "male", "man", "boy"),
    "f": ("ญ", "หญิง", "ผญ", "ผู้หญิง", "f", "female", "woman", "girl"),
    "both": (
        "พร้อม", "ร้องพร้อม", "พร้อมกัน", "ร่วม", "ทั้งคู่", "คู่", "ช+ญ", "ญ+ช", "ช/ญ", "ญ/ช",
        "ช,ญ", "ชญ", "all", "both", "duet", "m+f", "f+m", "m/f", "together",
    ),
}
_SINGER_OF = {w: k for k, words in _SINGER_WORDS.items() for w in words}
_SINGER_MARK_RE = re.compile(
    r"^\s*(?:[(\[（【]\s*(?P<a>[^)\]）】]{1,14}?)\s*[)\]）】]|(?P<b>[^\s:：()]{1,8})\s*[:：])\s*"
)


def split_singer_mark(text: str) -> tuple[str | None, str]:
    """("m" | "f" | "both" | None, text without the mark)."""
    m = _SINGER_MARK_RE.match(text or "")
    if not m:
        return None, text
    token = re.sub(r"\s+", "", (m.group("a") or m.group("b") or "")).lower()
    singer = _SINGER_OF.get(token)
    if singer is None:
        return None, text
    return singer, text[m.end():].strip()


def apply_singer_marks(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip duet marks from line texts and tag each line with "singer". Lines of a song
    without marks are returned as they are."""
    if not any(split_singer_mark(ln.get("text") or "")[0] for ln in lines):
        return lines
    out: list[dict[str, Any]] = []
    current: str | None = None
    for ln in lines:
        singer, rest = split_singer_mark(ln.get("text") or "")
        if singer:
            current = singer
            if not rest:
                continue  # a mark on its own line
        new = {**ln, "text": rest}
        if current:
            new["singer"] = current
        out.append(new)
    return out


_PLAIN_HEADER_RE = re.compile(
    r"^\s*(?:\[[^\]]{1,30}\]|[-=_*•·~]{3,}|(?:verse|chorus|pre-?chorus|bridge|intro|outro|hook|rap)\s*\d*\s*:?)\s*$",
    re.IGNORECASE,
)


def parse_plain_lyrics(text: str, total_duration_ms: int | None = None) -> list[dict[str, Any]]:
    """Parse plain (untimed) lyrics into evenly spaced lines for CTC/Whisper alignment.
    If the text actually contains LRC timestamps ([mm:ss]), parses it as LRC instead."""
    if not text or not text.strip():
        return []
    if len(_LRC_TIME_RE.findall(text)) >= 3:
        return parse_lrc(text, total_duration_ms)

    raw_lines: list[str] = []
    for raw in text.splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if not line or _PLAIN_HEADER_RE.match(line) or _SKIP_VOCAL_RE.match(line):
            continue
        raw_lines.append(line)
    if not raw_lines:
        return []

    dur_ms = int(total_duration_ms) if total_duration_ms and total_duration_ms > 5000 else 210_000
    step = dur_ms / (len(raw_lines) + 1)
    entries = [
        {
            "start_ms": int(step * (i + 0.5)),
            "end_ms": int(step * (i + 1.5)),
            "text": txt,
            "words": [],
        }
        for i, txt in enumerate(raw_lines)
    ]
    return apply_singer_marks(entries)


def parse_lrc(lrc_text: str, total_duration_ms: int | None = None) -> list[dict[str, Any]]:
    """Parse standard and enhanced LRC text into karaoke lines."""
    entries: list[dict[str, Any]] = []

    for raw_line in lrc_text.splitlines():
        matches = list(_LRC_TIME_RE.finditer(raw_line))
        if not matches:
            continue
        lyric_body = _LRC_TIME_RE.sub("", raw_line).strip()
        if not lyric_body:
            continue

        # Check for enhanced LRC word timestamps <mm:ss.xx>
        word_matches = list(_WORD_TIME_RE.finditer(lyric_body))
        plain_text = _WORD_TIME_RE.sub("", lyric_body)
        plain_text = re.sub(r"\s+", " ", plain_text).strip()
        if not plain_text:
            continue

        for m in matches:
            start_ms = _ts_to_ms(m.group(1), m.group(2), m.group(3))
            words: list[dict[str, Any]] = []
            if word_matches:
                # Extract word segments with inline timestamps
                parts = _WORD_TIME_RE.split(lyric_body)
                # parts layout: [prefix, min, sec, frac, text, min, sec, frac, text, ...]
                i = 1
                while i + 3 < len(parts):
                    w_start = _ts_to_ms(parts[i], parts[i + 1], parts[i + 2])
                    w_text = parts[i + 3]
                    if w_text.strip():
                        words.append({"start_ms": w_start, "end_ms": w_start + 350, "text": w_text})
                    i += 4
                for idx in range(len(words) - 1):
                    words[idx]["end_ms"] = max(words[idx]["start_ms"] + 80, words[idx + 1]["start_ms"])

            entries.append(
                {
                    "start_ms": start_ms,
                    "end_ms": start_ms + 4000,
                    "text": plain_text,
                    "words": words,
                }
            )

    entries.sort(key=lambda x: x["start_ms"])

    for i in range(len(entries)):
        text_len = len(entries[i]["text"].replace(" ", ""))
        # Estimate realistic singing duration (~160ms per char, 2.5s..6s)
        est_sing_ms = max(2500, min(6000, text_len * 160))
        if i + 1 < len(entries):
            nxt = entries[i + 1]["start_ms"]
            gap = nxt - entries[i]["start_ms"]
            # If there is a long instrumental gap before the next line, don't stretch the color sweep
            if gap > 6000:
                entries[i]["end_ms"] = entries[i]["start_ms"] + min(gap - 200, est_sing_ms)
            else:
                entries[i]["end_ms"] = max(entries[i]["start_ms"] + 300, nxt)
        else:
            fallback_end = entries[i]["start_ms"] + est_sing_ms
            if total_duration_ms and total_duration_ms > entries[i]["start_ms"]:
                fallback_end = min(total_duration_ms, fallback_end)
            entries[i]["end_ms"] = fallback_end

        if entries[i]["words"]:
            entries[i]["words"][-1]["end_ms"] = max(
                entries[i]["words"][-1]["start_ms"] + 120,
                entries[i]["end_ms"],
            )

    return apply_singer_marks(entries)


def _classify_duration_match(lrc_dur: int | None, target_dur: int | None) -> tuple[str, int | None]:
    if not lrc_dur or not target_dur or target_dur <= 0:
        return "unknown", None
    diff = abs(int(lrc_dur) - int(target_dur))
    if diff <= 3:
        return "exact", diff
    if diff <= 10:
        return "close", diff
    return "mismatch", diff


_CHANNEL_SUFFIX_RE = re.compile(
    r"\b(official|channel|music|vevo|topic|records|entertainment)\b", re.IGNORECASE
)


def _norm_compare(text: str) -> str:
    """Normalize text for title matching (lowercase, strip spaces/punctuation/leading track nums)."""
    s = re.sub(r"^\d{1,2}\s*[-.]?\s+", "", text.strip())
    return re.sub(r"[\s\-_.,!?'\"()\[\]【】]+", "", s).lower()


def _clean_artist_hint(text: str) -> str:
    s = _CHANNEL_SUFFIX_RE.sub("", text or "")
    return _norm_compare(s)


_CREDIT_SPLIT_RE = re.compile(
    r"\s*(?:,|&|/|\+|;|\bx\b|\bfeat\.?|\bft\.?|\bfeaturing\b|\bwith\b)\s*",
    re.IGNORECASE,
)


def _credited_artists(lrc_artist: str) -> list[str]:
    """"LISA feat. Rosalía" -> ["lisa", "rosalia"...]: each artist credited, normalised,
    plus the whole credit."""
    names = [_clean_artist_hint(p) or _norm_compare(p) for p in _CREDIT_SPLIT_RE.split(lrc_artist or "")]
    whole = _clean_artist_hint(lrc_artist) or _norm_compare(lrc_artist)
    return [n for n in dict.fromkeys([whole, *names]) if n]


def _leading_names(lrc_artist: str) -> set[str]:
    """The first word(s) of each credited name, normalised: "ปุ๊กกี้ ปริศนา พรายแสง" ->
    {"ปุ๊กกี้", "ปุ๊กกี้ปริศนา"}. A stage name is often the first word of the full name,
    but so is a common first name ("Lisa McHugh")."""
    out: set[str] = set()
    for piece in _CREDIT_SPLIT_RE.split(lrc_artist or ""):
        words = [w for w in re.split(r"[\s\-_.]+", _CHANNEL_SUFFIX_RE.sub("", piece)) if w]
        for k in range(1, len(words)):
            name = _norm_compare("".join(words[:k]))
            if len(name) >= 3:
                out.add(name)
    return out


# Artist scores: 0.75 and up name the same artist. FIRST_NAME_SCORE (the hint is only the
# first word of the credited name) is below that: it counts only with an exact title.
FIRST_NAME_SCORE = 0.7


def _artist_match_score(
    query_parts: list[str],
    target_artist: str,
    lrc_artist: str,
    lrc_track: str = "",
) -> float:
    """How surely the LRCLIB artist is the one this video names (1.0: same name).

    A name inside the hint counts ("LISA Official" names LISA), but a hint that is only
    part of a longer name does not: "LISA" is not "Lisa McHugh" or "Gina-Lisa", which a
    search for a short name brings up.
    """
    credited = _credited_artists(lrc_artist)
    if not credited:
        return 0.0

    norm_track = _norm_compare(lrc_track)
    hints: list[str] = []
    if target_artist:
        cleaned_target = _clean_artist_hint(target_artist)
        if cleaned_target:
            hints.append(cleaned_target)
    for part in query_parts:
        norm_part = _clean_artist_hint(part) or _norm_compare(part)
        if not norm_part:
            continue
        if norm_track and norm_part == norm_track:
            continue
        hints.append(norm_part)

    leading = _leading_names(lrc_artist)
    best = 0.0
    for hint in hints:
        if hint in leading:
            best = max(best, FIRST_NAME_SCORE)
        for name in credited:
            if hint == name:
                return 1.0
            if len(name) >= 3 and name in hint:
                best = max(best, 0.85)  # the hint names this artist, and more
            elif len(hint) >= 3 and hint in name and len(hint) >= 0.75 * len(name):
                best = max(best, 0.8)  # nearly the whole name ("Atom" / "Atom.")
            else:
                ratio = difflib.SequenceMatcher(None, hint, name).ratio()
                if ratio >= 0.8:
                    best = max(best, ratio)
    return best


_FEAT_RE = re.compile(
    r"[\(\[（【][^\)\]）】]*[\)\]）】]|\b(?:feat|ft|featuring)\b\.?.*$", re.IGNORECASE
)


def _track_title_only(track_name: str) -> str:
    """Track name without bracketed parts and "feat. ..." credits: those name other artists
    and must not make an artist in the query look like a title match."""
    core = _FEAT_RE.sub(" ", track_name).strip()
    return core or track_name


def _title_match_score(query_parts: list[str], track_name: str, artist_name: str = "") -> float:
    norm_track = _norm_compare(_track_title_only(track_name))
    norm_artist = _norm_compare(artist_name)
    if not norm_track:
        return 0.0
    best = 0.0
    for part in query_parts:
        norm_part = _norm_compare(part)
        if not norm_part:
            continue
        # Don't let an artist name part falsely score as a track title match
        if norm_artist and len(query_parts) > 1 and norm_part == norm_artist:
            continue
        if norm_part == norm_track:
            return 1.0
        if norm_part in norm_track or norm_track in norm_part:
            best = max(best, 0.85)
        else:
            ratio = difflib.SequenceMatcher(None, norm_part, norm_track).ratio()
            best = max(best, ratio)
    return best


async def _query_lrclib(q: str, client: httpx.AsyncClient) -> list[dict[str, Any]]:
    resp = await client.get("https://lrclib.net/api/search", params={"q": q})
    if resp.status_code != 200:
        return []
    data = resp.json()
    return data if isinstance(data, list) else []


def lyrics_are_thai(lyrics: str) -> bool:
    """Most of the letters are Thai script (English hooks in a Thai song are fine)."""
    text = re.sub(r"\[[^\]]*\]", "", lyrics or "")  # LRC time tags
    thai = sum(1 for ch in text if "฀" <= ch <= "๿")
    latin = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    return thai > 0 and thai >= 0.5 * latin


def text_in_script(text: str, script: str | None) -> bool:
    """Lyrics are written in `script`: "thai", "latin" (English and other Latin-alphabet
    lyrics) or None (anything)."""
    if script is None:
        return True
    if script == "thai":
        return lyrics_are_thai(text)
    text = re.sub(r"\[[^\]]*\]", "", text or "")
    latin = sum(1 for ch in text if ch.isalpha() and ord(ch) < 0x250)
    other = sum(1 for ch in text if ch.isalpha() and ord(ch) >= 0x250)
    return latin > 0 and latin >= 2 * other


async def search_lrclib(
    query: str,
    target_duration: int | None = None,
    target_artist: str = "",
    script: str | None = "auto",
    include_plain: bool = False,
) -> list[dict[str, Any]]:
    """Search LRCLIB for synced LRC lyrics (and optionally plainLyrics) and rank by match."""
    clean_q = clean_song_title(query)
    if not clean_q:
        return []

    # Separate stuck digits & letters (e.g. "18ฝน" -> "18 ฝน") for better LRCLIB search
    spaced_q = re.sub(r"(\d)([^\d\s])", r"\1 \2", clean_q)
    spaced_q = re.sub(r"([^\d\s])(\d)", r"\1 \2", spaced_q)

    parts = [p.strip() for p in re.split(r"\s[-–—]\s", spaced_q) if p.strip()]
    query_parts = [spaced_q, *parts]

    raw_by_id: dict[int, dict[str, Any]] = {}
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        queries_to_try = [spaced_q]
        if spaced_q != clean_q:
            queries_to_try.append(clean_q)
        if parts:
            queries_to_try.extend(parts)

        has_artist_hint = bool(target_artist.strip()) or len(parts) > 1
        for q_str in queries_to_try:
            items = await _query_lrclib(q_str, client)
            for item in items:
                has_text = bool(item.get("syncedLyrics")) or (include_plain and bool(item.get("plainLyrics")))
                if has_text and item.get("id") is not None:
                    raw_by_id[int(item["id"])] = item
            # Stop early only if we found a strong synced title match (and artist match when artist is known)
            if any(
                it.get("syncedLyrics")
                and _title_match_score(query_parts, it.get("trackName") or "", it.get("artistName") or "") >= 0.8
                and (
                    not has_artist_hint
                    or _artist_match_score(
                        query_parts,
                        target_artist,
                        it.get("artistName") or "",
                        it.get("trackName") or "",
                    )
                    >= 0.75
                )
                for it in raw_by_id.values()
            ):
                break

    candidates: list[dict[str, Any]] = []
    for item in raw_by_id.values():
        synced = item.get("syncedLyrics") or ""
        plain = item.get("plainLyrics") or ""
        if not synced and not (include_plain and plain):
            continue
        track_name = item.get("trackName") or ""
        artist_name = item.get("artistName") or ""
        title_score = _title_match_score(query_parts, track_name, artist_name)
        artist_score = _artist_match_score(query_parts, target_artist, artist_name, track_name)
        dur = int(item.get("duration") or 0)
        match_kind, dur_diff = _classify_duration_match(dur, target_duration)
        combined_score = round(title_score, 2) + (0.5 * round(artist_score, 2))
        candidates.append(
            {
                "id": int(item["id"]),
                "track_name": track_name,
                "artist_name": artist_name,
                "duration": dur,
                "duration_match": match_kind,
                "duration_diff": dur_diff,
                "title_score": title_score,
                "artist_score": artist_score,
                "combined_score": combined_score,
                "synced_lyrics": synced,
                "plain_lyrics": plain,
                "is_plain": not bool(synced),
            }
        )

    # Never return an unrelated song: the title must match. Only when the titles can't be
    # compared (Thai title vs. a romanised track name) may artist + exact length stand in;
    # within one script, a prolific artist easily has another song of the same length.
    def _thai(text: str) -> bool:
        return any("\u0e00" <= ch <= "\u0e7f" for ch in text)

    query_thai = any(_thai(p) for p in query_parts)
    candidates = [
        c
        for c in candidates
        if c["title_score"] >= 0.5
        or (
            c["artist_score"] >= 0.75
            and c["duration_match"] == "exact"
            and _thai(_track_title_only(c["track_name"])) != query_thai
        )
    ]

    # Lyrics must be in the script the room reads for this song: a Thai song in Thai (never
    # a same-titled foreign song or a romanised "Chun mai dai..."), a foreign song in
    # English unless the host chose the original language. "auto": Thai titles need Thai.
    if script == "auto":
        script = "thai" if query_thai else None
    candidates = [
        c
        for c in candidates
        if text_in_script(c["synced_lyrics"] or c["plain_lyrics"], script)
    ]

    candidates.sort(
        key=lambda c: (
            1 if c["is_plain"] else 0,
            -round(c["combined_score"], 3),
            c["duration_diff"] if c["duration_diff"] is not None else 9999,
            c["id"],
        )
    )
    return candidates[:8]


async def get_lrclib_by_id(lrc_id: int) -> dict[str, Any] | None:
    """Fetch a specific LRCLIB record by ID."""
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        resp = await client.get(f"https://lrclib.net/api/get/{int(lrc_id)}")
        if resp.status_code != 200:
            return None
        item = resp.json()
    synced = item.get("syncedLyrics")
    if not synced:
        return None
    return {
        "id": int(item["id"]),
        "track_name": item.get("trackName") or "",
        "artist_name": item.get("artistName") or "",
        "duration": int(item.get("duration") or 0),
        "synced_lyrics": synced,
    }


def compute_auto_offset_ms(
    lrc_lines: list[dict[str, Any]],
    yt_lines: list[dict[str, Any]],
    yt_duration: int,
    lrc_duration: int | None,
) -> int:
    """Estimate initial offset_ms when YouTube MV has an intro compared to studio LRC."""
    if not lrc_lines:
        return 0
    if not lrc_duration or not yt_duration or abs(yt_duration - lrc_duration) <= 3:
        return 0

    first_yt_ms: int | None = None
    for ln in yt_lines:
        txt = (ln.get("text") or "").strip()
        if txt and not _SKIP_VOCAL_RE.match(txt):
            first_yt_ms = int(ln["start_ms"])
            break

    if first_yt_ms is None:
        return 0

    first_lrc_ms = int(lrc_lines[0]["start_ms"])
    # Remember stage.js computes: nowMs = videoTimeMs + offset_ms.
    # If MV has a longer intro (first_yt_ms > first_lrc_ms), we need a NEGATIVE offset
    # so nowMs stays behind videoTimeMs until the intro ends.
    # Only apply if MV is actually longer than LRC and within 45s.
    if yt_duration > lrc_duration + 3 and first_yt_ms > first_lrc_ms:
        shift = first_lrc_ms - first_yt_ms
        if -45000 <= shift <= 0:
            return shift
    return 0


# ---------------------------------------------------------------------------
# Vocal-activity alignment (uses the AI vocal stem envelope)
# ---------------------------------------------------------------------------

_ALIGN_SECTION_GAP_MS = 3000
_ALIGN_MAX_SHIFT_MS = 90_000
_ALIGN_SHIFT_STEP_MS = 200
_ALIGN_SCALES = tuple(round(0.80 + 0.01 * i, 2) for i in range(51))  # 0.80 .. 1.30
_ALIGN_LAMBDA_PER_SEC = 1.0
_ALIGN_PRE_MARGIN_MS = 2500


def _lrc_sections(lines: list[dict[str, Any]]) -> list[tuple[int, int, list[tuple[int, int]]]]:
    """Group lines into vocal sections separated by instrumental gaps.

    Returns [(first_idx, last_idx, [(span_start_ms, span_end_ms), ...]), ...].
    """
    sections: list[tuple[int, int, list[tuple[int, int]]]] = []
    first = 0
    spans: list[tuple[int, int]] = []
    for i, ln in enumerate(lines):
        start, end = int(ln["start_ms"]), int(ln["end_ms"])
        if spans and start - spans[-1][1] > _ALIGN_SECTION_GAP_MS:
            sections.append((first, i - 1, spans))
            first, spans = i, []
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, max(end, start + 300)))
    if spans:
        sections.append((first, len(lines) - 1, spans))
    return sections


def align_lines_to_vocals(
    lines: list[dict[str, Any]],
    activity: list[float],
    frame_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Re-time LRC lines against a vocal-activity envelope of the actual video audio.

    Model: video_time = scale * lrc_time + shift_of_section. One scale for the whole song
    (tempo / speed difference between releases) and an independent shift per vocal section
    (intro / solo lengths that differ). Solved with a small DP over sections.
    Returns (new_lines, info) or None when the evidence is too weak.
    """
    import numpy as np

    if len(lines) < 4 or len(activity) < 50 or frame_ms <= 0:
        return None

    act = np.asarray(activity, dtype=np.float32)
    lo, hi = np.percentile(act, 25), np.percentile(act, 90)
    if hi - lo < 0.2:
        return None
    thr = (lo + hi) / 2.0
    sig = act - thr  # >0 where singing, <0 where not
    n_frames = len(sig)
    # Prefix sums let us score any interval in O(1).
    csum = np.concatenate([[0.0], np.cumsum(sig, dtype=np.float64)])

    sections = _lrc_sections(lines)
    step = _ALIGN_SHIFT_STEP_MS
    shifts = np.arange(-_ALIGN_MAX_SHIFT_MS, _ALIGN_MAX_SHIFT_MS + step, step, dtype=np.float64)
    lam = _ALIGN_LAMBDA_PER_SEC * np.abs(shifts[:, None] - shifts[None, :]) / 1000.0

    def interval_score(a_ms: np.ndarray, b_ms: np.ndarray) -> np.ndarray:
        a = np.clip(np.round(a_ms / frame_ms), 0, n_frames).astype(np.int64)
        b = np.clip(np.round(b_ms / frame_ms), 0, n_frames).astype(np.int64)
        return csum[b] - csum[a]

    def section_scores(scale: float, spans: list[tuple[int, int]]) -> np.ndarray:
        total = np.zeros_like(shifts)
        prev_end = None
        for s0, s1 in spans:
            a, b = scale * s0 + shifts, scale * s1 + shifts
            total += interval_score(a, b)
            if prev_end is not None:  # short pauses inside a section should be quiet
                total -= interval_score(prev_end, a)
            prev_end = b
        # Silence just before the section anchors its onset.
        first = scale * spans[0][0] + shifts
        total -= interval_score(first - _ALIGN_PRE_MARGIN_MS, first)
        # Off-screen placement is invalid.
        last = scale * spans[-1][1] + shifts
        total[(first < -frame_ms) | (last > (n_frames + 20) * frame_ms)] = -1e9
        return total

    def solve(scale: float) -> tuple[float, list[int]]:
        back: list[np.ndarray] = []
        score = section_scores(scale, sections[0][2])
        for idx in range(1, len(sections)):
            prev_last = sections[idx - 1][2][-1][1]
            cur_first = sections[idx][2][0][0]
            # Ordering: this section must start after the previous one ends.
            gap = scale * (cur_first - prev_last)
            cand = score[:, None] - lam
            order_bad = shifts[:, None] > shifts[None, :] + gap
            cand = np.where(order_bad, -1e9, cand)
            best_prev = np.argmax(cand, axis=0)
            score = cand[best_prev, np.arange(len(shifts))] + section_scores(scale, sections[idx][2])
            back.append(best_prev)
        j = int(np.argmax(score))
        best = float(score[j])
        path = [j]
        for bp in reversed(back):
            j = int(bp[j])
            path.append(j)
        path.reverse()
        return best, path

    identity_score, _ = solve(1.0)
    zero_idx = int(np.argmin(np.abs(shifts)))
    identity_fixed = float(
        sum(section_scores(1.0, sec[2])[zero_idx] for sec in sections)
    )

    best_scale, best_score, best_path = 1.0, identity_score, solve(1.0)[1]
    for scale in _ALIGN_SCALES:
        if scale == 1.0:
            continue
        sc, path = solve(scale)
        if sc > best_score:
            best_scale, best_score, best_path = scale, sc, path

    vocal_frames = sum((s1 - s0) for sec in sections for s0, s1 in sec[2]) / frame_ms * best_scale
    if vocal_frames <= 0:
        return None
    quality = best_score / vocal_frames
    gain = (best_score - identity_fixed) / vocal_frames
    # Weak or contradictory evidence: keep the original timing.
    if quality < 0.08 or gain < 0.03:
        return None

    section_shift = [float(shifts[j]) for j in best_path]
    new_lines: list[dict[str, Any]] = []
    for sec_idx, (first, last, _spans) in enumerate(sections):
        sh = section_shift[sec_idx]
        for ln in lines[first : last + 1]:
            def _map(t: int) -> int:
                return max(0, int(round(best_scale * t + sh)))

            new_lines.append(
                {
                    **ln,
                    "start_ms": _map(ln["start_ms"]),
                    "end_ms": _map(ln["end_ms"]),
                    "words": [
                        {**w, "start_ms": _map(w["start_ms"]), "end_ms": _map(w["end_ms"])}
                        for w in ln.get("words") or []
                    ],
                }
            )

    info = {
        "scale": best_scale,
        "section_shifts_ms": [int(s) for s in section_shift],
        "quality": round(float(quality), 3),
    }
    return new_lines, info


# ---------------------------------------------------------------------------
# Per-line refinement against the separated vocal track
# ---------------------------------------------------------------------------

_REFINE_EARLY_MS = 2000  # how far a line may move earlier
_REFINE_LATE_MS = 1500  # ... or later
_REFINE_DRIFT_COST_PER_SEC = 0.8  # changing the offset between neighbouring lines
_REFINE_PRIOR_COST_PER_SEC = 0.15  # moving away from the given timing at all
_REFINE_MIN_LINE_GAP_MS = 300
_LINE_PAUSE_END_MS = 2000  # a pause this long ends the line's singing (solo / break follows)
_LINE_HOLD_AFTER_MS = 1500  # keep a finished line on screen this long before a long break


def _voiced_segments(db, frame_ms: int):
    """Singing segments [(start_frame, end_frame)] from vocal loudness in dB (numpy array)."""
    import numpy as np

    ref = float(np.percentile(db, 95))
    x = np.clip(db, ref - 35.0, ref)
    # Otsu split between breath/bleed and singing, kept in a sane range.
    hist, edges = np.histogram(x, bins=70)
    centers = (edges[:-1] + edges[1:]) / 2
    w0 = np.cumsum(hist)
    w1 = w0[-1] - w0
    m0 = np.cumsum(hist * centers)
    mu0 = m0 / np.maximum(w0, 1)
    mu1 = (m0[-1] - m0) / np.maximum(w1, 1)
    between = w0 * w1 * (mu0 - mu1) ** 2
    # Middle of the best plateau (two well-separated levels tie over a whole range).
    best = np.flatnonzero(between >= between.max() * 0.999)
    split = float((centers[best[0]] + centers[best[-1]]) / 2)
    split = min(max(split, ref - 14.0), ref - 7.0)
    on_thr, off_thr = split + 2.0, split - 2.0

    voiced = np.zeros(len(db), dtype=bool)
    state = False
    for i, v in enumerate(db):
        if not state and v > on_thr:
            state = True
        elif state and v < off_thr:
            state = False
        voiced[i] = state

    segs: list[list[int]] = []
    i, n = 0, len(voiced)
    while i < n:
        if voiced[i]:
            j = i
            while j < n and voiced[j]:
                j += 1
            if segs and (i - segs[-1][1]) * frame_ms <= 80:  # consonant / tiny dip
                segs[-1][1] = j
            else:
                segs.append([i, j])
            i = j
        else:
            i += 1
    return [(a, b) for a, b in segs if (b - a) * frame_ms >= 100]


_TH_CONS = "กขฃคฅฆงจฉชซฌญฎฏฐฑฒณดตถทธนบปผฝพฟภมยรลวศษสหฬอฮ"
_TH_LEAD = "เแโใไ"
_TH_VOWEL = "ะัาำิีึืุู็ๅ"
_SYL_RISE_DB = 3.0  # a syllable attack: loudness rises at least this much within 100 ms
_SYL_MIN_GAP_MS = 100
_SYL_WIPE_MAX_MS = 350  # a syllable lights up over at most this long, then holds


def estimate_syllables(text: str) -> int:
    """Rough sung-syllable count of a lyric line (Thai orthography rules + Latin vowel groups).

    Only needs to be close: it tells the sweep how many vocal attacks to look for.
    """
    t = re.sub(r"[่้๊๋]", "", text)
    t = re.sub(r"[ก-ฮ]ิ?์", "", t)  # silent letters (การันต์)
    cons, lead, vow = _TH_CONS, _TH_LEAD, _TH_VOWEL
    n = 0
    for word in t.split():
        if not re.search(r"[ก-๙]", word):
            n += len(re.findall(r"[aeiouy]+", word.lower())) or (1 if re.search(r"\w", word) else 0)
            continue
        i, L = 0, len(word)
        while i < L:
            ch = word[i]
            if ch in lead:
                i += 1
                if i < L and word[i] in cons:
                    i += 1
                if i < L and word[i] in "รลวห" and i + 1 < L and word[i + 1] in vow + "ยอ":
                    i += 1
                while i < L and word[i] in vow:
                    i += 1
                if i < L and word[i] in "ยอ" and (i + 1 >= L or word[i + 1] not in vow):
                    i += 1
                if i < L and word[i] in "าะ":
                    i += 1
                if i < L and word[i] in cons and (i + 1 >= L or word[i + 1] not in vow):
                    i += 1
                n += 1
                continue
            if ch in cons:
                i += 1
                if (
                    i < L and ch in "กขคปพตหผ" and word[i] in "รลวนมยงญ"
                    and i + 1 < L and word[i + 1] in vow
                ):
                    i += 1  # cluster: กร คล หน ...
                if i < L and word[i] in vow:
                    while i < L and word[i] in vow:
                        i += 1
                    if (
                        i < L and word[i] in "ยวอ" and word[i - 1] in "ัุูีืิ"
                        and (i + 1 >= L or word[i + 1] not in vow)
                    ):
                        i += 1
                    elif i < L and word[i] in cons and (i + 1 >= L or word[i + 1] not in vow):
                        i += 1  # final consonant
                    n += 1
                    continue
                if i < L and word[i] in cons:  # implicit vowel: คน, คอน, ชวน
                    if word[i] in "อว" and i + 1 < L and word[i + 1] in cons and (
                        i + 2 >= L or word[i + 2] not in vow
                    ):
                        i += 2
                    elif i + 1 >= L or word[i + 1] not in vow:
                        i += 1
                n += 1
                continue
            i += 1
    return n


def _syllable_attacks(db, frame_ms: int, floor_db: float) -> list[tuple[int, float]]:
    """Candidate syllable attacks [(ms, rise_dB)]: sharp loudness rises in the vocal stem."""
    import numpy as np

    x = np.convolve(db, [0.25, 0.5, 0.25], mode="same")
    look = max(1, 100 // frame_ms)
    out: list[tuple[int, float]] = []
    for i in range(look, len(x)):
        if x[i] < floor_db:
            continue
        lo_idx = i - look + int(np.argmin(x[i - look : i + 1]))
        rise = float(x[i] - x[lo_idx])
        if rise < _SYL_RISE_DB:
            continue
        t = (lo_idx + 1) * frame_ms  # the rise starts just after the dip
        if out and t - out[-1][0] < _SYL_MIN_GAP_MS:
            if rise > out[-1][1]:
                out[-1] = (out[-1][0], rise)
            continue
        out.append((t, rise))
    return out


def _syllable_knots(
    start: int,
    own: list[tuple[int, int]],
    attacks: list[tuple[int, float]],
    n_syl: int,
) -> list[list[float]] | None:
    """Sweep where each estimated syllable gets an equal share of the line and lights up at
    its vocal attack (then holds through a long vowel), instead of moving at a constant rate."""
    if n_syl < 2 or not own:
        return None
    sung_end = own[-1][1]

    def voiced_at(t: int) -> bool:
        return any(a - 40 <= t < b for a, b in own)

    cands = [
        (t, r) for t, r in attacks
        if start + _SYL_MIN_GAP_MS <= t <= sung_end - 80 and voiced_at(t)
    ]
    # Each sung segment's start is an attack too (after a breath).
    for a, _b in own[1:]:
        cands.append((a, 99.0))
    picked: list[int] = [start]
    for t, _r in sorted(cands, key=lambda c: -c[1]):
        if len(picked) >= n_syl:
            break
        if all(abs(t - p) >= _SYL_MIN_GAP_MS for p in picked):
            picked.append(t)
    picked.sort()
    # Too few attacks found (legato): split the longest sung stretch between attacks.
    while len(picked) < n_syl:
        bounds = picked + [sung_end]
        k = max(range(len(picked)), key=lambda j: bounds[j + 1] - bounds[j])
        if bounds[k + 1] - bounds[k] < 2 * _SYL_MIN_GAP_MS:
            break
        picked.insert(k + 1, (bounds[k] + bounds[k + 1]) // 2)
    n = len(picked)
    knots: list[list[float]] = []
    for k, t in enumerate(picked):
        nxt = picked[k + 1] if k + 1 < n else sung_end
        # Light the syllable while it is sung; a long vowel holds it lit.
        seg_end = next((b for a, b in own if a - 40 <= t < b), t + _SYL_WIPE_MAX_MS)
        wipe = max(60, min(nxt - t, _SYL_WIPE_MAX_MS, seg_end - t))
        knots.append([int(t), round(k / n, 4)])
        knots.append([int(t + wipe), round((k + 1) / n, 4)])
    knots[-1][1] = 1.0
    return knots


def _sweep_knots(segs_ms: list[tuple[int, int]]) -> list[list[float]] | None:
    """Sweep curve [[ms, fraction], ...]: moves while the singer sings, pauses on breaths."""
    total = sum(b - a for a, b in segs_ms)
    if total <= 0:
        return None
    knots: list[list[float]] = []
    acc = 0
    for a, b in segs_ms:
        knots.append([int(a), round(acc / total, 4)])
        acc += b - a
        knots.append([int(b), round(acc / total, 4)])
    knots[-1][1] = 1.0
    return knots


def refine_lines_with_vocals(
    lines: list[dict[str, Any]],
    db_values: list[float],
    frame_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Snap each line's start to where the singer actually comes in and give it a sweep
    curve that follows the singing.

    Line starts: Viterbi over a grid of per-line offsets. A position scores when it is a
    vocal onset after a pause (longer pause = stronger), offsets may drift slowly between
    neighbouring lines, so lines with no clear onset follow their neighbours.
    Lines that already carry word timings are left as they are.
    Returns (new_lines, info) or None when the vocal track gives no usable evidence.
    """
    import numpy as np

    if not lines or frame_ms <= 0 or len(db_values) < 100:
        return None
    db = np.asarray(db_values, dtype=np.float64)
    segs = _voiced_segments(db, frame_ms)
    if len(segs) < 3:
        return None
    n_frames = len(db)

    # Onset strength per frame: the start of a voiced segment, weighted by the pause before it.
    onset = np.zeros(n_frames + 1, dtype=np.float64)
    prev_end = None
    for a, b in segs:
        gap_ms = (a - prev_end) * frame_ms if prev_end is not None else 1000
        strength = 0.25 + min(gap_ms, 800) / 800.0
        for k, w in ((-2, 0.5), (-1, 0.85), (0, 1.0), (1, 0.85), (2, 0.5)):
            if 0 <= a + k <= n_frames:
                onset[a + k] = max(onset[a + k], strength * w)
        prev_end = b
    # Starting a line in the middle of a sung phrase is unlikely.
    inside = np.zeros(n_frames + 1, dtype=np.float64)
    for a, b in segs:
        inside[min(a + 4, b) : b] = 0.25

    # Lines timed from words or from pronunciation alignment (timing "ctc") are kept.
    refine_idx = [
        i for i, ln in enumerate(lines) if not ln.get("words") and ln.get("timing") != "ctc"
    ]
    if not refine_idx:
        return None
    step = frame_ms
    offsets = np.arange(-_REFINE_EARLY_MS, _REFINE_LATE_MS + step, step, dtype=np.float64)
    drift = _REFINE_DRIFT_COST_PER_SEC * np.abs(offsets[:, None] - offsets[None, :]) / 1000.0
    prior = _REFINE_PRIOR_COST_PER_SEC * np.abs(offsets) / 1000.0

    def emission(start_ms: int) -> np.ndarray:
        pos = np.round((start_ms + offsets) / frame_ms).astype(np.int64)
        ok = (pos >= 0) & (pos <= n_frames)
        pc = np.clip(pos, 0, n_frames)
        e = np.where(ok, onset[pc] - inside[pc], -1e9)
        return e - prior

    score = emission(lines[refine_idx[0]]["start_ms"])
    back: list[np.ndarray] = []
    for prev_i, i in zip(refine_idx, refine_idx[1:]):
        # Order: this line must still start after the previous one (with some room).
        gap = lines[i]["start_ms"] - lines[prev_i]["start_ms"] - _REFINE_MIN_LINE_GAP_MS
        cand = score[:, None] - drift
        cand = np.where(offsets[:, None] > offsets[None, :] + gap, -1e9, cand)
        best_prev = np.argmax(cand, axis=0)
        score = cand[best_prev, np.arange(len(offsets))] + emission(lines[i]["start_ms"])
        back.append(best_prev)
    j = int(np.argmax(score))
    path = [j]
    for bp in reversed(back):
        j = int(bp[j])
        path.append(j)
    path.reverse()
    shift = {i: int(offsets[k]) for i, k in zip(refine_idx, path)}

    seg_ms = [(a * frame_ms, b * frame_ms) for a, b in segs]
    ref = float(np.percentile(db, 95))
    attacks = _syllable_attacks(db, frame_ms, ref - 14.0)
    new_lines: list[dict[str, Any]] = []
    starts = [ln["start_ms"] + shift.get(i, 0) for i, ln in enumerate(lines)]
    snapped = 0
    for i, ln in enumerate(lines):
        if i not in shift:
            new_lines.append(dict(ln))
            continue
        start = max(0, starts[i])
        nxt = max(0, starts[i + 1]) if i + 1 < len(lines) else None
        end = max(start + 200, ln["end_ms"] + shift[i])
        if nxt is not None:
            # A line that ran up to the next one keeps doing so (no flash of "♪ ... ♪"),
            # and no line may overlap the next.
            if ln["end_ms"] >= lines[i + 1]["start_ms"] - 50 or end > nxt:
                end = nxt
        window_end = nxt if nxt is not None else end
        if onset[min(n_frames, max(0, round(start / frame_ms)))] >= 0.5:
            snapped += 1
        # Singing that belongs to this line: from its start until the next line starts.
        own: list[tuple[int, int]] = []
        for a, b in seg_ms:
            a, b = max(a, start), min(b, window_end)
            if b - a < 60:
                continue
            if own and a - own[-1][1] > _LINE_PAUSE_END_MS:
                break  # long break: the rest is a solo / the next part
            own.append((a, b))
        knots = _syllable_knots(start, own, attacks, estimate_syllables(ln.get("text") or ""))
        if knots is None:
            knots = _sweep_knots(own)
        out = {**ln, "start_ms": start, "end_ms": end}
        if knots:
            knots[0][0] = start  # the sweep begins exactly at the line start
            out["sweep"] = knots
            sung_to = knots[-1][0]
            if nxt is not None and nxt - sung_to > _LINE_HOLD_AFTER_MS + 2000:
                # Long break before the next line: clear the screen so "♪ ... ♪" and the
                # upcoming line show during the solo.
                out["end_ms"] = sung_to + _LINE_HOLD_AFTER_MS
            elif sung_to > end:
                out["end_ms"] = min(nxt, sung_to) if nxt is not None else sung_to
        new_lines.append(out)

    # A loudness-refined line shifted earlier must never overlap the preceding line
    # (e.g. a CTC-timed line that kept its original end_ms).
    for i in range(1, len(new_lines)):
        prev_ln, cur_ln = new_lines[i - 1], new_lines[i]
        if prev_ln["end_ms"] > cur_ln["start_ms"]:
            prev_ln["end_ms"] = max(prev_ln["start_ms"] + 100, cur_ln["start_ms"])
            if prev_ln.get("sweep") and prev_ln["sweep"][-1][0] > prev_ln["end_ms"]:
                sw = [kn for kn in prev_ln["sweep"] if kn[0] < prev_ln["end_ms"]]
                if sw:
                    sw.append([prev_ln["end_ms"], 1.0])
                    prev_ln["sweep"] = sw

    moved = [abs(v) for v in shift.values()]
    info = {
        "lines": len(shift),
        "snapped": snapped,
        "median_shift_ms": int(np.median(moved)) if moved else 0,
    }
    return new_lines, info
