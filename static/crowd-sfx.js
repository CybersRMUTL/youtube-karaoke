// Concert crowd sound effects, synthesised from scratch (no audio files).
//
// Every call renders a fresh take: a crowd of individual clappers, voices and
// whistlers, each with its own hands, voice, timing, loudness, distance and
// place in the stereo field, mixed into a hall reverb. Nothing loops, so two
// plays of the same effect never sound identical.
//
// Pure JavaScript (no Web Audio), so it runs in a Worker, on the main thread,
// or in Node for testing. render(effect, sampleRate) -> { sampleRate, left, right }.

const TAU = Math.PI * 2;

export const CROWD_EFFECTS = ["applause", "whistle", "roar", "scream", "ovation"];

// ---------- small helpers ----------

const rand = (a, b) => a + Math.random() * (b - a);
const logRand = (a, b) => a * Math.pow(b / a, Math.random());
const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const semis = (s) => Math.pow(2, s / 12);

function gauss() {
  let u = 0;
  while (!u) u = Math.random();
  return Math.sqrt(-2 * Math.log(u)) * Math.cos(TAU * Math.random());
}

function panGains(p) {
  const a = ((clamp(p, -1, 1) + 1) * Math.PI) / 4;
  return [Math.cos(a), Math.sin(a)];
}

function smoothstep(x) {
  const t = clamp(x, 0, 1);
  return t * t * (3 - 2 * t);
}

class Biquad {
  constructor(type, freq, q, sr) {
    this.type = type;
    this.sr = sr;
    this.x1 = this.x2 = this.y1 = this.y2 = 0;
    this.set(freq, q);
  }

  set(freq, q) {
    const w = (TAU * Math.min(freq, this.sr * 0.45)) / this.sr;
    const cs = Math.cos(w);
    const al = Math.sin(w) / (2 * q);
    let b0;
    let b1;
    let b2;
    if (this.type === "bp") {
      b0 = al;
      b1 = 0;
      b2 = -al;
    } else if (this.type === "lp") {
      b0 = (1 - cs) / 2;
      b1 = 1 - cs;
      b2 = b0;
    } else {
      b0 = (1 + cs) / 2;
      b1 = -(1 + cs);
      b2 = b0;
    }
    const a0 = 1 + al;
    this.b0 = b0 / a0;
    this.b1 = b1 / a0;
    this.b2 = b2 / a0;
    this.a1 = (-2 * cs) / a0;
    this.a2 = (1 - al) / a0;
  }

  process(x) {
    const y = this.b0 * x + this.b1 * this.x1 + this.b2 * this.x2 - this.a1 * this.y1 - this.a2 * this.y2;
    this.x2 = this.x1;
    this.x1 = x;
    this.y2 = this.y1;
    this.y1 = y;
    return y;
  }
}

// Smooth random wander (low-passed noise), for pitch drift and loudness shimmer.
class Wander {
  constructor(rateHz, sr) {
    this.a = 1 - Math.exp((-TAU * rateHz) / sr);
    this.v = gauss();
    this.y = this.v;
    this.left = 0;
    this.hold = Math.max(1, Math.round(sr / (rateHz * 2)));
  }

  next() {
    if (--this.left <= 0) {
      this.v = gauss();
      this.left = this.hold;
    }
    this.y += this.a * (this.v - this.y);
    return this.y;
  }
}

// A stereo layer with a dry pair and a reverb-send pair.
function makeBus(sr, dur) {
  const n = Math.ceil(sr * dur);
  return {
    sr,
    n,
    L: new Float32Array(n),
    R: new Float32Array(n),
    sL: new Float32Array(n),
    sR: new Float32Array(n),
  };
}

function busRms(bus) {
  // Loudest 400 ms window of the dry+send signal.
  const win = Math.round(bus.sr * 0.4);
  let best = 0;
  for (let s = 0; s < bus.n; s += Math.round(win / 2)) {
    let acc = 0;
    const e = Math.min(bus.n, s + win);
    for (let i = s; i < e; i++) {
      const m = (bus.L[i] + bus.R[i] + bus.sL[i] + bus.sR[i]) * 0.5;
      acc += m * m;
    }
    best = Math.max(best, Math.sqrt(acc / win));
  }
  return best;
}

