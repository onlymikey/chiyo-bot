import { DiscordSDK } from "/static/vendor/discord-sdk.js";

// Inline SVG icon library (crisp, themeable, zero emoji clutter)
const ICONS = {
  play: `<svg viewBox="0 0 24 24" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"></polygon></svg>`,
  pause: `<svg viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4.5" height="16" rx="1"></rect><rect x="13.5" y="4" width="4.5" height="16" rx="1"></rect></svg>`,
  volHigh: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path><path d="M19.07 4.93a10 10 0 0 1 0 14.14"></path></svg>`,
  volLow: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><path d="M15.54 8.46a5 5 0 0 1 0 7.07"></path></svg>`,
  volMute: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"></polygon><line x1="23" y1="9" x2="17" y2="15"></line><line x1="17" y1="9" x2="23" y2="15"></line></svg>`,
  lock: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="10" rx="2"></rect><path d="M8 11V7a4 4 0 0 1 8 0v4"></path></svg>`,
  unlock: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="11" width="16" height="10" rx="2"></rect><path d="M8 11V7a4 4 0 0 1 7.75-1.5"></path></svg>`,
  expand: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="15 3 21 3 21 9"></polyline><polyline points="9 21 3 21 3 15"></polyline><line x1="21" y1="3" x2="14" y2="10"></line><line x1="3" y1="21" x2="10" y2="14"></line></svg>`,
  compress: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 14 10 14 10 20"></polyline><polyline points="20 10 14 10 14 4"></polyline><line x1="14" y1="10" x2="21" y2="3"></line><line x1="3" y1="21" x2="10" y2="14"></line></svg>`,
};

const POSTER_FALLBACK =
  "data:image/svg+xml;charset=utf-8," +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 300"><rect width="200" height="300" fill="#151c2b"/><rect x="58" y="106" width="84" height="68" rx="10" fill="none" stroke="#475569" stroke-width="4"/><polygon points="92,124 122,140 92,156" fill="#64748b"/></svg>`
  );

const EP_FALLBACK =
  "data:image/svg+xml;charset=utf-8," +
  encodeURIComponent(
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180"><rect width="320" height="180" fill="#151c2b"/><polygon points="140,64 196,90 140,116" fill="#475569"/></svg>`
  );

// DOM references
const appShell = document.getElementById("app");
const stageBackdrop = document.getElementById("stage-backdrop");
const stage = document.getElementById("stage");
const video = document.getElementById("video");
const centerPulse = document.getElementById("center-pulse");
const bufferingPill = document.getElementById("buffering-pill");
const emptyOverlay = document.getElementById("empty-overlay");
const emptyCatalogBtn = document.getElementById("empty-catalog-btn");
const connState = document.getElementById("conn-state");
const toastEl = document.getElementById("toast");

const hudTop = document.getElementById("hud-top");
const hudBottom = document.getElementById("hud-bottom");
const mediaTitle = document.getElementById("media-title");
const statusLine = document.getElementById("status-line");
const catalogBtn = document.getElementById("catalog-btn");
const hostPill = document.getElementById("host-pill");
const viewersCount = document.getElementById("viewers-count");
const lockBtn = document.getElementById("lock-btn");

const seekWrap = document.getElementById("seek-wrap");
const seekBuffered = document.getElementById("seek-buffered");
const seekPlayed = document.getElementById("seek-played");
const seekTooltip = document.getElementById("seek-tooltip");
const seekBar = document.getElementById("seek-bar");

const playBtn = document.getElementById("play-btn");
const back10Btn = document.getElementById("back10-btn");
const fwd10Btn = document.getElementById("fwd10-btn");
const nextEpBtn = document.getElementById("next-ep-btn");
const muteBtn = document.getElementById("mute-btn");
const volumeBar = document.getElementById("volume-bar");
const timeCurrent = document.getElementById("time-current");
const timeTotal = document.getElementById("time-total");

const settingsBtn = document.getElementById("settings-btn");
const qualityBadge = document.getElementById("quality-badge");
const settingsPopover = document.getElementById("settings-popover");
const qualityList = document.getElementById("quality-list");
const audioList = document.getElementById("audio-list");
const subList = document.getElementById("sub-list");
const audioLockTag = document.getElementById("audio-lock-tag");
const subLockTag = document.getElementById("sub-lock-tag");
const fsBtn = document.getElementById("fs-btn");

const touchCenterControls = document.getElementById("touch-center-controls");
const touchBack10Btn = document.getElementById("touch-back10-btn");
const touchPlayBtn = document.getElementById("touch-play-btn");
const touchFwd10Btn = document.getElementById("touch-fwd10-btn");

const skipMarkerBtn = document.getElementById("skip-marker-btn");
const skipMarkerLabel = document.getElementById("skip-marker-label");

const upNextCard = document.getElementById("up-next-card");
const upNextThumb = document.getElementById("up-next-thumb");
const upNextLabel = document.getElementById("up-next-label");
const upNextTitle = document.getElementById("up-next-title");
const upNextPlayBtn = document.getElementById("up-next-play-btn");
const upNextDismissBtn = document.getElementById("up-next-dismiss-btn");

const catalogModal = document.getElementById("catalog-modal");
const catalogBackdrop = document.getElementById("catalog-backdrop");
const catalogCloseBtn = document.getElementById("catalog-close-btn");
const catalogSearchView = document.getElementById("catalog-search-view");
const catalogSearchInput = document.getElementById("catalog-search");
const catalogStatus = document.getElementById("catalog-status");
const catalogResults = document.getElementById("catalog-results");
const episodesView = document.getElementById("episodes-view");
const episodesBackBtn = document.getElementById("episodes-back-btn");
const episodesShowTitle = document.getElementById("episodes-show-title");
const seasonTabs = document.getElementById("season-tabs");
const episodesStatus = document.getElementById("episodes-status");
const episodesList = document.getElementById("episodes-list");

const params = new URLSearchParams(window.location.search);
const isDiscordActivity =
  params.has("frame_id") || window.location.hostname.includes("discordsays.com");
const isTouchDevice =
  window.matchMedia("(pointer: coarse)").matches || navigator.maxTouchPoints > 0;

const QUALITY_STORAGE_KEY = "chiyo_wp_quality";
const DEFAULT_QUALITY_PRESETS = [
  { key: "auto", label: "Auto (máx. 1080p)" },
  { key: "1080p", label: "1080p (6 Mbps)" },
  { key: "720p", label: "720p (3.5 Mbps)" },
  { key: "480p", label: "480p (1.5 Mbps)" },
  { key: "360p", label: "360p (720 kbps)" },
];

