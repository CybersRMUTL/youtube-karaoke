import { handleServerHello } from "/static/update-banner.js";
import { isCrowdEffect, render as renderCrowd, toWav, CROWD_EFFECTS } from "/static/crowd-sfx.js";
import { createUpscaler } from "/static/stage-upscale.js";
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
const stageRoot = document.getElementById("stage-root");
// Coarse videos (360p, 480p) drawn sharper by the GPU, if the host leaves it on
const upscaler = createUpscaler(videoEl, stageRoot);
window.stageUpscale = upscaler;

const nowPlayingPill = document.getElementById("now-playing-pill");
const hudSongTitle = document.getElementById("hud-song-title");
const hudRequester = document.getElementById("hud-requester");
const hudModeTag = document.getElementById("hud-mode-tag");
const hudNextPill = document.getElementById("hud-next-pill");
const hudNextTitle = document.getElementById("hud-next-title");
const hudNextRequester = document.getElementById("hud-next-requester");
const hudKeyPill = document.getElementById("hud-key-pill");
const stageToast = document.getElementById("stage-toast");
const transitionOverlay = document.getElementById("transition-overlay");
const transitionLabel = document.getElementById("transition-label");
const transitionTitle = document.getElementById("transition-title");
const transitionRequester = document.getElementById("transition-requester");
const scoreOverlay = document.getElementById("score-overlay");
const scoreEmoji = document.getElementById("score-emoji");
const scoreGuest = document.getElementById("score-guest");
const scoreNumber = document.getElementById("score-number");
const scoreSub = document.getElementById("score-sub");
const scoreSinger = document.getElementById("score-singer");
const scoreReactions = document.getElementById("score-reactions");
const scoreVoice = document.getElementById("score-voice");
const scoreStars = document.getElementById("score-stars");
const scoreStarsEmoji = document.getElementById("score-stars-emoji");
const scoreStarsNumber = document.getElementById("score-stars-number");
const scoreStarsSub = document.getElementById("score-stars-sub");
const reactionLayer = document.getElementById("reaction-layer");
const ratePill = document.getElementById("rate-pill");
const ratePillVotes = document.getElementById("rate-pill-votes");

const lyricsOverlay = document.getElementById("lyrics-overlay");
// Two rows of lyrics. Which one is sung (big, sweeping) and which waits (small) depends on
// the line style chosen in Control: "alternate" sings them in turn, top then bottom, so no
// text ever moves; "slide" and "instant" always sing the top row and move the next line up.
// The "classic" look sings them in turn too, both rows the same size.
const lyricRows = ["lyric-current", "lyric-next"].map((id) => ({
  el: document.getElementById(id),
  base: document.getElementById(`${id}-base`),
  fill: document.getElementById(`${id}-fill`),
  tag: document.getElementById(`${id}-tag`),
  count: document.getElementById(`${id}-count`),
}));
// The row being sung: the sweep draws on these.
let lyricCurrentEl = lyricRows[0].el;
let lyricCurrentBase = lyricRows[0].base;
let lyricCurrentFill = lyricRows[0].fill;

// Duets: lines marked (ช)/(ญ)/(พร้อม) in the lyrics are coloured by who sings them.
const SINGER_LABELS = { m: "♂ ชาย", f: "♀ หญิง", both: "♂♀ ร้องพร้อมกัน" };

function setSinger(el, singer) {
  if (singer) el.dataset.singer = singer;
  else delete el.dataset.singer;
}

function showSingers(line, nextLine, lineEl, nextEl) {
  const on = currentLyricsConfig.duet_colors !== false;
  const cur = on && line ? line.singer || null : null;
  const nxt = on && nextLine ? nextLine.singer || null : null;
  setSinger(lineEl, cur);
  setSinger(nextEl, nxt);
  // The tag sits beside the row being sung (whichever row that is), naming its singer;
  // in a rest it sits beside the line coming next, naming who comes in.
  const tagged = line ? lineEl : nextEl;
  const tag = line ? cur : nxt;
  lyricRows.forEach((row) => {
    const show = row.el === tagged && Boolean(tag);
    row.tag.hidden = !show;
    row.el.classList.toggle("has-tag", show);
    if (show) {
      row.tag.textContent = SINGER_LABELS[tag];
      setSinger(row.tag, tag);
    }
  });
}

let ws = null;
let audioCtx = null;
let audioReady = false;
let pitchNode = null;
// One step of the key (the −/+ buttons, ผู้ชาย −2, ผู้หญิง +2) is half a semitone:
// a whole semitone per step was too big a jump to find a comfortable key.
const KEY_STEP_SEMITONES = 0.5;
let masterGain = null;
let dryGain = null;
let vocalCutGain = null;
let aiInstGain = null;
// Every song at the same loudness (server: /api/loudness). songLevel sits before the
// key, EQ and enhancer; the AI music is raised back to the song's loudness, since
// without the singing it is 2-6 dB quieter. loudnessFor is the song the values are for.
let songLevel = null;
let roomVolume = 1; // the room's volume, kept for when the audio graph starts
let loudness = { song: 1, inst: 1 };
let loudnessFor = null;
let guideVocalIn = null; // AI vocal stem enters the guide-vocal effect chain here
let guideVocalOut = null; // guide vocal level
let eqNodes = [];
let enhancerBypassGain = null;
let enhancerWetGain = null;
let enhanceAuto = null; // per-song analysis that tunes the enhancer (see enhanceAutoTick)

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
  eq_preset: "flat",
  eq_bands: [0, 0, 0, 0, 0],
  audio_enhance: true,
  loudness_match: true,
  sfx_volume: 1.0,
};
let toastTimer = null;
let transitionTimer = null;
let scoreTimer = null;
let lastProgressSentAt = 0;
let shouldBePlaying = false;
let showCornerQr = true;
let guestRequestsEnabled = true;
let autoScoreEnabled = true;
let guestFeedback = { enabled: true, queue_id: null, rating_open: false, votes: 0 };
let listenMode = false;
let autoScoredQueueId = null;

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

const sfxBufferCache = new Map();

// ---- Synthesised concert crowd (applause, whistles, roar, screams, ovation) ----
// Each play uses a fresh take rendered in a worker, with a different crowd
// every time; the next take is rendered in the background as soon as one is used.
const CROWD_RATE = 48000;
const crowdReady = new Map(); // effect -> rendered take waiting to be played
const crowdPending = new Map(); // effect -> Promise of a take being rendered
let crowdWorker = null;
let crowdWorkerFailed = false;
let crowdJobId = 0;
const crowdJobs = new Map();

function getCrowdWorker() {
  if (crowdWorker || crowdWorkerFailed) return crowdWorker;
  try {
    crowdWorker = new Worker("/static/crowd-sfx-worker.js", { type: "module" });
    crowdWorker.onmessage = (event) => {
      const job = crowdJobs.get(event.data.id);
      if (!job) return;
      crowdJobs.delete(event.data.id);
      if (event.data.ok) job.resolve(event.data);
      else job.reject(new Error(event.data.error));
    };
    crowdWorker.onerror = () => {
      crowdWorkerFailed = true;
      crowdWorker = null;
      crowdJobs.forEach((job) => job.reject(new Error("crowd worker failed")));
      crowdJobs.clear();
    };
  } catch {
    crowdWorkerFailed = true;
    crowdWorker = null;
  }
  return crowdWorker;
}

function renderCrowdTake(effect) {
  if (crowdPending.has(effect)) return crowdPending.get(effect);
  const worker = getCrowdWorker();
  const promise = (
    worker
      ? new Promise((resolve, reject) => {
          const id = ++crowdJobId;
          crowdJobs.set(id, { resolve, reject });
          worker.postMessage({ id, effect, sampleRate: CROWD_RATE });
        }).catch(() => renderCrowd(effect, CROWD_RATE))
      : Promise.resolve().then(() => renderCrowd(effect, CROWD_RATE))
  ).finally(() => crowdPending.delete(effect));
  crowdPending.set(effect, promise);
  return promise;
}

function prepareCrowdTake(effect) {
  if (crowdReady.has(effect) || crowdPending.has(effect)) return;
  renderCrowdTake(effect)
    .then((take) => crowdReady.set(effect, take))
    .catch(() => {});
}

async function takeCrowd(effect) {
  let take = crowdReady.get(effect);
  if (take) {
    crowdReady.delete(effect);
  } else {
    take = await (crowdPending.get(effect) || renderCrowdTake(effect));
    crowdReady.delete(effect);
  }
  prepareCrowdTake(effect);
  return take;
}

// Have one take of every crowd effect ready so the first press plays at once.
setTimeout(() => CROWD_EFFECTS.forEach(prepareCrowdTake), 1500);

