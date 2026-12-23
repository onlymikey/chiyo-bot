from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import discord
import wavelink
from discord import app_commands
from discord.ext import commands

from config import settings
from utils.audio import ChiyoPlayer
from utils.tts_engine import (
    TTS_VOICES,
    clean_speaker_name,
    cleanup_files,
    cleanup_stale_cache,
    is_valid_voice,
    prepare_tts_message,
    split_text_chunks,
    synthesize_chunks,
    voice_label,
)

logger = logging.getLogger(__name__)

OSAKA_HEARTBEAT_MAX_AGE_SECONDS = 45.0
OSAKA_CLAIM_TIMEOUT_SECONDS = 8.0
OSAKA_JOB_TIMEOUT_SECONDS = 50.0
SPEAKER_SILENCE_RESET_SECONDS = 180.0


@dataclass(slots=True)
class SpeakerState:
    last_user_id: int | None = None
    count_since_announce: int = 0
    last_spoken_monotonic: float = 0.0


@dataclass(slots=True)
class TTSRequest:
    guild_id: int
    voice_channel_id: int
    text_channel_id: int
    user_id: int
    speaker_display_name: str
    speaker_fallback_name: str
    raw_text: str
    has_attachments: bool
    has_stickers: bool
    voice: str


def _is_lavalink_ready() -> bool:
    return any(node.status == wavelink.NodeStatus.CONNECTED for node in wavelink.Pool.nodes.values())


def _get_chiyo_player(guild: discord.Guild | None) -> ChiyoPlayer | None:
    if guild is None:
        return None
    vc = guild.voice_client
    if isinstance(vc, ChiyoPlayer) and vc.connected:
        return vc
    return None


