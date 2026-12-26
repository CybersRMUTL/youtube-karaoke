"""Pronunciation-level lyric timing: align lyric text to the separated vocal track.

A Thai wav2vec2 CTC model listens to the AI vocal stem and gives, every 20 ms, how likely
each Thai character is being sung. Forced alignment (CTC Viterbi) then finds when each
character of the lyric file is sung. That fixes lyric files that drift away from the video
(e.g. LRCLIB "หลงตัวเอง" drifts to ~5 s late) and dense / multi-singer songs where loudness
alone can't tell where a line starts.

The model output ("emissions") is computed once per song in the background after AI
separation finishes and cached as .cache/{id}.ctc.npy; alignment itself is cheap and is
redone whenever subtitles are built, so a different LRC choice re-aligns instantly.
"""

from __future__ import annotations

import importlib.util
import os
import threading
import time
from pathlib import Path
from typing import Any

from app.youtube_service import CACHE_DIR, validate_video_id

MODEL_NAME = "airesearch/wav2vec2-large-xlsr-53-th"
# One listening model per language the room sings in. Thai songs use the Thai model; any
# other song the English one (both are wav2vec2-large-xlsr-53, so they hear alike).
MODELS = {"th": MODEL_NAME, "en": "jonatasgrosman/wav2vec2-large-xlsr-53-english"}
MODEL_SR = 16000
FRAME_MS = 20  # wav2vec2 output hop (320 samples at 16 kHz)
_WINDOW_S = 30
_CONTEXT_S = 2

# Line spotting. Cost per token = how far below each frame's best guess the line's path
# runs (0 = the model heard exactly this line).
SPOT_MIN_PER_TOKEN = -6.0  # weaker matches are not this line
SPOT_OVERLAP_FRAMES = 5  # chosen lines may overlap by 100 ms
ORDER_NEXT_BONUS = 4.0  # the next line of the file follows: very likely
ORDER_FWD_BONUS = 1.0  # a later line of the file follows (something was skipped)
ORDER_BACK_PENALTY = -6.0  # repeating/reordering needs a strong real match (not a short stray word)
SPOT_MIN_TOKENS = 7  # shorter lines ("หายใจ", "โอ้โอ", "ฮื้อ") false-match everywhere; fill them between neighbours
SPOT_MIN_HEARD = 0.4  # share of the line's characters the model must hear in the span
MIN_FOUND_FRACTION = 0.4
WRONG_SONG_FOUND_FRACTION = 0.12  # fewer found lines than this, with clear audio: wrong song
HEARD_MIN_CHARS = 300  # characters the model must hear before judging the lyrics
HEARD_MIN_SHARE = 0.3  # ...and at least this share of the lyrics' length  # fewer found lines: probably not these lyrics -> fall back
LINE_HOLD_MS = 1500
MIN_FILL_LINE_MS = 1200  # a lyric line takes at least this long to sing
FILL_MIN_RATIO = 0.6  # ...or the gap is at least this share of the file's own gap
FILL_STEP_RATIO = 0.15  # gaps differing more than this: the MV cut or added something
# Hard-to-hear songs (fast, group singing, effects): fewer lines are found, but when those
# that are found agree with each other (file order, same offset in runs), they still time
# the rest far better than the file alone, e.g. an MV that stops the song for a scene.
ANCHOR_MIN_FOUND_FRACTION = 0.12
ANCHOR_MIN_LINES = 6
ANCHOR_MIN_RUN = 2
ANCHOR_SHIFT_TOL_MS = 2500
SPOT_FRAME_COST = 0.05
MAX_FRAMES_PER_TOKEN = 25  # 0.5 s per character, + 1 s: longer is not one sung line  # keep a finished line up this long when a break follows

# Thai combining marks take no width of their own: they don't move the highlight.
_COMBINING = set("ัิีึืุู็่้๊๋์ํ")
_NARROW = set("ilI1!.,':;าเไใ")


def _char_widths(text: str) -> list[float]:
    """Approximate rendered horizontal width per character so the CSS pixel sweep matches
    where words actually sit (including spaces and narrow glyphs)."""
    out: list[float] = []
    for ch in text:
        if ch in _COMBINING:
            out.append(0.0)
        elif ch == " ":
            out.append(0.45)
        elif ch in _NARROW:
            out.append(0.6)
        else:
            out.append(1.0)
    return out

_model_lock = threading.Lock()
# transformers' lazy imports break when two threads import it for the first time at once
# (e.g. Stage and Control asking for subtitles together), so all imports go through this.
_import_lock = threading.Lock()
_models: dict[str, Any] = {}
_vocabs: dict[str, dict[str, int]] = {}
_device = "cpu"
_video_lang: dict[str, str] = {}  # video_id -> "th" / "en", from the song's language


def set_video_language(video_id: str, lang: str) -> None:
    """Which model listens to this song (set when its info is read)."""
    if lang in MODELS:
        _video_lang[video_id] = lang


def language_of(video_id: str) -> str:
    return _video_lang.get(video_id, "th")


def is_available() -> bool:
    if os.environ.get("KARAOKE_LYRIC_ALIGN", "1") == "0":
        return False
    return all(importlib.util.find_spec(m) for m in ("torch", "transformers", "scipy"))


def get_emissions_path(video_id: str, lang: str | None = None) -> Path:
    validate_video_id(video_id)
    lang = lang or language_of(video_id)
    return CACHE_DIR / (f"{video_id}.ctc.npy" if lang == "th" else f"{video_id}.ctc-{lang}.npy")


def remove_alignment_cache(video_id: str) -> None:
    for lang in MODELS:
        get_emissions_path(video_id, lang).unlink(missing_ok=True)
        _partial.pop((video_id, lang), None)


