// Live upscaling for coarse videos on the Stage.
//
// A song whose picture is much smaller than the screen (a 360p or 480p karaoke rip on
// a 1080p projector) is drawn by the GPU into a canvas over the video, every frame:
// a Catmull-Rom bicubic upscale held to its 2x2 neighbourhood (no ringing halos round
// the lyrics), then contrast-adaptive sharpening (strongest on soft edges, light on
// edges already crisp). It adds no detail that isn't there, but edges and text come
// out clean instead of smeared. Nothing is downloaded: the video itself stays as it is.
//
// Videos at or near the screen's size are left to the browser. Without WebGL, or when
// the GPU drops the context, the plain video shows.

const VERT = `
attribute vec2 aPos;
varying vec2 vUv;
void main() {
  vUv = aPos * 0.5 + 0.5;
  gl_Position = vec4(aPos, 0.0, 1.0);
}`;

const FRAG = `
precision highp float;
uniform sampler2D uTex;
uniform vec2 uTexSize;
uniform float uSharp;
varying vec2 vUv;

vec3 tap(vec2 p) { return texture2D(uTex, p).rgb; }

void main() {
  vec2 px = 1.0 / uTexSize;
  vec2 sp = vUv * uTexSize;
  vec2 t1 = floor(sp - 0.5) + 0.5;
  vec2 f = sp - t1;
  // Catmull-Rom in 9 bilinear taps
  vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f));
  vec2 w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
  vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f));
  vec2 w3 = f * f * (-0.5 + 0.5 * f);
  vec2 w12 = w1 + w2;
  vec2 t0 = (t1 - 1.0) * px;
  vec2 t3 = (t1 + 2.0) * px;
  vec2 t12 = (t1 + w2 / w12) * px;
  vec3 c =
      (tap(vec2(t0.x, t0.y)) * w0.x + tap(vec2(t12.x, t0.y)) * w12.x + tap(vec2(t3.x, t0.y)) * w3.x) * w0.y
    + (tap(vec2(t0.x, t12.y)) * w0.x + tap(vec2(t12.x, t12.y)) * w12.x + tap(vec2(t3.x, t12.y)) * w3.x) * w12.y
    + (tap(vec2(t0.x, t3.y)) * w0.x + tap(vec2(t12.x, t3.y)) * w12.x + tap(vec2(t3.x, t3.y)) * w3.x) * w3.y;
  // No overshoot beyond the four nearest source pixels
  vec2 b = t1 * px;
  vec3 a00 = tap(b), a10 = tap(b + vec2(px.x, 0.0)), a01 = tap(b + vec2(0.0, px.y)), a11 = tap(b + px);
  c = clamp(c, min(min(a00, a10), min(a01, a11)), max(max(a00, a10), max(a01, a11)));
  // Contrast-adaptive sharpening against neighbours one source pixel away
  vec3 n = tap(vUv - vec2(0.0, px.y)), s = tap(vUv + vec2(0.0, px.y));
  vec3 e = tap(vUv + vec2(px.x, 0.0)), w = tap(vUv - vec2(px.x, 0.0));
  vec3 mn = min(c, min(min(n, s), min(e, w)));
  vec3 mx = max(c, max(max(n, s), max(e, w)));
  vec3 amp = sqrt(clamp(min(mn, 1.0 - mx) / max(mx, 1e-4), 0.0, 1.0));
  vec3 wt = -amp * uSharp;
  vec3 o = (c + (n + s + e + w) * wt) / (1.0 + 4.0 * wt);
  gl_FragColor = vec4(clamp(o, 0.0, 1.0), 1.0);
}`;

// Upscale only when the picture is at least this much smaller than where it is shown
const MIN_FACTOR = 1.2;
// CAS peak weight: 1/8 is gentle, 1/5 strong
const SHARPNESS = 1 / 6;