// Add a layer into the mix at a chosen loudness, so layers balance the same
// way however many people happen to be in them.
function mixLayer(master, layer, level) {
  const rms = busRms(layer);
  if (rms <= 1e-9) return;
  const g = level / rms;
  for (let i = 0; i < master.n; i++) {
    master.L[i] += layer.L[i] * g;
    master.R[i] += layer.R[i] * g;
    master.sL[i] += layer.sL[i] * g;
    master.sR[i] += layer.sR[i] * g;
  }
}

// ---------- hall reverb (Freeverb topology) ----------

function hallReverb(inL, inR, sr, { room = 0.86, damp = 0.3, predelay = 0.025 } = {}) {
  const n = inL.length;
  const scale = sr / 44100;
  const combT = [1116, 1188, 1277, 1356, 1422, 1491, 1557, 1617];
  const apT = [556, 441, 341, 225];
  const spread = 23;
  const fb = room * 0.28 + 0.7;
  const d = damp * 0.4;
  const pre = Math.round(predelay * sr);

  const chan = (input, extra) => {
    const combs = combT.map((t) => ({ buf: new Float32Array(Math.round((t + extra) * scale)), i: 0, f: 0 }));
    const aps = apT.map((t) => ({ buf: new Float32Array(Math.round((t + extra) * scale)), i: 0 }));
    const out = new Float32Array(n);
    for (let k = 0; k < n; k++) {
      const x = (k >= pre ? input[k - pre] : 0) * 0.015;
      let acc = 0;
      for (let c = 0; c < 8; c++) {
        const cb = combs[c];
        const y = cb.buf[cb.i];
        cb.f = y * (1 - d) + cb.f * d;
        cb.buf[cb.i] = x + cb.f * fb;
        if (++cb.i >= cb.buf.length) cb.i = 0;
        acc += y;
      }
      for (let a = 0; a < 4; a++) {
        const ap = aps[a];
        const y = ap.buf[ap.i];
        ap.buf[ap.i] = acc + y * 0.5;
        if (++ap.i >= ap.buf.length) ap.i = 0;
        acc = y - acc;
      }
      out[k] = acc * 3;
    }
    return out;
  };

  return [chan(inL, 0), chan(inR, spread)];
}

// ---------- hand claps ----------

// Real claps differ by how the hands meet: flat palms ring low (~800 Hz),
// fingers on palm ring high (~2.5 kHz). A bank of hand shapes, built once
// per sample rate; each clapper owns two of them.
const clapBanks = new Map();

function clapBank(sr) {
  if (clapBanks.has(sr)) return clapBanks.get(sr);
  const bank = [];
  for (let b = 0; b < 64; b++) {
    const len = Math.round(sr * 0.07);
    const buf = new Float32Array(len);
    const fc = logRand(650, 2800);
    const bp = new Biquad("bp", fc, rand(1.1, 3.2), sr);
    const bp2 = new Biquad("bp", fc * rand(1.6, 2.6), rand(2, 5), sr);
    const hp = new Biquad("hp", 250, 0.7, sr);
    const decay = rand(0.005, 0.014);
    const snap = rand(0.12, 0.4);
    const att = Math.max(1, Math.round(sr * rand(0.0002, 0.0007)));
    // Some claps have a tiny double hit (fingers land just before the palm).
    const flam = Math.random() < 0.35 ? Math.round(sr * rand(0.0008, 0.0025)) : 0;
    let peak = 0;
    for (let j = 0; j < len; j++) {
      const t = j / sr;
      let env = j < att ? j / att : Math.exp(-(j - att) / sr / decay);
      if (flam && j >= flam) env += 0.6 * Math.exp(-(j - flam) / sr / (decay * 0.8));
      const v = (Math.random() * 2 - 1) * env;
      const body = bp.process(v) * 3.2 + bp2.process(v) * 1.2;
      const y = hp.process(body * (1 - snap) + v * snap) * (t < 0.0005 ? 1.3 : 1);
      buf[j] = y;
      peak = Math.max(peak, Math.abs(y));
    }
    for (let j = 0; j < len; j++) buf[j] /= peak || 1;
    bank.push(buf);
  }
  clapBanks.set(sr, bank);
  return bank;
}

