from __future__ import annotations

import logging
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import settings
from utils.lab_health import LabPublicStatus

logger = logging.getLogger(__name__)

OK_COLOR = discord.Color.from_rgb(182, 226, 107)
WARN_COLOR = discord.Color.from_rgb(226, 196, 107)
CRIT_COLOR = discord.Color.from_rgb(224, 93, 68)

SERVICE_FAIL_THRESHOLD = 3
MEDIA_DEBOUNCE_THRESHOLD = 2
RECONNECT_MIN_DISCONNECT_SECONDS = 15.0
POWER_OUTAGE_SUPPRESS_MEDIA_SECONDS = 300.0


def _is_admin_member(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _build_public_status_embed(status: LabPublicStatus) -> discord.Embed:
    all_ok = (not status.on_battery) and status.media_ready and all(s.online for s in status.services)
    color = CRIT_COLOR if status.on_battery or not status.media_ready else (OK_COLOR if all_ok else WARN_COLOR)

    embed = discord.Embed(
        title="🏠 Estado de The Lab",
        description="Resumen público de los servicios compartidos.",
        color=color,
    )

    if status.ac_online is None:
        power_txt = "⚪ Sin datos"
    elif status.on_battery:
        power_txt = "⚡ En respaldo de batería (posible corte de luz)"
    else:
        power_txt = "🟢 Normal"

    media_txt = "🟢 Disponible" if status.media_ready else "⚠️ Mantenimiento temporal"
    embed.add_field(name="Energía", value=power_txt, inline=True)
    embed.add_field(name="Media y archivos", value=media_txt, inline=True)

    if status.services:
        by_group: dict[str, list[str]] = {}
        for svc in status.services:
            icon = "🟢" if svc.online else "🔴"
            by_group.setdefault(svc.group, []).append(f"{icon} **{svc.name}**")
        for group_name, lines in by_group.items():
            embed.add_field(name=group_name, value="\n".join(lines), inline=False)

    now_str = settings.now().strftime("%Y-%m-%d %H:%M %Z")
    embed.set_footer(text=f"La Pingüina • {now_str}")
    return embed


class LabAlertsCog(commands.Cog):
    """Alertas públicas y estado simplificado (sin datos sensibles) de The Lab."""

    HELP_METADATA: dict[str, Any] = {
        "key": "thelab",
        "title": "The Lab",
        "emoji": "🏠",
        "description": "Estado público de los servicios compartidos y avisos de cortes de luz o mantenimiento.",
        "commands": [
            {
                "name": "/lab estado",
                "usage": "/lab estado",
                "description": "Muestra el estado actual de los servicios compartidos (música, media, nube).",
                "example": "/lab estado",
                "admin": False,
            },
            {
                "name": "/lab alertas",
                "usage": "/lab alertas [canal] [desactivar]",
                "description": "Configura o desactiva el canal de avisos públicos de The Lab.",
                "example": "/lab alertas canal:#avisos",
                "admin": True,
            },
            {
                "name": "/lab probar",
                "usage": "/lab probar",
                "description": "Envía un aviso de prueba al canal configurado de alertas públicas.",
                "example": "/lab probar",
                "admin": True,
            },
        ],
    }

    lab_group = app_commands.Group(
        name="lab",
        description="Estado público y alertas de The Lab.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._initialized = False
        self._on_battery: bool = False
        self._media_ready: bool = True
        self._media_fail_streak: int = 0
        self._last_power_alert_at: float = 0.0
        self._suppress_services_until: float = 0.0
        self._disconnected_at: float | None = None
        self._service_states: dict[str, bool] = {}
        self._service_names: dict[str, str] = {}
        self._service_fail_streaks: dict[str, int] = {}

    async def cog_load(self) -> None:
        if not self._lab_poll_loop.is_running():
            self._lab_poll_loop.start()

    async def cog_unload(self) -> None:
        if self._lab_poll_loop.is_running():
            self._lab_poll_loop.cancel()

    @commands.Cog.listener()
    async def on_disconnect(self) -> None:
        if self._disconnected_at is None:
            self._disconnected_at = time.monotonic()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        if self._disconnected_at is None:
            return
        downtime = time.monotonic() - self._disconnected_at
        self._disconnected_at = None
        if downtime >= RECONNECT_MIN_DISCONNECT_SECONDS:
            self._suppress_services_until = max(
                self._suppress_services_until,
                time.monotonic() + settings.lab_power_grace_seconds,
            )

    async def _broadcast_embed(self, embed: discord.Embed) -> int:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return 0
        configs = await db.list_lab_alerts_configs()
        sent_count = 0
        now_str = settings.now().strftime("%H:%M %Z")
        embed.set_footer(text=f"La Pingüina • {now_str}")
        for cfg in configs:
            guild = self.bot.get_guild(int(cfg["guild_id"]))
            if guild is None:
                continue
            ch_id = cfg.get("alert_channel_id")
            if ch_id is None:
                continue
            channel = guild.get_channel(int(ch_id))
            if channel is None or not hasattr(channel, "send"):
                continue
            try:
                await channel.send(embed=embed)
                sent_count += 1
            except discord.HTTPException as exc:
                logger.warning("No se pudo enviar aviso de The Lab en guild %s: %s", guild.id, exc)
        return sent_count

    @tasks.loop(seconds=settings.lab_alerts_interval_seconds)
    async def _lab_poll_loop(self) -> None:
        lab_health = getattr(self.bot, "lab_health", None)
        if lab_health is None:
            return

        status = await lab_health.fetch(force=True)
        if status is None:
            return

        now = time.monotonic()

        # Sembrar estado inicial sin spamear alertas al reiniciar el bot.
        if not self._initialized:
            self._initialized = True
            self._on_battery = status.on_battery
            self._media_ready = status.media_ready
            self._media_fail_streak = 0 if status.media_ready else MEDIA_DEBOUNCE_THRESHOLD
            for svc in status.services:
                self._service_states[svc.key] = svc.online
                self._service_names[svc.key] = svc.name
                self._service_fail_streaks[svc.key] = 0 if svc.online else SERVICE_FAIL_THRESHOLD
            return

        # 1. Energía (corte / regreso de luz)
        if status.on_battery and not self._on_battery:
            self._on_battery = True
            self._last_power_alert_at = now
            self._suppress_services_until = max(
                self._suppress_services_until,
                now + settings.lab_power_grace_seconds,
            )
            await self._broadcast_embed(
                discord.Embed(
                    title="⚡ Corte de luz en The Lab",
                    description=(
                        "El servidor pasó a respaldo de batería. "
                        "Los servicios compartidos (música, media, archivos y juegos) pueden pausarse temporalmente. "
                        "Avisaré cuando regrese la luz."
                    ),
                    color=CRIT_COLOR,
                )
            )
        elif not status.on_battery and self._on_battery:
            self._on_battery = False
            self._suppress_services_until = max(
                self._suppress_services_until,
                now + settings.lab_power_grace_seconds,
            )
            await self._broadcast_embed(
                discord.Embed(
                    title="✅ Regresó la luz en The Lab",
                    description=(
                        "Restaurando servicios automáticamente "
                        "(puede tardar 1–2 minutos en volver todo)."
                    ),
                    color=OK_COLOR,
                )
            )

        # 2. Almacenamiento multimedia compartido (media_ready)
        if status.media_ready:
            self._media_fail_streak = 0
            if not self._media_ready:
                self._media_ready = True
                self._suppress_services_until = max(
                    self._suppress_services_until,
                    now + settings.lab_power_grace_seconds,
                )
                if not status.on_battery:
                    await self._broadcast_embed(
                        discord.Embed(
                            title="✅ Servicios de media y archivos de vuelta en línea",
                            description="Ya puedes usar **Navidrome**, **Jellyfin**, **Immich**, **Nextcloud** y **Tunearr** con normalidad.",
                            color=OK_COLOR,
                        )
                    )
        else:
            self._media_fail_streak += 1
            if self._media_ready and self._media_fail_streak >= MEDIA_DEBOUNCE_THRESHOLD:
                self._media_ready = False
                self._suppress_services_until = max(
                    self._suppress_services_until,
                    now + settings.lab_power_grace_seconds,
                )
                recently_announced_power = (now - self._last_power_alert_at) < POWER_OUTAGE_SUPPRESS_MEDIA_SECONDS
                if not status.on_battery and not recently_announced_power:
                    await self._broadcast_embed(
                        discord.Embed(
                            title="⚠️ Servicios de media y archivos en mantenimiento temporal",
                            description="**Navidrome**, **Jellyfin**, **Immich**, **Nextcloud** y **Tunearr** están temporalmente pausados.",
                            color=WARN_COLOR,
                        )
                    )

        # 3. Servicios públicos individuales (suprimidos en corte de luz, mantenimiento o gracia)
        suppressed = status.on_battery or not status.media_ready or now < self._suppress_services_until
        if suppressed:
            for svc in status.services:
                self._service_states[svc.key] = svc.online
                self._service_names[svc.key] = svc.name
                self._service_fail_streaks[svc.key] = 0 if svc.online else SERVICE_FAIL_THRESHOLD
            return

        went_down: list[str] = []
        came_up: list[str] = []
        for svc in status.services:
            self._service_names[svc.key] = svc.name
            prev_online = self._service_states.get(svc.key)
            if prev_online is None:
                self._service_states[svc.key] = svc.online
                self._service_fail_streaks[svc.key] = 0 if svc.online else SERVICE_FAIL_THRESHOLD
                continue

            if svc.online:
                self._service_fail_streaks[svc.key] = 0
                if not prev_online:
                    self._service_states[svc.key] = True
                    came_up.append(svc.name)
            else:
                streak = self._service_fail_streaks.get(svc.key, 0) + 1
                self._service_fail_streaks[svc.key] = streak
                if prev_online and streak >= SERVICE_FAIL_THRESHOLD:
                    self._service_states[svc.key] = False
                    went_down.append(svc.name)

        if went_down:
            names = ", ".join(f"**{n}**" for n in went_down)
            label = "servicio no responde" if len(went_down) == 1 else "servicios no responden"
            await self._broadcast_embed(
                discord.Embed(
                    title="🔴 Servicio temporalmente fuera de línea",
                    description=f"Por el momento {label}: {names}.",
                    color=CRIT_COLOR,
                )
            )
        if came_up:
            names = ", ".join(f"**{n}**" for n in came_up)
            label = "ya está disponible" if len(came_up) == 1 else "ya están disponibles"
            await self._broadcast_embed(
                discord.Embed(
                    title="🟢 Servicio de vuelta en línea",
                    description=f"{names} {label}.",
                    color=OK_COLOR,
                )
            )

    @_lab_poll_loop.before_loop
    async def _before_lab_poll_loop(self) -> None:
        await self.bot.wait_until_ready()
        logger.info(
            "Alertas públicas de The Lab iniciadas (intervalo=%ds, gracia=%ds).",
            settings.lab_alerts_interval_seconds,
            settings.lab_power_grace_seconds,
        )

    # ------------------------------------------------------------------
    # Comandos Slash
    # ------------------------------------------------------------------

    @lab_group.command(
        name="estado",
        description="Muestra el estado público de los servicios compartidos de The Lab.",
    )
    async def lab_status(self, interaction: discord.Interaction) -> None:
        lab_health = getattr(self.bot, "lab_health", None)
        if lab_health is None:
            await interaction.response.send_message(
                "⚠️ El monitor de The Lab no está configurado.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        status = await lab_health.fetch(force=True)
        if status is None:
            await interaction.followup.send(
                "⚠️ No pude consultar el estado de The Lab en este momento.",
                ephemeral=True,
            )
            return

        await interaction.followup.send(embed=_build_public_status_embed(status))

    @lab_group.command(
        name="alertas",
        description="Configura o desactiva el canal de avisos públicos de The Lab (Admin).",
    )
    @app_commands.describe(
        canal="Canal donde se publicarán avisos amigables (cortes de luz, mantenimiento, servicios).",
        desactivar="Pon True para desactivar los avisos automáticos.",
    )
    async def lab_alerts(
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
            await db.update_lab_alerts_config(
                interaction.guild.id,
                updated_at=settings.now().isoformat(),
                alert_channel_id=None,
            )
            await interaction.response.send_message("🔕 Avisos públicos de The Lab desactivados.")
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        await db.update_lab_alerts_config(
            interaction.guild.id,
            updated_at=settings.now().isoformat(),
            alert_channel_id=target.id,
        )
        await interaction.response.send_message(
            f"🔔 Avisos públicos de The Lab configurados en {target.mention}."
        )

    @lab_group.command(
        name="probar",
        description="Envía un aviso de prueba al canal de alertas públicas de The Lab (Admin).",
    )
    async def lab_test(self, interaction: discord.Interaction) -> None:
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
        cfg = await db.get_lab_alerts_config(interaction.guild.id)
        ch_id = cfg.get("alert_channel_id")
        if ch_id is None:
            await interaction.response.send_message(
                "⚠️ Primero configura un canal con `/lab alertas`.",
                ephemeral=True,
            )
            return

        channel = interaction.guild.get_channel(int(ch_id))
        if channel is None or not hasattr(channel, "send"):
            await interaction.response.send_message(
                "⚠️ No encontré el canal configurado; vuelve a ejecutar `/lab alertas`.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title="✅ Prueba de avisos de The Lab",
            description="Si ves este mensaje, los avisos públicos de cortes de luz y estado de servicios están funcionando.",
            color=OK_COLOR,
        )
        now_str = settings.now().strftime("%H:%M %Z")
        embed.set_footer(text=f"La Pingüina • {now_str}")
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as exc:
            await interaction.response.send_message(
                f"⚠️ No pude enviar el mensaje en {channel.mention}: {exc}",
                ephemeral=True,
            )
            return

        await interaction.response.send_message(
            f"✅ Aviso de prueba enviado a {channel.mention}.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LabAlertsCog(bot))