export function createUpscaler(video, container) {
  const canvas = document.createElement("canvas");
  canvas.className = "stage-upscale";
  canvas.setAttribute("aria-hidden", "true");
  canvas.hidden = true;
  video.after(canvas);

  let enabled = true;
  let active = false;
  let failed = false;
  let gl = null;
  let prog = null;
  let tex = null;
  let loc = {};
  let frameReq = 0;
  let view = { x: 0, y: 0, w: 0, h: 0 };

  function init() {
    if (gl || failed) return !!gl;
    gl = canvas.getContext("webgl", { alpha: false, antialias: false, depth: false, powerPreference: "high-performance" });
    if (!gl) {
      failed = true;
      return false;
    }
    const sh = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s) || "shader");
      return s;
    };
    try {
      prog = gl.createProgram();
      gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT));
      gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "link");
    } catch (err) {
      console.warn("Stage upscale: shader failed, showing the plain video", err);
      failed = true;
      gl = null;
      return false;
    }
    gl.useProgram(prog);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const aPos = gl.getAttribLocation(prog, "aPos");
    gl.enableVertexAttribArray(aPos);
    gl.vertexAttribPointer(aPos, 2, gl.FLOAT, false, 0, 0);
    tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
    loc = {
      size: gl.getUniformLocation(prog, "uTexSize"),
      sharp: gl.getUniformLocation(prog, "uSharp"),
    };
    gl.uniform1i(gl.getUniformLocation(prog, "uTex"), 0);
    return true;
  }

  canvas.addEventListener("webglcontextlost", (e) => {
    e.preventDefault();
    gl = null;
    failed = true; // the plain video from here on
    setActive(false);
  });

  // Where the picture sits on screen (object-fit: contain), in device pixels
  function layout() {
    const dpr = window.devicePixelRatio || 1;
    const cw = Math.max(1, Math.round(container.clientWidth * dpr));
    const ch = Math.max(1, Math.round(container.clientHeight * dpr));
    if (canvas.width !== cw || canvas.height !== ch) {
      canvas.width = cw;
      canvas.height = ch;
    }
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh) return 0;
    const scale = Math.min(cw / vw, ch / vh);
    const w = Math.round(vw * scale);
    const h = Math.round(vh * scale);
    view = { x: Math.floor((cw - w) / 2), y: Math.floor((ch - h) / 2), w, h };
    return scale;
  }

  function draw() {
    if (!active || !gl) return;
    const vw = video.videoWidth;
    const vh = video.videoHeight;
    if (!vw || !vh || video.readyState < 2) return;
    try {
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, video);
    } catch (err) {
      console.warn("Stage upscale: cannot read the video, showing it plain", err);
      failed = true;
      setActive(false);
      return;
    }
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clearColor(0, 0, 0, 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.viewport(view.x, view.y, view.w, view.h);
    gl.uniform2f(loc.size, vw, vh);
    gl.uniform1f(loc.sharp, SHARPNESS);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  const hasVfc = "requestVideoFrameCallback" in HTMLVideoElement.prototype;
  function loop() {
    frameReq = 0;
    if (!active) return;
    draw();
    frameReq = hasVfc ? video.requestVideoFrameCallback(loop) : requestAnimationFrame(loop);
  }

  function setActive(on) {
    if (on === active) return;
    active = on;
    canvas.hidden = !on;
    if (frameReq) {
      if (hasVfc) video.cancelVideoFrameCallback(frameReq);
      else cancelAnimationFrame(frameReq);
      frameReq = 0;
    }
    if (on) {
      draw(); // a paused video gets its picture at once
      loop();
    }
  }

  // Upscale this video here? Decided again on every new video and every resize.
  function update() {
    const scale = layout();
    const want = enabled && !failed && !!video.currentSrc && scale >= MIN_FACTOR && init();
    setActive(want);
    if (active) draw();
  }

  for (const evt of ["loadedmetadata", "resize", "emptied", "loadeddata", "seeked"]) {
    video.addEventListener(evt, update);
  }
  if (typeof ResizeObserver === "function") new ResizeObserver(update).observe(container);
  else window.addEventListener("resize", update);

  return {
    setEnabled(on) {
      if (enabled === !!on) return;
      enabled = !!on;
      update();
    },
    // For checks from the console: is the picture being upscaled, and from what size
    state() {
      return {
        enabled,
        active,
        failed,
        source: [video.videoWidth, video.videoHeight],
        shown: [view.w, view.h],
      };
    },
  };
}
