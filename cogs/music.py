from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any

import discord
import wavelink
from discord import app_commands
from discord.ext import commands, tasks

from config import settings
from utils.audio import ChiyoPlayer, format_duration
from utils.music_helpers import (
    MUSIC_COLOR,
    OSAKA_MUSIC_COLOR,
    QUEUE_PAGE_SIZE,
    attach_requester_dict,
    build_now_playing_embed,
    get_chiyo_player,
    human_members_in,
    is_lavalink_ready,
    is_spotify_url,
    is_url,
    is_vc_full_for,
    loop_mode_label,
    search_tracks,
    try_soundcloud_fallback,
)

logger = logging.getLogger(__name__)

OSAKA_HEARTBEAT_MAX_AGE_SECONDS = 45.0


class NowPlayingView(discord.ui.View):
    """Controles interactivos básicos para el mensaje de Now Playing de Chiyo-Chan."""

    def __init__(self, cog: MusicCog, guild_id: int, paused: bool = False) -> None:
        super().__init__(timeout=900)
        self.cog = cog
        self.guild_id = guild_id
        self.message: discord.Message | None = None
        self._sync_pause_button(paused)

    def _sync_pause_button(self, paused: bool) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.custom_id == "chiyo_music_pause":
                child.label = "Reanudar" if paused else "Pausa"
                child.emoji = "▶️" if paused else "⏸️"
                child.style = discord.ButtonStyle.success if paused else discord.ButtonStyle.primary

    def disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, (discord.ui.Button, discord.ui.Select)):
                child.disabled = True

    async def _validate_interaction(self, interaction: discord.Interaction) -> ChiyoPlayer | None:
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
            await interaction.followup.send(
                "Ya no estoy conectada a ningún canal de voz.",
                ephemeral=True,
            )
            return None

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None or user_vc.id != player.channel.id:
            await interaction.response.send_message(
                f"Debes estar en {player.channel.mention} para usar los controles de música.",
                ephemeral=True,
            )
            return None

        return player

    @discord.ui.button(
        label="Pausa",
        emoji="⏸️",
        style=discord.ButtonStyle.primary,
        custom_id="chiyo_music_pause",
    )
    async def toggle_pause(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate_interaction(interaction)
        if player is None:
            return
        if player.current is None:
            await interaction.response.send_message("No hay ninguna canción activa.", ephemeral=True)
            return

        new_state = not player.paused
        try:
            await player.pause(new_state)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self.cog._handle_lavalink_error(interaction, exc, "np_pause")
            return
        self._sync_pause_button(new_state)
        await interaction.response.edit_message(
            embed=build_now_playing_embed(player, player.current),
            view=self,
        )

    @discord.ui.button(
        label="Skip",
        emoji="⏭️",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_music_skip",
    )
    async def skip_track(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate_interaction(interaction)
        if player is None:
            return
        if player.current is None:
            await interaction.response.send_message("No hay canción que saltar.", ephemeral=True)
            return

        skipped = player.current.title
        try:
            await player.skip(force=True)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self.cog._handle_lavalink_error(interaction, exc, "np_skip")
            return
        await interaction.response.send_message(
            f"⏭️ **{interaction.user.display_name}** saltó **{skipped}**.",
        )

    @discord.ui.button(
        label="Stop",
        emoji="⏹️",
        style=discord.ButtonStyle.danger,
        custom_id="chiyo_music_stop",
    )
    async def stop_playback(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate_interaction(interaction)
        if player is None:
            return

        current = player.current
        self.disable_all()
        if current is not None:
            await interaction.response.edit_message(
                embed=build_now_playing_embed(player, current, stopped=True),
                view=self,
            )
        else:
            await interaction.response.edit_message(view=self)

        await self.cog.stop_and_disconnect(player)
        await interaction.followup.send(
            f"⏹️ **{interaction.user.display_name}** detuvo la música y limpió la cola.",
        )

    @discord.ui.button(
        label="-10%",
        emoji="🔉",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_music_vol_down",
    )
    async def vol_down(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate_interaction(interaction)
        if player is None:
            return
        try:
            await player.set_user_volume(player.user_volume - 10)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self.cog._handle_lavalink_error(interaction, exc, "np_vol_down")
            return
        if player.current is not None:
            await interaction.response.edit_message(
                embed=build_now_playing_embed(player, player.current),
                view=self,
            )
        else:
            await interaction.response.send_message(
                f"🔉 Volumen: **{player.user_volume}%**",
                ephemeral=True,
            )

    @discord.ui.button(
        label="+10%",
        emoji="🔊",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_music_vol_up",
    )
    async def vol_up(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        player = await self._validate_interaction(interaction)
        if player is None:
            return
        try:
            await player.set_user_volume(player.user_volume + 10)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self.cog._handle_lavalink_error(interaction, exc, "np_vol_up")
            return
        if player.current is not None:
            await interaction.response.edit_message(
                embed=build_now_playing_embed(player, player.current),
                view=self,
            )
        else:
            await interaction.response.send_message(
                f"🔊 Volumen: **{player.user_volume}%**",
                ephemeral=True,
            )

    async def on_timeout(self) -> None:
        self.disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class QueueView(discord.ui.View):
    """Vista paginada para consultar la cola de reproducción (Chiyo-Chan u Osaka)."""

    def __init__(
        self,
        current: dict[str, Any] | None,
        tracks: list[dict[str, Any]],
        *,
        loop_label: str,
        total_ms: int,
        bot_label: str = "Chiyo-Chan",
        color: discord.Color | None = None,
        page: int = 1,
    ) -> None:
        super().__init__(timeout=180)
        self.current = current
        self.tracks = tracks
        self.loop_label = loop_label
        self.total_ms = total_ms
        self.bot_label = bot_label
        self.color = color or MUSIC_COLOR
        self.page = max(1, page)
        self._update_buttons()

    def _total_pages(self) -> int:
        return max(1, (len(self.tracks) + QUEUE_PAGE_SIZE - 1) // QUEUE_PAGE_SIZE)

    def _update_buttons(self) -> None:
        total = self._total_pages()
        self.page = max(1, min(self.page, total))
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                if child.custom_id == "chiyo_queue_prev":
                    child.disabled = self.page <= 1
                elif child.custom_id == "chiyo_queue_next":
                    child.disabled = self.page >= total

    def build_embed(self) -> discord.Embed:
        total_pages = self._total_pages()
        self.page = max(1, min(self.page, total_pages))

        embed = discord.Embed(
            title=f"📜 Cola de reproducción ({self.bot_label})",
            color=self.color,
        )

        if self.current is not None:
            cur_dur = format_duration(
                self.current.get("length"),
                is_stream=bool(self.current.get("is_stream")),
            )
            cur_title = (
                f"[{self.current['title']}]({self.current['uri']})"
                if self.current.get("uri")
                else f"**{self.current['title']}**"
            )
            embed.add_field(
                name="Sonando ahora",
                value=f"{cur_title} (`{cur_dur}`) — pedida por **{self.current.get('requester_name', '?')}**",
                inline=False,
            )

        if not self.tracks:
            embed.add_field(
                name="Próximas canciones",
                value="La cola está vacía. Usa `/play` para añadir música.",
                inline=False,
            )
        else:
            start = (self.page - 1) * QUEUE_PAGE_SIZE
            end = start + QUEUE_PAGE_SIZE
            lines: list[str] = []
            for idx, track in enumerate(self.tracks[start:end], start=start + 1):
                dur = format_duration(track.get("length"), is_stream=bool(track.get("is_stream")))
                req = track.get("requester_name", "?")
                title = f"[{track['title']}]({track['uri']})" if track.get("uri") else track["title"]
                lines.append(f"`{idx}.` {title} (`{dur}`) — {req}")
            embed.add_field(
                name=f"Próximas canciones ({len(self.tracks)})",
                value="\n".join(lines)[:1024],
                inline=False,
            )

        embed.set_footer(
            text=(
                f"Página {self.page}/{total_pages} • "
                f"Repetición: {self.loop_label} • "
                f"Duración en cola: {format_duration(self.total_ms)}"
            )
        )
        return embed

    @discord.ui.button(
        label="Anterior",
        emoji="◀️",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_queue_prev",
    )
    async def prev_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.page -= 1
        self._update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(
        label="Siguiente",
        emoji="▶️",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_queue_next",
    )
    async def next_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        self.page += 1
        self._update_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


def _serialize_local_track(track: wavelink.Playable) -> dict[str, Any]:
    from utils.music_helpers import serialize_track
    return serialize_track(track)


class MusicCog(commands.Cog):
    """Módulo 1: Música con Lavalink v4, /conectar, /desconectar y delegación a Osaka en VC #2."""

    HELP_METADATA: dict[str, Any] = {
        "key": "musica",
        "title": "Música",
        "emoji": "🎵",
        "description": (
            "Reproducción vía Lavalink v4 (YouTube y SoundCloud). "
            "Si Chiyo-Chan está ocupada en otro VC, Osaka atiende automáticamente el segundo canal."
        ),
        "commands": [
            {
                "name": "/conectar",
                "usage": "/conectar",
                "description": "Conecta a Chiyo-Chan (o a Osaka si Chiyo está ocupada) a tu canal de voz.",
                "example": "/conectar",
                "admin": False,
            },
            {
                "name": "/desconectar",
                "usage": "/desconectar",
                "description": "Detiene todo, limpia la cola y desconecta al bot de tu canal de voz.",
                "example": "/desconectar",
                "admin": False,
            },
            {
                "name": "/play",
                "usage": "/play <query>",
                "description": "Reproduce o encola una canción/playlist por texto o enlace (YouTube/SoundCloud).",
                "example": "/play query:lofi hip hop radio",
                "admin": False,
            },
            {
                "name": "/nowplaying",
                "usage": "/nowplaying",
                "description": "Muestra la canción actual con barra de progreso y botones de control.",
                "example": "/nowplaying",
                "admin": False,
            },
            {
                "name": "/queue",
                "usage": "/queue [pagina]",
                "description": "Muestra la cola de reproducción paginada.",
                "example": "/queue pagina:1",
                "admin": False,
            },
            {
                "name": "/skip",
                "usage": "/skip",
                "description": "Salta a la siguiente canción en la cola.",
                "example": "/skip",
                "admin": False,
            },
            {
                "name": "/pause",
                "usage": "/pause",
                "description": "Pausa la reproducción actual.",
                "example": "/pause",
                "admin": False,
            },
            {
                "name": "/resume",
                "usage": "/resume",
                "description": "Reanuda la reproducción pausada.",
                "example": "/resume",
                "admin": False,
            },
            {
                "name": "/volumen",
                "usage": "/volumen <0-100>",
                "description": "Ajusta el volumen de reproducción.",
                "example": "/volumen nivel:70",
                "admin": False,
            },
            {
                "name": "/loop",
                "usage": "/loop <off|track|queue>",
                "description": "Cambia el modo de repetición.",
                "example": "/loop modo:track",
                "admin": False,
            },
            {
                "name": "/stop",
                "usage": "/stop",
                "description": "Detiene la música, limpia la cola y desconecta el canal de voz.",
                "example": "/stop",
                "admin": False,
            },
        ],
    }

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._alone_tasks: dict[int, asyncio.Task[None]] = {}
        self._health_failures: int = 0

    async def cog_load(self) -> None:
        if not self._lavalink_watchdog.is_running():
            self._lavalink_watchdog.start()

    async def cog_unload(self) -> None:
        if self._lavalink_watchdog.is_running():
            self._lavalink_watchdog.cancel()
        for task in self._alone_tasks.values():
            task.cancel()
        self._alone_tasks.clear()

    # ------------------------------------------------------------------
    # Watchdog y autorrecuperación de Lavalink
    # ------------------------------------------------------------------

    @tasks.loop(seconds=30)
    async def _lavalink_watchdog(self) -> None:
        if getattr(self.bot, "_closing", False):
            return
        lock = getattr(self.bot, "_lavalink_lock", None)
        if lock is not None and lock.locked():
            return

        nodes = list(wavelink.Pool.nodes.values())
        connected_nodes = [n for n in nodes if n.status == wavelink.NodeStatus.CONNECTED]
        if not connected_nodes:
            logger.warning("Watchdog: sin nodo Lavalink conectado; programando reconexión...")
            self.bot.schedule_lavalink_reconnect("watchdog_disconnected")  # type: ignore[attr-defined]
            return

        node = connected_nodes[0]
        try:
            await asyncio.wait_for(node.fetch_players(), timeout=5.0)
            self._health_failures = 0
        except wavelink.LavalinkException as exc:
            if exc.status == 404:
                self._health_failures = 0
                logger.warning(
                    "Watchdog: sesión de Lavalink expirada (404); reconectando automáticamente..."
                )
                await self.bot.reconnect_lavalink("watchdog_stale_404")  # type: ignore[attr-defined]
                return
            self._health_failures += 1
            logger.warning("Watchdog: Lavalink respondió status=%s (fallo %d).", exc.status, self._health_failures)
        except (TimeoutError, wavelink.NodeException, OSError) as exc:
            self._health_failures += 1
            logger.warning("Watchdog: fallo de salud Lavalink (%d): %s", self._health_failures, exc)

        if self._health_failures >= 2:
            self._health_failures = 0
            logger.warning("Watchdog: Lavalink inestable; programando reconexión...")
            self.bot.schedule_lavalink_reconnect("watchdog_unreachable")  # type: ignore[attr-defined]

    @_lavalink_watchdog.before_loop
    async def _before_watchdog(self) -> None:
        await self.bot.wait_until_ready()

    async def _handle_lavalink_error(
        self,
        interaction: discord.Interaction,
        exc: Exception,
        context: str,
    ) -> None:
        logger.error("Error de Lavalink en %s: %s", context, exc)
        is_stale_404 = isinstance(exc, wavelink.LavalinkException) and exc.status == 404
        if is_stale_404 or isinstance(exc, (wavelink.ChannelTimeoutException, wavelink.NodeException)):
            self.bot.schedule_lavalink_reconnect(f"{context}_error")  # type: ignore[attr-defined]
        await self._send_error(
            interaction,
            "⏳ La conexión con Lavalink se reinició; ya estoy reconectando. Intenta de nuevo en unos segundos.",
        )

    # ------------------------------------------------------------------
    # Coordinación con Osaka (VC #2) vía SQLite WAL
    # ------------------------------------------------------------------

    async def _get_osaka_info(self) -> dict[str, Any]:
        db = self.bot.db  # type: ignore[attr-defined]
        hb_raw = await db.get_meta("osaka_heartbeat")
        status = (await db.get_meta("osaka_status")) or "offline"
        vc_raw = (await db.get_meta("osaka_voice_channel_id")) or ""
        uid_raw = (await db.get_meta("osaka_user_id")) or ""

        alive = False
        if hb_raw:
            try:
                hb_dt = datetime.fromisoformat(hb_raw)
                age = (settings.now() - hb_dt).total_seconds()
                alive = -60 <= age <= OSAKA_HEARTBEAT_MAX_AGE_SECONDS
            except ValueError:
                alive = False

        vc_id = int(vc_raw) if vc_raw.isdigit() else None
        user_id = int(uid_raw) if uid_raw.isdigit() else None
        return {"alive": alive, "status": status, "vc_id": vc_id, "user_id": user_id}

    async def _can_osaka_join_vc(
        self,
        guild: discord.Guild,
        target_vc: discord.VoiceChannel | discord.StageChannel,
    ) -> tuple[bool, str, dict[str, Any]]:
        info = await self._get_osaka_info()
        if not info["alive"]:
            return False, "Osaka no está disponible en este momento.", info

        status = info["status"]
        if status not in ("idle", f"busy:{target_vc.id}", f"music:{target_vc.id}"):
            if info["vc_id"]:
                return False, f"Osaka ya está ocupada en <#{info['vc_id']}>.", info
            return False, "Osaka ya está ocupada en otro canal.", info

        if is_vc_full_for(target_vc, info["user_id"]):
            return False, f"El canal {target_vc.mention} está lleno para Osaka.", info

        return True, "", info

    async def _dispatch_osaka_command(
        self,
        guild_id: int,
        vc_id: int,
        text_channel_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = 18.0,
    ) -> dict[str, Any]:
        db = self.bot.db  # type: ignore[attr-defined]
        cmd_id = await db.create_osaka_command(
            guild_id,
            vc_id,
            text_channel_id,
            action,
            payload or {},
            settings.now().isoformat(),
        )
        started = asyncio.get_running_loop().time()
        while True:
            await asyncio.sleep(0.15)
            row = await db.get_osaka_command(cmd_id)
            if row is None:
                return {"ok": False, "message": "No se encontró respuesta de Osaka."}
            if row["status"] in ("done", "failed"):
                return row["result"] or {"ok": row["status"] == "done", "message": ""}
            if asyncio.get_running_loop().time() - started >= timeout:
                await db.complete_osaka_command(
                    cmd_id,
                    "failed",
                    {"ok": False, "message": "Osaka tardó demasiado en responder."},
                    settings.now().isoformat(),
                )
                return {"ok": False, "message": "⏳ Osaka tardó demasiado en responder. Intenta de nuevo."}

    def _is_chiyo_occupied_elsewhere(
        self,
        guild: discord.Guild,
        target_vc_id: int,
    ) -> ChiyoPlayer | None:
        player = get_chiyo_player(guild)
        if player is None or player.channel.id == target_vc_id:
            return None
        if player.playing or player.current is not None or human_members_in(player.channel):
            return player
        return None

    async def _resolve_target_bot_for_existing(
        self,
        interaction: discord.Interaction,
    ) -> tuple[str | None, ChiyoPlayer | None, discord.VoiceChannel | discord.StageChannel | None]:
        """Devuelve ('chiyo'|'osaka'|None, chiyo_player, user_vc) para comandos de control."""
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return None, None, None

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None:
            await self._send_error(interaction, "Primero conéctate a un canal de voz.")
            return None, None, None

        chiyo_player = get_chiyo_player(interaction.guild)
        if chiyo_player is not None and chiyo_player.channel.id == user_vc.id:
            if not is_lavalink_ready():
                await self._send_error(
                    interaction,
                    "⏳ Lavalink se está iniciando o reconectando. Intenta de nuevo en unos segundos.",
                )
                return None, None, None
            return "chiyo", chiyo_player, user_vc

        info = await self._get_osaka_info()
        if info["alive"] and info["vc_id"] == user_vc.id:
            return "osaka", None, user_vc

        if chiyo_player is not None:
            await self._send_error(
                interaction,
                f"Chiyo-Chan está en {chiyo_player.channel.mention} y no hay ningún bot en {user_vc.mention}.",
            )
            return None, None, None

        if info["alive"] and info["vc_id"] is not None:
            await self._send_error(
                interaction,
                f"Osaka está en <#{info['vc_id']}> y no hay ningún bot en {user_vc.mention}.",
            )
            return None, None, None

        await self._send_error(interaction, "No hay ningún bot conectado en tu canal de voz.")
        return None, None, None

    # ------------------------------------------------------------------
    # Helpers internos de Chiyo-Chan
    # ------------------------------------------------------------------

    async def _ensure_connected_player(
        self,
        user_vc: discord.VoiceChannel | discord.StageChannel,
        interaction: discord.Interaction,
        *,
        inactive_timeout: int | None = None,
    ) -> ChiyoPlayer:
        player = await user_vc.connect(cls=ChiyoPlayer, self_deaf=True)
        player.autoplay = wavelink.AutoPlayMode.partial
        player.inactive_timeout = inactive_timeout or settings.music_inactivity_seconds
        player.user_volume = settings.music_default_volume
        player.home_channel = interaction.channel
        await player.set_volume(player.user_volume)
        await self._set_voice_meta(user_vc.id)
        logger.info("Conectada al canal de voz '%s' (ID %s).", user_vc.name, user_vc.id)
        return player

    def _cancel_alone_timer(self, guild_id: int) -> None:
        task = self._alone_tasks.pop(guild_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _start_alone_timer(self, guild_id: int) -> None:
        if guild_id in self._alone_tasks and not self._alone_tasks[guild_id].done():
            return
        self._alone_tasks[guild_id] = asyncio.create_task(self._alone_disconnect_worker(guild_id))

    async def _alone_disconnect_worker(self, guild_id: int) -> None:
        timeout = settings.music_inactivity_seconds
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

        channel_name = getattr(player.channel, "name", "canal de voz")
        home = player.home_channel
        await self.stop_and_disconnect(player)
        logger.info("Desconexión automática en guild %s: canal '%s' vacío por %ds.", guild_id, channel_name, timeout)
        if home is not None:
            try:
                await home.send(f"👋 Me desconecté de **{channel_name}** porque me quedé sola.")
            except discord.HTTPException:
                pass

    async def _set_voice_meta(self, channel_id: int | None) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return
        value = str(channel_id) if channel_id is not None else ""
        try:
            await db.set_meta(
                key=f"voice_channel_{settings.bot_role}",
                value=value,
                updated_at=settings.now().isoformat(),
            )
        except Exception as exc:
            logger.warning("No se pudo actualizar voice_channel en bot_meta: %s", exc)

    async def _disable_old_np(self, player: ChiyoPlayer) -> None:
        msg = player.now_playing_message
        if msg is None:
            return
        player.now_playing_message = None
        try:
            await msg.edit(view=None)
        except discord.HTTPException:
            pass

    async def stop_and_disconnect(self, player: ChiyoPlayer) -> None:
        guild_id = player.guild.id
        self._cancel_alone_timer(guild_id)
        player.queue.clear()
        player.queue.mode = wavelink.QueueMode.normal
        player.tts_mode = False
        await self._disable_old_np(player)
        try:
            if player.connected:
                await player.disconnect()
        except Exception as exc:
            logger.warning("Error al desconectar player en guild %s: %s", guild_id, exc)
        await self._set_voice_meta(None)

    async def _send_error(self, interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(f"⚠️ {message}", ephemeral=True)
        else:
            await interaction.response.send_message(f"⚠️ {message}", ephemeral=True)

    async def _send_osaka_play_result(
        self,
        interaction: discord.Interaction,
        result: dict[str, Any],
        user_vc: discord.VoiceChannel | discord.StageChannel,
    ) -> None:
        if not result.get("ok"):
            await self._send_error(interaction, str(result.get("message") or "Osaka no pudo cargar la pista."))
            return

        kind = result.get("kind")
        if kind == "playlist":
            embed = discord.Embed(
                title="📚 Playlist añadida a la cola (Osaka)",
                description=f"**{result.get('name', 'Playlist')}** ({result.get('count', 0)} canciones)",
                color=OSAKA_MUSIC_COLOR,
            )
            if result.get("artwork"):
                embed.set_thumbnail(url=result["artwork"])
            embed.set_footer(text=f"Pedida por {interaction.user.display_name}")
            await interaction.followup.send(embed=embed)
            return

        track = result.get("track") or {}
        if kind == "queued":
            dur = format_duration(track.get("length"), is_stream=bool(track.get("is_stream")))
            title = f"[{track['title']}]({track['uri']})" if track.get("uri") else f"**{track.get('title', 'Pista')}**"
            embed = discord.Embed(
                title="➕ Añadida a la cola (Osaka)",
                description=f"{title}\npor **{track.get('author', 'Desconocido')}**",
                color=OSAKA_MUSIC_COLOR,
            )
            embed.add_field(name="Duración", value=dur, inline=True)
            embed.add_field(name="Posición", value=f"#{result.get('position', 1)}", inline=True)
            if track.get("artwork"):
                embed.set_thumbnail(url=track["artwork"])
            embed.set_footer(text=f"Pedida por {interaction.user.display_name}")
            await interaction.followup.send(embed=embed)
        else:
            await interaction.followup.send(
                f"🩷🎶 **Osaka** iniciando **{track.get('title', 'canción')}** en {user_vc.mention}..."
            )

    async def _play_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        cleaned = current.strip()
        if len(cleaned) < 3 or is_url(cleaned) or not is_lavalink_ready():
            return []
        try:
            results = await asyncio.wait_for(
                wavelink.Playable.search(cleaned, source=wavelink.TrackSource.YouTube),
                timeout=2.2,
            )
        except Exception:
            return []

        if isinstance(results, wavelink.Playlist) or not results:
            return []

        choices: list[app_commands.Choice[str]] = []
        for track in results[:5]:
            label = f"{track.title} — {track.author}" if track.author else track.title
            value = track.uri or track.title
            choices.append(app_commands.Choice(name=label[:100], value=value[:100]))
        return choices

    # ------------------------------------------------------------------
    # Comandos Slash: /conectar, /desconectar y controles de música
    # ------------------------------------------------------------------

    @app_commands.command(
        name="conectar",
        description="Conecta a Chiyo-Chan (o a Osaka si Chiyo está ocupada) a tu canal de voz.",
    )
    async def conectar(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None:
            await self._send_error(interaction, "Primero conéctate a un canal de voz.")
            return
        if interaction.guild.afk_channel is not None and user_vc.id == interaction.guild.afk_channel.id:
            await self._send_error(interaction, "No puedo conectarme al canal AFK.")
            return

        chiyo_player = get_chiyo_player(interaction.guild)
        if chiyo_player is not None and chiyo_player.channel.id == user_vc.id:
            await interaction.response.send_message(
                f"ℹ️ Chiyo-Chan ya está conectada en {user_vc.mention}.",
                ephemeral=True,
            )
            return

        osaka_info = await self._get_osaka_info()
        if osaka_info["alive"] and osaka_info["vc_id"] == user_vc.id:
            await interaction.response.send_message(
                f"ℹ️ **Osaka** ya está conectada en {user_vc.mention}.",
                ephemeral=True,
            )
            return

        # Si Chiyo está ocupada en VC #1 -> delegar /conectar a Osaka en VC #2.
        if self._is_chiyo_occupied_elsewhere(interaction.guild, user_vc.id) is not None:
            can_join, reason, _ = await self._can_osaka_join_vc(interaction.guild, user_vc)
            if not can_join:
                await self._send_error(
                    interaction,
                    f"Chiyo-Chan está ocupada en {chiyo_player.channel.mention} y {reason}",  # type: ignore[union-attr]
                )
                return
            await interaction.response.defer()
            result = await self._dispatch_osaka_command(
                interaction.guild.id,
                user_vc.id,
                interaction.channel_id or 0,
                "connect",
            )
            prefix = "" if result.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{result.get('message', 'Hecho.')}")
            return

        if not is_lavalink_ready():
            await self._send_error(
                interaction,
                "⏳ Lavalink se está iniciando o reconectando. Intenta de nuevo en unos segundos.",
            )
            return

        me = interaction.guild.me
        if me is not None:
            perms = user_vc.permissions_for(me)
            if not perms.view_channel or not perms.connect or not perms.speak:
                await self._send_error(
                    interaction,
                    f"No tengo permisos suficientes para conectarme/hablar en {user_vc.mention}.",
                )
                return
            chiyo_uid = self.bot.user.id if self.bot.user is not None else None
            if is_vc_full_for(user_vc, chiyo_uid) and not (
                perms.move_members or perms.manage_channels or perms.administrator
            ):
                await self._send_error(interaction, f"El canal {user_vc.mention} está lleno.")
                return

        await interaction.response.defer()
        if chiyo_player is not None:
            await chiyo_player.move_to(user_vc)
            chiyo_player.home_channel = interaction.channel
            chiyo_player.inactive_timeout = settings.tts_inactivity_seconds
            await self._set_voice_meta(user_vc.id)
        else:
            try:
                await self._ensure_connected_player(
                    user_vc,
                    interaction,
                    inactive_timeout=settings.tts_inactivity_seconds,
                )
            except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException) as exc:
                await self._handle_lavalink_error(interaction, exc, "conectar")
                return
            except discord.ClientException as exc:
                await self._send_error(interaction, f"No pude unirme al canal de voz: {exc}")
                return

        self._cancel_alone_timer(interaction.guild.id)
        await interaction.followup.send(f"🐧 **Chiyo-Chan** se conectó a {user_vc.mention}.")

    @app_commands.command(
        name="desconectar",
        description="Detiene la reproducción, limpia la cola y desconecta al bot de tu canal de voz.",
    )
    async def desconectar(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None:
            await self._send_error(interaction, "Primero conéctate al canal de voz del bot.")
            return

        chiyo_player = get_chiyo_player(interaction.guild)
        chiyo_here = chiyo_player is not None and chiyo_player.channel.id == user_vc.id

        info = await self._get_osaka_info()
        osaka_here = info["alive"] and info["vc_id"] == user_vc.id

        if not chiyo_here and not osaka_here:
            await self._send_error(interaction, f"No hay ningún bot conectado en {user_vc.mention}.")
            return

        await interaction.response.defer()
        tts_cog = self.bot.get_cog("TTSCog")
        if tts_cog is not None and hasattr(tts_cog, "clear_vc_state"):
            tts_cog.clear_vc_state(interaction.guild.id, user_vc.id)

        messages: list[str] = []
        if chiyo_here and chiyo_player is not None:
            await self.stop_and_disconnect(chiyo_player)
            messages.append(f"👋 **Chiyo-Chan** salió de {user_vc.mention}.")
        if osaka_here:
            res = await self._dispatch_osaka_command(
                interaction.guild.id,
                user_vc.id,
                interaction.channel_id or 0,
                "disconnect",
            )
            messages.append(str(res.get("message") or f"👋 **Osaka** salió de {user_vc.mention}."))

        await interaction.followup.send("\n".join(messages))

    @app_commands.command(
        name="play",
        description="Reproduce o añade a la cola una canción o playlist (YouTube / SoundCloud).",
    )
    @app_commands.describe(query="Nombre de la canción o enlace de YouTube / SoundCloud.")
    @app_commands.autocomplete(query=_play_autocomplete)
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None:
            await self._send_error(interaction, "Primero conéctate a un canal de voz.")
            return

        chiyo_player = get_chiyo_player(interaction.guild)
        osaka_info = await self._get_osaka_info()
        osaka_here = osaka_info["alive"] and osaka_info["vc_id"] == user_vc.id
        chiyo_elsewhere = self._is_chiyo_occupied_elsewhere(interaction.guild, user_vc.id)

        # Delegar a Osaka si ya está en user_vc o si Chiyo está ocupada en otro VC.
        if (chiyo_player is None or chiyo_player.channel.id != user_vc.id) and (
            osaka_here or chiyo_elsewhere is not None
        ):
            if not osaka_here:
                can_join, reason, _ = await self._can_osaka_join_vc(interaction.guild, user_vc)
                if not can_join:
                    await self._send_error(
                        interaction,
                        f"Chiyo-Chan está ocupada en {chiyo_elsewhere.channel.mention} y {reason}",  # type: ignore[union-attr]
                    )
                    return

            await interaction.response.defer()
            result = await self._dispatch_osaka_command(
                interaction.guild.id,
                user_vc.id,
                interaction.channel_id or 0,
                "play",
                {
                    "query": query,
                    "requester_id": interaction.user.id,
                    "requester_name": interaction.user.display_name,
                },
                timeout=25.0,
            )
            await self._send_osaka_play_result(interaction, result, user_vc)
            return

        # Ruta normal: Chiyo-Chan en user_vc.
        if not is_lavalink_ready():
            await self._send_error(
                interaction,
                "⏳ Lavalink se está iniciando o reconectando. Intenta de nuevo en unos segundos.",
            )
            return

        if chiyo_player is None:
            me = interaction.guild.me
            if me is not None:
                perms = user_vc.permissions_for(me)
                if not perms.view_channel or not perms.connect:
                    await self._send_error(interaction, f"No tengo permiso para conectarme a {user_vc.mention}.")
                    return
                if not perms.speak:
                    await self._send_error(interaction, f"No tengo permiso para hablar en {user_vc.mention}.")
                    return

        await interaction.response.defer()

        try:
            tracks = await search_tracks(query)
        except wavelink.LavalinkLoadException as exc:
            logger.warning("LavalinkLoadException para %r: %s", query, exc)
            hint = (
                " (Spotify aún no está habilitado; prueba con el nombre o enlace de YouTube/SoundCloud)."
                if is_spotify_url(query)
                else ""
            )
            await self._send_error(interaction, f"No pude cargar esa pista o enlace.{hint}")
            return
        except wavelink.NodeException as exc:
            logger.error("Error de nodo Lavalink en /play: %s", exc)
            await self._send_error(
                interaction,
                "Lavalink tuvo un error temporal o está reconectando. Intenta de nuevo.",
            )
            return

        if not tracks:
            hint = (
                " (Las URLs de Spotify requieren credenciales que activaremos después; usa nombre o link de YT/SC)."
                if is_spotify_url(query)
                else ""
            )
            await self._send_error(interaction, f"No encontré resultados para `{query}`.{hint}")
            return

        player = chiyo_player
        queued_tracks: list[wavelink.Playable] = []
        if player is None:
            try:
                player = await self._ensure_connected_player(user_vc, interaction)
            except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException) as exc:
                is_recoverable = (
                    (isinstance(exc, wavelink.LavalinkException) and exc.status == 404)
                    or isinstance(exc, wavelink.ChannelTimeoutException)
                )
                if not is_recoverable:
                    await self._handle_lavalink_error(interaction, exc, "play_connect")
                    return
                logger.warning("Sesión de Lavalink vencida al conectar en /play; reconectando y reintentando...")
                try:
                    ok = await asyncio.wait_for(
                        self.bot.reconnect_lavalink("play_connect_recovery"),  # type: ignore[attr-defined]
                        timeout=12.0,
                    )
                    if not ok:
                        raise wavelink.NodeException("No se pudo reconectar al nodo Lavalink.")
                    player = await self._ensure_connected_player(user_vc, interaction)
                except Exception as retry_exc:
                    await self._handle_lavalink_error(interaction, retry_exc, "play_connect_retry")
                    return
            except discord.ClientException as exc:
                await self._send_error(interaction, f"No pude unirme al canal de voz: {exc}")
                return
        elif player.channel.id != user_vc.id:
            await player.move_to(user_vc)
            await self._set_voice_meta(user_vc.id)

        player.home_channel = interaction.channel
        player.inactive_timeout = settings.music_inactivity_seconds
        self._cancel_alone_timer(interaction.guild.id)

        if isinstance(tracks, wavelink.Playlist):
            for track in tracks.tracks:
                attach_requester_dict(track, interaction.user.id, interaction.user.display_name)
            queued_tracks = list(tracks.tracks)
            added = await player.queue.put_wait(tracks)
            embed = discord.Embed(
                title="📚 Playlist añadida a la cola",
                description=f"**{tracks.name}** ({added} canciones)",
                color=MUSIC_COLOR,
            )
            if tracks.artwork:
                embed.set_thumbnail(url=tracks.artwork)
            embed.set_footer(text=f"Pedida por {interaction.user.display_name}")
            await interaction.followup.send(embed=embed)
        else:
            track = tracks[0]
            attach_requester_dict(track, interaction.user.id, interaction.user.display_name)
            queued_tracks = [track]
            await player.queue.put_wait(track)
            if player.playing or player.current is not None:
                position = len(player.queue)
                dur = format_duration(track.length, is_stream=track.is_stream)
                title = f"[{track.title}]({track.uri})" if track.uri else f"**{track.title}**"
                embed = discord.Embed(
                    title="➕ Añadida a la cola",
                    description=f"{title}\npor **{track.author or 'Desconocido'}**",
                    color=MUSIC_COLOR,
                )
                embed.add_field(name="Duración", value=dur, inline=True)
                embed.add_field(name="Posición", value=f"#{position}", inline=True)
                if track.artwork:
                    embed.set_thumbnail(url=track.artwork)
                embed.set_footer(text=f"Pedida por {interaction.user.display_name}")
                await interaction.followup.send(embed=embed)
            else:
                await interaction.followup.send(
                    f"🎶 Iniciando **{track.title}** en {user_vc.mention}..."
                )

        if not player.playing and player.current is None and not player.queue.is_empty:
            next_track = await player.queue.get_wait()
            try:
                await player.play(next_track, volume=player.user_volume)
            except (wavelink.LavalinkException, wavelink.ChannelTimeoutException, wavelink.NodeException) as exc:
                is_recoverable = (
                    (isinstance(exc, wavelink.LavalinkException) and exc.status == 404)
                    or isinstance(exc, wavelink.ChannelTimeoutException)
                )
                if not is_recoverable:
                    await self._handle_lavalink_error(interaction, exc, "play_start")
                    return
                logger.warning("Sesión de Lavalink vencida durante /play; reconectando y reintentando una vez...")
                try:
                    ok = await asyncio.wait_for(
                        self.bot.reconnect_lavalink("play_recovery"),  # type: ignore[attr-defined]
                        timeout=12.0,
                    )
                    if not ok:
                        raise wavelink.NodeException("No se pudo reconectar al nodo Lavalink.")
                    player = await self._ensure_connected_player(user_vc, interaction)
                    for extra_track in queued_tracks[1:]:
                        await player.queue.put_wait(extra_track)
                    await player.play(next_track, volume=player.user_volume)
                except Exception as retry_exc:
                    await self._handle_lavalink_error(interaction, retry_exc, "play_retry")
                    return

    @app_commands.command(name="skip", description="Salta a la siguiente canción en la cola.")
    async def skip(self, interaction: discord.Interaction) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "skip",
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        if player.current is None:
            await self._send_error(interaction, "No hay ninguna canción sonando ahora.")
            return
        title = player.current.title
        try:
            await player.skip(force=True)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self._handle_lavalink_error(interaction, exc, "skip")
            return
        await interaction.response.send_message(f"⏭️ Saltada **{title}**.")

    @app_commands.command(name="pause", description="Pausa la reproducción actual.")
    async def pause(self, interaction: discord.Interaction) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "pause",
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        if player.current is None:
            await self._send_error(interaction, "No hay ninguna canción sonando ahora.")
            return
        if player.paused:
            await self._send_error(interaction, "La música ya está en pausa.")
            return
        try:
            await player.pause(True)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self._handle_lavalink_error(interaction, exc, "pause")
            return
        await interaction.response.send_message("⏸️ Reproducción en pausa.")

    @app_commands.command(name="resume", description="Reanuda la reproducción pausada.")
    async def resume(self, interaction: discord.Interaction) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "resume",
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        if player.current is None:
            await self._send_error(interaction, "No hay ninguna canción pausada.")
            return
        if not player.paused:
            await self._send_error(interaction, "La música no está en pausa.")
            return
        try:
            await player.pause(False)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self._handle_lavalink_error(interaction, exc, "resume")
            return
        await interaction.response.send_message("▶️ Reproducción reanudada.")

    @app_commands.command(
        name="stop",
        description="Detiene la música, limpia la cola y desconecta el canal de voz.",
    )
    async def stop(self, interaction: discord.Interaction) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "stop",
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        await self.stop_and_disconnect(player)
        await interaction.response.send_message("⏹️ Música detenida, cola limpia y desconectada.")

    @app_commands.command(name="queue", description="Muestra la cola de reproducción actual.")
    @app_commands.describe(pagina="Número de página a mostrar (default: 1).")
    async def queue(
        self,
        interaction: discord.Interaction,
        pagina: app_commands.Range[int, 1, 99] = 1,
    ) -> None:
        if interaction.guild is None:
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return

        user_vc = (
            interaction.user.voice.channel
            if isinstance(interaction.user, discord.Member) and interaction.user.voice
            else None
        )
        chiyo_player = get_chiyo_player(interaction.guild)
        osaka_info = await self._get_osaka_info()
        osaka_vc_id = osaka_info["vc_id"] if osaka_info["alive"] else None

        use_osaka = False
        target_osaka_vc = 0
        if user_vc is not None and osaka_vc_id == user_vc.id and (
            chiyo_player is None or chiyo_player.channel.id != user_vc.id
        ):
            use_osaka = True
            target_osaka_vc = user_vc.id
        elif chiyo_player is None and osaka_vc_id is not None:
            use_osaka = True
            target_osaka_vc = osaka_vc_id

        if use_osaka:
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,
                target_osaka_vc,
                interaction.channel_id or 0,
                "queue",
            )
            if not res.get("ok"):
                await self._send_error(interaction, str(res.get("message") or "Osaka no tiene cola activa."))
                return
            view = QueueView(
                res.get("current"),
                list(res.get("tracks") or []),
                loop_label=str(res.get("loop_label", "➡️ Off")),
                total_ms=int(res.get("total_ms", 0)),
                bot_label="Osaka",
                color=OSAKA_MUSIC_COLOR,
                page=pagina,
            )
            await interaction.followup.send(embed=view.build_embed(), view=view)
            return

        if chiyo_player is None or (chiyo_player.current is None and chiyo_player.queue.is_empty):
            await self._send_error(interaction, "No hay música activa ni canciones en la cola.")
            return

        tracks = list(chiyo_player.queue)
        total_ms = sum(t.length for t in tracks if not t.is_stream and t.length)
        view = QueueView(
            _serialize_local_track(chiyo_player.current) if chiyo_player.current else None,
            [_serialize_local_track(t) for t in tracks],
            loop_label=loop_mode_label(chiyo_player.queue.mode),
            total_ms=int(total_ms),
            bot_label="Chiyo-Chan",
            color=MUSIC_COLOR,
            page=pagina,
        )
        await interaction.response.send_message(embed=view.build_embed(), view=view)

    @app_commands.command(
        name="nowplaying",
        description="Muestra la canción actual con botones de control.",
    )
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await self._send_error(interaction, "Este comando solo funciona dentro de *La Pingüina*.")
            return

        user_vc = (
            interaction.user.voice.channel
            if isinstance(interaction.user, discord.Member) and interaction.user.voice
            else None
        )
        chiyo_player = get_chiyo_player(interaction.guild)
        osaka_info = await self._get_osaka_info()
        osaka_vc_id = osaka_info["vc_id"] if osaka_info["alive"] else None

        use_osaka = False
        target_osaka_vc = 0
        if user_vc is not None and osaka_vc_id == user_vc.id and (
            chiyo_player is None or chiyo_player.channel.id != user_vc.id
        ):
            use_osaka = True
            target_osaka_vc = user_vc.id
        elif (chiyo_player is None or chiyo_player.current is None) and osaka_vc_id is not None:
            use_osaka = True
            target_osaka_vc = osaka_vc_id

        if use_osaka:
            await interaction.response.defer(ephemeral=True)
            res = await self._dispatch_osaka_command(
                interaction.guild.id,
                target_osaka_vc,
                interaction.channel_id or 0,
                "nowplaying",
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}", ephemeral=True)
            return

        if chiyo_player is None or chiyo_player.current is None:
            await self._send_error(interaction, "No hay ninguna canción sonando ahora.")
            return

        view = NowPlayingView(self, chiyo_player.guild.id, paused=chiyo_player.paused)
        embed = build_now_playing_embed(chiyo_player, chiyo_player.current)
        await interaction.response.send_message(embed=embed, view=view)
        view.message = await interaction.original_response()
        await self._disable_old_np(chiyo_player)
        chiyo_player.now_playing_message = view.message

    @app_commands.command(name="volumen", description="Ajusta el volumen de reproducción (0–100).")
    @app_commands.describe(nivel="Volumen deseado entre 0 y 100.")
    async def volumen(
        self,
        interaction: discord.Interaction,
        nivel: app_commands.Range[int, 0, 100],
    ) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "volume",
                {"level": int(nivel)},
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        try:
            applied = await player.set_user_volume(nivel)
        except (wavelink.LavalinkException, wavelink.NodeException) as exc:
            await self._handle_lavalink_error(interaction, exc, "volumen")
            return
        extra = " (aplicará al terminar el ducking)" if player.is_ducked else ""
        await interaction.response.send_message(f"🔊 Volumen ajustado a **{applied}%**{extra}.")

    @app_commands.command(name="loop", description="Cambia el modo de repetición.")
    @app_commands.describe(modo="Modo de repetición deseado.")
    @app_commands.choices(
        modo=[
            app_commands.Choice(name="Off (normal)", value="off"),
            app_commands.Choice(name="Canción actual", value="track"),
            app_commands.Choice(name="Toda la cola", value="queue"),
        ]
    )
    async def loop(
        self,
        interaction: discord.Interaction,
        modo: app_commands.Choice[str],
    ) -> None:
        target, player, user_vc = await self._resolve_target_bot_for_existing(interaction)
        if target is None or user_vc is None:
            return
        if target == "osaka":
            await interaction.response.defer()
            res = await self._dispatch_osaka_command(
                interaction.guild.id,  # type: ignore[union-attr]
                user_vc.id,
                interaction.channel_id or 0,
                "loop",
                {"mode": modo.value},
            )
            prefix = "" if res.get("ok") else "⚠️ "
            await interaction.followup.send(f"{prefix}{res.get('message', '')}")
            return

        assert player is not None
        mapping = {
            "off": wavelink.QueueMode.normal,
            "track": wavelink.QueueMode.loop,
            "queue": wavelink.QueueMode.loop_all,
        }
        player.queue.mode = mapping[modo.value]
        await interaction.response.send_message(
            f"Modo de repetición: **{loop_mode_label(player.queue.mode)}**."
        )

    # ------------------------------------------------------------------
    # Eventos de Wavelink y desconexión automática por inactividad
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload) -> None:
        self._health_failures = 0
        logger.info(
            "Nodo Lavalink listo: %s (resumed=%s, session=%s)",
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
        logger.warning(
            "Nodo Lavalink cerrado (%s, players afectados=%d); programando reconexión...",
            node.identifier,
            len(disconnected),
        )
        self.bot.schedule_lavalink_reconnect("node_closed")  # type: ignore[attr-defined]

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer) or player.tts_mode:
            return
        if player.suppress_next_np_encoded == payload.track.encoded:
            player.suppress_next_np_encoded = None
            return

        logger.info(
            "Reproduciendo en guild %s: '%s' — %s",
            player.guild.id,
            payload.track.title,
            payload.track.author,
        )
        await self._disable_old_np(player)

        if player.home_channel is None:
            return
        view = NowPlayingView(self, player.guild.id, paused=player.paused)
        embed = build_now_playing_embed(player, payload.track)
        try:
            msg = await player.home_channel.send(embed=embed, view=view)
            view.message = msg
            player.now_playing_message = msg
        except discord.HTTPException as exc:
            logger.warning("No se pudo publicar Now Playing en guild %s: %s", player.guild.id, exc)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        player = payload.player
        if not isinstance(player, ChiyoPlayer) or player.tts_mode:
            return
        logger.info(
            "Finalizó pista en guild %s: '%s' (reason=%s)",
            player.guild.id,
            payload.track.title,
            payload.reason,
        )

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self,
        payload: wavelink.TrackExceptionEventPayload,
    ) -> None:
        player = payload.player
        exc_data = payload.exception if isinstance(payload.exception, dict) else {}
        raw_msg = str(exc_data.get("message") or payload.exception or "error desconocido")
        summary = raw_msg.splitlines()[0][:240]
        logger.error(
            "Error reproduciendo '%s' en guild %s: %s",
            payload.track.title,
            player.guild.id if player else "?",
            summary,
        )
        if isinstance(player, ChiyoPlayer) and not player.tts_mode:
            recovered = await try_soundcloud_fallback(player, payload.track, bot_label="Chiyo-Chan")
            if recovered:
                return
            if player.home_channel is not None:
                try:
                    await player.home_channel.send(
                        f"⚠️ Hubo un error al reproducir **{payload.track.title}** (y no encontré respaldo en SoundCloud). Paso a la siguiente si hay cola."
                    )
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(self, payload: wavelink.TrackStuckEventPayload) -> None:
        player = payload.player
        logger.warning(
            "Pista atascada '%s' en guild %s (threshold=%sms).",
            payload.track.title,
            player.guild.id if player else "?",
            payload.threshold,
        )
        if isinstance(player, ChiyoPlayer) and not player.tts_mode and player.home_channel is not None:
            try:
                await player.home_channel.send(
                    f"⚠️ **{payload.track.title}** se trabó al cargar. Intentando continuar..."
                )
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        if not isinstance(player, ChiyoPlayer):
            return
        channel_name = getattr(player.channel, "name", "canal de voz")
        home = player.home_channel
        await self.stop_and_disconnect(player)
        logger.info(
            "Desconexión por inactividad en guild %s tras %ds sin música.",
            player.guild.id,
            int(player.inactive_timeout or settings.music_inactivity_seconds),
        )
        if home is not None:
            try:
                timeout_s = int(player.inactive_timeout or settings.music_inactivity_seconds)
                mins = timeout_s // 60
                span = f"{mins} min" if mins >= 1 else f"{timeout_s} s"
                await home.send(
                    f"💤 Me desconecté de **{channel_name}** tras {span} sin actividad."
                )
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
                self._cancel_alone_timer(guild.id)
                vc = guild.voice_client
                if isinstance(vc, ChiyoPlayer):
                    await self._disable_old_np(vc)
                await self._set_voice_meta(None)
            return

        player = get_chiyo_player(guild)
        if player is None:
            return

        bot_vc = player.channel
        if before.channel != bot_vc and after.channel != bot_vc:
            return

        if human_members_in(bot_vc):
            self._cancel_alone_timer(guild.id)
        else:
            self._start_alone_timer(guild.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicCog(bot))
