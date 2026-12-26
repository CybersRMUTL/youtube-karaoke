"""Automatic male / female singer tagging for duet songs from the separated vocal stem.

Uses fundamental frequency (F0 via normalized autocorrelation in 80-520 Hz) on each
lyric line of the separated vocal track. When a song clearly has two distinct vocal
registers (e.g. a male + female duet like "Bodyslam - คิดฮอด feat. ศิริพร อำไพพงษ์"),
tags each line with `"singer": "m"` or `"singer": "f"` so the Stage automatically
colours the lyrics and shows who sings next — even when the LRC file has no (ช)/(ญ) marks.

Solo songs are left untagged (conservative thresholds when the title has no duet marker).
"""

from __future__ import annotations

import math
import re
from typing import Any

_DUET_HINT_RE = re.compile(
    r"(?:\bfeat\.?|\bft\.?|\bfeaturing\b|\bduet\b|\bwith\b|\bvs\.?\b|\s[x&×+]\s|ร้องคู่|เพลงคู่|\sและ\s)",
    re.IGNORECASE,
)
# Multiple artists listed with a comma after "-" / "—" / ":" (e.g. "มาทำไม - เบิร์ด ธงไชย, จินตหรา พูนลาภ")
_COMMA_ARTISTS_RE = re.compile(r"[-–—:]\s*[^,\[\](|]{2,40},\s*[^,\[\](|]{2,40}")

_MIN_F0_HZ = 80.0
_MAX_F0_HZ = 520.0
_FRAME_MS = 40
_HOP_MS = 20
_MIN_PERIODICITY = 0.45


def has_duet_hint(
    title: str = "",
    lrc_track: str = "",
    artist: str = "",
    artists: list[str] | None = None,
) -> bool:
    if artists and len([a for a in artists if str(a).strip()]) >= 2:
        return True
    if artist and ("," in artist or _DUET_HINT_RE.search(artist)):
        return True
    combined = f"{title} {lrc_track}"
    return bool(
        _DUET_HINT_RE.search(combined)
        or _COMMA_ARTISTS_RE.search(title)
        or _COMMA_ARTISTS_RE.search(lrc_track)
    )


def _estimate_frame_f0(frame, sr: int, min_lag: int, max_lag: int) -> float | None:
    """Estimate F0 (Hz) of one audio frame via normalized autocorrelation."""
    import numpy as np

    x = frame - np.mean(frame)
    energy = float(np.dot(x, x))
    if energy <= 1e-9:
        return None
    n = len(x)
    # Fast FFT autocorrelation
    nfft = 1 << (2 * n - 1).bit_length()
    spec = np.fft.rfft(x, n=nfft)
    ac = np.fft.irfft(spec * np.conj(spec), n=nfft)[: max_lag + 1]
    ac = ac / energy
    seg = ac[min_lag : max_lag + 1]
    if len(seg) == 0:
        return None
    best_idx = int(np.argmax(seg))
    peak = float(seg[best_idx])
    if peak < _MIN_PERIODICITY:
        return None
    lag = min_lag + best_idx
    # Octave-error guard: if half-lag (double frequency) is nearly as strong, prefer it
    # only when it's still within the vocal range and >= 0.92 of the main peak.
    half_lag = lag // 2
    if half_lag >= min_lag and float(ac[half_lag]) >= peak * 0.92:
        lag = half_lag
    return sr / float(lag)


def _line_median_f0(mono, sr: int, start_ms: int, end_ms: int, rms_floor: float) -> float | None:
    import numpy as np

    a = max(0, int(start_ms * sr / 1000))
    b = min(len(mono), int(end_ms * sr / 1000))
    win = int(_FRAME_MS * sr / 1000)
    hop = int(_HOP_MS * sr / 1000)
    if b - a < win:
        return None
    min_lag = max(2, int(sr / _MAX_F0_HZ))
    max_lag = min(win - 2, int(sr / _MIN_F0_HZ))
    if max_lag <= min_lag:
        return None
    f0s: list[float] = []
    for pos in range(a, b - win + 1, hop):
        frame = mono[pos : pos + win]
        rms = float(np.sqrt(np.mean(frame * frame)))
        if rms < rms_floor:
            continue
        f0 = _estimate_frame_f0(frame, sr, min_lag, max_lag)
        if f0 is not None:
            f0s.append(f0)
    if len(f0s) < 3:
        return None
    return float(np.median(f0s))