async function playCrowdSfx(effect, vol) {
  const take = await takeCrowd(effect);
  if (!audioCtx) {
    const url = URL.createObjectURL(new Blob([toWav(take)], { type: "audio/wav" }));
    const audio = new Audio(url);
    audio.volume = Math.min(1.0, Math.max(0.0, vol));
    audio.addEventListener("ended", () => URL.revokeObjectURL(url), { once: true });
    await audio.play().catch(() => URL.revokeObjectURL(url));
    return;
  }
  if (audioCtx.state === "suspended") {
    await audioCtx.resume().catch(() => {});
  }
  const buffer = audioCtx.createBuffer(2, take.left.length, take.sampleRate);
  buffer.copyToChannel(take.left, 0);
  buffer.copyToChannel(take.right, 1);
  const src = audioCtx.createBufferSource();
  src.buffer = buffer;
  const gainNode = audioCtx.createGain();
  gainNode.gain.value = vol;
  src.connect(gainNode);
  gainNode.connect(masterGain || audioCtx.destination);
  src.start(0);
}

async function playSfx(effect) {
  if (isCrowdEffect(effect)) {
    const vol = typeof lastAudioFx.sfx_volume === "number" ? lastAudioFx.sfx_volume : 1.0;
    try {
      await playCrowdSfx(effect, vol);
    } catch {
      // ignore render/playback errors
    }
    return;
  }
  const sfxUrl = `/static/sfx/${encodeURIComponent(effect)}.mp3`;
  const vol = typeof lastAudioFx.sfx_volume === "number" ? lastAudioFx.sfx_volume : 1.0;

  // Fallback to HTMLAudioElement if Web Audio API isn't unlocked yet
  if (!audioCtx) {
    try {
      const audio = new Audio(sfxUrl);
      audio.volume = Math.min(1.0, Math.max(0.0, vol));
      await audio.play();
    } catch {
      // ignore autoplay block
    }
    return;
  }

  if (audioCtx.state === "suspended") {
    await audioCtx.resume().catch(() => {});
  }

  try {
    let buffer = sfxBufferCache.get(effect);
    if (!buffer) {
      const resp = await fetch(sfxUrl);
      if (!resp.ok) return;
      const arr = await resp.arrayBuffer();
      buffer = await audioCtx.decodeAudioData(arr);
      sfxBufferCache.set(effect, buffer);
    }
    const src = audioCtx.createBufferSource();
    src.buffer = buffer;
    const gainNode = audioCtx.createGain();
    gainNode.gain.value = vol;
    src.connect(gainNode);
    gainNode.connect(masterGain || audioCtx.destination);
    src.start(0);
  } catch {
    // ignore decode/playback errors
  }
}

function handleSfxEvent(data) {
  playSfx(data.effect);
  if (data.effect === "score") {
    // The singing score in the middle; with the guests' stars too, the two side by side.
    const hasVoice = data.score != null;
    const gr = data.guest_rating;
    const hasStars = Boolean(gr && gr.votes > 0);
    scoreVoice.hidden = !hasVoice;
    scoreStars.hidden = !hasStars;
    if (hasVoice) {
      const sc = Number(data.score);
      scoreNumber.textContent = String(sc);
      scoreEmoji.textContent = sc >= 95 ? "👑" : sc >= 88 ? "🏆" : "🌟";
      scoreSub.textContent = sc >= 95 ? "เสียงระดับศิลปิน!" : sc >= 88 ? "ร้องได้สุดยอดมาก!" : "ไพเราะน่าฟัง!";
    }
    if (hasStars) {
      const avg = Math.max(0, Math.min(5, Number(gr.average) || 0));
      const full = Math.round(avg);
      scoreStarsNumber.textContent = avg.toFixed(1);
      scoreStarsEmoji.textContent = avg >= 4.5 ? "💖" : avg >= 3.5 ? "👏" : "🙂";
      scoreStarsSub.textContent = `${"★".repeat(full)}${"☆".repeat(5 - full)} จาก ${gr.votes} คน`;
    }
    const hasGuestName = Boolean(data.requester && data.requester !== "Host");
    if (hasGuestName) {
      scoreGuest.textContent = `🎤 ${data.requester}`;
      scoreGuest.hidden = false;
    } else {
      scoreGuest.textContent = "";
      scoreGuest.hidden = true;
    }
    scoreSinger.textContent = data.song_title || "";
    const totals = Object.entries(data.reactions || {}).filter(([, n]) => n > 0);
    scoreReactions.textContent = totals.map(([e, n]) => `${e} ${n}`).join("   ");
    scoreReactions.hidden = totals.length === 0;
    ratePill.hidden = true;
    scoreOverlay.hidden = false;
    clearTimeout(scoreTimer);
    scoreTimer = setTimeout(() => {
      scoreOverlay.hidden = true;
    }, hasStars ? 6500 : 4000);
  } else {
    const toastMap = {
      applause: "👏 ปรบมือให้ผู้ร้อง!",
      whistle: "😗 ผิวปากแซวกันทั้งฮอลล์!",
      roar: "🙌 ผู้ชมโห่ร้องสนั่น!",
      scream: "😍 แฟนคลับกรี๊ดลั่น!",
      ovation: "🏟️ ทั้งฮอลล์ลุกขึ้นปรบมือ!",
      cheer: "🎉 เยี่ยมมาก! เสียงเชียร์สนั่นเวที!",
      drumroll: "🥁 กลองรัวเตรียมลุ้น!",
      horn: "📯 แตรปาร์ตี้!",
      bell: "🔔 ติ๊ง! ผ่านฉลุย!",
      wow: "🤩 ว้าว! สุดยอด!",
      laugh: "😂 ฮากันทั้งห้อง!",
      buzzer: "❌ อ๊ะๆ ลองใหม่อีกท่อน!",
      countdown: "⏱ 3... 2... 1... ลุย!",
    };
    if (toastMap[data.effect]) {
      showToast(toastMap[data.effect]);
    }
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
  const fxBus = audioCtx.createGain();
  fxBus.gain.value = 1;
  songLevel = fxBus;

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

  // 3-Band Crossover Vocal Cut Network (instant fallback while AI separates)
  dryGain = audioCtx.createGain();
  dryGain.gain.value = 1;

  vocalCutGain = audioCtx.createGain();
  vocalCutGain.gain.value = 0;

  aiInstGain = audioCtx.createGain();
  aiInstGain.gain.value = 0;

  const splitter = audioCtx.createChannelSplitter(2);
  const merger = audioCtx.createChannelMerger(2);

  // Zero-Phase-Mismatch Side + Mono Bass Vocal Cut (Fallback while AI separates):
  // 1) Side_L = (L - R) * 0.5, Side_R = (R - L) * 0.5 -> zero Biquad phase shift (no hollow comb-filtering!)
  // 2) Bass_mono = LP_160Hz((L + R) * 0.5) -> restores center bass cleanly
  const sideLPos = audioCtx.createGain();
  sideLPos.gain.value = 0.5;
  const sideRNeg = audioCtx.createGain();
  sideRNeg.gain.value = -0.5;

  const sideRPos = audioCtx.createGain();
  sideRPos.gain.value = 0.5;
  const sideLNeg = audioCtx.createGain();
  sideLNeg.gain.value = -0.5;

  const bassSumL = audioCtx.createGain();
  bassSumL.gain.value = 0.5;
  const bassSumR = audioCtx.createGain();
  bassSumR.gain.value = 0.5;

  const bassLp = audioCtx.createBiquadFilter();
  bassLp.type = "lowpass";
  bassLp.frequency.value = 160;
  bassLp.Q.value = 0.707;

  const vocalBandMakeup = audioCtx.createGain();
  vocalBandMakeup.gain.value = 1.15;

  masterGain = audioCtx.createGain();
  masterGain.gain.value = roomVolume;

  // Transparent safety peak limiter before destination to prevent digital clipping/crackling
  const safetyLimiter = audioCtx.createDynamicsCompressor();
  safetyLimiter.threshold.value = -1.0;
  safetyLimiter.knee.value = 0.0;
  safetyLimiter.ratio.value = 20.0;
  safetyLimiter.attack.value = 0.001;
  safetyLimiter.release.value = 0.06;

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

  // Connect graph: (Dry / 3-Band Fallback / AI Instrumental) -> fxBus -> (pitchNode) -> EQ -> Enhancer -> Master
  // Dry path
  source.connect(dryGain);
  dryGain.connect(fxBus);

  // AI Instrumental path (chunk AudioBufferSources are connected to aiInstGain on demand)
  aiInstGain.connect(fxBus);
  buildGuideVocalChain(fxBus);

  // Vocal cut fallback path: (L - R) / (R - L) + mono bass (<160Hz)
  source.connect(splitter);
  splitter.connect(sideLPos, 0);
  splitter.connect(sideRNeg, 1);
  sideLPos.connect(merger, 0, 0);
  sideRNeg.connect(merger, 0, 0);

  splitter.connect(sideRPos, 1);
  splitter.connect(sideLNeg, 0);
  sideRPos.connect(merger, 0, 1);
  sideLNeg.connect(merger, 0, 1);

  splitter.connect(bassSumL, 0);
  splitter.connect(bassSumR, 1);
  bassSumL.connect(bassLp);
  bassSumR.connect(bassLp);
  bassLp.connect(merger, 0, 0);
  bassLp.connect(merger, 0, 1);

  merger.connect(vocalBandMakeup);
  vocalBandMakeup.connect(vocalCutGain);
  vocalCutGain.connect(fxBus);

  if (pitchNode) {
    fxBus.connect(pitchNode);
    pitchNode.connect(eqNodes[0]);
  } else {
    fxBus.connect(eqNodes[0]);
  }

  for (let i = 0; i < eqNodes.length - 1; i++) {
    eqNodes[i].connect(eqNodes[i + 1]);
  }

  // Audio Enhancer Chain (for old/noisy tracks):
  // 32Hz sub-rumble cut -> 280Hz de-mud (-2.5dB) -> 3.8kHz clarity (+3dB) -> 9kHz air (+2.5dB) -> 14.5kHz hiss cut -> Compressor + Makeup
  enhancerBypassGain = audioCtx.createGain();
  enhancerBypassGain.gain.value = 1;
  enhancerWetGain = audioCtx.createGain();
  enhancerWetGain.gain.value = 0;

  const rumbleHp = audioCtx.createBiquadFilter();
  rumbleHp.type = "highpass";
  rumbleHp.frequency.value = 32;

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
  compressor.threshold.value = -14;
  compressor.knee.value = 15;
  compressor.ratio.value = 2.0;
  compressor.attack.value = 0.012;
  compressor.release.value = 0.2;

  const enhancerMakeupGain = audioCtx.createGain();
  enhancerMakeupGain.gain.value = 1.25;

  // Harmonic exciter, beside the filter chain: the band above 2.5 kHz is driven into a
  // soft saturator, and only the new harmonics above 4 kHz are mixed back in. A dull
  // recording has lost its top end, so boosting it only raises hiss; this rebuilds it
  // from the presence band the recording still has. How much is mixed in is set per
  // song by the spectrum analysis below.
  const excHp1 = makeFilter("highpass", 2500);
  const excHp2 = makeFilter("highpass", 2500);
  const excMeter = audioCtx.createAnalyser();
  excMeter.fftSize = 2048;
  const excDrive = audioCtx.createGain();
  excDrive.gain.value = 1;
  const excShaper = audioCtx.createWaveShaper();
  excShaper.curve = makeExciterCurve();
  excShaper.oversample = "4x";
  const excPostHp1 = makeFilter("highpass", 4000);
  const excPostHp2 = makeFilter("highpass", 4000);
  const excLp = makeFilter("lowpass", 15000);
  const excOut = audioCtx.createGain();
  excOut.gain.value = 0;

  const eqOut = eqNodes[eqNodes.length - 1];
  eqOut.connect(enhancerBypassGain);
  enhancerBypassGain.connect(masterGain);

  eqOut.connect(rumbleHp);
  rumbleHp.connect(mudCut);
  mudCut.connect(clarityBoost);
  clarityBoost.connect(airShelf);
  airShelf.connect(hissLp);
  hissLp.connect(compressor);
  compressor.connect(enhancerMakeupGain);
  enhancerMakeupGain.connect(enhancerWetGain);
  enhancerWetGain.connect(masterGain);

  eqOut.connect(excHp1);
  excHp1.connect(excHp2);
  excHp2.connect(excMeter);
  excHp2.connect(excDrive);
  excDrive.connect(excShaper);
  excShaper.connect(excPostHp1);
  excPostHp1.connect(excPostHp2);
  excPostHp2.connect(excLp);
  excLp.connect(excOut);
  excOut.connect(compressor);

  // The song as recorded (before vocal cut, key or EQ) is what the analysis measures.
  const songMeter = audioCtx.createAnalyser();
  songMeter.fftSize = 4096;
  songMeter.smoothingTimeConstant = 0;
  source.connect(songMeter);

  enhanceAuto = {
    songMeter, excMeter, mudCut, clarityBoost, airShelf, excDrive, excOut,
    freq: new Float32Array(songMeter.frequencyBinCount),
    wave: new Float32Array(songMeter.fftSize),
    excWave: new Float32Array(excMeter.fftSize),
    bands: null, frames: 0, excRms: 0, applied: null,
  };
  resetEnhanceAuto();
  setInterval(enhanceAutoTick, ENHANCE_TICK_MS);

  masterGain.connect(safetyLimiter);
  safetyLimiter.connect(audioCtx.destination);

  audioReady = true;
  videoEl.volume = 1; // the room volume is masterGain from here on
  applyAudioFx(lastAudioFx, false);
}

function makeFilter(type, freq) {
  const filter = audioCtx.createBiquadFilter();
  filter.type = type;
  filter.frequency.value = freq;
  filter.Q.value = 0.707;
  return filter;
}

// Saturator for the exciter. The linear part of tanh is taken out, so what comes out is
// the distortion alone: odd harmonics from the cubic term, even ones from x·x (its DC and
// low end fall to the 4 kHz high-pass after it).
function makeExciterCurve() {
  const n = 4096;
  const curve = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    const x = (i / (n - 1)) * 2 - 1;
    curve[i] = x - Math.tanh(2.5 * x) / 2.5 + 0.5 * x * x;
  }
  return curve;
}

