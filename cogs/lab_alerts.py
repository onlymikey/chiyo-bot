from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from typing import Any

import aiohttp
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
RECONNECT_ALERT_MIN_DISCONNECT_SECONDS = 60.0
POWER_OUTAGE_SUPPRESS_MEDIA_SECONDS = 300.0
UNEXPECTED_REBOOT_MIN_GAP_SECONDS = 180.0
MAX_PENDING_ALERTS = 10

META_PENDING_ALERTS = "lab_pending_alerts"
META_LAST_HEARTBEAT = "lab_last_heartbeat"
META_CLEAN_SHUTDOWN = "lab_clean_shutdown"


def _is_admin_member(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _format_duration_es(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    if total < 60:
        return f"{total}s"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} h")
    if minutes:
        parts.append(f"{minutes} min")
    elif not hours and secs:
        parts.append(f"{secs} s")
    return " ".join(parts)


def _fmt_hhmm(iso_ts: str | None) -> str:
    if not iso_ts:
        return "?"
    try:
        dt = datetime.fromisoformat(iso_ts).astimezone(settings.tz)
        return dt.strftime("%H:%M %Z")
    except Exception:
        return "?"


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


def consolidate_pending_alert(
    items: list[dict[str, Any]],
    new_alert: dict[str, Any],
) -> list[dict[str, Any]]:
    """Consolida pares corte/regreso de energía o media pendientes en un solo aviso claro."""
    updated = [dict(a) for a in items]
    kind = str(new_alert.get("kind") or "")
    started_at = str(new_alert.get("started_at") or "")
    ended_at = str(new_alert.get("ended_at") or started_at)

    def _elapsed_between(start_iso: str, end_iso: str) -> str:
        try:
            s_dt = datetime.fromisoformat(start_iso)
            e_dt = datetime.fromisoformat(end_iso)
            return _format_duration_es(max(0.0, (e_dt - s_dt).total_seconds()))
        except Exception:
            return "desconocida"

    if kind == "power_restored":
        for idx in range(len(updated) - 1, -1, -1):
            if updated[idx].get("kind") == "power_outage":
                orig_start = str(updated[idx].get("started_at") or started_at)
                dur = _elapsed_between(orig_start, ended_at)
                updated[idx] = {
                    "kind": "power_cycle",
                    "title": "⚡ Corte de luz en The Lab (resuelto)",
                    "description": (
                        f"Se fue la luz aproximadamente a las **{_fmt_hhmm(orig_start)}** "
                        f"y regresó a las **{_fmt_hhmm(ended_at)}** (duración: **{dur}**).\n"
                        "Restaurando servicios automáticamente (puede tardar 1–2 minutos)."
                    ),
                    "color": OK_COLOR.value,
                    "started_at": orig_start,
                    "ended_at": ended_at,
                    "footer_time": _fmt_hhmm(ended_at),
                }
                return updated[-MAX_PENDING_ALERTS:]

    if kind == "media_up":
        for idx in range(len(updated) - 1, -1, -1):
            if updated[idx].get("kind") == "media_down":
                orig_start = str(updated[idx].get("started_at") or started_at)
                dur = _elapsed_between(orig_start, ended_at)
                updated[idx] = {
                    "kind": "media_cycle",
                    "title": "✅ Servicios de media y archivos restaurados",
                    "description": (
                        f"Estuvieron pausados entre **{_fmt_hhmm(orig_start)}** y **{_fmt_hhmm(ended_at)}** "
                        f"(duración: **{dur}**). Ya puedes usar **Navidrome**, **Jellyfin**, **Immich**, "
                        "**Nextcloud** y **Tunearr** con normalidad."
                    ),
                    "color": OK_COLOR.value,
                    "started_at": orig_start,
                    "ended_at": ended_at,
                    "footer_time": _fmt_hhmm(ended_at),
                }
                return updated[-MAX_PENDING_ALERTS:]

    updated.append(dict(new_alert))
    return updated[-MAX_PENDING_ALERTS:]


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
        self._boot_checked = False
        self._on_battery: bool = False
        self._media_ready: bool = True
        self._media_fail_streak: int = 0
        self._last_power_alert_at: float = 0.0
        self._suppress_services_until: float = 0.0
        self._disconnected_at: float | None = None
        self._disconnected_at_wall: datetime | None = None
        self._flush_lock = asyncio.Lock()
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
            self._disconnected_at_wall = settings.now()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        if self._disconnected_at is None:
            return
        downtime = time.monotonic() - self._disconnected_at
        started_wall = self._disconnected_at_wall or settings.now()
        self._disconnected_at = None
        self._disconnected_at_wall = None

        now = time.monotonic()
        if downtime >= RECONNECT_MIN_DISCONNECT_SECONDS:
            self._suppress_services_until = max(
                self._suppress_services_until,
                now + settings.lab_power_grace_seconds,
            )

        if (
            downtime >= RECONNECT_ALERT_MIN_DISCONNECT_SECONDS
            and not settings.lab_external_guardian
            and not self._on_battery
            and (now - self._last_power_alert_at) >= POWER_OUTAGE_SUPPRESS_MEDIA_SECONDS
        ):
            ended_wall = settings.now()
            dur = _format_duration_es(downtime)
            asyncio.create_task(
                self._enqueue_or_send(
                    "disconnect_recovered",
                    "🌐 Conexión de The Lab restablecida",
                    (
                        f"El servidor perdió conexión con Discord entre "
                        f"**{started_wall.strftime('%H:%M %Z')}** y **{ended_wall.strftime('%H:%M %Z')}** "
                        f"(duración: **{dur}**)."
                    ),
                    WARN_COLOR.value,
                    started_at=started_wall.isoformat(),
                    ended_at=ended_wall.isoformat(),
                )
            )
        else:
            asyncio.create_task(self._flush_pending_alerts())

    async def _load_pending_alerts(self) -> list[dict[str, Any]]:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return []
        raw = await db.get_meta(META_PENDING_ALERTS)
        if not raw:
            return []
        try:
            data = json.loads(raw)
            return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []
        except Exception:
            return []

    async def _save_pending_alerts(self, items: list[dict[str, Any]]) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return
        await db.set_meta(
            key=META_PENDING_ALERTS,
            value=json.dumps(items[-MAX_PENDING_ALERTS:], ensure_ascii=False),
            updated_at=settings.now().isoformat(),
        )

    async def _broadcast_embed(self, embed: discord.Embed, *, footer_time: str | None = None) -> tuple[int, bool]:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return 0, True
        configs = await db.list_lab_alerts_configs()
        if not configs:
            return 0, False

        sent_count = 0
        retryable_failure = False
        now_str = footer_time or settings.now().strftime("%H:%M %Z")
        embed.set_footer(text=f"La Pingüina • {now_str}")

        for cfg in configs:
            guild_id = int(cfg["guild_id"])
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            ch_id = cfg.get("alert_channel_id")
            if ch_id is None:
                continue
            channel = guild.get_channel(int(ch_id))
            if channel is None or not hasattr(channel, "send"):
                logger.warning("Canal de alertas de The Lab %s no encontrado en guild %s.", ch_id, guild_id)
                continue
            missing = _missing_channel_perms(channel, guild.me)
            if missing:
                logger.error(
                    "Faltan permisos en canal de alertas de The Lab #%s (%s) en guild %s: %s",
                    getattr(channel, "name", ch_id),
                    ch_id,
                    guild_id,
                    ", ".join(missing),
                )
                continue
            try:
                await channel.send(embed=embed)
                sent_count += 1
            except (discord.Forbidden, discord.NotFound) as exc:
                logger.error(
                    "Sin acceso al canal de alertas de The Lab %s en guild %s: %s",
                    ch_id,
                    guild_id,
                    exc,
                )
            except discord.HTTPException as exc:
                if exc.status >= 500:
                    retryable_failure = True
                logger.warning("No se pudo enviar aviso de The Lab en guild %s: %s", guild_id, exc)
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                retryable_failure = True
                logger.warning("Red no disponible al enviar aviso de The Lab en guild %s: %s", guild_id, exc)
        return sent_count, retryable_failure

    async def _flush_pending_alerts(self) -> None:
        async with self._flush_lock:
            pending = await self._load_pending_alerts()
            if not pending:
                return
            remaining: list[dict[str, Any]] = []
            for idx, item in enumerate(pending):
                embed = discord.Embed(
                    title=str(item.get("title") or "Aviso de The Lab"),
                    description=str(item.get("description") or ""),
                    color=discord.Color(int(item.get("color") or WARN_COLOR.value)),
                )
                _, retryable = await self._broadcast_embed(
                    embed,
                    footer_time=str(item.get("footer_time") or "") or None,
                )
                if retryable:
                    remaining = pending[idx:]
                    break
            await self._save_pending_alerts(remaining)

    async def _enqueue_or_send(
        self,
        kind: str,
        title: str,
        description: str,
        color: int,
        *,
        started_at: str | None = None,
        ended_at: str | None = None,
    ) -> None:
        now_iso = settings.now().isoformat()
        s_iso = started_at or now_iso
        e_iso = ended_at or s_iso
        alert = {
            "kind": kind,
            "title": title,
            "description": description,
            "color": int(color),
            "started_at": s_iso,
            "ended_at": e_iso,
            "footer_time": _fmt_hhmm(e_iso),
        }
        async with self._flush_lock:
            pending = await self._load_pending_alerts()
            pending = consolidate_pending_alert(pending, alert)
            await self._save_pending_alerts(pending)
        await self._flush_pending_alerts()

    async def _check_unexpected_reboot(self) -> None:
        if self._boot_checked:
            return
        self._boot_checked = True
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        now_wall = settings.now()
        clean = await db.get_meta(META_CLEAN_SHUTDOWN)
        last_hb_raw = await db.get_meta(META_LAST_HEARTBEAT)
        await db.set_meta(META_CLEAN_SHUTDOWN, "0", now_wall.isoformat())

        if settings.lab_external_guardian:
            return
        if clean == "1" or not last_hb_raw:
            return
        try:
            last_hb = datetime.fromisoformat(last_hb_raw)
            gap = (now_wall - last_hb).total_seconds()
        except Exception:
            return
        if gap < UNEXPECTED_REBOOT_MIN_GAP_SECONDS:
            return

        dur = _format_duration_es(gap)
        logger.warning(
            "Reinicio inesperado / corte de energía detectado en The Lab (sin heartbeat por %s).",
            dur,
        )
        await self._enqueue_or_send(
            "unexpected_reboot",
            "⚡ The Lab volvió en línea tras un corte o reinicio inesperado",
            (
                f"El servidor estuvo sin respuesta aproximadamente **{dur}** "
                f"(último registro: **{_fmt_hhmm(last_hb_raw)}**, regreso: **{now_wall.strftime('%H:%M %Z')}**).\n"
                "Los servicios se están terminando de levantar automáticamente."
            ),
            WARN_COLOR.value,
            started_at=last_hb_raw,
            ended_at=now_wall.isoformat(),
        )

    async def _send_guardian_heartbeat(self) -> None:
        url = settings.lab_guardian_url
        if not url:
            return
        headers: dict[str, str] = {}
        if settings.lab_guardian_token:
            headers["X-Guardian-Token"] = settings.lab_guardian_token
        try:
            timeout = aiohttp.ClientTimeout(total=3)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(url, headers=headers) as resp:
                    await resp.read()
        except Exception as exc:
            logger.debug("No se pudo enviar heartbeat al vigilante externo: %s", exc)

    @tasks.loop(seconds=settings.lab_alerts_interval_seconds)
    async def _lab_poll_loop(self) -> None:
        db = getattr(self.bot, "db", None)
        await self._check_unexpected_reboot()
        await self._flush_pending_alerts()
        if settings.lab_guardian_url:
            await self._send_guardian_heartbeat()

        if db is not None and db.is_connected:
            now_iso = settings.now().isoformat()
            await db.set_meta(META_LAST_HEARTBEAT, now_iso, now_iso)

        lab_health = getattr(self.bot, "lab_health", None)
        if lab_health is None:
            return

        status = await lab_health.fetch(force=True)
        if status is None:
            return

        now = time.monotonic()
        now_wall_iso = settings.now().isoformat()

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
            if not settings.lab_external_guardian:
                await self._enqueue_or_send(
                    "power_outage",
                    "⚡ Corte de luz en The Lab",
                    (
                        "El servidor pasó a respaldo de batería. "
                        "Los servicios compartidos (música, media, archivos y juegos) pueden pausarse temporalmente. "
                        "Avisaré cuando regrese la luz."
                    ),
                    CRIT_COLOR.value,
                    started_at=now_wall_iso,
                )
        elif not status.on_battery and self._on_battery:
            self._on_battery = False
            self._suppress_services_until = max(
                self._suppress_services_until,
                now + settings.lab_power_grace_seconds,
            )
            if not settings.lab_external_guardian:
                await self._enqueue_or_send(
                    "power_restored",
                    "✅ Regresó la luz en The Lab",
                    (
                        "Restaurando servicios automáticamente "
                        "(puede tardar 1–2 minutos en volver todo)."
                    ),
                    OK_COLOR.value,
                    started_at=now_wall_iso,
                    ended_at=now_wall_iso,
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
                    await self._enqueue_or_send(
                        "media_up",
                        "✅ Servicios de media y archivos de vuelta en línea",
                        "Ya puedes usar **Navidrome**, **Jellyfin**, **Immich**, **Nextcloud** y **Tunearr** con normalidad.",
                        OK_COLOR.value,
                        started_at=now_wall_iso,
                        ended_at=now_wall_iso,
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
                    await self._enqueue_or_send(
                        "media_down",
                        "⚠️ Servicios de media y archivos en mantenimiento temporal",
                        "**Navidrome**, **Jellyfin**, **Immich**, **Nextcloud** y **Tunearr** están temporalmente pausados.",
                        WARN_COLOR.value,
                        started_at=now_wall_iso,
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
            await self._enqueue_or_send(
                "service_down",
                "🔴 Servicio temporalmente fuera de línea",
                f"Por el momento {label}: {names}.",
                CRIT_COLOR.value,
                started_at=now_wall_iso,
            )
        if came_up:
            names = ", ".join(f"**{n}**" for n in came_up)
            label = "ya está disponible" if len(came_up) == 1 else "ya están disponibles"
            await self._enqueue_or_send(
                "service_up",
                "🟢 Servicio de vuelta en línea",
                f"{names} {label}.",
                OK_COLOR.value,
                started_at=now_wall_iso,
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
        missing = _missing_channel_perms(target, interaction.guild.me)
        if missing:
            await interaction.response.send_message(
                (
                    f"⚠️ Avisos públicos de The Lab guardados en {target.mention}, "
                    f"pero me faltan estos permisos allí: **{', '.join(missing)}**."
                )
            )
            return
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
