import { DiscordSDK } from "/static/vendor/discord-sdk.js";

const video = document.getElementById("video");
const stage = document.getElementById("stage");
const mediaTitle = document.getElementById("media-title");
const statusLine = document.getElementById("status-line");
const hostPill = document.getElementById("host-pill");
const viewersPill = document.getElementById("viewers-pill");
const lockBtn = document.getElementById("lock-btn");
const playBtn = document.getElementById("play-btn");
const seekBar = document.getElementById("seek-bar");
const timeCurrent = document.getElementById("time-current");
const timeTotal = document.getElementById("time-total");
const audioSelect = document.getElementById("audio-select");
const subSelect = document.getElementById("sub-select");
const muteBtn = document.getElementById("mute-btn");
const volumeBar = document.getElementById("volume-bar");
const fsBtn = document.getElementById("fs-btn");
const emptyOverlay = document.getElementById("empty-overlay");
const connState = document.getElementById("conn-state");
const toastEl = document.getElementById("toast");

const params = new URLSearchParams(window.location.search);
const isDiscordActivity =
  params.has("frame_id") || window.location.hostname.includes("discordsays.com");

let hls = null;
let ws = null;
let currentState = null;
let currentSessionId = null;
let isSeeking = false;
let toastTimer = null;
let appConfig = {
  client_id: "",
  plex_proxy_prefix: "/.proxy/plex",
  plex_public_url: "",
};
let identity = {
  user_id: `guest-${Math.random().toString(36).slice(2, 8)}`,
  name: "Invitado",
};
let channelId = params.get("channel_id") || "demo";

function showToast(msg) {
  toastEl.textContent = msg;
  toastEl.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.add("hidden"), 3000);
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

function buildStreamUrl(state) {
  if (!state.stream_path) return "";
  if (isDiscordActivity) {
    return `${state.plex_proxy_prefix || appConfig.plex_proxy_prefix}${state.stream_path}`;
  }
  const base = (state.plex_public_url || appConfig.plex_public_url || "").replace(/\/$/, "");
  return `${base}${state.stream_path}`;
}

function populateSelect(selectEl, items, selectedId, emptyLabel) {
  selectEl.innerHTML = "";
  if (emptyLabel !== null) {
    const offOpt = document.createElement("option");
    offOpt.value = "0";
    offOpt.textContent = emptyLabel;
    selectEl.appendChild(offOpt);
  }
  for (const item of items || []) {
    const opt = document.createElement("option");
    opt.value = String(item.id);
    const labelParts = [item.title || item.language || `Pista ${item.id}`];
    if (item.codec && !labelParts[0].toLowerCase().includes(item.codec.toLowerCase())) {
      labelParts.push(`(${item.codec})`);
    }
    opt.textContent = labelParts.join(" ");
    if (Number(selectedId) === Number(item.id)) {
      opt.selected = true;
    }
    selectEl.appendChild(opt);
  }
  selectEl.disabled = !items || items.length === 0 || !canControl();
}

