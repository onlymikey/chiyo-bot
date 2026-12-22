from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord
import wavelink

from config import settings

logger = logging.getLogger(__name__)


class ChiyoPlayer(wavelink.Player):
    """Player extendido de Wavelink preparado para música y coordinación futura con TTS."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.home_channel: discord.abc.Messageable | None = None
        self.now_playing_message: discord.Message | None = None
        self.user_volume: int = settings.music_default_volume
        self._applied_volume: int = settings.music_default_volume
        self.is_ducked: bool = False
        # Cuando tts_mode=True se evita sobrescribir el embed de Now Playing mientras suena un clip TTS.
        self.tts_mode: bool = False
        self.tts_track_done_event = asyncio.Event()
        self.active_tts_filename: str | None = None
        self.suppress_next_np_encoded: str | None = None
        self._saved_autoplay: wavelink.AutoPlayMode | None = None
        self._duck_factor: float = 1.0
        self._duck_min_volume: int = 10
        self._duck_lock = asyncio.Lock()
        self._tts_snapshot: tuple[wavelink.Playable, int, bool] | None = None

    def matches_active_tts(self, track: wavelink.Playable) -> bool:
        """Comprueba si un evento de pista corresponde al archivo local TTS activo."""
        filename = self.active_tts_filename
        if filename is None:
            return True
        identifier = str(getattr(track, "identifier", "") or "")
        uri = str(getattr(track, "uri", "") or "")
        title = str(getattr(track, "title", "") or "")
        return filename in identifier or filename in uri or filename in title

    def _effective_volume(self) -> int:
        if not self.is_ducked:
            return self.user_volume
        if self.user_volume == 0:
            return 0
        ducked = int(round(self.user_volume * self._duck_factor))
        return max(min(self.user_volume, self._duck_min_volume), ducked)

    async def set_user_volume(self, volume: int) -> int:
        """Ajusta el volumen lógico del usuario (0–100) respetando si hay ducking activo."""
        clamped = max(0, min(100, int(volume)))
        async with self._duck_lock:
            self.user_volume = clamped
            eff = self._effective_volume()
            await self.set_volume(eff)
            self._applied_volume = eff
        return clamped

    async def _ramp_volume(
        self,
        target: int,
        *,
        steps: int = 3,
        duration: float = 0.18,
    ) -> None:
        """Transición suave de volumen para evitar chasquidos y garantizar el valor final."""
        clamped = max(0, min(100, int(target)))
        start = self._applied_volume
        if start == clamped or steps <= 1:
            await self.set_volume(clamped)
            self._applied_volume = clamped
            return
        delay = duration / steps
        try:
            for idx in range(1, steps):
                value = int(round(start + (clamped - start) * (idx / steps)))
                await self.set_volume(value)
                self._applied_volume = value
                await asyncio.sleep(delay)
        except Exception as exc:
            logger.warning("Aviso en paso intermedio de rampa de volumen: %s", exc)
        await self.set_volume(clamped)
        self._applied_volume = clamped

    async def duck(self, factor: float = 0.25, min_volume: int = 10) -> None:
        """Reduce suavemente el volumen sin desconectar el canal de voz (ducking para TTS)."""
        async with self._duck_lock:
            self._duck_factor = max(0.0, min(1.0, factor))
            self._duck_min_volume = max(0, min(100, min_volume))
            self.is_ducked = True
            await self._ramp_volume(self._effective_volume())

    async def unduck(self) -> None:
        """Restaura suavemente el volumen original tras finalizar un TTS sin quedarse atascado."""
        async with self._duck_lock:
            try:
                self.is_ducked = False
                self._duck_factor = 1.0
                await self._ramp_volume(self.user_volume)
            finally:
                self.is_ducked = False
                self._duck_factor = 1.0

    def begin_tts_interrupt(self) -> bool:
        """Guarda la pista, posición y autoplay actuales antes de reproducir un clip TTS local."""
        self._saved_autoplay = self.autoplay
        # Desactiva AutoPlay para que al acabar el clip TTS no salte a la siguiente canción de la cola.
        self.autoplay = wavelink.AutoPlayMode.disabled
        self.active_tts_filename = None
        self.tts_mode = True
        if self.current is not None:
            self._tts_snapshot = (self.current, int(self.position), bool(self.paused))
            return True
        self._tts_snapshot = None
        return False

    async def end_tts_interrupt(self) -> None:
        """Sale de modo TTS, restaura autoplay y reanuda la pista guardada en la posición previa."""
        snapshot = self._tts_snapshot
        saved_autoplay = self._saved_autoplay
        self._tts_snapshot = None
        self._saved_autoplay = None
        self.active_tts_filename = None
        try:
            if snapshot is not None:
                track, position, was_paused = snapshot
                # Evitar publicar un embed duplicado de Now Playing al reanudar la misma canción.
                self.suppress_next_np_encoded = track.encoded
                start_pos = 0 if track.is_stream else position
                await self.play(
                    track,
                    start=start_pos,
                    volume=self.user_volume,
                    paused=was_paused,
                )
                self._applied_volume = self.user_volume
        finally:
            if saved_autoplay is not None:
                self.autoplay = saved_autoplay
            self.tts_mode = False


def get_track_extra(track: wavelink.Playable, key: str, default: Any = None) -> Any:
    """Lee metadatos personalizados de track.extras de forma segura."""
    extras = getattr(track, "extras", None)
    if extras is None:
        return default
    try:
        data = dict(extras)
        if key in data:
            return data[key]
    except Exception:
        pass
    return getattr(extras, key, default)


def format_duration(ms: int | None, *, is_stream: bool = False) -> str:
    """Formatea milisegundos a MM:SS o HH:MM:SS."""
    if is_stream:
        return "🔴 En vivo"
    if ms is None or ms < 0:
        return "00:00"
    total_seconds = int(ms // 1000)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def build_progress_bar(position_ms: int, length_ms: int, width: int = 14) -> str:
    """Construye una barra de progreso visual para el embed de Now Playing."""
    if length_ms <= 0:
        return "▬" * width
    ratio = max(0.0, min(1.0, position_ms / length_ms))
    marker_idx = min(width - 1, int(round(ratio * (width - 1))))
    return "".join("🔘" if idx == marker_idx else "▬" for idx in range(width))
