from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord
import wavelink
from discord import app_commands
from discord.ext import commands, tasks

from config import settings
from utils.audio import ChiyoPlayer, build_progress_bar, format_duration, get_track_extra

logger = logging.getLogger(__name__)

MUSIC_COLOR = discord.Color.from_rgb(87, 167, 217)
QUEUE_PAGE_SIZE = 10


def _is_url(text: str) -> bool:
    lowered = text.lower().strip()
    return lowered.startswith("http://") or lowered.startswith("https://")


def _is_spotify_url(text: str) -> bool:
    return "open.spotify.com/" in text.lower()


def _is_youtube_track(track: wavelink.Playable) -> bool:
    source = (getattr(track, "source", "") or "").lower()
    if "youtube" in source:
        return True
    uri = (track.uri or "").lower()
    return "youtube.com/" in uri or "youtu.be/" in uri


def _loop_mode_label(mode: wavelink.QueueMode) -> str:
    if mode == wavelink.QueueMode.loop:
        return "🔂 Canción"
    if mode == wavelink.QueueMode.loop_all:
        return "🔁 Cola"
    return "➡️ Off"


def _attach_requester(track: wavelink.Playable, user: discord.abc.User) -> None:
    track.extras = {
        "requester_id": user.id,
        "requester_name": getattr(user, "display_name", user.name),
    }


def _human_members_in(channel: discord.abc.GuildChannel | None) -> list[discord.Member]:
    if channel is None or not hasattr(channel, "members"):
        return []
    return [m for m in channel.members if not m.bot]


def _get_player(guild: discord.Guild | None) -> ChiyoPlayer | None:
    if guild is None:
        return None
    vc = guild.voice_client
    if isinstance(vc, ChiyoPlayer) and vc.connected:
        return vc
    return None


def _is_lavalink_ready() -> bool:
    nodes = list(wavelink.Pool.nodes.values())
    return any(node.status == wavelink.NodeStatus.CONNECTED for node in nodes)


def build_now_playing_embed(
    player: ChiyoPlayer,
    track: wavelink.Playable,
    *,
    stopped: bool = False,
) -> discord.Embed:
    status_title = "⏹️ Reproducción detenida" if stopped else (
        "⏸️ En pausa" if player.paused else "🎵 Sonando ahora"
    )
    track_link = f"[{track.title}]({track.uri})" if track.uri else f"**{track.title}**"
    requester = get_track_extra(track, "requester_name", "Desconocido")

    embed = discord.Embed(
        title=status_title,
        description=f"{track_link}\npor **{track.author or 'Artista desconocido'}**",
        color=discord.Color.dark_grey() if stopped else MUSIC_COLOR,
    )

    if track.is_stream:
        progress_text = "🔴 En vivo"
    else:
        pos_str = format_duration(player.position)
        len_str = format_duration(track.length)
        bar = build_progress_bar(player.position, track.length)
        progress_text = f"`{bar}`\n`{pos_str} / {len_str}`"

    if not stopped:
        embed.add_field(name="Progreso", value=progress_text, inline=False)

    vol_label = f"{player.user_volume}%"
    if player.is_ducked:
        vol_label += " (ducked)"
    embed.add_field(name="Volumen", value=vol_label, inline=True)
    embed.add_field(name="Repetición", value=_loop_mode_label(player.queue.mode), inline=True)
    embed.add_field(name="En cola", value=f"{len(player.queue)} canción(es)", inline=True)
    embed.add_field(name="Pedida por", value=str(requester), inline=True)

    if track.artwork:
        embed.set_thumbnail(url=track.artwork)

    now_str = settings.now().strftime("%H:%M %Z")
    embed.set_footer(text=f"La Pingüina • {now_str}")
    return embed


