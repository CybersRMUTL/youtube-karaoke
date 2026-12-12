const videoEl = document.getElementById("stage-video");
const idleScreen = document.getElementById("idle-screen");
const joinUrlText = document.getElementById("join-url-text");
const controlUrlText = document.getElementById("control-url-text");
const unlockOverlay = document.getElementById("unlock-overlay");
const btnUnlockAudio = document.getElementById("btn-unlock-audio");
const btnToggleQr = document.getElementById("btn-toggle-qr");
const cornerQr = document.getElementById("corner-qr");
const idleQrFrame = document.getElementById("idle-qr-frame");
const btnFullscreen = document.getElementById("btn-fullscreen");

const nowPlayingPill = document.getElementById("now-playing-pill");
const hudSongTitle = document.getElementById("hud-song-title");
const hudRequester = document.getElementById("hud-requester");
const hudModeTag = document.getElementById("hud-mode-tag");
const hudNextPill = document.getElementById("hud-next-pill");
const hudNextTitle = document.getElementById("hud-next-title");
const hudNextRequester = document.getElementById("hud-next-requester");
const hudVocalPill = document.getElementById("hud-vocal-pill");
const hudKeyPill = document.getElementById("hud-key-pill");
const stageToast = document.getElementById("stage-toast");
const transitionOverlay = document.getElementById("transition-overlay");
const transitionLabel = document.getElementById("transition-label");
const transitionTitle = document.getElementById("transition-title");
const transitionRequester = document.getElementById("transition-requester");
const scoreOverlay = document.getElementById("score-overlay");
const scoreEmoji = document.getElementById("score-emoji");
const scoreNumber = document.getElementById("score-number");
const scoreSub = document.getElementById("score-sub");
const scoreSinger = document.getElementById("score-singer");

const lyricsOverlay = document.getElementById("lyrics-overlay");
const lyricCurrentEl = document.getElementById("lyric-current");
const lyricCurrentBase = document.getElementById("lyric-current-base");
const lyricCurrentFill = document.getElementById("lyric-current-fill");
const lyricNextEl = document.getElementById("lyric-next");

let ws = null;
let audioCtx = null;
let audioReady = false;
let pitchNode = null;
let masterGain = null;
let dryGain = null;
let vocalCutGain = null;
let eqNodes = [];
let enhancerBypassGain = null;
let enhancerWetGain = null;

let currentSong = null;
let currentQueue = [];
let currentLyricsData = null;
let currentLyricsConfig = { mode: "auto", lang: null, offset_ms: 0, lrc_id: null };
let lastSeekNonce = -1;
let pendingSeekTo = null;
let isMasterStage = true;
let lastAudioFx = {
  vocal_cut: false,
  vocal_cut_strength: 1.0,
  pitch_semitones: 0,
  eq_preset: "bass",
  eq_bands: [7, 4, 0, 1, 2],
  audio_enhance: true,
};
let toastTimer = null;
let transitionTimer = null;
let scoreTimer = null;
let lastProgressSentAt = 0;
let shouldBePlaying = false;
let showCornerQr = true;
let guestRequestsEnabled = true;

function showToast(msg) {
  stageToast.textContent = msg;
  stageToast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    stageToast.hidden = true;
  }, 2200);
}

function showSongTransition(label, song) {
  if (!song) return;
  transitionLabel.textContent = label;
  transitionTitle.textContent = song.title;
  transitionRequester.textContent = `ขอโดย: ${song.requested_by || "Host"}`;
  transitionOverlay.hidden = false;
  clearTimeout(transitionTimer);
  transitionTimer = setTimeout(() => {
    transitionOverlay.hidden = true;
  }, 3800);
}