def pick_device(torch: Any) -> str:
    """Nvidia GPU ("cuda"), Apple Silicon GPU ("mps"), else the CPU.
    KARAOKE_ALIGN_DEVICE=cpu|cuda|mps overrides it."""
    forced = os.environ.get("KARAOKE_ALIGN_DEVICE", "").strip().lower()
    if forced in ("cpu", "cuda", "mps"):
        return forced
    if torch.cuda.is_available():
        return "cuda"
    mps = getattr(torch.backends, "mps", None)
    if mps is not None and mps.is_available():
        return "mps"
    return "cpu"


def _load_model(lang: str = "th") -> tuple[Any, dict[str, int]]:
    global _device
    with _model_lock:
        if lang not in _models:
            with _import_lock:
                import torch
                from transformers import Wav2Vec2CTCTokenizer, Wav2Vec2ForCTC

            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            _device = pick_device(torch)
            model = Wav2Vec2ForCTC.from_pretrained(MODELS[lang]).eval()
            if _device != "cpu":  # half precision: same results, half the memory, faster
                model = model.half()
            _models[lang] = model.to(_device)
            _vocabs[lang] = Wav2Vec2CTCTokenizer.from_pretrained(MODELS[lang]).get_vocab()
        return _models[lang], _vocabs[lang]


def get_vocab(lang: str = "th") -> dict[str, int]:
    """Model vocabulary (character -> index), from the tokenizer files only."""
    if lang not in _vocabs:
        with _import_lock:
            if lang not in _vocabs:
                from transformers import Wav2Vec2CTCTokenizer

                _vocabs[lang] = Wav2Vec2CTCTokenizer.from_pretrained(MODELS[lang]).get_vocab()
    return _vocabs[lang]


def _blank_of(vocab: dict[str, int]) -> int | None:
    return vocab.get("[PAD]", vocab.get("<pad>"))


_RESAMPLE_MARGIN_S = 1  # resampling a partial vocal differs from the full one near its end
_partial: dict[tuple[str, str], dict[str, Any]] = {}  # (video_id, lang) -> emissions so far
_partial_lock = threading.Lock()


def warm_up() -> None:
    """Load the speech model (and its vocabulary) ahead of the first song. Blocking."""
    if is_available():
        _load_model()