// ---------------------------------------------------------------------------
// Per-song enhancer tuning
// The song's long-term spectrum is measured while it plays and compared with what is
// typical (the reference values are the medians of the songs in the cache, measured
// the same way). A song with a heavy 150–500 Hz band gets a deeper mud cut, a song
// short of 2–6 kHz more presence, and a song short of 6–14 kHz the exciter: the shelf
// boost stays as it was because there is little up there left to boost.
// The tuning only adds to what the fixed enhancer gave every song, never takes away:
// taking it away from songs brighter than typical made half of them sound duller.
// ---------------------------------------------------------------------------
const ENHANCE_TICK_MS = 200;
const ENHANCE_MIN_FRAMES = 10; // 2 s of music before the first change
const ENHANCE_TAU_S = 20; // a running mean for the first 20 s, then a moving average this long
const ENHANCE_GATE_RMS = 0.01; // quieter frames (intros, gaps, silence) are not measured
const ENHANCE_RAMP_S = 1.5;
const EXC_TARGET_RMS = 0.15; // level the band above 2.5 kHz is driven to, so every song saturates alike
const EXC_MAX_MIX = 1.5; // about +3.5 dB in 6–14 kHz on the dullest songs
const ENHANCE_DEFAULTS = { mud: -2.5, clarity: 3, air: 2.5, exciter: 0 };

function bandPowerDb(freq, binHz, lo, hi) {
  let sum = 0;
  const end = Math.min(freq.length, Math.ceil(hi / binHz));
  for (let k = Math.max(1, Math.floor(lo / binHz)); k < end; k++) {
    sum += Math.pow(10, freq[k] / 10);
  }
  return 10 * Math.log10(sum + 1e-20);
}

function clamp(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
}

// Spectral balance (dB) -> enhancer settings. Each starts at the fixed enhancer's value
// (ENHANCE_DEFAULTS) and goes only further, up to a limit that keeps a dull song from
// being pushed brighter than a typical one.
function enhanceSettingsFor(bal) {
  return {
    mud: clamp(-2.5 - 0.8 * (bal.mud + 4.7), -4, ENHANCE_DEFAULTS.mud),
    clarity: clamp(3 + 0.35 * (-8.5 - bal.presence), ENHANCE_DEFAULTS.clarity, 4.5),
    air: ENHANCE_DEFAULTS.air,
    exciter: clamp((-14 - bal.air) / 8, 0, 1),
  };
}

function resetEnhanceAuto() {
  const a = enhanceAuto;
  if (!a) return;
  a.bands = null;
  a.frames = 0;
  a.excRms = 0;
  setEnhanceParams(ENHANCE_DEFAULTS, null);
}

function setEnhanceParams(s, bal) {
  const a = enhanceAuto;
  const now = audioCtx.currentTime;
  a.mudCut.gain.setTargetAtTime(s.mud, now, ENHANCE_RAMP_S);
  a.clarityBoost.gain.setTargetAtTime(s.clarity, now, ENHANCE_RAMP_S);
  a.airShelf.gain.setTargetAtTime(s.air, now, ENHANCE_RAMP_S);
  // Drive brings the band to the same level every time; the output gain undoes it, so
  // the harmonics added stay in proportion to the song's own top end.
  const drive = a.excRms > 1e-4 ? clamp(EXC_TARGET_RMS / a.excRms, 1, 40) : 1;
  a.excDrive.gain.setTargetAtTime(drive, now, ENHANCE_RAMP_S);
  a.excOut.gain.setTargetAtTime((s.exciter * EXC_MAX_MIX) / drive, now, ENHANCE_RAMP_S);
  a.applied = { ...s, drive, balance: bal };
}