def _is_admin_member(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _is_valid_voice_channel(
    guild: discord.Guild,
    channel: discord.VoiceChannel | discord.StageChannel | None,
) -> bool:
    if channel is None:
        return False
    if guild.afk_channel is not None and channel.id == guild.afk_channel.id:
        return False
    return True


def _human_members_in(channel: discord.abc.GuildChannel | None) -> list[discord.Member]:
    if channel is None or not hasattr(channel, "members"):
        return []
    return [m for m in channel.members if not m.bot]


def _is_vc_full_for(
    channel: discord.VoiceChannel | discord.StageChannel,
    bot_user_id: int | None,
) -> bool:
    """True si el canal alcanzó su user_limit y ese bot NO está ya dentro."""
    if not isinstance(channel, discord.VoiceChannel) or channel.user_limit <= 0:
        return False
    if bot_user_id is not None and any(m.id == bot_user_id for m in channel.members):
        return False
    return len(channel.members) >= channel.user_limit


async def _voice_autocomplete(
    interaction: discord.Interaction,
    current: str,
) -> list[app_commands.Choice[str]]:
    needle = current.lower().strip()
    choices: list[app_commands.Choice[str]] = []
    for voice_id, label in TTS_VOICES:
        if not needle or needle in voice_id.lower() or needle in label.lower():
            choices.append(app_commands.Choice(name=label[:100], value=voice_id))
    return choices[:25]


class TTSCog(commands.Cog):
    """Módulo 2: TTS con edge-tts, ducking real vía Osaka (Lavalink v4) y fallback local."""

    HELP_METADATA: dict[str, Any] = {
        "key": "tts",
        "title": "TTS (Texto a Voz)",
        "emoji": "🗣️",
        "description": (
            "Lectura de texto con edge-tts, apodo inteligente con umbral, emojis sin `:`, "
            "aviso de multimedia/links y audio ducking real con Osaka."
        ),
        "commands": [
            {
                "name": "/tts",
                "usage": "/tts <texto>",
                "description": "Lee tu texto en el canal de voz donde estés conectado.",
                "example": "/tts texto:Hola pingüinos",
                "admin": False,
            },
            {
                "name": "/tts-voz",
                "usage": "/tts-voz <voz>",
                "description": "Elige y guarda tu voz personal de edge-tts (prioridad sobre la global).",
                "example": "/tts-voz voz:es-MX-JorgeNeural",
                "admin": False,
            },
            {
                "name": "/tts-voz-global",
                "usage": "/tts-voz-global <voz>",
                "description": "Define la voz por defecto del servidor.",
                "example": "/tts-voz-global voz:es-MX-DaliaNeural",
                "admin": True,
            },
            {
                "name": "/tts-config",
                "usage": "/tts-config [leer_emojis] [avisar_multimedia] [umbral_nombre]",
                "description": "Consulta o cambia la lectura de emojis, aviso de multimedia y cada cuántos mensajes repetir el apodo.",
                "example": "/tts-config leer_emojis:False avisar_multimedia:True umbral_nombre:4",
                "admin": False,
            },
            {
                "name": "/tts-canal",
                "usage": "/tts-canal <agregar|quitar|listar> [canal]",
                "description": "Vincula canales de texto donde se leen automáticamente los mensajes de usuarios en voz.",
                "example": "/tts-canal accion:agregar",
                "admin": True,
            },
        ],
    }

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        # Colas y workers por (guild_id, voice_channel_id) para operar VC1 y VC2 en paralelo.
        self._queues: dict[tuple[int, int], asyncio.Queue[TTSRequest]] = {}
        self._workers: dict[tuple[int, int], asyncio.Task[None]] = {}
        self._auto_channels: dict[int, set[int]] = {}
        self._speaker_states: dict[tuple[int, int], SpeakerState] = {}

    async def cog_load(self) -> None:
        removed = cleanup_stale_cache(settings.tts_cache_dir)
        if removed:
            logger.info("Limpiados %d archivo(s) TTS huérfanos en %s.", removed, settings.tts_cache_dir)

        db = getattr(self.bot, "db", None)
        if db is not None and db.is_connected and settings.guild_id is not None:
            channels = await db.list_tts_channels(settings.guild_id)
            self._auto_channels[settings.guild_id] = set(channels)
            logger.info(
                "Canales TTS automáticos cargados para guild %s: %d",
                settings.guild_id,
                len(channels),
            )

    async def cog_unload(self) -> None:
        for task in self._workers.values():
            task.cancel()
        self._workers.clear()
        self._queues.clear()
        self._speaker_states.clear()

    def clear_vc_state(self, guild_id: int, voice_channel_id: int) -> int:
        """Limpia mensajes TTS en espera y estado de emisor para un canal de voz."""
        key = (guild_id, voice_channel_id)
        drained = 0
        queue = self._queues.get(key)
        if queue is not None:
            while True:
                try:
                    queue.get_nowait()
                    queue.task_done()
                    drained += 1
                except asyncio.QueueEmpty:
                    break
        self._speaker_states.pop(key, None)
        return drained

    async def _get_auto_channels(self, guild_id: int) -> set[int]:
        if guild_id not in self._auto_channels:
            channels = await self.bot.db.list_tts_channels(guild_id)  # type: ignore[attr-defined]
            self._auto_channels[guild_id] = set(channels)
        return self._auto_channels[guild_id]

    async def _get_guild_config(self, guild_id: int) -> dict[str, Any]:
        return await self.bot.db.get_guild_tts_config(  # type: ignore[attr-defined]
            guild_id,
            default_voice=settings.tts_default_voice,
            default_threshold=settings.tts_speaker_repeat_threshold,
        )

    async def _resolve_voice(self, guild_id: int, user_id: int) -> str:
        db = self.bot.db  # type: ignore[attr-defined]
        user_voice = await db.get_user_tts_voice(user_id)
        if user_voice and is_valid_voice(user_voice):
            return user_voice
        cfg = await self._get_guild_config(guild_id)
        guild_voice = cfg["default_voice"]
        if guild_voice and is_valid_voice(guild_voice):
            return guild_voice
        return settings.tts_default_voice

    def _should_announce_speaker(
        self,
        guild_id: int,
        voice_channel_id: int,
        user_id: int,
        threshold: int,
    ) -> bool:
        key = (guild_id, voice_channel_id)
        now_mono = time.monotonic()
        state = self._speaker_states.get(key)
        if state is None:
            self._speaker_states[key] = SpeakerState(
                last_user_id=user_id,
                count_since_announce=1,
                last_spoken_monotonic=now_mono,
            )
            return True

        different_user = state.last_user_id != user_id
        threshold_reached = state.count_since_announce >= max(1, threshold)
        long_silence = (now_mono - state.last_spoken_monotonic) >= SPEAKER_SILENCE_RESET_SECONDS

        if different_user or threshold_reached or long_silence:
            state.last_user_id = user_id
            state.count_since_announce = 1
            state.last_spoken_monotonic = now_mono
            return True

        state.count_since_announce += 1
        state.last_spoken_monotonic = now_mono
        return False

    def _enqueue(self, request: TTSRequest) -> int | None:
        key = (request.guild_id, request.voice_channel_id)
        queue = self._queues.get(key)
        if queue is None:
            queue = asyncio.Queue(maxsize=settings.tts_max_queue_size)
            self._queues[key] = queue

        try:
            queue.put_nowait(request)
        except asyncio.QueueFull:
            logger.info(
                "Cola TTS llena en guild %s / vc %s (max=%d); ignorando mensaje extra.",
                request.guild_id,
                request.voice_channel_id,
                settings.tts_max_queue_size,
            )
            return None

        worker = self._workers.get(key)
        if worker is None or worker.done():
            self._workers[key] = asyncio.create_task(self._vc_worker(key))
        return queue.qsize()

    async def _vc_worker(self, key: tuple[int, int]) -> None:
        guild_id, vc_id = key
        queue = self._queues[key]
        try:
            while True:
                req = await queue.get()
                try:
                    await self._process_request(req)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.error("Error procesando TTS en guild %s / vc %s: %s", guild_id, vc_id, exc)
                finally:
                    queue.task_done()
        except asyncio.CancelledError:
            return
        finally:
            self._workers.pop(key, None)

    async def _is_osaka_available(
        self,
        guild: discord.Guild,
        target_vc: discord.VoiceChannel | discord.StageChannel,
    ) -> bool:
        db = self.bot.db  # type: ignore[attr-defined]
        heartbeat_raw = await db.get_meta("osaka_heartbeat")
        status = (await db.get_meta("osaka_status")) or "offline"
        if not heartbeat_raw:
            return False

        try:
            hb_dt = datetime.fromisoformat(heartbeat_raw)
        except ValueError:
            return False

        age = (settings.now() - hb_dt).total_seconds()
        if age > OSAKA_HEARTBEAT_MAX_AGE_SECONDS or age < -60:
            return False

        if status not in ("idle", f"busy:{target_vc.id}", f"music:{target_vc.id}"):
            return False

        osaka_uid_raw = await db.get_meta("osaka_user_id")
        osaka_uid: int | None = None
        if osaka_uid_raw and osaka_uid_raw.isdigit():
            osaka_uid = int(osaka_uid_raw)

        if _is_vc_full_for(target_vc, osaka_uid):
            logger.info(
                "VC '%s' está lleno (%d/%d); se omite Osaka y se usará Chiyo-Chan.",
                target_vc.name,
                len(target_vc.members),
                target_vc.user_limit,
            )
            return False

        return True

    async def _play_via_osaka(
        self,
        req: TTSRequest,
        file_paths: list[str],
        *,
        duck_player: ChiyoPlayer | None = None,
    ) -> bool:
        db = self.bot.db  # type: ignore[attr-defined]
        now_iso = settings.now().isoformat()
        job_id = await db.create_tts_job(req.guild_id, req.voice_channel_id, file_paths, now_iso)
        logger.info(
            "TTS job #%d encolado para Osaka (guild=%s, vc=%s, ducking=%s).",
            job_id,
            req.guild_id,
            req.voice_channel_id,
            duck_player is not None,
        )

        ducked = False
        try:
            if duck_player is not None:
                await duck_player.duck(factor=settings.tts_duck_factor, min_volume=10)
                ducked = True

            started_at = asyncio.get_running_loop().time()
            while True:
                await asyncio.sleep(0.2)
                job = await db.get_tts_job(job_id)
                if job is None:
                    return False

                status = job["status"]
                elapsed = asyncio.get_running_loop().time() - started_at

                if status == "done":
                    logger.info("TTS job #%d completado por Osaka.", job_id)
                    return True
                if status == "failed":
                    logger.warning("TTS job #%d falló en Osaka: %s", job_id, job.get("error"))
                    return False
                if status == "pending" and elapsed >= OSAKA_CLAIM_TIMEOUT_SECONDS:
                    logger.warning(
                        "Osaka no tomó TTS job #%d en %.1fs; usando respaldo Lavalink local.",
                        job_id,
                        OSAKA_CLAIM_TIMEOUT_SECONDS,
                    )
                    await db.update_tts_job(
                        job_id,
                        "failed",
                        settings.now().isoformat(),
                        error="Timeout esperando a Osaka",
                    )
                    return False
                if elapsed >= OSAKA_JOB_TIMEOUT_SECONDS:
                    logger.warning("TTS job #%d excedió timeout total en Osaka.", job_id)
                    await db.update_tts_job(
                        job_id,
                        "failed",
                        settings.now().isoformat(),
                        error="Timeout de reproducción",
                    )
                    return False
        except Exception as exc:
            logger.warning("Error coordinando TTS job #%d con Osaka: %s", job_id, exc)
            return False
        finally:
            if ducked and duck_player is not None:
                try:
                    await duck_player.unduck()
                except Exception as exc:
                    logger.warning("No se pudo restaurar volumen tras ducking: %s", exc)

    async def _play_via_lavalink_local(
        self,
        guild: discord.Guild,
        req: TTSRequest,
        file_paths: list[str],
    ) -> bool:
        if not _is_lavalink_ready():
            logger.warning("Lavalink no disponible para reproducir TTS local en guild %s.", guild.id)
            return False

        target_vc = guild.get_channel(req.voice_channel_id)
        if not isinstance(target_vc, (discord.VoiceChannel, discord.StageChannel)):
            return False

        player = _get_chiyo_player(guild)
        if player is not None and player.channel.id != target_vc.id:
            if player.playing or player.current is not None:
                logger.info(
                    "Omitiendo TTS fallback en guild %s: Chiyo-Chan está con música en otro canal (%s).",
                    guild.id,
                    player.channel.id,
                )
                return False
            await player.move_to(target_vc)

        if player is None:
            me = guild.me
            if me is not None:
                perms = target_vc.permissions_for(me)
                if not perms.view_channel or not perms.connect or not perms.speak:
                    logger.warning("Sin permisos de voz en VC %s para TTS local.", target_vc.id)
                    return False
                chiyo_uid = self.bot.user.id if self.bot.user is not None else None
                if _is_vc_full_for(target_vc, chiyo_uid) and not (
                    perms.move_members or perms.manage_channels or perms.administrator
                ):
                    logger.info("VC '%s' está lleno y Chiyo-Chan no tiene permiso para entrar.", target_vc.name)
                    return False
            try:
                player = await target_vc.connect(cls=ChiyoPlayer, self_deaf=True)
            except Exception as exc:
                logger.warning("No se pudo conectar Chiyo-Chan a VC %s para TTS: %s", target_vc.id, exc)
                return False
            player.autoplay = wavelink.AutoPlayMode.partial
            player.inactive_timeout = settings.tts_inactivity_seconds
            player.user_volume = settings.music_default_volume
            await player.set_volume(player.user_volume)
            try:
                await self.bot.db.set_meta(  # type: ignore[attr-defined]
                    key=f"voice_channel_{settings.bot_role}",
                    value=str(target_vc.id),
                    updated_at=settings.now().isoformat(),
                )
            except Exception:
                pass
        elif not player.playing and player.current is None:
            # Si Chiyo-Chan está solo para TTS (sin música), extender timeout de inactividad.
            player.inactive_timeout = settings.tts_inactivity_seconds

        had_music = player.begin_tts_interrupt()
        try:
            for path_str in file_paths:
                tracks = await wavelink.Playable.search(path_str, source=None)
                if not tracks:
                    logger.warning("Lavalink no encontró el archivo local TTS: %s", path_str)
                    continue
                clip = tracks[0]
                # Filtrar TrackEndEvent por nombre único de archivo para ignorar el 'replaced' de la música.
                player.active_tts_filename = Path(path_str).name
                player.tts_track_done_event.clear()
                await player.play(clip, volume=100)
                try:
                    await asyncio.wait_for(player.tts_track_done_event.wait(), timeout=35.0)
                except TimeoutError:
                    logger.warning("Timeout esperando fin de clip TTS local: %s", path_str)
                finally:
                    player.active_tts_filename = None
            logger.info(
                "TTS reproducido vía Lavalink local en guild %s (música_restaurada=%s).",
                guild.id,
                had_music,
            )
            return True
        except Exception as exc:
            logger.error("Error reproduciendo TTS vía Lavalink local: %s", exc)
            return False
        finally:
            try:
                await player.end_tts_interrupt()
            except Exception as exc:
                logger.warning("No se pudo restaurar música tras TTS local: %s", exc)

    async def _process_request(self, req: TTSRequest) -> None:
        guild = self.bot.get_guild(req.guild_id)
        if guild is None:
            return

        # Verificar nuevamente que el usuario siga en ese VC antes de leer su mensaje.
        member = guild.get_member(req.user_id)
        if member is not None:
            current_vc = member.voice.channel if member.voice else None
            if not _is_valid_voice_channel(guild, current_vc) or current_vc.id != req.voice_channel_id:  # type: ignore[union-attr]
                logger.info(
                    "Omitiendo TTS de user %s: ya no está en el VC %s.",
                    req.user_id,
                    req.voice_channel_id,
                )
                return

        cfg = await self._get_guild_config(req.guild_id)
        read_emojis = bool(cfg["read_emojis"])
        announce_media = bool(cfg["announce_media"])
        threshold = int(cfg["speaker_repeat_threshold"])

        # Primero validar que el mensaje realmente tenga contenido legible antes de avanzar el umbral.
        preview_text = prepare_tts_message(
            req.raw_text,
            has_attachments=req.has_attachments,
            has_stickers=req.has_stickers,
            read_emojis=read_emojis,
            announce_media=announce_media,
            speaker_name=None,
            max_chars=settings.tts_max_chars,
        )
        if not preview_text:
            return

        speaker_name: str | None = None
        if self._should_announce_speaker(req.guild_id, req.voice_channel_id, req.user_id, threshold):
            speaker_name = clean_speaker_name(
                req.speaker_display_name,
                fallback=req.speaker_fallback_name,
            )

        final_text = prepare_tts_message(
            req.raw_text,
            has_attachments=req.has_attachments,
            has_stickers=req.has_stickers,
            read_emojis=read_emojis,
            announce_media=announce_media,
            speaker_name=speaker_name,
            max_chars=settings.tts_max_chars,
        )
        if not final_text:
            return

        chunks = split_text_chunks(final_text, max_chunk_chars=220)
        if not chunks:
            return

        try:
            created_paths = await synthesize_chunks(chunks, req.voice, settings.tts_cache_dir)
        except Exception as exc:
            logger.error("Error sintetizando TTS con edge-tts (%s): %s", req.voice, exc)
            return

        path_strs = [str(p) for p in created_paths]
        try:
            target_vc = guild.get_channel(req.voice_channel_id)
            if not isinstance(target_vc, (discord.VoiceChannel, discord.StageChannel)):
                return

            player = _get_chiyo_player(guild)
            music_active_same_vc = (
                player is not None
                and player.channel.id == target_vc.id
                and player.playing
                and not player.paused
            )
            chiyo_occupied_other_vc = (
                player is not None
                and player.channel.id != target_vc.id
                and (
                    player.playing
                    or player.current is not None
                    or bool(_human_members_in(player.channel))
                )
            )

            # Caso 1: Música activa en el mismo VC -> Osaka con ducking si cabe/está libre;
            # si el canal está lleno u Osaka no está disponible, Chiyo pausa/reanuda vía Lavalink.
            if music_active_same_vc:
                if await self._is_osaka_available(guild, target_vc):
                    ok = await self._play_via_osaka(req, path_strs, duck_player=player)
                    if ok:
                        return
                await self._play_via_lavalink_local(guild, req, path_strs)
                return

            # Caso 2: Chiyo está ocupada en VC1 -> enviar a Osaka a VC2 sin molestar a Chiyo.
            if chiyo_occupied_other_vc:
                if await self._is_osaka_available(guild, target_vc):
                    ok = await self._play_via_osaka(req, path_strs, duck_player=None)
                    if ok:
                        return
                logger.info(
                    "Omitiendo TTS en VC '%s': Chiyo ocupada en otro VC y Osaka no está disponible o el canal está lleno.",
                    target_vc.name,
                )
                return

            # Caso 3: Chiyo libre (o ya en target_vc sin música activa) -> Chiyo maneja el TTS.
            await self._play_via_lavalink_local(guild, req, path_strs)
        finally:
            cleanup_files(created_paths)

    # ------------------------------------------------------------------
    # Eventos de Wavelink, estado de voz y mensajes automáticos
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer) or not player.tts_mode:
            return
        if not player.matches_active_tts(payload.track):
            return
        player.active_tts_filename = None
        player.tts_track_done_event.set()

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self,
        payload: wavelink.TrackExceptionEventPayload,
    ) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer) or not player.tts_mode:
            return
        if not player.matches_active_tts(payload.track):
            return
        player.active_tts_filename = None
        player.tts_track_done_event.set()

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if self.bot.user is not None and member.id == self.bot.user.id:
            if after.channel is None and before.channel is not None:
                self._speaker_states.pop((member.guild.id, before.channel.id), None)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or message.guild is None:
            return
        if not isinstance(message.author, discord.Member):
            return
        if message.content.startswith(("!", "/")):
            return

        auto_channels = await self._get_auto_channels(message.guild.id)
        if message.channel.id not in auto_channels:
            return

        user_vc = message.author.voice.channel if message.author.voice else None
        if not _is_valid_voice_channel(message.guild, user_vc):
            return
        assert user_vc is not None

        has_attachments = bool(message.attachments)
        has_stickers = bool(message.stickers)
        raw_text = message.clean_content or ""

        if not raw_text.strip() and not has_attachments and not has_stickers:
            return

        # Evitar encolar ruido innecesario si la config actual lo descarta por completo.
        cfg = await self._get_guild_config(message.guild.id)
        if not prepare_tts_message(
            raw_text,
            has_attachments=has_attachments,
            has_stickers=has_stickers,
            read_emojis=bool(cfg["read_emojis"]),
            announce_media=bool(cfg["announce_media"]),
            speaker_name=None,
            max_chars=settings.tts_max_chars,
        ):
            return

        voice = await self._resolve_voice(message.guild.id, message.author.id)
        self._enqueue(
            TTSRequest(
                guild_id=message.guild.id,
                voice_channel_id=user_vc.id,
                text_channel_id=message.channel.id,
                user_id=message.author.id,
                speaker_display_name=message.author.display_name,
                speaker_fallback_name=message.author.name,
                raw_text=raw_text,
                has_attachments=has_attachments,
                has_stickers=has_stickers,
                voice=voice,
            )
        )

    # ------------------------------------------------------------------
    # Comandos Slash
    # ------------------------------------------------------------------

    @app_commands.command(
        name="tts",
        description="Lee tu mensaje en el canal de voz donde estés conectado.",
    )
    @app_commands.describe(texto="Texto que quieres que Chiyo-Chan / Osaka lean en voz.")
    async def tts_cmd(self, interaction: discord.Interaction, texto: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        vc = interaction.user.voice.channel if interaction.user.voice else None
        if not _is_valid_voice_channel(interaction.guild, vc):
            await interaction.response.send_message(
                "⚠️ Primero conéctate a un canal de voz válido para usar `/tts`.",
                ephemeral=True,
            )
            return
        assert vc is not None

        cfg = await self._get_guild_config(interaction.guild.id)
        if not prepare_tts_message(
            texto,
            read_emojis=bool(cfg["read_emojis"]),
            announce_media=bool(cfg["announce_media"]),
            speaker_name=None,
            max_chars=settings.tts_max_chars,
        ):
            await interaction.response.send_message(
                "⚠️ No quedó texto legible para leer con la configuración actual.",
                ephemeral=True,
            )
            return

        voice = await self._resolve_voice(interaction.guild.id, interaction.user.id)
        pos = self._enqueue(
            TTSRequest(
                guild_id=interaction.guild.id,
                voice_channel_id=vc.id,
                text_channel_id=interaction.channel_id or 0,
                user_id=interaction.user.id,
                speaker_display_name=interaction.user.display_name,
                speaker_fallback_name=interaction.user.name,
                raw_text=texto,
                has_attachments=False,
                has_stickers=False,
                voice=voice,
            )
        )
        if pos is None:
            await interaction.response.send_message(
                f"⚠️ La cola de TTS en {vc.mention} está llena (máximo **{settings.tts_max_queue_size}** en espera). "
                "Intenta de nuevo en unos segundos.",
                ephemeral=True,
            )
            return
        queue_note = f" (posición #{pos} en cola)" if pos > 1 else ""
        await interaction.response.send_message(
            f"🗣️ Encolado para {vc.mention} con `{voice}`{queue_note}.",
            ephemeral=True,
        )

    @app_commands.command(
        name="tts-voz",
        description="Elige y guarda tu voz personal para TTS (edge-tts).",
    )
    @app_commands.describe(voz="Voz neuronal que quieres usar en TTS.")
    @app_commands.autocomplete(voz=_voice_autocomplete)
    async def tts_voice_cmd(self, interaction: discord.Interaction, voz: str) -> None:
        if not is_valid_voice(voz):
            await interaction.response.send_message(
                f"⚠️ Voz inválida: `{voz}`. Usa las sugerencias del autocomplete.",
                ephemeral=True,
            )
            return

        await self.bot.db.set_user_tts_voice(  # type: ignore[attr-defined]
            interaction.user.id,
            voz,
            settings.now().isoformat(),
        )
        await interaction.response.send_message(
            f"✅ Tu voz personal de TTS quedó guardada como **{voice_label(voz)}** (`{voz}`).",
            ephemeral=True,
        )

    @app_commands.command(
        name="tts-voz-global",
        description="Define la voz de TTS por defecto para todo el servidor (Admin).",
    )
    @app_commands.describe(voz="Voz neuronal por defecto del servidor.")
    @app_commands.autocomplete(voz=_voice_autocomplete)
    async def tts_guild_voice_cmd(self, interaction: discord.Interaction, voz: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro del servidor.",
                ephemeral=True,
            )
            return
        if not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Necesitas permisos de **Administrador** o **Administrar servidor**.",
                ephemeral=True,
            )
            return
        if not is_valid_voice(voz):
            await interaction.response.send_message(
                f"⚠️ Voz inválida: `{voz}`. Usa las sugerencias del autocomplete.",
                ephemeral=True,
            )
            return

        await self.bot.db.update_guild_tts_config(  # type: ignore[attr-defined]
            interaction.guild.id,
            default_voice=voz,
            updated_at=settings.now().isoformat(),
            fallback_voice=settings.tts_default_voice,
            fallback_threshold=settings.tts_speaker_repeat_threshold,
        )
        await interaction.response.send_message(
            f"✅ Voz global del servidor actualizada a **{voice_label(voz)}** (`{voz}`).",
        )

    @app_commands.command(
        name="tts-config",
        description="Consulta o ajusta las opciones de TTS del servidor.",
    )
    @app_commands.describe(
        leer_emojis="Leer nombres de emojis (sin los `:`).",
        avisar_multimedia="Anunciar cuando alguien envía imágenes, GIFs, videos o stickers.",
        umbral_nombre="Cada cuántos mensajes seguidos del mismo usuario repetir su apodo (1–20).",
    )
    async def tts_config_cmd(
        self,
        interaction: discord.Interaction,
        leer_emojis: bool | None = None,
        avisar_multimedia: bool | None = None,
        umbral_nombre: app_commands.Range[int, 1, 20] | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro del servidor.",
                ephemeral=True,
            )
            return

        updating = any(val is not None for val in (leer_emojis, avisar_multimedia, umbral_nombre))
        if updating and not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Necesitas permisos de **Administrador** o **Administrar servidor** para cambiar ajustes.",
                ephemeral=True,
            )
            return

        db = self.bot.db  # type: ignore[attr-defined]
        if updating:
            cfg = await db.update_guild_tts_config(
                interaction.guild.id,
                read_emojis=leer_emojis,
                announce_media=avisar_multimedia,
                speaker_repeat_threshold=umbral_nombre,
                updated_at=settings.now().isoformat(),
                fallback_voice=settings.tts_default_voice,
                fallback_threshold=settings.tts_speaker_repeat_threshold,
            )
        else:
            cfg = await self._get_guild_config(interaction.guild.id)

        channel_ids = sorted(await self._get_auto_channels(interaction.guild.id))
        channels_text = ", ".join(f"<#{cid}>" for cid in channel_ids) if channel_ids else "Ninguno"
        mins_idle = max(1, settings.tts_inactivity_seconds // 60)

        embed = discord.Embed(
            title="⚙️ Configuración TTS — La Pingüina",
            color=discord.Color.from_rgb(244, 162, 97),
        )
        embed.add_field(
            name="Voz global",
            value=f"{voice_label(cfg['default_voice'])}\n(`{cfg['default_voice']}`)",
            inline=True,
        )
        embed.add_field(
            name="Leer emojis",
            value="✅ Activado" if cfg["read_emojis"] else "❌ Desactivado",
            inline=True,
        )
        embed.add_field(
            name="Avisar multimedia",
            value="✅ Activado" if cfg["announce_media"] else "❌ Desactivado",
            inline=True,
        )
        embed.add_field(
            name="Umbral de apodo",
            value=f"Cada **{cfg['speaker_repeat_threshold']}** mensaje(s) seguidos del mismo usuario (o si cambia / hay silencio)",
            inline=False,
        )
        embed.add_field(
            name="Canales automáticos",
            value=channels_text,
            inline=False,
        )
        embed.set_footer(
            text=(
                f"Inactividad TTS: {mins_idle} min • "
                f"Cola máx: {settings.tts_max_queue_size} • "
                "Ajustes guardados en SQLite"
            )
        )

        await interaction.response.send_message(
            embed=embed,
            ephemeral=not updating,
        )

    @app_commands.command(
        name="tts-canal",
        description="Administra los canales de texto automáticos para TTS.",
    )
    @app_commands.describe(
        accion="Acción a realizar (agregar, quitar o listar).",
        canal="Canal de texto (si se omite, usa el canal actual).",
    )
    @app_commands.choices(
        accion=[
            app_commands.Choice(name="agregar", value="agregar"),
            app_commands.Choice(name="quitar", value="quitar"),
            app_commands.Choice(name="listar", value="listar"),
        ]
    )
    async def tts_channel_cmd(
        self,
        interaction: discord.Interaction,
        accion: app_commands.Choice[str],
        canal: discord.TextChannel | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro del servidor.",
                ephemeral=True,
            )
            return

        db = self.bot.db  # type: ignore[attr-defined]
        guild_id = interaction.guild.id

        if accion.value == "listar":
            channel_ids = sorted(await self._get_auto_channels(guild_id))
            if not channel_ids:
                await interaction.response.send_message(
                    "ℹ️ No hay canales de texto vinculados para TTS automático.",
                    ephemeral=True,
                )
                return
            mentions = ", ".join(f"<#{cid}>" for cid in channel_ids)
            await interaction.response.send_message(
                f"🗣️ Canales TTS automáticos: {mentions}",
                ephemeral=True,
            )
            return

        if not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Necesitas permisos de **Administrador** o **Administrar servidor**.",
                ephemeral=True,
            )
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message(
                "⚠️ Indica un canal de texto válido.",
                ephemeral=True,
            )
            return

        auto_set = await self._get_auto_channels(guild_id)
        if accion.value == "agregar":
            inserted = await db.add_tts_channel(
                guild_id,
                target.id,
                interaction.user.id,
                settings.now().isoformat(),
            )
            auto_set.add(target.id)
            if inserted:
                await interaction.response.send_message(
                    f"✅ {target.mention} ahora leerá automáticamente mensajes TTS de usuarios en voz."
                )
            else:
                await interaction.response.send_message(
                    f"ℹ️ {target.mention} ya estaba vinculado como canal TTS.",
                    ephemeral=True,
                )
        else:
            removed = await db.remove_tts_channel(guild_id, target.id)
            auto_set.discard(target.id)
            if removed:
                await interaction.response.send_message(
                    f"🗑️ {target.mention} fue quitado de los canales TTS automáticos."
                )
            else:
                await interaction.response.send_message(
                    f"ℹ️ {target.mention} no estaba vinculado como canal TTS.",
                    ephemeral=True,
                )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TTSCog(bot))
