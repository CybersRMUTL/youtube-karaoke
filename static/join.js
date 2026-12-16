import { enableQueueDragSort } from "/static/drag-sort.js";

const connDot = document.getElementById("conn-dot");
const btnChangeName = document.getElementById("btn-change-name");
const displayGuestName = document.getElementById("display-guest-name");
const nowTitle = document.getElementById("now-title");

const guestClosedBanner = document.getElementById("guest-closed-banner");
const nameGate = document.getElementById("name-gate");
const nameForm = document.getElementById("name-form");
const guestNameInput = document.getElementById("guest-name-input");
const recentNamesBox = document.getElementById("recent-names");
const recentChipsBox = document.getElementById("recent-chips");
const guestApp = document.getElementById("guest-app");

const tabSearch = document.getElementById("gtab-search");
const tabQueue = document.getElementById("gtab-queue");
const panelSearch = document.getElementById("gpanel-search");
const panelQueue = document.getElementById("gpanel-queue");
const searchForm = document.getElementById("g-search-form");
const searchInput = document.getElementById("g-search-input");
const searchMode = document.getElementById("g-search-mode");
const statusEl = document.getElementById("g-status");
const resultsEl = document.getElementById("g-results");
const queueCountEl = document.getElementById("g-queue-count");
const queueEmptyEl = document.getElementById("g-queue-empty");
const queueListEl = document.getElementById("g-queue-list");
const toastEl = document.getElementById("g-toast");
let guestName = (localStorage.getItem("karaoke_guest_name") || "").trim();
let guestRequestsEnabled = true;
let lastState = null;
let lastSearchResults = [];
let toastTimer = null;

function popButton(btn) {
  if (!btn) return;
  btn.classList.remove("is-popped");
  void btn.offsetWidth;
  btn.classList.add("is-popped");
}

function getQueuedVideoIds() {
  const ids = new Set();
  if (lastState?.current_song?.video_id) {
    ids.add(lastState.current_song.video_id);
  }
  (lastState?.queue || []).forEach((q) => ids.add(q.video_id));
  return ids;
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

function showToast(msg) {
  toastEl.textContent = msg;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toastEl.hidden = true;
  }, 2800);
}

function updateGateVisibility() {
  if (!guestRequestsEnabled) {
    guestClosedBanner.hidden = false;
    nameGate.hidden = true;
    guestApp.hidden = true;
    btnChangeName.hidden = true;
    return;
  }

  guestClosedBanner.hidden = true;
  if (!guestName) {
    nameGate.hidden = false;
    guestApp.hidden = true;
    btnChangeName.hidden = true;
  } else {
    nameGate.hidden = true;
    guestApp.hidden = false;
    btnChangeName.hidden = false;
    displayGuestName.textContent = guestName;
  }
}

nameForm.addEventListener("submit", (e) => {
  e.preventDefault();
  const val = guestNameInput.value.trim();
  if (!val) return;
  guestName = val;
  localStorage.setItem("karaoke_guest_name", guestName);
  document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();
  if (lastState) renderState(lastState);
});

btnChangeName.addEventListener("click", () => {
  guestNameInput.value = guestName;
  guestName = "";
  localStorage.removeItem("karaoke_guest_name");
  document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();
  guestNameInput.focus();
});

function switchTab(target) {
  const isSearch = target === "search";
  tabSearch.classList.toggle("active", isSearch);
  tabSearch.setAttribute("aria-selected", String(isSearch));
  panelSearch.hidden = !isSearch;

  tabQueue.classList.toggle("active", !isSearch);
  tabQueue.setAttribute("aria-selected", String(!isSearch));
  panelQueue.hidden = isSearch;
  localStorage.setItem("karaoke_guest_tab", target);
}

tabSearch.addEventListener("click", () => switchTab("search"));
tabQueue.addEventListener("click", () => switchTab("queue"));

const savedTab = localStorage.getItem("karaoke_guest_tab");
if (savedTab === "queue" || savedTab === "search") {
  switchTab(savedTab);
}

