import { enableQueueDragSort } from "/static/drag-sort.js";
import { handleServerHello } from "/static/update-banner.js";

// A server started anew (by hand, or after a crash) has a new PIN, so this page's login is
// gone. The queue still shows (anyone may watch the room), but every button would be
// refused without a word: go to the login page instead.
let goingToLogin = false;
function goToLogin() {
  if (goingToLogin) return;
  goingToLogin = true;
  location.reload(); // /control serves the PIN page to a browser that is not logged in
}
const plainFetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const resp = await plainFetch(...args);
  if (resp.status === 401) {
    const url = new URL(resp.url || String(args[0]), location.href);
    if (url.origin === location.origin && url.pathname.startsWith("/api/")) goToLogin();
  }
  return resp;
};

// After the connection comes back (the server restarted), ask whether we are still in.
async function checkStillLoggedIn() {
  try {
    await fetch("/api/auth/remember", { cache: "no-store" }); // 401 → goToLogin
  } catch {
    /* server still starting: the next reconnect asks again */
  }
}
let wsWasOpen = false;

const connBadge = document.getElementById("conn-badge");
const searchForm = document.getElementById("search-form");
const searchInput = document.getElementById("search-input");
const searchMode = document.getElementById("search-mode");
const searchStatus = document.getElementById("search-status");
const resultsList = document.getElementById("results-list");

const npEmpty = document.getElementById("np-empty");
const npActive = document.getElementById("np-active");
const npThumb = document.getElementById("np-thumb");
const npTitle = document.getElementById("np-title");
const npChannel = document.getElementById("np-channel");
const npBadge = document.getElementById("np-badge");
const npRequester = document.getElementById("np-requester");

const timeCurrent = document.getElementById("time-current");
const timeDuration = document.getElementById("time-duration");
const seekSlider = document.getElementById("seek-slider");
const btnPlayPause = document.getElementById("btn-play-pause");
const btnNext = document.getElementById("btn-next");
const volumeSlider = document.getElementById("volume-slider");

const btnVocalCut = document.getElementById("btn-vocal-cut");
const btnGuideVocal = document.getElementById("btn-guide-vocal");
const guideVocalLevel = document.getElementById("guide-vocal-level");
const guideLevelRow = document.getElementById("guide-level-row");
const guideLevelOut = document.getElementById("guide-vocal-level-out");
let guideLevelDragging = false;
let guideLevelSendTimer = null;
const btnAudioEnhance = document.getElementById("btn-audio-enhance");
const btnLoudnessMatch = document.getElementById("btn-loudness-match");
const btnToggleSubs = document.getElementById("btn-toggle-subs");
const btnListenMode = document.getElementById("btn-listen-mode");
const btnListenShuffle = document.getElementById("btn-listen-shuffle");
const btnListenLoop = document.getElementById("btn-listen-loop");
const btnSaveNpPlaylist = document.getElementById("btn-save-np-playlist");
const vocalStrength = document.getElementById("vocal-strength");
const btnKeyDown = document.getElementById("btn-key-down");
const btnKeyUp = document.getElementById("btn-key-up");
const keyReadout = document.getElementById("key-readout");
const keyPresetBtns = document.querySelectorAll("[data-key-preset]");
const sfxBtns = document.querySelectorAll("[data-sfx]");
const sfxVolumeSlider = document.getElementById("sfx-volume-slider");
const btnToggleAutoScore = document.getElementById("btn-toggle-auto-score");
const btnToggleGuestFeedback = document.getElementById("btn-toggle-guest-feedback");

const lyricsMode = document.getElementById("lyrics-mode");
const foreignLyrics = document.getElementById("foreign-lyrics");
const videoQuality = document.getElementById("video-quality");
const pictureUpgrades = document.getElementById("picture-upgrades");
const playlistPrefetch = document.getElementById("playlist-prefetch");
const pictureSharpen = document.getElementById("picture-sharpen");
const duetColors = document.getElementById("duet-colors");
const lineStyle = document.getElementById("line-style");
const lyricLook = document.getElementById("lyric-look");
const lineStyleRow = document.getElementById("line-style-row");
// Lyric size on the Stage: −/+ on the main page and in settings, steps of 0.1
const FONT_SCALE_MIN = 1.0;
const FONT_SCALE_MAX = 3.0;
const FONT_SCALE_DEFAULT = 2.0;
// Pressed quickly several times: each press counts from the last one, not from the
// room state (which comes back a moment later).
let fontScaleWanted = null;
let fontScaleTimer = 0;
const bandColor = document.getElementById("band-color");
const bandOpacity = document.getElementById("band-opacity");
const bandOpacityReadout = document.getElementById("band-opacity-readout");
const leadReadout = document.getElementById("lead-readout");
const btnLeadMinus = document.getElementById("btn-lead-minus");
const btnLeadPlus = document.getElementById("btn-lead-plus");
// Room-wide lead of the lyrics over the voice (screen and speaker delay), in 50 ms steps.
const LYRIC_LEAD_STEP_MS = 50;
const LYRIC_LEAD_MIN_MS = 0;
const LYRIC_LEAD_MAX_MS = 1500;
const offsetReadout = document.getElementById("offset-readout");
const btnOffsetMinus = document.getElementById("btn-offset-minus");
const btnOffsetPlus = document.getElementById("btn-offset-plus");
const btnTapSync = document.getElementById("btn-tap-sync");
const lrcSourceBadge = document.getElementById("lrc-source-badge");
const npSubs = document.getElementById("np-subs");
const npSubSource = document.getElementById("np-sub-source");
const btnSubPaste = document.getElementById("btn-sub-paste");
const btnSubBad = document.getElementById("btn-sub-bad");
const btnSubReset = document.getElementById("btn-sub-reset");
const customLyricsDialog = document.getElementById("custom-lyrics-dialog");
const customLyricsSong = document.getElementById("custom-lyrics-song");
const customLyricsText = document.getElementById("custom-lyrics-text");
const customLyricsStatus = document.getElementById("custom-lyrics-status");
const btnCustomLyricsSave = document.getElementById("btn-custom-lyrics-save");
const btnCustomLyricsClear = document.getElementById("btn-custom-lyrics-clear");
const lrcSearchInput = document.getElementById("lrc-search-input");
const btnLrcSearch = document.getElementById("btn-lrc-search");
const lrcResultsList = document.getElementById("lrc-results");
const eqPresetBtns = document.querySelectorAll("[data-eq-preset]");
const eqProfilesEl = document.getElementById("eq-profiles");
const eqSaveForm = document.getElementById("eq-save-form");
const eqProfileName = document.getElementById("eq-profile-name");
const eqSaveMsg = document.getElementById("eq-save-msg");
let eqProfilesKey = "";
const eqBandInputs = document.querySelectorAll("[data-eq-band]");

const EQ_PRESETS = {
  flat: [0, 0, 0, 0, 0],
  karaoke: [4, 2, -5, 2, 4],
  bass: [5, -2, 0, 1, 2],
  edm: [6, -3, 0, 2, 3],
  clear: [1, 0, 2, 5, 6],
  warm: [3, 4, 1, -1, -2],
  // Punchy bass, bright top, clear vocal: 230 Hz is cut so the bass stands apart
  // instead of booming, and 910 Hz is left alone so the voice doesn't thin out.
  punch: [5, -3, 0, 3, 3],
};

const queueCount = document.getElementById("queue-count");
const mobQueueCount = document.getElementById("mob-queue-count");
const queueEmpty = document.getElementById("queue-empty");
const queueList = document.getElementById("queue-list");
const btnClearQueue = document.getElementById("btn-clear-queue");
const btnSaveQueuePlaylist = document.getElementById("btn-save-queue-playlist");

const leftTabBtns = document.querySelectorAll("[data-left-tab]");
const tabSearch = document.getElementById("tab-search");
const tabPlaylists = document.getElementById("tab-playlists");
const playlistCount = document.getElementById("playlist-count");
const playlistListView = document.getElementById("playlist-list-view");
const playlistDetailView = document.getElementById("playlist-detail-view");
const playlistCreateForm = document.getElementById("playlist-create-form");
const playlistNameInput = document.getElementById("playlist-name-input");
const playlistEmpty = document.getElementById("playlist-empty");
const playlistListEl = document.getElementById("playlist-list");
const btnPlaylistBack = document.getElementById("btn-playlist-back");
const playlistDetailTitle = document.getElementById("playlist-detail-title");
const btnPlaylistRename = document.getElementById("btn-playlist-rename");
const btnPlaylistDelete = document.getElementById("btn-playlist-delete");
const btnPlaylistPlayAll = document.getElementById("btn-playlist-play-all");
const btnPlaylistShuffle = document.getElementById("btn-playlist-shuffle");
const btnPlaylistAppend = document.getElementById("btn-playlist-append");
const tabHistory = document.getElementById("tab-history");
const historyCount = document.getElementById("history-count");
const historyFilter = document.getElementById("history-filter");
const historyList = document.getElementById("history-list");
const historyEmpty = document.getElementById("history-empty");
const playlistFilterAll = document.getElementById("playlist-filter-all");
const playlistFilterResults = document.getElementById("playlist-filter-results");
const playlistFilterEmpty = document.getElementById("playlist-filter-empty");
const playlistFilterOne = document.getElementById("playlist-filter-one");
const playlistSongsEmpty = document.getElementById("playlist-songs-empty");
const playlistSongsList = document.getElementById("playlist-songs-list");

const playlistPickerDialog = document.getElementById("playlist-picker-dialog");
const pickerSongName = document.getElementById("picker-song-name");
const pickerCreateForm = document.getElementById("picker-create-form");
const pickerNewName = document.getElementById("picker-new-name");
const pickerPlaylistList = document.getElementById("picker-playlist-list");
const qrJoinUrl = document.getElementById("qr-join-url");
const btnToggleGuest = document.getElementById("btn-toggle-guest");
const btnLogout = document.getElementById("btn-logout");
const ctrlQrBox = document.getElementById("ctrl-qr-box");
const ctrlQrDesc = document.getElementById("ctrl-qr-desc");
// Light / dark / follow the device. Remembered on this device only.
const COLOR_MODES = {
  auto: { icon: "🌓", label: "โหมดสี: ตามเครื่อง (กดเพื่อเปลี่ยนเป็นสว่าง)" },
  light: { icon: "☀️", label: "โหมดสี: สว่าง (กดเพื่อเปลี่ยนเป็นมืด)" },
  dark: { icon: "🌙", label: "โหมดสี: มืด (กดเพื่อให้ตามเครื่อง)" },
};
const colorModeBtn = document.getElementById("btn-color-mode");
const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");
let colorMode = localStorage.getItem("karaoke_color_mode") || "auto";

function applyColorMode() {
  if (!COLOR_MODES[colorMode]) colorMode = "auto";
  const dark = colorMode === "dark" || (colorMode === "auto" && darkQuery.matches);
  document.documentElement.dataset.dark = String(dark);
  if (colorModeBtn) {
    colorModeBtn.textContent = COLOR_MODES[colorMode].icon;
    colorModeBtn.title = COLOR_MODES[colorMode].label;
    colorModeBtn.setAttribute("aria-label", COLOR_MODES[colorMode].label);
  }
}

colorModeBtn?.addEventListener("click", () => {
  colorMode = { auto: "light", light: "dark", dark: "auto" }[colorMode] || "auto";
  localStorage.setItem("karaoke_color_mode", colorMode);
  applyColorMode();
});
darkQuery.addEventListener("change", applyColorMode);
applyColorMode();

const settingsDialog = document.getElementById("settings-dialog");
const btnOpenSettings = document.getElementById("btn-open-settings");
const btnOpenSettingsMob = document.getElementById("btn-open-settings-mob");
let ytdlpState = null;
const sfxDialog = document.getElementById("sfx-dialog");
const btnOpenSfx = document.getElementById("btn-open-sfx");
const btnOpenSfxMob = document.getElementById("btn-open-sfx-mob");
const mobTabs = document.querySelectorAll("[data-mob-view]");

let roomState = null;
let isDraggingSeek = false;
let ws = null;
let lastSearchData = null;
let lastSubMeta = { video_id: null, lrc_id: null, first_line_ms: 0, source: null };
let playlistsCache = [];
let activePlaylistId = null;
let historySongs = []; // played songs still downloaded (/api/library), last played first
let historyQueueId; // the playing song when the history was last loaded
let pickerTargetSong = null;

btnOpenSettings?.addEventListener("click", () => {
  settingsDialog.showModal();
  loadAppUpdateStatus();
  loadYtdlpStatus();
  loadTlsStatus();
  loadGuestPort();
  loadCacheStatus();
  loadBackup();
});
btnOpenSettingsMob?.addEventListener("click", () => {
  settingsDialog.showModal();
  loadAppUpdateStatus();
  loadYtdlpStatus();
  loadTlsStatus();
  loadGuestPort();
  loadCacheStatus();
});
btnOpenSfx?.addEventListener("click", () => sfxDialog.showModal());
btnOpenSfxMob?.addEventListener("click", () => sfxDialog.showModal());

function popButton(btn) {
  if (!btn) return;
  btn.classList.remove("is-popped");
  void btn.offsetWidth;
  btn.classList.add("is-popped");
}

function getQueuedVideoIds() {
  const ids = new Set();
  if (roomState?.current_song?.video_id) {
    ids.add(roomState.current_song.video_id);
  }
  (roomState?.queue || []).forEach((q) => ids.add(q.video_id));
  return ids;
}

function setMobileView(view) {
  document.body.dataset.mobView = view;
  mobTabs.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mobView === view);
  });
}

mobTabs.forEach((btn) => {
  btn.addEventListener("click", () => setMobileView(btn.dataset.mobView));
});
setMobileView("search");

