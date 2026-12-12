---
name: karaoke-system-dev
description: >-
  Development, debugging, and audio/lyrics architecture guide for the YouTube Karaoke System.
  Use when adding features, fixing Web Audio DSP (vocal cut, EQ, pitch shift, enhancer),
  updating playlists, listen mode, the "reduce vocals" guide mode, AI chunked vocal
  separation, guest queue permissions, LRCLIB subtitle matching, lyric timing/highlight,
  the Now Playing controls, or running tests in this repository.
---

# YouTube Karaoke System — Development & Architecture Skill

## 1. Processing Split (Server vs. Stage Client)
- **Server (`app/`)**:
  - `youtube_service.py`: `yt-dlp` search, MP4 stream caching (`.cache/`), subtitle track choice and extraction, `get_subtitles()` (cached; `invalidate_subtitles(vid)` when the AI finishes).
  - `lyrics_service.py`: LRC parsing, LRCLIB search/ranking, auto-offset, section alignment (`align_lines_to_vocals`) and per-line refinement (`refine_lines_with_vocals`).
  - `ai_vocal_service.py`: progressive, chunked ONNX vocal separation (`UVR-MDX-NET-Inst_HQ_3.onnx`) via `audio-separator` `separate_numpy` + `audioread` + `ffmpeg`, one asyncio worker.
  - `playlist_service.py`: Persistent atomic JSON playlists in `.cache/playlists.json` (persisted via Docker volume `karaoke_cache`).
  - `state_manager.py`: In-memory room state, queue, playback, audio FX, listen mode, WebSocket broadcast.
- **Stage Client (`static/stage.js`, `static/pitch-shifter-worklet.js`)**:
  - All real-time audio DSP runs in the browser's Web Audio API: vocal-cut fallback, AI chunk player (instrumental + vocal stems), guide-vocal chorus chain, `AudioWorklet` pitch shifter, 5-band EQ, Audio Enhancer, and safety peak limiter.
  - Lyrics overlay: `computeLineSweepProgress()` uses a line's server `sweep` curve first, then `words`, then a linear start→end sweep.
- **Remote Clients (`static/control.js`, `static/join.js`)**:
  - Thin HTTP/WebSocket controllers; no heavy audio processing.

## 2. Critical Design Rules & Pitfalls

### Audio DSP (`static/stage.js`, `app/state_manager.py`)
- **Zero-Phase-Mismatch Vocal Cut Fallback**: Never subtract a Biquad-filtered center signal from an unfiltered L/R signal (creates hollow comb-filtering). Use pure `(L - R) * 0.5` / `(R - L) * 0.5` plus `LP_160Hz((L + R) * 0.5)` for mono bass, and keep `safetyLimiter` before `audioCtx.destination` to prevent clipping.
- **Tight Bass EQ**: Do not boost `230Hz` on bass presets (causes boomy bloat). Boost `60Hz` and cut `230Hz` (`-2` to `-3 dB`), e.g. `bass: [5, -2, 0, 1, 2]`, `edm: [6, -3, 0, 2, 3]`.
- **Enhancer Makeup Gain**: Keep `enhancerMakeupGain` (`1.25x`) after `DynamicsCompressor` (`threshold: -14`, `ratio: 2.0`) so enhanced mode never attenuates vocals.
- **Pitch Shift Range**: Validated to `-10`..`+10` semitones across `app/main.py`, `app/state_manager.py`, and `static/control.js` (`pitch-shifter-worklet.js` supports `±12`).

### Listen Mode vs. Subtitles vs. EQ
- **`listen_mode` (`🎧 ฟังเพลง`)**: Controls audio & karaoke-UX only. It forces `vocal_cut=False`, `guide_vocal=False`, `pitch_semitones=0`, `audio_enhance=True`, saving/restoring only pitch and enhance. Turning vocal cut or guide on clears listen mode.
- **EQ is never touched by listen mode**: it keeps whatever the main system/Host set (`_apply_listen_mode_locked` must not save, change or restore EQ). The user asked for this explicitly.
- **Subtitles (`ซับ: เปิด/ปิด`)**: Controlled independently by `lyrics.mode` (`auto` / `always` / `off`). Never let `listen_mode` hide subtitles (the Stage once had a `!listenMode` condition on the lyrics overlay; keep it out).