function addClap(bus, buf, t, amp, gl, gr, send, lpA, lp) {
  const i0 = Math.round(t * bus.sr);
  const len = Math.min(buf.length, bus.n - i0);
  let y = lp.y;
  for (let j = 0; j < len; j++) {
    y += lpA * (buf[j] * amp - y);
    const k = i0 + j;
    bus.L[k] += y * gl;
    bus.R[k] += y * gr;
    bus.sL[k] += y * gl * send;
    bus.sR[k] += y * gr * send;
  }
  lp.y = y;
}

// A crowd clapping freely (not in time with each other).
// shape(t) gives the overall excitement 0..1 at time t (seconds).
function addApplause(bus, { start = 0, end, people = 60, far = 150, shape = () => 1, rate = 4.4 }) {
  const sr = bus.sr;
  const bank = clapBank(sr);
  const total = people + far;
  for (let c = 0; c < total; c++) {
    const isFar = c >= people;
    const dist = isFar ? rand(0.6, 1) : Math.pow(Math.random(), 1.4) * 0.7;
    const amp = Math.exp(gauss() * 0.35) * (isFar ? 0.22 + 0.25 * (1 - dist) : 1 - 0.65 * dist);
    const [gl, gr] = panGains(rand(-0.95, 0.95) * (isFar ? 0.8 : 1));
    const send = 0.15 + 0.85 * dist;
    const cutoff = 11000 - 8000 * dist;
    const lpA = 1 - Math.exp((-TAU * cutoff) / sr);
    const lp = { y: 0 };
    const myRate = clamp(rate + gauss() * 0.75, 2.6, 6.8);
    const hands = [pick(bank), pick(bank)];
    // Most people start within a few hundred ms; a few join late.
    const join = Math.random() < 0.85 ? -Math.log(1 - Math.random()) * 0.16 : rand(0.3, 1.2);
    const t0 = start + join;
    const tStop = end - Math.pow(Math.random(), 0.6) * Math.min(2.2, (end - start) * 0.45);
    let t = t0 + rand(0, 1 / myRate);
    let k = 0;
    while (t < tStop) {
      const ex = shape(t);
      if (ex > 0.01) {
        const warm = Math.min(1, 0.45 + (t - t0) * 2.2);
        const remain = tStop - t;
        const tail = remain < 0.9 ? 0.35 + 0.65 * (remain / 0.9) : 1;
        const a = amp * ex * warm * tail * (0.8 + 0.4 * Math.random());
        addClap(bus, hands[k & 1 ? 1 : 0], t, a, gl, gr, send, lpA, lp);
      }
      k++;
      let ioi = (1 / myRate) * (1 + gauss() * 0.045);
      const remain = tStop - t;
      if (remain < 0.9) ioi *= 1 + (0.9 - remain) * 0.5; // slows down before stopping
      t += ioi;
    }
  }
}

// ---------- voices ----------

// Formants [freq, bandwidth] for shouted vowels (adult male); others scale.
const VOWELS = {
  u: [[330, 90], [820, 110], [2300, 160]],
  o: [[480, 90], [880, 110], [2550, 160]],
  a: [[780, 110], [1250, 120], [2650, 170]],
  e: [[560, 90], [1800, 130], [2600, 170]],
  ae: [[700, 100], [1650, 130], [2550, 170]],
  i: [[360, 80], [2250, 140], [3000, 200]],
};
const FORMANT_GAIN = [1, 0.62, 0.32];

// Pitch contours (semitones over 0..1) for crowd calls.
const CONTOURS = {
  woo: (u) => -4 + 6 * smoothstep(u / 0.18) + 1.2 * u - 7 * smoothstep((u - 0.78) / 0.22),
  yeah: (u) => 2 * smoothstep(u / 0.2) - 8 * smoothstep((u - 0.45) / 0.55),
  hey: (u) => 1 - 6 * smoothstep((u - 0.25) / 0.75),
  ooh: (u) => -2 + 4 * smoothstep(u / 0.4) - 5 * smoothstep((u - 0.7) / 0.3),
  scream: (u) => -3 + 5 * smoothstep(u / 0.12) + 1.5 * u - 4 * smoothstep((u - 0.85) / 0.15),
};

function polyBlep(t, dt) {
  if (t < dt) {
    const x = t / dt;
    return x + x - x * x - 1;
  }
  if (t > 1 - dt) {
    const x = (t - 1) / dt;
    return x * x + x + x + 1;
  }
  return 0;
}