function formatTime(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return "0:00";
  const total = Math.floor(sec);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

// Where a song already is in the room, said in words for the "already queued" question;
// null when it is not there. A song can still be requested again.
function whereQueued(state, videoId) {
  if (state?.current_song?.video_id === videoId) {
    return `กำลังเล่นอยู่ตอนนี้ (ขอโดย ${state.current_song.requested_by || "Host"})`;
  }
  const queue = state?.queue || [];
  const idx = queue.findIndex((q) => q.video_id === videoId);
  if (idx < 0) return null;
  const others = queue.filter((q) => q.video_id === videoId).length - 1;
  return `อยู่ในคิวลำดับที่ ${idx + 1} (ขอโดย ${queue[idx].requested_by || "Host"})`
    + (others > 0 ? ` และอีก ${others} ครั้ง` : "");
}

function confirmAgain(state, song) {
  const where = whereQueued(state, song.video_id);
  if (!where) return true;
  return window.confirm(`"${song.title}"\n${where}\n\nขอเพลงนี้เพิ่มอีกครั้งไหม?`);
}

// "+ คิว" from any list: asks first when the song is already in the room.
async function addToQueue(song, btn) {
  if (!confirmAgain(roomState, song)) return;
  if (btn) {
    btn.textContent = "✓ เพิ่มแล้ว!";
    btn.className = "btn-added is-popped";
  }
  await postJson("/api/queue/add", { ...song, requested_by: "Host", play_now: false });
}

// "+ คิว" in the playlist and history lists: it follows the live queue, so once a song
// is played and gone from the queue its button can add it again.
function queueAddButton(song, payloadFn) {
  const btn = makeButton({
    text: "+ คิว",
    className: "btn-secondary",
    ariaLabel: `เพิ่ม ${song.title} เข้าคิว`,
    onClick: (_e, b) => addToQueue(payloadFn(), b),
  });
  btn.dataset.queueVid = song.video_id;
  markQueueButton(btn, getQueuedVideoIds().has(song.video_id));
  return btn;
}

function markQueueButton(btn, inQueue) {
  btn.textContent = inQueue ? "✓ อยู่ในคิวแล้ว" : "+ คิว";
  btn.className = inQueue ? "btn-added" : "btn-secondary";
  btn.closest(".song-row")?.classList.toggle("in-queue", inQueue);
}

function syncQueueButtons() {
  const queued = getQueuedVideoIds();
  document.querySelectorAll("button[data-queue-vid]").forEach((btn) => {
    markQueueButton(btn, queued.has(btn.dataset.queueVid));
  });
}

async function postJson(url, body = {}) {
  const resp = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (resp.ok) {
    renderState(await resp.json());
  }
}

function renderProgress(position, duration, isPlaying) {
  if (!isDraggingSeek) {
    const dur = duration > 0 ? duration : 100;
    seekSlider.max = String(Math.floor(dur));
    seekSlider.value = String(Math.floor(Math.min(position, dur)));
  }
  timeCurrent.textContent = formatTime(position);
  timeDuration.textContent = formatTime(duration);
  btnPlayPause.textContent = isPlaying ? "⏸ หยุด" : "▶ เล่น";
}

function renderState(st) {
  roomState = st;
  const song = st.current_song;
  const qid = song ? song.queue_id : null;
  if (qid !== historyQueueId) {
    historyQueueId = qid;
    setTimeout(loadLibrary, 3000); // the server notes a song as played within ~2 s
  }

  if (song) {
    npEmpty.hidden = true;
    npActive.hidden = false;
    npBadge.hidden = false;
    npRequester.hidden = false;
    if (btnSaveNpPlaylist) btnSaveNpPlaylist.hidden = false;
    npThumb.src = song.thumbnail || "";
    npTitle.textContent = song.title;
    npChannel.textContent = song.channel;
    npRequester.textContent = `โดย ${song.requested_by || "Host"}`;
    npBadge.textContent = song.is_karaoke ? "KARAOKE ⇄" : "MV + SUB ⇄";
    npBadge.classList.toggle("sub", !song.is_karaoke);
    npBadge.setAttribute("aria-pressed", String(!song.is_karaoke));
  } else {
    npEmpty.hidden = false;
    npActive.hidden = true;
    npBadge.hidden = true;
    npRequester.hidden = true;
    if (btnSaveNpPlaylist) btnSaveNpPlaylist.hidden = true;
  }

  const pb = st.playback || {};
  renderProgress(pb.position || 0, pb.duration || 0, Boolean(pb.is_playing));
  if (typeof pb.volume === "number") {
    volumeSlider.value = String(pb.volume);
    showVolume(pb.volume);
  }

  const fx = st.audio_fx || {};
  // Vocal modes are exclusive: full cut, or guide (cut + soft chorus vocal).
  const guideOn = Boolean(fx.vocal_cut && fx.guide_vocal);
  const fullCut = Boolean(fx.vocal_cut) && !guideOn;
  btnVocalCut.setAttribute("aria-pressed", String(fullCut));
  btnVocalCut.classList.toggle("active", fullCut);
  btnVocalCut.textContent = fullCut ? "ตัดเสียงร้อง: เปิด" : "ตัดเสียงร้อง: ปิด";
  if (btnGuideVocal) {
    btnGuideVocal.setAttribute("aria-pressed", String(guideOn));
    btnGuideVocal.classList.toggle("active", guideOn);
    btnGuideVocal.textContent = guideOn ? "🎙 ลดเสียงร้อง: เปิด" : "🎙 ลดเสียงร้อง: ปิด";
  }
  if (guideLevelRow) guideLevelRow.hidden = !guideOn;
  // Don't fight the user's finger: ignore server echoes while the slider is being dragged.
  if (guideVocalLevel && typeof fx.guide_vocal_level === "number" && !guideLevelDragging) {
    guideVocalLevel.value = String(fx.guide_vocal_level);
    showGuideLevel();
  }
  if (typeof fx.vocal_cut_strength === "number") {
    vocalStrength.value = String(fx.vocal_cut_strength);
  }

  const pitch = fx.pitch_semitones || 0;
  keyReadout.textContent = pitch > 0 ? `+${pitch}` : `${pitch}`;
  keyPresetBtns.forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.keyPreset) === pitch);
  });

  const eqPreset = fx.eq_preset || "flat";
  eqPresetBtns.forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.eqPreset === eqPreset);
  });
  renderEqProfiles(st.eq_profiles || [], eqPreset);

  const enhanceOn = Boolean(fx.audio_enhance);
  btnAudioEnhance.setAttribute("aria-pressed", String(enhanceOn));
  btnAudioEnhance.classList.toggle("active", enhanceOn);
  btnAudioEnhance.textContent = enhanceOn ? "✨ เปิดอยู่" : "ปิดอยู่";
  const levelOn = fx.loudness_match !== false;
  btnLoudnessMatch.setAttribute("aria-pressed", String(levelOn));
  btnLoudnessMatch.classList.toggle("active", levelOn);
  btnLoudnessMatch.textContent = levelOn ? "เปิดอยู่" : "ปิดอยู่";

  if (typeof fx.sfx_volume === "number" && sfxVolumeSlider) {
    sfxVolumeSlider.value = String(fx.sfx_volume);
  }
  const bands = Array.isArray(fx.eq_bands) ? fx.eq_bands : [0, 0, 0, 0, 0];
  eqBandInputs.forEach((input, idx) => {
    const val = Number(bands[idx] ?? 0);
    input.value = String(val);
    const dbEl = document.getElementById(`eq-db-${idx}`);
    if (dbEl) dbEl.textContent = `${val > 0 ? "+" : ""}${val}dB`;
  });

  const lyr = st.lyrics || {};
  if (lyr.mode) {
    lyricsMode.value = lyr.mode;
  }
  if (duetColors && document.activeElement !== duetColors) {
    duetColors.value = lyr.duet_colors === false ? "off" : "on";
  }
  if (lineStyle && lyr.line_style && document.activeElement !== lineStyle) {
    lineStyle.value = lyr.line_style;
  }
  if (lyricLook && lyr.look && document.activeElement !== lyricLook) {
    lyricLook.value = lyr.look;
  }
  // The classic look always sings the rows in turn: its own way of changing lines.
  if (lineStyleRow) lineStyleRow.hidden = lyr.look === "classic";
  if (typeof lyr.font_scale === "number") renderFontScale(fontScaleWanted ?? lyr.font_scale);
  if (bandColor && lyr.band_color && document.activeElement !== bandColor) {
    bandColor.value = lyr.band_color;
  }
  if (bandOpacity && typeof lyr.band_opacity === "number" && document.activeElement !== bandOpacity) {
    bandOpacity.value = String(lyr.band_opacity);
    bandOpacityReadout.textContent = `${lyr.band_opacity}%`;
  }
  const subsOn = lyr.mode !== "off";
  btnToggleSubs.setAttribute("aria-pressed", String(subsOn));
  btnToggleSubs.classList.toggle("active", subsOn);
  btnToggleSubs.textContent = subsOn ? "ซับ: เปิด" : "ซับ: ปิด";
  if (typeof lyr.lead_ms === "number") {
    leadReadout.textContent = `${(lyr.lead_ms / 1000).toFixed(2)}s`;
    btnLeadMinus.disabled = lyr.lead_ms <= LYRIC_LEAD_MIN_MS;
    btnLeadPlus.disabled = lyr.lead_ms >= LYRIC_LEAD_MAX_MS;
  }
  const offsetSec = ((lyr.offset_ms || 0) / 1000).toFixed(1);
  offsetReadout.textContent = `${Number(offsetSec) > 0 ? "+" : ""}${offsetSec}s`;

  if (song && (lastSubMeta.video_id !== song.video_id || lastSubMeta.lrc_id !== (lyr.lrc_id || null))) {
    refreshSubtitleMeta(song.video_id, lyr.lrc_id || null);
  } else if (!song) {
    lastSubMeta = { video_id: null, lrc_id: null, first_line_ms: 0, source: null };
    lrcSourceBadge.textContent = "ไม่มีเพลง";
    lrcSourceBadge.className = "badge";
    if (npSubs) npSubs.hidden = true;
  }

  subtitleStatus = st.subtitle_status || {};
  prepStatus = st.prep_status || {};
  showYoutubeNotice(st.youtube_notice || null);
  renderQueue(st.queue || []);
  if (lastSearchData) {
    renderSearchResults(lastSearchData);
  }
  syncQueueButtons();

  const guestEnabled = st.guest_requests_enabled !== false;
  btnToggleGuest.setAttribute("aria-pressed", String(guestEnabled));
  btnToggleGuest.classList.toggle("active", guestEnabled);
  btnToggleGuest.textContent = guestEnabled
    ? "ระบบขอเพลงจาก Guest: เปิดอยู่"
    : "ระบบขอเพลงจาก Guest: ปิดอยู่";
  ctrlQrBox.hidden = !guestEnabled;
  qrJoinUrl.hidden = !guestEnabled;
  ctrlQrDesc.textContent = guestEnabled
    ? "ให้เพื่อนสแกน QR นี้ด้วยมือถือเพื่อค้นหาและเพิ่มเพลงเข้าคิวพร้อมชื่อผู้ร้องได้เลย"
    : "ปิดรับขอเพลงจากมือถืออยู่ — กดปุ่มด้านบนเพื่อเปิดให้เพื่อนสแกนขอเพลง";

  if (videoQuality && st.video_height && document.activeElement !== videoQuality) {
    videoQuality.value = String(st.video_height);
  }
  if (pictureUpgrades && typeof st.picture_upgrades === "boolean" && document.activeElement !== pictureUpgrades) {
    pictureUpgrades.value = st.picture_upgrades ? "on" : "off";
  }
  if (playlistPrefetch && typeof st.playlist_prefetch === "boolean" && document.activeElement !== playlistPrefetch) {
    playlistPrefetch.value = st.playlist_prefetch ? "on" : "off";
  }
  if (pictureSharpen && typeof st.picture_sharpen === "boolean" && document.activeElement !== pictureSharpen) {
    pictureSharpen.value = st.picture_sharpen ? "on" : "off";
  }
  if (foreignLyrics && st.foreign_lyrics && document.activeElement !== foreignLyrics) {
    foreignLyrics.value = st.foreign_lyrics;
  }

  const autoScoreOn = st.auto_score_enabled !== false;
  if (btnToggleAutoScore) {
    btnToggleAutoScore.setAttribute("aria-pressed", String(autoScoreOn));
    btnToggleAutoScore.classList.toggle("active", autoScoreOn);
    btnToggleAutoScore.textContent = autoScoreOn
      ? "🏆 คะแนนอัตโนมัติ: เปิด"
      : "🏆 คะแนนอัตโนมัติ: ปิด";
  }

  const feedbackOn = st.guest_feedback?.enabled !== false;
  if (btnToggleGuestFeedback) {
    btnToggleGuestFeedback.setAttribute("aria-pressed", String(feedbackOn));
    btnToggleGuestFeedback.classList.toggle("active", feedbackOn);
    btnToggleGuestFeedback.textContent = feedbackOn
      ? "💬 รีแอคชันและให้ดาวจาก Guest: เปิด"
      : "💬 รีแอคชันและให้ดาวจาก Guest: ปิด";
  }

  showStageScreens(st.stage_screens);

  const listenOn = Boolean(st.listen_mode);
  if (btnListenMode) {
    btnListenMode.setAttribute("aria-pressed", String(listenOn));
    btnListenMode.classList.toggle("active", listenOn);
    btnListenMode.textContent = listenOn ? "🎧 ฟังเพลง: เปิด (Enhanced)" : "🎧 ฟังเพลง: ปิด";
  }
  if (btnListenShuffle) {
    const shuffleOn = Boolean(st.listen_shuffle);
    btnListenShuffle.hidden = !listenOn;
    btnListenShuffle.setAttribute("aria-pressed", String(shuffleOn));
    btnListenShuffle.classList.toggle("active", shuffleOn);
    btnListenShuffle.textContent = shuffleOn ? "🔀 สุ่มเพลง: เปิด" : "🔀 สุ่มเพลง: ปิด";
  }
  if (btnListenLoop) {
    const loopOn = Boolean(st.listen_loop);
    btnListenLoop.hidden = !listenOn;
    btnListenLoop.setAttribute("aria-pressed", String(loopOn));
    btnListenLoop.classList.toggle("active", loopOn);
    btnListenLoop.textContent = loopOn ? "🔁 วนลูป: เปิด" : "🔁 วนลูป: ปิด";
  }

  if (btnSaveQueuePlaylist) {
    const hasAny = Boolean(st.current_song) || (st.queue || []).length > 0;
    btnSaveQueuePlaylist.hidden = !hasAny;
  }
}

function buildSongRow(
  song,
  {
    titlePrefix = "",
    showRequester = false,
    draggableHandle = false,
    inQueue = false,
    onToggleMode = null,
    lyricsBadge = false,
    actions = [],
  }
) {
  const li = document.createElement("li");
  li.className = inQueue ? "song-row in-queue" : "song-row";
  if (song.queue_id) {
    li.dataset.queueId = song.queue_id;
  }

  if (draggableHandle) {
    const handle = document.createElement("span");
    handle.className = "drag-handle";
    handle.textContent = "⠿";
    handle.title = "ลากเพื่อย้ายลำดับ";
    handle.setAttribute("aria-label", "ลากเพื่อย้ายลำดับ");
    li.appendChild(handle);
  }

  const img = document.createElement("img");
  img.className = "song-thumb";
  img.src = song.thumbnail || "";
  img.alt = "";
  img.loading = "lazy";

  const info = document.createElement("div");
  info.className = "song-info";

  const title = document.createElement("div");
  title.className = "song-title";
  title.textContent = `${titlePrefix}${song.title}`;
  title.title = [song.title, [song.channel, song.duration_text].filter(Boolean).join(" • ")].join("\n");

  // Queue rows are tight: who asked for the song sits at the end of the title line and
  // the length on the thumbnail, so neither hides behind the row's buttons.
  let titleLine = title;
  let thumb = img;
  if (showRequester) {
    const who = song.requested_by || "Host";
    const req = document.createElement("span");
    req.className = "song-req";
    req.textContent = `🎤 ${who}`;
    req.title = `ขอโดย ${who}`;
    titleLine = document.createElement("div");
    titleLine.className = "song-title-line";
    titleLine.append(title, req);

    thumb = document.createElement("div");
    thumb.className = "thumb-wrap";
    thumb.appendChild(img);
    if (song.duration_text && song.duration_text !== "--:--") {
      const dur = document.createElement("span");
      dur.className = "thumb-dur";
      dur.textContent = song.duration_text;
      thumb.appendChild(dur);
    }
  }

  const meta = document.createElement("div");
  meta.className = "song-meta";
  let badge;
  if (onToggleMode) {
    badge = document.createElement("button");
    badge.type = "button";
    badge.className = song.is_karaoke ? "badge badge-toggle" : "badge sub badge-toggle";
    badge.textContent = song.is_karaoke ? "KARAOKE ⇄" : "MV + SUB ⇄";
    badge.title = "คลิกเพื่อสลับโหมด KARAOKE / MV + SUB เฉพาะเพลงนี้";
    badge.setAttribute("aria-pressed", String(!song.is_karaoke));
    badge.addEventListener("click", (e) => {
      e.stopPropagation();
      popButton(badge);
      onToggleMode(song, badge);
    });
  } else {
    badge = document.createElement("span");
    badge.className = song.is_karaoke ? "badge" : "badge sub";
    badge.textContent = song.is_karaoke ? "KARAOKE" : "MV + SUB";
  }
  meta.appendChild(badge);
  if (song.on_machine) {
    const here = document.createElement("span");
    here.className = "badge on-machine";
    here.textContent = "มีในเครื่องแล้ว";
    here.title = "ดาวน์โหลดไว้แล้ว เล่นได้ทันที ไม่ต้องโหลดจาก YouTube";
    meta.appendChild(here);
  }

  const sb = lyricsBadge ? searchLyricsBadge(song) : null;
  if (sb) meta.appendChild(sb);

  if (!showRequester) {
    const subText = document.createElement("span");
    subText.className = "song-subtext";
    subText.textContent = [song.channel, song.duration_text].filter(Boolean).join(" • ");
    meta.appendChild(subText);
  }

  const actionBox = document.createElement("div");
  actionBox.className = "row-actions";
  actions.forEach((btn) => actionBox.appendChild(btn));

  const bottom = document.createElement("div");
  bottom.className = "song-bottom";
  bottom.append(meta, actionBox);

  info.append(titleLine, bottom);
  if (showRequester) info.appendChild(prepLine(song));

  li.append(thumb, info);
  return li;
}

function makeButton({ text, className = "", ariaLabel = "", disabled = false, onClick }) {
  const btn = document.createElement("button");
  btn.type = "button";
  if (className) btn.className = className;
  btn.textContent = text;
  if (ariaLabel) btn.setAttribute("aria-label", ariaLabel);
  btn.disabled = disabled;
  btn.addEventListener("click", (e) => {
    popButton(btn);
    onClick(e, btn);
  });
  return btn;
}

// video_id -> what subtitles the server found ("synced" | "lrc" | "yt" | "auto" | "none").
let subtitleStatus = {};

// Search results: video_id -> lyric status from /api/lyrics/check.
const searchLyrics = {};

async function checkSearchLyrics(results) {
  const songs = results
    .filter((s) => !s.is_karaoke && !(s.video_id in searchLyrics))
    .map(({ video_id, title, channel, duration }) => ({ video_id, title, channel, duration }));
  if (songs.length === 0) return;
  songs.forEach((s) => (searchLyrics[s.video_id] = null)); // in flight
  try {
    const resp = await fetch("/api/lyrics/check", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ songs }),
    });
    if (!resp.ok) throw new Error(String(resp.status));
    Object.assign(searchLyrics, (await resp.json()).status || {});
  } catch {
    songs.forEach((s) => delete searchLyrics[s.video_id]);
    return;
  }
  if (lastSearchData) renderSearchResults(lastSearchData, { recheck: false });
}