class NowPlayingView(discord.ui.View):
    """Controles interactivos básicos para el mensaje de Now Playing."""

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

        player = _get_player(interaction.guild)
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
    """Vista paginada para consultar la cola de reproducción."""

    def __init__(self, player: ChiyoPlayer, page: int = 1) -> None:
        super().__init__(timeout=180)
        self.player = player
        self.page = max(1, page)
        self._update_buttons()

    def _total_pages(self) -> int:
        return max(1, (len(self.player.queue) + QUEUE_PAGE_SIZE - 1) // QUEUE_PAGE_SIZE)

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
        tracks = list(self.player.queue)
        total_pages = self._total_pages()
        self.page = max(1, min(self.page, total_pages))

        embed = discord.Embed(
            title="📜 Cola de reproducción",
            color=MUSIC_COLOR,
        )

        if self.player.current is not None:
            cur = self.player.current
            cur_dur = format_duration(cur.length, is_stream=cur.is_stream)
            requester = get_track_extra(cur, "requester_name", "Desconocido")
            cur_title = f"[{cur.title}]({cur.uri})" if cur.uri else f"**{cur.title}**"
            embed.add_field(
                name="Sonando ahora",
                value=f"{cur_title} (`{cur_dur}`) — pedida por **{requester}**",
                inline=False,
            )

        if not tracks:
            embed.add_field(
                name="Próximas canciones",
                value="La cola está vacía. Usa `/play` para añadir música.",
                inline=False,
            )
        else:
            start = (self.page - 1) * QUEUE_PAGE_SIZE
            end = start + QUEUE_PAGE_SIZE
            lines: list[str] = []
            for idx, track in enumerate(tracks[start:end], start=start + 1):
                dur = format_duration(track.length, is_stream=track.is_stream)
                req = get_track_extra(track, "requester_name", "?")
                title = f"[{track.title}]({track.uri})" if track.uri else track.title
                lines.append(f"`{idx}.` {title} (`{dur}`) — {req}")
            embed.add_field(
                name=f"Próximas canciones ({len(tracks)})",
                value="\n".join(lines)[:1024],
                inline=False,
            )

        total_ms = sum(t.length for t in tracks if not t.is_stream and t.length)
        embed.set_footer(
            text=(
                f"Página {self.page}/{total_pages} • "
                f"Repetición: {_loop_mode_label(self.player.queue.mode)} • "
                f"Duración en cola: {format_duration(total_ms)}"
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


class MusicCog(commands.Cog):
    """Módulo 1: Reproducción de música estable con Lavalink v4 y wavelink."""

    HELP_METADATA: dict[str, Any] = {
        "key": "musica",
        "title": "Música",
        "emoji": "🎵",
        "description": "Reproducción de música vía Lavalink v4 (YouTube y SoundCloud).",
        "commands": [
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
                "description": "Ajusta el volumen de Chiyo-Chan.",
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

    async def _ensure_connected_player(
        self,
        user_vc: discord.VoiceChannel | discord.StageChannel,
        interaction: discord.Interaction,
    ) -> ChiyoPlayer:
        player = await user_vc.connect(cls=ChiyoPlayer, self_deaf=True)
        player.autoplay = wavelink.AutoPlayMode.partial
        player.inactive_timeout = settings.music_inactivity_seconds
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
        player = _get_player(guild)
        if player is None:
            return

        if _human_members_in(player.channel):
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

    async def _check_user_voice(
        self,
        interaction: discord.Interaction,
        *,
        require_existing_player: bool,
    ) -> tuple[discord.VoiceChannel | discord.StageChannel, ChiyoPlayer | None] | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await self._send_error(interaction, "Este comando solo puede usarse dentro de *La Pingüina*.")
            return None

        if not _is_lavalink_ready():
            await self._send_error(
                interaction,
                "⏳ Lavalink se está iniciando o reconectando. Intenta de nuevo en unos segundos.",
            )
            return None

        if interaction.user.voice is None or interaction.user.voice.channel is None:
            await self._send_error(interaction, "Primero conéctate a un canal de voz.")
            return None

        user_vc = interaction.user.voice.channel
        player = _get_player(interaction.guild)

        if require_existing_player and player is None:
            await self._send_error(interaction, "No estoy reproduciendo música en ningún canal de voz.")
            return None

        if player is not None and player.channel.id != user_vc.id:
            await self._send_error(
                interaction,
                f"Ya estoy en {player.channel.mention}. Únete ahí para controlar la música.",
            )
            return None

        if player is None:
            me = interaction.guild.me
            if me is not None:
                perms = user_vc.permissions_for(me)
                if not perms.view_channel or not perms.connect:
                    await self._send_error(
                        interaction,
                        f"No tengo permiso para conectarme a {user_vc.mention}.",
                    )
                    return None
                if not perms.speak:
                    await self._send_error(
                        interaction,
                        f"No tengo permiso para hablar en {user_vc.mention}.",
                    )
                    return None

        return user_vc, player

    async def _send_error(self, interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(f"⚠️ {message}", ephemeral=True)
        else:
            await interaction.response.send_message(f"⚠️ {message}", ephemeral=True)

    async def _search_tracks(self, query: str) -> wavelink.Search:
        cleaned = query.strip()
        if _is_url(cleaned):
            return await wavelink.Playable.search(cleaned)

        try:
            results = await wavelink.Playable.search(cleaned, source=wavelink.TrackSource.YouTube)
            if results:
                return results
        except wavelink.LavalinkLoadException as exc:
            logger.warning("Fallo búsqueda YouTube para %r (%s); intentando SoundCloud.", cleaned, exc)

        return await wavelink.Playable.search(cleaned, source=wavelink.TrackSource.SoundCloud)

    async def _play_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        cleaned = current.strip()
        if len(cleaned) < 3 or _is_url(cleaned) or not _is_lavalink_ready():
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

    @app_commands.command(
        name="play",
        description="Reproduce o añade a la cola una canción o playlist (YouTube / SoundCloud).",
    )
    @app_commands.describe(query="Nombre de la canción o enlace de YouTube / SoundCloud.")
    @app_commands.autocomplete(query=_play_autocomplete)
    async def play(self, interaction: discord.Interaction, query: str) -> None:
        check = await self._check_user_voice(interaction, require_existing_player=False)
        if check is None:
            return
        user_vc, player = check

        await interaction.response.defer()

        try:
            tracks = await self._search_tracks(query)
        except wavelink.LavalinkLoadException as exc:
            logger.warning("LavalinkLoadException para %r: %s", query, exc)
            hint = (
                " (Spotify aún no está habilitado; prueba con el nombre o enlace de YouTube/SoundCloud)."
                if _is_spotify_url(query)
                else ""
            )
            await self._send_error(
                interaction,
                f"No pude cargar esa pista o enlace.{hint}",
            )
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
                if _is_spotify_url(query)
                else ""
            )
            await self._send_error(interaction, f"No encontré resultados para `{query}`.{hint}")
            return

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

        player.home_channel = interaction.channel
        player.inactive_timeout = settings.music_inactivity_seconds
        self._cancel_alone_timer(interaction.guild.id)  # type: ignore[union-attr]

        if isinstance(tracks, wavelink.Playlist):
            for track in tracks.tracks:
                _attach_requester(track, interaction.user)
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
            _attach_requester(track, interaction.user)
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
                    # Restaurar el resto de la playlist si existía.
                    for extra_track in queued_tracks[1:]:
                        await player.queue.put_wait(extra_track)
                    await player.play(next_track, volume=player.user_volume)
                except Exception as retry_exc:
                    await self._handle_lavalink_error(interaction, retry_exc, "play_retry")
                    return

    @app_commands.command(name="skip", description="Salta a la siguiente canción en la cola.")
    async def skip(self, interaction: discord.Interaction) -> None:
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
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
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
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
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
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
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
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
        player = _get_player(interaction.guild)
        if player is None or (player.current is None and player.queue.is_empty):
            await self._send_error(interaction, "No hay música activa ni canciones en la cola.")
            return

        view = QueueView(player, page=pagina)
        await interaction.response.send_message(embed=view.build_embed(), view=view)

    @app_commands.command(
        name="nowplaying",
        description="Muestra la canción actual con botones de control.",
    )
    async def nowplaying(self, interaction: discord.Interaction) -> None:
        player = _get_player(interaction.guild)
        if player is None or player.current is None:
            await self._send_error(interaction, "No hay ninguna canción sonando ahora.")
            return

        view = NowPlayingView(self, player.guild.id, paused=player.paused)
        embed = build_now_playing_embed(player, player.current)
        await interaction.response.send_message(embed=embed, view=view)
        view.message = await interaction.original_response()
        await self._disable_old_np(player)
        player.now_playing_message = view.message

    @app_commands.command(name="volumen", description="Ajusta el volumen de reproducción (0–100).")
    @app_commands.describe(nivel="Volumen deseado entre 0 y 100.")
    async def volumen(
        self,
        interaction: discord.Interaction,
        nivel: app_commands.Range[int, 0, 100],
    ) -> None:
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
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
        check = await self._check_user_voice(interaction, require_existing_player=True)
        if check is None:
            return
        _, player = check
        assert player is not None

        mapping = {
            "off": wavelink.QueueMode.normal,
            "track": wavelink.QueueMode.loop,
            "queue": wavelink.QueueMode.loop_all,
        }
        player.queue.mode = mapping[modo.value]
        await interaction.response.send_message(
            f"Modo de repetición: **{_loop_mode_label(player.queue.mode)}**."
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

    async def _try_soundcloud_fallback(
        self,
        player: ChiyoPlayer,
        failed_track: wavelink.Playable,
    ) -> bool:
        if not _is_youtube_track(failed_track):
            return False
        if get_track_extra(failed_track, "sc_fallback_tried", False):
            return False

        author = (failed_track.author or "").strip()
        queries = [f"{failed_track.title} {author}".strip()]
        if author:
            queries.append(failed_track.title.strip())

        sc_track: wavelink.Playable | None = None
        for q in queries:
            if not q:
                continue
            try:
                results = await wavelink.Playable.search(q, source=wavelink.TrackSource.SoundCloud)
                if results and not isinstance(results, wavelink.Playlist):
                    sc_track = results[0]
                    break
            except Exception as exc:
                logger.warning("Fallo búsqueda de respaldo en SoundCloud para %r: %s", q, exc)

        if sc_track is None:
            return False

        sc_track.extras = {
            "requester_id": get_track_extra(failed_track, "requester_id"),
            "requester_name": get_track_extra(failed_track, "requester_name", "Desconocido"),
            "sc_fallback_tried": True,
        }

        try:
            if not player.playing and player.current is None:
                await player.play(sc_track, volume=player.user_volume)
            else:
                player.queue.put_at(0, sc_track)
        except Exception as exc:
            logger.warning("No se pudo iniciar respaldo SoundCloud para '%s': %s", failed_track.title, exc)
            return False

        logger.info(
            "Fallback SoundCloud aplicado en guild %s: '%s' -> '%s'",
            player.guild.id,
            failed_track.title,
            sc_track.title,
        )
        if player.home_channel is not None:
            try:
                await player.home_channel.send(
                    f"☁️ YouTube bloqueó **{failed_track.title}**; usando respaldo de SoundCloud: **{sc_track.title}**."
                )
            except discord.HTTPException:
                pass
        return True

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
            recovered = await self._try_soundcloud_fallback(player, payload.track)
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
            settings.music_inactivity_seconds,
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
            # Si Chiyo-Chan salió o fue expulsada del canal de voz, limpiar estado.
            if after.channel is None and before.channel is not None:
                self._cancel_alone_timer(guild.id)
                vc = guild.voice_client
                if isinstance(vc, ChiyoPlayer):
                    await self._disable_old_np(vc)
                await self._set_voice_meta(None)
            return

        player = _get_player(guild)
        if player is None:
            return

        bot_vc = player.channel
        if before.channel != bot_vc and after.channel != bot_vc:
            return

        if _human_members_in(bot_vc):
            self._cancel_alone_timer(guild.id)
        else:
            self._start_alone_timer(guild.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicCog(bot))