function loadStream(url, startPos) {
  if (!url) return;
  if (hls) {
    hls.destroy();
    hls = null;
  }

  if (window.Hls && window.Hls.isSupported()) {
    hls = new window.Hls({
      enableWorker: true,
      startPosition: Math.max(0, startPos || 0),
      lowLatencyMode: false,
    });
    hls.loadSource(url);
    hls.attachMedia(video);
    hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
      video.currentTime = Math.max(0, startPos || 0);
      if (currentState && currentState.playing) {
        video.play().catch(() => showToast("Pulsa play si tu navegador bloqueó el autoplay."));
      }
    });
    hls.on(window.Hls.Events.ERROR, (_event, data) => {
      if (data && data.fatal) {
        if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) {
          showToast("Error de red con Plex (revisa HTTPS / URL Mapping).");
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

function applyRoomState(state) {
  currentState = state;
  const hasMedia = Boolean(state.media);
  emptyOverlay.classList.toggle("hidden", hasMedia);

  hostPill.textContent = state.host_name ? `Host: ${state.host_name}` : "Host: —";
  viewersPill.textContent = `👀 ${(state.viewers || []).length}`;
  lockBtn.textContent = state.locked ? "🔒" : "🔓";
  lockBtn.title = state.locked ? "Control bloqueado al host" : "Control abierto a todos";

  if (!hasMedia) {
    mediaTitle.textContent = "Esperando función en La Pingüina...";
    statusLine.textContent = "Usa /cine ver <título> en Discord para cargar una peli o episodio.";
    playBtn.disabled = true;
    seekBar.disabled = true;
    audioSelect.disabled = true;
    subSelect.disabled = true;
    return;
  }

  const m = state.media;
  mediaTitle.textContent = m.title || "Reproduciendo";
  const yearTxt = m.year ? ` (${m.year})` : "";
  const lockTxt = state.locked ? " • Control del host" : " • Control libre";
  statusLine.textContent = `${m.type === "episode" ? "Episodio" : "Película"}${yearTxt}${lockTxt}`;

  const duration = Number(m.duration_sec || 0);
  seekBar.max = duration > 0 ? String(duration) : "100";
  timeTotal.textContent = fmtTime(duration);

  const allowed = canControl();
  playBtn.disabled = !allowed;
  seekBar.disabled = !allowed;
  playBtn.textContent = state.playing ? "⏸️" : "▶️";

  populateSelect(audioSelect, m.audio_streams || [], state.selected_audio_id, null);
  populateSelect(subSelect, m.subtitle_streams || [], state.selected_subtitle_id || 0, "Sin subs");

  const streamUrl = buildStreamUrl(state);
  if (state.playback_session_id !== currentSessionId) {
    currentSessionId = state.playback_session_id;
    loadStream(streamUrl, Number(state.effective_position_sec || 0));
    return;
  }

  // Corrección de deriva entre espectadores (> 1.5s)
  const targetPos = Number(state.effective_position_sec || 0);
  if (!isSeeking && video.readyState >= 1 && Math.abs(video.currentTime - targetPos) > 1.5) {
    video.currentTime = targetPos;
  }
  if (state.playing && video.paused) {
    video.play().catch(() => {});
  } else if (!state.playing && !video.paused) {
    video.pause();
  }
}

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
      } else if (msg.type === "error" && msg.message) {
        showToast(msg.message);
      }
    } catch (_err) {
      // ignorar paquetes corruptos
    }
  });
  ws.addEventListener("close", () => {
    connState.textContent = "Desconectado — reintentando...";
    setTimeout(connectWebSocket, 3000);
  });
}

async function init() {
  const cfgPath = isDiscordActivity ? "/.proxy/api/config" : "/api/config";
  try {
    const resp = await fetch(cfgPath);
    if (resp.ok) {
      appConfig = await resp.json();
    }
  } catch (_err) {
    // fallback a defaults
  }

  if (isDiscordActivity && appConfig.client_id) {
    try {
      const discordSdk = new DiscordSDK(appConfig.client_id);
      await discordSdk.ready();
      if (discordSdk.channelId) {
        channelId = discordSdk.channelId;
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

// Controles UI
playBtn.addEventListener("click", () => {
  if (!currentState || !currentState.media) return;
  sendAction({
    type: currentState.playing ? "pause" : "play",
    position_sec: video.currentTime,
  });
});

seekBar.addEventListener("input", () => {
  isSeeking = true;
  timeCurrent.textContent = fmtTime(Number(seekBar.value));
});

seekBar.addEventListener("change", () => {
  isSeeking = false;
  sendAction({ type: "seek", position_sec: Number(seekBar.value) });
});

lockBtn.addEventListener("click", () => {
  sendAction({ type: "toggle_lock" });
});

audioSelect.addEventListener("change", () => {
  sendAction({
    type: "set_tracks",
    audio_stream_id: Number(audioSelect.value),
    subtitle_stream_id: Number(subSelect.value || 0),
  });
});

subSelect.addEventListener("change", () => {
  sendAction({
    type: "set_tracks",
    audio_stream_id: audioSelect.value ? Number(audioSelect.value) : null,
    subtitle_stream_id: Number(subSelect.value || 0),
  });
});

volumeBar.addEventListener("input", () => {
  video.volume = Number(volumeBar.value);
  video.muted = video.volume === 0;
  muteBtn.textContent = video.muted ? "🔇" : "🔉";
});

muteBtn.addEventListener("click", () => {
  video.muted = !video.muted;
  muteBtn.textContent = video.muted ? "🔇" : "🔉";
});

fsBtn.addEventListener("click", () => {
  if (!document.fullscreenElement) {
    stage.requestFullscreen?.().catch(() => {});
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
});

video.addEventListener("timeupdate", () => {
  if (!isSeeking) {
    seekBar.value = String(video.currentTime || 0);
    timeCurrent.textContent = fmtTime(video.currentTime);
  }
});

init();