function searchLyricsBadge(song) {
  if (song.is_karaoke) return null;
  const kind = subtitleStatus[song.video_id] || searchLyrics[song.video_id];
  const el = document.createElement("span");
  if (!kind) {
    el.className = "badge pending";
    el.textContent = "เช็กเนื้อเพลง…";
  } else if (kind === "none") {
    el.className = "badge nosub";
    el.textContent = "ไม่พบเนื้อเพลง";
  } else {
    el.className = "badge";
    el.textContent = kind === "auto" ? "ซับอัตโนมัติ" : "มีเนื้อเพลง";
  }
  return el;
}

// video_id -> what the server is doing to get the song ready (app/main.py _prep_step).
let prepStatus = {};
const SUB_READY_TEXT = {
  synced: "ซับตรงเสียง",
  lrc: "มีซับ (ยังไม่ตรงเสียง)",
  yt: "ซับจาก YouTube",
  auto: "ซับอัตโนมัติ",
  none: "ไม่มีซับ",
};
const PREP_STEPS = ["ดาวน์โหลด", "แยกเสียง", "ฟังเสียงร้อง", "หาเนื้อเพลง"];

function waitText(sec) {
  return sec >= 90 ? `${Math.round(sec / 60)} นาที` : `${Math.max(1, sec)} วินาที`;
}

// One line under a queue row: the step in progress (with chunks done while separating),
// or, once everything is ready, what lyrics the song has.
function prepLine(song) {
  const p = prepStatus[song.video_id];
  const line = document.createElement("div");
  line.className = "song-prep";
  const text = document.createElement("span");
  text.className = "prep-text";
  let step = -1;
  let pct = null;
  let cls = "";
  if (!p) {
    text.textContent = "รอสถานะ…";
  } else if (p.step === "later") {
    text.textContent = "รอเตรียม (เริ่มเมื่อใกล้ถึงคิว)";
  } else if (p.step === "download") {
    step = 0;
    text.textContent = p.queued ? "รอดาวน์โหลดต่อจากเพลงก่อนหน้า…" : "กำลังดาวน์โหลดคลิป…";
  } else if (p.step === "retry") {
    step = 0;
    cls = "warn";
    text.textContent = `YouTube ยังไม่ให้โหลด จะลองใหม่ในอีก ${waitText(p.wait || 0)}`;
  } else if (p.step === "separate") {
    step = 1;
    if (p.total) {
      pct = Math.round((100 * p.done) / p.total);
      text.textContent = `กำลังแยกเสียงร้อง/ดนตรี ${p.done}/${p.total} ช่วง`;
    } else {
      text.textContent = "รอแยกเสียงร้อง/ดนตรี…";
    }
  } else if (p.step === "listen") {
    step = 2;
    text.textContent = "กำลังฟังเสียงร้องเพื่อจับเวลาซับ…";
  } else if (p.step === "lyrics") {
    step = 3;
    text.textContent = p.wait
      ? `เล่นได้แล้ว · เนื้อเพลงรอ YouTube อีก ${waitText(p.wait)}`
      : "กำลังหาและตรวจเนื้อเพลง…";
  } else {
    cls = "done";
    const sub = song.is_karaoke ? "" : SUB_READY_TEXT[subtitleStatus[song.video_id]];
    text.textContent = sub ? `✓ พร้อมร้อง · ${sub}` : "✓ พร้อมร้อง";
    if (subtitleStatus[song.video_id] === "none") cls = "done nosub";
  }
  if (p && p.height) {
    text.textContent += p.sharpening ? ` · ภาพ ${p.height}p → กำลังโหลดภาพคมขึ้น…` : ` · ภาพ ${p.height}p`;
  }
  if (cls) line.className += ` ${cls}`;
  if (step >= 0) {
    const dots = document.createElement("span");
    dots.className = "prep-steps";
    dots.setAttribute("aria-hidden", "true");
    const steps = song.is_karaoke ? PREP_STEPS.slice(0, 1) : PREP_STEPS;
    steps.forEach((name, i) => {
      const d = document.createElement("i");
      d.className = i < step ? "past" : i === step ? "now" : "";
      d.title = name;
      dots.appendChild(d);
    });
    line.appendChild(dots);
    text.title = `ขั้นที่ ${step + 1} จาก ${steps.length}: ${PREP_STEPS[step]}`;
  }
  line.appendChild(text);
  if (pct !== null) {
    const bar = document.createElement("span");
    bar.className = "prep-bar";
    const fill = document.createElement("span");
    fill.style.width = `${pct}%`;
    bar.appendChild(fill);
    line.appendChild(bar);
  }
  return line;
}

function renderQueue(queue) {
  queueCount.textContent = String(queue.length);
  mobQueueCount.textContent = String(queue.length);
  queueEmpty.hidden = queue.length > 0;
  queueList.innerHTML = "";

  queue.forEach((item, idx) => {
    const actions = [
      makeButton({
        text: "▶",
        className: "icon-btn btn-primary",
        ariaLabel: `เล่น ${item.title} ทันที`,
        onClick: () => postJson(`/api/queue/${encodeURIComponent(item.queue_id)}/play`),
      }),
      makeButton({
        text: "+ลิสต์",
        className: "btn-secondary",
        ariaLabel: `เพิ่ม ${item.title} ลงเพลย์ลิสต์`,
        onClick: () => openPlaylistPicker(item),
      }),
      makeButton({
        text: "↑",
        className: "icon-btn",
        ariaLabel: "เลื่อนขึ้น",
        disabled: idx === 0,
        onClick: () =>
          postJson(`/api/queue/${encodeURIComponent(item.queue_id)}/move`, { direction: "up" }),
      }),
      makeButton({
        text: "↓",
        className: "icon-btn",
        ariaLabel: "เลื่อนลง",
        disabled: idx === queue.length - 1,
        onClick: () =>
          postJson(`/api/queue/${encodeURIComponent(item.queue_id)}/move`, { direction: "down" }),
      }),
      makeButton({
        text: "✕",
        className: "icon-btn btn-ghost danger",
        ariaLabel: `ลบ ${item.title}`,
        onClick: async () => {
          const resp = await fetch(`/api/queue/${encodeURIComponent(item.queue_id)}`, {
            method: "DELETE",
          });
          if (resp.ok) renderState(await resp.json());
        },
      }),
    ];
    queueList.appendChild(
      buildSongRow(item, {
        // Played this round (listen mode's loop): waits for every other song first.
        titlePrefix: item.played ? `${idx + 1}. ↻ ` : `${idx + 1}. `,
        showRequester: true,
        draggableHandle: true,
        onToggleMode: (song) =>
          postJson(`/api/queue/${encodeURIComponent(song.queue_id)}/karaoke`),
        actions,
      })
    );
  });
}

function renderSearchResults(data, { recheck = true } = {}) {
  lastSearchData = data;
  const results = data.results || [];
  const queuedIds = getQueuedVideoIds();
  resultsList.innerHTML = "";

  if (results.length === 0) {
    searchStatus.textContent = "ไม่พบเพลงที่ค้นหา ลองใช้คำค้นอื่น";
    return;
  }

  const onMachine = data.on_machine ? `มีในเครื่องแล้ว ${data.on_machine} เพลง (เล่นได้ทันที) • ` : "";
  searchStatus.textContent = data.youtube_failed
    ? `แสดงเพลงในเครื่อง ${results.length} เพลง (ค้นจาก YouTube ไม่สำเร็จ)`
    : onMachine + (data.from_link
    ? "คลิปจากลิงก์ที่วาง"
    : data.has_karaoke_match
    ? `พบคลิปคาราโอเกะและตัวเลือกทั้งหมด ${results.length} รายการ`
    : `ไม่พบคลิปหมวดคาราโอเกะโดยตรง — แสดงคลิปต้นฉบับ ${results.length} รายการ (ระบบจะดึงซับวิ่งให้อัตโนมัติ)`);

  results.forEach((song) => {
    const inQueue = queuedIds.has(song.video_id);
    const actions = [
      makeButton({
        text: inQueue ? "✓ อยู่ในคิวแล้ว" : "+ คิว",
        className: inQueue ? "btn-added" : "btn-primary",
        onClick: (_e, btn) => addToQueue(song, btn),
      }),
      makeButton({
        text: "▶",
        className: "icon-btn",
        ariaLabel: `เล่น ${song.title} ทันที`,
        onClick: () => postJson("/api/queue/add", { ...song, requested_by: "Host", play_now: true }),
      }),
      makeButton({
        text: "+ ลิสต์",
        className: "btn-secondary",
        ariaLabel: `เพิ่ม ${song.title} ลงเพลย์ลิสต์`,
        onClick: () => openPlaylistPicker(song),
      }),
    ];
    resultsList.appendChild(buildSongRow(song, { inQueue, actions, lyricsBadge: true }));
  });
  if (recheck) checkSearchLyrics(results);
}

async function runSearch(q) {
  searchStatus.textContent = "กำลังค้นหา...";
  resultsList.innerHTML = "";
  try {
    const resp = await fetch(
      `/api/search?q=${encodeURIComponent(q)}&mode=${encodeURIComponent(searchMode.value)}`
    );
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(typeof err.detail === "string" ? err.detail : "");
    }
    renderSearchResults(await resp.json());
  } catch (e) {
    searchStatus.textContent = e?.message || "เกิดข้อผิดพลาดในการค้นหา กรุณาลองใหม่";
  }
}

searchForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const q = searchInput.value.trim();
  if (q) runSearch(q);
});

btnPlayPause.addEventListener("click", () => {
  const isPlaying = Boolean(roomState?.playback?.is_playing);
  postJson("/api/playback", { is_playing: !isPlaying });
});

btnNext.addEventListener("click", () => postJson("/api/queue/next"));

npBadge.addEventListener("click", () => {
  if (!roomState?.current_song) return;
  popButton(npBadge);
  postJson("/api/song/current/karaoke");
});

seekSlider.addEventListener("pointerdown", () => {
  isDraggingSeek = true;
});
seekSlider.addEventListener("change", () => {
  isDraggingSeek = false;
  postJson("/api/playback", { seek_to: Number(seekSlider.value) });
});

volumeSlider.addEventListener("input", () => {
  showVolume(Number(volumeSlider.value));
  postJson("/api/playback", { volume: Number(volumeSlider.value) });
});

btnVocalCut.addEventListener("click", () => {
  const fx = roomState?.audio_fx || {};
  const fullCut = Boolean(fx.vocal_cut) && !fx.guide_vocal;
  postJson("/api/audio-fx", fullCut ? { vocal_cut: false } : { vocal_cut: true, guide_vocal: false });
});

btnLoudnessMatch.addEventListener("click", () => {
  postJson("/api/audio-fx", { loudness_match: roomState?.audio_fx?.loudness_match === false });
});

btnAudioEnhance.addEventListener("click", () => {
  const current = Boolean(roomState?.audio_fx?.audio_enhance);
  postJson("/api/audio-fx", { audio_enhance: !current });
});

btnToggleSubs.addEventListener("click", () => {
  const curMode = roomState?.lyrics?.mode || "auto";
  const nextMode = curMode === "off" ? "auto" : "off";
  postJson("/api/lyrics", { mode: nextMode });
});

btnListenMode?.addEventListener("click", async () => {
  const next = !Boolean(roomState?.listen_mode);
  if (next && searchMode.value !== "original") {
    searchMode.value = "original";
  } else if (!next && searchMode.value === "original") {
    searchMode.value = "auto";
  }
  await postJson("/api/listen-mode", { enabled: next });
});

btnListenLoop?.addEventListener("click", () => {
  postJson("/api/listen-loop", { enabled: !Boolean(roomState?.listen_loop) });
});

btnListenShuffle?.addEventListener("click", () => {
  postJson("/api/listen-shuffle", { enabled: !Boolean(roomState?.listen_shuffle) });
});

btnSaveNpPlaylist?.addEventListener("click", () => {
  if (roomState?.current_song) {
    openPlaylistPicker(roomState.current_song);
  }
});

btnGuideVocal?.addEventListener("click", () => {
  const fx = roomState?.audio_fx || {};
  const guideOn = Boolean(fx.vocal_cut && fx.guide_vocal);
  postJson("/api/audio-fx", guideOn ? { vocal_cut: false } : { guide_vocal: true });
});

function showGuideLevel() {
  // 100% = as loud as the singer on the original recording.
  if (guideLevelOut) guideLevelOut.textContent = `${Math.round(Number(guideVocalLevel.value) * 100)}%`;
}

function sendGuideLevel() {
  guideLevelSendTimer = null;
  postJson("/api/audio-fx", { guide_vocal_level: Number(guideVocalLevel.value) });
}

if (guideVocalLevel) {
  guideVocalLevel.addEventListener("pointerdown", () => {
    guideLevelDragging = true;
  });
  ["pointerup", "pointercancel"].forEach((evt) =>
    guideVocalLevel.addEventListener(evt, () => {
      guideLevelDragging = false;
    })
  );
  // Live: the Stage follows while dragging (throttled), so the level can be set by ear.
  guideVocalLevel.addEventListener("input", () => {
    showGuideLevel();
    if (!guideLevelSendTimer) guideLevelSendTimer = setTimeout(sendGuideLevel, 150);
  });
  guideVocalLevel.addEventListener("change", () => {
    guideLevelDragging = false;
    clearTimeout(guideLevelSendTimer);
    sendGuideLevel();
  });
}

vocalStrength.addEventListener("change", () => {
  postJson("/api/audio-fx", { vocal_cut_strength: Number(vocalStrength.value) });
});

keyPresetBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    postJson("/api/audio-fx", { pitch_semitones: Number(btn.dataset.keyPreset) });
  });
});

sfxBtns.forEach((btn) => {
  btn.addEventListener("click", async () => {
    await fetch("/api/sfx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ effect: btn.dataset.sfx }),
    });
  });
});

sfxVolumeSlider?.addEventListener("input", () => {
  postJson("/api/audio-fx", { sfx_volume: Number(sfxVolumeSlider.value) });
});

btnToggleGuestFeedback?.addEventListener("click", () => {
  const currentlyOn = roomState?.guest_feedback?.enabled !== false;
  postJson("/api/guest-feedback-settings", { enabled: !currentlyOn });
});

btnToggleAutoScore?.addEventListener("click", () => {
  const currentlyOn = roomState?.auto_score_enabled !== false;
  postJson("/api/auto-score-settings", { enabled: !currentlyOn });
});

btnKeyDown.addEventListener("click", () => {
  const cur = roomState?.audio_fx?.pitch_semitones || 0;
  postJson("/api/audio-fx", { pitch_semitones: Math.max(-10, cur - 1) });
});

btnKeyUp.addEventListener("click", () => {
  const cur = roomState?.audio_fx?.pitch_semitones || 0;
  postJson("/api/audio-fx", { pitch_semitones: Math.min(10, cur + 1) });
});

// The lyric band: the Stage follows while the colour or slider moves (a few times a
// second), and the setting is saved when let go.
let bandSendTimer = 0;
function sendBand(payload, now = false) {
  clearTimeout(bandSendTimer);
  if (now) postJson("/api/lyrics", payload);
  else bandSendTimer = setTimeout(() => postJson("/api/lyrics", payload), 150);
}
bandColor?.addEventListener("input", () => sendBand({ band_color: bandColor.value }));
bandColor?.addEventListener("change", () => sendBand({ band_color: bandColor.value }, true));
bandOpacity?.addEventListener("input", () => {
  bandOpacityReadout.textContent = `${bandOpacity.value}%`;
  sendBand({ band_opacity: Number(bandOpacity.value) });
});
bandOpacity?.addEventListener("change", () => sendBand({ band_opacity: Number(bandOpacity.value) }, true));
document.getElementById("btn-band-reset")?.addEventListener("click", () => {
  sendBand({ band_color: "#121216", band_opacity: 86 }, true);
});

function renderFontScale(scale) {
  document.querySelectorAll(".font-scale-readout").forEach((el) => {
    el.textContent = `${scale.toFixed(1)}×`;
  });
  document.querySelectorAll('[data-font-step="-1"]').forEach((b) => {
    b.disabled = scale <= FONT_SCALE_MIN;
  });
  document.querySelectorAll('[data-font-step="1"]').forEach((b) => {
    b.disabled = scale >= FONT_SCALE_MAX;
  });
  document.querySelectorAll("[data-font-reset]").forEach((b) => {
    b.disabled = Math.abs(scale - FONT_SCALE_DEFAULT) < 0.05;
  });
}

function setFontScale(scale) {
  const next = Math.round(Math.max(FONT_SCALE_MIN, Math.min(FONT_SCALE_MAX, scale)) * 10) / 10;
  fontScaleWanted = next;
  renderFontScale(next);
  clearTimeout(fontScaleTimer);
  fontScaleTimer = setTimeout(() => {
    fontScaleWanted = null;
  }, 1500);
  postJson("/api/lyrics", { font_scale: next });
}
document.querySelectorAll("[data-font-step]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const cur = fontScaleWanted ?? roomState?.lyrics?.font_scale ?? FONT_SCALE_DEFAULT;
    setFontScale(cur + 0.1 * Number(btn.dataset.fontStep));
  });
});
document.querySelectorAll("[data-font-reset]").forEach((btn) => {
  btn.addEventListener("click", () => setFontScale(FONT_SCALE_DEFAULT));
});