function playSfx(effect) {
  const ctx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
  if (ctx.state === "suspended") {
    ctx.resume().catch(() => {});
  }
  const dest = masterGain && ctx === audioCtx ? masterGain : ctx.destination;
  const now = ctx.currentTime;

  if (effect === "applause") {
    // Layered filtered noise claps
    for (let i = 0; i < 14; i++) {
      const t = now + i * 0.09 + Math.random() * 0.04;
      const bufSize = Math.floor(ctx.sampleRate * 0.12);
      const buf = ctx.createBuffer(1, bufSize, ctx.sampleRate);
      const data = buf.getChannelData(0);
      for (let j = 0; j < bufSize; j++) {
        data[j] = (Math.random() * 2 - 1) * Math.exp(-j / (ctx.sampleRate * 0.03));
      }
      const src = ctx.createBufferSource();
      src.buffer = buf;
      const bp = ctx.createBiquadFilter();
      bp.type = "bandpass";
      bp.frequency.value = 1100 + Math.random() * 900;
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.32, t);
      g.gain.exponentialRampToValueAtTime(0.01, t + 0.11);
      src.connect(bp);
      bp.connect(g);
      g.connect(dest);
      src.start(t);
    }
  } else if (effect === "cheer") {
    // Upbeat party fanfare chord
    const notes = [523.25, 659.25, 783.99, 1046.5];
    notes.forEach((freq, idx) => {
      const t = now + idx * 0.08;
      const osc = ctx.createOscillator();
      osc.type = "triangle";
      osc.frequency.setValueAtTime(freq, t);
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.22, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.55);
      osc.connect(g);
      g.connect(dest);
      osc.start(t);
      osc.stop(t + 0.56);
    });
  } else if (effect === "drumroll") {
    // Snare buildup + final crash
    for (let i = 0; i < 16; i++) {
      const t = now + i * 0.065;
      const osc = ctx.createOscillator();
      osc.type = "sine";
      osc.frequency.setValueAtTime(160 + i * 4, t);
      osc.frequency.exponentialRampToValueAtTime(60, t + 0.05);
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.15 + i * 0.012, t);
      g.gain.exponentialRampToValueAtTime(0.01, t + 0.055);
      osc.connect(g);
      g.connect(dest);
      osc.start(t);
      osc.stop(t + 0.06);
    }
    // Crash hit at end
    const crashT = now + 1.08;
    const bufSize = Math.floor(ctx.sampleRate * 0.8);
    const buf = ctx.createBuffer(1, bufSize, ctx.sampleRate);
    const d = buf.getChannelData(0);
    for (let j = 0; j < bufSize; j++) {
      d[j] = (Math.random() * 2 - 1) * Math.exp(-j / (ctx.sampleRate * 0.25));
    }
    const src = ctx.createBufferSource();
    src.buffer = buf;
    const hp = ctx.createBiquadFilter();
    hp.type = "highpass";
    hp.frequency.value = 3500;
    const g = ctx.createGain();
    g.gain.setValueAtTime(0.35, crashT);
    src.connect(hp);
    hp.connect(g);
    g.connect(dest);
    src.start(crashT);
  } else if (effect === "score") {
    // Ascending karaoke score chime
    const notes = [587.33, 739.99, 880, 1174.66];
    notes.forEach((freq, idx) => {
      const t = now + idx * 0.09;
      const osc = ctx.createOscillator();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, t);
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.26, t);
      g.gain.exponentialRampToValueAtTime(0.001, t + 0.45);
      osc.connect(g);
      g.connect(dest);
      osc.start(t);
      osc.stop(t + 0.46);
    });
  }
}

function handleSfxEvent(data) {
  playSfx(data.effect);
  if (data.effect === "score") {
    const sc = Number(data.score || 90);
    scoreNumber.textContent = String(sc);
    if (sc >= 95) {
      scoreEmoji.textContent = "👑";
      scoreSub.textContent = "คะแนน • เสียงระดับศิลปิน!";
    } else if (sc >= 88) {
      scoreEmoji.textContent = "🏆";
      scoreSub.textContent = "คะแนน • ร้องได้สุดยอดมาก!";
    } else {
      scoreEmoji.textContent = "🌟";
      scoreSub.textContent = "คะแนน • ไพเราะน่าฟัง!";
    }
    scoreSinger.textContent = data.song_title
      ? `${data.song_title}${data.requester ? ` • โดย ${data.requester}` : ""}`
      : "";
    scoreOverlay.hidden = false;
    clearTimeout(scoreTimer);
    scoreTimer = setTimeout(() => {
      scoreOverlay.hidden = true;
    }, 4000);
  } else if (data.effect === "applause") {
    showToast("👏 ปรบมือให้ผู้ร้อง!");
  } else if (data.effect === "cheer") {
    showToast("🎉 เยี่ยมมาก! เสียงเชียร์สนั่นเวที!");
  } else if (data.effect === "drumroll") {
    showToast("🥁 กลองรัวเตรียมลุ้น!");
  }
}

