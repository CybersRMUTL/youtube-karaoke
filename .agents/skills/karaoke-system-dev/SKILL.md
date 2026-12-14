---
name: karaoke-system-dev
description: >-
  Development, debugging, and audio/lyrics architecture guide for the YouTube Karaoke System.
  Use when adding features, fixing Web Audio DSP (vocal cut, EQ, pitch shift, enhancer),
  updating playlists, listen mode, the "reduce vocals" guide mode, AI chunked vocal
  separation, guest queue permissions, LRCLIB subtitle matching, lyric timing/highlight,
  the Now Playing controls, downloads and picture quality, the song library ("เคยเล่น"),
  crowd sound effects, starting/stopping the server (`karaoke` / `karaoke stop`), or
  running tests in this repository.
---

# YouTube Karaoke System — Development & Architecture Skill

## 1. Processing Split (Server vs. Stage Client)
- **Server (`app/`)**:
  - `youtube_service.py`: `yt-dlp` search, MP4 stream caching (`.cache/`), subtitle track choice and extraction, `get_subtitles()` (cached; `invalidate_subtitles(vid)` when the AI finishes).
  - `lyrics_service.py`: LRC parsing, LRCLIB search/ranking, auto-offset, section alignment (`align_lines_to_vocals`) and per-line refinement (`refine_lines_with_vocals`).
  - `ai_vocal_service.py`: progressive, chunked ONNX vocal separation (`UVR-MDX-NET-Inst_HQ_3.onnx`) via `audio-separator` `separate_numpy` + `audioread` + `ffmpeg`, one asyncio worker.
  - `playlist_service.py`: Persistent atomic JSON playlists in `.cache/playlists.json` (persisted via Docker volume `karaoke_cache`).
  - `state_manager.py`: In-memory room state, queue, playback, audio FX, listen mode, WebSocket broadcast.
  - `library_service.py`: songs ever queued here, in `.cache/library.json` (marked played when they start on stage); `GET /api/library` lists the ones still downloaded.
  - `serve.py` + `netinfo.py`: the launcher's server (main network address + localhost), see "Running the Server".
  - `ytdlp_version.py`: installed yt-dlp vs newest on PyPI, for Settings > ระบบ.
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
- **Key step = half a semitone** (since 2026-12-13): `pitch_semitones` is kept as integer *steps*; `static/stage.js` multiplies by `KEY_STEP_SEMITONES = 0.5` before the worklet, so ผู้ชาย −2 / ผู้หญิง +2 (since 2026-12-13, were ±4) are ∓1 semitone and ±10 steps = ±5 semitones. Measured with a 440 Hz tone: +1 → 452.8 Hz, +4 → 493 Hz.
- **Pitch Shift Range**: Validated to `-10`..`+10` steps across `app/main.py`, `app/state_manager.py`, and `static/control.js` (`pitch-shifter-worklet.js` supports `±12`).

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
**Pronunciation alignment comes first** (`app/lyric_align_service.py`). Loudness alone can't place lines in dense or multi-singer songs, or when the lyric file drifts: LRCLIB "หลงตัวเอง" drifts to ~5 s late. And MVs often don't follow the lyric file (skits, skipped verses, extra or reordered choruses), so never force the file's order onto the audio.
- **Model**: Thai wav2vec2 CTC `airesearch/wav2vec2-large-xlsr-53-th` (vocab = Thai chars, `|` word delimiter, blank `[PAD]`).
  - It runs on the vocal stem (`load_vocal_stem`), resampled to 16 kHz, in 30 s windows with 2 s context. fp16 on MPS takes ~5–11 s per song.
  - Log-probs are cached as `.cache/{id}.ctc.npy`; `remove_ai_cache` deletes them.
  - It starts in the background from `_broadcast_ai_ready` (main.py `_request_lyric_alignment`, one at a time). `get_subtitles` also requests it via `set_alignment_requester` when stems exist but no emissions. When done, subtitles are invalidated and `ai_vocal_ready` is broadcast.