### "Reduce vocals" guide mode (`🎙 ลดเสียงร้อง`)
- State: `audio_fx.guide_vocal` + `audio_fx.guide_vocal_level` (gain relative to the original singer: default `0.6`, range `0..1.5` in `AudioFxPayload` and `state_manager`; slider `0.1..1.5`).
- Mutually exclusive with full vocal cut in the UI. `guide_vocal=True` implies `vocal_cut=True` (AI instrumental is used); `vocal_cut=False` turns the guide off. Control sends `{vocal_cut:true, guide_vocal:false}` for full cut and `{guide_vocal:true}` for guide.
- Stage: the AI vocal stem of each chunk plays in sync with its instrumental into `buildGuideVocalChain()`: highpass 140 Hz, lowpass 9 kHz, direct 0.9, two LFO-modulated chorus voices (0.3 each, panned ±0.6), reverb 0.22 → `guideVocalOut` → `fxBus`. Because it goes into `fxBus`, pitch shift and EQ apply to it. Before AI covers a section, a little of the original mix is let through instead.
- Control: the level slider lives in Now Playing under the mode buttons (`#guide-level-row`, hidden unless guide is on), shows a percentage, sends updates live while dragging (throttled 150 ms) and ignores server echoes during a drag.

### AI Vocal Separation (`app/ai_vocal_service.py`)
- `audio-separator` requires `audioread` at runtime (`requirements.txt`). `is_ai_available()` must verify both `audio_separator` and `audioread`.
- Log exceptions in `trigger_ai_separation()` instead of swallowing silently.
- **Speed**: on macOS use the ONNX Runtime CoreML provider in **MLProgram** format with `MLComputeUnits: ALL` (`_onnx_providers()`), about 3x faster than CPU. The library's default CoreML (NeuralNetwork format) is slower than CPU. `warm_up()` loads the model at startup (`KARAOKE_SKIP_AI_WARMUP=1` skips it).
- **Progressive chunks** so vocal cut starts within seconds: chunk lengths 10 s, 20 s, then 30 s, with 3 s context each side. Each chunk is trimmed sample-accurately with an 80 ms crossfade tail. Output goes to `.cache/{id}.ai/chunk_NNN.flac` (stereo instrumental) and `chunk_NNN.vocals.flac` (mono vocal). The manifest is `version: 2`; bump `MANIFEST_VERSION` when the on-disk format changes.
- **Scheduling**: one worker; the song on stage has priority from its playhead (`set_priority_provider(state.current_playhead)`). A chunk that would finish too late is skipped, based on an EMA of processing seconds per audio second.
- **Events / API**: `ai_chunk_ready` per chunk and `ai_vocal_ready` at the end, which writes `.cache/{id}.vocal.json` (100 ms activity map) and invalidates subtitles. Chunks are served at `GET /api/instrumental/{id}/chunk/{index}?stem=inst|vocals`. Every trigger goes through `_queue_ai(vid)` in `main.py`.
- **Stage chunk player**: each chunk is an `AudioBufferSourceNode` scheduled at the seam with a crossfade. It follows `playbackRate` and resyncs when drift against `videoEl.currentTime` exceeds 0.12 s. Where no chunk is ready it falls back to the DSP vocal cut. Debug at `/stage?debug=1` (`document.body.dataset.aiDebug`), because `stage.js` is a module and its globals aren't reachable from the console.
- `remove_ai_cache()` must delete the `.ai` dir, `vocal.json`, `vocal20.json` and the legacy `.inst.mp3`.