async function initAudioGraph() {
  if (audioReady) {
    if (audioCtx && audioCtx.state === "suspended") {
      await audioCtx.resume();
    }
    return;
  }

  const AudioContextCls = window.AudioContext || window.webkitAudioContext;
  audioCtx = new AudioContextCls();

  const source = audioCtx.createMediaElementSource(videoEl);

  // AudioWorklet requires a secure context (localhost or HTTPS).
  // On plain HTTP LAN IPs, fall back gracefully so video, Vocal Cut, and EQ still work.
  if (audioCtx.audioWorklet) {
    try {
      await audioCtx.audioWorklet.addModule("/static/pitch-shifter-worklet.js");
      pitchNode = new AudioWorkletNode(audioCtx, "pitch-shifter-processor", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [2],
      });
    } catch {
      pitchNode = null;
    }
  } else {
    pitchNode = null;
  }

  // 3-Band Crossover Vocal Cut Network:
  // - Low (<250 Hz): preserved in stereo (kick, bass, warmth)
  // - Mid (250 Hz - 3.5 kHz): L - R phase cancellation targets lead vocals
  // - High (>3.5 kHz): preserved in stereo (cymbals, hi-hats, air & sparkle)
  dryGain = audioCtx.createGain();
  dryGain.gain.value = 1;

  vocalCutGain = audioCtx.createGain();
  vocalCutGain.gain.value = 0;

  const splitter = audioCtx.createChannelSplitter(2);
  const merger = audioCtx.createChannelMerger(2);

  // 1) Low Band (<250 Hz) preserved in stereo
  const lpL = audioCtx.createBiquadFilter();
  lpL.type = "lowpass";
  lpL.frequency.value = 250;
  const lpR = audioCtx.createBiquadFilter();
  lpR.type = "lowpass";
  lpR.frequency.value = 250;

  // 2) Mid Vocal Band (250 Hz - 3500 Hz) -> L - R cancellation
  const midHpL = audioCtx.createBiquadFilter();
  midHpL.type = "highpass";
  midHpL.frequency.value = 250;
  const midLpL = audioCtx.createBiquadFilter();
  midLpL.type = "lowpass";
  midLpL.frequency.value = 3500;

  const midHpR = audioCtx.createBiquadFilter();
  midHpR.type = "highpass";
  midHpR.frequency.value = 250;
  const midLpR = audioCtx.createBiquadFilter();
  midLpR.type = "lowpass";
  midLpR.frequency.value = 3500;

  const invertR = audioCtx.createGain();
  invertR.gain.value = -1;

  const diffGain = audioCtx.createGain();
  diffGain.gain.value = 0.85;

  // 3) High Band (>3500 Hz) preserved in stereo
  const hpL = audioCtx.createBiquadFilter();
  hpL.type = "highpass";
  hpL.frequency.value = 3500;
  const hpR = audioCtx.createBiquadFilter();
  hpR.type = "highpass";
  hpR.frequency.value = 3500;

  masterGain = audioCtx.createGain();
  masterGain.gain.value = 1.0;

  // 5-Band Equalizer (60Hz, 230Hz, 910Hz, 4kHz, 12kHz)
  const eqSpecs = [
    { type: "lowshelf", freq: 60 },
    { type: "peaking", freq: 230 },
    { type: "peaking", freq: 910 },
    { type: "peaking", freq: 4000 },
    { type: "highshelf", freq: 12000 },
  ];
  eqNodes = eqSpecs.map(({ type, freq }) => {
    const filter = audioCtx.createBiquadFilter();
    filter.type = type;
    filter.frequency.value = freq;
    if (type === "peaking") filter.Q.value = 1.0;
    filter.gain.value = 0;
    return filter;
  });

  // Connect graph (with or without pitchNode)
  const fxInput = pitchNode || source;
  if (pitchNode) {
    source.connect(pitchNode);
  }

  // Dry path
  fxInput.connect(dryGain);
  dryGain.connect(eqNodes[0]);

  // Vocal cut 3-band path
  fxInput.connect(splitter);

  // Low (<250 Hz) stereo
  splitter.connect(lpL, 0);
  splitter.connect(lpR, 1);
  lpL.connect(merger, 0, 0);
  lpR.connect(merger, 0, 1);

  // Mid (250 - 3500 Hz) L - R vocal cancellation
  splitter.connect(midHpL, 0);
  midHpL.connect(midLpL);
  splitter.connect(midHpR, 1);
  midHpR.connect(midLpR);

  midLpL.connect(diffGain);
  midLpR.connect(invertR);
  invertR.connect(diffGain);
  diffGain.connect(merger, 0, 0);
  diffGain.connect(merger, 0, 1);

  // High (>3500 Hz) stereo
  splitter.connect(hpL, 0);
  splitter.connect(hpR, 1);
  hpL.connect(merger, 0, 0);
  hpR.connect(merger, 0, 1);

  merger.connect(vocalCutGain);
  vocalCutGain.connect(eqNodes[0]);

  for (let i = 0; i < eqNodes.length - 1; i++) {
    eqNodes[i].connect(eqNodes[i + 1]);
  }

  // Audio Enhancer Chain (for old/noisy tracks):
  // 40Hz rumble cut -> 280Hz de-mud (-2.5dB) -> 3.8kHz clarity (+3dB) -> 9kHz air (+2.5dB) -> 14.5kHz hiss cut -> Compressor
  enhancerBypassGain = audioCtx.createGain();
  enhancerBypassGain.gain.value = 1;
  enhancerWetGain = audioCtx.createGain();
  enhancerWetGain.gain.value = 0;

  const rumbleHp = audioCtx.createBiquadFilter();
  rumbleHp.type = "highpass";
  rumbleHp.frequency.value = 40;

  const mudCut = audioCtx.createBiquadFilter();
  mudCut.type = "peaking";
  mudCut.frequency.value = 280;
  mudCut.Q.value = 1.2;
  mudCut.gain.value = -2.5;

  const clarityBoost = audioCtx.createBiquadFilter();
  clarityBoost.type = "peaking";
  clarityBoost.frequency.value = 3800;
  clarityBoost.Q.value = 0.9;
  clarityBoost.gain.value = 3.0;

  const airShelf = audioCtx.createBiquadFilter();
  airShelf.type = "highshelf";
  airShelf.frequency.value = 9000;
  airShelf.gain.value = 2.5;

  const hissLp = audioCtx.createBiquadFilter();
  hissLp.type = "lowpass";
  hissLp.frequency.value = 14500;

  const compressor = audioCtx.createDynamicsCompressor();
  compressor.threshold.value = -18;
  compressor.knee.value = 12;
  compressor.ratio.value = 2.5;
  compressor.attack.value = 0.01;
  compressor.release.value = 0.18;

  const eqOut = eqNodes[eqNodes.length - 1];
  eqOut.connect(enhancerBypassGain);
  enhancerBypassGain.connect(masterGain);

  eqOut.connect(rumbleHp);
  rumbleHp.connect(mudCut);
  mudCut.connect(clarityBoost);
  clarityBoost.connect(airShelf);
  airShelf.connect(hissLp);
  hissLp.connect(compressor);
  compressor.connect(enhancerWetGain);
  enhancerWetGain.connect(masterGain);

  masterGain.connect(audioCtx.destination);

  audioReady = true;
  applyAudioFx(lastAudioFx, false);
}