let hls = null;
let ws = null;
let currentState = null;
let currentSessionId = null;
let loadedQuality = null;
let streamReqId = 0;
let serverClockOffsetSec = 0;
let isSeeking = false;
let isBuffering = false;
let isZenMode = false;
let hudIdleTimer = null;
let pulseTimer = null;
let lastVideoTapAt = 0;
let singleTapTimer = null;
let lastHardSeekAt = 0;
let lastEndedKey = null;
let dismissedUpNextKey = null;
let renderedUpNextKey = null;
let activeMarkerAction = null;
let stallTimestamps = [];
let lastQualityHintAt = 0;
let searchTimer = null;
let toastTimer = null;
let selectedQuality = "auto";
let activeShowEpisodes = [];
let activeSeasonFilter = null;

try {
  selectedQuality = localStorage.getItem(QUALITY_STORAGE_KEY) || "auto";
} catch (_err) {
  selectedQuality = "auto";
}

let appConfig = {
  client_id: "",
  plex_proxy_prefix: "/.proxy/plex",
  plex_public_url: "",
  quality_presets: DEFAULT_QUALITY_PRESETS,
};
let identity = {
  user_id: `guest-${Math.random().toString(36).slice(2, 8)}`,
  name: "Invitado",
};
let channelId = params.get("channel_id") || "demo";

// Initial icon render
playBtn.innerHTML = ICONS.play;
touchPlayBtn.innerHTML = ICONS.play;
muteBtn.innerHTML = ICONS.volHigh;
lockBtn.innerHTML = ICONS.lock;
fsBtn.innerHTML = ICONS.expand;

function apiBase() {
  return isDiscordActivity ? "/.proxy" : "";
}

function thumbUrl(plexPath, w = 300, h = 450) {
  if (!plexPath || !String(plexPath).startsWith("/library/")) return "";
  return `${apiBase()}/api/plex/thumb?path=${encodeURIComponent(plexPath)}&w=${w}&h=${h}`;
}

function showToast(msg, durationMs = 3200) {
  toastEl.textContent = msg;
  toastEl.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), durationMs);
}

function flashCenterPulse(iconSvg) {
  centerPulse.innerHTML = iconSvg;
  centerPulse.classList.remove("show");
  void centerPulse.offsetWidth;
  centerPulse.classList.add("show");
  clearTimeout(pulseTimer);
  pulseTimer = setTimeout(() => centerPulse.classList.remove("show"), 560);
}

function fmtTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function qualityShortLabel(key) {
  const k = (key || "auto").toLowerCase();
  return k === "auto" ? "AUTO" : k.toUpperCase();
}

function canControl() {
  if (!currentState) return false;
  if (!currentState.locked || !currentState.host_user_id) return true;
  return String(currentState.host_user_id) === String(identity.user_id);
}

function sendAction(payload) {
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showToast("Sin conexión con la sala.");
    return;
  }
  ws.send(JSON.stringify(payload));
}

function updateVolumeIcon() {
  if (video.muted || video.volume === 0) {
    muteBtn.innerHTML = ICONS.volMute;
  } else if (video.volume < 0.5) {
    muteBtn.innerHTML = ICONS.volLow;
  } else {
    muteBtn.innerHTML = ICONS.volHigh;
  }
}

function updateScrubberVisuals(posSec) {
  const dur = Number((currentState && currentState.media && currentState.media.duration_sec) || video.duration || 0);
  const pos = Math.max(0, Number(posSec || 0));
  const pct = dur > 0 ? Math.min(100, (pos / dur) * 100) : 0;
  seekPlayed.style.width = `${pct}%`;
  timeCurrent.textContent = fmtTime(pos);
  if (!isSeeking) {
    seekBar.value = String(pos);
  }
}

function updateBufferedBar() {
  const dur = Number((currentState && currentState.media && currentState.media.duration_sec) || video.duration || 0);
  if (dur <= 0 || !video.buffered || video.buffered.length === 0) {
    seekBuffered.style.width = "0%";
    return;
  }
  const ct = video.currentTime || 0;
  let end = 0;
  for (let i = 0; i < video.buffered.length; i += 1) {
    if (video.buffered.start(i) <= ct + 0.5 && video.buffered.end(i) > end) {
      end = video.buffered.end(i);
    }
  }
  if (end === 0) {
    end = video.buffered.end(video.buffered.length - 1);
  }
  seekBuffered.style.width = `${Math.min(100, (end / dur) * 100)}%`;
}

function updateBackdrop(_media) {
  // Barras laterales/superiores siempre en negro puro durante reproducción.
  stageBackdrop.style.backgroundImage = "";
  stageBackdrop.classList.remove("visible");
}

function buildFullStreamUrl(streamPath, state) {
  if (!streamPath) return "";
  if (isDiscordActivity) {
    const prefix = (state && state.plex_proxy_prefix) || appConfig.plex_proxy_prefix;
    return `${prefix}${streamPath}`;
  }
  const base = ((state && state.plex_public_url) || appConfig.plex_public_url || "").replace(/\/$/, "");
  return `${base}${streamPath}`;
}

function setBuffering(active) {
  isBuffering = active;
  if (active) {
    video.playbackRate = 1.0;
  }
  bufferingPill.classList.toggle("hidden", !active);
}

function recordStall() {
  const now = Date.now();
  stallTimestamps = stallTimestamps.filter((ts) => now - ts < 30000);
  stallTimestamps.push(now);
  if (
    stallTimestamps.length >= 3 &&
    ["auto", "1080p", "720p"].includes(selectedQuality) &&
    now - lastQualityHintAt > 30000
  ) {
    lastQualityHintAt = now;
    showToast("Tu conexión está lenta. Baja la calidad en Ajustes (480p o 360p, solo para ti).", 5000);
  }
}

// ----------------------------------------------------------------------
// Settings popover (Calidad local, Audio, Subtítulos)
// ----------------------------------------------------------------------

function toggleSettingsPopover(force) {
  const open = typeof force === "boolean" ? force : settingsPopover.classList.contains("hidden");
  settingsPopover.classList.toggle("hidden", !open);
  settingsBtn.setAttribute("aria-expanded", String(open));
  if (open) {
    renderSettingsPopover();
    clearHudIdle();
  } else {
    scheduleHudIdle();
  }
}

function renderPopoverOption(label, active, disabled, onClick) {
  const btn = document.createElement("button");
  btn.className = `popover-item${active ? " active" : ""}`;
  btn.disabled = Boolean(disabled);
  const text = document.createElement("span");
  text.textContent = label;
  const check = document.createElement("span");
  check.className = "popover-check";
  check.textContent = active ? "✓" : "";
  btn.appendChild(text);
  btn.appendChild(check);
  btn.addEventListener("click", onClick);
  return btn;
}