function enhanceAutoTick() {
  const a = enhanceAuto;
  if (!a || audioCtx.state !== "running" || videoEl.paused) return;

  a.songMeter.getFloatTimeDomainData(a.wave);
  let sq = 0;
  for (let i = 0; i < a.wave.length; i++) sq += a.wave[i] * a.wave[i];
  if (Math.sqrt(sq / a.wave.length) < ENHANCE_GATE_RMS) return;

  a.songMeter.getFloatFrequencyData(a.freq);
  const binHz = audioCtx.sampleRate / a.songMeter.fftSize;
  const frame = [
    [60, 14000],
    [150, 500],
    [2000, 6000],
    [6000, 14000],
  ].map(([lo, hi]) => Math.pow(10, bandPowerDb(a.freq, binHz, lo, hi) / 10));

  a.excMeter.getFloatTimeDomainData(a.excWave);
  let esq = 0;
  for (let i = 0; i < a.excWave.length; i++) esq += a.excWave[i] * a.excWave[i];
  const excRms = Math.sqrt(esq / a.excWave.length);

  // Averaged in power (not dB), so loud passages count for more, as they do to the ear.
  a.frames += 1;
  const alpha = Math.max(1 / a.frames, 1 - Math.exp(-ENHANCE_TICK_MS / 1000 / ENHANCE_TAU_S));
  a.bands = a.bands ? a.bands.map((p, i) => p + alpha * (frame[i] - p)) : frame;
  a.excRms += alpha * (excRms - a.excRms);
  if (a.frames < ENHANCE_MIN_FRAMES || a.frames % 5) return; // re-tune once a second

  const db = a.bands.map((p) => 10 * Math.log10(p + 1e-20));
  const bal = { mud: db[1] - db[0], presence: db[2] - db[1], air: db[3] - db[1] };
  setEnhanceParams(enhanceSettingsFor(bal), bal);
}