lineStyle?.addEventListener("change", () => {
  postJson("/api/lyrics", { line_style: lineStyle.value });
});

lyricLook?.addEventListener("change", () => {
  postJson("/api/lyrics", { look: lyricLook.value });
});

function nudgeLyricLead(delta) {
  const cur = roomState?.lyrics?.lead_ms;
  if (typeof cur !== "number") return;
  const next = Math.min(LYRIC_LEAD_MAX_MS, Math.max(LYRIC_LEAD_MIN_MS, cur + delta));
  postJson("/api/lyrics", { lead_ms: next });
}
btnLeadMinus.addEventListener("click", () => nudgeLyricLead(-LYRIC_LEAD_STEP_MS));
btnLeadPlus.addEventListener("click", () => nudgeLyricLead(LYRIC_LEAD_STEP_MS));

duetColors?.addEventListener("change", () => {
  postJson("/api/lyrics", { duet_colors: duetColors.value === "on" });
});

videoQuality?.addEventListener("change", () => {
  postJson("/api/video-quality", { height: Number(videoQuality.value) });
});

pictureSharpen?.addEventListener("change", () => {
  postJson("/api/video-quality", { sharpen: pictureSharpen.value === "on" });
});

pictureUpgrades?.addEventListener("change", () => {
  postJson("/api/video-quality", { upgrades: pictureUpgrades.value === "on" });
});
playlistPrefetch?.addEventListener("change", () => {
  postJson("/api/video-quality", { playlist_prefetch: playlistPrefetch.value === "on" });
});

foreignLyrics?.addEventListener("change", () => {
  postJson("/api/foreign-lyrics", { mode: foreignLyrics.value });
});

lyricsMode.addEventListener("change", () => {
  postJson("/api/lyrics", { mode: lyricsMode.value });
});

async function refreshSubtitleMeta(videoId, lrcId) {
  lastSubMeta = { video_id: videoId, lrc_id: lrcId, first_line_ms: 0, source: null };
  lrcSourceBadge.textContent = "กำลังตรวจสอบซับ...";
  lrcSourceBadge.className = "badge";
  try {
    const qs = lrcId ? `?lrc_id=${encodeURIComponent(lrcId)}` : "";
    const resp = await fetch(`/api/subtitles/${encodeURIComponent(videoId)}${qs}`);
    if (!resp.ok) return;
    const data = await resp.json();
    const firstLineMs = data.lines && data.lines.length > 0 ? data.lines[0].start_ms : 0;
    lastSubMeta = {
      video_id: videoId,
      lrc_id: lrcId,
      first_line_ms: firstLineMs,
      source: data.source,
      source_key: data.has_subtitles ? data.source_key || null : null,
      bad_sources: data.bad_sources || 0,
    };

    if (data.limited) {
      lrcSourceBadge.textContent = "YouTube จำกัดการเข้าถึงชั่วคราว — จะลองหาซับใหม่ภายหลัง";
      lrcSourceBadge.className = "badge sub";
    } else if (!data.has_subtitles) {
      lrcSourceBadge.textContent = "ไม่พบซับไตเติล";
      lrcSourceBadge.className = "badge sub";
    } else if (data.source === "lrclib") {
      if (data.vocal_aligned) {
        lrcSourceBadge.textContent = "LRCLIB (AI จัดจังหวะตามเสียงร้องแล้ว)";
        lrcSourceBadge.className = "badge";
      } else if (data.duration_match === "exact") {
        lrcSourceBadge.textContent = "LRCLIB (ตรงจังหวะ)";
        lrcSourceBadge.className = "badge";
      } else if (data.duration_match === "mismatch") {
        const diffTxt = data.duration_diff ? ` ${data.duration_diff}วิ` : "";
        lrcSourceBadge.textContent = `LRCLIB (เวลาต่าง${diffTxt} — กดจูนซับ)`;
        lrcSourceBadge.className = "badge sub";
      } else {
        lrcSourceBadge.textContent = "LRCLIB (เทียบเวลา)";
        lrcSourceBadge.className = "badge";
      }
    } else if (data.source === "description") {
      // Official channel's own lyrics from the video description, timed by listening.
      lrcSourceBadge.textContent = "เนื้อเพลงจากช่องทางการ";
      lrcSourceBadge.className = "badge";
    } else if (data.source === "youtube_manual") {
      lrcSourceBadge.textContent = "YouTube ซับแท้";
      lrcSourceBadge.className = "badge";
    } else {
      lrcSourceBadge.textContent = "YouTube ซับอัตโนมัติ (อาจไม่ตรง)";
      lrcSourceBadge.className = "badge sub";
    }
    if (data.has_subtitles && data.pronunciation_aligned) {
      // Lines were matched to what is actually sung (order, repeats, timing per letter).
      lrcSourceBadge.textContent += " · จับคู่เนื้อกับเสียงร้องแล้ว";
      lrcSourceBadge.className = "badge";
    } else if (data.has_subtitles && data.vocal_refined) {
      // Line starts and the highlight sweep follow the separated vocal track.
      lrcSourceBadge.textContent += " · ไฮไลท์ตามเสียงร้อง";
      lrcSourceBadge.className = "badge";
    }
  } catch {
    lrcSourceBadge.textContent = "โหลดข้อมูลซับไม่สำเร็จ";
  }
  renderSubMark();
}

// Under the song playing: where its subtitles come from, "⚠ เนื้อเพลงผิด หาใหม่" to never use that
// source for this song again (the next best is looked for at once), and a way back.
function renderSubMark(busyText = "") {
  if (!npSubs) return;
  const meta = lastSubMeta;
  npSubs.hidden = !meta.video_id;
  if (!meta.video_id) return;
  npSubSource.textContent = busyText || `ซับ: ${lrcSourceBadge.textContent}`;
  npSubSource.classList.toggle("warn", !busyText && !meta.source_key);
  btnSubBad.disabled = Boolean(busyText) || !meta.source_key;
  btnSubReset.hidden = !(meta.bad_sources > 0);
  btnSubReset.textContent = `↺ ล้างที่แจ้ง (${meta.bad_sources || 0})`;
}

btnSubBad?.addEventListener("click", async () => {
  const meta = { ...lastSubMeta };
  if (!meta.video_id || !meta.source_key) return;
  popButton(btnSubBad);
  renderSubMark("กำลังหาซับจากแหล่งอื่น…");
  await fetch(`/api/subtitles/${encodeURIComponent(meta.video_id)}/bad`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ source_key: meta.source_key }),
  });
  await refreshSubtitleMeta(meta.video_id, null);
});

btnSubReset?.addEventListener("click", async () => {
  const vid = lastSubMeta.video_id;
  if (!vid) return;
  renderSubMark("กำลังโหลดซับใหม่…");
  await fetch(`/api/subtitles/${encodeURIComponent(vid)}/bad`, { method: "DELETE" });
  await refreshSubtitleMeta(vid, null);
});

btnSubPaste?.addEventListener("click", async () => {
  const song = roomState?.current_song;
  if (!song || !customLyricsDialog) return;
  customLyricsSong.textContent = song.title || "";
  customLyricsStatus.textContent = "";
  customLyricsText.value = "";
  btnCustomLyricsClear.hidden = true;
  customLyricsDialog.showModal();
  try {
    const resp = await fetch(`/api/lyrics/${encodeURIComponent(song.video_id)}/custom`);
    if (resp.ok) {
      const data = await resp.json();
      if (data.text) {
        customLyricsText.value = data.text;
        btnCustomLyricsClear.hidden = false;
      }
    }
  } catch {
    // ignore fetch error on prefill
  }
  customLyricsText.focus();
});

btnCustomLyricsSave?.addEventListener("click", async () => {
  const song = roomState?.current_song;
  if (!song) return;
  const text = customLyricsText.value.trim();
  if (!text) {
    customLyricsStatus.textContent = "กรุณาวางเนื้อเพลงก่อนบันทึก";
    return;
  }
  btnCustomLyricsSave.disabled = true;
  customLyricsStatus.textContent = "กำลังบันทึกและจับเวลากับเสียงร้อง…";
  try {
    const resp = await fetch(`/api/lyrics/${encodeURIComponent(song.video_id)}/custom`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (!resp.ok) throw new Error();
    customLyricsDialog.close();
    renderSubMark("กำลังจับเวลาเนื้อเพลง…");
    await refreshSubtitleMeta(song.video_id, null);
  } catch {
    customLyricsStatus.textContent = "บันทึกไม่สำเร็จ กรุณาลองใหม่";
  } finally {
    btnCustomLyricsSave.disabled = false;
  }
});

btnCustomLyricsClear?.addEventListener("click", async () => {
  const song = roomState?.current_song;
  if (!song) return;
  btnCustomLyricsClear.disabled = true;
  try {
    await fetch(`/api/lyrics/${encodeURIComponent(song.video_id)}/custom`, { method: "DELETE" });
    customLyricsDialog.close();
    renderSubMark("กำลังโหลดซับเดิม…");
    await refreshSubtitleMeta(song.video_id, null);
  } finally {
    btnCustomLyricsClear.disabled = false;
  }
});

btnTapSync.addEventListener("click", () => {
  if (!roomState?.current_song) return;
  const posMs = Math.round((roomState.playback?.position || 0) * 1000);
  const firstMs = lastSubMeta.first_line_ms || 0;
  // Stage computes: nowMs = currentTimeMs + offset_ms, so to make firstMs align with posMs:
  const newOffset = firstMs - posMs;
  postJson("/api/lyrics", { offset_ms: newOffset });
});

btnLrcSearch.addEventListener("click", async () => {
  const q = lrcSearchInput.value.trim() || roomState?.current_song?.title || "";
  if (!q) return;
  lrcSearchInput.value = q;
  lrcResultsList.hidden = false;
  lrcResultsList.innerHTML = "<li class='lrc-item'>กำลังค้นหา...</li>";
  const dur = roomState?.current_song?.duration || 0;
  try {
    const resp = await fetch(`/api/lyrics/search?q=${encodeURIComponent(q)}&duration=${dur}`);
    if (!resp.ok) throw new Error();
    const data = await resp.json();
    const items = data.results || [];
    lrcResultsList.innerHTML = "";
    if (items.length === 0) {
      lrcResultsList.innerHTML = "<li class='lrc-item'>ไม่พบเนื้อเพลง LRC ที่ตรงกัน</li>";
      return;
    }
    items.forEach((item) => {
      const li = document.createElement("li");
      li.className = "lrc-item";
      const meta = document.createElement("div");
      meta.className = "lrc-item-meta";
      const title = document.createElement("div");
      title.className = "lrc-item-title";
      title.textContent = `${item.track_name} — ${item.artist_name}`;
      const sub = document.createElement("div");
      sub.className = "lrc-item-sub";
      const matchLabel =
        item.duration_match === "exact"
          ? "เวลาตรงเป๊ะ"
          : item.duration_match === "close"
            ? "เวลาใกล้เคียง"
            : "อาจมี Intro ต่างกัน";
      sub.textContent = `${formatTime(item.duration)} • ${matchLabel}`;
      meta.append(title, sub);

      const useBtn = makeButton({
        text: "ใช้ซับนี้",
        className: "btn-primary",
        onClick: () => {
          postJson("/api/lyrics", { lrc_id: item.id, mode: "always" });
          lrcResultsList.hidden = true;
        },
      });
      li.append(meta, useBtn);
      lrcResultsList.appendChild(li);
    });
  } catch {
    lrcResultsList.innerHTML = "<li class='lrc-item'>ค้นหาไม่สำเร็จ</li>";
  }
});

btnOffsetMinus.addEventListener("click", () => {
  const cur = roomState?.lyrics?.offset_ms || 0;
  postJson("/api/lyrics", { offset_ms: cur - 500 });
});

btnOffsetPlus.addEventListener("click", () => {
  const cur = roomState?.lyrics?.offset_ms || 0;
  postJson("/api/lyrics", { offset_ms: cur + 500 });
});

eqPresetBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = btn.dataset.eqPreset;
    const bands = EQ_PRESETS[preset] || EQ_PRESETS.flat;
    postJson("/api/audio-fx", { eq_preset: preset, eq_bands: bands });
  });
});

// Saved EQ profiles: tap the name to use it, ✕ to delete. Rebuilt only when the list
// changes, so a tap isn't lost to a state update redrawing the buttons.
function renderEqProfiles(profiles, active) {
  if (!eqProfilesEl) return;
  const key = JSON.stringify(profiles.map((p) => [p.id, p.name]));
  if (key !== eqProfilesKey) {
    eqProfilesKey = key;
    eqProfilesEl.replaceChildren(
      ...profiles.map((p) => {
        const chip = document.createElement("div");
        chip.className = "eq-profile";
        chip.dataset.profileId = p.id;
        const use = document.createElement("button");
        use.type = "button";
        use.className = "preset-btn eq-profile-use";
        use.textContent = p.name;
        use.title = `ใช้ EQ "${p.name}"`;
        use.addEventListener("click", () => postJson(`/api/eq-profiles/${p.id}/apply`));
        const del = document.createElement("button");
        del.type = "button";
        del.className = "eq-profile-del";
        del.textContent = "✕";
        del.setAttribute("aria-label", `ลบโปรไฟล์ ${p.name}`);
        del.addEventListener("click", async () => {
          if (!window.confirm(`ลบโปรไฟล์ EQ "${p.name}"?\nเสียงที่ใช้อยู่ตอนนี้ไม่เปลี่ยน`)) return;
          const resp = await fetch(`/api/eq-profiles/${p.id}`, { method: "DELETE" });
          if (resp.ok) renderState(await resp.json());
        });
        chip.append(use, del);
        return chip;
      }),
    );
    eqProfilesEl.hidden = profiles.length === 0;
  }
  eqProfilesEl.querySelectorAll(".eq-profile").forEach((chip) => {
    const on = active === `profile:${chip.dataset.profileId}`;
    chip.classList.toggle("active", on);
    chip.querySelector(".eq-profile-use").classList.toggle("active", on);
  });
}

eqSaveForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = eqProfileName.value.trim().replace(/\s+/g, " ");
  if (!name) {
    eqSaveMsg.textContent = "ตั้งชื่อโปรไฟล์ก่อน";
    eqProfileName.focus();
    return;
  }
  const profiles = roomState?.eq_profiles || [];
  const same = profiles.find((p) => p.name.toLowerCase() === name.toLowerCase());
  if (same && !window.confirm(`มีโปรไฟล์ "${same.name}" อยู่แล้ว บันทึกทับด้วยค่าปัจจุบัน?`)) return;
  const bands = Array.from(eqBandInputs, (el) => Number(el.value));
  const resp = await fetch("/api/eq-profiles", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, bands }),
  });
  if (resp.ok) {
    renderState(await resp.json());
    eqProfileName.value = "";
    eqSaveMsg.textContent = same ? `✓ บันทึกทับ "${name}" แล้ว` : `✓ บันทึก "${name}" แล้ว`;
  } else {
    const err = await resp.json().catch(() => ({}));
    eqSaveMsg.textContent = err.detail && typeof err.detail === "string" ? err.detail : "บันทึกไม่สำเร็จ";
  }
});
eqProfileName?.addEventListener("input", () => {
  eqSaveMsg.textContent = "";
});

eqBandInputs.forEach((input) => {
  input.addEventListener("input", () => {
    const idx = Number(input.dataset.eqBand);
    const val = Number(input.value);
    const dbEl = document.getElementById(`eq-db-${idx}`);
    if (dbEl) dbEl.textContent = `${val > 0 ? "+" : ""}${val}dB`;
    const bands = Array.from(eqBandInputs, (el) => Number(el.value));
    postJson("/api/audio-fx", { eq_preset: "custom", eq_bands: bands });
  });
});

btnClearQueue.addEventListener("click", async () => {
  const resp = await fetch("/api/queue", { method: "DELETE" });
  if (resp.ok) renderState(await resp.json());
});

btnToggleGuest.addEventListener("click", () => {
  const currentlyEnabled = roomState?.guest_requests_enabled !== false;
  postJson("/api/guest-settings", { enabled: !currentlyEnabled });
});

// "Remember the passcode": this device stays signed in until the PIN changes.
const btnRemember = document.getElementById("btn-remember");
let pinFixed = true;
const btnChangePin = document.getElementById("btn-change-pin");
const pinStatus = document.getElementById("pin-status");

function showPinFixed() {
  if (!pinFixed) return;
  btnChangePin.disabled = true;
  pinStatus.textContent = "รหัสมาจาก KARAOKE_ADMIN_PIN — เปลี่ยนที่ค่านั้นแล้วเปิดระบบใหม่";
}