function renderSettingsPopover() {
  const presets = Array.isArray(appConfig.quality_presets) && appConfig.quality_presets.length > 0
    ? appConfig.quality_presets
    : DEFAULT_QUALITY_PRESETS;
  if (!presets.some((p) => p.key === selectedQuality)) {
    selectedQuality = "auto";
  }
  qualityBadge.textContent = qualityShortLabel(selectedQuality);

  qualityList.innerHTML = "";
  for (const preset of presets) {
    qualityList.appendChild(
      renderPopoverOption(preset.label, preset.key === selectedQuality, false, () => {
        selectedQuality = preset.key;
        try {
          localStorage.setItem(QUALITY_STORAGE_KEY, selectedQuality);
        } catch (_err) {
          // ignore
        }
        qualityBadge.textContent = qualityShortLabel(selectedQuality);
        showToast(`Calidad local: ${preset.label}`);
        toggleSettingsPopover(false);
        if (currentState && currentState.media) {
          loadedQuality = selectedQuality;
          loadViewerStream(currentState, computeExpectedPosition(currentState));
        }
      })
    );
  }

  const m = currentState && currentState.media;
  const allowed = canControl();
  audioLockTag.textContent = allowed ? "sala" : "solo host";
  subLockTag.textContent = allowed ? "sala" : "solo host";

  audioList.innerHTML = "";
  const audioStreams = (m && m.audio_streams) || [];
  if (audioStreams.length === 0) {
    audioList.appendChild(renderPopoverOption("Sin pistas detectadas", false, true, () => {}));
  } else {
    for (const s of audioStreams) {
      const label = [s.title || s.language || `Pista ${s.id}`];
      if (s.codec && !label[0].toLowerCase().includes(s.codec.toLowerCase())) {
        label.push(`(${s.codec})`);
      }
      audioList.appendChild(
        renderPopoverOption(
          label.join(" "),
          Number(currentState.selected_audio_id) === Number(s.id),
          !allowed,
          () => {
            sendAction({
              type: "set_tracks",
              audio_stream_id: Number(s.id),
              subtitle_stream_id: Number(currentState.selected_subtitle_id || 0),
            });
            toggleSettingsPopover(false);
          }
        )
      );
    }
  }

  subList.innerHTML = "";
  const subStreams = (m && m.subtitle_streams) || [];
  const currentSubId = Number((currentState && currentState.selected_subtitle_id) || 0);
  subList.appendChild(
    renderPopoverOption("Sin subtítulos", currentSubId === 0, !allowed || !m, () => {
      sendAction({
        type: "set_tracks",
        audio_stream_id: currentState.selected_audio_id ? Number(currentState.selected_audio_id) : null,
        subtitle_stream_id: 0,
      });
      toggleSettingsPopover(false);
    })
  );
  for (const s of subStreams) {
    const label = [s.title || s.language || `Sub ${s.id}`];
    if (s.codec && !label[0].toLowerCase().includes(s.codec.toLowerCase())) {
      label.push(`(${s.codec})`);
    }
    subList.appendChild(
      renderPopoverOption(label.join(" "), currentSubId === Number(s.id), !allowed, () => {
        sendAction({
          type: "set_tracks",
          audio_stream_id: currentState.selected_audio_id ? Number(currentState.selected_audio_id) : null,
          subtitle_stream_id: Number(s.id),
        });
        toggleSettingsPopover(false);
      })
    );
  }
}

// ----------------------------------------------------------------------
// HUD auto-hide & Zen / Fullscreen
// ----------------------------------------------------------------------

const HUD_IDLE_MS = isTouchDevice ? 6000 : 3000;

function clearHudIdle() {
  clearTimeout(hudIdleTimer);
  appShell.classList.remove("hud-idle");
}

function scheduleHudIdle() {
  clearTimeout(hudIdleTimer);
  const shouldAutoHide = isZenMode || Boolean(currentState && currentState.media && currentState.playing);
  if (!shouldAutoHide) {
    appShell.classList.remove("hud-idle");
    return;
  }
  hudIdleTimer = setTimeout(() => {
    const modalOpen = !catalogModal.classList.contains("hidden");
    const popoverOpen = !settingsPopover.classList.contains("hidden");
    const hoveringHud = !isTouchDevice && (hudBottom.matches(":hover") || hudTop.matches(":hover"));
    if (modalOpen || popoverOpen || hoveringHud || isSeeking) {
      scheduleHudIdle();
      return;
    }
    if (isZenMode || (currentState && currentState.playing)) {
      appShell.classList.add("hud-idle");
    }
  }, HUD_IDLE_MS);
}

function setZenMode(enabled) {
  isZenMode = Boolean(enabled);
  appShell.classList.toggle("zen-mode", isZenMode);
  fsBtn.innerHTML = isZenMode ? ICONS.compress : ICONS.expand;
  fsBtn.title = isZenMode ? "Salir de modo cine (F / Esc)" : "Modo cine / Pantalla completa (F)";
  if (isZenMode) {
    scheduleHudIdle();
  } else {
    clearHudIdle();
    scheduleHudIdle();
  }
}