function applyAudioFx(fx, announce = true) {
  const prev = lastAudioFx;
  lastAudioFx = { ...fx };

  hudVocalPill.textContent = fx.vocal_cut ? "เสียงร้อง: ตัดเสียงร้อง" : "เสียงร้อง: เปิด";
  hudVocalPill.classList.toggle("active", Boolean(fx.vocal_cut));

  const keyLabel = fx.pitch_semitones > 0 ? `+${fx.pitch_semitones}` : `${fx.pitch_semitones}`;
  hudKeyPill.textContent = `Key: ${keyLabel}`;
  hudKeyPill.classList.toggle("active", fx.pitch_semitones !== 0);

  if (announce) {
    if (prev.vocal_cut !== fx.vocal_cut) {
      showToast(fx.vocal_cut ? "ตัดเสียงร้อง (Vocal Cut ON)" : "เปิดเสียงร้อง (Vocal ON)");
    } else if (prev.pitch_semitones !== fx.pitch_semitones) {
      showToast(`ปรับคีย์: ${keyLabel}`);
    } else if (prev.audio_enhance !== fx.audio_enhance) {
      showToast(fx.audio_enhance ? "โหมดเสียงคมชัด & ลด Noise: เปิด" : "โหมดเสียงคมชัด & ลด Noise: ปิด");
    }
  }

  if (!audioReady || !audioCtx) return;
  const now = audioCtx.currentTime;

  const strength = fx.vocal_cut ? (fx.vocal_cut_strength ?? 1.0) : 0.0;
  dryGain.gain.setTargetAtTime(1 - strength, now, 0.03);
  vocalCutGain.gain.setTargetAtTime(strength, now, 0.03);

  if (pitchNode) {
    const semitoneParam = pitchNode.parameters.get("semitones");
    if (semitoneParam) {
      semitoneParam.setTargetAtTime(fx.pitch_semitones || 0, now, 0.03);
    }
  } else if (announce && prev.pitch_semitones !== fx.pitch_semitones && fx.pitch_semitones !== 0) {
    showToast("การปรับคีย์ต้องเปิดหน้า Stage ผ่าน localhost หรือ HTTPS");
  }

  if (Array.isArray(fx.eq_bands) && eqNodes.length === 5) {
    fx.eq_bands.forEach((db, idx) => {
      eqNodes[idx].gain.setTargetAtTime(Number(db) || 0, now, 0.03);
    });
  }

  if (enhancerBypassGain && enhancerWetGain) {
    const enhanced = Boolean(fx.audio_enhance);
    enhancerBypassGain.gain.setTargetAtTime(enhanced ? 0 : 1, now, 0.03);
    enhancerWetGain.gain.setTargetAtTime(enhanced ? 1 : 0, now, 0.03);
  }
}