### LRCLIB Lyrics Matching (`app/lyrics_service.py`, `app/youtube_service.py`)
- Always pass `target_artist` (YouTube `channel`/`uploader`) into `search_lrclib()` and rank by `title_score + 0.5 * artist_score` so same-title songs by different artists do not collide.
- Surface `duration_diff` when `duration_match == "mismatch"` so the Host knows to tap-sync (`ท่อนแรกเริ่มตรงนี้`) or pick another LRC candidate.

### Subtitle Track Choice (`_pick_subtitle_track`)
- Use the video's **original language**: the `<lang>-orig` ASR key, else `info["language"]`, matched by base code (`en-US` → `en`). When the original language is known, pick only manual/auto tracks in it. Return `None` rather than a machine translation (this once picked Japanese subs for Hotel California). An explicitly requested `lang` still wins.

### Lyric Timing & Highlight (aim: match the singer as closely as possible)
Two passes, both needing a finished AI separation:
1. **Section alignment** (`align_lines_to_vocals`, LRCLIB only, 100 ms map). One global tempo scale (0.80–1.30) plus a shift per vocal section (DP). It fixes releases of different length or tempo, e.g. ไก่จ๋า: YouTube clip ~1.25x longer than the LRC.
2. **Per-line refinement** (`refine_lines_with_vocals`, every source, applied centrally in `get_subtitles()` via `_refine_with_vocals`):
   - Uses a 20 ms dB envelope from the vocal stems (`load_fine_vocal_db`, cached `.cache/{id}.vocal20.json`), falling back to the coarse map (`act*24-30`).
   - Singing segments: an Otsu split between bleed and voice (middle of the tie plateau, clamped to ref−14..ref−7 dB) with ±2 dB hysteresis. Gaps ≤ 80 ms are merged and blips < 100 ms dropped.
   - Line starts: a Viterbi over per-line offsets (−2.0..+1.5 s) that rewards onsets after longer pauses, with drift cost 0.8/s and prior 0.15/s. Lines with `words` are left alone.
   - Each line gets `sweep: [[ms, fraction], ...]`: it advances only while singing, pauses on breaths, reaches 1.0 when the phrase ends, and stops at the first pause > 2 s. Before a long break, `end_ms` is cut to sung end + 1.5 s so "♪ ... ♪" and the upcoming line show. Lines never overlap, and contiguous lines stay contiguous (no "♪" flash).
   - Response carries `vocal_refined` and `auto_offset_ms: 0` (any auto offset is baked in). Control's badge appends "· ไฮไลท์ตามเสียงร้อง".
   - Sweep inside a line is **per syllable** (`_syllable_knots`):
     - `estimate_syllables(text)` uses Thai orthography rules plus Latin vowel groups, about 5% error.
     - Pick that many of the strongest attacks (`_syllable_attacks`: a ≥ 3 dB rise within 100 ms). Every sung segment start is also an attack.
     - If too few attacks are found, split the longest sung stretch.
     - Each syllable gets an equal share of the line, lights over ≤ 350 ms from its attack, and holds through long vowels.
     - Falls back to voiced-time knots (`_sweep_knots`) when the estimate is < 2 syllables.
   - Stage applies `SWEEP_LEAD_MS = 100` to lines that have a `sweep`.
- A constant-rate sweep (time-based, even inside sung segments) looked late: Thai singers rush the words and hold the last vowel, e.g. "มา" in "ดูคอนเสิร์ตมา" lit ~1 s late.

### Static Files & Updates
- `/static` is served with `Cache-Control: no-cache`; do not use `?v=` cache busting. The state snapshot carries `build` (SHA-1 of static html/js/css). `static/update-banner.js` (`handleServerHello`) shows a yellow "🔄 มีการอัปเดตระบบ" reload button on open tabs when the build changes. A stale `stage.js` once made a fixed bug look unfixed.