// One person calling out: a glottal buzz plus breath through three moving
// formant filters, with pitch drift, jitter, vibrato and an amplitude shape.
function addVoice(bus, v) {
  const sr = bus.sr;
  const i0 = Math.max(0, Math.round(v.start * sr));
  const n = Math.min(Math.round(v.dur * sr), bus.n - i0);
  if (n <= 0) return;
  const contour = CONTOURS[v.call] || CONTOURS.woo;
  const fScale = v.formantScale || 1;
  const fromV = VOWELS[v.vowels[0]];
  const toV = VOWELS[v.vowels[1] || v.vowels[0]];
  const bwScale = v.bwScale || 1;
  const filters = fromV.map(([f, bw]) => new Biquad("bp", f * fScale, (f * fScale) / (bw * bwScale), sr));
  const tiltA = 1 - Math.exp((-TAU * (v.tilt || 1400)) / sr);
  const hp = new Biquad("hp", 120, 0.7, sr);
  const drift = new Wander(3, sr);
  const jitter = new Wander(40, sr);
  const shimmer = new Wander(8, sr);
  const vibRate = rand(4.5, 6.5);
  const vibDepth = v.vibrato ?? rand(0.1, 0.35);
  const att = Math.max(0.03, v.attack ?? rand(0.06, 0.18));
  const rel = Math.max(0.05, v.release ?? rand(0.2, 0.5));
  const dur = n / sr;
  const [gl, gr] = panGains(v.pan);
  const rough = v.rough || 0;
  const roughRate = rand(25, 60);
  let phase = Math.random();
  let tilt = 0;
  let roughPh = Math.random();
  for (let j = 0; j < n; j++) {
    const t = j / sr;
    const u = t / dur;
    if ((j & 31) === 0) {
      const m = smoothstep((u - 0.1) / 0.6);
      for (let k = 0; k < 3; k++) {
        const f = (fromV[k][0] + (toV[k][0] - fromV[k][0]) * m) * fScale;
        const bw = (fromV[k][1] + (toV[k][1] - fromV[k][1]) * m) * fScale * bwScale;
        // A high voice pushes its first formant up to its own pitch.
        const ff = k === 0 ? Math.max(f, v.f0 * 1.05) : f;
        filters[k].set(ff, ff / bw);
      }
    }
    const st = contour(u) + drift.next() * 0.35 + jitter.next() * 0.08 + vibDepth * Math.sin(TAU * vibRate * t);
    const f = v.f0 * semis(st);
    const dt = f / sr;
    phase += dt;
    if (phase >= 1) phase -= 1;
    const saw = 2 * phase - 1 - polyBlep(phase, dt);
    tilt += tiltA * (saw - tilt);
    const noise = Math.random() * 2 - 1;
    let src = tilt * (1 - v.breath) + noise * v.breath * 0.9;
    if (rough) {
      roughPh += roughRate / sr;
      src *= 1 - rough * 0.5 * (1 + Math.sin(TAU * roughPh));
    }
    let y = 0;
    for (let k = 0; k < 3; k++) y += filters[k].process(src) * FORMANT_GAIN[k];
    y = hp.process(y);
    const env = smoothstep(t / att) * smoothstep((dur - t) / rel) * (1 + shimmer.next() * 0.12);
    const s = y * env * v.gain;
    const k = i0 + j;
    bus.L[k] += s * gl;
    bus.R[k] += s * gr;
    bus.sL[k] += s * gl * v.send;
    bus.sR[k] += s * gr * v.send;
  }
}

const CALLS = [
  { call: "woo", vowels: ["u", "o"] },
  { call: "woo", vowels: ["o", "u"] },
  { call: "yeah", vowels: ["e", "a"] },
  { call: "yeah", vowels: ["ae", "a"] },
  { call: "ooh", vowels: ["o", "o"] },
  { call: "hey", vowels: ["e", "e"] },
  { call: "woo", vowels: ["a", "o"] },
];