async function loadSubtitlesForSong(song, lang, lrcId = null) {
  currentLyricsData = null;
  if (!song) return;
  try {
    const params = new URLSearchParams();
    if (lang) params.set("lang", lang);
    if (lrcId) params.set("lrc_id", String(lrcId));
    const qs = params.toString() ? `?${params.toString()}` : "";
    const resp = await fetch(`/api/subtitles/${encodeURIComponent(song.video_id)}${qs}`);
    if (!resp.ok) return;
    currentLyricsData = await resp.json();
    if (
      currentLyricsData &&
      !currentLyricsData.has_subtitles &&
      !song.is_karaoke &&
      currentLyricsConfig.mode !== "off"
    ) {
      showToast("ไม่พบซับ/เนื้อเพลงอัตโนมัติ (ค้นหาเพิ่มได้ที่ ⚙ ตั้งค่าเสียง & ซับ)");
    }
  } catch {
    currentLyricsData = null;
  }
}

async function applyState(st) {
  const incomingSong = st.current_song;
  currentQueue = st.queue || [];

  // Always update persistent "Up Next" pill beside current song
  if (incomingSong && currentQueue.length > 0) {
    const nxt = currentQueue[0];
    hudNextTitle.textContent = nxt.title;
    hudNextRequester.textContent = `• โดย ${nxt.requested_by || "Host"}`;
    hudNextPill.hidden = false;
  } else {
    hudNextPill.hidden = true;
  }
  guestRequestsEnabled = st.guest_requests_enabled !== false;
  if (idleQrFrame) {
    idleQrFrame.hidden = !guestRequestsEnabled;
  }
  btnToggleQr.hidden = !guestRequestsEnabled;
  if (!guestRequestsEnabled) {
    cornerQr.hidden = true;
  } else if (currentSong) {
    cornerQr.hidden = !showCornerQr;
  }

  const lyricsSourceChanged =
    st.lyrics &&
    (currentLyricsConfig.lang !== st.lyrics.lang || currentLyricsConfig.lrc_id !== st.lyrics.lrc_id) &&
    incomingSong &&
    currentSong &&
    incomingSong.video_id === currentSong.video_id;

  if (st.lyrics) {
    currentLyricsConfig = { ...st.lyrics };
  }

  const songChanged =
    (!currentSong && incomingSong) ||
    (currentSong && !incomingSong) ||
    (currentSong && incomingSong && currentSong.queue_id !== incomingSong.queue_id);

  if (songChanged) {
    const prevSong = currentSong;
    currentSong = incomingSong;
    if (currentSong) {
      idleScreen.hidden = true;
      nowPlayingPill.hidden = false;
      cornerQr.hidden = !(showCornerQr && guestRequestsEnabled);
      hudSongTitle.textContent = currentSong.title;
      hudRequester.textContent = currentSong.requested_by ? `• โดย ${currentSong.requested_by}` : "";
      hudModeTag.textContent = currentSong.is_karaoke ? "KARAOKE" : "MV+SUB";
      hudModeTag.classList.toggle("sub-mode", !currentSong.is_karaoke);

      videoEl.src = `/api/stream/${encodeURIComponent(currentSong.video_id)}`;
      videoEl.load();
      loadSubtitlesForSong(currentSong, currentLyricsConfig.lang, currentLyricsConfig.lrc_id);
      if (prevSong) {
        showSongTransition("จบเพลงแล้ว • เพลงถัดไป", currentSong);
      }
    } else {
      videoEl.pause();
      videoEl.removeAttribute("src");
      videoEl.load();
      idleScreen.hidden = false;
      nowPlayingPill.hidden = true;
      cornerQr.hidden = true;
      lyricsOverlay.hidden = true;
      currentLyricsData = null;
      if (prevSong) {
        showSongTransition("จบเพลงแล้ว", prevSong);
      }
    }
  } else if (lyricsSourceChanged) {
    loadSubtitlesForSong(currentSong, currentLyricsConfig.lang, currentLyricsConfig.lrc_id);
  }

  // Sync playback
  const pb = st.playback || {};
  shouldBePlaying = Boolean(pb.is_playing);
  if (typeof pb.volume === "number") {
    videoEl.volume = pb.volume;
    if (masterGain && audioCtx) {
      masterGain.gain.setTargetAtTime(pb.volume, audioCtx.currentTime, 0.03);
    }
  }

  const isFirstState = lastSeekNonce === -1;

  if (typeof pb.seek_nonce === "number" && pb.seek_nonce !== lastSeekNonce) {
    lastSeekNonce = pb.seek_nonce;
    // On first connect mid-song, jump to live playback position instead of stale seek_to=0
    const targetPos =
      isFirstState && typeof pb.position === "number" && pb.position > 1.0
        ? pb.position
        : pb.seek_to;
    if (typeof targetPos === "number" && Number.isFinite(targetPos)) {
      if (videoEl.readyState >= 1) {
        if (Math.abs(videoEl.currentTime - targetPos) > 0.6) {
          videoEl.currentTime = targetPos;
        }
      } else {
        pendingSeekTo = targetPos;
      }
    }
  }

  if (currentSong) {
    if (pb.is_playing && videoEl.paused) {
      try {
        if (audioCtx && audioCtx.state === "suspended") {
          await audioCtx.resume();
        }
        await videoEl.play();
      } catch {
        // Ignore autoplay block until user clicks unlock
      }
    } else if (!pb.is_playing && !videoEl.paused) {
      videoEl.pause();
    }
  }

  if (st.audio_fx) {
    applyAudioFx(st.audio_fx, true);
  }
}

