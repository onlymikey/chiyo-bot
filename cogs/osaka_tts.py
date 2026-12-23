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
from utils.music_helpers import (
    OSAKA_MUSIC_COLOR,
    attach_requester_dict,
    build_now_playing_embed,
    get_chiyo_player,
    human_members_in,
    is_lavalink_ready,
    is_spotify_url,
    is_vc_full_for,
    loop_mode_label,
    search_tracks,
    serialize_track,
    try_soundcloud_fallback,
)

logger = logging.getLogger(__name__)


class OsakaNowPlayingView(discord.ui.View):
    """Controles interactivos nativos de Osaka para su propio mensaje de Now Playing (VC #2)."""

    def __init__(self, cog: OsakaTTSCog, paused: bool = False) -> None:
        super().__init__(timeout=900)
        self.cog = cog
        self.message: discord.Message | None = None
        self._sync_pause_button(paused)

    def _sync_pause_button(self, paused: bool) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.custom_id == "osaka_music_pause":
                child.label = "Reanudar" if paused else "Pausa"
                child.emoji = "▶️" if paused else "⏸️"
                child.style = discord.ButtonStyle.success if paused else discord.ButtonStyle.primary

    def disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    async def _validate(self, interaction: discord.Interaction) -> ChiyoPlayer | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "Estos controles solo funcionan dentro del servidor.",
                ephemeral=True,
            )
            return None
        player = get_chiyo_player(interaction.guild)
        if player is None:
            self.disable_all()
            await interaction.response.edit_message(view=self)
            await interaction.followup.send("Osaka ya no está en ningún canal de voz.", ephemeral=True)
            return None
        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None or user_vc.id != player.channel.id:
            await interaction.response.send_message(
                f"Debes estar en {player.channel.mention} para controlar a Osaka.",
                ephemeral=True,
            )
            return None
        return player

    @discord.ui.button(
        label="Pausa",
        emoji="⏸️",
        style=discord.ButtonStyle.primary,
        custom_id="osaka_music_pause",
    )
    async def toggle_pause(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate(interaction)
        if player is None or player.current is None:
            return
        try:
            new_state = not player.paused
            await player.pause(new_state)
            self._sync_pause_button(new_state)
            await interaction.response.edit_message(
                embed=build_now_playing_embed(
                    player,
                    player.current,
                    bot_label="Osaka",
                    color=OSAKA_MUSIC_COLOR,
                ),
                view=self,
            )
        except (wavelink.LavalinkException, wavelink.NodeException):
            await interaction.response.send_message(
                "⏳ Lavalink se está reconectando. Intenta de nuevo en unos segundos.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Skip",
        emoji="⏭️",
        style=discord.ButtonStyle.secondary,
        custom_id="osaka_music_skip",
    )
    async def skip_track(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate(interaction)
        if player is None or player.current is None:
            return
        skipped = player.current.title
        try:
            await player.skip(force=True)
            await interaction.response.send_message(
                f"⏭️ **{interaction.user.display_name}** saltó **{skipped}** (Osaka)."
            )
        except (wavelink.LavalinkException, wavelink.NodeException):
            await interaction.response.send_message(
                "⏳ Lavalink se está reconectando. Intenta de nuevo en unos segundos.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="Stop",
        emoji="⏹️",
        style=discord.ButtonStyle.danger,
        custom_id="osaka_music_stop",
    )
    async def stop_playback(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate(interaction)
        if player is None:
            return
        current = player.current
        self.disable_all()
        if current is not None:
            await interaction.response.edit_message(
                embed=build_now_playing_embed(
                    player,
                    current,
                    stopped=True,
                    bot_label="Osaka",
                    color=OSAKA_MUSIC_COLOR,
                ),
                view=self,
            )
        else:
            await interaction.response.edit_message(view=self)
        await self.cog.stop_and_disconnect(player)
        await interaction.followup.send(
            f"⏹️ **{interaction.user.display_name}** detuvo a Osaka y limpió su cola."
        )

    @discord.ui.button(
        label="-10%",
        emoji="🔉",
        style=discord.ButtonStyle.secondary,
        custom_id="osaka_music_vol_down",
    )
    async def vol_down(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate(interaction)
        if player is None:
            return
        try:
            await player.set_user_volume(player.user_volume - 10)
            if player.current is not None:
                await interaction.response.edit_message(
                    embed=build_now_playing_embed(
                        player,
                        player.current,
                        bot_label="Osaka",
                        color=OSAKA_MUSIC_COLOR,
                    ),
                    view=self,
                )
            else:
                await interaction.response.send_message(
                    f"🔉 Volumen (Osaka): **{player.user_volume}%**",
                    ephemeral=True,
                )
        except (wavelink.LavalinkException, wavelink.NodeException):
            await interaction.response.send_message(
                "⏳ Lavalink se está reconectando.",
                ephemeral=True,
            )

    @discord.ui.button(
        label="+10%",
        emoji="🔊",
        style=discord.ButtonStyle.secondary,
        custom_id="osaka_music_vol_up",
    )
    async def vol_up(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate(interaction)
        if player is None:
            return
        try:
            await player.set_user_volume(player.user_volume + 10)
            if player.current is not None:
                await interaction.response.edit_message(
                    embed=build_now_playing_embed(
                        player,
                        player.current,
                        bot_label="Osaka",
                        color=OSAKA_MUSIC_COLOR,
                    ),
                    view=self,
                )
            else:
                await interaction.response.send_message(
                    f"🔊 Volumen (Osaka): **{player.user_volume}%**",
                    ephemeral=True,
                )
        except (wavelink.LavalinkException, wavelink.NodeException):
            await interaction.response.send_message(
                "⏳ Lavalink se está reconectando.",
                ephemeral=True,
            )

    async def on_timeout(self) -> None:
        self.disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class OsakaTTSCog(commands.Cog):
    """Worker secundario de Osaka: TTS + música en VC #2 vía Lavalink v4 (cero slash commands)."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._busy_channel_id: int | None = None
        self._idle_tasks: dict[int, asyncio.Task[None]] = {}
        self._alone_tasks: dict[int, asyncio.Task[None]] = {}
        self._processing_tts: bool = False
        self._processing_cmd: bool = False
        self._player_lock = asyncio.Lock()
        self._health_failures: int = 0

    async def cog_load(self) -> None:
        now = settings.now()
        cutoff = (now - timedelta(minutes=2)).isoformat()
        db = getattr(self.bot, "db", None)
        if db is not None and db.is_connected:
            try:
                stale_tts = await db.fail_stale_tts_jobs(cutoff, now.isoformat())
                stale_cmd = await db.fail_stale_osaka_commands(cutoff, now.isoformat())
                if stale_tts or stale_cmd:
                    logger.info(
                        "Limpiados al iniciar Osaka: %d jobs TTS, %d comandos expirados.",
                        stale_tts,
                        stale_cmd,
                    )
            except Exception as exc:
                logger.warning("No se pudieron limpiar registros viejos de Osaka: %s", exc)

        if not self._heartbeat_loop.is_running():
            self._heartbeat_loop.start()
        if not self._job_poller.is_running():
            self._job_poller.start()
        if not self._cmd_poller.is_running():
            self._cmd_poller.start()
        if not self._lavalink_watchdog.is_running():
            self._lavalink_watchdog.start()

    async def cog_unload(self) -> None:
        for loop_task in (
            self._cmd_poller,
            self._job_poller,
            self._heartbeat_loop,
            self._lavalink_watchdog,
        ):
            if loop_task.is_running():
                loop_task.cancel()

        for task in (*self._idle_tasks.values(), *self._alone_tasks.values()):
            task.cancel()
        self._idle_tasks.clear()
        self._alone_tasks.clear()

        for vc in list(self.bot.voice_clients):
            try:
                await vc.disconnect(force=True)
            except Exception:
                pass

        await self._update_presence_meta("offline", "")

    def _compute_status(self) -> tuple[str, str]:
        if self._busy_channel_id is not None:
            for guild in self.bot.guilds:
                player = get_chiyo_player(guild)
                if player is not None and player.channel.id == self._busy_channel_id:
                    if (player.playing or player.current is not None or not player.queue.is_empty) and not player.tts_mode:
                        return f"music:{player.channel.id}", str(player.channel.id)
            return f"busy:{self._busy_channel_id}", str(self._busy_channel_id)

        for guild in self.bot.guilds:
            player = get_chiyo_player(guild)
            if player is None:
                continue
            vc_id = player.channel.id
            if player.playing or player.current is not None or not player.queue.is_empty:
                return f"music:{vc_id}", str(vc_id)
            if human_members_in(player.channel):
                return f"busy:{vc_id}", str(vc_id)
            return "idle", str(vc_id)
        return "idle", ""

    async def _update_presence_meta(
        self,
        status: str | None = None,
        vc_id_str: str | None = None,
    ) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return
        if status is None or vc_id_str is None:
            computed_status, computed_vc = self._compute_status()
            status = status if status is not None else computed_status
            vc_id_str = vc_id_str if vc_id_str is not None else computed_vc

        now_iso = settings.now().isoformat()
        try:
            await db.set_meta("osaka_heartbeat", now_iso, now_iso)
            await db.set_meta("osaka_status", status, now_iso)
            await db.set_meta("osaka_voice_channel_id", vc_id_str, now_iso)
            if self.bot.user is not None:
                await db.set_meta("osaka_user_id", str(self.bot.user.id), now_iso)
        except Exception as exc:
            logger.warning("No se pudo actualizar heartbeat de Osaka: %s", exc)

    async def _disable_old_np(self, player: ChiyoPlayer) -> None:
        msg = player.now_playing_message
        if msg is None:
            return
        player.now_playing_message = None
        try:
            await msg.edit(view=None)
        except discord.HTTPException:
            pass

    def _cancel_timer(self, mapping: dict[int, asyncio.Task[None]], guild_id: int) -> None:
        task = mapping.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _reset_idle_timer(self, guild_id: int) -> None:
        self._cancel_timer(self._idle_tasks, guild_id)
        self._idle_tasks[guild_id] = asyncio.create_task(self._idle_disconnect(guild_id))

    def _start_alone_timer(self, guild_id: int, timeout: int) -> None:
        if guild_id in self._alone_tasks and not self._alone_tasks[guild_id].done():
            return
        self._alone_tasks[guild_id] = asyncio.create_task(self._alone_disconnect(guild_id, timeout))

    async def _idle_disconnect(self, guild_id: int) -> None:
        try:
            await asyncio.sleep(settings.tts_osaka_idle_seconds)
        except asyncio.CancelledError:
            return
        finally:
            self._idle_tasks.pop(guild_id, None)

        if self._processing_tts or self._processing_cmd:
            self._reset_idle_timer(guild_id)
            return

        guild = self.bot.get_guild(guild_id)
        player = get_chiyo_player(guild)
        if player is not None and not player.playing and player.current is None:
            await self.stop_and_disconnect(player)
            logger.info(
                "Osaka se desconectó por inactividad de guild %s tras %ds.",
                guild_id,
                settings.tts_osaka_idle_seconds,
            )

    async def _alone_disconnect(self, guild_id: int, timeout: int) -> None:
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            return
        finally:
            self._alone_tasks.pop(guild_id, None)

        guild = self.bot.get_guild(guild_id)
        player = get_chiyo_player(guild)
        if player is None or human_members_in(player.channel):
            return

        vc_name = getattr(player.channel, "name", "canal de voz")
        home = player.home_channel
        await self.stop_and_disconnect(player)
        logger.info("Osaka salió de '%s' al quedarse sola por %ds.", vc_name, timeout)
        if home is not None:
            try:
                await home.send(f"👋 Osaka se desconectó de **{vc_name}** porque se quedó sola.")
            except discord.HTTPException:
                pass

    async def stop_and_disconnect(self, player: ChiyoPlayer) -> None:
        guild_id = player.guild.id
        self._cancel_timer(self._idle_tasks, guild_id)
        self._cancel_timer(self._alone_tasks, guild_id)
        player.queue.clear()
        player.queue.mode = wavelink.QueueMode.normal
        player.tts_mode = False
        player.active_tts_filename = None
        await self._disable_old_np(player)
        try:
            if player.connected:
                await player.disconnect()
        except Exception as exc:
            logger.warning("Osaka: error desconectando player en guild %s: %s", guild_id, exc)
        await self._update_presence_meta("idle", "")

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
        await self._update_presence_meta()

    @_heartbeat_loop.before_loop
    async def _before_heartbeat(self) -> None:
        await self.bot.wait_until_ready()
        await self._update_presence_meta()

    @tasks.loop(seconds=0.2)
    async def _cmd_poller(self) -> None:
        if self._processing_cmd:
            return
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        cmd = await db.claim_next_osaka_command(settings.now().isoformat())
        if cmd is None:
            return

        self._processing_cmd = True
        try:
            async with self._player_lock:
                await self._execute_osaka_command(cmd)
        finally:
            self._processing_cmd = False
            await self._update_presence_meta()

    @_cmd_poller.before_loop
    async def _before_cmd_poller(self) -> None:
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=0.25)
    async def _job_poller(self) -> None:
        if self._processing_tts:
            return
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        job = await db.claim_next_tts_job(settings.now().isoformat())
        if job is None:
            return

        self._processing_tts = True
        try:
            async with self._player_lock:
                await self._execute_tts_job(job)
        finally:
            self._processing_tts = False
            self._busy_channel_id = None
            await self._update_presence_meta()

    @_job_poller.before_loop
    async def _before_poller(self) -> None:
        await self.bot.wait_until_ready()

    async def _ensure_player(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel,
        *,
        for_music: bool,
        text_channel: discord.abc.Messageable | None = None,
    ) -> tuple[ChiyoPlayer, bool]:
        player = get_chiyo_player(guild)
        freshly_connected = False

        if player is None:
            if is_vc_full_for(channel, self.bot.user.id if self.bot.user else None):
                raise RuntimeError(f"El canal **{channel.name}** está lleno.")
            me = guild.me
            if me is not None:
                perms = channel.permissions_for(me)
                if not perms.view_channel or not perms.connect or not perms.speak:
                    raise RuntimeError(f"Osaka no tiene permisos de voz en **{channel.name}**.")
            player = await channel.connect(cls=ChiyoPlayer, self_deaf=True)
            player.user_volume = settings.music_default_volume
            await player.set_volume(player.user_volume)
            freshly_connected = True
        elif player.channel.id != channel.id:
            if player.playing or player.current is not None or human_members_in(player.channel):
                raise RuntimeError(f"Osaka ya está ocupada en **{player.channel.name}**.")
            await player.move_to(channel)
            freshly_connected = True

        if text_channel is not None:
            player.home_channel = text_channel
        if for_music:
            player.autoplay = wavelink.AutoPlayMode.partial
            player.inactive_timeout = settings.music_inactivity_seconds
            player.tts_mode = False
        else:
            if not player.playing and player.current is None:
                player.autoplay = wavelink.AutoPlayMode.disabled
                player.inactive_timeout = settings.tts_osaka_idle_seconds
        return player, freshly_connected

    async def _ensure_player_with_recovery(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel,
        *,
        for_music: bool,
        text_channel: discord.abc.Messageable | None = None,
    ) -> tuple[ChiyoPlayer, bool]:
        try:
            return await self._ensure_player(
                guild,
                channel,
                for_music=for_music,
                text_channel=text_channel,
            )
        except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException) as exc:
            is_recoverable = (
                (isinstance(exc, wavelink.LavalinkException) and exc.status == 404)
                or isinstance(exc, wavelink.ChannelTimeoutException)
            )
            if not is_recoverable:
                raise
            logger.warning("Osaka: sesión Lavalink vencida al conectar; reconectando y reintentando...")
            ok = await asyncio.wait_for(
                self.bot.reconnect_lavalink("osaka_connect_recovery"),  # type: ignore[attr-defined]
                timeout=12.0,
            )
            if not ok:
                raise
            return await self._ensure_player(
                guild,
                channel,
                for_music=for_music,
                text_channel=text_channel,
            )

    # ------------------------------------------------------------------
    # Comandos delegados desde Chiyo-Chan (VC #2) vía osaka_commands
    # ------------------------------------------------------------------

    async def _execute_osaka_command(self, cmd: dict[str, Any]) -> None:
        db = self.bot.db  # type: ignore[attr-defined]
        cmd_id = int(cmd["id"])
        guild_id = int(cmd["guild_id"])
        vc_id = int(cmd["voice_channel_id"])
        tc_id = int(cmd["text_channel_id"])
        action = str(cmd["action"])
        payload: dict[str, Any] = dict(cmd.get("payload") or {})

        guild = self.bot.get_guild(guild_id)
        if guild is None:
            await db.complete_osaka_command(
                cmd_id,
                "failed",
                {"ok": False, "message": "Servidor no encontrado en Osaka."},
                settings.now().isoformat(),
            )
            return

        target_vc = guild.get_channel(vc_id) if vc_id else None
        text_ch = guild.get_channel(tc_id) if tc_id else None
        if not isinstance(text_ch, discord.abc.Messageable):
            text_ch = None

        try:
            if action in ("disconnect", "stop"):
                player = get_chiyo_player(guild)
                if player is None:
                    result = {"ok": True, "message": "Osaka no estaba conectada."}
                elif vc_id and player.channel.id != vc_id:
                    result = {"ok": False, "message": f"Osaka está en <#{player.channel.id}>."}
                else:
                    await self.stop_and_disconnect(player)
                    result = {
                        "ok": True,
                        "message": "⏹️ Osaka detuvo la reproducción, limpió su cola y salió del canal.",
                    }
                await db.complete_osaka_command(cmd_id, "done", result, settings.now().isoformat())
                return

            if not is_lavalink_ready():
                await db.complete_osaka_command(
                    cmd_id,
                    "failed",
                    {"ok": False, "message": "⏳ Lavalink (Osaka) se está reconectando."},
                    settings.now().isoformat(),
                )
                return

            if action == "connect":
                if not isinstance(target_vc, (discord.VoiceChannel, discord.StageChannel)):
                    raise RuntimeError("Canal de voz inválido.")
                player, _ = await self._ensure_player_with_recovery(
                    guild,
                    target_vc,
                    for_music=False,
                    text_channel=text_ch,
                )
                self._cancel_timer(self._alone_tasks, guild.id)
                self._reset_idle_timer(guild.id)
                await db.complete_osaka_command(
                    cmd_id,
                    "done",
                    {"ok": True, "message": f"🩷 **Osaka** se conectó a {target_vc.mention}."},
                    settings.now().isoformat(),
                )
                return

            if action == "play":
                if not isinstance(target_vc, (discord.VoiceChannel, discord.StageChannel)):
                    raise RuntimeError("Canal de voz inválido.")
                query = str(payload.get("query", "")).strip()
                req_id = payload.get("requester_id")
                req_name = str(payload.get("requester_name", "Usuario"))

                tracks = await search_tracks(query)
                if not tracks:
                    hint = (
                        " (Spotify aún no está habilitado; usa YouTube/SoundCloud)."
                        if is_spotify_url(query)
                        else ""
                    )
                    raise RuntimeError(f"No encontré resultados para `{query}`.{hint}")

                player, _ = await self._ensure_player_with_recovery(
                    guild,
                    target_vc,
                    for_music=True,
                    text_channel=text_ch,
                )
                self._cancel_timer(self._idle_tasks, guild.id)
                self._cancel_timer(self._alone_tasks, guild.id)

                if isinstance(tracks, wavelink.Playlist):
                    for t in tracks.tracks:
                        attach_requester_dict(t, req_id, req_name)
                    queued_tracks = list(tracks.tracks)
                    added = await player.queue.put_wait(tracks)
                    result = {
                        "ok": True,
                        "kind": "playlist",
                        "name": tracks.name,
                        "count": added,
                        "artwork": tracks.artwork or "",
                        "channel_id": target_vc.id,
                    }
                else:
                    track = tracks[0]
                    attach_requester_dict(track, req_id, req_name)
                    queued_tracks = [track]
                    was_active = player.playing or player.current is not None
                    await player.queue.put_wait(track)
                    result = {
                        "ok": True,
                        "kind": "queued" if was_active else "started",
                        "track": serialize_track(track),
                        "position": len(player.queue),
                        "channel_id": target_vc.id,
                    }

                if not player.playing and player.current is None and not player.queue.is_empty:
                    next_track = await player.queue.get_wait()
                    try:
                        await player.play(next_track, volume=player.user_volume)
                    except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException):
                        ok = await asyncio.wait_for(
                            self.bot.reconnect_lavalink("osaka_play_recovery"),  # type: ignore[attr-defined]
                            timeout=12.0,
                        )
                        if not ok:
                            raise
                        player, _ = await self._ensure_player(
                            guild,
                            target_vc,
                            for_music=True,
                            text_channel=text_ch,
                        )
                        for extra_t in queued_tracks[1:]:
                            await player.queue.put_wait(extra_t)
                        await player.play(next_track, volume=player.user_volume)

                await db.complete_osaka_command(cmd_id, "done", result, settings.now().isoformat())
                return

            player = get_chiyo_player(guild)
            if player is None:
                raise RuntimeError("Osaka no está reproduciendo música en ningún canal de voz.")
            if vc_id and player.channel.id != vc_id:
                raise RuntimeError(f"Osaka está en <#{player.channel.id}>.")

            if action == "skip":
                if player.current is None:
                    raise RuntimeError("Osaka no tiene ninguna canción sonando.")
                title = player.current.title
                await player.skip(force=True)
                result = {"ok": True, "message": f"⏭️ Saltada **{title}** (Osaka)."}
            elif action == "pause":
                if player.current is None:
                    raise RuntimeError("No hay ninguna canción sonando en Osaka.")
                if player.paused:
                    raise RuntimeError("La música de Osaka ya está en pausa.")
                await player.pause(True)
                result = {"ok": True, "message": "⏸️ Reproducción de Osaka en pausa."}
            elif action == "resume":
                if player.current is None:
                    raise RuntimeError("No hay ninguna canción pausada en Osaka.")
                if not player.paused:
                    raise RuntimeError("La música de Osaka no está en pausa.")
                await player.pause(False)
                result = {"ok": True, "message": "▶️ Reproducción de Osaka reanudada."}
            elif action == "volume":
                nivel = int(payload.get("level", settings.music_default_volume))
                applied = await player.set_user_volume(nivel)
                result = {"ok": True, "message": f"🔊 Volumen de Osaka ajustado a **{applied}%**."}
            elif action == "loop":
                mode_key = str(payload.get("mode", "off"))
                mapping = {
                    "off": wavelink.QueueMode.normal,
                    "track": wavelink.QueueMode.loop,
                    "queue": wavelink.QueueMode.loop_all,
                }
                player.queue.mode = mapping.get(mode_key, wavelink.QueueMode.normal)
                result = {
                    "ok": True,
                    "message": f"Modo de repetición (Osaka): **{loop_mode_label(player.queue.mode)}**.",
                }
            elif action == "nowplaying":
                if player.current is None:
                    raise RuntimeError("Osaka no tiene ninguna canción sonando ahora.")
                target_text = text_ch or player.home_channel
                if target_text is None:
                    raise RuntimeError("No encontré canal de texto para publicar Now Playing.")
                await self._disable_old_np(player)
                view = OsakaNowPlayingView(self, paused=player.paused)
                embed = build_now_playing_embed(
                    player,
                    player.current,
                    bot_label="Osaka",
                    color=OSAKA_MUSIC_COLOR,
                )
                msg = await target_text.send(embed=embed, view=view)
                view.message = msg
                player.now_playing_message = msg
                result = {
                    "ok": True,
                    "message": "🎵 Osaka publicó el panel de **Sonando ahora** con botones.",
                }
            elif action == "queue":
                tracks = list(player.queue)
                total_ms = sum(t.length for t in tracks if not t.is_stream and t.length)
                result = {
                    "ok": True,
                    "current": serialize_track(player.current) if player.current else None,
                    "tracks": [serialize_track(t) for t in tracks],
                    "loop_label": loop_mode_label(player.queue.mode),
                    "total_ms": int(total_ms),
                    "channel_id": player.channel.id,
                }
            else:
                raise RuntimeError(f"Acción desconocida para Osaka: {action}")

            await db.complete_osaka_command(cmd_id, "done", result, settings.now().isoformat())
        except Exception as exc:
            logger.warning("Osaka comando #%d (%s) falló: %s", cmd_id, action, exc)
            await db.complete_osaka_command(
                cmd_id,
                "failed",
                {"ok": False, "message": str(exc)[:240]},
                settings.now().isoformat(),
            )

    # ------------------------------------------------------------------
    # Jobs de TTS vía Lavalink v4 (con pausa/resume si Osaka pone música)
    # ------------------------------------------------------------------

    async def _play_clips_via_lavalink(
        self,
        guild: discord.Guild,
        channel: discord.VoiceChannel | discord.StageChannel,
        file_paths: list[str],
    ) -> None:
        player, freshly_connected = await self._ensure_player_with_recovery(
            guild,
            channel,
            for_music=False,
        )
        if freshly_connected:
            # Pequeña espera para evitar que se corte la primera sílaba al entrar al VC.
            await asyncio.sleep(0.35)

        had_music = player.playing or player.current is not None
        if had_music:
            player.begin_tts_interrupt()
        else:
            player.tts_mode = True
            player.active_tts_filename = None

        try:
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
        finally:
            if had_music:
                await player.end_tts_interrupt()
            else:
                player.tts_mode = False
                player.active_tts_filename = None

    async def _execute_tts_job(self, job: dict[str, Any]) -> None:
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

        if not is_lavalink_ready():
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error="Lavalink aún no está conectado en Osaka",
            )
            return

        existing_player = get_chiyo_player(guild)
        already_in_channel = existing_player is not None and existing_player.channel.id == channel.id
        if not already_in_channel and is_vc_full_for(channel, self.bot.user.id if self.bot.user else None):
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

        self._cancel_timer(self._idle_tasks, guild_id)
        self._busy_channel_id = vc_id
        await self._update_presence_meta(f"busy:{vc_id}", str(vc_id))

        try:
            await self._play_clips_via_lavalink(guild, channel, file_paths)
            await db.update_tts_job(job_id, "done", settings.now().isoformat())
            logger.info("Osaka completó TTS job #%d en VC '%s' vía Lavalink v4.", job_id, channel.name)
            player = get_chiyo_player(guild)
            if player is None or (not player.playing and player.current is None):
                self._reset_idle_timer(guild_id)
        except Exception as exc:
            logger.error("Osaka falló en TTS job #%d: %s", job_id, exc)
            await db.update_tts_job(
                job_id,
                "failed",
                settings.now().isoformat(),
                error=str(exc)[:240],
            )
            player = get_chiyo_player(guild)
            if player is None or (not player.playing and player.current is None):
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
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer) or player.tts_mode:
            return
        if player.suppress_next_np_encoded == payload.track.encoded:
            player.suppress_next_np_encoded = None
            return

        await self._update_presence_meta(f"music:{player.channel.id}", str(player.channel.id))
        logger.info(
            "Osaka reproduciendo en guild %s: '%s' — %s",
            player.guild.id,
            payload.track.title,
            payload.track.author,
        )
        await self._disable_old_np(player)
        if player.home_channel is None:
            return

        view = OsakaNowPlayingView(self, paused=player.paused)
        embed = build_now_playing_embed(
            player,
            payload.track,
            bot_label="Osaka",
            color=OSAKA_MUSIC_COLOR,
        )
        try:
            msg = await player.home_channel.send(embed=embed, view=view)
            view.message = msg
            player.now_playing_message = msg
        except discord.HTTPException as exc:
            logger.warning("Osaka no pudo publicar Now Playing: %s", exc)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer):
            return
        if player.tts_mode:
            if not player.matches_active_tts(payload.track):
                return
            player.active_tts_filename = None
            player.tts_track_done_event.set()
            return
        await self._update_presence_meta()

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self,
        payload: wavelink.TrackExceptionEventPayload,
    ) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer):
            return
        if player.tts_mode:
            if not player.matches_active_tts(payload.track):
                return
            logger.error("Osaka: error reproduciendo clip TTS: %s", payload.exception)
            player.active_tts_filename = None
            player.tts_track_done_event.set()
            return

        exc_data = payload.exception if isinstance(payload.exception, dict) else {}
        raw_msg = str(exc_data.get("message") or payload.exception or "error desconocido")
        logger.error("Osaka error reproduciendo '%s': %s", payload.track.title, raw_msg.splitlines()[0][:240])
        recovered = await try_soundcloud_fallback(player, payload.track, bot_label="Osaka")
        if not recovered and player.home_channel is not None:
            try:
                await player.home_channel.send(
                    f"⚠️ Osaka no pudo reproducir **{payload.track.title}** (ni respaldo en SoundCloud)."
                )
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        if not isinstance(player, ChiyoPlayer) or self._processing_tts or self._processing_cmd:
            return
        vc_name = getattr(player.channel, "name", "canal de voz")
        home = player.home_channel
        await self.stop_and_disconnect(player)
        logger.info("Osaka se desconectó por inactividad de Lavalink en '%s'.", vc_name)
        if home is not None:
            try:
                await home.send(f"💤 Osaka se desconectó de **{vc_name}** por inactividad.")
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        guild = member.guild
        if self.bot.user is not None and member.id == self.bot.user.id:
            if after.channel is None and before.channel is not None:
                self._cancel_timer(self._idle_tasks, guild.id)
                self._cancel_timer(self._alone_tasks, guild.id)
                vc = guild.voice_client
                if isinstance(vc, ChiyoPlayer):
                    await self._disable_old_np(vc)
                await self._update_presence_meta("idle", "")
            return

        player = get_chiyo_player(guild)
        if player is None:
            return
        bot_vc = player.channel
        if before.channel != bot_vc and after.channel != bot_vc:
            return

        if human_members_in(bot_vc):
            self._cancel_timer(self._alone_tasks, guild.id)
        else:
            if not player.playing and player.current is None and not self._processing_tts:
                await self.stop_and_disconnect(player)
                logger.info("Osaka salió de '%s' al quedarse sola.", bot_vc.name)
            else:
                self._start_alone_timer(guild.id, settings.music_inactivity_seconds)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(OsakaTTSCog(bot))