function toggleFullscreen() {
  if (isDiscordActivity) {
    setZenMode(!isZenMode);
    return;
  }
  if (!document.fullscreenElement) {
    const p = appShell.requestFullscreen?.();
    if (p && typeof p.catch === "function") {
      p.catch(() => setZenMode(!isZenMode));
    } else {
      setZenMode(!isZenMode);
    }
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
}

if (isTouchDevice) {
  // En móvil NO escuchar touchstart en window: si no, quita hud-idle antes de video.click
  // y el handler de tap lo vuelve a ocultar en 260ms.
  [hudTop, hudBottom, touchCenterControls, settingsPopover].forEach((el) => {
    ["touchstart", "pointerdown"].forEach((evt) => {
      el.addEventListener(
        evt,
        () => {
          clearHudIdle();
          scheduleHudIdle();
        },
        { passive: true }
      );
    });
  });
} else {
  ["mousemove", "keydown"].forEach((evt) => {
    window.addEventListener(
      evt,
      () => {
        clearHudIdle();
        scheduleHudIdle();
      },
      { passive: true }
    );
  });
}

// ----------------------------------------------------------------------
// Up Next floating card & Skip Intro / Outro marker button
// ----------------------------------------------------------------------

function getActiveMarker(posSec, durSec) {
  if (!currentState || !currentState.media) return null;
  const markers = currentState.media.markers || [];
  for (const m of markers) {
    const start = Number(m.start_sec || 0);
    const end = Number(m.end_sec || 0);
    if (end > start && posSec >= start && posSec < end - 1) {
      const isFinalCredits =
        m.type === "credits" && (Boolean(m.final) || (durSec > 0 && end >= durSec - 10));
      return { ...m, start_sec: start, end_sec: end, is_final: isFinalCredits };
    }
  }
  return null;
}

function updateUpNextCard() {
  if (!currentState || !currentState.media || !currentState.next_episode) {
    upNextCard.classList.add("hidden");
    renderedUpNextKey = null;
    return false;
  }
  const nxt = currentState.next_episode;
  const nxtKey = String(nxt.rating_key || "");
  if (dismissedUpNextKey === nxtKey) {
    upNextCard.classList.add("hidden");
    return false;
  }
  const dur = Number(currentState.media.duration_sec || video.duration || 0);
  const pos = Number(video.currentTime || 0);
  const remaining = dur - pos;
  const activeMarker = getActiveMarker(pos, dur);
  const inFinalCredits = Boolean(activeMarker && activeMarker.is_final);
  const show = dur > 0 && ((remaining <= 25 && remaining > 0) || inFinalCredits);
  upNextCard.classList.toggle("hidden", !show);
  if (show) {
    upNextLabel.textContent =
      remaining > 0 ? `Siguiente en ${Math.max(1, Math.ceil(remaining))}s` : "Siguiente capítulo";
    upNextTitle.textContent = nxt.title || "Próximo episodio";
    if (renderedUpNextKey !== nxtKey) {
      renderedUpNextKey = nxtKey;
      const tUrl = thumbUrl(nxt.thumb, 240, 135);
      upNextThumb.src = tUrl || EP_FALLBACK;
      upNextThumb.onerror = () => {
        upNextThumb.onerror = null;
        upNextThumb.src = EP_FALLBACK;
      };
    }
    const allowed = canControl();
    upNextPlayBtn.disabled = !allowed;
    upNextPlayBtn.title = allowed ? "Ir al siguiente capítulo" : "Solo el host puede cambiar el capítulo";
  }
  return show;
}

function updateSkipMarkerButton(upNextVisible = false) {
  if (!currentState || !currentState.media) {
    skipMarkerBtn.classList.add("hidden");
    activeMarkerAction = null;
    return;
  }
  const dur = Number(currentState.media.duration_sec || video.duration || 0);
  const pos = Number(video.currentTime || 0);
  const marker = getActiveMarker(pos, dur);
  if (!marker) {
    skipMarkerBtn.classList.add("hidden");
    activeMarkerAction = null;
    return;
  }

  if (marker.type === "intro") {
    skipMarkerLabel.textContent = "Saltar intro";
    activeMarkerAction = { type: "seek", targetSec: marker.end_sec, toast: "Intro saltado" };
    skipMarkerBtn.classList.remove("hidden");
    return;
  }

  if (marker.type === "credits") {
    if (marker.is_final && upNextVisible) {
      skipMarkerBtn.classList.add("hidden");
      activeMarkerAction = null;
      return;
    }
    if (marker.is_final && currentState.next_episode) {
      skipMarkerLabel.textContent = "Siguiente capítulo";
      activeMarkerAction = { type: "next_episode" };
    } else {
      const isEp = currentState.media.type === "episode";
      skipMarkerLabel.textContent = isEp ? "Saltar outro" : "Saltar créditos";
      activeMarkerAction = {
        type: "seek",
        targetSec: marker.end_sec,
        toast: isEp ? "Outro saltado" : "Créditos saltados",
      };
    }
    skipMarkerBtn.classList.remove("hidden");
    return;
  }

  skipMarkerBtn.classList.add("hidden");
  activeMarkerAction = null;
}

// ----------------------------------------------------------------------
// HLS Stream & Room Sync
// ----------------------------------------------------------------------

async function loadViewerStream(state, startPos) {
  const myReq = ++streamReqId;
  let streamPath = state.stream_path || "";
  try {
    const resp = await fetch(`${apiBase()}/api/rooms/${encodeURIComponent(channelId)}/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        viewer_id: identity.user_id,
        quality: selectedQuality,
      }),
    });
    if (resp.ok) {
      const data = await resp.json();
      if (data && data.stream_path) {
        streamPath = data.stream_path;
      }
    }
  } catch (_err) {
    // fallback al stream_path del estado
  }
  if (myReq !== streamReqId) return;
  const fullUrl = buildFullStreamUrl(streamPath, state);
  const freshPos = computeExpectedPosition(currentState || state);
  loadStream(fullUrl, Math.max(freshPos, startPos || 0));
}

function loadStream(url, startPos) {
  if (!url) return;
  video.playbackRate = 1.0;
  if (hls) {
    hls.destroy();
    hls = null;
  }

  if (window.Hls && window.Hls.isSupported()) {
    hls = new window.Hls({
      enableWorker: true,
      startPosition: Math.max(0, startPos || 0),
      lowLatencyMode: false,
      maxBufferLength: 20,
      maxMaxBufferLength: 45,
      backBufferLength: 15,
      highBufferWatchdogPeriod: 3,
      nudgeMaxRetry: 5,
      fragLoadingMaxRetry: 6,
      fragLoadingRetryDelay: 1000,
      manifestLoadingMaxRetry: 4,
    });
    hls.loadSource(url);
    hls.attachMedia(video);
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
      video.currentTime = Math.max(0, startPos || 0);
      if (currentState && currentState.playing) {
        video.play().catch(() => showToast("Pulsa Play si tu navegador bloqueó el autoplay."));
      }
    });
    hls.on(window.Hls.Events.ERROR, (_event, data) => {
      if (data && data.fatal) {
        if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) {
          showToast("Error de red con Plex (revisa HTTPS o baja la calidad).");
          hls.startLoad();
        } else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) {
          hls.recoverMediaError();
        }
      }
    });
  } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
    video.src = url;
    video.addEventListener(
      "loadedmetadata",
      () => {
        video.currentTime = Math.max(0, startPos || 0);
        if (currentState && currentState.playing) {
          video.play().catch(() => {});
        }
      },
      { once: true }
    );
  } else {
    showToast("Tu navegador no soporta reproducción HLS.");
  }
}

function computeExpectedPosition(state) {
  if (!state || !state.media) return 0;
  let pos = Number(state.position_sec || 0);
  if (state.playing) {
    const serverNowEst = Date.now() / 1000 - serverClockOffsetSec;
    const elapsed = Math.max(0, serverNowEst - Number(state.updated_at || serverNowEst));
    pos += elapsed;
  }
  const duration = Number(state.media.duration_sec || 0);
  if (duration > 0) {
    pos = Math.min(pos, duration);
  }
  return Math.max(0, pos);
}

function applyRoomState(state) {
  currentState = state;
  if (typeof state.server_now === "number") {
    serverClockOffsetSec = Date.now() / 1000 - state.server_now;
  }

  const hasMedia = Boolean(state.media);
  emptyOverlay.classList.toggle("hidden", hasMedia);
  hostPill.textContent = state.host_name ? `Host: ${state.host_name}` : "Host: —";
  viewersCount.textContent = String((state.viewers || []).length);
  lockBtn.innerHTML = state.locked ? ICONS.lock : ICONS.unlock;
  lockBtn.title = state.locked ? "Control bloqueado al host" : "Control abierto a todos";

  if (!hasMedia) {
    mediaTitle.textContent = "Esperando función en La Pingüina...";
    statusLine.textContent = "Pulsa Catálogo o usa /cine ver <título> en Discord.";
    playBtn.disabled = true;
    back10Btn.disabled = true;
    fwd10Btn.disabled = true;
    touchCenterControls.classList.add("hidden");
    nextEpBtn.classList.add("hidden");
    seekBar.disabled = true;
    playBtn.innerHTML = ICONS.play;
    touchPlayBtn.innerHTML = ICONS.play;
    setBuffering(false);
    updateBackdrop(null);
    upNextCard.classList.add("hidden");
    skipMarkerBtn.classList.add("hidden");
    renderedUpNextKey = null;
    activeMarkerAction = null;
    clearHudIdle();
    return;
  }

  const m = state.media;
  if (m.rating_key && m.rating_key !== lastEndedKey) {
    lastEndedKey = null;
  }
  mediaTitle.textContent = m.title || "Reproduciendo";
  const yearTxt = m.year ? ` (${m.year})` : "";
  const lockTxt = state.locked ? " • Control del host" : " • Control libre";
  statusLine.textContent = `${m.type === "episode" ? "Episodio" : "Película"}${yearTxt}${lockTxt}`;
  updateBackdrop(m);

  const duration = Number(m.duration_sec || 0);
  seekBar.max = duration > 0 ? String(duration) : "100";
  timeTotal.textContent = fmtTime(duration);

  const allowed = canControl();
  playBtn.disabled = !allowed;
  back10Btn.disabled = !allowed;
  fwd10Btn.disabled = !allowed;
  touchPlayBtn.disabled = !allowed;
  touchBack10Btn.disabled = !allowed;
  touchFwd10Btn.disabled = !allowed;
  touchCenterControls.classList.remove("hidden");
  seekBar.disabled = !allowed;
  playBtn.innerHTML = state.playing ? ICONS.pause : ICONS.play;
  touchPlayBtn.innerHTML = state.playing ? ICONS.pause : ICONS.play;

  if (state.next_episode) {
    nextEpBtn.classList.remove("hidden");
    nextEpBtn.disabled = !allowed;
    nextEpBtn.title = `Siguiente: ${state.next_episode.title}`;
  } else {
    nextEpBtn.classList.add("hidden");
    upNextCard.classList.add("hidden");
    renderedUpNextKey = null;
  }

  if (!settingsPopover.classList.contains("hidden")) {
    renderSettingsPopover();
  }

  const targetPos = computeExpectedPosition(state);
  if (state.playback_session_id !== currentSessionId || loadedQuality !== selectedQuality) {
    currentSessionId = state.playback_session_id;
    loadedQuality = selectedQuality;
    stallTimestamps = [];
    dismissedUpNextKey = null;
    renderedUpNextKey = null;
    skipMarkerBtn.classList.add("hidden");
    activeMarkerAction = null;
    loadViewerStream(state, targetPos);
    scheduleHudIdle();
    return;
  }

  const upNextVisible = updateUpNextCard();
  updateSkipMarkerButton(upNextVisible);

  // Drift correction (> 3.5s) on room state updates without flushing HLS buffer unnecessarily
  if (!isSeeking && !isBuffering && video.readyState >= 1 && Math.abs(video.currentTime - targetPos) > 3.5) {
    video.playbackRate = 1.0;
    video.currentTime = targetPos;
    lastHardSeekAt = Date.now();
  }
  if (state.playing && video.paused) {
    video.play().catch(() => {});
  } else if (!state.playing && !video.paused) {
    video.playbackRate = 1.0;
    video.pause();
  }
  scheduleHudIdle();
}

function togglePlayPause(withPulse = false) {
  if (!currentState || !currentState.media || !canControl()) return;
  const willPlay = !currentState.playing;
  if (withPulse) {
    flashCenterPulse(willPlay ? ICONS.play : ICONS.pause);
  }
  sendAction({
    type: willPlay ? "play" : "pause",
    position_sec: video.currentTime,
  });
}

function seekBy(deltaSec) {
  if (!currentState || !currentState.media || !canControl()) return;
  const dur = Number(currentState.media.duration_sec || video.duration || 0);
  const nextPos = Math.max(0, dur > 0 ? Math.min(dur, video.currentTime + deltaSec) : video.currentTime + deltaSec);
  video.playbackRate = 1.0;
  lastHardSeekAt = Date.now();
  updateScrubberVisuals(nextPos);
  sendAction({ type: "seek", position_sec: nextPos });
}

// ----------------------------------------------------------------------
// WebSocket & Discord SDK initialization
// ----------------------------------------------------------------------

function connectWebSocket() {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsPath = isDiscordActivity ? `/.proxy/ws/${channelId}` : `/ws/${channelId}`;
  const url = `${proto}//${window.location.host}${wsPath}`;
  connState.textContent = `Conectando a sala ${channelId}...`;

  ws = new WebSocket(url);
  ws.addEventListener("open", () => {
    connState.textContent = `Conectado (${identity.name})`;
    ws.send(JSON.stringify({ type: "join", user_id: identity.user_id, name: identity.name }));
  });
  ws.addEventListener("message", (event) => {
    try {
      const msg = JSON.parse(event.data);
      if (msg.type === "state" && msg.state) {
        applyRoomState(msg.state);
      } else if (msg.type === "toast" && msg.message) {
        showToast(msg.message, 4000);
      } else if (msg.type === "error" && msg.message) {
        showToast(msg.message);
      }
    } catch (_err) {
      // ignore malformed messages
    }
  });
  ws.addEventListener("close", () => {
    connState.textContent = "Desconectado — reintentando...";
    setTimeout(connectWebSocket, 3000);
  });
}

async function init() {
  qualityBadge.textContent = qualityShortLabel(selectedQuality);
  try {
    const resp = await fetch(`${apiBase()}/api/config`);
    if (resp.ok) {
      appConfig = await resp.json();
    }
  } catch (_err) {
    // keep defaults
  }
  renderSettingsPopover();

  if (isDiscordActivity && appConfig.client_id) {
    try {
      const discordSdk = new DiscordSDK(appConfig.client_id);
      await discordSdk.ready();
      if (discordSdk.channelId) {
        channelId = discordSdk.channelId;
      }
      // Permitir rotar libremente en Discord móvil (1 = UNLOCKED)
      try {
        await discordSdk.commands.setOrientationLockState?.({ lock_state: 1 });
      } catch (_orientErr) {
        // Ignorar en escritorio o clientes sin soporte
      }
      try {
        const { code } = await discordSdk.commands.authorize({
          client_id: appConfig.client_id,
          response_type: "code",
          state: "",
          prompt: "none",
          scope: ["identify"],
        });
        const tokResp = await fetch("/.proxy/api/discord/token", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code }),
        });
        if (tokResp.ok) {
          const { access_token } = await tokResp.json();
          const auth = await discordSdk.commands.authenticate({ access_token });
          if (auth && auth.user) {
            identity = {
              user_id: String(auth.user.id),
              name: auth.user.global_name || auth.user.username || "Miembro",
            };
          }
        }
      } catch (_oauthErr) {
        showToast("Modo invitado (OAuth pendiente en .env).");
      }
    } catch (_sdkErr) {
      showToast("No se pudo inicializar el SDK de Discord.");
    }
  }

  connectWebSocket();
}