### Running the Server (`scripts/karaoke`)
- `karaoke` (linked once into a PATH folder: `ln -sfn "$PWD/scripts/karaoke" ~/.local/bin/karaoke`) works from any folder.
  - It follows its symlink back to the repo, `cd`s there and execs `.venv/bin/uvicorn app.main:app` on `0.0.0.0:8000`.
  - `KARAOKE_HOST` / `KARAOKE_PORT` or `--port` / `--port=` override the defaults; extra args go to uvicorn.
- `karaoke` **restarts**: it first stops the karaoke server listening on that port, then starts a new one. `karaoke stop` only stops it.
  - It stops only `app.main:app` processes, plus a `--reload` parent: TERM first, KILL after 10 s.
  - If the port is held by another program, it reports it and exits 1 without touching it.
- The user's server runs without `--reload`. Python changes take effect only after `karaoke` (the static build banner alone won't load new server code). A restart clears the in-memory queue.
  - Before telling the user a fix is live, check that the server's start time (`ps -o lstart= -p $(lsof -tiTCP:8000 -sTCP:LISTEN)`) is after the commit. A "still broken" report was once just an unrestarted server.
  - Don't restart the user's server yourself without asking.

### Guest Queue Permissions (`app/main.py`, `static/join.js`)
- Guests may reorder (`POST /api/queue/{queue_id}/reorder`) and delete (`DELETE /api/queue/{queue_id}?is_guest=true&requested_by=...`) **only** their own queued songs when `guest_requests_enabled` is true.

### Controller Layout (`static/control.css`)
- Desktop `.layout` must use `grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) minmax(0, 0.92fr)` with `min-inline-size: 0` on `.search-panel`, `.queue-panel`, `.deck-column`, and `.tabpanel` so long search results never push `.deck-column` off-screen.
- Keep `.song-row` compact (2-line `.song-info` + `.song-bottom` with single-line ellipsis title and `margin-left: auto` `.row-actions`).
- **Now Playing controls** (`.np-controls`, a container-query root) use fixed grids, never `margin-left: auto` on toggles (wrapped rows scattered buttons to random right edges):
  - `.transport`: 2fr play + 1fr next.
  - `.mode-grid`: 2×2 (cut + reduce vocals side by side, subs + listen below), 4 across at ≥ 620px.
  - `#guide-level-row` sits under the mode grid.
  - `.key-bar`: label | three equal presets | `− 0 +` stepper. Below 460px the stepper sits on the label row and the presets go full-width below. Preset labels are short ("ผู้ชาย (−4)"); the row already says "คีย์:".
- Button labels wrap instead of ellipsis, so the on/off state is always readable. Now Playing header badges wrap under the title (`white-space: nowrap` on the `h2`).
- Do not put `title=` on toggle buttons: it replaced their accessible name.

## 3. Verification Checklist
1. Run Python tests (note: `tests/test_api.py` mocks `prefetch_media` and `trigger_ai_separation` so tests never block on network/ONNX downloads; 51 tests as of the per-syllable highlight change):
   ```bash
   .venv/bin/pytest -q
   ```
2. Verify JavaScript syntax for all modified frontend modules:
   ```bash
   node --check static/control.js && node --check static/stage.js && node --check static/join.js
   ```
3. For UI or audio changes, run a throwaway server on another port (e.g. `KARAOKE_SKIP_AI_WARMUP=1 karaoke --host 127.0.0.1 --port 8766`, then `karaoke stop --port 8766`) with a test PIN and `KARAOKE_SKIP_AI_WARMUP=1` (the user's own server is on 8000), e.g. `.venv/bin/uvicorn app.main:app --port 8765` with `KARAOKE_ADMIN_PIN=246810`. Log in on `/control`, put a song on stage via `POST /api/queue/add` (`play_now: true`), and check `/control` at 375px and 1280px plus `/stage?debug=1`. Delete any temporary `.claude/launch.json` afterwards.
4. Sound quality (guide level, chorus, vocal cut) can't be judged from tests or the browser: say so and ask the user to listen.
