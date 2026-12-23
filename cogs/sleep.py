from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import settings
from utils.audio import ChiyoPlayer

logger = logging.getLogger(__name__)

SLEEP_COLOR = discord.Color.from_rgb(108, 92, 231)


def _format_remaining(ends_at: datetime) -> str:
    remaining = max(0, int((ends_at - settings.now()).total_seconds()))
    hours, rem = divmod(remaining, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}h {minutes:02d}m {seconds:02d}s"
    if minutes > 0:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def _format_clock(dt: datetime) -> str:
    return dt.astimezone(settings.tz).strftime("%H:%M:%S %Z")


def _human_members_in(channel: discord.abc.GuildChannel | None) -> list[discord.Member]:
    if channel is None or not hasattr(channel, "members"):
        return []
    return [m for m in channel.members if not m.bot]


@dataclass(slots=True)
class SleepTimerSession:
    guild_id: int
    voice_channel_id: int
    text_channel_id: int
    owner_id: int
    owner_name: str
    minutes: int
    ends_at: datetime
    task: asyncio.Task[None] | None = None


class SleepCog(commands.Cog):
    """Módulo 3: Sleep Timer para desconexión en seco del canal de voz."""

    HELP_METADATA: dict[str, Any] = {
        "key": "sleep",
        "title": "Sleep Timer",
        "emoji": "😴",
        "description": "Desconexión en seco programada del canal de voz (hora MX).",
        "commands": [
            {
                "name": "/sleep iniciar",
                "usage": "/sleep iniciar <minutos>",
                "description": (
                    "Programa una desconexión en seco tras 1–360 minutos. "
                    "Detiene música, limpia colas y desconecta a todos en el canal."
                ),
                "example": "/sleep iniciar minutos:30",
                "admin": False,
            },
            {
                "name": "/sleep estado",
                "usage": "/sleep estado",
                "description": "Muestra cuánto falta y la hora exacta de desconexión (CST/CDT).",
                "example": "/sleep estado",
                "admin": False,
            },
            {
                "name": "/sleep cancelar",
                "usage": "/sleep cancelar",
                "description": "Cancela el Sleep Timer activo (solo quien lo inició).",
                "example": "/sleep cancelar",
                "admin": False,
            },
        ],
    }

    sleep_group = app_commands.Group(
        name="sleep",
        description="Temporizador para desconectar en seco el canal de voz.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._timers: dict[int, SleepTimerSession] = {}

    async def cog_unload(self) -> None:
        for session in list(self._timers.values()):
            if session.task is not None and not session.task.done():
                session.task.cancel()
        self._timers.clear()

    def _cancel_timer(self, guild_id: int, reason: str) -> SleepTimerSession | None:
        session = self._timers.pop(guild_id, None)
        if session is None:
            return None
        current_task = asyncio.current_task()
        if session.task is not None and not session.task.done() and session.task is not current_task:
            session.task.cancel()
        logger.info("Sleep Timer cancelado en guild %s (motivo=%s).", guild_id, reason)
        return session

    async def _timer_worker(self, guild_id: int, session: SleepTimerSession) -> None:
        try:
            wait_seconds = max(0.0, (session.ends_at - settings.now()).total_seconds())
            await asyncio.sleep(wait_seconds)
        except asyncio.CancelledError:
            return

        # Verificar que esta sesión siga siendo la activa.
        active = self._timers.get(guild_id)
        if active is not session:
            return
        self._timers.pop(guild_id, None)

        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return

        voice_channel = guild.get_channel(session.voice_channel_id)
        vc_name = getattr(voice_channel, "name", "canal de voz")

        # 1. Limpiar cola y estado de TTS en ese canal de voz.
        drained_tts = 0
        tts_cog = self.bot.get_cog("TTSCog")
        if tts_cog is not None and hasattr(tts_cog, "clear_vc_state"):
            drained_tts = int(tts_cog.clear_vc_state(guild_id, session.voice_channel_id))

        # 2. Si Chiyo-Chan está conectada en ese VC, detener música, limpiar cola y desconectarse.
        vc = guild.voice_client
        if isinstance(vc, ChiyoPlayer) and vc.connected and vc.channel.id == session.voice_channel_id:
            music_cog = self.bot.get_cog("MusicCog")
            if music_cog is not None and hasattr(music_cog, "stop_and_disconnect"):
                await music_cog.stop_and_disconnect(vc)
            else:
                try:
                    await vc.disconnect()
                except discord.HTTPException:
                    pass
        elif vc is not None and vc.is_connected() and getattr(vc.channel, "id", None) == session.voice_channel_id:
            try:
                await vc.disconnect()
            except discord.HTTPException:
                pass

        # 2b. Si Osaka estaba en ese mismo VC (música o TTS), pedirle limpiar cola y desconectarse.
        db = getattr(self.bot, "db", None)
        if db is not None and db.is_connected:
            try:
                osaka_vc_raw = await db.get_meta("osaka_voice_channel_id")
                if osaka_vc_raw and osaka_vc_raw == str(session.voice_channel_id):
                    await db.create_osaka_command(
                        guild_id,
                        session.voice_channel_id,
                        session.text_channel_id,
                        "stop",
                        {},
                        settings.now().isoformat(),
                    )
            except Exception as exc:
                logger.warning("Sleep Timer no pudo enviar stop a Osaka: %s", exc)

        # 3. Desconectar en seco a todos los demás usuarios (incluyendo Osaka si está ahí).
        disconnected_count = 0
        if isinstance(voice_channel, (discord.VoiceChannel, discord.StageChannel)):
            bot_id = self.bot.user.id if self.bot.user is not None else None
            for member in list(voice_channel.members):
                if bot_id is not None and member.id == bot_id:
                    continue
                try:
                    await member.move_to(None, reason="Sleep Timer de Chiyo-Chan")
                    disconnected_count += 1
                except (discord.Forbidden, discord.HTTPException) as exc:
                    logger.warning(
                        "Sleep Timer no pudo desconectar a %s (%s) en '%s': %s",
                        member,
                        member.id,
                        vc_name,
                        exc,
                    )

        done_clock = _format_clock(settings.now())
        logger.info(
            "Sleep Timer finalizado en guild %s / VC '%s' (%s): desconectados=%d, tts_limpiados=%d.",
            guild_id,
            vc_name,
            done_clock,
            disconnected_count,
            drained_tts,
        )

        # Registro silencioso (sin ping/notificación sonora).
        text_channel = guild.get_channel(session.text_channel_id)
        if text_channel is not None and hasattr(text_channel, "send"):
            try:
                await text_channel.send(
                    f"💤 Sleep Timer finalizado en **{vc_name}** (`{done_clock}`): desconexión completada.",
                    silent=True,
                )
            except discord.HTTPException:
                pass

    @sleep_group.command(
        name="iniciar",
        description="Programa una desconexión en seco del canal de voz tras X minutos.",
    )
    @app_commands.describe(minutos="Minutos antes de desconectar el canal de voz (1 a 360).")
    async def sleep_start(
        self,
        interaction: discord.Interaction,
        minutos: app_commands.Range[int, 1, 360],
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        user_vc = interaction.user.voice.channel if interaction.user.voice else None
        if user_vc is None:
            await interaction.response.send_message(
                "⚠️ Primero conéctate a un canal de voz para programar el Sleep Timer.",
                ephemeral=True,
            )
            return
        if interaction.guild.afk_channel is not None and user_vc.id == interaction.guild.afk_channel.id:
            await interaction.response.send_message(
                "⚠️ No se puede programar un Sleep Timer en el canal AFK.",
                ephemeral=True,
            )
            return

        existing = self._timers.get(interaction.guild.id)
        if existing is not None:
            await interaction.response.send_message(
                (
                    f"⚠️ Ya hay un Sleep Timer activo en <#{existing.voice_channel_id}> "
                    f"(iniciado por **{existing.owner_name}**). "
                    f"Falta **{_format_remaining(existing.ends_at)}** "
                    f"(`{_format_clock(existing.ends_at)}`)."
                ),
                ephemeral=True,
            )
            return

        now = settings.now()
        ends_at = now + timedelta(minutes=minutos)
        session = SleepTimerSession(
            guild_id=interaction.guild.id,
            voice_channel_id=user_vc.id,
            text_channel_id=interaction.channel_id or 0,
            owner_id=interaction.user.id,
            owner_name=interaction.user.display_name,
            minutes=minutos,
            ends_at=ends_at,
        )
        session.task = asyncio.create_task(self._timer_worker(interaction.guild.id, session))
        self._timers[interaction.guild.id] = session

        end_epoch = int(ends_at.timestamp())
        embed = discord.Embed(
            title="😴 Sleep Timer programado",
            description=(
                f"Canal: {user_vc.mention}\n"
                f"Desconexión en seco en **{minutos} min** (<t:{end_epoch}:R>).\n"
                f"Hora exacta: **`{_format_clock(ends_at)}`**"
            ),
            color=SLEEP_COLOR,
        )
        embed.add_field(
            name="Cancelación",
            value=f"Solo {interaction.user.mention} puede cancelarlo con `/sleep cancelar`.",
            inline=False,
        )

        me = interaction.guild.me
        if me is not None and not user_vc.permissions_for(me).move_members:
            embed.add_field(
                name="Aviso de permisos",
                value=(
                    "No tengo permiso de **Mover miembros** en este canal; "
                    "al terminar detendré la música y me desconectaré, pero no podré sacar a otros usuarios."
                ),
                inline=False,
            )

        embed.set_footer(text=f"Zona horaria: {settings.timezone_name} • Sin avisos previos")
        logger.info(
            "Sleep Timer iniciado por %s (%s) en guild %s / VC '%s' por %d min (fin=%s).",
            interaction.user,
            interaction.user.id,
            interaction.guild.id,
            user_vc.name,
            minutos,
            _format_clock(ends_at),
        )
        await interaction.response.send_message(embed=embed)

    @sleep_group.command(
        name="estado",
        description="Muestra cuánto falta para que termine el Sleep Timer activo.",
    )
    async def sleep_status(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        session = self._timers.get(interaction.guild.id)
        if session is None:
            await interaction.response.send_message(
                "ℹ️ No hay ningún Sleep Timer activo en este servidor.",
                ephemeral=True,
            )
            return

        end_epoch = int(session.ends_at.timestamp())
        embed = discord.Embed(
            title="😴 Estado del Sleep Timer",
            color=SLEEP_COLOR,
        )
        embed.add_field(name="Canal", value=f"<#{session.voice_channel_id}>", inline=True)
        embed.add_field(name="Iniciado por", value=f"<@{session.owner_id}>", inline=True)
        embed.add_field(
            name="Tiempo restante",
            value=f"**{_format_remaining(session.ends_at)}** (<t:{end_epoch}:R>)",
            inline=False,
        )
        embed.add_field(
            name="Hora exacta",
            value=f"`{_format_clock(session.ends_at)}`",
            inline=False,
        )
        embed.set_footer(text=f"Zona horaria: {settings.timezone_name}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @sleep_group.command(
        name="cancelar",
        description="Cancela el Sleep Timer activo (solo quien lo inició).",
    )
    async def sleep_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        session = self._timers.get(interaction.guild.id)
        if session is None:
            await interaction.response.send_message(
                "ℹ️ No hay ningún Sleep Timer activo que cancelar.",
                ephemeral=True,
            )
            return

        if interaction.user.id != session.owner_id:
            await interaction.response.send_message(
                f"⚠️ Solo **{session.owner_name}** (<@{session.owner_id}>) puede cancelar este Sleep Timer.",
                ephemeral=True,
            )
            return

        self._cancel_timer(interaction.guild.id, reason="manual_owner")
        await interaction.response.send_message(
            f"🛑 Sleep Timer en <#{session.voice_channel_id}> cancelado por **{interaction.user.display_name}**."
        )

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        session = self._timers.get(member.guild.id)
        if session is None:
            return

        # Si Chiyo-Chan se desconectó manualmente o con /stop del canal objetivo, cancelar timer.
        if (
            self.bot.user is not None
            and member.id == self.bot.user.id
            and before.channel is not None
            and before.channel.id == session.voice_channel_id
            and after.channel is None
        ):
            self._cancel_timer(member.guild.id, reason="bot_disconnected")
            return

        # Si todos los humanos salieron del canal objetivo, cancelar timer.
        if (
            not member.bot
            and before.channel is not None
            and before.channel.id == session.voice_channel_id
            and after.channel != before.channel
            and not _human_members_in(before.channel)
        ):
            self._cancel_timer(member.guild.id, reason="channel_empty")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SleepCog(bot))