// ----------------------------------------------------------------------
// Visual Catalog Modal (posters + season tabs + episode thumbs)
// ----------------------------------------------------------------------

function openCatalogModal() {
  toggleSettingsPopover(false);
  catalogModal.classList.remove("hidden");
  catalogSearchView.classList.remove("hidden");
  episodesView.classList.add("hidden");
  clearHudIdle();
  if (currentState && currentState.media && !canControl()) {
    catalogStatus.textContent = "El control está bloqueado por el host actual.";
  } else if (!catalogSearchInput.value.trim()) {
    catalogStatus.textContent = "Escribe al menos 2 letras para buscar en Plex.";
  }
  setTimeout(() => catalogSearchInput.focus(), 40);
}

function closeCatalogModal() {
  catalogModal.classList.add("hidden");
  scheduleHudIdle();
}

async function loadCatalogItem(ratingKey) {
  try {
    const resp = await fetch(`${apiBase()}/api/rooms/${encodeURIComponent(channelId)}/load`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        rating_key: String(ratingKey),
        user_id: identity.user_id,
        user_name: identity.name,
        auto_play: true,
      }),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      showToast(data.detail || "No se pudo cargar el título.");
      return;
    }
    closeCatalogModal();
  } catch (_err) {
    showToast("Error de red cargando el título.");
  }
}