btnChangePin.addEventListener("click", async () => {
  const ask = "สุ่ม PIN ใหม่?\nทุกเครื่องที่เข้าระบบอยู่ (ยกเว้นเครื่องนี้) และเครื่องที่จำรหัสไว้ จะต้องใส่ PIN ใหม่";
  if (!confirm(ask)) return;
  btnChangePin.disabled = true;
  try {
    const resp = await fetch("/api/auth/pin", { method: "POST" });
    const d = await resp.json().catch(() => ({}));
    if (resp.ok) {
      pinStatus.textContent = `PIN ใหม่: ${d.pin} — จดไว้ (แสดงใน Terminal ทุกครั้งที่เปิดระบบด้วย)`;
      pinStatus.className = "setting-sub warn";
    } else {
      pinStatus.textContent = d.detail || "เปลี่ยน PIN ไม่สำเร็จ";
    }
  } catch {
    pinStatus.textContent = "เปลี่ยน PIN ไม่สำเร็จ";
  }
  btnChangePin.disabled = false;
});

function showRemembered(remembered) {
  btnRemember.hidden = false;
  btnRemember.classList.toggle("active", remembered);
  btnRemember.setAttribute("aria-pressed", String(remembered));
  btnRemember.textContent = remembered ? "🔑 จำรหัสแล้ว" : "🔑 จำรหัส";
  btnRemember.title = remembered
    ? "เครื่องนี้จำรหัสไว้แล้ว ไม่ต้องใส่อีกจนกว่ารหัสจะเปลี่ยน (กดเพื่อลืม)"
    : "จำรหัสไว้บนเครื่องนี้ ไม่ต้องใส่อีกจนกว่ารหัสจะเปลี่ยน";
}

fetch("/api/auth/remember")
  .then((r) => (r.ok ? r.json() : null))
  .then((d) => {
    if (!d) return;
    pinFixed = d.pin_fixed;
    showRemembered(d.remembered);
    showPinFixed();
  })
  .catch(() => {});

btnRemember.addEventListener("click", async () => {
  const want = btnRemember.getAttribute("aria-pressed") !== "true";
  const resp = await fetch("/api/auth/remember", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ remember: want }),
  });
  if (!resp.ok) return;
  const d = await resp.json();
  pinFixed = d.pin_fixed;
  showRemembered(d.remembered);
});

btnLogout.addEventListener("click", async () => {
  await fetch("/api/auth/logout", { method: "POST" });
  location.reload();
});

document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

enableQueueDragSort(queueList, {
  onReorder: (queueId, newIndex) =>
    postJson(`/api/queue/${encodeURIComponent(queueId)}/reorder`, { new_index: newIndex }),
});

async function loadNetworkInfo() {
  try {
    const resp = await fetch("/api/network-info");
    if (resp.ok) {
      const info = await resp.json();
      qrJoinUrl.textContent = info.join_url;
    }
  } catch {
    qrJoinUrl.textContent = `${location.origin}/join`;
  }
}

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => {
    connBadge.textContent = "เชื่อมต่อแล้ว";
    connBadge.classList.add("connected");
    if (wsWasOpen) checkStillLoggedIn();
    wsWasOpen = true;
  };
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === "state") handleServerHello(data);
    if (data.type === "state") {
      renderState(data);
    } else if (data.type === "playlists") {
      playlistsCache = data.playlists || [];
      renderPlaylists();
    } else if (data.type === "progress") {
      if (roomState) {
        roomState.playback.position = data.position;
        roomState.playback.duration = data.duration;
        roomState.playback.is_playing = data.is_playing;
      }
      renderProgress(data.position, data.duration, data.is_playing);
    } else if (data.type === "pin_changed") {
      checkStillLoggedIn(); // another device changed the PIN: this one may be logged out
    } else if (data.type === "ai_vocal_ready") {
      if (roomState?.current_song?.video_id === data.video_id) {
        refreshSubtitleMeta(data.video_id, roomState?.lyrics?.lrc_id || null);
      }
    }
  };
  ws.onclose = () => {
    connBadge.textContent = "ขาดการเชื่อมต่อ — กำลังลองใหม่...";
    connBadge.classList.remove("connected");
    setTimeout(connectWebSocket, 1500);
  };
}

loadNetworkInfo();
loadPlaylists();
loadLibrary();
loadYtdlpStatus();
loadAppUpdateStatus();

// ---------------- yt-dlp version (Control > settings > ระบบ) ----------------
// YouTube changes often and yt-dlp follows within days: an old one is blocked more.
function renderYtdlp(st, note = "") {
  ytdlpState = st;
  const statusEl = document.getElementById("ytdlp-status");
  const btn = document.getElementById("btn-ytdlp");
  if (!statusEl || !btn) return;
  settingsAlerts.ytdlp = Boolean(st && (st.outdated || st.restart_needed));
  refreshSettingsAlert();
  btn.disabled = false;
  btn.textContent = "ตรวจอีกครั้ง";
  statusEl.className = "setting-sub";
  if (!st) {
    statusEl.textContent = note || "ตรวจเวอร์ชันไม่สำเร็จ";
    return;
  }
  if (st.updating) {
    statusEl.textContent = "กำลังอัปเดต…";
    btn.disabled = true;
  } else if (st.restart_needed) {
    statusEl.textContent = `ติดตั้ง ${st.installed} แล้ว — รีสตาร์ท server เพื่อเริ่มใช้ (ตอนนี้ใช้ ${st.running})`;
    statusEl.classList.add("warn");
    if (st.can_restart) btn.textContent = "↻ รีสตาร์ท";
  } else if (st.outdated) {
    statusEl.textContent = `ใช้ ${st.installed} · มีเวอร์ชันใหม่ ${st.latest} (เวอร์ชันเก่าโดน YouTube บล็อกบ่อยขึ้น)`;
    statusEl.classList.add("warn");
    btn.textContent = "⬆ อัปเดต";
  } else if (st.latest) {
    statusEl.textContent = `✓ ${st.installed} เป็นเวอร์ชันล่าสุด`;
    statusEl.classList.add("ok");
  } else {
    statusEl.textContent = `ใช้ ${st.installed} · ตรวจเวอร์ชันล่าสุดไม่ได้ตอนนี้`;
  }
  if (note) statusEl.textContent += ` · ${note}`;
}

async function loadYtdlpStatus(refresh = false) {
  try {
    const resp = await fetch(`/api/system/ytdlp${refresh ? "?refresh=true" : ""}`);
    renderYtdlp(resp.ok ? await resp.json() : null);
  } catch {
    renderYtdlp(null);
  }
}

document.getElementById("btn-ytdlp")?.addEventListener("click", async (ev) => {
  const btn = ev.currentTarget;
  btn.disabled = true;
  if (ytdlpState?.restart_needed && ytdlpState.can_restart) {
    restartServer(document.getElementById("ytdlp-status"));
    return;
  }
  if (!(ytdlpState?.outdated && !ytdlpState.restart_needed)) {
    loadYtdlpStatus(true);
    return;
  }
  document.getElementById("ytdlp-status").textContent = "กำลังอัปเดต yt-dlp… (ไม่เกินหนึ่งนาที)";
  try {
    const resp = await fetch("/api/system/ytdlp/update", { method: "POST" });
    const data = resp.ok ? await resp.json() : null;
    renderYtdlp(data, data && !data.ok ? "อัปเดตไม่สำเร็จ" : "");
  } catch {
    renderYtdlp(null, "อัปเดตไม่สำเร็จ");
  }
});
// ---------------- This program's own updates (Control > settings > ระบบ) ----------------
// New commits on GitHub: what they are, and one click to pull them and restart into them.
const settingsAlerts = { ytdlp: false, app: false };
let appUpdateState = null;
const btnUpdatePill = document.getElementById("btn-update-pill");

function refreshSettingsAlert() {
  const alert = settingsAlerts.ytdlp || settingsAlerts.app;
  [btnOpenSettings, btnOpenSettingsMob].forEach((b) => b?.classList.toggle("has-alert", alert));
}

function appUpdateReady(st) {
  return Boolean(st && st.behind > 0 && !st.ahead && !(st.edited || []).length);
}

function renderAppUpdate(st, note = "") {
  appUpdateState = st;
  const row = document.getElementById("app-update-row");
  const statusEl = document.getElementById("app-update-status");
  const btn = document.getElementById("btn-app-update");
  const box = document.getElementById("app-update-changes");
  const list = document.getElementById("app-update-list");
  if (!row || !statusEl || !btn) return;
  row.hidden = !(st && st.available);
  const ready = appUpdateReady(st);
  const restart = Boolean(st?.restart_needed && st.can_restart);
  settingsAlerts.app = ready || Boolean(st?.restart_needed);
  refreshSettingsAlert();
  btnUpdatePill.hidden = !(ready || restart);
  btnUpdatePill.textContent = restart && !ready ? "↻ รีสตาร์ทเพื่อใช้รุ่นใหม่" : `⬆ มีรุ่นใหม่ (${st?.behind || 0})`;
  if (row.hidden) return;

  btn.disabled = Boolean(st.updating);
  btn.textContent = ready ? "⬆ อัปเดต" : restart ? "↻ รีสตาร์ท" : "ตรวจอีกครั้ง";
  statusEl.className = "setting-sub";
  if (st.updating) {
    statusEl.textContent = "กำลังอัปเดต…";
  } else if (st.behind > 0 && (st.ahead || (st.edited || []).length)) {
    statusEl.textContent = `มีรุ่นใหม่ ${st.behind} รายการ แต่เครื่องนี้มีไฟล์หรือ commit ที่แก้เอง จึงไม่อัปเดตทับให้ ใช้คำสั่ง git บนเครื่องนี้แทน`;
    statusEl.classList.add("warn");
  } else if (ready) {
    statusEl.textContent = `มีรุ่นใหม่ ${st.behind} รายการ (ตอนนี้ ${st.current}) — อัปเดตแล้วระบบรีสตาร์ทเอง เพลงที่เล่นอยู่จะหยุดสักครู่`;
    statusEl.classList.add("warn");
  } else if (st.restart_needed) {
    statusEl.textContent = st.can_restart
      ? "ดึงรุ่นใหม่มาแล้ว — รีสตาร์ทเพื่อเริ่มใช้"
      : "ดึงรุ่นใหม่มาแล้ว — สั่ง karaoke ใหม่ใน Terminal เพื่อเริ่มใช้";
    statusEl.classList.add("warn");
  } else if (st.check_error) {
    statusEl.textContent = `รุ่น ${st.current} · ตรวจกับ GitHub ไม่ได้ตอนนี้`;
  } else {
    statusEl.textContent = `✓ รุ่น ${st.current} เป็นรุ่นล่าสุด`;
    statusEl.classList.add("ok");
  }
  if (note) statusEl.textContent += ` · ${note}`;

  const changes = st.changes || [];
  box.hidden = !changes.length;
  list.replaceChildren(
    ...changes.map((c) => {
      const li = document.createElement("li");
      li.textContent = c.title;
      const when = document.createElement("time");
      when.dateTime = c.date;
      when.textContent = new Date(c.date).toLocaleDateString("th-TH", { day: "numeric", month: "short" });
      li.appendChild(when);
      return li;
    })
  );
  if (st.more) {
    const li = document.createElement("li");
    li.textContent = `และอีก ${st.more} รายการ`;
    list.appendChild(li);
  }
}

async function loadAppUpdateStatus(refresh = false) {
  try {
    const resp = await fetch(`/api/system/app-update${refresh ? "?refresh=true" : ""}`);
    renderAppUpdate(resp.ok ? await resp.json() : null);
  } catch {
    renderAppUpdate(null);
  }
}

// The server restarts into the new version: wait until it answers again, then load the
// new pages (the other pages get the "มีการอัปเดตระบบ" banner on their own).
async function waitForRestart(statusEl, oldBoot) {
  statusEl.textContent = "กำลังรีสตาร์ท… หน้านี้จะโหลดใหม่เอง";
  const until = Date.now() + 180000;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const resp = await fetch("/api/system/boot", { cache: "no-store" });
      const boot = resp.ok ? (await resp.json()).boot : null;
      if (boot && boot !== oldBoot) {
        location.reload();
        return;
      }
    } catch {
      /* still restarting */
    }
  }
  statusEl.textContent = "เซิร์ฟเวอร์ยังไม่กลับมา — ดูที่หน้าต่าง Terminal ของเครื่องที่รันระบบ";
}

async function restartServer(statusEl) {
  try {
    const resp = await fetch("/api/system/restart", { method: "POST" });
    if (resp.ok) {
      await waitForRestart(statusEl, (await resp.json()).boot);
      return;
    }
  } catch {
    /* fall through */
  }
  statusEl.textContent = "รีสตาร์ทจากหน้านี้ไม่ได้ — สั่ง karaoke ใหม่ใน Terminal";
}

document.getElementById("btn-app-update")?.addEventListener("click", async (ev) => {
  const btn = ev.currentTarget;
  const statusEl = document.getElementById("app-update-status");
  const st = appUpdateState;
  if (appUpdateReady(st)) {
    const ask = `อัปเดตเป็นรุ่นใหม่ ${st.behind} รายการ แล้วรีสตาร์ทระบบ?\nเพลงที่เล่นอยู่จะหยุดสักครู่ แล้วเล่นต่อจากเดิม`;
    if (!confirm(ask)) return;
    btn.disabled = true;
    statusEl.className = "setting-sub";
    statusEl.textContent = "กำลังอัปเดต… (ถ้ามีไลบรารีใหม่อาจใช้หลายนาที)";
    try {
      const resp = await fetch("/api/system/app-update", { method: "POST" });
      const data = resp.ok ? await resp.json() : null;
      if (data?.ok && data.restarting) {
        await waitForRestart(statusEl, data.boot);
        return;
      }
      renderAppUpdate(data, data?.message || "อัปเดตไม่สำเร็จ");
    } catch {
      renderAppUpdate(st, "อัปเดตไม่สำเร็จ");
    }
    return;
  }
  btn.disabled = true;
  if (st?.restart_needed && st.can_restart) {
    restartServer(statusEl);
    return;
  }
  loadAppUpdateStatus(true);
});

btnUpdatePill?.addEventListener("click", () => {
  btnOpenSettings?.click();
  document.getElementById("app-update-row")?.scrollIntoView({ block: "center" });
});

// ---------------- HTTPS certificate (Control > settings > ระบบ) ----------------
// The Stage on another machine opens https://<ip>:8443/stage with a certificate made on
// this machine. Show when it was made and when it ends, and let the host make it again.
function tlsDate(iso) {
  return new Date(iso).toLocaleDateString("th-TH", { day: "numeric", month: "short", year: "numeric" });
}

function tlsAgeText(info) {
  const made = tlsDate(info.created);
  const ends = tlsDate(info.expires);
  const left = info.days_left < 0 ? "หมดอายุแล้ว" : `เหลือ ${info.days_left.toLocaleString("th-TH")} วัน`;
  return `สร้าง ${made} · ใช้ได้ถึง ${ends} (${left})`;
}

const HTTPS_MODE_NOTES = {
  off: "ทุกหน้าใช้ HTTP · จอเวทีเครื่องอื่นปรับคีย์ไม่ได้",
  stage: "จอเวทีเครื่องอื่นใช้ HTTPS (ปรับคีย์ได้) · หน้าควบคุมและขอเพลงใช้ HTTP มือถือแขกไม่เจอคำเตือน",
  host: "จอเวทีและหน้าควบคุมใช้ HTTPS (รหัส PIN ถูกเข้ารหัส) · หน้าขอเพลงใช้ HTTP มือถือแขกไม่เจอคำเตือน",
  all: "ทุกหน้ารวมถึง QR ขอเพลงใช้ HTTPS · มือถือแขกที่ยังไม่ติดตั้ง ca.crt จะเจอคำเตือนครั้งแรก",
};

function renderHttpsMode(mode, enabled, note = "") {
  const row = document.getElementById("https-mode-row");
  const sel = document.getElementById("https-mode");
  if (!row || !sel) return;
  row.hidden = !enabled;
  if (!enabled) return;
  sel.value = mode;
  sel.disabled = false;
  const noteEl = document.getElementById("https-mode-note");
  noteEl.textContent = (note ? `${note} · ` : "") + (HTTPS_MODE_NOTES[mode] || "");
  noteEl.classList.toggle("warn", mode === "all");
}

document.getElementById("https-mode")?.addEventListener("change", async (ev) => {
  const sel = ev.currentTarget;
  const want = sel.value;
  sel.disabled = true;
  try {
    const resp = await fetch("/api/system/https-mode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode: want }),
    });
    const data = resp.ok ? await resp.json() : null;
    if (!data) throw new Error("failed");
    renderHttpsMode(data.mode, true, "✓ บันทึกแล้ว ลิงก์และ QR Code เปลี่ยนตามทันที");
    loadNetworkInfo();
    document.querySelectorAll('img[src^="/api/qr.svg"]').forEach((img) => {
      img.src = `/api/qr.svg?target=join&t=${Date.now()}`;
    });
    // Control itself now on HTTPS: move this page there (the warning shows once if this
    // device hasn't installed ca.crt). Leaving HTTPS needs nothing: the page keeps working.
    const local = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
    const controlOnHttps = data.mode === "host" || data.mode === "all";
    if (!local && data.https_port && controlOnHttps && location.protocol !== "https:") {
      setTimeout(() => {
        location.href = `https://${location.hostname}:${data.https_port}${location.pathname}`;
      }, 1200);
    }
  } catch {
    renderHttpsMode(want, true, "บันทึกไม่สำเร็จ");
  }
});

