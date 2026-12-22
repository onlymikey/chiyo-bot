from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import discord
import wavelink
from discord.ext import commands, tasks

from config import settings
from utils.audio import ChiyoPlayer

logger = logging.getLogger(__name__)


def _human_members_in(channel: discord.abc.GuildChannel | None) -> list[discord.Member]:
    if channel is None or not hasattr(channel, "members"):
        return []
    return [m for m in channel.members if not m.bot]


def _is_lavalink_ready() -> bool:
    return any(node.status == wavelink.NodeStatus.CONNECTED for node in wavelink.Pool.nodes.values())


def _get_osaka_player(guild: discord.Guild | None) -> ChiyoPlayer | None:
    if guild is None:
        return None
    vc = guild.voice_client
    if isinstance(vc, ChiyoPlayer) and vc.connected:
        return vc
    return None


class OsakaTTSCog(commands.Cog):
    """Cog de voz secundario para Osaka: reproduce TTS vía Lavalink v4 (soporte DAVE E2EE)."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._busy_channel_id: int | None = None
        self._idle_tasks: dict[int, asyncio.Task[None]] = {}
        self._processing: bool = False
        self._health_failures: int = 0

    async def cog_load(self) -> None:
        now = settings.now()
        cutoff = (now - timedelta(minutes=2)).isoformat()
        try:
            stale = await self.bot.db.fail_stale_tts_jobs(cutoff, now.isoformat())  # type: ignore[attr-defined]
            if stale:
                logger.info("Marcados %d jobs TTS expirados al iniciar Osaka.", stale)
        except Exception as exc:
            logger.warning("No se pudieron limpiar jobs TTS viejos: %s", exc)

        if not self._heartbeat_loop.is_running():
            self._heartbeat_loop.start()
        if not self._job_poller.is_running():
            self._job_poller.start()
        if not self._lavalink_watchdog.is_running():
            self._lavalink_watchdog.start()

    async def cog_unload(self) -> None:
        if self._job_poller.is_running():
            self._job_poller.cancel()
        if self._heartbeat_loop.is_running():
            self._heartbeat_loop.cancel()
        if self._lavalink_watchdog.is_running():
            self._lavalink_watchdog.cancel()

        for task in self._idle_tasks.values():
            task.cancel()
        self._idle_tasks.clear()

        for vc in list(self.bot.voice_clients):
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass

        await self._update_presence_meta("offline")

    def _current_status(self) -> str:
        if self._busy_channel_id is not None:
            return f"busy:{self._busy_channel_id}"
        for guild in self.bot.guilds:
            player = _get_osaka_player(guild)
            if player is not None and player.playing:
                return f"busy:{player.channel.id}"
        return "idle"

    async def _update_presence_meta(self, status: str) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return
        now_iso = settings.now().isoformat()
        try:
            await db.set_meta("osaka_heartbeat", now_iso, now_iso)
            await db.set_meta("osaka_status", status, now_iso)
            if self.bot.user is not None:
                await db.set_meta("osaka_user_id", str(self.bot.user.id), now_iso)
        except Exception as exc:
            logger.warning("No se pudo actualizar heartbeat de Osaka: %s", exc)

    def _cancel_idle_timer(self, guild_id: int) -> None:
        task = self._idle_tasks.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _reset_idle_timer(self, guild_id: int) -> None:
        self._cancel_idle_timer(guild_id)
        self._idle_tasks[guild_id] = asyncio.create_task(self._idle_disconnect(guild_id))

    async def _idle_disconnect(self, guild_id: int) -> None:
        try:
            await asyncio.sleep(settings.tts_osaka_idle_seconds)
        except asyncio.CancelledError:
            return
        finally:
            self._idle_tasks.pop(guild_id, None)

        if self._processing:
            self._reset_idle_timer(guild_id)
            return

        guild = self.bot.get_guild(guild_id)
        player = _get_osaka_player(guild)
        if player is not None and not player.playing:
            try:
                await player.disconnect()
                logger.info(
                    "Osaka se desconectó por inactividad de guild %s tras %ds.",
                    guild_id,
                    settings.tts_osaka_idle_seconds,
                )
            except Exception:
                pass
            await self._update_presence_meta("idle")

    @tasks.loop(seconds=30)
    async def _lavalink_watchdog(self) -> None:
        if getattr(self.bot, "_closing", False):
            return
        lock = getattr(self.bot, "_lavalink_lock", None)
        if lock is not None and lock.locked():
            return

        connected_nodes = [
            n for n in wavelink.Pool.nodes.values() if n.status == wavelink.NodeStatus.CONNECTED
        ]
        if not connected_nodes:
            self.bot.schedule_lavalink_reconnect("osaka_watchdog_disconnected")  # type: ignore[attr-defined]
            return

        node = connected_nodes[0]
        try:
            await asyncio.wait_for(node.fetch_players(), timeout=5.0)
            self._health_failures = 0
        except wavelink.LavalinkException as exc:
            if exc.status == 404:
                self._health_failures = 0
                logger.warning("Watchdog Osaka: sesión Lavalink expirada (404); reconectando...")
                await self.bot.reconnect_lavalink("osaka_watchdog_stale_404")  # type: ignore[attr-defined]
                return
            self._health_failures += 1
        except (TimeoutError, wavelink.NodeException, OSError):
            self._health_failures += 1

        if self._health_failures >= 2:
            self._health_failures = 0
            self.bot.schedule_lavalink_reconnect("osaka_watchdog_unreachable")  # type: ignore[attr-defined]

    @_lavalink_watchdog.before_loop
    async def _before_watchdog(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=15)
    async def _heartbeat_loop(self) -> None:
        await self._update_presence_meta(self._current_status())

    @_heartbeat_loop.before_loop
    async def _before_heartbeat(self) -> None:
        await self.bot.wait_until_ready()
        await self._update_presence_meta("idle")

    @tasks.loop(seconds=0.25)
    async def _job_poller(self) -> None:
        if self._processing:
            return
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        job = await db.claim_next_tts_job(settings.now().isoformat())
        if job is None:
            return

        self._processing = True
        try:
            await self._execute_job(job)
        finally:
            self._processing = False
            self._busy_channel_id = None
            await self._update_presence_meta("idle")

    @_job_poller.before_loop
    async def _before_poller(self) -> None:
        await self.bot.wait_until_ready()

    async def _ensure_connected_player(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel,
    ) -> tuple[ChiyoPlayer, bool]:
        player = _get_osaka_player(guild)
        freshly_connected = False
        if player is None:
            player = await channel.connect(cls=ChiyoPlayer, self_deaf=True)
            freshly_connected = True
        elif player.channel.id != channel.id:
            await player.move_to(channel)
            freshly_connected = True

        player.autoplay = wavelink.AutoPlayMode.disabled
        player.tts_mode = True
        player.inactive_timeout = settings.tts_osaka_idle_seconds
        return player, freshly_connected

    async def _play_clips_via_lavalink(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel,
        file_paths: list[str],
    ) -> None:
        player, freshly_connected = await self._ensure_connected_player(guild, channel)
        if freshly_connected:
            # Pequeña espera para evitar que se corte la primera sílaba al entrar al VC.
            await asyncio.sleep(0.35)

        for raw_path in file_paths:
            audio_path = Path(raw_path)
            if not audio_path.exists():
                logger.warning("Osaka no encontró archivo TTS: %s", audio_path)
                continue

            tracks = await wavelink.Playable.search(str(audio_path), source=None)
            if not tracks:
                logger.warning("Lavalink (Osaka) no encontró el archivo local: %s", audio_path)
                continue

            clip = tracks[0]
            player.active_tts_filename = audio_path.name
            player.tts_track_done_event.clear()
            await player.play(clip, volume=100)
            try:
                await asyncio.wait_for(player.tts_track_done_event.wait(), timeout=35.0)
            finally:
                player.active_tts_filename = None

    async def _execute_job(self, job: dict[str, Any]) -> None:
        db = self.bot.db  # type: ignore[attr-defined]
        job_id = int(job["id"])
        guild_id = int(job["guild_id"])
        vc_id = int(job["voice_channel_id"])
        file_paths: list[str] = list(job["file_paths"])

        guild = self.bot.get_guild(guild_id)
        channel = guild.get_channel(vc_id) if guild is not None else None
        if guild is None or not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error="Canal de voz no encontrado",
            )
            return

        if not _is_lavalink_ready():
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error="Lavalink aún no está conectado en Osaka",
            )
            return

        existing_player = _get_osaka_player(guild)
        already_in_channel = existing_player is not None and existing_player.channel.id == channel.id
        if (
            not already_in_channel
            and isinstance(channel, discord.VoiceChannel)
            and channel.user_limit > 0
            and len(channel.members) >= channel.user_limit
        ):
            logger.info(
                "Osaka omite job #%d: canal '%s' está lleno (%d/%d).",
                job_id,
                channel.name,
                len(channel.members),
                channel.user_limit,
            )
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error="Canal de voz lleno",
            )
            return

        me = guild.me
        if me is not None:
            perms = channel.permissions_for(me)
            if not perms.view_channel or not perms.connect or not perms.speak:
                await db.update_tts_job(
                    job_id,
                    "failed",
                    settings.now().isoformat(),
                    error="Osaka sin permisos de voz en el canal",
                )
                return

        self._cancel_idle_timer(guild_id)
        self._busy_channel_id = vc_id
        await self._update_presence_meta(f"busy:{vc_id}")

        try:
            try:
                await self._play_clips_via_lavalink(guild, channel, file_paths)
            except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException) as exc:
                is_recoverable = (
                    (isinstance(exc, wavelink.LavalinkException) and exc.status == 404)
                    or isinstance(exc, wavelink.ChannelTimeoutException)
                )
                if not is_recoverable:
                    raise
                logger.warning("Osaka: sesión Lavalink vencida en job #%d; reconectando y reintentando...", job_id)
                ok = await asyncio.wait_for(
                    self.bot.reconnect_lavalink("osaka_job_recovery"),  # type: ignore[attr-defined]
                    timeout=12.0,
                )
                if not ok:
                    raise
                await self._play_clips_via_lavalink(guild, channel, file_paths)

            await db.update_tts_job(job_id, "done", settings.now().isoformat())
            logger.info("Osaka completó TTS job #%d en VC '%s' vía Lavalink v4.", job_id, channel.name)
            self._reset_idle_timer(guild_id)
        except Exception as exc:
            logger.error("Osaka falló en TTS job #%d: %s", job_id, exc)
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error=str(exc)[:240],
            )
            self._reset_idle_timer(guild_id)

    # ------------------------------------------------------------------
    # Eventos Wavelink y presencia en canal de voz
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload) -> None:
        self._health_failures = 0
        logger.info(
            "Nodo Lavalink (Osaka) listo: %s (resumed=%s, session=%s)",
            payload.node.identifier,
            payload.resumed,
            payload.session_id,
        )

    @commands.Cog.listener()
    async def on_wavelink_node_closed(
        self,
        node: wavelink.Node,
        disconnected: list[wavelink.Player],
    ) -> None:
        if getattr(self.bot, "_closing", False):
            return
        logger.warning("Nodo Lavalink (Osaka) cerrado (%s); programando reconexión...", node.identifier)
        self.bot.schedule_lavalink_reconnect("osaka_node_closed")  # type: ignore[attr-defined]

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer):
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
        if not isinstance(player, ChiyoPlayer):
            return
        if not player.matches_active_tts(payload.track):
            return
        logger.error("Osaka: error reproduciendo clip TTS: %s", payload.exception)
        player.active_tts_filename = None
        player.tts_track_done_event.set()

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        if not isinstance(player, ChiyoPlayer):
            return
        if self._processing:
            return
        try:
            await player.disconnect()
            logger.info("Osaka se desconectó por inactividad de Lavalink en guild %s.", player.guild.id)
        except Exception:
            pass
        await self._update_presence_meta("idle")

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot:
            return
        guild = member.guild
        player = _get_osaka_player(guild)
        if player is None or player.playing or self._processing:
            return
        if before.channel == player.channel and not _human_members_in(player.channel):
            self._cancel_idle_timer(guild.id)
            try:
                await player.disconnect()
                logger.info("Osaka salió de '%s' al quedarse sola.", player.channel.name)
            except Exception:
                pass
            await self._update_presence_meta("idle")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(OsakaTTSCog(bot))