function applyAudioFx(fx, announce = true) {
  const prev = lastAudioFx;
  lastAudioFx = { ...fx };

  // Top right shows only what the singer needs: the key, when it isn't the original.
  // Vocal cut / guide changes still show as a toast.
  const keyLabel = fx.pitch_semitones > 0 ? `+${fx.pitch_semitones}` : `${fx.pitch_semitones}`;
  hudKeyPill.textContent = `Key: ${keyLabel}`;
  hudKeyPill.classList.toggle("active", fx.pitch_semitones !== 0);
  hudKeyPill.hidden = !fx.pitch_semitones;

  if (announce) {
    if (fx.vocal_cut && prev.guide_vocal !== fx.guide_vocal && prev.vocal_cut === fx.vocal_cut) {
      showToast(fx.guide_vocal ? "🎙 ลดเสียงร้อง: เสียงนักร้องเป็นไกด์เบาๆ" : "ตัดเสียงร้อง (AI ดนตรีล้วน)");
    } else if (prev.vocal_cut !== fx.vocal_cut) {
      if (fx.vocal_cut && fx.guide_vocal) {
        showToast("🎙 ลดเสียงร้อง: เสียงนักร้องเป็นไกด์เบาๆ");
      } else if (fx.vocal_cut) {
        const aiReady = Boolean(currentSong && aiVideoId === currentSong.video_id && aiChunks.length > 0);
        showToast(
          aiReady
            ? "ตัดเสียงร้อง (AI ดนตรีล้วน)"
            : "ตัดเสียงร้องชั่วคราว (กำลังรอ AI แยกเสียงดนตรี...)"
        );
      } else {
        showToast("เปิดเสียงร้อง (Vocal ON)");
      }
    } else if (prev.pitch_semitones !== fx.pitch_semitones) {
      showToast(`ปรับคีย์: ${keyLabel}`);
    } else if (prev.audio_enhance !== fx.audio_enhance) {
      showToast(fx.audio_enhance ? "โหมดเสียงคมชัด & ลด Noise: เปิด" : "โหมดเสียงคมชัด & ลด Noise: ปิด");
    }
  }

  if (!audioReady || !audioCtx) return;
  const now = audioCtx.currentTime;

  applyVocalGains();
  aiTick();

  if (pitchNode) {
    const semitoneParam = pitchNode.parameters.get("semitones");
    if (semitoneParam) {
      semitoneParam.setTargetAtTime((fx.pitch_semitones || 0) * KEY_STEP_SEMITONES, now, 0.03);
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

// ---------------------------------------------------------------------------
// AI instrumental chunk player
// The server separates songs in short chunks (10s, 20s, then 30s). Each chunk is
// decoded into an AudioBuffer and scheduled back-to-back in sync with <video>, with a
// short crossfade at every seam. Where no chunk is ready yet, the DSP vocal cut covers.
// ---------------------------------------------------------------------------
const AI_TICK_MS = 100;
const AI_RESYNC_S = 0.12;
const AI_FADE_S = 0.03;
const AI_SCHEDULE_AHEAD_S = 2.0;
const AI_RETRY_MS = 3000;

let aiVideoId = null;
let aiChunks = []; // sorted [{index, start, end}]
let aiCrossfadeS = 0.08;
const aiBuffers = new Map(); // index -> { inst: AudioBuffer, vocals: AudioBuffer }
const aiLoading = new Set(); // indices being fetched/decoded
const aiFailedAt = new Map(); // index -> timestamp of last failure
let aiVoices = []; // playing or scheduled sources
let aiCovering = false;
let aiAnnounced = false;

// Guide vocal: the AI vocal stem, softened into a quiet chorus so singers can follow
// the melody. EQ'd to a narrower band, doubled with two slowly modulated short delays
// (chorus), and given a short room reverb. Goes into fxBus, so key changes apply to it.
function makeReverbImpulse(ctx, seconds, decay) {
  const length = Math.floor(ctx.sampleRate * seconds);
  const impulse = ctx.createBuffer(2, length, ctx.sampleRate);
  for (let ch = 0; ch < 2; ch++) {
    const data = impulse.getChannelData(ch);
    for (let i = 0; i < length; i++) {
      data[i] = (Math.random() * 2 - 1) * Math.pow(1 - i / length, decay);
    }
  }
  return impulse;
}

function buildGuideVocalChain(destination) {
  guideVocalIn = audioCtx.createGain();
  guideVocalOut = audioCtx.createGain();
  guideVocalOut.gain.value = 0;

  const highpass = audioCtx.createBiquadFilter();
  highpass.type = "highpass";
  highpass.frequency.value = 140;
  const lowpass = audioCtx.createBiquadFilter();
  lowpass.type = "lowpass";
  lowpass.frequency.value = 9000;
  guideVocalIn.connect(highpass);
  highpass.connect(lowpass);

  const direct = audioCtx.createGain();
  direct.gain.value = 0.9;
  lowpass.connect(direct);
  direct.connect(guideVocalOut);

  // Two chorus voices, panned left/right, each with its own slow LFO on the delay time.
  [
    { delay: 0.018, depth: 0.0025, rate: 0.7, pan: -0.6 },
    { delay: 0.026, depth: 0.003, rate: 1.1, pan: 0.6 },
  ].forEach(({ delay, depth, rate, pan }) => {
    const d = audioCtx.createDelay(0.1);
    d.delayTime.value = delay;
    const lfo = audioCtx.createOscillator();
    lfo.frequency.value = rate;
    const lfoDepth = audioCtx.createGain();
    lfoDepth.gain.value = depth;
    lfo.connect(lfoDepth);
    lfoDepth.connect(d.delayTime);
    lfo.start();
    const g = audioCtx.createGain();
    g.gain.value = 0.3;
    const panner = audioCtx.createStereoPanner();
    panner.pan.value = pan;
    lowpass.connect(d);
    d.connect(g);
    g.connect(panner);
    panner.connect(guideVocalOut);
  });

  const reverb = audioCtx.createConvolver();
  reverb.buffer = makeReverbImpulse(audioCtx, 1.8, 2.5);
  const reverbGain = audioCtx.createGain();
  reverbGain.gain.value = 0.22;
  lowpass.connect(reverb);
  reverb.connect(reverbGain);
  reverbGain.connect(guideVocalOut);

  guideVocalOut.connect(destination);
}

function applyVocalGains() {
  if (!audioReady || !audioCtx || !dryGain) return;
  const now = audioCtx.currentTime;
  const fx = lastAudioFx;
  const strength = fx.vocal_cut ? (fx.vocal_cut_strength ?? 1.0) : 0.0;
  const levelled = fx.loudness_match !== false;
  const instUp = levelled ? loudness.inst : 1;
  const useAi = Boolean(fx.vocal_cut && aiCovering);
  const guide = Boolean(fx.vocal_cut && fx.guide_vocal);
  const guideLevel = guide ? (fx.guide_vocal_level ?? 0.5) : 0.0;
  // Before AI covers this part, a little of the original mix stands in for the guide.
  const dry = useAi ? 1 - strength : Math.max(1 - strength, guideLevel * 0.6);
  dryGain.gain.setTargetAtTime(dry, now, 0.04);
  aiInstGain.gain.setTargetAtTime(useAi ? strength * instUp : 0.0, now, 0.04);
  vocalCutGain.gain.setTargetAtTime(useAi ? 0.0 : strength, now, 0.04);
  if (guideVocalOut) {
    // Raised with the music, so the guide stays as soft beside it as it was meant to be.
    guideVocalOut.gain.setTargetAtTime(useAi ? guideLevel * strength * instUp : 0.0, now, 0.04);
  }
  if (songLevel) {
    songLevel.gain.setTargetAtTime(levelled ? loudness.song : 1, now, 0.25);
  }
}

const dbToGain = (db) => Math.pow(10, (Number(db) || 0) / 20);

async function loadLoudness(videoId) {
  if (!videoId) return;
  try {
    const resp = await fetch(`/api/loudness/${encodeURIComponent(videoId)}`);
    if (!resp.ok) return;
    const l = await resp.json();
    if (!currentSong || currentSong.video_id !== videoId) return;
    loudness = { song: dbToGain(l.song_gain_db), inst: dbToGain(l.inst_gain_db), measuredInst: l.inst_lufs != null };
    loudnessFor = videoId;
    applyVocalGains();
  } catch {
    // keep the song as it is
  }
}

function aiSetCovering(covering) {
  if (covering === aiCovering) return;
  aiCovering = covering;
  applyVocalGains();
  if (covering && !aiAnnounced && lastAudioFx.vocal_cut && videoEl.currentTime > 1.5) {
    showToast("✨ AI แยกเสียงร้องพร้อมแล้ว!");
  }
  if (covering) aiAnnounced = true;
}

function aiStopVoice(v) {
  if (!audioCtx || v.stopped) return;
  v.stopped = true;
  const now = audioCtx.currentTime;
  try {
    aiVoiceRamp(v, "cancelScheduledValues", now);
    aiVoiceRamp(v, "setTargetAtTime", 0, now, AI_FADE_S / 3);
    aiVoiceStopAt(v, now + AI_FADE_S * 2);
  } catch {
    // already stopped
  }
}

function aiStopAll() {
  aiVoices.forEach(aiStopVoice);
  aiVoices = [];
}

function aiReset(videoId) {
  aiStopAll();
  aiVideoId = videoId;
  aiChunks = [];
  aiBuffers.clear();
  aiLoading.clear();
  aiFailedAt.clear();
  aiAnnounced = false;
  aiSetCovering(false);
}

function aiAddChunk(chunk) {
  if (!chunk || aiChunks.some((c) => c.index === chunk.index)) return;
  aiChunks.push({ index: chunk.index, start: Number(chunk.start), end: Number(chunk.end) });
  aiChunks.sort((a, b) => a.start - b.start);
}

function aiChunkAt(t) {
  return aiChunks.find((c) => t >= c.start && t < c.end) || null;
}

function aiNextChunk(chunk) {
  return aiChunks.find((c) => Math.abs(c.start - chunk.end) < 0.002) || null;
}

function aiEnsureBuffer(chunk) {
  if (!chunk || !audioCtx) return null;
  const buf = aiBuffers.get(chunk.index);
  if (buf) return buf;
  if (aiLoading.has(chunk.index)) return null;
  const failedAt = aiFailedAt.get(chunk.index);
  if (failedAt && Date.now() - failedAt < AI_RETRY_MS) return null;

  const vid = aiVideoId;
  aiLoading.add(chunk.index);
  const base = `/api/instrumental/${encodeURIComponent(vid)}/chunk/${chunk.index}`;
  const load = (url) =>
    fetch(url)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.arrayBuffer();
      })
      .then((ab) => audioCtx.decodeAudioData(ab));
  Promise.all([load(base), load(`${base}?stem=vocals`)])
    .then(([inst, vocals]) => {
      if (vid !== aiVideoId) return;
      aiBuffers.set(chunk.index, { inst, vocals });
      aiTick();
    })
    .catch(() => {
      if (vid === aiVideoId) aiFailedAt.set(chunk.index, Date.now());
    })
    .finally(() => {
      if (vid === aiVideoId) aiLoading.delete(chunk.index);
    });
  return null;
}

function aiEvictBuffers(current) {
  // Keep memory bounded: only chunks around the playhead stay decoded.
  const keep = new Set([current.index - 1, current.index, current.index + 1, current.index + 2]);
  for (const idx of [...aiBuffers.keys()]) {
    if (!keep.has(idx)) aiBuffers.delete(idx);
  }
}

function aiStartVoice(chunk, buffers, when, offset, fadeIn) {
  // Instrumental and vocal stems start on the same clock tick, so they stay aligned.
  // Each stem has its own fade gain (for seams and resyncs); both are ramped together.
  const rate = videoEl.playbackRate || 1.0;
  const outputs = [
    { buffer: buffers.inst, dest: aiInstGain },
    { buffer: buffers.vocals, dest: guideVocalIn },
  ].filter((o) => o.buffer && o.dest);

  const srcs = [];
  const gains = [];
  outputs.forEach(({ buffer, dest }) => {
    const src = audioCtx.createBufferSource();
    src.buffer = buffer;
    src.playbackRate.value = rate;
    const fade = audioCtx.createGain();
    if (fadeIn > 0) {
      fade.gain.setValueAtTime(0, when);
      fade.gain.linearRampToValueAtTime(1, when + fadeIn);
    }
    src.connect(fade);
    fade.connect(dest);
    srcs.push({ src });
    gains.push(fade);
  });
  srcs.forEach(({ src }) => src.start(when, Math.max(0, offset)));

  const voice = { index: chunk.index, chunk, srcs, gains, ctxStart: when, offset, rate, next: null };
  srcs[0].src.onended = () => {
    aiVoices = aiVoices.filter((v) => v !== voice);
    gains.forEach((g) => {
      try {
        g.disconnect();
      } catch {
        // ignore
      }
    });
  };
  aiVoices.push(voice);
  return voice;
}

function aiVoiceRamp(v, method, ...args) {
  v.gains.forEach((g) => g.gain[method](...args));
}

function aiVoiceStopAt(v, when) {
  v.srcs.forEach(({ src }) => src.stop(when));
}

function aiVoicePosition(v, ctxTime) {
  return v.offset + (ctxTime - v.ctxStart) * v.rate;
}

function aiTick() {
  if (!audioReady || !audioCtx || !currentSong || aiVideoId !== currentSong.video_id) {
    aiSetCovering(false);
    return;
  }
  if (videoEl.paused || videoEl.seeking || !lastAudioFx.vocal_cut) {
    if (aiVoices.length) aiStopAll();
    aiSetCovering(false);
    return;
  }

  const t = videoEl.currentTime || 0;
  const now = audioCtx.currentTime;
  const rate = videoEl.playbackRate || 1.0;
  const chunk = aiChunkAt(t);
  if (!chunk) {
    if (aiVoices.length) aiStopAll();
    aiSetCovering(false);
    return;
  }

  const buffer = aiEnsureBuffer(chunk);
  const next = aiNextChunk(chunk);
  if (next) {
    aiEnsureBuffer(next);
    aiEnsureBuffer(aiNextChunk(next));
  }
  aiEvictBuffers(chunk);

  let voice = aiVoices.find((v) => v.index === chunk.index && !v.stopped && v.ctxStart <= now + 0.005);
  const expected = t - chunk.start;
  if (voice) {
    const drift = aiVoicePosition(voice, now) - expected;
    if (Math.abs(drift) > AI_RESYNC_S) {
      aiStopAll();
      voice = null;
    } else if (Math.abs(voice.rate - rate) > 1e-4) {
      // Follower stages nudge playbackRate to stay in sync: follow it and re-anchor.
      voice.offset = aiVoicePosition(voice, now);
      voice.ctxStart = now;
      voice.rate = rate;
      voice.srcs.forEach(({ src }) => src.playbackRate.setValueAtTime(rate, now));
      if (voice.next) {
        aiStopVoice(voice.next);
        aiVoices = aiVoices.filter((v) => v !== voice.next);
        voice.next = null;
        aiVoiceRamp(voice, "cancelScheduledValues", now);
        aiVoiceRamp(voice, "setValueAtTime", 1, now);
      }
    }
  }
  if (!voice && buffer) {
    aiStopAll();
    voice = aiStartVoice(chunk, buffer, now, expected, AI_FADE_S);
  }
  aiSetCovering(Boolean(voice));

  // Pre-schedule the next chunk exactly at the seam, with a short crossfade.
  if (voice && next && !voice.next) {
    const nextBuf = aiBuffers.get(next.index);
    const seamAt = voice.ctxStart + (chunk.end - chunk.start - voice.offset) / voice.rate;
    if (nextBuf && seamAt > now + 0.02 && seamAt - now < AI_SCHEDULE_AHEAD_S) {
      const xf = aiCrossfadeS / voice.rate;
      voice.next = aiStartVoice(next, nextBuf, seamAt, 0, xf);
      aiVoiceRamp(voice, "setValueAtTime", 1, seamAt);
      aiVoiceRamp(voice, "linearRampToValueAtTime", 0, seamAt + xf);
      aiVoiceStopAt(voice, seamAt + xf + 0.01);
    }
  }
}

setInterval(aiTick, AI_TICK_MS);

async function loadAiInstrumental(videoId) {
  if (!videoId) return;
  try {
    const resp = await fetch(`/api/ai-status/${encodeURIComponent(videoId)}`);
    if (!resp.ok) return;
    const st = await resp.json();
    if (videoId !== aiVideoId) return;
    if (typeof st.crossfade === "number") aiCrossfadeS = st.crossfade;
    (st.chunks || []).forEach(aiAddChunk);
    aiTick();
  } catch {
    // ignore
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
  autoScoreEnabled = st.auto_score_enabled !== false;
  guestFeedback = st.guest_feedback || guestFeedback;
  renderRatePill();
  const nextListenMode = Boolean(st.listen_mode);
  const listenModeChanged = nextListenMode !== listenMode;
  listenMode = nextListenMode;
  if (listenModeChanged) {
    showToast(listenMode ? "🎧 โหมดฟังเพลงเต็ม (เสียงนักร้องเต็มรูปแบบ)" : "🎤 โหมดคาราโอเกะ");
    if (currentSong) {
      hudModeTag.textContent = listenMode ? "LISTEN" : (currentSong.is_karaoke ? "KARAOKE" : "MV+SUB");
      hudModeTag.classList.toggle("sub-mode", listenMode || !currentSong.is_karaoke);
    }
  }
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
    if (Number(st.lyrics.font_scale) > 0) {
      lyricsOverlay.style.setProperty("--lyric-scale", String(st.lyrics.font_scale));
    }
    applyLyricBand(st.lyrics.band_color, st.lyrics.band_opacity);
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
      hudModeTag.textContent = listenMode ? "LISTEN" : (currentSong.is_karaoke ? "KARAOKE" : "MV+SUB");
      hudModeTag.classList.toggle("sub-mode", listenMode || !currentSong.is_karaoke);

      aiReset(currentSong.video_id);
      resetEnhanceAuto();
      loudness = { song: 1, inst: 1 };
      loudnessFor = null;
      loadLoudness(currentSong.video_id);

      videoEl.src = `/api/stream/${encodeURIComponent(currentSong.video_id)}`;
      videoEl.load();
      loadSubtitlesForSong(currentSong, currentLyricsConfig.lang, currentLyricsConfig.lrc_id);
      loadAiInstrumental(currentSong.video_id);
      if (prevSong) {
        showSongTransition("จบเพลงแล้ว • เพลงถัดไป", currentSong);
      }
    } else {
      aiReset(null);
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
  } else if (currentSong && incomingSong) {
    const modeChanged = Boolean(currentSong.is_karaoke) !== Boolean(incomingSong.is_karaoke);
    if (modeChanged) {
      currentSong.is_karaoke = Boolean(incomingSong.is_karaoke);
      hudModeTag.textContent = listenMode ? "LISTEN" : (currentSong.is_karaoke ? "KARAOKE" : "MV+SUB");
      hudModeTag.classList.toggle("sub-mode", listenMode || !currentSong.is_karaoke);
      if (
        !currentSong.is_karaoke &&
        currentLyricsData &&
        !currentLyricsData.has_subtitles &&
        currentLyricsConfig.mode !== "off"
      ) {
        showToast("ไม่พบซับ/เนื้อเพลงอัตโนมัติ (ค้นหาเพิ่มได้ที่ ⚙ ตั้งค่าเสียง & ซับ)");
      }
    }
    if (lyricsSourceChanged) {
      loadSubtitlesForSong(currentSong, currentLyricsConfig.lang, currentLyricsConfig.lrc_id);
    }
  }

  // Sync playback
  const pb = st.playback || {};
  shouldBePlaying = Boolean(pb.is_playing);
  if (typeof pb.volume === "number") {
    roomVolume = pb.volume;
    // Through Web Audio the room volume is masterGain. Some browsers (Safari) also apply
    // the element's own volume to it, which played 85% as 72% and 50% as 25%.
    videoEl.volume = audioReady ? 1 : pb.volume;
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
  if (typeof st.picture_sharpen === "boolean") upscaler.setEnabled(st.picture_sharpen);
}

// Lyrics run a little ahead of the voice, on every line: the eye needs the cue as the
// voice starts (a highlight that trails the singer is hard to sing along to), and the
// frame reaches the screen a little after it is drawn. A new line comes up this early too.
// The timing data starts each character as the voice starts it, so a syllable is only
// fully lit as it ends. How far ahead is a room setting (lyrics.lead_ms, set in Control),
// since the screen and speakers add their own delay; this is used until it arrives.
const LYRIC_LEAD_DEFAULT_MS = 500;
function lyricLeadMs() {
  const lead = currentLyricsConfig.lead_ms;
  return typeof lead === "number" ? lead : LYRIC_LEAD_DEFAULT_MS;
}

// The sweep runs along the text as it is laid out: a long line that wraps fills its first
// row, then the second, instead of the same horizontal span of every row at once.
let sweepRows = null; // [{l, t, r, b}] per visual row, relative to the line box
let sweepRowsKey = "";

function measureSweepRows() {
  const key = `${lyricCurrentBase.textContent}|${lyricCurrentEl.clientWidth}|${lyricCurrentEl.clientHeight}`;
  if (key === sweepRowsKey && sweepRows) return sweepRows;
  const box = lyricCurrentEl.getBoundingClientRect();
  const rows = [];
  for (const rc of lyricCurrentBase.getClientRects()) {
    if (rc.width < 1) continue;
    const row = { l: rc.left - box.left, t: rc.top - box.top, r: rc.right - box.left, b: rc.bottom - box.top };
    const last = rows[rows.length - 1];
    // Fragments of one row (bidi runs, mixed fonts) join; a new row starts lower down.
    if (last && Math.abs(row.t - last.t) < 2) {
      last.l = Math.min(last.l, row.l);
      last.r = Math.max(last.r, row.r);
      last.b = Math.max(last.b, row.b);
    } else {
      rows.push(row);
    }
  }
  sweepRows = rows;
  sweepRowsKey = key;
  return rows;
}

function setLyricSweep(progress) {
  const rows = progress > 0 ? measureSweepRows() : [];
  if (rows.length <= 1) {
    lyricCurrentFill.style.clipPath = "";
    lyricCurrentEl.style.setProperty("--sweep", `${(progress * 100).toFixed(2)}%`);
    return;
  }
  const total = rows.reduce((sum, row) => sum + (row.r - row.l), 0);
  let left = progress * total;
  const parts = [];
  rows.forEach((row, i) => {
    const rowW = row.r - row.l;
    const w = Math.min(rowW, Math.max(0, left));
    left -= rowW;
    if (w <= 0) return;
    // Room above the first row and below the last for Thai marks and the glow; between
    // rows the edge stays on the row, so the next row's marks aren't lit early.
    const t = i === 0 ? row.t - 12 : row.t;
    const b = i === rows.length - 1 ? row.b + 12 : row.b;
    const x0 = row.l - 12;
    const x1 = w >= rowW - 0.5 ? row.r + 12 : row.l + w;
    parts.push(`M${x0.toFixed(1)} ${t.toFixed(1)}H${x1.toFixed(1)}V${b.toFixed(1)}H${x0.toFixed(1)}Z`);
  });
  lyricCurrentFill.style.clipPath = parts.length ? `path('${parts.join("")}')` : "inset(0 100% 0 0)";
}

const lyricSweepResize = new ResizeObserver(() => {
  sweepRowsKey = "";
});
lyricRows.forEach((row) => lyricSweepResize.observe(row.el));

// A gap shorter than this between two lines keeps the line just sung on screen (fully lit)
// instead of flashing "♪ ... ♪" for a moment: two changes in a blink look jumpy.
const SHORT_GAP_MS = 1500;
const LYRIC_REST = "♪ ... ♪";
let lyricStyleShown = "";
let lyricLineShown = null; // what the sung row showed last frame: {idx, text}

function singRow(row) {
  if (lyricCurrentEl === row.el) return;
  lyricCurrentEl = row.el;
  lyricCurrentBase = row.base;
  lyricCurrentFill = row.fill;
  sweepRowsKey = "";
}

function setRowRole(row, sung) {
  row.el.classList.toggle("active", sung);
  row.el.classList.toggle("next", !sung);
  if (!sung) {
    row.fill.style.clipPath = "";
    row.el.style.setProperty("--sweep", "0%");
  }
}

// New text for a row; with fade it comes in softly (the row was showing something else).
function setRowText(row, text, fade) {
  if (row.base.textContent === text) return false;
  row.base.textContent = text;
  row.fill.textContent = text;
  if (fade && text) {
    row.el.classList.remove("swap-in");
    void row.el.offsetWidth; // restart the animation
    row.el.classList.add("swap-in");
  }
  return true;
}

// The band behind the lyrics: the host's colour and opacity (0 clear .. 100 solid). The
// blur behind it fades with it, and a faint band gives the words a dark outline.
function applyLyricBand(color, opacity) {
  if (!/^#[0-9a-f]{6}$/i.test(color || "") || typeof opacity !== "number") return;
  const a = Math.max(0, Math.min(100, opacity)) / 100;
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16));
  lyricsOverlay.style.setProperty("--band-bg", `rgba(${r}, ${g}, ${b}, ${a})`);
  lyricsOverlay.style.setProperty("--band-alpha", String(a));
  lyricsOverlay.style.setProperty(
    "--band-blur",
    a < 0.05 ? "none" : `saturate(${Math.round(100 + 80 * Math.min(1, a / 0.8))}%) blur(${Math.round(28 * Math.min(1, a / 0.8))}px)`,
  );
  lyricsOverlay.dataset.band = a < 0.5 ? "clear" : "solid";
}

function resetLyricRows(style) {
  lyricStyleShown = style;
  lyricLineShown = null;
  lyricsOverlay.dataset.lineStyle = style;
  lyricRows.forEach((row) => {
    row.el.style.transition = "";
    row.el.style.transform = "";
    row.el.classList.remove("swap-in");
    row.base.textContent = "";
    row.fill.textContent = "";
    row.count.hidden = true;
  });
}

// The classic look counts in to a line after a rest, as karaoke machines do: four dots
// above where it starts, one going out every COUNT_STEP_MS, the last as the line begins.
// Only after a rest at least COUNT_AFTER_REST_MS long (and before the first line).
const COUNT_DOTS = 4;
const COUNT_STEP_MS = 800;
const COUNT_AFTER_REST_MS = 4000;

function countDots(lines, upcomingIdx, nowMs) {
  const line = lines[upcomingIdx];
  if (!line) return 0;
  const rest = upcomingIdx === 0 ? Infinity : line.start_ms - lines[upcomingIdx - 1].end_ms;
  const until = line.start_ms - nowMs;
  if (rest < COUNT_AFTER_REST_MS || until <= 0 || until > COUNT_DOTS * COUNT_STEP_MS) return 0;
  return Math.min(COUNT_DOTS, Math.ceil(until / COUNT_STEP_MS));
}

function showCount(row, dots) {
  row.count.hidden = dots <= 0;
  const text = "●".repeat(Math.max(0, dots));
  if (row.count.textContent !== text) row.count.textContent = text;
}

// "slide": the line that waited below glides up into the sung row, growing as it goes, and
// the line just sung drifts up and fades out.
function slideUp(top, bottom, applyText) {
  const from = bottom.el.getBoundingClientRect();
  const fromSize = parseFloat(getComputedStyle(bottom.el).fontSize) || 1;
  const backdrop = top.el.parentElement;
  const old = top.el.cloneNode(true);
  old.removeAttribute("id");
  old.querySelectorAll("[id]").forEach((n) => n.removeAttribute("id"));
  const oldBox = top.el.getBoundingClientRect();
  const bdBox = backdrop.getBoundingClientRect();
  applyText();
  if (top.base.textContent && oldBox.width > 0) {
    Object.assign(old.style, {
      position: "absolute",
      left: `${oldBox.left - bdBox.left}px`,
      top: `${oldBox.top - bdBox.top}px`,
      width: `${oldBox.width}px`,
      margin: "0",
      pointerEvents: "none",
    });
    old.classList.add("lyric-leaving");
    backdrop.appendChild(old);
    setTimeout(() => old.remove(), 450);
  }
  const to = top.el.getBoundingClientRect();
  const toSize = parseFloat(getComputedStyle(top.el).fontSize) || 1;
  const dx = from.left + from.width / 2 - (to.left + to.width / 2);
  const dy = from.top - to.top;
  top.el.style.transition = "none";
  top.el.style.transformOrigin = "50% 0";
  top.el.style.transform = `translate(${dx}px, ${dy}px) scale(${fromSize / toSize})`;
  void top.el.offsetWidth;
  top.el.style.transition = "transform 0.34s cubic-bezier(0.2, 0.7, 0.2, 1)";
  top.el.style.transform = "";
  bottom.el.classList.remove("swap-in");
  void bottom.el.offsetWidth;
  bottom.el.classList.add("swap-in");
}

// Draw one frame of lyrics. sungIdx: the line being sung (or just sung, in a short gap),
// -1 in a longer rest; upcomingIdx: the next line to come in a rest.
function renderLyricRows(lines, sungIdx, progress, upcomingIdx, nowMs) {
  const style =
    currentLyricsConfig.look === "classic"
      ? "classic"
      : ["alternate", "slide", "instant"].includes(currentLyricsConfig.line_style)
        ? currentLyricsConfig.line_style
        : "alternate";
  if (style !== lyricStyleShown) resetLyricRows(style);
  const line = sungIdx >= 0 ? lines[sungIdx] : null;
  const nextLine = sungIdx >= 0 ? lines[sungIdx + 1] || null : lines[upcomingIdx] || null;

  if (style === "classic") {
    // Line i on row i % 2, the other row already showing the line after it; the text
    // changes at once, as on a karaoke machine. A rest shows only the coming line.
    if (line) {
      const sung = lyricRows[sungIdx % 2];
      const other = lyricRows[(sungIdx + 1) % 2];
      setRowRole(sung, true);
      setRowRole(other, false);
      singRow(sung);
      setRowText(sung, line.text, false);
      setRowText(other, nextLine ? nextLine.text : "", false);
      setLyricSweep(progress);
      lyricRows.forEach((row) => showCount(row, 0));
      showSingers(line, nextLine, sung.el, other.el);
    } else {
      const waits = lyricRows[upcomingIdx % 2];
      const rests = lyricRows[(upcomingIdx + 1) % 2];
      setRowRole(waits, false);
      setRowRole(rests, false);
      setRowText(waits, nextLine.text, false);
      setRowText(rests, "", false);
      showCount(waits, countDots(lines, upcomingIdx, nowMs));
      showCount(rests, 0);
      showSingers(null, nextLine, rests.el, waits.el);
    }
    return;
  }

  if (style === "alternate") {
    if (line) {
      // Line i is sung on row i % 2; the other row already shows the line after it.
      const sung = lyricRows[sungIdx % 2];
      const other = lyricRows[(sungIdx + 1) % 2];
      setRowRole(sung, true);
      setRowRole(other, false);
      singRow(sung);
      setRowText(sung, line.text, true);
      setRowText(other, nextLine ? nextLine.text : "", true);
      setLyricSweep(progress);
      showSingers(line, nextLine, sung.el, other.el);
    } else {
      // A rest: the coming line waits small on its own row, the other row rests.
      const waits = lyricRows[upcomingIdx % 2];
      const rests = lyricRows[(upcomingIdx + 1) % 2];
      setRowRole(waits, false);
      setRowRole(rests, false);
      setRowText(waits, nextLine.text, true);
      setRowText(rests, LYRIC_REST, true);
      showSingers(null, nextLine, rests.el, waits.el);
    }
    return;
  }

  const [top, bottom] = lyricRows;
  setRowRole(top, true);
  setRowRole(bottom, false);
  singRow(top);
  const topText = line ? line.text : LYRIC_REST;
  const bottomText = nextLine ? nextLine.text : "";
  const prev = lyricLineShown;
  const moved =
    style === "slide" &&
    line &&
    prev &&
    prev.idx !== sungIdx &&
    bottom.base.textContent === topText &&
    topText !== top.base.textContent;
  const apply = () => {
    setRowText(top, topText, false);
    setRowText(bottom, bottomText, style === "slide" && !moved);
  };
  if (moved) slideUp(top, bottom, apply);
  else apply();
  lyricLineShown = { idx: sungIdx, text: topText };
  setLyricSweep(line ? progress : 0);
  showSingers(line, nextLine, top.el, bottom.el);
}

function computeLineSweepProgress(line, nowMs) {
  // Server-made curve [[ms, fraction], ...] that follows the singer (pauses on breaths).
  const sw = line.sweep;
  if (Array.isArray(sw) && sw.length >= 2) {
    if (nowMs <= sw[0][0]) return 0;
    for (let i = 1; i < sw.length; i++) {
      const [t1, f1] = sw[i];
      if (nowMs < t1) {
        const [t0, f0] = sw[i - 1];
        return f0 + ((f1 - f0) * (nowMs - t0)) / Math.max(1, t1 - t0);
      }
    }
    return 1;
  }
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
      const nowMs = videoEl.currentTime * 1000 + effectiveOffset + lyricLeadMs();
      const lines = currentLyricsData.lines || [];

      let activeIdx = -1;
      for (let i = 0; i < lines.length; i++) {
        if (nowMs >= lines[i].start_ms && nowMs <= lines[i].end_ms) {
          activeIdx = i;
          break;
        }
      }
      let progress = 0;
      if (activeIdx !== -1) {
        progress = computeLineSweepProgress(lines[activeIdx], nowMs);
      } else {
        // Between lines: a short gap keeps the line just sung, fully lit.
        const nextIdx = lines.findIndex((ln) => ln.start_ms > nowMs);
        const prevIdx = nextIdx === -1 ? -1 : nextIdx - 1;
        if (
          prevIdx >= 0 &&
          lines[prevIdx].end_ms <= nowMs &&
          lines[nextIdx].start_ms - lines[prevIdx].end_ms < SHORT_GAP_MS
        ) {
          activeIdx = prevIdx;
          progress = 1;
        }
      }

      if (activeIdx !== -1) {
        renderLyricRows(lines, activeIdx, progress, -1, nowMs);
        lyricsOverlay.hidden = false;
      } else {
        // Show upcoming line during intro or instrumental gaps (up to 30s)
        const upIdx = lines.findIndex((ln) => ln.start_ms > nowMs && ln.start_ms - nowMs < 30000);
        if (upIdx !== -1) {
          renderLyricRows(lines, -1, 0, upIdx, nowMs);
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

// Keep AI instrumental chunks tightly synced with <video>
["play", "playing", "pause", "seeking", "seeked", "ratechange"].forEach((evt) => {
  videoEl.addEventListener(evt, aiTick);
});

// Report playback progress to backend periodically (Master Stage only)
videoEl.addEventListener("timeupdate", () => {
  if (!isMasterStage) return;
  if (
    !listenMode &&
    (autoScoreEnabled || guestFeedback.enabled) &&
    currentSong &&
    autoScoredQueueId !== currentSong.queue_id &&
    Number.isFinite(videoEl.duration) &&
    videoEl.duration > 15 &&
    videoEl.duration - videoEl.currentTime <= 4.5
  ) {
    autoScoredQueueId = currentSong.queue_id;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "auto_score", queue_id: currentSong.queue_id }));
    }
  }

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

// Stall watchdog. A stream that stops delivering (a dropped or starved connection, a busy
// network while other songs download) leaves <video> waiting forever, mid-song. When it
// should be playing but has not moved for STALL_RELOAD_MS, open the stream again on a new
// connection and carry on from the same spot.
const STALL_RELOAD_MS = 6000;
let stallAt = -1;
let stallSince = 0;
setInterval(() => {
  const now = performance.now();
  const t = videoEl.currentTime;
  const idle =
    !currentSong || !shouldBePlaying || videoEl.ended || !videoEl.src ||
    // Paused with data in hand: the browser blocked autoplay, not a stall.
    (videoEl.paused && videoEl.readyState >= 3);
  if (idle || Math.abs(t - stallAt) > 0.05) {
    stallAt = t;
    stallSince = now;
    return;
  }
  if (now - stallSince < STALL_RELOAD_MS) return;
  stallSince = now;
  console.warn(`[Stage] video stalled at ${t.toFixed(1)}s, reopening the stream`);
  pendingSeekTo = t;
  videoEl.src = `/api/stream/${encodeURIComponent(currentSong.video_id)}?resume=${Date.now()}`;
  videoEl.load();
  showToast("วิดีโอสะดุด กำลังโหลดต่อจากเดิม…");
}, 1000);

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
    reportScreen();
  };
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === "state") handleServerHello(data);
    if (data.type === "stage_role") {
      isMasterStage = Boolean(data.is_master);
      if (isMasterStage && videoEl.playbackRate !== 1.0) {
        videoEl.playbackRate = 1.0;
      }
    } else if (data.type === "state") {
      applyState(data);
    } else if (data.type === "progress") {
      syncFollowerToProgress(data);
    } else if (data.type === "stage_fullscreen") {
      fullscreenFromControl(Boolean(data.enter));
    } else if (data.type === "sfx") {
      handleSfxEvent(data);
    } else if (data.type === "reaction") {
      floatReaction(data.emoji, data.name);
    } else if (data.type === "rating") {
      if (guestFeedback.queue_id === data.queue_id) {
        guestFeedback.votes = data.votes;
        renderRatePill();
      }
    } else if (data.type === "ai_chunk_ready") {
      if (data.video_id === aiVideoId) {
        aiAddChunk(data.chunk);
        aiTick();
        if (!loudness.measuredInst && aiChunks.length >= 2) loadLoudness(data.video_id);
      }
    } else if (data.type === "ai_vocal_ready") {
      if (currentSong && data.video_id === currentSong.video_id) {
        loadAiInstrumental(data.video_id);
        loadLoudness(data.video_id); // the whole AI music measured now
        // The AI vocal map may re-time LRC lyrics to this exact recording.
        loadSubtitlesForSong(currentSong, currentLyricsConfig.lang, currentLyricsConfig.lrc_id);
      }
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

// --- Full screen from Control -------------------------------------------------------
// A page may go full screen only after a tap on its own screen: when Control asks, try,
// and if the browser says no, ask for one tap anywhere. Leaving needs no tap.
const fsAsk = document.getElementById("fs-ask");

function reportScreen() {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(
      JSON.stringify({
        type: "stage_screen",
        fullscreen: Boolean(document.fullscreenElement),
        waiting_tap: !fsAsk.hidden,
      })
    );
  }
}