def compute_emissions(video_id: str, lang: str | None = None) -> bool:
    """Run the CTC model over the song's vocal stem and cache log-probs. Blocking (thread).
    True once the whole song's emissions are saved; while the song is still being
    separated it listens to the part that is ready and returns False (call again)."""
    import numpy as np
    import torch
    from scipy.signal import resample_poly

    from app.ai_vocal_service import SAMPLE_RATE, load_vocal_prefix

    lang = lang or language_of(video_id)
    path = get_emissions_path(video_id, lang)
    if path.exists():
        return True
    mono, complete = load_vocal_prefix(video_id)
    if mono is None or len(mono) == 0:
        return False
    with _partial_lock:
        started = time.monotonic()
        model, _vocab_map = _load_model(lang)
        x = resample_poly(mono, MODEL_SR // 100, SAMPLE_RATE // 100).astype(np.float32)
        hop = MODEL_SR * FRAME_MS // 1000
        win, ctx = _WINDOW_S * MODEL_SR, _CONTEXT_S * MODEL_SR
        # Windows already listened to are kept, so each call only does the new part. The
        # windows are the same as for the finished song, and so are the results.
        st = _partial.get((video_id, lang))
        if st is None or (complete and st["seen"] > len(x)):
            st = _partial[(video_id, lang)] = {"pos": 0, "parts": [], "seen": 0, "secs": 0.0}
        usable = len(x) if complete else len(x) - _RESAMPLE_MARGIN_S * MODEL_SR
        dtype = next(model.parameters()).dtype
        with torch.inference_mode():
            while st["pos"] < len(x):
                pos = st["pos"]
                a, b = max(0, pos - ctx), min(len(x), pos + win + ctx)
                if not complete and pos + win + ctx > usable:
                    break  # this window needs audio that isn't separated yet
                seg = x[a:b]
                seg = (seg - seg.mean()) / (seg.std() + 1e-7)
                inp = torch.from_numpy(seg)[None].to(_device, dtype=dtype)
                logits = model(inp).logits[0].float()
                lp = torch.log_softmax(logits, dim=-1).cpu().numpy()
                f0 = (pos - a) // hop
                f1 = f0 + min(win, len(x) - pos) // hop
                st["parts"].append(lp[f0:f1])
                st["pos"] = pos + win
        st["seen"] = len(x)
        st["secs"] += time.monotonic() - started
        if not complete:
            return False
        emissions = np.concatenate(st["parts"]).astype(np.float16)
        tmp = path.with_suffix(".tmp.npy")
        np.save(tmp, emissions)
        os.replace(tmp, path)
        _partial.pop((video_id, lang), None)
        print(
            f"[Lyric Align] {video_id} ({lang}): {len(emissions)} frames, "
            f"{time.monotonic() - started:.1f}s after separation "
            f"({st['secs']:.1f}s listening in all) on {_device}",
            flush=True,
        )
        return True


def load_emissions(video_id: str, lang: str | None = None):
    import numpy as np

    path = get_emissions_path(video_id, lang)
    if not path.exists():
        return None
    try:
        return np.load(path).astype(np.float32)
    except (OSError, ValueError):
        return None


def _forced_align(emissions, tokens: list[int], blank: int):
    """CTC Viterbi alignment. Returns (first_frame, last_frame, logprob_per_frame) per token."""
    import numpy as np

    T, n = len(emissions), len(tokens)
    S = 2 * n + 1
    if n == 0 or T < n:
        return None
    lab = np.full(S, blank, dtype=np.int64)
    lab[1::2] = tokens
    tok = np.asarray(tokens)
    can_skip = np.zeros(S, dtype=bool)
    can_skip[3::2] = tok[1:] != tok[:-1]
    neg = -1e9
    alpha = np.full(S, neg)
    alpha[0] = emissions[0, blank]
    alpha[1] = emissions[0, lab[1]]
    back = np.zeros((T, S), dtype=np.uint8)
    idx = np.arange(S)
    for t in range(1, T):
        stay = alpha
        step = np.concatenate(([neg], alpha[:-1]))
        jump = np.where(can_skip, np.concatenate(([neg, neg], alpha[:-2])), neg)
        cand = np.stack([stay, step, jump])
        k = cand.argmax(axis=0)
        back[t] = k
        alpha = cand[k, idx] + emissions[t, lab]
    s = S - 1 if alpha[S - 1] >= alpha[S - 2] else S - 2
    first = np.full(n, -1, dtype=np.int64)
    last = np.full(n, -1, dtype=np.int64)
    score = np.zeros(n)
    count = np.zeros(n)
    for t in range(T - 1, -1, -1):
        if s % 2 == 1:
            j = s // 2
            first[j] = t
            if last[j] < 0:
                last[j] = t
            score[j] += emissions[t, lab[s]]
            count[j] += 1
        s -= int(back[t, s])
    if (first < 0).any():
        return None
    return first, last, score / np.maximum(count, 1)


def _line_tokens(text: str, vocab: dict[str, int]) -> tuple[list[int], list[int]]:
    """Model tokens of a lyric line and, for each, the character index it came from.
    Backing vocals in brackets are skipped when main text exists outside them, but if the
    entire line is wrapped in parentheses (e.g. spoken intro), match on its inner text."""
    toks, pos = [], []
    depth = 0
    for ci, ch in enumerate(text):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif depth == 0 and ch.lower() in vocab and ch not in ("|", " "):
            toks.append(vocab[ch.lower()])  # the English model's letters are lowercase
            pos.append(ci)
    if not toks and ("(" in text or "[" in text):
        for ci, ch in enumerate(text):
            if ch not in "()[]| " and ch.lower() in vocab:
                toks.append(vocab[ch.lower()])
                pos.append(ci)
    return toks, pos


def _spot_lines(norm, chains: list[list[int]]):
    """Find, for every line (token chain), where in the song it is sung.

    One CTC Viterbi pass over all lines at once, where each line may start at any frame.
    `norm` is log-probs minus each frame's best (<= 0): a perfect match costs 0 per frame.
    Returns (score[T, n_chains], start[T, n_chains]) for each line ending at each frame.
    """
    import numpy as np

    T = len(norm)
    lab_l, skip_l, first_l, chain_of, last_idx = [], [], [], [], []
    BLANK = -1  # filled by caller via norm's blank column index
    s0 = 0
    for c, toks in enumerate(chains):
        n = len(toks)
        for k in range(2 * n + 1):
            if k % 2 == 1:
                lab_l.append(toks[k // 2])
                skip_l.append(k >= 3 and toks[k // 2] != toks[k // 2 - 1])
            else:
                lab_l.append(BLANK)
                skip_l.append(False)
            first_l.append(k == 1)
            chain_of.append(c)
        last_idx.append(s0 + 2 * n - 1)
        s0 += 2 * n + 1
    return np.asarray(lab_l), np.asarray(skip_l), np.asarray(first_l), np.asarray(chain_of), np.asarray(last_idx)


def _consistent_anchors(found: list[dict[str, Any]], lines: list[dict[str, Any]]):
    """Keep only found lines that back each other up: runs of lines in the file's order,
    each sung at about the same offset from the file as the one before. Lone matches
    (a word that happened to fit, a line from a different part of the file) go."""
    def shift(ln: dict[str, Any]) -> int:
        return ln["start_ms"] - lines[ln["lrc_index"]]["start_ms"]

    # A line written several times in the file (a repeated verse or chorus) is taken to
    # be the time it appears closest to where it was heard.
    same_text: dict[str, list[int]] = {}
    for i, ln in enumerate(lines):
        same_text.setdefault(ln.get("text") or "", []).append(i)
    found = [
        {
            **ln,
            "lrc_index": min(
                same_text.get(ln.get("text") or "", [ln["lrc_index"]]),
                key=lambda i: abs(ln["start_ms"] - lines[i]["start_ms"]),
            ),
        }
        for ln in found
    ]

    runs: list[list[dict[str, Any]]] = []
    for ln in sorted(found, key=lambda x: x["start_ms"]):
        if (
            runs
            and ln["lrc_index"] > runs[-1][-1]["lrc_index"]
            and abs(shift(ln) - shift(runs[-1][-1])) <= ANCHOR_SHIFT_TOL_MS
        ):
            runs[-1].append(ln)
        else:
            runs.append([ln])
    kept: list[list[dict[str, Any]]] = []
    for run in sorted((r for r in runs if len(r) >= ANCHOR_MIN_RUN), key=len, reverse=True):
        lo, hi = run[0], run[-1]
        if all(
            (hi["lrc_index"] < k[0]["lrc_index"] and hi["start_ms"] < k[0]["start_ms"])
            or (lo["lrc_index"] > k[-1]["lrc_index"] and lo["start_ms"] > k[-1]["start_ms"])
            for k in kept
        ):
            kept.append(run)
    return sorted((ln for run in kept for ln in run), key=lambda x: x["start_ms"])


def _split_joined_lines(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lyric files often write the same words as one line in one place and as two (or
    three) lines in another, e.g. a hook sung as two short lines in the intro and as one
    long line in each chorus. Matched against the audio these compete: the long line's
    words get claimed by the short lines (or the other way round), which breaks the
    file's order, and the lines around them then get dropped or put in the wrong place.
    Writing every such long line as its parts makes all of them the same lines, which
    the matcher already handles (a repeated line may be found anywhere)."""
    def key(text: str) -> str:
        return "".join((text or "").split())

    keys = [key(ln.get("text")) for ln in lines]
    out: list[dict[str, Any]] = []
    for i, ln in enumerate(lines):
        parts = None
        k = keys[i]
        for n in (2, 3):
            if parts:
                break
            for j in range(len(lines) - n + 1):
                if i in range(j, j + n):
                    continue
                group = keys[j : j + n]
                if all(len(g) >= 3 for g in group) and "".join(group) == k:
                    parts = [lines[x].get("text") or "" for x in range(j, j + n)]
                    break
        if not parts:
            out.append(ln)
            continue
        start, end = int(ln["start_ms"]), int(ln.get("end_ms") or ln["start_ms"])
        total = sum(len(key(p)) for p in parts)
        pos = start
        for x, text in enumerate(parts):
            span = (end - start) * len(key(text)) / total
            part_end = end if x == len(parts) - 1 else int(pos + span)
            out.append({**ln, "text": text, "start_ms": int(pos), "end_ms": part_end})
            pos = part_end
    return out


def align_lines_ctc(
    lines: list[dict[str, Any]], emissions, lang: str = "th"
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    result, _status = align_with_status(lines, emissions, lang)
    return result


_align_cache: dict[tuple, tuple[Any, str]] = {}


def align_for_video(
    video_id: str, lines: list[dict[str, Any]], emissions=None, lang: str | None = None
):
    """align_with_status, cached per (video, lyric lines): subtitle building may ask twice
    (lyric verification, then timing). lang: the model that listened (default: the
    song's language)."""
    lang = lang or language_of(video_id)
    key = (video_id, lang, tuple((ln.get("text") or "", ln.get("start_ms")) for ln in lines))
    if key not in _align_cache:
        if emissions is None:
            emissions = load_emissions(video_id, lang)
        if emissions is None:
            return None, "no_audio"
        if len(_align_cache) > 64:
            _align_cache.clear()
        _align_cache[key] = align_with_status(lines, emissions, lang)
    return _align_cache[key]


def _no_fit_status(E, blank: int, vocab: dict[str, int], chains, found: int, thai_lines: int) -> str:
    """Too few lines found to time them. Is it the wrong song, or just hard to hear?

    Measured: lyrics of another song match ~4% of lines; right lyrics under heavy vocal
    effects still match ~25%, normal songs 44-96%. Only call it the wrong song when the
    model clearly hears plenty of Thai and almost none of it is these lyrics.
    """
    import numpy as np

    heard = E.argmax(axis=1)
    delim = vocab.get("|", -1)
    n_heard = int(np.sum((heard[1:] != heard[:-1]) & (heard[1:] != blank) & (heard[1:] != delim)))
    lyric_chars = sum(len(c) for c in chains)
    clear = n_heard >= max(HEARD_MIN_CHARS, int(lyric_chars * HEARD_MIN_SHARE))
    if clear and found < max(1, thai_lines * WRONG_SONG_FOUND_FRACTION):
        return "no_match"
    return "weak"


def align_with_status(
    lines: list[dict[str, Any]], emissions, lang: str = "th"
) -> tuple[tuple[list[dict[str, Any]], dict[str, Any]] | None, str]:
    """Like align_lines_ctc, plus why: "ok"; "partial" (timed from fewer lines that agree
    with each other); "not_thai" (can't judge these lyrics); "weak"
    (the right lyrics, probably, but too little is clearly heard to time them); or
    "no_match" (Thai lyrics the singer is not singing: the wrong song)."""
    """Work out which lyric line is being sung when, from the audio.

    MVs often don't follow the lyric file: skits and intros, skipped verses, extra or
    reordered choruses. So instead of forcing the file's order onto the audio, every line
    is searched for across the whole song (it may be found several times), then the best
    set of non-overlapping matches is chosen, preferring the file's order but allowing
    skips, repeats and reordering. Chosen lines get start/end from the audio and a
    per-character `sweep` (timing "ctc"); short gaps between found lines are filled with
    the file's in-between lines for the loudness refiner. Returns None when too little of
    the lyrics can be found (different song, non-Thai lyrics).
    """
    import numpy as np

    vocab = get_vocab(lang)
    blank = _blank_of(vocab)
    if blank is None or not lines or emissions is None or len(emissions) < 50:
        return None, "not_thai"
    lines = _split_joined_lines(lines)

    # Distinct line texts -> token chains.
    texts: list[str] = []
    chain_of_line: list[int | None] = []
    chain_pos: list[list[int]] = []
    chains: list[list[int]] = []
    for ln in lines:
        text = ln.get("text") or ""
        toks, pos = _line_tokens(text, vocab)
        if len(toks) < SPOT_MIN_TOKENS:
            chain_of_line.append(None)
            continue
        if text in texts:
            chain_of_line.append(texts.index(text))
            continue
        texts.append(text)
        chains.append(toks)
        chain_pos.append(pos)
        chain_of_line.append(len(chains) - 1)
    thai_lines = sum(1 for c in chain_of_line if c is not None)
    if thai_lines < max(4, len(lines) // 3):
        return None, "not_thai"

    E = np.asarray(emissions, dtype=np.float32)
    # Each frame inside a line costs a little, so a match can't stretch across a long
    # silence for free.
    norm = E - E.max(axis=1, keepdims=True) - SPOT_FRAME_COST
    T = len(norm)
    lab, can_skip, is_first, _chain, last_idx = _spot_lines(norm, chains)
    lab = np.where(lab < 0, blank, lab)
    S = len(lab)
    neg = np.float32(-1e9)
    # A chain's first blank state (k == 0) is never used: lines start on their first token.
    unused = np.zeros(S, dtype=bool)
    start_of_chain = np.concatenate(([0], (last_idx + 2)[:-1]))
    unused[start_of_chain] = True
    no_step = unused.copy()
    no_step[start_of_chain] = True  # can't step into a chain from the previous one
    no_step[np.minimum(start_of_chain + 1, S - 1)] = True  # first token: fresh start only

    alpha = np.full(S, neg, dtype=np.float32)
    start = np.zeros(S, dtype=np.int32)
    end_score = np.full((T, len(chains)), neg, dtype=np.float32)
    end_start = np.zeros((T, len(chains)), dtype=np.int32)
    idx = np.arange(S)
    for t in range(T):
        stay, stay_s = alpha, start
        step = np.concatenate(([neg], alpha[:-1]))
        step_s = np.concatenate(([0], start[:-1]))
        step = np.where(no_step, neg, step)
        jump = np.where(can_skip, np.concatenate(([neg, neg], alpha[:-2])), neg)
        jump_s = np.concatenate(([0, 0], start[:-2]))
        cand = np.stack([stay, step, jump])
        k = cand.argmax(axis=0)
        best = cand[k, idx]
        best_s = np.stack([stay_s, step_s, jump_s])[k, idx]
        fresh = is_first & (best < 0)  # start the line here (score 0) if better
        best = np.where(fresh, 0, best)
        best_s = np.where(fresh, t, best_s)
        alpha = np.where(unused, neg, best + norm[t, lab]).astype(np.float32)
        start = best_s.astype(np.int32)
        end_score[t] = alpha[last_idx]
        end_start[t] = start[last_idx]

    # Candidate occurrences per line: per-token cost close to a perfect match.
    n_tok = np.array([len(c) for c in chains], dtype=np.float32)
    per_tok = end_score / n_tok[None, :]
    occ: list[tuple[int, int, int, float]] = []  # (chain, start_frame, end_frame, per_tok)
    for c in range(len(chains)):
        col = per_tok[:, c]
        order = np.argsort(-col)
        taken: list[tuple[int, int]] = []
        for t in order[:400]:
            q = float(col[t])
            if q < SPOT_MIN_PER_TOKEN:
                break
            s = int(end_start[t, c])
            if t - s < len(chains[c]) // 2 or t - s > len(chains[c]) * MAX_FRAMES_PER_TOKEN + 50:
                continue  # implausibly fast / slow for this many characters
            if any(not (t < a or s > b) for a, b in taken):
                continue
            taken.append((s, int(t)))
            # The model must actually hear most of the line's characters somewhere in the
            # span; a low path cost alone also happens in group singing it can't make out.
            a0, b0 = max(0, s - 3), min(T, int(t) + 4)
            fa = _forced_align(E[a0:b0], chains[c], blank)
            if fa is None:
                continue
            heard = E[a0:b0].argmax(axis=1)
            hit = float(
                np.mean([np.any(heard[f : l + 1] == tk) for f, l, tk in zip(fa[0], fa[1], chains[c])])
            )
            if hit >= SPOT_MIN_HEARD:
                occ.append((c, s, int(t), q))
    if not occ:
        return None, _no_fit_status(E, blank, vocab, chains, 0, thai_lines)

    # Line indices each chain stands for (a repeated chorus text appears several times).
    lines_of_chain: dict[int, list[int]] = {}
    for i, c in enumerate(chain_of_line):
        if c is not None:
            lines_of_chain.setdefault(c, []).append(i)

    # Choose non-overlapping occurrences maximising match quality, preferring file order.
    nodes = [
        (s, e, i, n_tok[c] * (q - SPOT_MIN_PER_TOKEN), c)
        for c, s, e, q in occ
        for i in lines_of_chain[c]
    ]
    nodes.sort(key=lambda x: (x[1], x[0]))
    # Vectorised over predecessors: songs with many repeated lines give thousands of
    # nodes, and a pure-Python double loop over them took minutes.
    best_val = np.zeros(len(nodes))
    prev = np.full(len(nodes), -1)
    ends = np.array([n[1] for n in nodes])
    line_of = np.array([n[2] for n in nodes])
    for a, (s, e, i, w, _c) in enumerate(nodes):
        best_val[a] = w
        # nodes are sorted by end, so every b < hi ends early enough to precede a
        hi = int(np.searchsorted(ends, s + SPOT_OVERLAP_FRAMES, side="right"))
        hi = min(hi, a)
        if hi <= 0:
            continue
        j = line_of[:hi]
        bonus = np.where(
            j + 1 == i,
            ORDER_NEXT_BONUS,
            np.where(j < i, ORDER_FWD_BONUS, ORDER_BACK_PENALTY),
        )
        v = best_val[:hi] + w + bonus
        b = int(np.argmax(v))
        if v[b] > best_val[a]:
            best_val[a] = v[b]
            prev[a] = b
    a = int(np.argmax(best_val))
    chosen = []
    while a >= 0:
        chosen.append(nodes[a])
        a = int(prev[a])
    chosen.reverse()

    found_lines = {n[2] for n in chosen}
    anchors_only = len(found_lines) < max(3, int(thai_lines * MIN_FOUND_FRACTION))
    min_anchors = max(ANCHOR_MIN_LINES, int(thai_lines * ANCHOR_MIN_FOUND_FRACTION))
    if anchors_only and len(found_lines) < min_anchors:
        return None, _no_fit_status(E, blank, vocab, chains, len(found_lines), thai_lines)

    # Character timing inside each chosen match.
    out: list[dict[str, Any]] = []
    for k, (s, e, i, _w, c) in enumerate(chosen):
        a0, b0 = max(0, s - 5), min(T, e + 6)
        res = _forced_align(E[a0:b0], chains[c], blank)
        if res is None:
            continue
        first, last, _conf = res
        ln = lines[i]
        text = ln.get("text") or ""
        width = _char_widths(text)
        total = max(1.0, sum(width))
        knots: list[list[float]] = []
        for j, ci in enumerate(chain_pos[c]):
            if width[ci] == 0:
                continue
            t_ms = (a0 + int(first[j])) * FRAME_MS
            if knots and t_ms <= knots[-1][0]:
                t_ms = knots[-1][0] + 1
            knots.append([t_ms, round(sum(width[:ci]) / total, 4)])
        # A free start can let the first characters stretch back over silence/bleed
        # (seconds of nothing, then the rest of the line): start where the singing does.
        cut = 0
        for j in range(1, len(knots)):
            if knots[j][1] > 0.4:
                break
            if knots[j][0] - knots[j - 1][0] > NEAR_MAX_GAP_MS:
                cut = j
        knots = knots[cut:]
        if not knots:
            continue
        sung_end = max((a0 + int(last[-1]) + 1) * FRAME_MS, knots[-1][0] + FRAME_MS)
        # Mixed-language lines (e.g. Thai + trailing English words dropped from Thai vocab):
        # don't snap sweep to 1.0 at the last Thai char; extend across the trailing words.
        last_frac = knots[-1][1]
        if last_frac < 0.85 and len(knots) >= 2:
            matched_dur = max(400, sung_end - knots[0][0])
            tail_frac = 1.0 - last_frac
            tail_ms = max(400, min(4000, int(matched_dur * tail_frac / max(0.2, last_frac))))
            knots.append([sung_end, round(min(0.95, last_frac + 0.04), 4)])
            final_end = sung_end + tail_ms
            knots.append([final_end, 1.0])
        else:
            final_end = sung_end
            knots.append([sung_end, 1.0])
        knots[0][1] = 0.0
        out.append(
            {
                **ln,
                "start_ms": knots[0][0],
                "end_ms": final_end + LINE_HOLD_MS,
                "sweep": knots,
                "timing": "ctc",
                "words": [],
                "lrc_index": i,
            }
        )

    if anchors_only:
        out = _consistent_anchors(out, lines)
        if len({ln["lrc_index"] for ln in out}) < min_anchors:
            return None, _no_fit_status(E, blank, vocab, chains, len(found_lines), thai_lines)
        found_lines = {ln["lrc_index"] for ln in out}

    # Lines the audio didn't settle (shouts, group singing, a garbled part) still show in
    # file order between found lines, moved like their neighbours (file time + shift).
    filled: list[dict[str, Any]] = []

    def placed(li: int, shift: float) -> dict[str, Any]:
        ln = lines[li]
        return {
            **ln,
            "start_ms": max(0, int(ln["start_ms"] + shift)),
            "end_ms": max(0, int(ln["end_ms"] + shift)),
            "lrc_index": li,
        }

    def shift_of(ln: dict[str, Any]) -> int:
        return ln["start_ms"] - lines[ln["lrc_index"]]["start_ms"]

    # A first match that comes later in the file than the line found after it, at a very
    # different offset, is a word that fit by chance (a spoken intro, a skit): it must not
    # pull the lines before it into the intro.
    while (
        len(out) >= 2
        and out[0]["lrc_index"] > out[1]["lrc_index"]
        and abs(shift_of(out[0]) - shift_of(out[1])) > ANCHOR_SHIFT_TOL_MS
    ):
        out.pop(0)
    if out:
        for li in range(0, out[0]["lrc_index"]):  # before the first found line
            if lines[li]["start_ms"] + shift_of(out[0]) < 0:
                continue  # would start before the song does
            cand = placed(li, shift_of(out[0]))
            if cand["start_ms"] < out[0]["start_ms"]:
                filled.append(cand)
    for k, cur in enumerate(out):
        if filled and k > 0:
            prv = out[k - 1]
            pi, ci_ = prv["lrc_index"], cur["lrc_index"]
            # Only when the gap leaves each missing line time to be sung: a short gap
            # with many lines between means the singer skipped ahead (another chorus),
            # and squeezing them in would flash a jumble of lines.
            # Fast songs have short lines: compare with the file's own gap as well.
            audio_gap = cur["start_ms"] - prv["start_ms"]
            file_gap = lines[ci_]["start_ms"] - lines[pi]["start_ms"]
            ratio = audio_gap / file_gap if file_gap > 0 else 0.0
            if pi < ci_ - 1 and (
                ratio >= FILL_MIN_RATIO or audio_gap / (ci_ - pi) >= MIN_FILL_LINE_MS
            ):
                s0, s1 = shift_of(prv), shift_of(cur)
                # Much shorter or longer than in the file: the MV cut or added something
                # (a scene, a stop) somewhere in between. Lines keep the timing of the
                # nearer found line instead of being stretched across it.
                step = abs(ratio - 1) > FILL_STEP_RATIO
                for li in range(pi + 1, ci_):
                    if step:
                        into = lines[li]["start_ms"] - lines[pi]["start_ms"]
                        shift = s0 if into <= file_gap / 2 else s1
                    else:
                        w = (li - pi) / (ci_ - pi)
                        shift = s0 * (1 - w) + s1 * w
                    cand = placed(li, shift)
                    if prv["start_ms"] < cand["start_ms"] < cur["start_ms"]:
                        filled.append(cand)
        filled.append(cur)
    if out:
        last = out[-1]
        for li in range(last["lrc_index"] + 1, len(lines)):  # after the last found line
            cand = placed(li, shift_of(last))
            if cand["start_ms"] > last["start_ms"] and cand["start_ms"] < T * FRAME_MS:
                filled.append(cand)
    filled.sort(key=lambda ln: ln["start_ms"])

    # Ordered, non-overlapping; a line stays up until the next unless a long break follows.
    for k in range(len(filled) - 1):
        cur, nxt = filled[k], filled[k + 1]
        if cur["end_ms"] > nxt["start_ms"] or nxt["start_ms"] - cur["end_ms"] < 1500:
            cur["end_ms"] = nxt["start_ms"]
        if cur.get("sweep") and cur["sweep"][-1][0] > nxt["start_ms"]:
            cur["sweep"] = [kn for kn in cur["sweep"] if kn[0] < nxt["start_ms"]]
            cur["sweep"].append([nxt["start_ms"], 1.0])
    for ln in filled:
        ln.pop("lrc_index", None)

    info = {
        "lines": len([ln for ln in filled if ln.get("timing") == "ctc"]),
        "of": len(lines),
        "skipped": len(lines) - len(found_lines),
        "shown": len(filled),
    }
    # "partial": timed from a few lines that agree, not most of them; better than the
    # file's own timing, but not proof enough to prefer these lyrics over other sources.
    return (filled, info), ("partial" if anchors_only else "ok")


# --- Line by line, near where each line already is (live recordings) -----------------
# Searching the whole song needs strict matches, or a chorus fits wherever it is
# repeated. A concert recording (crowd, hall echo, the crowd singing the chorus) rarely
# passes that, and then every line kept the loudness timing. With a guide (lines already
# placed by loudness), each line is looked for only a few seconds around where it should
# be, in file order, so weaker matches are safe. A line found re-anchors the next one;
# a line not heard moves with its found neighbours, so one miss doesn't carry on.
NEAR_WINDOW_MS = 8000  # look this far before / after where the line is expected
NEAR_MIN_PER_TOKEN = -5.5
NEAR_MIN_HEARD = 0.3
NEAR_MAX_FRAMES_PER_TOKEN = 15  # 0.3 s per character (+1 s): slower is not this line
NEAR_MIN_FOUND = 4
NEAR_MIN_FOUND_FRACTION = 0.25
NEAR_MAX_GAP_MS = 1500  # a line's first characters this far ahead of the rest: not sung there


def _best_match_in(norm, E, toks: list[int], blank: int, a: int, b: int):
    """Best match of one line starting and ending anywhere in frames [a, b).
    Returns (per-token score, start, end, heard share) or None."""
    import numpy as np

    n = len(toks)
    lab = np.full(2 * n + 1, blank)
    lab[1::2] = toks
    S = len(lab)
    neg = np.float32(-1e9)
    tk = np.asarray(toks)
    can_skip = np.zeros(S, dtype=bool)
    can_skip[3::2] = tk[1:] != tk[:-1]
    idx = np.arange(S)
    alpha = np.full(S, neg, dtype=np.float32)
    start = np.zeros(S, dtype=np.int64)
    max_len = n * NEAR_MAX_FRAMES_PER_TOKEN + 50
    best = (float(neg), 0, 0)
    for t in range(a, b):
        step = np.concatenate(([neg], alpha[:-1]))
        step_s = np.concatenate(([0], start[:-1]))
        jump = np.where(can_skip, np.concatenate(([neg, neg], alpha[:-2])), neg)
        jump_s = np.concatenate(([0, 0], start[:-2]))
        cand = np.stack([alpha, step, jump])
        k = cand.argmax(axis=0)
        v = cand[k, idx]
        st = np.stack([start, step_s, jump_s])[k, idx]
        if v[1] < 0:  # start the line here
            v[1] = 0
            st[1] = t
        alpha = (v + norm[t, lab]).astype(np.float32)
        start = st
        e_state = S - 1 if alpha[S - 1] >= alpha[S - 2] else S - 2
        length = t - int(start[e_state])
        if n // 2 <= length <= max_len and alpha[e_state] > best[0]:
            best = (float(alpha[e_state]), int(start[e_state]), t)
    score, s, e = best
    if score <= neg / 2:
        return None
    fa = _forced_align(E[s : e + 1], toks, blank)
    if fa is None:
        return None
    heard = E[s : e + 1].argmax(axis=1)
    hit = float(np.mean([np.any(heard[f : l + 1] == tk_) for f, l, tk_ in zip(fa[0], fa[1], toks)]))
    return score / n, s, e, hit


def align_near(
    lines: list[dict[str, Any]], emissions, lang: str = "th"
) -> tuple[list[dict[str, Any]], dict[str, Any]] | None:
    """Re-time lines already roughly placed (by loudness), each looked for near its place.

    Found lines get timing "ctc" and a per-character sweep; the rest are moved by the
    shift of the found lines around them (interpolated) and left to the loudness refiner.
    None when too few lines are heard to trust it.
    """
    import numpy as np

    vocab = get_vocab(lang)
    blank = _blank_of(vocab)
    if blank is None or not lines or emissions is None or len(emissions) < 50:
        return None
    E = np.asarray(emissions, dtype=np.float32)
    T = len(E)
    norm = E - E.max(axis=1, keepdims=True) - SPOT_FRAME_COST
    win = NEAR_WINDOW_MS // FRAME_MS

    shift = 0  # ms: where the singer is compared with the guide, from the last line found
    min_start = 0  # frame: lines stay in file order
    found: dict[int, dict[str, Any]] = {}
    usable = 0
    for i, ln in enumerate(lines):
        toks, pos = _line_tokens(ln.get("text") or "", vocab)
        if len(toks) < 3:
            continue
        usable += 1
        g = (ln["start_ms"] + shift) // FRAME_MS
        a = max(min_start, g - win)
        b = min(T, g + win + len(toks) * NEAR_MAX_FRAMES_PER_TOKEN)
        if b - a < len(toks):
            continue
        m = _best_match_in(norm, E, toks, blank, a, b)
        if not m:
            continue
        q, s, e, hit = m
        if q < NEAR_MIN_PER_TOKEN or hit < NEAR_MIN_HEARD:
            continue
        a0, b0 = max(0, s - 5), min(T, e + 6)  # a little room, as the strict pass gives
        res = _forced_align(E[a0:b0], toks, blank)
        if res is None:
            continue
        first, last, _conf = res
        text = ln.get("text") or ""
        width = _char_widths(text)
        total = max(1.0, sum(width))
        knots: list[list[float]] = []
        for j, ci in enumerate(pos):
            if width[ci] == 0:
                continue
            t_ms = (a0 + int(first[j])) * FRAME_MS
            if knots and t_ms <= knots[-1][0]:
                t_ms = knots[-1][0] + 1
            knots.append([t_ms, round(sum(width[:ci]) / total, 4)])
        # A free start lets the first characters stretch back over silence (nothing heard
        # for seconds, then the rest of the line): start where the singing does.
        cut = 0
        for j in range(1, len(knots)):
            if knots[j][1] > 0.4:
                break
            if knots[j][0] - knots[j - 1][0] > NEAR_MAX_GAP_MS:
                cut = j
        knots = knots[cut:]
        if not knots:
            continue
        sung_end = max((a0 + int(last[-1]) + 1) * FRAME_MS, knots[-1][0] + FRAME_MS)
        knots.append([sung_end, 1.0])
        knots[0][1] = 0.0
        found[i] = {
            **ln,
            "start_ms": int(knots[0][0]),
            "end_ms": int(sung_end + LINE_HOLD_MS),
            "sweep": knots,
            "timing": "ctc",
            "words": [],
        }
        shift = found[i]["start_ms"] - ln["start_ms"]
        min_start = s + (e - s) // 2  # the next line starts after this one is half sung

    if len(found) < max(NEAR_MIN_FOUND, int(usable * NEAR_MIN_FOUND_FRACTION)):
        return None

    # Lines not heard: moved like the found lines around them.
    keys = sorted(found)
    shifts = {k: found[k]["start_ms"] - lines[k]["start_ms"] for k in keys}
    out: list[dict[str, Any]] = []
    for i, ln in enumerate(lines):
        if i in found:
            out.append(found[i])
            continue
        before = [k for k in keys if k < i]
        after = [k for k in keys if k > i]
        if before and after:
            k0, k1 = before[-1], after[0]
            t0, t1 = lines[k0]["start_ms"], lines[k1]["start_ms"]
            f = (ln["start_ms"] - t0) / (t1 - t0) if t1 > t0 else 0.5
            sh = shifts[k0] + (shifts[k1] - shifts[k0]) * min(1.0, max(0.0, f))
        else:
            sh = shifts[(before or after)[-1 if before else 0]]
        out.append(
            {
                **ln,
                "start_ms": max(0, int(ln["start_ms"] + sh)),
                "end_ms": max(0, int(ln["end_ms"] + sh)),
            }
        )
    # Lines not heard can't land on top of found ones: keep file order, no overlaps.
    for k in range(1, len(out)):
        if out[k]["start_ms"] < out[k - 1]["start_ms"]:
            if out[k].get("timing") == "ctc":
                out[k - 1] = {**out[k - 1], "start_ms": max(0, out[k]["start_ms"] - MIN_FILL_LINE_MS)}
            else:
                out[k] = {**out[k], "start_ms": out[k - 1]["start_ms"] + MIN_FILL_LINE_MS}
    for k in range(len(out) - 1):
        cur, nxt = out[k], out[k + 1]
        if cur["end_ms"] > nxt["start_ms"] or nxt["start_ms"] - cur["end_ms"] < 1500:
            cur["end_ms"] = nxt["start_ms"]
        if cur.get("sweep") and cur["sweep"][-1][0] > nxt["start_ms"]:
            cur["sweep"] = [kn for kn in cur["sweep"] if kn[0] < nxt["start_ms"]] + [[nxt["start_ms"], 1.0]]
    out = [ln for ln in out if ln["end_ms"] > ln["start_ms"]]
    return out, {"lines": len(found), "of": len(lines), "near": True, "shown": len(out)}


_near_cache: dict[tuple, Any] = {}


def align_near_for_video(video_id: str, lines: list[dict[str, Any]], emissions=None, lang: str | None = None):
    """align_near, cached per (video, lines)."""
    lang = lang or language_of(video_id)
    key = (video_id, lang, tuple((ln.get("text") or "", ln.get("start_ms")) for ln in lines))
    if key not in _near_cache:
        if emissions is None:
            emissions = load_emissions(video_id, lang)
        if emissions is None:
            return None
        if len(_near_cache) > 64:
            _near_cache.clear()
        _near_cache[key] = align_near(lines, emissions, lang)
    return _near_cache[key]