function renderEpisodeCards() {
  episodesList.innerHTML = "";
  const filtered = activeShowEpisodes.filter((ep) => {
    const sNum = ep.season_num !== null && ep.season_num !== undefined ? ep.season_num : -1;
    return activeSeasonFilter === null || sNum === activeSeasonFilter;
  });
  episodesStatus.textContent = `${filtered.length} capítulo(s)`;

  for (const ep of filtered) {
    const btn = document.createElement("button");
    btn.className = "episode-card";

    const img = document.createElement("img");
    img.className = "episode-thumb";
    img.loading = "lazy";
    img.alt = ep.raw_title || ep.title || "";
    const tUrl = thumbUrl(ep.thumb, 280, 158);
    img.src = tUrl || EP_FALLBACK;
    img.onerror = () => {
      img.onerror = null;
      img.src = EP_FALLBACK;
    };

    const info = document.createElement("div");
    info.className = "episode-info";
    const title = document.createElement("div");
    title.className = "episode-title";
    const code =
      ep.episode_num !== null && ep.episode_num !== undefined
        ? `E${String(ep.episode_num).padStart(2, "0")} — `
        : "";
    title.textContent = `${code}${ep.raw_title || ep.title}`;
    const sub = document.createElement("div");
    sub.className = "episode-sub";
    const subParts = [];
    if (ep.season_num !== null && ep.season_num !== undefined) {
      subParts.push(ep.season_num === 0 ? "Especial" : `Temp ${ep.season_num}`);
    }
    if (ep.duration_sec) subParts.push(fmtTime(ep.duration_sec));
    sub.textContent = subParts.join(" • ") || "Episodio";
    info.appendChild(title);
    info.appendChild(sub);

    const tag = document.createElement("span");
    tag.className = "episode-play-tag";
    tag.textContent = "Ver";

    btn.appendChild(img);
    btn.appendChild(info);
    btn.appendChild(tag);
    btn.addEventListener("click", () => loadCatalogItem(ep.rating_key));
    episodesList.appendChild(btn);
  }
}

function renderSeasonTabs() {
  seasonTabs.innerHTML = "";
  const seasons = Array.from(
    new Set(
      activeShowEpisodes.map((ep) =>
        ep.season_num !== null && ep.season_num !== undefined ? ep.season_num : -1
      )
    )
  ).sort((a, b) => a - b);

  if (seasons.length <= 1) {
    activeSeasonFilter = seasons.length === 1 ? seasons[0] : null;
    return;
  }

  if (activeSeasonFilter === null || !seasons.includes(activeSeasonFilter)) {
    activeSeasonFilter = seasons.find((s) => s > 0) ?? seasons[0];
  }

  for (const sNum of seasons) {
    const tab = document.createElement("button");
    tab.className = `season-tab${activeSeasonFilter === sNum ? " active" : ""}`;
    tab.textContent = sNum === -1 ? "Episodios" : sNum === 0 ? "Especiales" : `T${sNum}`;
    tab.addEventListener("click", () => {
      activeSeasonFilter = sNum;
      renderSeasonTabs();
      renderEpisodeCards();
    });
    seasonTabs.appendChild(tab);
  }
}

async function openShowEpisodes(show) {
  catalogSearchView.classList.add("hidden");
  episodesView.classList.remove("hidden");
  episodesShowTitle.textContent = show.title || "Serie";
  episodesStatus.textContent = "Cargando capítulos...";
  seasonTabs.innerHTML = "";
  episodesList.innerHTML = "";
  activeShowEpisodes = [];
  activeSeasonFilter = null;

  try {
    const resp = await fetch(
      `${apiBase()}/api/plex/shows/${encodeURIComponent(show.rating_key)}/episodes`
    );
    if (!resp.ok) {
      episodesStatus.textContent = "No se pudieron cargar los capítulos.";
      return;
    }
    const data = await resp.json();
    activeShowEpisodes = data.episodes || [];
    if (activeShowEpisodes.length === 0) {
      episodesStatus.textContent = "Esta serie no tiene capítulos disponibles.";
      return;
    }
    renderSeasonTabs();
    renderEpisodeCards();
  } catch (_err) {
    episodesStatus.textContent = "Error consultando capítulos en Plex.";
  }
}