function computeLineSweepProgress(line, nowMs) {
  if (line.words && line.words.length > 0) {
    const totalWords = line.words.length;
    let passed = 0;
    for (let i = 0; i < totalWords; i++) {
      const w = line.words[i];
      if (nowMs >= w.end_ms) {
        passed += 1;
      } else if (nowMs > w.start_ms) {
        const frac = (nowMs - w.start_ms) / Math.max(1, w.end_ms - w.start_ms);
        passed += Math.max(0, Math.min(1, frac));
        break;
      } else {
        break;
      }
    }
    return Math.max(0, Math.min(1, passed / totalWords));
  }

  const dur = Math.max(1, line.end_ms - line.start_ms);
  return Math.max(0, Math.min(1, (nowMs - line.start_ms) / dur));
}

function updateLyricsFrame() {
  if (currentSong && currentLyricsData && currentLyricsData.has_subtitles) {
    const mode = currentLyricsConfig.mode || "auto";
    const shouldShow =
      mode === "always" || (mode === "auto" && !currentSong.is_karaoke);

    if (shouldShow) {
      const manualOffset = currentLyricsConfig.offset_ms || 0;
      const effectiveOffset = manualOffset !== 0 ? manualOffset : (currentLyricsData.auto_offset_ms || 0);
      const nowMs = videoEl.currentTime * 1000 + effectiveOffset;
      const lines = currentLyricsData.lines || [];

      let activeIdx = -1;
      for (let i = 0; i < lines.length; i++) {
        if (nowMs >= lines[i].start_ms && nowMs <= lines[i].end_ms) {
          activeIdx = i;
          break;
        }
      }

      if (activeIdx !== -1) {
        const line = lines[activeIdx];
        const nextLine = lines[activeIdx + 1] || null;
        const progress = computeLineSweepProgress(line, nowMs);

        if (lyricCurrentBase.textContent !== line.text) {
          lyricCurrentBase.textContent = line.text;
          lyricCurrentFill.textContent = line.text;
        }
        lyricCurrentEl.style.setProperty("--sweep", `${(progress * 100).toFixed(2)}%`);
        lyricNextEl.textContent = nextLine ? nextLine.text : "";
        lyricsOverlay.hidden = false;
      } else {
        // Check if upcoming line is within 15 seconds (show preview during intro/gaps)
        const upcoming = lines.find((ln) => ln.start_ms > nowMs && ln.start_ms - nowMs < 15000);
        if (upcoming) {
          lyricCurrentBase.textContent = "♪ ... ♪";
          lyricCurrentFill.textContent = "♪ ... ♪";
          lyricCurrentEl.style.setProperty("--sweep", "0%");
          lyricNextEl.textContent = upcoming.text;
          lyricsOverlay.hidden = false;
        } else {
          lyricsOverlay.hidden = true;
        }
      }
    } else {
      lyricsOverlay.hidden = true;
    }
  } else {
    lyricsOverlay.hidden = true;
  }

  requestAnimationFrame(updateLyricsFrame);
}