async function requestSong(song, btnEl) {
  if (!guestRequestsEnabled) {
    showToast("ระบบปิดรับขอเพลงชั่วคราว");
    return;
  }
  if (!guestName) {
    document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();
    showToast("กรุณาระบุชื่อของคุณก่อนเลือกเพลง");
    return;
  }
  if (!confirmAgain(lastState, song)) return;

  if (btnEl) {
    btnEl.textContent = "✓ เพิ่มแล้ว!";
    btnEl.className = "btn-added is-popped";
  }

  const resp = await fetch("/api/queue/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      ...song,
      requested_by: guestName,
      play_now: false,
      is_guest: true,
    }),
  });

  if (resp.status === 403) {
    showToast("Host ปิดรับการขอเพลงจาก Guest ชั่วคราว");
    return;
  }
  if (resp.ok) {
    const st = await resp.json();
    renderState(st);
    const q = st.queue || [];
    const pos = q.length;
    showToast(`เพิ่ม "${song.title}" เข้าคิวลำดับที่ #${pos} แล้ว`);
  } else {
    showToast("ไม่สามารถเพิ่มเพลงได้ กรุณาลองใหม่");
  }
}

// video_id -> lyric status for search results ("lrc" | "none" | ... ; null while checking).
const searchLyrics = {};

async function checkSearchLyrics(results) {
  const songs = results
    .filter((s) => !s.is_karaoke && !(s.video_id in searchLyrics))
    .map(({ video_id, title, channel, duration }) => ({ video_id, title, channel, duration }));
  if (songs.length === 0) return;
  songs.forEach((s) => (searchLyrics[s.video_id] = null));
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
  if (lastSearchResults) renderResults(lastSearchResults, false);
}

function renderResults(results, recheck = true) {
  lastSearchResults = results;
  const queuedIds = getQueuedVideoIds();
  resultsEl.innerHTML = "";
  if (results.length === 0) {
    statusEl.textContent = "ไม่พบเพลงที่ค้นหา ลองพิมพ์คำค้นอื่น";
    return;
  }
  const here = results.filter((s) => s.on_machine).length;
  statusEl.textContent = here
    ? `พบ ${results.length} รายการ • มีในเครื่องแล้ว ${here} เพลง`
    : `พบ ${results.length} รายการ`;

  results.forEach((song) => {
    const inQueue = queuedIds.has(song.video_id);
    const li = document.createElement("li");
    li.className = inQueue ? "g-item in-queue" : "g-item";

    const img = document.createElement("img");
    img.className = "g-thumb";
    img.src = song.thumbnail || "";
    img.alt = "";
    img.loading = "lazy";

    const info = document.createElement("div");
    info.className = "g-info";

    const title = document.createElement("div");
    title.className = "g-title";
    title.textContent = song.title;

    const meta = document.createElement("div");
    meta.className = "g-meta";
    const badge = document.createElement("span");
    badge.className = song.is_karaoke ? "badge" : "badge sub";
    badge.textContent = song.is_karaoke ? "KARAOKE" : "MV + SUB";
    const dur = document.createElement("span");
    dur.textContent = song.duration_text;
    meta.append(badge);
    if (song.on_machine) {
      const here = document.createElement("span");
      here.className = "badge on-machine";
      here.textContent = "มีในเครื่องแล้ว";
      meta.append(here);
    }
    if (!song.is_karaoke) {
      const kind = (lastState?.subtitle_status || {})[song.video_id] || searchLyrics[song.video_id];
      const lb = document.createElement("span");
      lb.className = !kind ? "badge pending" : kind === "none" ? "badge nosub" : "badge";
      lb.textContent = !kind ? "เช็กเนื้อเพลง…" : kind === "none" ? "ไม่พบเนื้อเพลง" : "มีเนื้อเพลง";
      meta.append(lb);
    }
    meta.append(dur);
    info.append(title, meta);

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = inQueue ? "btn-added" : "btn-primary";
    btn.textContent = inQueue ? "✓ อยู่ในคิวแล้ว" : "+ ขอเพลง";
    btn.addEventListener("click", () => requestSong(song, btn));

    li.append(img, info, btn);
    resultsEl.appendChild(li);
  });
  if (recheck) checkSearchLyrics(results);
}