// A crowd shouting and cheering. Men and women, near and far, each calling
// once or twice with their own vowel and pitch.
function addCrowdVoices(bus, { start = 0, end, people = 40, shape = () => 1, maxCall = 3.2 }) {
  for (let p = 0; p < people; p++) {
    const female = Math.random() < 0.55;
    const f0 = female ? logRand(200, 360) : logRand(105, 190);
    const dist = Math.random();
    const pan = rand(-0.9, 0.9);
    const calls = Math.random() < 0.55 ? 1 : 2;
    let t = start + (Math.random() < 0.8 ? -Math.log(1 - Math.random()) * 0.25 : rand(0, (end - start) * 0.6));
    for (let c = 0; c < calls && t < end - 0.4; c++) {
      const cl = pick(CALLS);
      const dur = Math.min(end - t, cl.call === "hey" ? rand(0.35, 0.7) : rand(1.0, maxCall));
      const ex = shape(t + dur * 0.3);
      addVoice(bus, {
        start: t,
        dur,
        f0: f0 * semis(gauss() * 1.2),
        call: cl.call,
        vowels: cl.vowels,
        formantScale: female ? rand(1.12, 1.22) : rand(0.95, 1.05),
        breath: rand(0.25, 0.55),
        tilt: rand(1100, 2200),
        rough: Math.random() < 0.3 ? rand(0.1, 0.35) : 0,
        gain: ex * Math.exp(gauss() * 0.4) * (1 - 0.6 * dist),
        pan,
        send: 0.3 + 0.7 * dist,
      });
      t += dur + rand(0.1, 0.8);
    }
  }
}

// Fans screaming: high, rough, bright voices.
function addScreams(bus, { start = 0, end, people = 18, shape = () => 1 }) {
  for (let p = 0; p < people; p++) {
    const f0 = logRand(480, 1050);
    const dist = Math.random();
    let t = start + (Math.random() < 0.7 ? -Math.log(1 - Math.random()) * 0.3 : rand(0, (end - start) * 0.5));
    const calls = Math.random() < 0.6 ? 1 : 2;
    for (let c = 0; c < calls && t < end - 0.4; c++) {
      const dur = Math.min(end - t, rand(0.8, 2.6));
      addVoice(bus, {
        start: t,
        dur,
        f0,
        call: "scream",
        vowels: [pick(["i", "ae", "e"]), pick(["i", "a", "ae"])],
        formantScale: rand(1.2, 1.35),
        bwScale: 2.4,
        breath: rand(0.3, 0.5),
        tilt: rand(2500, 4000),
        rough: rand(0.25, 0.6),
        vibrato: rand(0.3, 0.8),
        attack: rand(0.03, 0.08),
        gain: shape(t + 0.2) * Math.exp(gauss() * 0.35) * (1 - 0.55 * dist),
        pan: rand(-0.9, 0.9),
        send: 0.35 + 0.6 * dist,
      });
      t += dur + rand(0.2, 0.9);
    }
  }
}

// ---------- whistles ----------

// A human whistle is nearly a pure tone with a little breath noise around it.
function addWhistle(bus, w) {
  const sr = bus.sr;
  const i0 = Math.max(0, Math.round(w.start * sr));
  const n = Math.min(Math.round(w.dur * sr), bus.n - i0);
  if (n <= 0) return;
  const [gl, gr] = panGains(w.pan);
  const breathBp = new Biquad("bp", w.path(0), 12, sr);
  const wobble = new Wander(12, sr);
  const vibRate = rand(5, 7.5);
  let phase = 0;
  const dur = n / sr;
  for (let j = 0; j < n; j++) {
    const t = j / sr;
    const u = t / dur;
    const f = w.path(u) * (1 + wobble.next() * 0.004 + (w.vibrato || 0) * Math.sin(TAU * vibRate * t));
    if ((j & 63) === 0) breathBp.set(f, 10);
    phase += f / sr;
    if (phase >= 1) phase -= 1;
    const tone = Math.sin(TAU * phase) + (w.harsh || 0) * Math.sin(2 * TAU * phase) * 0.25;
    const breath = breathBp.process(Math.random() * 2 - 1) * (w.breath ?? 0.35);
    const env = w.env(u, t, dur);
    const s = (tone * 0.8 + breath) * env * w.gain;
    const k = i0 + j;
    bus.L[k] += s * gl;
    bus.R[k] += s * gr;
    bus.sL[k] += s * gl * w.send;
    bus.sR[k] += s * gr * w.send;
  }
}