async function performCatalogSearch(query) {
  const cleaned = (query || "").trim();
  if (cleaned.length < 2) {
    catalogResults.innerHTML = "";
    catalogStatus.textContent = "Escribe al menos 2 letras para buscar en Plex.";
    return;
  }
  catalogStatus.textContent = "Buscando...";
  try {
    const resp = await fetch(
      `${apiBase()}/api/plex/search?q=${encodeURIComponent(cleaned)}&limit=15`
    );
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      catalogStatus.textContent = data.detail || "No se pudo buscar en Plex.";
      return;
    }
    const items = data.items || [];
    catalogResults.innerHTML = "";
    if (items.length === 0) {
      catalogStatus.textContent = `Sin resultados para "${cleaned}".`;
      return;
    }
    catalogStatus.textContent = `${items.length} resultado(s)`;

    for (const item of items) {
      const card = document.createElement("button");
      card.className = "poster-card";

      const media = document.createElement("div");
      media.className = "poster-media";

      const img = document.createElement("img");
      img.loading = "lazy";
      img.alt = item.title || "";
      const pUrl = thumbUrl(item.thumb, 280, 420);
      img.src = pUrl || POSTER_FALLBACK;
      img.onerror = () => {
        img.onerror = null;
        img.src = POSTER_FALLBACK;
      };

      const badge = document.createElement("span");
      badge.className = `poster-badge${item.type === "show" ? " show" : ""}`;
      badge.textContent =
        item.type === "show" ? "Serie" : item.type === "episode" ? "Episodio" : "Película";

      media.appendChild(img);
      media.appendChild(badge);

      const meta = document.createElement("div");
      meta.className = "poster-meta";
      const title = document.createElement("div");
      title.className = "poster-title";
      title.textContent = item.title || "Sin título";

      const subParts = [];
      if (item.year) subParts.push(String(item.year));
      if (item.type === "show" && item.leaf_count) {
        subParts.push(`${item.leaf_count} eps`);
      } else if (item.duration_sec) {
        subParts.push(fmtTime(item.duration_sec));
      }
      if (item.rating) subParts.push(`★ ${item.rating}`);

      const sub = document.createElement("div");
      sub.className = "poster-sub";
      sub.textContent = subParts.join(" • ") || "Plex";

      meta.appendChild(title);
      meta.appendChild(sub);

      card.appendChild(media);
      card.appendChild(meta);
      card.addEventListener("click", () => {
        if (item.type === "show") {
          openShowEpisodes(item);
        } else {
          loadCatalogItem(item.rating_key);
        }
      });
      catalogResults.appendChild(card);
    }
  } catch (_err) {
    catalogStatus.textContent = "Error de red buscando en Plex.";
  }
}

// ----------------------------------------------------------------------
// Event Listeners & Keyboard Shortcuts
// ----------------------------------------------------------------------

catalogBtn.addEventListener("click", openCatalogModal);
emptyCatalogBtn.addEventListener("click", openCatalogModal);
catalogCloseBtn.addEventListener("click", closeCatalogModal);
catalogBackdrop.addEventListener("click", closeCatalogModal);
episodesBackBtn.addEventListener("click", () => {
  episodesView.classList.add("hidden");
  catalogSearchView.classList.remove("hidden");
});

catalogSearchInput.addEventListener("input", () => {
  clearTimeout(searchTimer);
  const val = catalogSearchInput.value;
  searchTimer = setTimeout(() => performCatalogSearch(val), 300);
});

settingsBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  toggleSettingsPopover();
});

document.addEventListener("click", (event) => {
  if (
    !settingsPopover.classList.contains("hidden") &&
    !settingsPopover.contains(event.target) &&
    !settingsBtn.contains(event.target)
  ) {
    toggleSettingsPopover(false);
  }
});

playBtn.addEventListener("click", () => togglePlayPause(false));
back10Btn.addEventListener("click", () => seekBy(-10));
fwd10Btn.addEventListener("click", () => seekBy(10));

touchPlayBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  togglePlayPause(false);
});
touchBack10Btn.addEventListener("click", (event) => {
  event.stopPropagation();
  seekBy(-10);
});
touchFwd10Btn.addEventListener("click", (event) => {
  event.stopPropagation();
  seekBy(10);
});

if (isTouchDevice) {
  video.addEventListener("click", (event) => {
    if (!settingsPopover.classList.contains("hidden")) {
      toggleSettingsPopover(false);
      return;
    }
    const now = Date.now();
    const wasHidden = appShell.classList.contains("hud-idle");
    const rect = video.getBoundingClientRect();
    const ratioX = rect.width > 0 ? (event.clientX - rect.left) / rect.width : 0.5;

    if (now - lastVideoTapAt < 260) {
      clearTimeout(singleTapTimer);
      lastVideoTapAt = 0;
      if (ratioX < 0.35) {
        seekBy(-10);
        showToast("-10s", 1100);
      } else if (ratioX > 0.65) {
        seekBy(10);
        showToast("+10s", 1100);
      } else if (currentState && currentState.media) {
        setZenMode(!isZenMode);
      }
      return;
    }

    lastVideoTapAt = now;
    if (wasHidden) {
      // Revelar de inmediato al tocar pantalla con HUD oculto
      clearHudIdle();
      scheduleHudIdle();
      return;
    }

    singleTapTimer = setTimeout(() => {
      if (isZenMode || (currentState && currentState.playing)) {
        clearTimeout(hudIdleTimer);
        appShell.classList.add("hud-idle");
      }
    }, 260);
  });
} else {
  video.addEventListener("click", () => {
    if (!settingsPopover.classList.contains("hidden")) {
      toggleSettingsPopover(false);
      return;
    }
    togglePlayPause(true);
  });

  video.addEventListener("dblclick", () => {
    if (currentState && currentState.media) {
      toggleFullscreen();
    }
  });
}

nextEpBtn.addEventListener("click", () => {
  if (!currentState || !currentState.next_episode) return;
  sendAction({ type: "next_episode" });
});

skipMarkerBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  if (!currentState || !currentState.media || !activeMarkerAction) return;
  if (!canControl()) {
    showToast("El control está bloqueado por el host.");
    return;
  }
  if (activeMarkerAction.type === "next_episode") {
    sendAction({ type: "next_episode" });
  } else if (activeMarkerAction.type === "seek") {
    updateScrubberVisuals(activeMarkerAction.targetSec);
    sendAction({ type: "seek", position_sec: activeMarkerAction.targetSec });
    if (activeMarkerAction.toast) {
      showToast(activeMarkerAction.toast);
    }
  }
});

upNextPlayBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  if (!currentState || !currentState.next_episode) return;
  if (!canControl()) {
    showToast("El control está bloqueado por el host.");
    return;
  }
  sendAction({ type: "next_episode" });
});