function renderTls(st, note = "") {
  const serverRow = document.getElementById("tls-server-row");
  const caRow = document.getElementById("tls-ca-row");
  const serverEl = document.getElementById("tls-server-status");
  const caEl = document.getElementById("tls-ca-status");
  if (!serverRow || !caRow) return;
  serverRow.hidden = false;
  document.getElementById("btn-tls-renew").disabled = false;
  document.getElementById("btn-tls-new-ca").disabled = false;
  serverEl.className = "setting-sub";
  caEl.className = "setting-sub";
  if (!st) {
    caRow.hidden = true;
    serverEl.textContent = note || "ตรวจใบรับรองไม่สำเร็จ";
    return;
  }
  renderHttpsMode(st.mode, Boolean(st.enabled && st.https_port));
  if (!st.enabled || !st.server) {
    caRow.hidden = true;
    serverRow.hidden = true; // HTTPS off: nothing to show
    return;
  }
  caRow.hidden = !st.ca;
  serverEl.textContent = tlsAgeText(st.server);
  if (st.server.names?.length) serverEl.textContent += ` · สำหรับ ${st.server.names.join(", ")}`;
  if (st.server.renew_soon) serverEl.classList.add("warn");
  if (st.ca) {
    caEl.textContent = tlsAgeText(st.ca);
    if (st.ca.renew_soon) caEl.classList.add("warn");
  }
  if (note) serverEl.textContent = `${note} · ${serverEl.textContent}`;
}

// The extra port for guests (e.g. 80): saved here, opened at the next start of karaoke
function renderGuestPort(st, note = "") {
  const input = document.getElementById("guest-port-input");
  const noteEl = document.getElementById("guest-port-note");
  if (!input || !noteEl || !st) return;
  if (document.activeElement !== input) input.value = st.saved ? String(st.saved) : "";
  let text;
  if (st.from_env) text = `ตอนนี้ตั้งจากคำสั่ง (karaoke --guest-port หรือ KARAOKE_GUEST_PORT) ${st.open ? `แขกใช้ ${st.join_url}` : "แต่เปิดไม่ได้"} · ค่าที่บันทึกตรงนี้ใช้เมื่อสั่ง karaoke โดยไม่ระบุพอร์ตแขก`;
  else if (st.open && st.open === st.saved) text = `เปิดอยู่ แขกใช้ ${st.join_url} · เปิดเฉพาะหน้าขอเพลง`;
  else if (st.saved !== st.open) text = st.saved
    ? `จะเปิดพอร์ต ${st.saved} เมื่อสั่ง karaoke ใหม่ (ถ้าเปิดไม่ได้ ดูเหตุผลในหน้าต่าง karaoke)`
    : "จะปิดพอร์ตสำหรับแขกเมื่อสั่ง karaoke ใหม่";
  else text = "ไม่เปิด · ใส่ เช่น 80 แล้ว QR ขอเพลงจะไม่มี :8000 ให้พิมพ์";
  noteEl.textContent = (note ? `${note} · ` : "") + text;
}

async function loadGuestPort() {
  try {
    const resp = await fetch("/api/system/guest-port");
    if (resp.ok) renderGuestPort(await resp.json());
  } catch {
    /* the row keeps its hint */
  }
}

document.getElementById("guest-port-input")?.addEventListener("change", async (e) => {
  const raw = e.currentTarget.value.trim();
  const port = raw === "" ? 0 : Number(raw);
  if (!Number.isInteger(port) || port < 0 || port > 65535) {
    renderGuestPort({ saved: 0, open: 0 }, "พอร์ตต้องเป็น 1–65535");
    return;
  }
  try {
    const resp = await fetch("/api/system/guest-port", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ port }),
    });
    const data = await resp.json().catch(() => null);
    if (!resp.ok) throw new Error(data?.detail || "บันทึกไม่สำเร็จ");
    renderGuestPort(data, "✓ บันทึกแล้ว");
  } catch (err) {
    const noteEl = document.getElementById("guest-port-note");
    if (noteEl) noteEl.textContent = err.message || "บันทึกไม่สำเร็จ";
  }
});

async function loadTlsStatus() {
  try {
    const resp = await fetch("/api/system/tls");
    renderTls(resp.ok ? await resp.json() : null);
  } catch {
    renderTls(null);
  }
}

async function renewTls(newCa) {
  const msg = newCa
    ? "สร้าง CA ใหม่?\n\nเครื่องเวทีที่ติดตั้ง ca.crt ตัวเดิมไว้จะขึ้นคำเตือนอีก ต้องดาวน์โหลด ca.crt ใหม่ไปติดตั้งแทน (และลบตัวเดิมออก)"
    : "สร้างใบรับรอง HTTPS ใหม่?\n\nใช้ CA ตัวเดิม เครื่องเวทีที่ติดตั้ง ca.crt ไว้แล้วใช้ต่อได้เลย เครื่องเวทีที่เปิดอยู่จะใช้ใบใหม่เมื่อโหลดหน้าใหม่";
  if (!window.confirm(msg)) return;
  document.getElementById("btn-tls-renew").disabled = true;
  document.getElementById("btn-tls-new-ca").disabled = true;
  document.getElementById("tls-server-status").textContent = "กำลังสร้างใบรับรอง…";
  try {
    const resp = await fetch("/api/system/tls/renew", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ new_ca: newCa }),
    });
    renderTls(resp.ok ? await resp.json() : null, resp.ok ? "✓ สร้างใหม่แล้ว" : "สร้างใหม่ไม่สำเร็จ");
  } catch {
    renderTls(null, "สร้างใหม่ไม่สำเร็จ");
  }
}

document.getElementById("btn-tls-renew")?.addEventListener("click", () => renewTls(false));

// ---------------- Song cache (ตั้งค่า > ระบบ) ----------------
let cacheData = null;

function fmtBytes(n) {
  if (!n) return "0 MB";
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(n >= 100 * 1024 ** 3 ? 0 : 1)} GB`;
  return `${Math.max(1, Math.round(n / 1024 ** 2))} MB`;
}

// --- Backup / moving to a new machine -----------------------------------------------
const backupPlaceInput = document.getElementById("backup-place");
const backupPlacesList = document.getElementById("backup-places");
const backupAutoInput = document.getElementById("backup-auto");
const backupStatusEl = document.getElementById("backup-status");
const backupMeter = document.querySelector(".backup-meter");
const backupMeterFill = document.getElementById("backup-meter-fill");
const btnBackupRun = document.getElementById("btn-backup-run");
const btnBackupSave = document.getElementById("btn-backup-save");
let backupPoll = null;

function backupLastText(last) {
  if (!last) return "ยังไม่เคยสำรอง";
  const when = new Date(last.at * 1000).toLocaleString("th-TH", { dateStyle: "medium", timeStyle: "short" });
  if (!last.ok) return `⚠ ${when}: ${last.error}`;
  const failed = last.failed ? ` • คัดลอกไม่ได้ ${last.failed} ไฟล์` : "";
  return `✓ ${when} • คัดลอกใหม่ ${last.copied} ไฟล์ • ข้อมูลสำรองมี ${last.files} ไฟล์ (${fmtBytes(last.bytes)})${failed}`;
}

function renderBackup(d) {
  if (document.activeElement !== backupPlaceInput) backupPlaceInput.value = d.place || "";
  backupAutoInput.checked = Boolean(d.auto);
  backupAutoInput.disabled = !d.place;
  if (d.places) {
    backupPlacesList.innerHTML = "";
    d.places.forEach((pl) => {
      const opt = document.createElement("option");
      opt.value = pl.path;
      opt.label = pl.label;
      backupPlacesList.append(opt);
    });
  }
  const pr = d.progress || {};
  btnBackupRun.disabled = pr.running || !d.place;
  if (pr.running) {
    const pct = pr.total_bytes ? Math.round((pr.done_bytes / pr.total_bytes) * 100) : 0;
    backupMeter.hidden = false;
    backupMeterFill.style.width = `${pct}%`;
    const what = pr.action === "restore" ? "กำลังกู้คืน" : "กำลังสำรอง";
    backupStatusEl.textContent = pr.total_files
      ? `${what} ${pr.done_files}/${pr.total_files} ไฟล์ • ${fmtBytes(pr.done_bytes)} จาก ${fmtBytes(pr.total_bytes)}`
      : `${what}… กำลังดูว่ามีไฟล์ไหนใหม่`;
    btnBackupRun.textContent = "กำลังสำรอง…";
    if (!backupPoll) backupPoll = setInterval(loadBackup, 1000);
  } else {
    backupMeter.hidden = true;
    backupStatusEl.textContent = backupLastText(d.last);
    btnBackupRun.textContent = "สำรองตอนนี้";
    if (backupPoll) {
      clearInterval(backupPoll);
      backupPoll = null;
    }
  }
}

async function loadBackup() {
  try {
    const resp = await fetch("/api/backup");
    if (resp.ok) renderBackup(await resp.json());
  } catch {
    backupStatusEl.textContent = "อ่านสถานะไม่ได้";
  }
}

async function saveBackupSettings() {
  const resp = await fetch("/api/backup/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ place: backupPlaceInput.value.trim(), auto: backupAutoInput.checked }),
  });
  const d = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    backupStatusEl.textContent = `⚠ ${d.detail || "บันทึกไม่ได้"}`;
    return false;
  }
  await loadBackup();
  return true;
}

btnBackupSave.addEventListener("click", saveBackupSettings);
backupPlaceInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") saveBackupSettings();
});
backupAutoInput.addEventListener("change", saveBackupSettings);
btnBackupRun.addEventListener("click", async () => {
  btnBackupRun.disabled = true;
  const resp = await fetch("/api/backup/run", { method: "POST" });
  if (!resp.ok) {
    const d = await resp.json().catch(() => ({}));
    backupStatusEl.textContent = `⚠ ${d.detail || "เริ่มสำรองไม่ได้"}`;
    btnBackupRun.disabled = false;
    return;
  }
  loadBackup();
});

function fmtWhen(epochS) {
  if (!epochS) return "";
  const days = Math.floor((Date.now() / 1000 - epochS) / 86400);
  if (days <= 0) return "วันนี้";
  if (days === 1) return "เมื่อวาน";
  if (days < 30) return `${days} วันก่อน`;
  return new Date(epochS * 1000).toLocaleDateString("th-TH", { day: "numeric", month: "short", year: "2-digit" });
}

function renderCacheStatus(d, note = "") {
  const status = document.getElementById("cache-status");
  const input = document.getElementById("cache-limit-input");
  const fill = document.getElementById("cache-meter-fill");
  if (!status) return;
  if (!d) {
    status.textContent = note || "ตรวจพื้นที่ไม่สำเร็จ";
    return;
  }
  const limitBytes = d.limit_gb * 1024 ** 3;
  const share = Math.min(1, d.used_bytes / limitBytes);
  const nVideo = d.songs.filter((s) => s.has_video).length;
  status.textContent =
    `ใช้ ${fmtBytes(d.used_bytes)} จาก ${d.limit_gb} GB · ${nVideo} เพลง` +
    (d.disk_free_bytes ? ` · ดิสก์ว่าง ${fmtBytes(d.disk_free_bytes)}` : "") +
    (d.limit_from === "env" ? " · ตั้งจาก KARAOKE_CACHE_GB" : "");
  if (note) status.textContent = `${note} · ${status.textContent}`;
  status.classList.toggle("warn", share >= 0.95);
  fill.style.inlineSize = `${Math.round(share * 100)}%`;
  fill.parentElement.classList.toggle("full", share >= 0.95);
  if (document.activeElement !== input) input.value = String(d.limit_gb);
  input.min = String(d.min_gb);
  input.max = String(d.max_gb);
}

async function loadCacheStatus(note = "") {
  try {
    const resp = await fetch("/api/system/cache");
    cacheData = resp.ok ? await resp.json() : null;
  } catch {
    cacheData = null;
  }
  renderCacheStatus(cacheData, note);
  if (document.getElementById("cache-dialog")?.open) renderCacheList();
  return cacheData;
}

document.getElementById("cache-limit-input")?.addEventListener("change", async (e) => {
  const gb = Number(e.target.value);
  const min = Number(e.target.min) || 1;
  const max = Number(e.target.max) || 4000;
  if (!Number.isFinite(gb) || gb < min || gb > max) {
    renderCacheStatus(cacheData, `ใส่ได้ ${min}–${max} GB`);
    return;
  }
  const usedGb = (cacheData?.used_bytes || 0) / 1024 ** 3;
  if (gb < usedGb && !window.confirm(
    `ตอนนี้ใช้อยู่ ${usedGb.toFixed(1)} GB ตั้งเป็น ${gb} GB จะลบเพลงที่ไม่ได้เล่นนานที่สุดออกจนพอ\n(เพลงที่กำลังเล่น อยู่ในคิว หรืออยู่ในเพลย์ลิสต์ จะไม่ถูกลบ)`
  )) {
    e.target.value = String(cacheData?.limit_gb ?? "");
    return;
  }
  let data = null;
  try {
    const resp = await fetch("/api/system/cache/limit", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ gb }),
    });
    data = resp.ok ? await resp.json() : null;
  } catch {
    data = null;
  }
  const note = data
    ? `✓ บันทึกแล้ว${data.removed?.length ? ` ลบ ${data.removed.length} เพลง` : ""}`
    : "บันทึกไม่สำเร็จ";
  loadCacheStatus(note);
});

function cacheSongTitle(s) {
  return s.title || `(ไม่ทราบชื่อ) ${s.video_id}`;
}

function renderCacheList() {
  const list = document.getElementById("cache-list");
  const summary = document.getElementById("cache-summary");
  if (!list || !cacheData) return;
  const q = (document.getElementById("cache-filter").value || "").trim().toLowerCase();
  const sort = document.getElementById("cache-sort").value;
  let songs = cacheData.songs.slice();
  if (q) {
    const words = q.split(/\s+/);
    songs = songs.filter((s) => {
      const hay = `${s.title} ${s.channel} ${s.video_id}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    });
  }
  const when = (s) => s.last_played || s.used || 0;
  if (sort === "size") songs.sort((a, b) => b.bytes - a.bytes);
  else if (sort === "old") songs.sort((a, b) => when(a) - when(b));
  else if (sort === "recent") songs.sort((a, b) => when(b) - when(a));
  else songs.sort((a, b) => cacheSongTitle(a).localeCompare(cacheSongTitle(b), "th"));

  summary.textContent =
    `ใช้ ${fmtBytes(cacheData.used_bytes)} จาก ${cacheData.limit_gb} GB · ${cacheData.songs.length} รายการ` +
    (q ? ` · พบ ${songs.length}` : "") +
    " · เพลงที่ลบจะหายจากแท็บเคยเล่น ถ้าขอเพลงนั้นอีกจะดาวน์โหลดใหม่";
  list.innerHTML = "";
  if (!songs.length) {
    const li = document.createElement("li");
    li.className = "picker-row";
    li.textContent = q ? "ไม่พบเพลงที่ค้นหา" : "ยังไม่มีเพลงที่เก็บไว้";
    list.appendChild(li);
    return;
  }
  for (const s of songs) {
    const li = document.createElement("li");
    li.className = "cache-item";
    const img = document.createElement("img");
    img.className = "song-thumb";
    img.src = s.thumbnail;
    img.alt = "";
    img.loading = "lazy";
    const text = document.createElement("div");
    text.className = "cache-item-text";
    const title = document.createElement("span");
    title.className = "cache-item-title";
    title.textContent = cacheSongTitle(s);
    title.title = cacheSongTitle(s);
    const meta = document.createElement("span");
    meta.className = "cache-item-meta";
    const bits = [];
    if (s.channel) bits.push(s.channel);
    if (s.duration_text && s.duration_text !== "--:--") bits.push(s.duration_text);
    if (s.height) bits.push(`${s.height}p`);
    if (s.has_ai) bits.push("แยกเสียงร้องแล้ว");
    if (!s.has_video) bits.push("ไม่มีวิดีโอ (ไฟล์ค้าง)");
    if (s.plays) bits.push(`เล่น ${s.plays} ครั้ง`);
    if (when(s)) bits.push(`ล่าสุด ${fmtWhen(when(s))}`);
    meta.textContent = bits.join(" · ");
    const badges = document.createElement("div");
    badges.className = "cache-item-badges";
    const badge = (label, cls = "") => {
      const b = document.createElement("span");
      b.className = `cache-badge ${cls}`.trim();
      b.textContent = label;
      badges.appendChild(b);
    };
    if (s.playing) badge("กำลังเล่น", "live");
    if (s.queued) badge("อยู่ในคิว");
    if (s.in_playlist) badge("อยู่ในเพลย์ลิสต์");
    text.append(title, meta);
    if (badges.childElementCount) text.appendChild(badges);
    const size = document.createElement("span");
    size.className = "cache-item-size";
    size.textContent = fmtBytes(s.bytes);
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn-secondary btn-del";
    del.textContent = "ลบ";
    del.disabled = s.playing;
    del.title = s.playing ? "เพลงนี้กำลังเล่นอยู่" : "ลบวิดีโอ เสียงที่แยกแล้ว และเวลาเนื้อเพลงของเพลงนี้";
    del.addEventListener("click", () => deleteCachedSong(s, del));
    const toList = document.createElement("button");
    toList.type = "button";
    toList.className = "btn-secondary btn-del";
    toList.textContent = "+ ลิสต์";
    toList.setAttribute("aria-label", `เพิ่ม ${cacheSongTitle(s)} ลงเพลย์ลิสต์`);
    toList.addEventListener("click", () => openPlaylistPicker({ ...s, title: cacheSongTitle(s) }));
    const actions = document.createElement("div");
    actions.className = "cache-item-actions";
    actions.append(toList, del);
    li.append(img, text, size, actions);
    list.appendChild(li);
  }
}