const gateEnv = (a, r) => (u, t, dur) => smoothstep(t / a) * smoothstep((dur - t) / r);

// Kinds of whistle people do at gigs. Each returns one or more whistle notes.
const WHISTLE_KINDS = {
  // "fweet-fwoo": the classic two-note wolf whistle.
  wolf: (t, base) => [
    { start: t, dur: rand(0.22, 0.32), path: (u) => base * (1 + 1.3 * smoothstep(u * 1.2)), env: gateEnv(0.03, 0.05) },
    {
      start: t + rand(0.38, 0.5),
      dur: rand(0.45, 0.65),
      path: (u) => base * (1 + 1.15 * smoothstep(u / 0.35) - 1.35 * smoothstep((u - 0.35) / 0.65)),
      env: gateEnv(0.03, 0.12),
    },
  ],
  // Loud two-finger stadium whistle, long and piercing.
  finger: (t, base) => {
    const top = base * rand(2.1, 2.7);
    return [
      {
        start: t,
        dur: rand(0.7, 1.4),
        path: (u) => top * (0.82 + 0.18 * smoothstep(u / 0.12) - 0.08 * smoothstep((u - 0.85) / 0.15)),
        env: gateEnv(0.04, 0.08),
        harsh: 0.5,
        breath: 0.5,
        vibrato: 0.003,
        loud: 1.15,
      },
    ];
  },
  // Rising "wheeeee-oo".
  rise: (t, base) => [
    {
      start: t,
      dur: rand(0.6, 1.0),
      path: (u) => base * (1 + 1.2 * smoothstep(u / 0.7) - 0.4 * smoothstep((u - 0.8) / 0.2)),
      env: gateEnv(0.05, 0.1),
      vibrato: 0.004,
    },
  ],
  // Quick "tweet tweet tweet".
  tweets: (t, base) => {
    const notes = [];
    const count = 2 + Math.floor(Math.random() * 3);
    const f = base * rand(1.6, 2.2);
    for (let i = 0; i < count; i++) {
      notes.push({
        start: t + i * rand(0.17, 0.24),
        dur: rand(0.09, 0.13),
        path: (u) => f * (0.92 + 0.12 * Math.sin(Math.PI * u)),
        env: gateEnv(0.01, 0.03),
      });
    }
    return notes;
  },
};

function addWhistlers(bus, { start = 0, end, people = 4, kinds = ["wolf", "wolf", "rise", "rise", "tweets", "finger"], shape = () => 1 }) {
  for (let p = 0; p < people; p++) {
    const kind = pick(kinds);
    const base = logRand(1050, 1500);
    const dist = Math.pow(Math.random(), 1.5) * 0.8;
    const pan = rand(-0.85, 0.85);
    const gainP = Math.exp(gauss() * 0.25) * (1 - 0.6 * dist);
    let t = start + rand(0, (end - start) * 0.55);
    const reps = Math.random() < 0.4 ? 2 : 1;
    for (let r = 0; r < reps && t < end - 0.5; r++) {
      for (const note of WHISTLE_KINDS[kind](t, base)) {
        if (note.start + note.dur > end) continue;
        addWhistle(bus, {
          ...note,
          gain: gainP * (note.loud || 1) * shape(note.start),
          pan,
          send: 0.25 + 0.6 * dist,
        });
      }
      t += rand(1.1, 1.8);
    }
  }
}

// ---------- crowd wash: the thousands at the back ----------

function addWash(bus, { shape, lowHz = 400, highHz = 3000 }) {
  const sr = bus.sr;
  const hp = [new Biquad("hp", lowHz, 0.6, sr), new Biquad("hp", lowHz, 0.6, sr)];
  const lp = [new Biquad("lp", highHz, 0.6, sr), new Biquad("lp", highHz, 0.6, sr)];
  const flutter = [new Wander(18, sr), new Wander(18, sr)];
  for (let i = 0; i < bus.n; i++) {
    const ex = shape(i / sr);
    if (ex <= 0.001) continue;
    for (let c = 0; c < 2; c++) {
      const x = lp[c].process(hp[c].process(Math.random() * 2 - 1));
      const y = x * ex * (1 + 0.25 * flutter[c].next());
      if (c === 0) {
        bus.L[i] += y * 0.3;
        bus.sL[i] += y;
      } else {
        bus.R[i] += y * 0.3;
        bus.sR[i] += y;
      }
    }
  }
}