def detect_duet_singers(
    lines: list[dict[str, Any]],
    mono,
    sample_rate: int,
    duet_hint: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Tag each line with singer="m" or "f" if the vocal track shows two distinct registers.

    Returns (tagged_lines, info) or None when the song looks like a solo singer or already
    has explicit singer marks.
    """
    import numpy as np

    if len(lines) < 6 or mono is None or len(mono) < sample_rate * 5:
        return None
    if any(ln.get("singer") for ln in lines):
        return None

    # Downsample by 4 (44.1 kHz -> 11,025 Hz): plenty for 80-520 Hz pitch and 4x faster.
    step = max(1, sample_rate // 11025)
    sig = np.asarray(mono[::step], dtype=np.float32)
    sr = sample_rate // step

    # Adaptive loudness floor from the vocal track itself
    frame_len = int(0.05 * sr)
    n_f = len(sig) // frame_len
    if n_f < 10:
        return None
    rms_all = np.sqrt(np.mean(sig[: n_f * frame_len].reshape(n_f, frame_len) ** 2, axis=1))
    rms_floor = max(1e-4, float(np.percentile(rms_all, 85)) * 0.18)

    line_f0: list[float | None] = [
        _line_median_f0(sig, sr, int(ln["start_ms"]), int(ln["end_ms"]), rms_floor)
        for ln in lines
    ]
    valid = [(i, f0) for i, f0 in enumerate(line_f0) if f0 is not None]
    if len(valid) < 6:
        return None

    # Convert to semitones (log scale) and find 1D 2-cluster split maximizing between-variance
    st_vals = np.array([12.0 * math.log2(f0 / 100.0) for _i, f0 in valid], dtype=np.float64)
    order = np.argsort(st_vals)
    s_sorted = st_vals[order]
    n = len(s_sorted)
    best_var = -1.0
    best_thr = float(np.median(s_sorted))
    min_side = max(3, int(n * (0.12 if duet_hint else 0.25)))
    for k in range(min_side, n - min_side + 1):
        lo = s_sorted[:k]
        hi = s_sorted[k:]
        w0, w1 = k / n, (n - k) / n
        between = w0 * w1 * (float(lo.mean()) - float(hi.mean())) ** 2
        if between > best_var:
            best_var = between
            best_thr = float((lo[-1] + hi[0]) / 2.0)

    lo_group = [f0 for _i, f0 in valid if 12.0 * math.log2(f0 / 100.0) <= best_thr]
    hi_group = [f0 for _i, f0 in valid if 12.0 * math.log2(f0 / 100.0) > best_thr]
    if len(lo_group) < min_side or len(hi_group) < min_side:
        return None

    lo_med = float(np.median(lo_group))
    hi_med = float(np.median(hi_group))
    sep_semitones = 12.0 * math.log2(hi_med / max(1.0, lo_med))
    total_var = float(np.var(st_vals))
    eta2 = best_var / max(1e-6, total_var)

    # Require genuine male vs female separation.
    # Singing male tenors reach ~240 Hz (unlike spoken ~150 Hz), while female singers sit
    # at ~310-450 Hz. Without a metadata duet hint, also require strong bimodality (eta2).
    if duet_hint:
        if sep_semitones < 3.5 or lo_med > 250.0 or hi_med < 210.0:
            return None
    else:
        if sep_semitones < 5.5 or lo_med > 245.0 or hi_med < 310.0 or eta2 < 0.65:
            return None

    thr_hz = 100.0 * (2.0 ** (best_thr / 12.0))
    raw_labels: list[str | None] = [
        None if f0 is None else ("m" if f0 <= thr_hz else "f") for f0 in line_f0
    ]

    # Smooth isolated single-line flips near the boundary (keeps duet sections clean)
    labels = list(raw_labels)
    for i in range(1, len(labels) - 1):
        if labels[i] is not None and labels[i - 1] == labels[i + 1] and labels[i - 1] is not None:
            if labels[i] != labels[i - 1] and line_f0[i] is not None:
                dist_st = abs(12.0 * math.log2(line_f0[i] / thr_hz))
                if dist_st < 2.0:
                    labels[i] = labels[i - 1]

    # Fill unvoiced lines from the nearest labeled neighbour
    for i in range(len(labels)):
        if labels[i] is not None:
            continue
        prev_l = next((labels[j] for j in range(i - 1, -1, -1) if labels[j] is not None), None)
        next_l = next((labels[j] for j in range(i + 1, len(labels)) if labels[j] is not None), None)
        labels[i] = prev_l or next_l or "m"

    out = [{**ln, "singer": labels[i]} for i, ln in enumerate(lines)]
    m_count = sum(1 for s in labels if s == "m")
    f_count = sum(1 for s in labels if s == "f")
    info = {
        "m": m_count,
        "f": f_count,
        "m_hz": round(lo_med, 1),
        "f_hz": round(hi_med, 1),
        "sep_st": round(sep_semitones, 1),
    }
    return out, info