function renderState(st) {
  lastState = st;
  guestRequestsEnabled = st.guest_requests_enabled !== false;
  document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();

  renderFeedback(st);
  const cur = st.current_song;
  nowTitle.textContent = cur
    ? `${cur.title} (โดย ${cur.requested_by || "Host"})`
    : "ยังไม่มีเพลง";

  const queue = st.queue || [];
  queueCountEl.textContent = String(queue.length);
  queueEmptyEl.hidden = queue.length > 0;
  queueListEl.innerHTML = "";

  // Populate quick-pick name chips from active queue/current song
  const namesSet = new Set();
  if (cur?.requested_by && cur.requested_by !== "Host") namesSet.add(cur.requested_by);
  queue.forEach((item) => {
    if (item.requested_by && item.requested_by !== "Host") namesSet.add(item.requested_by);
  });
  recentChipsBox.innerHTML = "";
  if (namesSet.size > 0) {
    recentNamesBox.hidden = false;
    namesSet.forEach((n) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "recent-chip";
      chip.textContent = n;
      chip.addEventListener("click", () => {
        guestName = n;
        localStorage.setItem("karaoke_guest_name", guestName);
        document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();
        if (lastState) renderState(lastState);
      });
      recentChipsBox.appendChild(chip);
    });
  } else {
    recentNamesBox.hidden = true;
  }

  queue.forEach((item, idx) => {
    const pos = idx + 1;
    const isMine = Boolean(guestName && item.requested_by === guestName);

    const li = document.createElement("li");
    li.className = isMine ? "g-item my-song" : "g-item";
    li.dataset.queueId = item.queue_id;

    if (isMine) {
      const handle = document.createElement("span");
      handle.className = "drag-handle";
      handle.textContent = "⠿";
      handle.title = "ลากเพื่อย้ายลำดับคิว";
      handle.setAttribute("aria-label", "ลากเพื่อย้ายลำดับคิว");
      li.appendChild(handle);
    }

    const numEl = document.createElement("span");
    numEl.className = "q-num";
    numEl.textContent = String(pos);

    const img = document.createElement("img");
    img.className = "g-thumb";
    img.src = item.thumbnail || "";
    img.alt = "";
    img.loading = "lazy";

    const info = document.createElement("div");
    info.className = "g-info";

    const title = document.createElement("div");
    title.className = "g-title";
    title.textContent = item.title;

    const meta = document.createElement("div");
    meta.className = "g-meta";
    const req = document.createElement("span");
    req.className = isMine ? "badge sub" : "badge";
    req.textContent = isMine ? `โดย ${item.requested_by} (ของคุณ)` : `โดย ${item.requested_by || "Host"}`;
    const dur = document.createElement("span");
    dur.textContent = item.duration_text;
    meta.append(req);
    // Karaoke-version videos carry their own lyrics; for the rest, say if there are subs.
    const subKind = item.is_karaoke ? null : (st.subtitle_status || {})[item.video_id];
    if (subKind) {
      const sb = document.createElement("span");
      sb.className = subKind === "none" ? "badge nosub" : "badge";
      sb.textContent = subKind === "none" ? "ไม่มีซับ" : subKind === "auto" ? "ซับอัตโนมัติ" : "มีซับ";
      meta.append(sb);
    }
    meta.append(dur);
    info.append(title, meta);

    li.append(numEl, img, info);

    if (isMine && guestRequestsEnabled) {
      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "g-del-btn";
      delBtn.textContent = "✕";
      delBtn.title = "ลบออกจากคิว";
      delBtn.setAttribute("aria-label", `ลบ ${item.title} ออกจากคิว`);
      delBtn.addEventListener("click", async () => {
        const resp = await fetch(
          `/api/queue/${encodeURIComponent(item.queue_id)}?is_guest=true&requested_by=${encodeURIComponent(guestName)}`,
          { method: "DELETE" }
        );
        if (resp.ok) {
          renderState(await resp.json());
          showToast(`ลบ "${item.title}" ออกจากคิวแล้ว`);
        } else {
          showToast("ไม่สามารถลบเพลงได้");
        }
      });
      li.appendChild(delBtn);
    }

    queueListEl.appendChild(li);
  });

  if (lastSearchResults.length > 0) {
    renderResults(lastSearchResults);
  }
}