// ---------- excitement shapes ----------

function envelope(rise, holdUntil, end) {
  return (t) => {
    if (t < 0) return 0;
    if (t < rise) return 0.35 + 0.65 * smoothstep(t / rise);
    if (t < holdUntil) return 1;
    return Math.max(0, 1 - smoothstep((t - holdUntil) / (end - holdUntil)));
  };
}

// ---------- final mix ----------

function finish(master, { room = 0.86, damp = 0.3, wet = 0.55, targetRms = 0.14 } = {}) {
  const sr = master.sr;
  const [wL, wR] = hallReverb(master.sL, master.sR, sr, { room, damp });
  const left = new Float32Array(master.n);
  const right = new Float32Array(master.n);
  const hpL = new Biquad("hp", 45, 0.7, sr);
  const hpR = new Biquad("hp", 45, 0.7, sr);
  for (let i = 0; i < master.n; i++) {
    left[i] = hpL.process(master.L[i] + wL[i] * wet);
    right[i] = hpR.process(master.R[i] + wR[i] * wet);
  }
  // Loudness: loudest 400 ms window to a fixed RMS, then a soft limiter.
  const win = Math.round(sr * 0.4);
  let best = 0;
  for (let s = 0; s < master.n; s += Math.round(win / 2)) {
    let acc = 0;
    const e = Math.min(master.n, s + win);
    for (let i = s; i < e; i++) acc += (left[i] * left[i] + right[i] * right[i]) * 0.5;
    best = Math.max(best, Math.sqrt(acc / win));
  }
  const g = best > 1e-9 ? targetRms / best : 1;
  const knee = 0.75;
  const fadeN = Math.round(sr * 0.08);
  for (const ch of [left, right]) {
    for (let i = 0; i < ch.length; i++) {
      let x = ch[i] * g;
      const ax = Math.abs(x);
      if (ax > knee) x = Math.sign(x) * (knee + (1 - knee) * Math.tanh((ax - knee) / (1 - knee)));
      if (i > ch.length - fadeN) x *= (ch.length - i) / fadeN;
      ch[i] = x * 0.97;
    }
  }
  return { sampleRate: sr, left, right };
}

// ---------- the effects ----------