- **`align_lines_ctc` = line spotting + selection**, not one global forced alignment:
  1. One vectorised CTC pass over all distinct line texts, where each line may start at any frame. Costs are relative to each frame's best label, plus 0.05 per frame so spans can't stretch across silence.
  2. Candidate matches need a per-token cost ≥ −6, a plausible length, and **heard ≥ 0.4**: the model's argmax must hit ≥ 40% of the line's characters in the span. Cost alone also passes group singing the model can't make out (hit ≈ 0–0.17 there vs ≥ 0.43 for real matches).
  3. DP picks non-overlapping matches, favouring file order (+4 for the next line, +1 for any later line) while allowing skips, repeats and reordering.
  4. Text in brackets (backing vocals) is ignored for matching.
  5. Chosen lines get a per-character `sweep` (Thai combining marks take no width) and `timing: "ctc"`. Unmatched file lines between found ones are placed by interpolating the neighbours' shift, then left to the loudness refiner. If fewer than 40% of lines are found, it returns `None` (non-Thai or wrong lyrics) and the older passes are used.
- **Wrong-song guard** (two layers; never show another song's lyrics):
  1. `search_lrclib` drops every hit whose title doesn't match (≥ 0.5), unless the artist matches (≥ 0.75) and the length is "exact". `_track_title_only` strips brackets and "feat. …" first. Before this, a song missing from LRCLIB got any song by that artist: "หลงวัฒน์" showed "44 ลูกหิน", and "หนุ่มน้อย" showed Potato's "ทุกด้านทุกมุม (feat. ปู พงษ์สิทธิ์)".
  2. In the auto LRCLIB path, once emissions exist, up to 3 hits are checked with `align_for_video` (cached per video and lines). Status `no_match` skips the hit. `align_with_status` returns `ok` / `weak` / `no_match` / `not_thai`.
     - `no_match` means the model clearly heard plenty (≥ 300 chars and ≥ 30% of the lyric length), yet under 12% of lines were found.
     - Measured: wrong song ~4%; right lyrics under heavy effects (ค่อยค่อยพูด) 25%, which gives `weak` and keeps the lyrics with the old timing.
     - An explicit `lrc_id` chosen by the host is never rejected.
- Response: `pronunciation_aligned`; Control's badge shows "· จับคู่เนื้อกับเสียงร้องแล้ว". `KARAOKE_LYRIC_ALIGN=0` disables it. Docker keeps the model in `HF_HOME=/app/.cache/huggingface`.
- **Threads and transformers**: alignment runs in `asyncio.to_thread`, and Stage and Control fetch subtitles at the same moment. transformers' lazy imports fail when two threads import it for the first time together ("cannot import name Wav2Vec2CTCTokenizer", which surfaced as a 502 on `/api/subtitles` right after a restart). Every transformers/torch import in `lyric_align_service` goes through `_import_lock`; keep any new import there too.
  - To reproduce: on a fresh test server, fire 3 parallel `curl /api/subtitles/{id}` per song. All must be 200.
- **Auditing LRCLIB picks**: for every `.cache/*.mp4`, run `search_lrclib(title, duration, channel)`, then `align_with_status` on the top hit. Any `no_match`, or a top hit whose title differs from the video, is a wrong-song bug.
- Tests use synthetic emissions and a small monkeypatched vocab (`tests/test_lyric_align.py`), so no model download is needed. `tests/test_api.py` no-ops `_request_lyric_alignment`.

Then two loudness-based passes, both needing a finished AI separation:
1. **Section alignment** (`align_lines_to_vocals`, LRCLIB only, 100 ms map). One global tempo scale (0.80–1.30) plus a shift per vocal section (DP). It fixes releases of different length or tempo, e.g. ไก่จ๋า: YouTube clip ~1.25x longer than the LRC.
2. **Per-line refinement** (`refine_lines_with_vocals`, every source, applied centrally in `get_subtitles()` via `_refine_with_vocals`):
   - Uses a 20 ms dB envelope from the vocal stems (`load_fine_vocal_db`, cached `.cache/{id}.vocal20.json`), falling back to the coarse map (`act*24-30`).
   - Singing segments: an Otsu split between bleed and voice (middle of the tie plateau, clamped to ref−14..ref−7 dB) with ±2 dB hysteresis. Gaps ≤ 80 ms are merged and blips < 100 ms dropped.
   - Line starts: a Viterbi over per-line offsets (−2.0..+1.5 s) that rewards onsets after longer pauses, with drift cost 0.8/s and prior 0.15/s. Lines with `words` are left alone.
   - Each line gets `sweep: [[ms, fraction], ...]`: it advances only while singing, pauses on breaths, reaches 1.0 when the phrase ends, and stops at the first pause > 2 s. Before a long break, `end_ms` is cut to sung end + 1.5 s so "♪ ... ♪" and the upcoming line show. Lines never overlap, and contiguous lines stay contiguous (no "♪" flash).
   - Skips lines with `words` or `timing: "ctc"`.
   - Response carries `vocal_refined` and `auto_offset_ms: 0` (any auto offset is baked in). Control's badge appends "· ไฮไลท์ตามเสียงร้อง".
   - Sweep inside a line is **per syllable** (`_syllable_knots`):
     - `estimate_syllables(text)` uses Thai orthography rules plus Latin vowel groups, about 5% error.
     - Pick that many of the strongest attacks (`_syllable_attacks`: a ≥ 3 dB rise within 100 ms). Every sung segment start is also an attack.
     - If too few attacks are found, split the longest sung stretch.
     - Each syllable gets an equal share of the line, lights over ≤ 350 ms from its attack, and holds through long vowels.
     - Falls back to voiced-time knots (`_sweep_knots`) when the estimate is < 2 syllables.
   - Stage runs lyrics and highlight `LYRIC_LEAD_MS = 250` ahead of the voice on every line (was `SWEEP_LEAD_MS = 100`, sweep lines only).
- A constant-rate sweep (time-based, even inside sung segments) looked late: Thai singers rush the words and hold the last vowel, e.g. "มา" in "ดูคอนเสิร์ตมา" lit ~1 s late.

### Lyric sources, language and verification (since 2026-12-13)
- **Language first**: a song is Thai by title, YouTube's audio language, or Thai lyrics in the description. Every source must give Thai script for a Thai song and English for a foreign one (host can switch foreign songs to the original language: `/api/foreign-lyrics`). No lyrics beat wrong-language or romanised lyrics.
- **Two listening models**, one per song by its language: Thai (`airesearch/...-th`, `.ctc.npy`) and English `jonatasgrosman/wav2vec2-large-xlsr-53-english` (`.ctc-en.npy`, loaded on first use). The Thai model loads at startup and listens to each separated chunk as it is ready, so sync lands ~1.5 s after separation. Device: cuda → mps → cpu, fp16 on GPU; `KARAOKE_ALIGN_DEVICE` overrides.
- **Source choice**: up to 5 LRCLIB hits checked by listening, best-confirmed wins; of two "ok", the one with more lines heard wins. An official channel's own description lyrics (repeat marks like `( * , ** )` written out, one long line cut into sung phrases) beat an unconfirmed hit. LRCLIB hits that can't be checked by listening must be by the video's artist (channel, YouTube Music artist, tags, title pieces).
- **Search terms**: YouTube's track/artist credit is searched before the title. Titles drop cover markers (`(Cover)`, `cover by ...`, keep the song after `Cover |`) and video-type words (`performance video`, `stage ver.`, `visualizer`, `M/V`, quotes around the name). Artists match by credited name ("LISA" is not "Lisa McHugh").
- **Aligner additions**: lines written whole in one place and split elsewhere are split before matching; hard-to-hear songs (< 40% heard) are anchored by found lines that agree instead of using raw file timing (result `partial`, ranks below description lyrics); unheard lines take the nearer neighbour's timing across MV cuts. Predecessor search is numpy (pure Python took minutes on repeated choruses).
- **Live recordings: line by line near the guide** (`align_near`, since 2026-12-13): when the whole-song spotter returns `weak` (concert: crowd, hall echo, crowd singing the chorus; "ดีเกินไป | 30 Years of Smile Buffalo" found 3/23), `_refine_with_vocals` calls `align_near_for_video` on the loudness-placed lines. Each line is searched only ±8 s around its expected place (expected = guide + shift of the last found line), in file order, accepting per-token ≥ −5.5 and heard ≥ 0.3; max 0.3 s/char. A long early gap (> 1.5 s before 40% of the line) cuts the start to where singing resumes. Unheard lines take the interpolated shift of found neighbours. Needs ≥ 4 lines and 25% found, else None. Result carries `near: true`. On that concert: 15/23 heard, choruses 2–3 moved ~2 s earlier. Of 108 cached songs only 2 others are strict-`weak`, and both are matched another way in the real pipeline (unchanged).
- **Duets**: marks `(ช)/(ญ)/(พร้อม)` or `ชาย:/หญิง:` tag lines; Stage colours them and shows who sings next; Control setting turns it off.
- **Host flags wrong subs**: "⚠ เนื้อเพลงผิด หาใหม่" bans that source for that song (`.cache/bad_subtitles.json`, keys like `lrclib:<id>`, `description`, `youtube_auto:th`) and looks for the next at once; "↺ ล้างที่แจ้ง" clears it.
- **Listen mode still separates** vocals (room hears the original) so lyrics are timed from the singing; skipping it once left an MV's lyrics 12 s early.
- When YouTube rate-limits (details without the player, HTTP 429 on subtitle files) subtitles aren't decided from that reply; retried after 3 minutes and Control says so.
- Stage sweeps a wrapped line row by row (rows measured once per text and width), not one clip over the whole box.

### Downloads, picture quality and cache (`app/youtube_service.py`)
- Picture and sound are separate streams merged into one MP4 (YouTube's single-file formats stop at 360p). Settings > ภาพ: 720p / 1080p (default) / 2K / 4K, kept in `.cache/settings.json`. Up to 1080p H.264; above it VP9 first, then AV1. `KARAOKE_VIDEO_HEIGHT` caps it.
- Queued songs below the chosen quality get only a new picture (sound kept, so stems and lyric timing stay exact), never the song playing. Expected height is the one the format picks; each quality tried once per song, a failed/deferred try waits 30 min. Switch "อัปเกรดภาพเพลงเก่า" (default on) turns upgrades off for songs already on disk.
- **YouTube bot check**: background downloads run one at a time, 4–9 s apart; a failed prefetch backs off 15 s → 1 min → 3 min → 10 min; the room watcher asks for vocal separation only after the prefetch has the video (separation used to download it itself every 2 s and kept the block going). Playing a song still downloads at once.
- Upcoming queued songs are downloaded and separated before their turn; playlist songs are prepared while the room is idle (≤ 1 download/min, queue first).
- Cache limit is disk space (`KARAOKE_CACHE_GB`, default 20 GB), least recently played first, never queued/playing/playlist songs.
- Separation: CoreML on Mac, CUDA with `onnxruntime-gpu` (`requirements-nvidia.txt`, `docker-compose.nvidia.yml`; untested on real Nvidia), CPU fallback. Two chunks at once on GPU (`KARAOKE_AI_WORKERS`, default 2), one on CPU only.
- Stage reopens a stream that stalls mid-song and resumes from the same spot.
- Each queue row shows its preparation step (`main._prep_step` every 2 s → `prep_status` in state): waiting, downloading, YouTube refused (retry in N min), separating (chunk bar), listening, finding lyrics, ready + lyric kind.

### Control extras
- Tab "เคยเล่น": downloaded songs played here, last played first, with count, search, play/queue/playlist buttons.
- Playlist search finds songs across every playlist (every word must appear in title or channel); the box inside a playlist filters it.
- Settings dialog: cards for sound, EQ, picture, subtitles, lyrics search, ระบบ (yt-dlp version, update button, dot on ⚙ when old or waiting for restart). Rows are label left, control right in an equal-width column; one column on phones.
- Crowd SFX (`static/crowd-sfx.js` + worker): applause synthesised per press as a few hundred clappers in hall reverb; whistle, roar, scream, ovation buttons with on-screen captions.
- Guide vocal defaults to 50%.
- **`karaoke` command / installers** (since 2026-12-13): the logic is `app/cli.py` (stop only app.serve / app.main:app on the port — lsof+ps on Unix, netstat+Get-CimInstance+taskkill on Windows — then start app.serve, or uvicorn for other options; chdir to the repo). Thin wrappers: `scripts/karaoke` (bash) and `scripts/karaoke.cmd`. `install.sh` (macOS Homebrew / Linux apt, dnf, pacman; body in `main()` so `curl | bash` is read whole) and `install.ps1` (winget; writes `%LOCALAPPDATA%\Programs\karaoke\karaoke.cmd` and adds it to the user PATH) install tools, clone to ~/youtube-karaoke (`KARAOKE_DIR`), make .venv (Nvidia → requirements-nvidia.txt) and link the command; rerun = update. `.gitattributes` keeps .cmd/.ps1 CRLF. Install location: KARAOKE_DIR, else an earlier install found through the karaoke launcher (updated in place), else asked (ps1 lists local drives via Win32_LogicalDisk and suggests the one with most free space; sh reads /dev/tty, default ~/youtube-karaoke). Every failure goes through `Fail`/`fail` (problem, cause, numbered steps, rerun command); winget 1618 / apt-dnf-pacman locks are waited out (5 × 30 s). Lyric models: `app/model_cache.py` (run from app/__init__.py) sets HF_HOME to the project .cache/huggingface unless HF_HOME/HF_HUB_CACHE/TRANSFORMERS_CACHE is set or the models already sit in ~/.cache/huggingface. install.ps1 first ran on real Windows 2026-12-14. Busy port (2026-12-14): app/serve.py `pick_port` moves HTTP and HTTPS up to 19 ports (skips ports in app.cli.listeners(), binds with SO_EXCLUSIVEADDRUSE on Windows) and prints a Thai notice; `karaoke`/`karaoke stop` stop our server anywhere in port..port+19, never another program; the uvicorn path (--reload) still refuses a busy port. CUDA probe (2026-12-14): onnxruntime-gpu lists CUDAExecutionProvider even where the GPU can't run (seen on Windows: "CUDA failure 801 … GPU=-1", nvidia-smi fine), and every model load then printed an EP Error block; `cuda_works()` in ai_vocal_service runs a one-node Identity model once (output captured), else "cpu" with one Thai line.
- **EQ profiles** (since 2026-12-13): `state.eq_profiles` [{id (8 hex), name ≤24, bands[5]}] ≤ 12, in settings.json `eq_profiles`, sent in every snapshot. `POST /api/eq-profiles {name, bands?}` saves (same name, any case, replaces) and applies it; `POST /api/eq-profiles/{id}/apply`; `DELETE /api/eq-profiles/{id}` (the EQ in use stays, preset becomes "custom"). A profile in use shows as `eq_preset = "profile:<id>"`. The EQ in use (`eq` = {preset, bands}) is saved on every change and restored at start. `tests/conftest.py` sends every test's settings to a tmp file, so tests never touch the real settings.json.
- **Lyric line style** (since 2026-12-13): `state.lyrics["line_style"]` in `LINE_STYLES` ("alternate" default, "slide", "instant"), saved as `lyric_line_style` in settings.json, set by `POST /api/lyrics {line_style}` (Control select `#line-style`). Stage has two rows (`lyricRows`: `#lyric-current`, `#lyric-next`, each with base + fill); `renderLyricRows` picks roles: alternate sings line i on row i % 2 (font-size transition, other row fades in the following line, in a rest the coming line waits small and the other row shows ♪), slide always sings the top row and FLIPs the bottom row up (`slideUp`, old line as a `.lyric-leaving` ghost), instant swaps. `singRow` points the sweep at the sung row. Duet singer tag: one `.singer-tag` per row (`row.tag`), absolutely placed left of the sung row (in a rest, beside the coming line); `showSingers(line, next, lineEl, nextEl)`. Gaps under `SHORT_GAP_MS` (1500) hold the line just sung at full fill instead of flashing ♪. Tests: `tests/test_line_style.py`.
- **Download pacing** (since 2026-12-13, `youtube_service`): background downloads one at a time, random 4–9 s apart; once `downloads_last_hour()` ≥ 25 (`_note_download` counts every real download: background, Stage's `/api/stream`, picture upgrades) the gap becomes 60–150 s. Each download/upgrade passes `sleep_interval_requests` 0.5–1.5 s to yt-dlp (`_download_pacing`; not used for search/info so those stay fast). Retry waits after failures (15/60/180/600 s) and the upgrade retry (1800 s) are `_jittered` ±30%. Playlist pre-downloads wait a random 60–180 s (`_next_playlist_download` in main). Tests: `tests/test_download_pacing.py`.
- **Song cache admin** (ตั้งค่า > ระบบ, since 2026-12-13): `cache_limit_gb()` = `cache_gb` in settings.json (1–4000) > `KARAOKE_CACHE_GB` > 20; `set_cache_limit_gb` saves then `prune_cache()` (protected: playing, queue, playlists). `GET /api/system/cache` lists every 11-char id with files (`cached_song_files`: bytes, video_bytes, has_video, has_ai, height from `.video.json`, mp4 mtime) joined with library title/plays/last_played and playing/queued/in_playlist flags; `POST /api/system/cache/limit {gb}`; `DELETE /api/system/cache/{id}` (`delete_cached_song`, 409 for the playing song). Control: GB box (confirm when below usage), usage bar, "จัดการเพลง…" dialog with search, sort (size / oldest / recent / name), per-song delete. Tests in `tests/test_cache_admin.py` use a tmp CACHE_DIR.
- **Stage layout** (since 2026-12-13): lyrics band spans the full width down to the bottom edge (min 18vh, 90% opaque, blur 14px) to cover subtitles burned into videos. QR sits top right; HUD shows only `Key` when not 0 (vocal mode changes are toasts); "QR ขอเพลง"/"เต็มจอ" buttons show only while the mouse moves (`.pointer-active`, 3 s).
- Search box (Control and Join) takes a pasted YouTube link: `video_id_from_link` reads the id locally (exact host match: youtube.com, www., m., music., youtube-nocookie, youtu.be; watch?v=, shorts/, embed/, live/); title/channel from YouTube oEmbed via httpx, picture from i.ytimg.com, no yt-dlp call; result has `from_link: true` and duration 0 (row hides the empty length). Playlist links (`playlist?list=`) are not taken.
- Search results are kept 10 minutes per (lowercased, space-squeezed query, mode), max 200, in `_search_cache`; empty results are not kept (may be YouTube refusing). Cached answers carry `cached: true`.
- Home page (`static/index.html`): three balanced cards, each ending with its link on the main address; card 3 is the guest `/join` QR. One note row below: Chrome recommended (always), plus the Stage cert download and install steps (only when HTTPS is on).

### Static Files & Updates
- `/static` is served with `Cache-Control: no-cache`; do not use `?v=` cache busting. The state snapshot carries `build` (SHA-1 of static html/js/css). `static/update-banner.js` (`handleServerHello`) shows a yellow "🔄 มีการอัปเดตระบบ" reload button on open tabs when the build changes. A stale `stage.js` once made a fixed bug look unfixed.

### Running the Server (`scripts/karaoke`)
- `karaoke` (linked once into a PATH folder: `ln -sfn "$PWD/scripts/karaoke" ~/.local/bin/karaoke`) works from any folder.
  - It follows its symlink back to the repo, `cd`s there and, when only `--port`/`--host` are given, execs `python -m app.serve`: it listens on the machine's main network address (`netinfo.primary_ip()`, e.g. `192.168.1.203:8000`, so every link and QR code points there) **and** on `127.0.0.1`, because the Stage's key shifting needs a secure context (localhost). No address found → localhost only.
  - Any other option (e.g. `--reload`) execs `uvicorn app.main:app` on the main address (`KARAOKE_SERVE_HOST` exported).
  - `KARAOKE_HOST` / `KARAOKE_PORT` or `--port` / `--port=` override the defaults. After a Wi-Fi/IP change, run `karaoke` again.
- **Stage HTTPS (`app/tls.py`, `app/serve.py`)**: `app.serve` also serves HTTPS on `--https-port` / `KARAOKE_HTTPS_PORT` (default 8443, `0` = off) so a Stage on another machine gets a secure context (AudioWorklet pitch shift is off on plain-HTTP LAN addresses).
  - Same process, same app object (room state is in memory): a second `uvicorn.Server` with `lifespan="off"` and no signal capture (`_NoSignals`); the HTTP server owns Ctrl+C/TERM and stops it.
  - `.cache/tls/`: `ca.crt`/`ca.key` made once (10 years, EC P-256), `server.crt` (chain incl. CA) for localhost, hostname, 127.0.0.1 and the main IP, remade when an address isn't covered or < 30 days left (800-day validity: Apple's 825-day limit). `GET /ca.crt` serves the CA's public cert (404 when HTTPS is off).
  - **HTTPS mode** (Control > ตั้งค่า > ระบบ, `POST /api/system/https-mode`, kept as `https_mode` in `.cache/settings.json`, default `stage`): `HTTPS_MODES` in main.py maps `off`/`stage`/`host`/`all` to the pages (`home`, `stage`, `control`, `join`) handed out as `https://<ip>:<https_port>`. `_page_url(page)` builds every link, QR code and banner line from the mode, never from the address the request came in on. Middleware `_https_redirect` 307s GET page requests over plain HTTP to HTTPS for pages in the mode, except from localhost; `/ca.crt` and the API are never redirected. Applies at once, no restart; QR responses are `no-store`.
  - **Cert age and renew**: `GET /api/system/tls` (`tls.status()`: created/expires/days_left per cert + mode), `POST /api/system/tls/renew {new_ca}`. `app.serve` calls `config.load()` early and registers `config.ssl` with `tls.set_live`, so `tls.renew` loads the new chain into the running SSLContext: new connections get it without a restart. Renew keeps the CA unless `new_ca`. Certs are backdated 1 hour (not a day) so "created" shows the real date.
  - Checked in headless Chrome: `https://<ip>:8443/stage` with an untrusted cert bypassed → `isSecureContext` true and the pitch worklet loads; `http://<ip>:8000/stage` → no `audioWorklet`. The browser pane refuses untrusted certs, so test with headless Chrome + `--ignore-certificate-errors` over CDP.
- `karaoke` **restarts**: it first stops the karaoke server listening on that port, then starts a new one. `karaoke stop` only stops it.
  - It stops only `app.serve` / `app.main:app` processes, plus a `--reload` parent: TERM first, KILL after 10 s.
  - A server on another port is stopped with that port: `karaoke stop --port 8080` or `KARAOKE_PORT=8080 karaoke stop`. `Ctrl+C` in the terminal running it also works.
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
  - `.key-bar`: label | three equal presets | `− 0 +` stepper. Below 460px the stepper sits on the label row and the presets go full-width below. Preset labels are short ("ผู้ชาย (−2)"); the row already says "คีย์:".
- Button labels wrap instead of ellipsis, so the on/off state is always readable. Now Playing header badges wrap under the title (`white-space: nowrap` on the `h2`).
- Do not put `title=` on toggle buttons: it replaced their accessible name.

## 3. Verification Checklist
1. Run Python tests (note: `tests/test_api.py` mocks `prefetch_media` and `trigger_ai_separation` so tests never block on network/ONNX downloads; 173 tests as of 2026-12-14):
   ```bash
   .venv/bin/pytest -q
   ```
2. Verify JavaScript syntax for all modified frontend modules:
   ```bash
   node --check static/control.js && node --check static/stage.js && node --check static/join.js
   ```
3. For UI or audio changes, run a throwaway server on another port (e.g. `KARAOKE_SKIP_AI_WARMUP=1 karaoke --host 127.0.0.1 --port 8766`, then `karaoke stop --port 8766`) with a test PIN and `KARAOKE_SKIP_AI_WARMUP=1` (the user's own server is on 8000), e.g. `.venv/bin/uvicorn app.main:app --port 8765` with `KARAOKE_ADMIN_PIN=246810`. Log in on `/control`, put a song on stage via `POST /api/queue/add` (`play_now: true`), and check `/control` at 375px and 1280px plus `/stage?debug=1`. Delete any temporary `.claude/launch.json` afterwards.
4. Sound quality (guide level, chorus, vocal cut) can't be judged from tests or the browser: say so and ask the user to listen.