async function runSearch(q) {
  statusEl.textContent = "กำลังค้นหา...";
  resultsEl.innerHTML = "";
  try {
    const mode = encodeURIComponent(searchMode?.value || "auto");
    const resp = await fetch(`/api/search?q=${encodeURIComponent(q)}&mode=${mode}`);
    if (!resp.ok) {
      const err = await resp.json().catch(() => ({}));
      throw new Error(typeof err.detail === "string" ? err.detail : "");
    }
    const data = await resp.json();
    const items = data.results || [];
    localStorage.setItem("karaoke_guest_last_query", q);
    localStorage.setItem("karaoke_guest_last_results", JSON.stringify(items));
    renderResults(items);
  } catch (e) {
    statusEl.textContent = e?.message || "ค้นหาไม่สำเร็จ กรุณาลองใหม่";
  }
}

searchForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (!guestName || !guestRequestsEnabled) return;
  const q = searchInput.value.trim();
  if (q) runSearch(q);
});

// Restore last search results if browser was closed/reloaded
try {
  const savedQuery = localStorage.getItem("karaoke_guest_last_query");
  const savedResults = JSON.parse(localStorage.getItem("karaoke_guest_last_results") || "[]");
  if (savedQuery && Array.isArray(savedResults) && savedResults.length > 0) {
    searchInput.value = savedQuery;
    renderResults(savedResults);
  }
} catch {
  // ignore corrupted storage
}

async function fetchInitialState() {
  try {
    const resp = await fetch("/api/state");
    if (resp.ok) renderState(await resp.json());
  } catch {
    // ignore
  }
}

let ws = null;
function connectWs() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  ws = new WebSocket(`${proto}//${location.host}/ws`);
  ws.onopen = () => connDot.classList.add("connected");
  ws.onmessage = (ev) => {
    const data = JSON.parse(ev.data);
    if (data.type === "state") renderState(data);
    else if (data.type === "rating" && lastState?.guest_feedback?.queue_id === data.queue_id) {
      lastState.guest_feedback.votes = data.votes;
      renderFeedback(lastState);
    }
  };
  ws.onclose = () => {
    connDot.classList.remove("connected");
    ws = null;
    setTimeout(connectWs, 1500);
  };
}

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    fetchInitialState();
    connectWs();
  }
});
window.addEventListener("online", () => {
  fetchInitialState();
  connectWs();
});

document.addEventListener("click", (e) => {
  const btn = e.target.closest("button");
  if (btn && !btn.disabled) {
    popButton(btn);
  }
});

updateGateVisibility();
fetchInitialState();
connectWs();

enableQueueDragSort(queueListEl, {
  onReorder: async (queueId, newIndex) => {
    const resp = await fetch(`/api/queue/${encodeURIComponent(queueId)}/reorder`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        new_index: newIndex,
        is_guest: true,
        requested_by: guestName,
      }),
    });
    if (resp.ok) {
      renderState(await resp.json());
      showToast(`ย้ายไปคิวที่ #${newIndex + 1} แล้ว`);
    } else {
      if (lastState) renderState(lastState);
      showToast("ไม่สามารถย้ายลำดับคิวได้");
    }
  },
});


// ----- Reactions and stars for the song on stage ----------------------------------

const feedbackBar = document.getElementById("feedback-bar");
const reactRow = document.getElementById("react-row");
const rateLabel = document.getElementById("rate-label");
const rateStars = document.getElementById("rate-stars");

