from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from plex_client import build_hls_relative_url


@dataclass
class WatchPartyRoom:
    channel_id: str
    media: dict[str, Any] | None = None
    playing: bool = False
    position_sec: float = 0.0
    updated_at: float = field(default_factory=time.time)
    host_user_id: str | None = None
    host_name: str | None = None
    locked: bool = True
    playback_session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    selected_audio_id: int | None = None
    selected_subtitle_id: int | None = None
    next_episode: dict[str, Any] | None = None
    viewers: dict[str, dict[str, str]] = field(default_factory=dict)

    def effective_position(self, now_ts: float | None = None) -> float:
        now = time.time() if now_ts is None else now_ts
        pos = self.position_sec
        if self.playing and self.media is not None:
            elapsed = max(0.0, now - self.updated_at)
            pos += elapsed
        duration = float((self.media or {}).get("duration_sec") or 0.0)
        if duration > 0:
            pos = min(pos, duration)
        return round(max(0.0, pos), 2)

    def can_control(self, user_id: str) -> bool:
        if not self.locked or not self.host_user_id:
            return True
        return str(user_id) == str(self.host_user_id)

    def _clamp_position(self, value: float) -> float:
        pos = max(0.0, float(value))
        duration = float((self.media or {}).get("duration_sec") or 0.0)
        if duration > 0:
            pos = min(pos, duration)
        return round(pos, 2)

    def rotate_session(self, *, preserve_position: bool = True) -> None:
        if preserve_position:
            self.position_sec = self.effective_position()
            self.updated_at = time.time()
        self.playback_session_id = uuid.uuid4().hex[:16]

    def load_media(
        self,
        media: dict[str, Any],
        *,
        host_user_id: str,
        host_name: str,
        locked: bool = True,
        next_episode: dict[str, Any] | None = None,
        auto_play: bool = False,
    ) -> None:
        self.media = media
        self.playing = bool(auto_play)
        self.position_sec = 0.0
        self.updated_at = time.time()
        self.host_user_id = str(host_user_id)
        self.host_name = str(host_name)
        self.locked = locked
        self.next_episode = next_episode
        self.playback_session_id = uuid.uuid4().hex[:16]

        audio_sel = next((s["id"] for s in media.get("audio_streams") or [] if s.get("selected")), None)
        if audio_sel is None and (media.get("audio_streams") or []):
            audio_sel = media["audio_streams"][0]["id"]
        sub_sel = next((s["id"] for s in media.get("subtitle_streams") or [] if s.get("selected")), None)
        self.selected_audio_id = int(audio_sel) if audio_sel is not None else None
        self.selected_subtitle_id = int(sub_sel) if sub_sel is not None else 0

    def apply_action(
        self,
        user_id: str,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        is_admin: bool = False,
        now_ts: float | None = None,
    ) -> tuple[bool, str | None]:
        data = payload or {}
        now = time.time() if now_ts is None else now_ts

        if action in ("play", "pause", "seek"):
            if self.media is None:
                return False, "No hay ninguna película o episodio cargado."
            if not is_admin and not self.can_control(user_id):
                return False, "El control está bloqueado por el host actual."

            if action == "play":
                if "position_sec" in data and data["position_sec"] is not None:
                    self.position_sec = self._clamp_position(float(data["position_sec"]))
                else:
                    self.position_sec = self.effective_position(now)
                self.playing = True
                self.updated_at = now
                return True, None

            if action == "pause":
                if "position_sec" in data and data["position_sec"] is not None:
                    self.position_sec = self._clamp_position(float(data["position_sec"]))
                else:
                    self.position_sec = self.effective_position(now)
                self.playing = False
                self.updated_at = now
                return True, None

            if action == "seek":
                target = float(data.get("position_sec", 0.0))
                self.position_sec = self._clamp_position(target)
                self.updated_at = now
                return True, None

        if action == "toggle_lock":
            if not is_admin and self.host_user_id and str(user_id) != str(self.host_user_id):
                return False, "Solo el host o un Administrador puede cambiar el bloqueo."
            desired = data.get("locked")
            self.locked = (not self.locked) if desired is None else bool(desired)
            return True, None

        if action == "transfer_host":
            if not is_admin and self.host_user_id and str(user_id) != str(self.host_user_id):
                return False, "Solo el host o un Administrador puede transferir el control."
            new_id = str(data.get("new_host_id") or "").strip()
            new_name = str(data.get("new_host_name") or new_id).strip()
            if not new_id:
                return False, "Falta el usuario destino."
            self.host_user_id = new_id
            self.host_name = new_name
            return True, None

        return False, f"Acción no reconocida: {action}"

    def to_public_dict(
        self,
        *,
        plex_token: str = "",
        plex_client_id: str = "",
        plex_proxy_prefix: str = "/.proxy/plex",
        plex_public_url: str = "",
        include_stream_url: bool = True,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        eff_pos = self.effective_position(now_ts)
        stream_path = ""
        if include_stream_url and self.media and plex_token:
            burn_subs = bool(self.selected_subtitle_id and self.selected_subtitle_id > 0)
            stream_path = build_hls_relative_url(
                str(self.media["rating_key"]),
                plex_token=plex_token,
                session_id=self.playback_session_id,
                client_id=plex_client_id or f"chiyo-wp-{self.channel_id}",
                burn_subtitles=burn_subs,
                source_height=self.media.get("video_height"),
                source_bitrate_kbps=self.media.get("video_bitrate_kbps"),
            )

        return {
            "channel_id": self.channel_id,
            "media": self.media,
            "playing": self.playing,
            "position_sec": self.position_sec,
            "effective_position_sec": eff_pos,
            "updated_at": self.updated_at,
            "server_now": time.time() if now_ts is None else now_ts,
            "host_user_id": self.host_user_id,
            "host_name": self.host_name,
            "locked": self.locked,
            "playback_session_id": self.playback_session_id,
            "selected_audio_id": self.selected_audio_id,
            "selected_subtitle_id": self.selected_subtitle_id,
            "next_episode": self.next_episode,
            "stream_path": stream_path,
            "plex_proxy_prefix": plex_proxy_prefix,
            "plex_public_url": plex_public_url,
            "viewers": list(self.viewers.values()),
        }


class RoomManager:
    def __init__(self) -> None:
        self._rooms: dict[str, WatchPartyRoom] = {}

    def get(self, channel_id: str) -> WatchPartyRoom:
        cid = str(channel_id)
        room = self._rooms.get(cid)
        if room is None:
            room = WatchPartyRoom(channel_id=cid)
            self._rooms[cid] = room
        return room

    def peek(self, channel_id: str) -> WatchPartyRoom | None:
        return self._rooms.get(str(channel_id))
