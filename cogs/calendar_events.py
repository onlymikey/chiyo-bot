from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import settings
from utils.calendar_mx import (
    birthday_matches_today,
    build_holiday_context_message,
    check_server_anniversary,
    days_until_annual_date,
    format_date_es,
    format_dd_mm_es,
    get_mx_holidays_for_date,
    get_upcoming_mx_holidays,
    parse_dd_mm,
)

logger = logging.getLogger(__name__)

CALENDAR_COLOR = discord.Color.from_rgb(241, 196, 15)
BIRTHDAY_COLOR = discord.Color.from_rgb(255, 118, 117)
HOLIDAY_COLOR = discord.Color.from_rgb(46, 204, 113)
ANNIVERSARY_COLOR = discord.Color.from_rgb(155, 89, 182)


def _is_admin_member(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _missing_channel_perms(
    channel: discord.abc.GuildChannel,
    me: discord.Member | None,
) -> list[str]:
    if me is None or not hasattr(channel, "permissions_for"):
        return []
    perms = channel.permissions_for(me)
    missing: list[str] = []
    if not perms.view_channel:
        missing.append("Ver canal")
    if not perms.send_messages:
        missing.append("Enviar mensajes")
    if not perms.embed_links:
        missing.append("Insertar enlaces")
    return missing


def _events_for_date(guild: discord.Guild, target: date) -> list[discord.ScheduledEvent]:
    matched: list[discord.ScheduledEvent] = []
    for ev in guild.scheduled_events:
        if ev.start_time is None:
            continue
        if ev.status not in (discord.EventStatus.scheduled, discord.EventStatus.active):
            continue
        if ev.start_time.astimezone(settings.tz).date() == target:
            matched.append(ev)
    matched.sort(key=lambda e: e.start_time)
    return matched


def _upcoming_events(guild: discord.Guild, today: date, limit: int = 5) -> list[discord.ScheduledEvent]:
    items: list[discord.ScheduledEvent] = []
    for ev in guild.scheduled_events:
        if ev.start_time is None:
            continue
        if ev.status not in (discord.EventStatus.scheduled, discord.EventStatus.active):
            continue
        if ev.start_time.astimezone(settings.tz).date() >= today:
            items.append(ev)
    items.sort(key=lambda e: e.start_time)
    return items[:limit]


def _format_days_left(days_left: int) -> str:
    if days_left == 0:
        return "**¡HOY!**"
    if days_left == 1:
        return "mañana"
    return f"en {days_left} días"


class CalendarEventsCog(commands.Cog):
    """Módulos 10 y 11: Aniversario del servidor, cumpleaños, eventos y festivos MX."""

    HELP_METADATA: dict[str, Any] = {
        "key": "calendario",
        "title": "Calendario MX",
        "emoji": "📅",
        "description": "Aniversario de La Pingüina, cumpleaños, eventos de Discord y festivos oficiales de México (hora MX).",
        "commands": [
            {
                "name": "/cumple registrar",
                "usage": "/cumple registrar <DD/MM>",
                "description": "Registra o actualiza tu cumpleaños en La Pingüina.",
                "example": "/cumple registrar fecha:15/08",
                "admin": False,
            },
            {
                "name": "/cumple listar",
                "usage": "/cumple listar",
                "description": "Lista los cumpleaños registrados ordenados por proximidad.",
                "example": "/cumple listar",
                "admin": False,
            },
            {
                "name": "/cumple borrar",
                "usage": "/cumple borrar [usuario]",
                "description": "Borra tu cumpleaños (Admins pueden borrar el de otro usuario).",
                "example": "/cumple borrar",
                "admin": False,
            },
            {
                "name": "/calendario hoy",
                "usage": "/calendario hoy",
                "description": "Muestra qué se celebra hoy en México y en La Pingüina.",
                "example": "/calendario hoy",
                "admin": False,
            },
            {
                "name": "/calendario proximos",
                "usage": "/calendario proximos",
                "description": "Próximos festivos oficiales MX, cumpleaños y eventos programados.",
                "example": "/calendario proximos",
                "admin": False,
            },
            {
                "name": "/calendario canal",
                "usage": "/calendario canal [canal] [desactivar]",
                "description": "Configura o desactiva el canal de anuncios diarios matutinos.",
                "example": "/calendario canal canal:#general",
                "admin": True,
            },
            {
                "name": "/calendario probar",
                "usage": "/calendario probar [publicar]",
                "description": "Vista previa efímera o envío real de prueba al canal configurado.",
                "example": "/calendario probar publicar:True",
                "admin": True,
            },
        ],
    }

    cumple_group = app_commands.Group(
        name="cumple",
        description="Registra y consulta los cumpleaños en La Pingüina.",
    )
    calendario_group = app_commands.Group(
        name="calendario",
        description="Aniversario, eventos y días festivos de México (hora MX).",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._perm_warned_dates: set[tuple[int, str]] = set()

    async def cog_load(self) -> None:
        if not self._daily_check.is_running():
            self._daily_check.start()

    async def cog_unload(self) -> None:
        if self._daily_check.is_running():
            self._daily_check.cancel()

    async def _build_daily_embeds(
        self,
        guild: discord.Guild,
        today: date,
    ) -> tuple[list[tuple[str | None, discord.Embed]], list[int]]:
        """Construye los anuncios diarios como lista de (content_opcional, embed) y los IDs de cumpleañeros."""
        items: list[tuple[str | None, discord.Embed]] = []
        birthday_user_ids: list[int] = []
        date_str = format_date_es(today)

        # 1. Aniversario del servidor (Módulo 10)
        created_local = guild.created_at.astimezone(settings.tz).date()
        years = check_server_anniversary(created_local, today)
        if years is not None:
            word = "año" if years == 1 else "años"
            embed = discord.Embed(
                title=f"🎊 ¡Feliz aniversario #{years} de {guild.name}!",
                description=(
                    f"Hoy celebramos **{years} {word}** desde que nació **{guild.name}** "
                    f"(`{format_date_es(created_local)}`).\n"
                    "¡Alcemos la copa por toda la banda de *La Pingüina* y por muchos años más compartiendo aquí! 🥂🐧"
                ),
                color=ANNIVERSARY_COLOR,
            )
            if guild.icon is not None:
                embed.set_thumbnail(url=guild.icon.url)
            embed.set_footer(text=f"{date_str} • {settings.timezone_name}")
            items.append((None, embed))

        # 2. Cumpleaños del día (Módulo 11)
        db = self.bot.db  # type: ignore[attr-defined]
        all_bdays = await db.list_birthdays(guild.id)
        today_bdays = [b for b in all_bdays if birthday_matches_today(int(b["day"]), int(b["month"]), today)]
        if today_bdays:
            birthday_user_ids = [int(b["user_id"]) for b in today_bdays]
            mention_pings = " ".join(f"<@{uid}>" for uid in birthday_user_ids)
            if len(today_bdays) == 1:
                b = today_bdays[0]
                bday_title = f"🎉 ¡Feliz cumpleaños, {b['display_name']}!"
                bday_desc = (
                    f"🎂 ¡Hoy es cumpleaños de <@{b['user_id']}> (**{b['display_name']}**)!\n"
                    "¡Caigan todos a felicitarlo(a) y que se la pase con todo hoy en *La Pingüina*! 🎉🥳"
                )
            else:
                mentions = "\n".join(
                    f"🎂 <@{b['user_id']}> (**{b['display_name']}**)"
                    for b in today_bdays
                )
                bday_title = "🎉 ¡Hoy tenemos cumpleaños en La Pingüina!"
                bday_desc = (
                    f"Hoy celebramos el cumpleaños de:\n{mentions}\n\n"
                    "¡Caigan todos a felicitarlos y que se la pasen con todo hoy! 🥳🎈"
                )
            embed = discord.Embed(
                title=bday_title,
                description=bday_desc,
                color=BIRTHDAY_COLOR,
            )
            embed.set_footer(text=f"{date_str} • {settings.timezone_name}")
            items.append((f"🎉 ¡Feliz cumpleaños {mention_pings}!", embed))

        # 3. Días festivos oficiales y fechas culturales de México (Módulo 11)
        mx_info = get_mx_holidays_for_date(today)
        holiday_msg = build_holiday_context_message(today, mx_info)
        if holiday_msg is not None:
            h_title, h_desc = holiday_msg
            embed = discord.Embed(
                title=h_title,
                description=h_desc,
                color=HOLIDAY_COLOR,
            )
            embed.set_footer(text=f"{date_str} • {settings.timezone_name}")
            items.append((None, embed))

        # 4. Eventos programados de Discord para hoy (Módulo 11)
        today_events = _events_for_date(guild, today)
        if today_events:
            ev_lines: list[str] = []
            for ev in today_events[:10]:
                start_local = ev.start_time.astimezone(settings.tz)
                epoch = int(start_local.timestamp())
                ev_lines.append(
                    f"• **{ev.name}** — `{start_local.strftime('%H:%M %Z')}` (<t:{epoch}:R>)"
                )
            embed = discord.Embed(
                title="📌 Eventos programados para hoy",
                description="\n".join(ev_lines),
                color=CALENDAR_COLOR,
            )
            embed.set_footer(text=f"{date_str} • {settings.timezone_name}")
            items.append((None, embed))

        return items, birthday_user_ids

    @tasks.loop(minutes=5)
    async def _daily_check(self) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        now = settings.now()
        if (now.hour, now.minute) < (settings.calendar_daily_hour, settings.calendar_daily_minute):
            return

        today = now.date()
        today_iso = today.isoformat()

        configs = await db.list_calendar_configs()
        for cfg in configs:
            guild_id = int(cfg["guild_id"])
            if cfg.get("last_announced_date") == today_iso:
                continue

            guild = self.bot.get_guild(guild_id)
            ch_id = int(cfg["announce_channel_id"])
            channel = guild.get_channel(ch_id) if guild else None
            if guild is None or channel is None or not hasattr(channel, "send"):
                continue

            items, _ = await self._build_daily_embeds(guild, today)
            if not items:
                await db.update_calendar_config(
                    guild_id,
                    updated_at=now.isoformat(),
                    last_announced_date=today_iso,
                )
                logger.info("Calendario diario %s en guild %s: sin anuncios hoy.", today_iso, guild_id)
                continue

            missing = _missing_channel_perms(channel, guild.me)
            warn_key = (guild_id, today_iso)
            if missing:
                if warn_key not in self._perm_warned_dates:
                    self._perm_warned_dates.add(warn_key)
                    logger.error(
                        "No puedo publicar el anuncio de calendario (%s) en #%s (%s) en guild %s: faltan permisos [%s]. Reintentaré automáticamente cuando se corrijan.",
                        today_iso,
                        getattr(channel, "name", ch_id),
                        ch_id,
                        guild_id,
                        ", ".join(missing),
                    )
                continue

            sent_count = 0
            had_perm_error = False
            had_retryable_error = False
            for content, embed in items:
                try:
                    if content:
                        await channel.send(content=content, embed=embed)
                    else:
                        await channel.send(embed=embed)
                    sent_count += 1
                except discord.Forbidden as exc:
                    had_perm_error = True
                    if warn_key not in self._perm_warned_dates:
                        self._perm_warned_dates.add(warn_key)
                        logger.error(
                            "403 sin permisos enviando anuncio de calendario (%s) en #%s (%s) en guild %s: %s",
                            today_iso,
                            getattr(channel, "name", ch_id),
                            ch_id,
                            guild_id,
                            exc,
                        )
                except discord.HTTPException as exc:
                    if exc.status >= 500:
                        had_retryable_error = True
                    logger.warning(
                        "No se pudo enviar anuncio diario de calendario en guild %s: %s",
                        guild_id,
                        exc,
                    )
                except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                    had_retryable_error = True
                    logger.warning(
                        "Red no disponible enviando anuncio diario de calendario en guild %s: %s",
                        guild_id,
                        exc,
                    )

            if not had_perm_error and not had_retryable_error and sent_count > 0:
                self._perm_warned_dates.discard(warn_key)
                await db.update_calendar_config(
                    guild_id,
                    updated_at=now.isoformat(),
                    last_announced_date=today_iso,
                )
                logger.info(
                    "Anuncio diario de calendario (%s) enviado en #%s (%s) en guild %s (%d/%d embed(s)).",
                    today_iso,
                    getattr(channel, "name", ch_id),
                    ch_id,
                    guild_id,
                    sent_count,
                    len(items),
                )
            elif had_perm_error or had_retryable_error:
                logger.warning(
                    "Anuncio diario de calendario (%s) en guild %s quedó pendiente para reintento (enviados=%d/%d).",
                    today_iso,
                    guild_id,
                    sent_count,
                    len(items),
                )

    @_daily_check.before_loop
    async def _before_daily_check(self) -> None:
        await self.bot.wait_until_ready()
        logger.info(
            "Scheduler de calendario iniciado (%02d:%02d %s).",
            settings.calendar_daily_hour,
            settings.calendar_daily_minute,
            settings.timezone_name,
        )

    # ------------------------------------------------------------------
    # Comandos /cumple
    # ------------------------------------------------------------------

    @cumple_group.command(
        name="registrar",
        description="Registra o actualiza tu cumpleaños en formato DD/MM.",
    )
    @app_commands.describe(fecha="Tu fecha de cumpleaños en formato DD/MM (ej. 15/08).")
    async def cumple_register(self, interaction: discord.Interaction, fecha: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        try:
            day, month = parse_dd_mm(fecha)
        except ValueError as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return

        await self.bot.db.set_birthday(  # type: ignore[attr-defined]
            interaction.guild.id,
            interaction.user.id,
            interaction.user.display_name,
            day,
            month,
            settings.now().isoformat(),
        )
        days_left = days_until_annual_date(day, month, settings.now().date())
        await interaction.response.send_message(
            (
                f"🎂 ¡Cumpleaños registrado para **{interaction.user.display_name}**: "
                f"**{format_dd_mm_es(day, month)}** ({_format_days_left(days_left)})!"
            ),
            ephemeral=True,
        )

    @cumple_group.command(
        name="listar",
        description="Muestra la lista de cumpleaños registrados en La Pingüina.",
    )
    async def cumple_list(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        rows = await self.bot.db.list_birthdays(interaction.guild.id)  # type: ignore[attr-defined]
        if not rows:
            await interaction.response.send_message(
                "ℹ️ Todavía no hay cumpleaños registrados. Usa `/cumple registrar DD/MM`.",
                ephemeral=True,
            )
            return

        today = settings.now().date()
        enriched = [
            (days_until_annual_date(int(r["day"]), int(r["month"]), today), r)
            for r in rows
        ]
        enriched.sort(key=lambda item: (item[0], str(item[1]["display_name"]).lower()))

        lines = [
            f"• **{format_dd_mm_es(int(r['day']), int(r['month']))}** — <@{r['user_id']}> ({_format_days_left(days)})"
            for days, r in enriched[:30]
        ]
        embed = discord.Embed(
            title=f"🎂 Cumpleaños de {interaction.guild.name}",
            description="\n".join(lines)[:4000],
            color=BIRTHDAY_COLOR,
        )
        embed.set_footer(text=f"Total: {len(rows)} • Hoy: {format_date_es(today)}")
        await interaction.response.send_message(embed=embed)

    @cumple_group.command(
        name="borrar",
        description="Elimina tu cumpleaños registrado (Admins pueden borrar el de otro miembro).",
    )
    @app_commands.describe(usuario="Opcional (solo Admin): usuario cuyo cumpleaños quieres borrar.")
    async def cumple_delete(
        self,
        interaction: discord.Interaction,
        usuario: discord.Member | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        target = usuario or interaction.user
        if target.id != interaction.user.id and not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Solo un **Administrador** puede borrar el cumpleaños de otra persona.",
                ephemeral=True,
            )
            return

        deleted = await self.bot.db.delete_birthday(interaction.guild.id, target.id)  # type: ignore[attr-defined]
        if not deleted:
            await interaction.response.send_message(
                f"ℹ️ No encontré un cumpleaños registrado para {target.mention}.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"🗑️ Cumpleaños de {target.mention} eliminado.",
            ephemeral=True,
        )

    # ------------------------------------------------------------------
    # Comandos /calendario
    # ------------------------------------------------------------------

    @calendario_group.command(
        name="hoy",
        description="Muestra los festivos MX, cumpleaños, aniversario y eventos de hoy.",
    )
    async def cal_today(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo dentro del servidor.", ephemeral=True)
            return

        today = settings.now().date()
        created_local = interaction.guild.created_at.astimezone(settings.tz).date()
        anniv_days = days_until_annual_date(created_local.day, created_local.month, today)
        mx_info = get_mx_holidays_for_date(today)
        today_events = _events_for_date(interaction.guild, today)

        rows = await self.bot.db.list_birthdays(interaction.guild.id)  # type: ignore[attr-defined]
        today_bdays = [b for b in rows if birthday_matches_today(int(b["day"]), int(b["month"]), today)]

        embed = discord.Embed(
            title=f"📅 {format_date_es(today)}",
            color=CALENDAR_COLOR,
        )

        # Festivos MX
        mx_lines: list[str] = []
        if mx_info["official"]:
            puente = " *(¡Puente!)*" if mx_info["is_puente"] else ""
            mx_lines.append(f"🇲🇽 Oficial: **{', '.join(mx_info['official'])}**{puente}")
        if mx_info["cultural"]:
            mx_lines.append(f"✨ {mx_info['cultural'][0]}: {mx_info['cultural'][1]}")
        if not mx_lines:
            next_h = get_upcoming_mx_holidays(today, limit=1)
            if next_h:
                nh = next_h[0]
                mx_lines.append(
                    f"Día normal. Próximo oficial: **{nh['name']}** ({format_dd_mm_es(nh['date'].day, nh['date'].month)}, {_format_days_left(nh['days_left'])})."
                )
            else:
                mx_lines.append("Sin festivos oficiales registrados hoy.")
        embed.add_field(name="México", value="\n".join(mx_lines), inline=False)

        # Cumpleaños
        if today_bdays:
            bday_text = ", ".join(f"<@{b['user_id']}>" for b in today_bdays)
        else:
            bday_text = "Ninguno hoy."
        embed.add_field(name="Cumpleaños hoy", value=bday_text, inline=True)

        # Aniversario del servidor
        next_years = today.year - created_local.year
        if anniv_days == 0 and next_years >= 1:
            anniv_text = f"🎊 **¡HOY!** ({next_years} años)"
        else:
            anniv_text = f"{_format_days_left(anniv_days)} ({format_dd_mm_es(created_local.day, created_local.month)})"
        embed.add_field(name="Aniversario del server", value=anniv_text, inline=True)

        # Eventos de Discord
        if today_events:
            ev_lines = [
                f"• **{ev.name}** — `{ev.start_time.astimezone(settings.tz).strftime('%H:%M %Z')}`"
                for ev in today_events[:5]
            ]
            embed.add_field(name="Eventos hoy", value="\n".join(ev_lines), inline=False)
        else:
            embed.add_field(name="Eventos hoy", value="No hay eventos programados para hoy.", inline=False)

        embed.set_footer(text=f"Zona horaria: {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)

    @calendario_group.command(
        name="proximos",
        description="Lista los próximos festivos MX, cumpleaños y eventos de Discord.",
    )
    async def cal_upcoming(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo dentro del servidor.", ephemeral=True)
            return

        today = settings.now().date()
        embed = discord.Embed(
            title="🗓️ Próximas fechas — La Pingüina",
            color=CALENDAR_COLOR,
        )

        # 1. Próximos festivos oficiales MX
        upcoming_mx = get_upcoming_mx_holidays(today, limit=5)
        if upcoming_mx:
            mx_lines = [
                f"• **{format_dd_mm_es(h['date'].day, h['date'].month)}** — {h['name']}"
                f"{' 🏖️' if h['is_puente'] else ''} ({_format_days_left(h['days_left'])})"
                for h in upcoming_mx
            ]
            embed.add_field(name="🇲🇽 Próximos festivos oficiales (MX)", value="\n".join(mx_lines), inline=False)

        # 2. Próximos cumpleaños
        rows = await self.bot.db.list_birthdays(interaction.guild.id)  # type: ignore[attr-defined]
        if rows:
            enriched = sorted(
                ((days_until_annual_date(int(r["day"]), int(r["month"]), today), r) for r in rows),
                key=lambda x: x[0],
            )[:5]
            b_lines = [
                f"• **{format_dd_mm_es(int(r['day']), int(r['month']))}** — <@{r['user_id']}> ({_format_days_left(d)})"
                for d, r in enriched
            ]
            embed.add_field(name="🎂 Próximos cumpleaños", value="\n".join(b_lines), inline=False)
        else:
            embed.add_field(name="🎂 Próximos cumpleaños", value="Sin registros aún.", inline=False)

        # 3. Próximos eventos de Discord
        upcoming_ev = _upcoming_events(interaction.guild, today, limit=5)
        if upcoming_ev:
            ev_lines = []
            for ev in upcoming_ev:
                dt_local = ev.start_time.astimezone(settings.tz)
                ev_lines.append(
                    f"• **{dt_local.strftime('%d/%m %H:%M %Z')}** — {ev.name} (<t:{int(dt_local.timestamp())}:R>)"
                )
            embed.add_field(name="📌 Próximos eventos", value="\n".join(ev_lines), inline=False)
        else:
            embed.add_field(name="📌 Próximos eventos", value="No hay eventos programados.", inline=False)

        embed.set_footer(text=f"🏖️ = Puente (lunes/viernes) • {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)

    @calendario_group.command(
        name="canal",
        description="Configura o desactiva el canal para los anuncios matutinos diarios (Admin).",
    )
    @app_commands.describe(
        canal="Canal de texto donde se publicarán cumpleaños, aniversario, eventos y festivos MX.",
        desactivar="Pon True para desactivar los anuncios diarios.",
    )
    async def cal_channel(
        self,
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
        desactivar: bool = False,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo dentro del servidor.", ephemeral=True)
            return
        if not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Necesitas permisos de **Administrador** o **Administrar servidor**.",
                ephemeral=True,
            )
            return

        db = self.bot.db  # type: ignore[attr-defined]
        if desactivar:
            await db.update_calendar_config(
                interaction.guild.id,
                updated_at=settings.now().isoformat(),
                announce_channel_id=None,
            )
            await interaction.response.send_message("🔕 Anuncios diarios de calendario desactivados.")
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        current_cfg = await db.get_calendar_config(interaction.guild.id)
        today_iso = settings.now().date().isoformat()
        update_kwargs: dict[str, Any] = {
            "updated_at": settings.now().isoformat(),
            "announce_channel_id": target.id,
        }
        if current_cfg.get("announce_channel_id") != target.id and current_cfg.get("last_announced_date") == today_iso:
            update_kwargs["last_announced_date"] = None
        await db.update_calendar_config(interaction.guild.id, **update_kwargs)

        missing = _missing_channel_perms(target, interaction.guild.me)
        if missing:
            await interaction.response.send_message(
                (
                    f"⚠️ Anuncios diarios guardados en {target.mention}, pero me faltan estos permisos allí: "
                    f"**{', '.join(missing)}**.\n"
                    "Dámelos en la configuración del canal (o usa otro canal) y probaré con `/calendario probar publicar:True`."
                )
            )
            return

        await interaction.response.send_message(
            (
                f"📅 Anuncios diarios configurados en {target.mention} "
                f"(a partir de las **{settings.calendar_daily_hour:02d}:{settings.calendar_daily_minute:02d} {settings.timezone_name}**)."
            )
        )

    @calendario_group.command(
        name="probar",
        description="Vista previa efímera o envío de prueba al canal de calendario (Admin).",
    )
    @app_commands.describe(
        publicar="Pon True para enviar un mensaje de prueba real al canal configurado.",
    )
    async def cal_preview(
        self,
        interaction: discord.Interaction,
        publicar: bool = False,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo dentro del servidor.", ephemeral=True)
            return
        if not _is_admin_member(interaction.user):
            await interaction.response.send_message(
                "⚠️ Necesitas permisos de **Administrador** o **Administrar servidor**.",
                ephemeral=True,
            )
            return

        today = settings.now().date()
        items, _ = await self._build_daily_embeds(interaction.guild, today)

        if publicar:
            cfg = await self.bot.db.get_calendar_config(interaction.guild.id)  # type: ignore[attr-defined]
            ch_id = cfg.get("announce_channel_id")
            if ch_id is None:
                await interaction.response.send_message(
                    "⚠️ Primero configura un canal con `/calendario canal`.",
                    ephemeral=True,
                )
                return
            channel = interaction.guild.get_channel(int(ch_id))
            if channel is None or not hasattr(channel, "send"):
                await interaction.response.send_message(
                    "⚠️ No encontré el canal configurado; vuelve a ejecutar `/calendario canal`.",
                    ephemeral=True,
                )
                return
            missing = _missing_channel_perms(channel, interaction.guild.me)
            if missing:
                await interaction.response.send_message(
                    f"⚠️ No puedo publicar en {channel.mention}: me faltan permisos (**{', '.join(missing)}**).",
                    ephemeral=True,
                )
                return

            payloads = items or [
                (
                    None,
                    discord.Embed(
                        title="✅ Prueba de anuncios de calendario",
                        description=(
                            f"Si ves este mensaje, ya tengo permisos para publicar fechas importantes en {channel.mention}.\n"
                            f"*(Hoy `{format_date_es(today)}` no hay festivos, cumpleaños ni eventos programados.)*"
                        ),
                        color=CALENDAR_COLOR,
                    ).set_footer(text=f"{settings.timezone_name}"),
                )
            ]
            try:
                for content, embed in payloads:
                    if content:
                        await channel.send(content=content, embed=embed)
                    else:
                        await channel.send(embed=embed)
            except discord.HTTPException as exc:
                await interaction.response.send_message(
                    f"⚠️ No pude publicar en {channel.mention}: `{exc}`",
                    ephemeral=True,
                )
                return
            await interaction.response.send_message(
                f"✅ Anuncio de prueba enviado correctamente a {channel.mention}.",
                ephemeral=True,
            )
            return

        if not items:
            await interaction.response.send_message(
                f"ℹ️ Hoy (`{format_date_es(today)}`) no hay cumpleaños, aniversario, festivos MX ni eventos programados; "
                "el bot permanecerá en silencio. *(Usa `publicar:True` para probar permisos en el canal.)*",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            content="👀 Vista previa del anuncio matutino de hoy (sin menciones reales):",
            embeds=[embed for _, embed in items],
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CalendarEventsCog(bot))