// Report playback progress to backend periodically (Master Stage only)
videoEl.addEventListener("timeupdate", () => {
  if (!isMasterStage) return;
  const now = performance.now();
  if (now - lastProgressSentAt < 400) return;
  lastProgressSentAt = now;
  if (ws && ws.readyState === WebSocket.OPEN && currentSong) {
    ws.send(
      JSON.stringify({
        type: "progress",
        position: videoEl.currentTime || 0,
        duration: Number.isFinite(videoEl.duration) ? videoEl.duration : 0,
      })
    );
  }
});

videoEl.addEventListener("loadedmetadata", () => {
  if (pendingSeekTo !== null && Number.isFinite(pendingSeekTo)) {
    videoEl.currentTime = pendingSeekTo;
    pendingSeekTo = null;
  }
});

videoEl.addEventListener("canplay", async () => {
  if (shouldBePlaying && videoEl.paused && currentSong) {
    try {
      if (audioCtx && audioCtx.state === "suspended") {
        await audioCtx.resume();
      }
      await videoEl.play();
    } catch {
      // Waiting for audio unlock button
    }
  }
});

videoEl.addEventListener("error", () => {
  if (currentSong) {
    showToast("ไม่สามารถโหลดสตรีมวิดีโอได้ ลองเพลงอื่นหรือกดถัดไป");
  }
});