async function deleteCachedSong(s, btn) {
  const extra = s.queued || s.in_playlist
    ? `\n\nเพลงนี้${s.queued ? "อยู่ในคิว" : "อยู่ในเพลย์ลิสต์"} ถ้าจะเล่นต้องดาวน์โหลด แยกเสียง และจับเวลาเนื้อเพลงใหม่`
    : "";
  if (!window.confirm(`ลบ "${cacheSongTitle(s)}" (${fmtBytes(s.bytes)}) ออกจากเครื่อง?${extra}`)) return;
  btn.disabled = true;
  btn.textContent = "กำลังลบ…";
  try {
    const resp = await fetch(`/api/system/cache/${encodeURIComponent(s.video_id)}`, { method: "DELETE" });
    if (!resp.ok) throw new Error();
    const d = await resp.json();
    await loadCacheStatus(`✓ ลบแล้ว ${fmtBytes(d.freed_bytes)}`);
  } catch {
    btn.disabled = false;
    btn.textContent = "ลบ";
    window.alert("ลบไม่สำเร็จ");
  }
}

document.getElementById("btn-open-cache")?.addEventListener("click", async () => {
  document.getElementById("cache-dialog").showModal();
  if (!cacheData) await loadCacheStatus();
  renderCacheList();
});
// After adding a stored song to a playlist, its "อยู่ในเพลย์ลิสต์" badge shows up.
playlistPickerDialog?.addEventListener("close", () => {
  if (document.getElementById("cache-dialog")?.open) loadCacheStatus();
});
document.getElementById("cache-filter")?.addEventListener("input", renderCacheList);
document.getElementById("cache-sort")?.addEventListener("change", renderCacheList);
document.getElementById("btn-tls-new-ca")?.addEventListener("click", () => renewTls(true));

connectWebSocket();

// ---------------- Playlists & Picker ----------------

function switchLeftTab(target) {
  leftTabBtns.forEach((btn) => {
    const active = btn.dataset.leftTab === target;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  if (tabSearch) tabSearch.hidden = target !== "search";
  if (tabPlaylists) tabPlaylists.hidden = target !== "playlists";
  if (tabHistory) tabHistory.hidden = target !== "history";
  if (target === "history") loadLibrary();
}

leftTabBtns.forEach((btn) => {
  btn.addEventListener("click", () => switchLeftTab(btn.dataset.leftTab));
});

function songPayloadFromItem(song) {
  return {
    video_id: song.video_id,
    title: song.title || "Untitled",
    channel: song.channel || "YouTube",
    duration: Number(song.duration) || 0,
    duration_text: song.duration_text || "--:--",
    thumbnail: song.thumbnail || "",
    is_karaoke: Boolean(song.is_karaoke),
  };
}

async function loadPlaylists() {
  try {
    const resp = await fetch("/api/playlists");
    if (resp.ok) {
      const data = await resp.json();
      playlistsCache = data.playlists || [];
      renderPlaylists();
    }
  } catch {
    // ignore
  }
}

function renderPlaylists() {
  if (playlistCount) {
    playlistCount.textContent = String(playlistsCache.length);
  }
  if (!playlistListEl || !playlistEmpty) return;

  playlistEmpty.hidden = playlistsCache.length > 0;
  playlistListEl.innerHTML = "";

  playlistsCache.forEach((pl) => {
    const li = document.createElement("li");
    li.className = "playlist-card";

    const info = document.createElement("div");
    info.className = "playlist-card-info";
    info.addEventListener("click", () => openPlaylistDetail(pl.playlist_id));

    const nameEl = document.createElement("div");
    nameEl.className = "playlist-card-name";
    nameEl.textContent = pl.name;

    const songs = pl.songs || [];
    const totalSec = songs.reduce((acc, s) => acc + (Number(s.duration) || 0), 0);
    const metaEl = document.createElement("div");
    metaEl.className = "playlist-card-meta";
    metaEl.textContent = `${songs.length} เพลง${totalSec > 0 ? ` • ${formatTime(totalSec)}` : ""}`;
    info.append(nameEl, metaEl);

    const actions = document.createElement("div");
    actions.className = "playlist-card-actions";
    actions.append(
      makeButton({
        text: "▶ เล่น",
        className: "btn-primary",
        disabled: songs.length === 0,
        ariaLabel: `เล่นเพลย์ลิสต์ ${pl.name}`,
        onClick: () => playPlaylist(pl.playlist_id, { mode: "replace", shuffle: false }),
      }),
      makeButton({
        text: "🔀",
        className: "icon-btn",
        disabled: songs.length === 0,
        ariaLabel: `สุ่มเล่นเพลย์ลิสต์ ${pl.name}`,
        onClick: () => playPlaylist(pl.playlist_id, { mode: "replace", shuffle: true }),
      }),
      makeButton({
        text: "เปิด",
        className: "btn-secondary",
        ariaLabel: `จัดการเพลย์ลิสต์ ${pl.name}`,
        onClick: () => openPlaylistDetail(pl.playlist_id),
      })
    );

    li.append(info, actions);
    playlistListEl.appendChild(li);
  });

  renderPlaylistFilter();

  if (activePlaylistId) {
    const active = playlistsCache.find((p) => p.playlist_id === activePlaylistId);
    if (active) {
      renderPlaylistDetail(active);
    } else {
      closePlaylistDetail();
    }
  }

  if (playlistPickerDialog?.open && pickerTargetSong) {
    renderPickerList();
  }
}

function openPlaylistDetail(playlistId) {
  activePlaylistId = playlistId;
  const pl = playlistsCache.find((p) => p.playlist_id === playlistId);
  if (!pl) {
    closePlaylistDetail();
    return;
  }
  if (playlistListView) playlistListView.hidden = true;
  if (playlistDetailView) playlistDetailView.hidden = false;
  if (playlistFilterOne) playlistFilterOne.value = "";
  renderPlaylistDetail(pl);
}

function closePlaylistDetail() {
  activePlaylistId = null;
  if (playlistDetailView) playlistDetailView.hidden = true;
  if (playlistListView) playlistListView.hidden = false;
}

function renderPlaylistDetail(pl) {
  if (!playlistDetailTitle || !playlistSongsList || !playlistSongsEmpty) return;
  const songs = pl.songs || [];
  playlistDetailTitle.textContent = `${pl.name} (${songs.length})`;
  playlistSongsEmpty.hidden = songs.length > 0;
  if (btnPlaylistPlayAll) btnPlaylistPlayAll.disabled = songs.length === 0;
  if (btnPlaylistShuffle) btnPlaylistShuffle.disabled = songs.length === 0;
  if (btnPlaylistAppend) btnPlaylistAppend.disabled = songs.length === 0;

  playlistSongsList.innerHTML = "";
  const q = playlistFilterOne ? playlistFilterOne.value : "";
  let shown = 0;
  songs.forEach((song, idx) => {
    if (!songMatches(song, q)) return;
    shown += 1;
    const actions = [
      makeButton({
        text: "▶",
        className: "icon-btn btn-primary",
        ariaLabel: `เล่น ${song.title} ทันที`,
        onClick: () =>
          postJson("/api/queue/add", {
            ...songPayloadFromItem(song),
            requested_by: "Host",
            play_now: true,
          }),
      }),
      queueAddButton(song, () => songPayloadFromItem(song)),
      makeButton({
        text: "✕",
        className: "icon-btn btn-ghost danger",
        ariaLabel: `ลบ ${song.title} ออกจากเพลย์ลิสต์`,
        onClick: async () => {
          const resp = await fetch(
            `/api/playlists/${encodeURIComponent(pl.playlist_id)}/songs/${encodeURIComponent(song.item_id)}`,
            { method: "DELETE" }
          );
          if (resp.ok) {
            const data = await resp.json();
            playlistsCache = data.playlists || [];
            renderPlaylists();
          }
        },
      }),
    ];
    playlistSongsList.appendChild(
      buildSongRow(song, { titlePrefix: `${idx + 1}. `, actions, inQueue: getQueuedVideoIds().has(song.video_id) })
    );
  });
  if (songs.length && !shown) {
    playlistSongsEmpty.hidden = false;
    playlistSongsEmpty.textContent = "ไม่พบเพลงที่ค้นหาในเพลย์ลิสต์นี้";
  } else {
    playlistSongsEmpty.textContent = 'เพลย์ลิสต์นี้ยังไม่มีเพลง — ค้นหาเพลงแล้วกด "+ ลิสต์" เพื่อเพิ่มได้เลย';
  }
}

// ---------------- Searching song lists (playlists, play history) ----------------

function foldText(text) {
  return String(text || "").toLocaleLowerCase("th").normalize("NFC");
}

// Every word typed must appear in the title or channel, in any order.
function songMatches(song, query) {
  const words = foldText(query).split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = foldText(`${song.title} ${song.channel}`);
  return words.every((w) => hay.includes(w));
}

function addSubtextPrefix(row, text) {
  const sub = row.querySelector(".song-subtext");
  if (!sub) return;
  const tag = document.createElement("span");
  tag.className = "song-from";
  tag.textContent = text;
  sub.prepend(tag, " • ");
}

function queueSongButtons(song, { withPicker = false } = {}) {
  const payload = songPayloadFromItem(song);
  const buttons = [
    makeButton({
      text: "▶",
      className: "icon-btn btn-primary",
      ariaLabel: `เล่น ${song.title} ทันที`,
      onClick: () => postJson("/api/queue/add", { ...payload, requested_by: "Host", play_now: true }),
    }),
    queueAddButton(song, () => payload),
  ];
  if (withPicker) {
    buttons.push(
      makeButton({
        text: "+ ลิสต์",
        className: "btn-secondary",
        ariaLabel: `เพิ่ม ${song.title} ลงเพลย์ลิสต์`,
        onClick: () => openPlaylistPicker(payload),
      })
    );
  }
  return buttons;
}

// Playlist list view: typing shows the matching songs of every playlist instead of the cards.
function renderPlaylistFilter() {
  if (!playlistFilterAll || !playlistFilterResults) return;
  const q = playlistFilterAll.value.trim();
  const searching = q.length > 0;
  playlistListEl.hidden = searching;
  if (playlistCreateForm) playlistCreateForm.hidden = searching;
  if (searching) playlistEmpty.hidden = true;
  playlistFilterResults.hidden = !searching;
  playlistFilterResults.innerHTML = "";
  if (!searching) {
    if (playlistFilterEmpty) playlistFilterEmpty.hidden = true;
    return;
  }
  let shown = 0;
  playlistsCache.forEach((pl) => {
    (pl.songs || []).forEach((song) => {
      if (!songMatches(song, q)) return;
      shown += 1;
      const actions = queueSongButtons(song);
      actions.push(
        makeButton({
          text: "เปิด",
          className: "btn-secondary",
          ariaLabel: `เปิดเพลย์ลิสต์ ${pl.name}`,
          onClick: () => openPlaylistDetail(pl.playlist_id),
        })
      );
      const row = buildSongRow(song, { actions, inQueue: getQueuedVideoIds().has(song.video_id) });
      addSubtextPrefix(row, `🎵 ${pl.name}`);
      playlistFilterResults.appendChild(row);
    });
  });
  if (playlistFilterEmpty) playlistFilterEmpty.hidden = shown > 0;
}

playlistFilterAll?.addEventListener("input", renderPlaylistFilter);
playlistFilterOne?.addEventListener("input", () => {
  const pl = playlistsCache.find((p) => p.playlist_id === activePlaylistId);
  if (pl) renderPlaylistDetail(pl);
});

function playedAgo(epochSec) {
  const sec = Math.max(0, Date.now() / 1000 - epochSec);
  if (sec < 3600) return `${Math.max(1, Math.round(sec / 60))} นาทีที่แล้ว`;
  if (sec < 86400) return `${Math.round(sec / 3600)} ชม.ที่แล้ว`;
  const days = Math.round(sec / 86400);
  return days < 30 ? `${days} วันที่แล้ว` : new Date(epochSec * 1000).toLocaleDateString("th-TH");
}

async function loadLibrary() {
  try {
    const resp = await fetch("/api/library");
    if (!resp.ok) return;
    historySongs = (await resp.json()).songs || [];
    renderHistory();
  } catch {
    // ignore
  }
}

function renderHistory() {
  if (historyCount) historyCount.textContent = String(historySongs.length);
  if (!historyList || !historyEmpty) return;
  const q = historyFilter ? historyFilter.value : "";
  const queuedIds = getQueuedVideoIds();
  historyList.innerHTML = "";
  let shown = 0;
  historySongs.forEach((song) => {
    if (!songMatches(song, q)) return;
    shown += 1;
    const row = buildSongRow(song, {
      inQueue: queuedIds.has(song.video_id),
      actions: queueSongButtons(song, { withPicker: true }),
    });
    addSubtextPrefix(row, song.plays > 1 ? `${playedAgo(song.last_played)} · ${song.plays} ครั้ง` : playedAgo(song.last_played));
    historyList.appendChild(row);
  });
  historyEmpty.hidden = shown > 0;
  historyEmpty.textContent = historySongs.length
    ? "ไม่พบเพลงที่ค้นหาในเพลงที่เคยเล่น"
    : "ยังไม่มีเพลงที่เล่นแล้วเก็บไว้ในเครื่อง";
}

historyFilter?.addEventListener("input", renderHistory);

async function playPlaylist(playlistId, { mode = "replace", shuffle = false } = {}) {
  await postJson(`/api/playlists/${encodeURIComponent(playlistId)}/play`, {
    mode,
    shuffle,
  });
}

playlistCreateForm?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = playlistNameInput.value.trim();
  if (!name) return;
  const resp = await fetch("/api/playlists", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (resp.ok) {
    const data = await resp.json();
    playlistsCache = data.playlists || [];
    playlistNameInput.value = "";
    renderPlaylists();
  }
});

btnPlaylistBack?.addEventListener("click", closePlaylistDetail);

btnPlaylistRename?.addEventListener("click", async () => {
  const pl = playlistsCache.find((p) => p.playlist_id === activePlaylistId);
  if (!pl) return;
  const nextName = window.prompt("ตั้งชื่อเพลย์ลิสต์ใหม่:", pl.name);
  if (!nextName || !nextName.trim()) return;
  const resp = await fetch(`/api/playlists/${encodeURIComponent(pl.playlist_id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: nextName.trim() }),
  });
  if (resp.ok) {
    const data = await resp.json();
    playlistsCache = data.playlists || [];
    renderPlaylists();
  }
});

btnPlaylistDelete?.addEventListener("click", async () => {
  const pl = playlistsCache.find((p) => p.playlist_id === activePlaylistId);
  if (!pl) return;
  if (!window.confirm(`ลบเพลย์ลิสต์ "${pl.name}" ใช่หรือไม่?`)) return;
  const resp = await fetch(`/api/playlists/${encodeURIComponent(pl.playlist_id)}`, {
    method: "DELETE",
  });
  if (resp.ok) {
    const data = await resp.json();
    playlistsCache = data.playlists || [];
    closePlaylistDetail();
    renderPlaylists();
  }
});

btnPlaylistPlayAll?.addEventListener("click", () => {
  if (activePlaylistId) playPlaylist(activePlaylistId, { mode: "replace", shuffle: false });
});

btnPlaylistShuffle?.addEventListener("click", () => {
  if (activePlaylistId) playPlaylist(activePlaylistId, { mode: "replace", shuffle: true });
});

btnPlaylistAppend?.addEventListener("click", () => {
  if (activePlaylistId) playPlaylist(activePlaylistId, { mode: "append", shuffle: false });
});

btnSaveQueuePlaylist?.addEventListener("click", async () => {
  const defaultName = `คิวเพลง (${new Date().toLocaleDateString("th-TH")})`;
  const name = window.prompt("ตั้งชื่อเพลย์ลิสต์สำหรับบันทึกคิวปัจจุบัน:", defaultName);
  if (!name || !name.trim()) return;
  const resp = await fetch("/api/playlists", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: name.trim(), from_queue: true }),
  });
  if (resp.ok) {
    const data = await resp.json();
    playlistsCache = data.playlists || [];
    renderPlaylists();
    switchLeftTab("playlists");
    if (data.playlist?.playlist_id) {
      openPlaylistDetail(data.playlist.playlist_id);
    }
  }
});

function openPlaylistPicker(song) {
  pickerTargetSong = songPayloadFromItem(song);
  if (pickerSongName) {
    pickerSongName.textContent = pickerTargetSong.title;
  }
  if (pickerNewName) {
    pickerNewName.value = "";
  }
  renderPickerList();
  playlistPickerDialog?.showModal();
}

function renderPickerList() {
  if (!pickerPlaylistList || !pickerTargetSong) return;
  pickerPlaylistList.innerHTML = "";
  if (playlistsCache.length === 0) {
    const empty = document.createElement("li");
    empty.className = "empty-msg";
    empty.textContent = "ยังไม่มีเพลย์ลิสต์ — พิมพ์ชื่อด้านบนเพื่อสร้างใหม่ได้เลย";
    pickerPlaylistList.appendChild(empty);
    return;
  }
  playlistsCache.forEach((pl) => {
    const li = document.createElement("li");
    li.className = "picker-row";

    const info = document.createElement("div");
    info.style.minWidth = "0";
    const nameEl = document.createElement("div");
    nameEl.className = "picker-row-name";
    nameEl.textContent = pl.name;
    const metaEl = document.createElement("div");
    metaEl.className = "picker-row-meta";
    metaEl.textContent = `${(pl.songs || []).length} เพลง`;
    info.append(nameEl, metaEl);

    const alreadyIn = (pl.songs || []).some((s) => s.video_id === pickerTargetSong.video_id);
    const addBtn = makeButton({
      text: alreadyIn ? "✓ มีแล้ว" : "+ เพิ่ม",
      className: alreadyIn ? "btn-added" : "btn-primary",
      disabled: alreadyIn,
      onClick: async () => {
        const resp = await fetch(
          `/api/playlists/${encodeURIComponent(pl.playlist_id)}/songs`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(pickerTargetSong),
          }
        );
        if (resp.ok) {
          const data = await resp.json();
          playlistsCache = data.playlists || [];
          renderPlaylists();
        }
      },
    });
    li.append(info, addBtn);
    pickerPlaylistList.appendChild(li);
  });
}

pickerCreateForm?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const name = pickerNewName.value.trim();
  if (!name || !pickerTargetSong) return;
  const createResp = await fetch("/api/playlists", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
  if (!createResp.ok) return;
  const created = await createResp.json();
  const newId = created.playlist?.playlist_id;
  if (!newId) return;
  const addResp = await fetch(`/api/playlists/${encodeURIComponent(newId)}/songs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(pickerTargetSong),
  });
  if (addResp.ok) {
    const data = await addResp.json();
    playlistsCache = data.playlists || [];
    pickerNewName.value = "";
    renderPlaylists();
  }
});