function enterFullscreenNow() {
  fsAsk.hidden = true;
  reportScreen();
  // The same tap also turns the Stage's sound on, if that is still waiting for one.
  const unlock = document.getElementById("unlock-overlay");
  if (unlock && !unlock.hidden && getComputedStyle(unlock).display !== "none") btnUnlockAudio.click();
  if (document.fullscreenElement) return;
  document.documentElement.requestFullscreen?.().catch(() => {});
}

function askForTap() {
  fsAsk.hidden = false;
  reportScreen();
}

function fullscreenFromControl(enter) {
  if (!enter) {
    fsAsk.hidden = true;
    reportScreen();
    if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
    return;
  }
  if (document.fullscreenElement) return;
  const tried = document.documentElement.requestFullscreen?.();
  if (!tried) {
    askForTap();
    return;
  }
  tried.catch(askForTap); // no tap here yet: ask for one
}

fsAsk.addEventListener("pointerdown", (ev) => {
  ev.preventDefault();
  ev.stopPropagation();
  enterFullscreenNow();
});
fsAsk.addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" || ev.key === " ") enterFullscreenNow();
});
document.addEventListener("fullscreenchange", () => {
  if (document.fullscreenElement) fsAsk.hidden = true;
  reportScreen();
});

// Operator buttons appear while the mouse moves, and hide 3 s after it stops.
let pointerTimer = null;
document.addEventListener("pointermove", () => {
  stageRoot.classList.add("pointer-active");
  clearTimeout(pointerTimer);
  pointerTimer = setTimeout(() => stageRoot.classList.remove("pointer-active"), 3000);
});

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