// One vote per device per song (changeable): a random id kept in this browser.
const deviceId = (() => {
  let id = localStorage.getItem("karaoke_device_id") || "";
  if (!/^[A-Za-z0-9_-]{8,64}$/.test(id)) {
    const bytes = new Uint8Array(12);
    crypto.getRandomValues(bytes);
    id = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    localStorage.setItem("karaoke_device_id", id);
  }
  return id;
})();
const myVotes = {}; // queue_id -> stars given from this device

function isMySong(cur) {
  const singer = (cur?.requested_by || "").trim().toLowerCase();
  return Boolean(guestName && singer && singer !== "host" && singer === guestName.trim().toLowerCase());
}

function renderFeedback(st) {
  const fb = st.guest_feedback || {};
  const cur = st.current_song;
  feedbackBar.hidden = !(fb.enabled && cur && fb.queue_id);
  if (feedbackBar.hidden) return;

  const emojis = fb.reactions || [];
  if (reactRow.dataset.set !== emojis.join("")) {
    reactRow.dataset.set = emojis.join("");
    reactRow.innerHTML = "";
    emojis.forEach((emoji) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "react-btn";
      b.textContent = emoji;
      b.setAttribute("aria-label", `ส่ง ${emoji} ขึ้นจอ`);
      b.addEventListener("click", () => sendReaction(emoji));
      reactRow.appendChild(b);
    });
  }

  const mine = myVotes[fb.queue_id];
  const votes = fb.votes ? ` • ${fb.votes} โหวต` : "";
  if (st.listen_mode) {
    rateLabel.textContent = "โหมดฟังเพลง: ไม่มีการให้คะแนน";
    rateStars.hidden = true;
  } else if (isMySong(cur)) {
    rateLabel.textContent = `เพลงของคุณ — รอฟังคะแนนจากเพื่อนตอนจบเพลง${votes}`;
    rateStars.hidden = true;
  } else if (!fb.rating_open) {
    rateLabel.textContent = `ให้ดาวได้ช่วง ${Math.round((fb.open_last_s || 60) / 60)} นาทีสุดท้ายของเพลง`;
    rateStars.hidden = true;
  } else {
    rateLabel.textContent = mine ? `คุณให้ ${mine} ดาว (กดเปลี่ยนได้)${votes}` : `ให้คะแนนเพลงนี้${votes}`;
    rateStars.hidden = false;
    // Made once and only re-coloured: rebuilding them on every room update would swap
    // a button out from under a finger that is pressing it.
    if (rateStars.childElementCount !== 5) {
      rateStars.innerHTML = "";
      for (let n = 1; n <= 5; n++) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "star-btn";
        b.textContent = "★";
        b.setAttribute("aria-label", `${n} ดาว`);
        b.addEventListener("click", () => {
          const qid = lastState?.guest_feedback?.queue_id;
          if (qid) sendVote(qid, n);
        });
        rateStars.appendChild(b);
      }
    }
    Array.from(rateStars.children).forEach((b, i) => {
      b.classList.toggle("on", Boolean(mine && i < mine));
      b.setAttribute("aria-pressed", String(Boolean(mine && i + 1 === mine)));
    });
  }
}

async function sendReaction(emoji) {
  try {
    const resp = await fetch("/api/react", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ emoji, name: guestName }),
    });
    if (resp.status === 429) showToast("ช้าลงหน่อยนะ 😄");
  } catch {
    // offline: nothing to show
  }
}

async function sendVote(queueId, stars) {
  try {
    const resp = await fetch("/api/vote", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ queue_id: queueId, device: deviceId, stars, name: guestName }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showToast(data.detail || "ให้คะแนนไม่สำเร็จ");
      return;
    }
    myVotes[queueId] = stars;
    if (lastState?.guest_feedback?.queue_id === queueId) {
      lastState.guest_feedback.votes = data.votes;
      renderFeedback(lastState);
    }
    showToast(`ให้ ${stars} ดาวแล้ว ⭐`);
  } catch {
    showToast("ให้คะแนนไม่สำเร็จ กรุณาลองใหม่");
  }
}