upNextDismissBtn.addEventListener("click", (event) => {
  event.stopPropagation();
  if (currentState && currentState.next_episode) {
    dismissedUpNextKey = String(currentState.next_episode.rating_key);
  }
  upNextCard.classList.add("hidden");
  updateSkipMarkerButton(false);
});

seekBar.addEventListener("input", () => {
  isSeeking = true;
  updateScrubberVisuals(Number(seekBar.value));
});

seekBar.addEventListener("change", () => {
  isSeeking = false;
  sendAction({ type: "seek", position_sec: Number(seekBar.value) });
});

function showSeekTooltipAt(clientX) {
  const dur = Number((currentState && currentState.media && currentState.media.duration_sec) || video.duration || 0);
  if (dur <= 0) return;
  const rect = seekWrap.getBoundingClientRect();
  const ratio = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
  seekTooltip.textContent = fmtTime(ratio * dur);
  seekTooltip.style.left = `${ratio * 100}%`;
  seekTooltip.classList.remove("hidden");
}

seekWrap.addEventListener("mousemove", (event) => showSeekTooltipAt(event.clientX));
seekWrap.addEventListener("mouseleave", () => seekTooltip.classList.add("hidden"));
seekWrap.addEventListener(
  "touchmove",
  (event) => {
    if (event.touches && event.touches[0]) {
      showSeekTooltipAt(event.touches[0].clientX);
    }
  },
  { passive: true }
);
seekWrap.addEventListener("touchend", () => seekTooltip.classList.add("hidden"), { passive: true });

lockBtn.addEventListener("click", () => sendAction({ type: "toggle_lock" }));

volumeBar.addEventListener("input", () => {
  video.volume = Number(volumeBar.value);
  video.muted = video.volume === 0;
  updateVolumeIcon();
});

muteBtn.addEventListener("click", () => {
  video.muted = !video.muted;
  updateVolumeIcon();
});

fsBtn.addEventListener("click", toggleFullscreen);

document.addEventListener("fullscreenchange", () => {
  if (!isDiscordActivity) {
    fsBtn.innerHTML = document.fullscreenElement ? ICONS.compress : ICONS.expand;
  }
});

video.addEventListener("timeupdate", () => {
  if (!isSeeking) {
    updateScrubberVisuals(video.currentTime || 0);
  }
  updateBufferedBar();
  const upNextVisible = updateUpNextCard();
  updateSkipMarkerButton(upNextVisible);
});

video.addEventListener("progress", updateBufferedBar);

video.addEventListener("waiting", () => {
  if (currentState && currentState.playing) {
    setBuffering(true);
    recordStall();
  }
});

video.addEventListener("stalled", () => {
  if (currentState && currentState.playing) {
    setBuffering(true);
    recordStall();
  }
});

function handlePlaybackReady() {
  if (!isBuffering) return;
  setBuffering(false);
  video.playbackRate = 1.0;
  if (currentState && currentState.media && currentState.playing && !isSeeking) {
    const expected = computeExpectedPosition(currentState);
    if (Math.abs(video.currentTime - expected) > 3.5) {
      video.currentTime = expected;
      lastHardSeekAt = Date.now();
    }
  }
}

video.addEventListener("playing", handlePlaybackReady);
video.addEventListener("canplay", handlePlaybackReady);

video.addEventListener("ended", () => {
  if (!currentState || !currentState.media) return;
  const key = String(currentState.media.rating_key || "");
  if (!key || key === lastEndedKey) return;
  lastEndedKey = key;
  sendAction({ type: "media_ended", rating_key: key });
});

window.addEventListener("keydown", (event) => {
  const tag = (event.target && event.target.tagName) || "";
  const inInput = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT";

  if (event.key === "Escape") {
    if (!settingsPopover.classList.contains("hidden")) {
      toggleSettingsPopover(false);
    } else if (!catalogModal.classList.contains("hidden")) {
      closeCatalogModal();
    } else if (isZenMode && !document.fullscreenElement) {
      setZenMode(false);
    }
    return;
  }

  if (inInput) return;

  const key = event.key.toLowerCase();
  if (key === "c") {
    event.preventDefault();
    if (catalogModal.classList.contains("hidden")) {
      openCatalogModal();
    } else {
      closeCatalogModal();
    }
  } else if (key === "f") {
    event.preventDefault();
    toggleFullscreen();
  } else if (key === "m") {
    event.preventDefault();
    video.muted = !video.muted;
    updateVolumeIcon();
  } else if (event.code === "Space" || key === "k") {
    event.preventDefault();
    togglePlayPause(true);
  } else if (event.key === "ArrowLeft") {
    event.preventDefault();
    seekBy(-10);
  } else if (event.key === "ArrowRight") {
    event.preventDefault();
    seekBy(10);
  } else if (event.key === "ArrowUp") {
    event.preventDefault();
    video.volume = Math.min(1, Number((video.volume + 0.05).toFixed(2)));
    video.muted = false;
    volumeBar.value = String(video.volume);
    updateVolumeIcon();
  } else if (event.key === "ArrowDown") {
    event.preventDefault();
    video.volume = Math.max(0, Number((video.volume - 0.05).toFixed(2)));
    video.muted = video.volume === 0;
    volumeBar.value = String(video.volume);
    updateVolumeIcon();
  }
});

// Auto-sync every 5s: smooth playbackRate catch-up to avoid flushing HLS buffer
setInterval(() => {
  if (!currentState || !currentState.media || !currentState.playing || isSeeking || isBuffering) {
    if (video.playbackRate !== 1.0) video.playbackRate = 1.0;
    return;
  }
  if (video.readyState < 2) return;
  const expected = computeExpectedPosition(currentState);
  const diff = expected - video.currentTime;
  const absDrift = Math.abs(diff);

  if (absDrift < 0.7) {
    if (video.playbackRate !== 1.0) video.playbackRate = 1.0;
    return;
  }

  if (absDrift <= 4.0) {
    const targetRate = diff > 0 ? 1.06 : 0.94;
    if (video.playbackRate !== targetRate) video.playbackRate = targetRate;
    if (video.paused) {
      video.play().catch(() => {});
    }
    return;
  }

  if (Date.now() - lastHardSeekAt > 12000) {
    video.playbackRate = 1.0;
    video.currentTime = expected;
    lastHardSeekAt = Date.now();
    if (video.paused) {
      video.play().catch(() => {});
    }
    showToast("Re-sincronizado con la sala");
  }
}, 5000);

// Keepalive ping every 25s for Cloudflare Tunnel WebSocket stability
setInterval(() => {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "ping" }));
  }
}, 25000);

init();
