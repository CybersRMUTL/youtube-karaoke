---
name: karaoke-system-dev
description: >-
  Development, debugging, and audio/lyrics architecture guide for the YouTube Karaoke System.
  Use when adding features, fixing Web Audio DSP (vocal cut, EQ, pitch shift, enhancer),
  updating playlists, listen mode, guest queue permissions, LRCLIB subtitle matching,
  or running tests in this repository.
---

# YouTube Karaoke System — Development & Architecture Skill

## 1. Processing Split (Server vs. Stage Client)
- **Server (`app/`)**:
  - `youtube_service.py`: `yt-dlp` search, MP4 stream caching (`.cache/`), subtitle extraction.
  - `lyrics_service.py`: LRC parsing, LRCLIB search/ranking, auto-offset calculation.
  - `ai_vocal_service.py`: CPU-bound ONNX vocal separation (`UVR-MDX-NET-Inst_HQ_3.onnx`) via `audio-separator` + `audioread` + `ffmpeg`, serialized by `_ai_semaphore`.
  - `playlist_service.py`: Persistent atomic JSON playlists in `.cache/playlists.json` (persisted via Docker volume `karaoke_cache`).
  - `state_manager.py`: In-memory room state, queue, playback, audio FX, listen mode, WebSocket broadcast.
- **Stage Client (`static/stage.js`, `static/pitch-shifter-worklet.js`)**:
  - All real-time audio DSP runs in the browser's Web Audio API: vocal-cut fallback, AI instrumental crossfade, `AudioWorklet` pitch shifter, 5-band EQ, Audio Enhancer, and safety peak limiter.
- **Remote Clients (`static/control.js`, `static/join.js`)**:
  - Thin HTTP/WebSocket controllers; no heavy audio processing.

## 2. Critical Design Rules & Pitfalls

### Audio DSP (`static/stage.js`, `app/state_manager.py`)
- **Zero-Phase-Mismatch Vocal Cut Fallback**: Never subtract a Biquad-filtered center signal from an unfiltered L/R signal (creates hollow comb-filtering). Use pure `(L - R) * 0.5` / `(R - L) * 0.5` plus `LP_160Hz((L + R) * 0.5)` for mono bass, and keep `safetyLimiter` before `audioCtx.destination` to prevent clipping.
- **Tight Bass EQ**: Do not boost `230Hz` on bass presets (causes boomy bloat). Boost `60Hz` and cut `230Hz` (`-2` to `-3 dB`), e.g. `bass: [5, -2, 0, 1, 2]`, `edm: [6, -3, 0, 2, 3]`.
- **Enhancer Makeup Gain**: Keep `enhancerMakeupGain` (`1.25x`) after `DynamicsCompressor` (`threshold: -14`, `ratio: 2.0`) so enhanced mode never attenuates vocals.
- **Pitch Shift Range**: Validated to `-10`..`+10` semitones across `app/main.py`, `app/state_manager.py`, and `static/control.js` (`pitch-shifter-worklet.js` supports `±12`).

### Listen Mode vs. Subtitles
- **`listen_mode` (`🎧 ฟังเพลง`)**: Controls audio & karaoke-UX only (forces `vocal_cut=False`, `pitch_semitones=0`, `audio_enhance=True`, switches `karaoke`/`bass` EQ to `flat` while saving/restoring karaoke FX, skips auto-score and background AI separation).
- **Subtitles (`ซับ: เปิด/ปิด`)**: Controlled independently by `lyrics.mode` (`auto` / `always` / `off`). Never let `listen_mode` hide subtitles behind the user's back.

### AI Vocal Separation (`app/ai_vocal_service.py`)
- `audio-separator` requires `audioread` at runtime (`requirements.txt`). `is_ai_available()` must verify both `audio_separator` and `audioread`.
- Log exceptions in `trigger_ai_separation()` instead of swallowing silently.

### LRCLIB Lyrics Matching (`app/lyrics_service.py`, `app/youtube_service.py`)
- Always pass `target_artist` (YouTube `channel`/`uploader`) into `search_lrclib()` and rank by `title_score + 0.5 * artist_score` so same-title songs by different artists do not collide.
- Surface `duration_diff` when `duration_match == "mismatch"` so the Host knows to tap-sync (`ท่อนแรกเริ่มตรงนี้`) or pick another LRC candidate.

### Guest Queue Permissions (`app/main.py`, `static/join.js`)
- Guests may reorder (`POST /api/queue/{queue_id}/reorder`) and delete (`DELETE /api/queue/{queue_id}?is_guest=true&requested_by=...`) **only** their own queued songs when `guest_requests_enabled` is true.

### Controller Layout (`static/control.css`)
- Desktop `.layout` must use `grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 0.92fr)` with `min-inline-size: 0` on `.search-panel`, `.queue-panel`, `.deck-column`, and `.tabpanel` so long search results never push `.deck-column` off-screen.
- Keep `.song-row` compact (2-line `.song-info` + `.song-bottom` with single-line ellipsis title and `margin-left: auto` `.row-actions`).

## 3. Verification Checklist
1. Run Python tests (note: `tests/test_api.py` mocks `prefetch_media` and `trigger_ai_separation` so tests never block on network/ONNX downloads):
   ```bash
   .venv/bin/pytest -q
   ```
2. Verify JavaScript syntax for all modified frontend modules:
   ```bash
   node --check static/control.js && node --check static/stage.js && node --check static/join.js
   ```