// Diagnostics for testing AI chunk playback: open /stage?debug=1 and read
// document.body.dataset.aiDebug (updated 4x per second).
if (new URLSearchParams(location.search).has("debug")) {
  setInterval(() => {
    const now = audioCtx ? audioCtx.currentTime : 0;
    document.body.dataset.aiDebug = JSON.stringify({
      t: Number((videoEl.currentTime || 0).toFixed(2)),
      paused: videoEl.paused,
      chunks: aiChunks.map((c) => c.index),
      covering: aiCovering,
      voices: aiVoices
        .filter((v) => !v.stopped)
        .map((v) => ({
          i: v.index,
          stems: v.srcs.length,
          startsIn: Number((v.ctxStart - now).toFixed(2)),
          drift: Number((aiVoicePosition(v, now) - (videoEl.currentTime - v.chunk.start)).toFixed(3)),
        })),
      gains: aiInstGain
        ? {
            ai: +aiInstGain.gain.value.toFixed(2),
            dsp: +vocalCutGain.gain.value.toFixed(2),
            dry: +dryGain.gain.value.toFixed(2),
            guide: guideVocalOut ? +guideVocalOut.gain.value.toFixed(2) : null,
          }
        : null,
    });
  }, 250);
}


// ----- Guests' reactions and stars ------------------------------------------------

function renderRatePill() {
  const show = Boolean(guestFeedback.enabled && guestFeedback.rating_open && !listenMode) && scoreOverlay.hidden;
  ratePill.hidden = !show;
  ratePillVotes.textContent = guestFeedback.votes ? `• ${guestFeedback.votes} โหวต` : "";
}

const MAX_FLOATING = 40; // more at once is a blur, and slows the video on small machines

function floatReaction(emoji, name) {
  if (!emoji || reactionLayer.childElementCount >= MAX_FLOATING) return;
  const el = document.createElement("div");
  el.className = "reaction-float";
  el.style.left = `${70 + Math.random() * 26}%`;
  el.style.setProperty("--drift", `${(Math.random() - 0.5) * 80}px`);
  el.style.animationDuration = `${3.2 + Math.random() * 1.4}s`;
  const face = document.createElement("span");
  face.className = "reaction-emoji";
  face.textContent = emoji;
  el.appendChild(face);
  if (name) {
    const who = document.createElement("span");
    who.className = "reaction-name";
    who.textContent = name;
    el.appendChild(who);
  }
  el.addEventListener("animationend", () => el.remove());
  reactionLayer.appendChild(el);
}