// --- YouTube refusing us: a pop-up once per rest; the optional account -----------------

const ytBlockDialog = document.getElementById("yt-block-dialog");
const ytAccountDialog = document.getElementById("yt-account-dialog");
const ytAccountStatus = document.getElementById("yt-account-status");
const ytAgree = document.getElementById("yt-agree");
const ytFile = document.getElementById("yt-cookies-file");
const btnYtConnect = document.getElementById("btn-yt-connect");
const btnYtForget = document.getElementById("btn-yt-forget");
const ytAccountResult = document.getElementById("yt-account-result");
const ytBlockResult = document.getElementById("yt-block-result");
let ytNotice = null;
let ytNoticeShownFor = sessionStorage.getItem("ytNoticeShownFor") || "";

function ytLeftText(until) {
  const sec = Math.max(0, Math.round(until - Date.now() / 1000));
  return sec > 0 ? `อีกราว ${waitText(sec)}` : "กำลังจะลองใหม่";
}

function fillYoutubeNotice() {
  const n = ytNotice;
  if (!n) return;
  const signin = n.kind === "signin";
  const what = document.getElementById("yt-block-what");
  if (n.until) {
    what.textContent = signin
      ? `YouTube ตอบว่า "Sign in to confirm you're not a bot" (ให้ล็อกอินเพื่อยืนยันว่าไม่ใช่บอท) ระบบพักโหลดเพลงใหม่ ${ytLeftText(n.until)}`
      : `YouTube ตอบว่าส่งคำขอถี่เกินไป ระบบพักโหลดเพลงใหม่ ${ytLeftText(n.until)} แล้วจะลองใหม่เอง`;
  } else {
    what.textContent = "YouTube ยังให้โหลดเพลงตามปกติ";
  }
  document.getElementById("yt-block-search").textContent = n.search_too
    ? " · การค้นหา YouTube พักด้วย (ค้นเพลงในเครื่องได้)"
    : " · ค้นหา YouTube ได้ตามปกติ";
  document.getElementById("yt-block-signin").hidden = !(n.until && signin);
  document.getElementById("yt-block-busy").hidden = !(n.until && !signin);
  document.getElementById("yt-block-expired").hidden = !n.expired;
  document.getElementById("btn-yt-retry").hidden = !n.until;
  document.getElementById("btn-yt-open").hidden = !(n.until && !signin);
  document.getElementById("btn-yt-connect-from-block").textContent = n.account
    ? "บัญชี YouTube…"
    : "เชื่อมบัญชี YouTube (ไม่บังคับ)…";
}

const ytPill = document.getElementById("btn-yt-pill");

// Always in the top bar while YouTube refuses us (the pop-up shows once per rest).
function fillYoutubePill() {
  const n = ytNotice;
  const left = n?.until ? Math.round(n.until - Date.now() / 1000) : 0;
  if (n && left > 0) {
    const what = n.kind === "signin" ? "YouTube ขอให้ล็อกอิน" : "YouTube บล็อกชั่วคราว";
    ytPill.textContent = `⚠️ ${what} · ${n.search_too ? "ค้นหา/" : ""}โหลดเพลงใหม่อีก ${waitText(left)}`;
    ytPill.classList.remove("expired");
    ytPill.hidden = false;
  } else if (n?.expired) {
    ytPill.textContent = "⚠️ บัญชี YouTube หมดอายุ";
    ytPill.classList.add("expired");
    ytPill.hidden = false;
  } else {
    ytPill.hidden = true;
  }
}

ytPill.addEventListener("click", () => {
  if (!ytNotice) return;
  fillYoutubeNotice();
  ytBlockResult.textContent = "";
  if (!ytBlockDialog.open) ytBlockDialog.showModal();
});

function showYoutubeNotice(notice) {
  ytNotice = notice;
  fillYoutubePill();
  if (!notice) {
    if (ytBlockDialog.open) ytBlockDialog.close();
    return;
  }
  fillYoutubeNotice();
  // Once per rest (and once for expired cookies), not on every state update.
  const key = `${notice.until || 0}:${notice.expired ? 1 : 0}`;
  if (key !== ytNoticeShownFor && !ytBlockDialog.open && !ytAccountDialog.open) {
    ytNoticeShownFor = key;
    sessionStorage.setItem("ytNoticeShownFor", key);
    ytBlockResult.textContent = "";
    ytBlockDialog.showModal();
  }
}

setInterval(() => {
  fillYoutubePill();
  if (ytBlockDialog.open) fillYoutubeNotice();
}, 15000);

document.getElementById("btn-yt-open").addEventListener("click", () => {
  window.open("https://www.youtube.com/", "_blank", "noopener");
});

document.getElementById("btn-yt-retry").addEventListener("click", async (ev) => {
  ev.currentTarget.disabled = true;
  ytBlockResult.textContent = "กำลังลองใหม่…";
  try {
    const resp = await fetch("/api/youtube/retry-now", { method: "POST" });
    ytBlockResult.textContent = resp.ok
      ? "หยุดพักแล้ว ระบบจะลองโหลดเพลงในคิวทีละเพลง ถ้า YouTube ยังไม่ให้ หน้าต่างนี้จะขึ้นอีกครั้ง"
      : "สั่งไม่สำเร็จ";
    if (resp.ok) setTimeout(() => ytBlockDialog.open && ytBlockDialog.close(), 2500);
  } catch {
    ytBlockResult.textContent = "สั่งไม่สำเร็จ";
  }
  ev.currentTarget.disabled = false;
});

function showYtAccount(d) {
  let text;
  if (!d.connected) {
    text = "ไม่ได้เชื่อม — โหลดเพลงแบบไม่ล็อกอิน (ค่าเริ่มต้น)";
  } else if (d.expired) {
    text = "เชื่อมไว้ แต่ cookies ใช้ไม่ได้แล้ว — เชื่อมใหม่หรือยกเลิก";
  } else {
    const when = d.saved_at ? new Date(d.saved_at * 1000).toLocaleString("th-TH") : "";
    text = `เชื่อมแล้ว — ใช้ทุกครั้งที่โหลดเพลง (ไม่ใช้กับการค้นหา)${when ? ` · อัปเดต ${when}` : ""}`;
  }
  ytAccountStatus.textContent = text;
  document.getElementById("yt-account-now").textContent = `สถานะ: ${text}`;
  btnYtForget.hidden = !d.connected;
  btnYtFromBrowser.textContent = d.connected ? "ล็อกอินใหม่แล้ว ใช้บัญชีนี้แทน" : "ล็อกอินเสร็จแล้ว ใช้บัญชีนี้";
}

const ytBrowser = document.getElementById("yt-browser");
const btnYtOpenSignin = document.getElementById("btn-yt-open-signin");
const btnYtFromBrowser = document.getElementById("btn-yt-from-browser");

async function loadYtBrowsers() {
  try {
    const resp = await fetch("/api/youtube/browsers");
    if (!resp.ok) return;
    const { browsers } = await resp.json();
    ytBrowser.innerHTML = "";
    for (const b of browsers) ytBrowser.add(new Option(b.name, b.id));
    ytBrowser.hidden = browsers.length < 2;
    document.getElementById("yt-browser-name").textContent = browsers[0]?.name || "เบราว์เซอร์";
    document.getElementById("yt-no-browser").hidden = browsers.length > 0;
    document.getElementById("yt-signin-steps").hidden = browsers.length === 0;
    if (!browsers.length) document.getElementById("yt-file-way").open = true;
  } catch {
    /* the file way still works */
  }
  syncYtConnect();
}

ytBrowser.addEventListener("change", () => {
  document.getElementById("yt-browser-name").textContent =
    ytBrowser.selectedOptions[0]?.textContent || "เบราว์เซอร์";
});

btnYtOpenSignin.addEventListener("click", async () => {
  if (!ytAgree.checked) return;
  btnYtOpenSignin.disabled = true;
  try {
    const resp = await fetch("/api/youtube/account/open-signin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ browser: ytBrowser.value }),
    });
    const d = await resp.json().catch(() => ({}));
    ytAccountResult.textContent = resp.ok
      ? "เปิดหน้าล็อกอินบนเครื่องที่รันระบบแล้ว: ล็อกอินด้วยบัญชีสำรอง แล้วกดปุ่มข้อ 3"
      : d.detail || "เปิดหน้าล็อกอินไม่ได้";
  } catch {
    ytAccountResult.textContent = "เปิดหน้าล็อกอินไม่ได้";
  }
  syncYtConnect();
});

btnYtFromBrowser.addEventListener("click", async () => {
  if (!ytAgree.checked) return;
  btnYtFromBrowser.disabled = true;
  ytAccountResult.textContent = "กำลังอ่านการล็อกอิน… (ถ้า Mac ถามรหัสผ่าน ให้กดอนุญาต)";
  try {
    const resp = await fetch("/api/youtube/account/from-browser", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ browser: ytBrowser.value }),
    });
    const d = await resp.json().catch(() => ({}));
    if (resp.ok) {
      showYtAccount(d);
      ytAccountResult.textContent = "✓ เชื่อมแล้ว ระบบจะลองโหลดเพลงในคิวใหม่ทันที";
      ytAgree.checked = false;
    } else {
      ytAccountResult.textContent = d.detail || "เชื่อมไม่สำเร็จ";
    }
  } catch {
    ytAccountResult.textContent = "เชื่อมไม่สำเร็จ";
  }
  syncYtConnect();
});

async function loadYtAccount() {
  try {
    const resp = await fetch("/api/youtube/account");
    if (resp.ok) showYtAccount(await resp.json());
  } catch {
    /* shown next time */
  }
}

function openYtAccount() {
  ytAgree.checked = false;
  ytFile.value = "";
  ytAccountResult.textContent = "";
  syncYtConnect();
  loadYtAccount();
  loadYtBrowsers();
  if (ytBlockDialog.open) ytBlockDialog.close();
  ytAccountDialog.showModal();
}

document.getElementById("btn-yt-account").addEventListener("click", openYtAccount);
document.getElementById("btn-yt-connect-from-block").addEventListener("click", openYtAccount);

function syncYtConnect() {
  btnYtConnect.disabled = !(ytAgree.checked && ytFile.files.length);
  const ready = ytAgree.checked && Boolean(ytBrowser.value);
  btnYtOpenSignin.disabled = !ready;
  btnYtFromBrowser.disabled = !ready;
}
ytAgree.addEventListener("change", syncYtConnect);
ytFile.addEventListener("change", syncYtConnect);

btnYtConnect.addEventListener("click", async () => {
  const file = ytFile.files[0];
  if (!file || !ytAgree.checked) return;
  btnYtConnect.disabled = true;
  ytAccountResult.textContent = "กำลังตรวจไฟล์…";
  try {
    const resp = await fetch("/api/youtube/account", {
      method: "POST",
      headers: { "Content-Type": "text/plain" },
      body: await file.text(),
    });
    const d = await resp.json().catch(() => ({}));
    if (resp.ok) {
      showYtAccount(d);
      ytAccountResult.textContent = "✓ เชื่อมแล้ว ระบบจะลองโหลดเพลงในคิวใหม่ทันที";
      ytFile.value = "";
      ytAgree.checked = false;
    } else {
      ytAccountResult.textContent = d.detail || "เชื่อมไม่สำเร็จ";
    }
  } catch {
    ytAccountResult.textContent = "เชื่อมไม่สำเร็จ";
  }
  syncYtConnect();
});

btnYtForget.addEventListener("click", async () => {
  if (!confirm("ยกเลิกการเชื่อมบัญชี YouTube?\nระบบจะลบ cookies ที่เก็บไว้ และกลับไปโหลดแบบไม่ล็อกอิน")) return;
  try {
    const resp = await fetch("/api/youtube/account", { method: "DELETE" });
    if (resp.ok) {
      showYtAccount(await resp.json());
      ytAccountResult.textContent = "ยกเลิกแล้ว";
    }
  } catch {
    ytAccountResult.textContent = "ยกเลิกไม่สำเร็จ";
  }
});

loadYtAccount();


// --- The Stage from the main page: full screen, volume, mute ---------------------------

const btnStageFullscreen = document.getElementById("btn-stage-fullscreen");
const btnStageMute = document.getElementById("btn-stage-mute");
const volumeOut = document.getElementById("volume-out");
const stageScreens = document.getElementById("stage-screens");
let stageAllFullscreen = false;

function showVolume(vol) {
  const pct = Math.round(vol * 100);
  volumeOut.textContent = `${pct}%`;
  const muted = pct === 0;
  btnStageMute.setAttribute("aria-pressed", String(muted));
  btnStageMute.textContent = muted ? "🔇" : "🔊";
  btnStageMute.setAttribute("aria-label", muted ? "เปิดเสียงหน้าเวที" : "ปิดเสียงหน้าเวที");
  if (!muted) localStorage.setItem("stageVolumeBeforeMute", String(vol));
}

function showStageScreens(screens) {
  const count = screens?.count || 0;
  const full = screens?.fullscreen || 0;
  const waiting = screens?.waiting_tap || 0;
  stageAllFullscreen = count > 0 && full === count;
  btnStageFullscreen.textContent = stageAllFullscreen ? "🗗 ออกจากเต็มจอ" : "⛶ เวทีเต็มจอ";
  btnStageFullscreen.disabled = count === 0;
  stageScreens.textContent =
    count === 0
      ? "ไม่มีจอเวทีเปิดอยู่"
      : waiting
        ? `แตะที่จอเวที 1 ครั้งเพื่อเต็มจอ (รอ ${waiting} เครื่อง)`
        : `จอเวที ${count} เครื่อง · เต็มจอ ${full}`;
  stageScreens.classList.toggle("waiting", waiting > 0);
}

btnStageFullscreen.addEventListener("click", () => {
  postJson("/api/stage/fullscreen", { enter: !stageAllFullscreen });
});

btnStageMute.addEventListener("click", () => {
  const muted = Number(volumeSlider.value) === 0;
  const back = Number(localStorage.getItem("stageVolumeBeforeMute")) || 1;
  const vol = muted ? back : 0;
  volumeSlider.value = String(vol);
  showVolume(vol);
  postJson("/api/playback", { volume: vol });
});