const RENDERERS = {
  // A full room of people clapping, with a couple of distant "woo"s.
  applause(sr) {
    const dur = 6.2;
    const end = 5.0;
    const master = makeBus(sr, dur);
    const shape = envelope(0.9, 2.8, end);
    const claps = makeBus(sr, dur);
    addApplause(claps, { start: 0, end, people: 55, far: 170, shape });
    mixLayer(master, claps, 1);
    const voices = makeBus(sr, dur);
    addCrowdVoices(voices, { start: 0.2, end: 3.6, people: 4, shape });
    mixLayer(master, voices, 0.16);
    const wash = makeBus(sr, dur);
    addWash(wash, { shape, lowHz: 900, highHz: 4500 });
    mixLayer(master, wash, 0.18);
    return finish(master, { room: 0.82, wet: 0.5 });
  },

  // Whistles from the crowd over a light cheer.
  whistle(sr) {
    const dur = 5.4;
    const end = 4.3;
    const master = makeBus(sr, dur);
    const shape = envelope(0.6, 2.5, end);
    const wh = makeBus(sr, dur);
    addWhistlers(wh, { start: 0, end, people: 5 });
    addWhistlers(wh, { start: 0, end: end * 0.6, people: 1, kinds: ["wolf"] });
    mixLayer(master, wh, 1);
    const claps = makeBus(sr, dur);
    addApplause(claps, { start: 0, end, people: 25, far: 70, shape });
    mixLayer(master, claps, 0.3);
    const voices = makeBus(sr, dur);
    addCrowdVoices(voices, { start: 0.1, end, people: 14, shape });
    mixLayer(master, voices, 0.22);
    return finish(master, { room: 0.84, wet: 0.45, targetRms: 0.1 });
  },

  // The audience roaring: "woo!", "yeah!", with applause underneath.
  roar(sr) {
    const dur = 6.0;
    const end = 4.8;
    const master = makeBus(sr, dur);
    const shape = envelope(0.5, 2.6, end);
    const voices = makeBus(sr, dur);
    addCrowdVoices(voices, { start: 0, end, people: 46, shape });
    mixLayer(master, voices, 1);
    const wash = makeBus(sr, dur);
    addWash(wash, { shape, lowHz: 300, highHz: 2400 });
    mixLayer(master, wash, 0.35);
    const claps = makeBus(sr, dur);
    addApplause(claps, { start: 0.15, end, people: 30, far: 90, shape });
    mixLayer(master, claps, 0.45);
    const wh = makeBus(sr, dur);
    addWhistlers(wh, { start: 0.3, end, people: 2, kinds: ["finger", "wolf"] });
    mixLayer(master, wh, 0.35);
    return finish(master, { room: 0.88, wet: 0.6 });
  },

  // Fans screaming for their idol.
  scream(sr) {
    const dur = 5.4;
    const end = 4.3;
    const master = makeBus(sr, dur);
    const shape = envelope(0.3, 2.4, end);
    const sc = makeBus(sr, dur);
    addScreams(sc, { start: 0, end, people: 22, shape });
    mixLayer(master, sc, 1);
    const voices = makeBus(sr, dur);
    addCrowdVoices(voices, { start: 0.1, end, people: 18, shape });
    mixLayer(master, voices, 0.4);
    const claps = makeBus(sr, dur);
    addApplause(claps, { start: 0.2, end, people: 25, far: 70, shape });
    mixLayer(master, claps, 0.35);
    return finish(master, { room: 0.88, wet: 0.6 });
  },

  // A whole arena at the end of a song: roar, screams, whistles and applause
  // swelling up, holding, then dying away.
  ovation(sr) {
    const dur = 9.4;
    const end = 8.0;
    const master = makeBus(sr, dur);
    const shape = envelope(1.2, 4.6, end);
    const claps = makeBus(sr, dur);
    addApplause(claps, { start: 0, end, people: 70, far: 230, shape, rate: 4.8 });
    mixLayer(master, claps, 0.8);
    const voices = makeBus(sr, dur);
    addCrowdVoices(voices, { start: 0, end: end - 1.2, people: 60, shape, maxCall: 3.6 });
    mixLayer(master, voices, 0.85);
    const sc = makeBus(sr, dur);
    addScreams(sc, { start: 0.3, end: end - 2, people: 10, shape });
    mixLayer(master, sc, 0.4);
    const wh = makeBus(sr, dur);
    addWhistlers(wh, { start: 0.4, end: end - 1.5, people: 6 });
    mixLayer(master, wh, 0.4);
    const wash = makeBus(sr, dur);
    addWash(wash, { shape, lowHz: 300, highHz: 3500 });
    mixLayer(master, wash, 0.4);
    return finish(master, { room: 0.9, damp: 0.35, wet: 0.65 });
  },
};

export function isCrowdEffect(effect) {
  return Object.prototype.hasOwnProperty.call(RENDERERS, effect);
}

export function render(effect, sampleRate = 48000) {
  const fn = RENDERERS[effect];
  if (!fn) throw new Error(`unknown crowd effect: ${effect}`);
  return fn(sampleRate);
}

// 16-bit PCM WAV, for playing through <audio> before Web Audio is unlocked.
export function toWav({ sampleRate, left, right }) {
  const n = left.length;
  const buf = new ArrayBuffer(44 + n * 4);
  const dv = new DataView(buf);
  const str = (o, s) => {
    for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i));
  };
  str(0, "RIFF");
  dv.setUint32(4, 36 + n * 4, true);
  str(8, "WAVE");
  str(12, "fmt ");
  dv.setUint32(16, 16, true);
  dv.setUint16(20, 1, true);
  dv.setUint16(22, 2, true);
  dv.setUint32(24, sampleRate, true);
  dv.setUint32(28, sampleRate * 4, true);
  dv.setUint16(32, 4, true);
  dv.setUint16(34, 16, true);
  str(36, "data");
  dv.setUint32(40, n * 4, true);
  let o = 44;
  for (let i = 0; i < n; i++) {
    dv.setInt16(o, Math.round(clamp(left[i], -1, 1) * 32767), true);
    dv.setInt16(o + 2, Math.round(clamp(right[i], -1, 1) * 32767), true);
    o += 4;
  }
  return buf;
}