videoEl.addEventListener("ended", () => {
  if (isMasterStage && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "ended" }));
  }
});

function syncFollowerToProgress(prog) {
  if (isMasterStage || !currentSong || !shouldBePlaying) return;
  if (prog.queue_id && prog.queue_id !== currentSong.queue_id) return;
  const targetPos = Number(prog.position);
  if (!Number.isFinite(targetPos)) return;

  if (videoEl.readyState < 1) {
    pendingSeekTo = targetPos;
    return;
  }

  const drift = targetPos - videoEl.currentTime;
  if (Math.abs(drift) > 1.0) {
    videoEl.playbackRate = 1.0;
    videoEl.currentTime = targetPos;
  } else if (drift > 0.2) {
    videoEl.playbackRate = 1.04;
  } else if (drift < -0.2) {
    videoEl.playbackRate = 0.96;
  } else if (videoEl.playbackRate !== 1.0) {
    videoEl.playbackRate = 1.0;
  }
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "register_stage" }));
  };
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === "stage_role") {
      isMasterStage = Boolean(data.is_master);
      if (isMasterStage && videoEl.playbackRate !== 1.0) {
        videoEl.playbackRate = 1.0;
      }
    } else if (data.type === "state") {
      applyState(data);
    } else if (data.type === "progress") {
      syncFollowerToProgress(data);
    } else if (data.type === "sfx") {
      handleSfxEvent(data);
    }
  };
  ws.onclose = () => {
    setTimeout(connectWebSocket, 1500);
  };
}

btnUnlockAudio.addEventListener("click", async () => {
  try {
    await initAudioGraph();
  } catch {
    // Allow direct video playback even if Web Audio initialization fails
  } finally {
    unlockOverlay.hidden = true;
  }
  if (currentSong && shouldBePlaying && videoEl.paused) {
    try {
      await videoEl.play();
    } catch {
      // ignore
    }
  }
});

function toggleFullscreen() {
  if (!document.fullscreenElement) {
    document.documentElement.requestFullscreen?.().catch(() => {});
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
}

btnToggleQr.addEventListener("click", () => {
  showCornerQr = !showCornerQr;
  btnToggleQr.setAttribute("aria-pressed", String(showCornerQr));
  if (currentSong) {
    cornerQr.hidden = !showCornerQr;
  }
});

btnFullscreen.addEventListener("click", toggleFullscreen);

document.addEventListener("keydown", (e) => {
  if (e.key === "f" || e.key === "F") {
    toggleFullscreen();
  } else if (e.key === " " && currentSong) {
    e.preventDefault();
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "playback", is_playing: videoEl.paused }));
    }
  }
});

async function loadNetworkInfo() {
  try {
    const resp = await fetch("/api/network-info");
    if (resp.ok) {
      const info = await resp.json();
      joinUrlText.textContent = info.join_url;
      controlUrlText.textContent = info.control_url;
    }
  } catch {
    joinUrlText.textContent = `${location.origin}/join`;
    controlUrlText.textContent = `${location.origin}/control`;
  }
}

loadNetworkInfo();
connectWebSocket();
requestAnimationFrame(updateLyricsFrame);
