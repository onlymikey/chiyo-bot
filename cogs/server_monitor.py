from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import settings
from utils.server_query import (
    DEFAULT_PORTS,
    SERVER_TYPE_LABELS,
    ServerSnapshot,
    diff_snapshots,
    parse_host_port,
    query_server,
)

logger = logging.getLogger(__name__)

ONLINE_COLOR = discord.Color.from_rgb(46, 204, 113)
OFFLINE_COLOR = discord.Color.from_rgb(231, 76, 60)
PANEL_COLOR = discord.Color.from_rgb(52, 152, 219)
OFFLINE_DEBOUNCE_THRESHOLD = 2
STARTUP_GRACE_SECONDS = 60.0
RECONNECT_MIN_DISCONNECT_SECONDS = 15.0
MASS_FLAP_WINDOW_SECONDS = 300.0


def _is_admin_member(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


def _format_players_block(snap: ServerSnapshot) -> str:
    header = f"**{snap.players_online}/{snap.players_max}**"
    if snap.player_names:
        listed = ", ".join(snap.player_names[:20])
        if len(snap.player_names) > 20:
            listed += f" (+{len(snap.player_names) - 20} más)"
        return f"{header}\n{listed}"
    if snap.players_online > 0 and not snap.player_list_supported:
        return f"{header}\n*(Lista de nombres oculta por el servidor)*"
    return header


def _build_single_server_embed(server: dict[str, Any], snap: ServerSnapshot) -> discord.Embed:
    stype = str(server["server_type"])
    type_label = SERVER_TYPE_LABELS.get(stype, stype)
    badge = "🟢 ONLINE" if snap.online else "🔴 OFFLINE"

    embed = discord.Embed(
        title=f"{server['name']} — {badge}",
        description=f"Tipo: **{type_label}** • Dirección: `{server['address']}`",
        color=ONLINE_COLOR if snap.online else OFFLINE_COLOR,
    )

    if snap.online:
        embed.add_field(name="Jugadores", value=_format_players_block(snap), inline=False)
        if snap.version:
            embed.add_field(name="Versión", value=f"`{snap.version}`", inline=True)
        if snap.map_name:
            embed.add_field(name="Mapa", value=f"`{snap.map_name}`", inline=True)
        if snap.latency_ms is not None:
            embed.add_field(name="Latencia", value=f"`{snap.latency_ms} ms`", inline=True)
        if snap.motd:
            embed.add_field(name="Info / MOTD", value=snap.motd, inline=False)
    else:
        embed.add_field(
            name="Estado",
            value="Sin respuesta en este momento.",
            inline=False,
        )

    now_str = settings.now().strftime("%Y-%m-%d %H:%M:%S %Z")
    embed.set_footer(text=f"La Pingüina • {now_str}")
    return embed


def _build_panel_embed(
    servers: list[dict[str, Any]],
    snapshots: dict[int, ServerSnapshot],
    *,
    title: str = "🖥️ Estado de Servidores — La Pingüina",
) -> discord.Embed:
    any_online = any(
        snapshots.get(int(s["id"])) is not None and snapshots[int(s["id"])].online
        for s in servers
    )
    embed = discord.Embed(
        title=title,
        color=PANEL_COLOR if servers and any_online else OFFLINE_COLOR if servers else PANEL_COLOR,
    )

    if not servers:
        embed.description = "No hay servidores registrados todavía. Usa `/server agregar`."
    else:
        for srv in servers[:25]:
            sid = int(srv["id"])
            snap = snapshots.get(sid)
            type_label = SERVER_TYPE_LABELS.get(str(srv["server_type"]), str(srv["server_type"]))
            if snap is None:
                field_name = f"⏳ {srv['name']}"
                field_val = f"Consultando `{srv['address']}` ({type_label})..."
            elif snap.online:
                field_name = f"🟢 {srv['name']} ({snap.players_online}/{snap.players_max})"
                parts = [f"IP: `{srv['address']}`", f"Tipo: {type_label}"]
                if snap.version:
                    parts.append(f"Ver: `{snap.version}`")
                if snap.map_name:
                    parts.append(f"Mapa: `{snap.map_name}`")
                if snap.latency_ms is not None:
                    parts.append(f"Ping: `{snap.latency_ms} ms`")
                if snap.player_names:
                    joined = ", ".join(snap.player_names[:15])
                    if len(snap.player_names) > 15:
                        joined += f" (+{len(snap.player_names) - 15})"
                    parts.append(f"Jugadores: {joined}")
                field_val = "\n".join(parts)
            else:
                field_name = f"🔴 {srv['name']} (Offline)"
                field_val = f"IP: `{srv['address']}`\nTipo: {type_label}"
            embed.add_field(name=field_name, value=field_val[:1024], inline=False)

    now_str = settings.now().strftime("%Y-%m-%d %H:%M:%S %Z")
    embed.set_footer(
        text=f"Actualizado: {now_str} • Cada {settings.server_monitor_interval_seconds}s"
    )
    return embed


class ServerMonitorCog(commands.Cog):
    """Módulo 6: Alertas y estado de servidores de juegos (mcstatus / python-a2s)."""

    HELP_METADATA: dict[str, Any] = {
        "key": "servidores",
        "title": "Servidores",
        "emoji": "🖥️",
        "description": "Estado y alertas plug-and-play de servidores Minecraft y Source/Steam (A2S).",
        "commands": [
            {
                "name": "/status",
                "usage": "/status [nombre]",
                "description": "Consulta al momento el estado de todos los servidores o uno específico.",
                "example": "/status nombre:Minecraft",
                "admin": False,
            },
            {
                "name": "/server listar",
                "usage": "/server listar",
                "description": "Lista los servidores registrados y los canales de alertas/panel.",
                "example": "/server listar",
                "admin": False,
            },
            {
                "name": "/server agregar",
                "usage": "/server agregar <nombre> <direccion> <tipo>",
                "description": "Registra un servidor (Minecraft Java/Bedrock o Source/Steam A2S).",
                "example": "/server agregar nombre:MC direccion:mc.ejemplo.com:25565 tipo:mc_java",
                "admin": True,
            },
            {
                "name": "/server quitar",
                "usage": "/server quitar <nombre>",
                "description": "Elimina un servidor del monitoreo.",
                "example": "/server quitar nombre:MC",
                "admin": True,
            },
            {
                "name": "/server alertas",
                "usage": "/server alertas [canal] [desactivar]",
                "description": "Configura o desactiva el canal de alertas de encendido/apagado y jugadores.",
                "example": "/server alertas canal:#servidores",
                "admin": True,
            },
            {
                "name": "/server panel",
                "usage": "/server panel [canal] [desactivar]",
                "description": "Crea o desactiva un mensaje fijo que se actualiza automáticamente.",
                "example": "/server panel canal:#estado-servers",
                "admin": True,
            },
        ],
    }

    server_group = app_commands.Group(
        name="server",
        description="Administra el monitoreo de servidores de juegos.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._snapshots: dict[int, ServerSnapshot] = {}
        self._fail_streaks: dict[int, int] = {}
        self._initialized_ids: set[int] = set()
        self._power_outage_active: bool = False
        self._suppress_alerts_until: float = time.monotonic() + STARTUP_GRACE_SECONDS
        self._disconnected_at: float | None = None
        self._all_dropped_recently: dict[int, float] = {}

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
            now = time.monotonic()
            self._suppress_alerts_until = max(
                self._suppress_alerts_until,
                now + settings.lab_power_grace_seconds,
            )
            logger.info(
                "Reconexión tras corte de red (%.0fs); suprimiendo alertas de servidores por %ds.",
                downtime,
                settings.lab_power_grace_seconds,
            )

    async def _update_outage_suppression(self) -> bool:
        now = time.monotonic()
        lab_health = getattr(self.bot, "lab_health", None)
        if lab_health is not None:
            status = await lab_health.fetch()
            if status is not None:
                in_outage = status.on_battery or not status.media_ready
                if in_outage:
                    if not self._power_outage_active:
                        logger.info(
                            "Corte de energía o almacenamiento detectado (on_battery=%s, media_ready=%s); suprimiendo alertas de servidores.",
                            status.on_battery,
                            status.media_ready,
                        )
                    self._power_outage_active = True
                    self._suppress_alerts_until = max(
                        self._suppress_alerts_until,
                        now + settings.lab_power_grace_seconds,
                    )
                elif self._power_outage_active:
                    self._power_outage_active = False
                    self._suppress_alerts_until = max(
                        self._suppress_alerts_until,
                        now + settings.lab_power_grace_seconds,
                    )
                    logger.info(
                        "Energía/almacenamiento restaurado; manteniendo gracia de %ds para evitar falsos positivos.",
                        settings.lab_power_grace_seconds,
                    )
        return self._power_outage_active or now < self._suppress_alerts_until

    async def cog_load(self) -> None:
        if not self._poll_loop.is_running():
            self._poll_loop.start()

    async def cog_unload(self) -> None:
        if self._poll_loop.is_running():
            self._poll_loop.cancel()

    async def _server_name_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        if interaction.guild is None:
            return []
        servers = await self.bot.db.list_game_servers(interaction.guild.id)  # type: ignore[attr-defined]
        needle = current.lower().strip()
        choices: list[app_commands.Choice[str]] = []
        for srv in servers:
            name = str(srv["name"])
            if not needle or needle in name.lower():
                choices.append(app_commands.Choice(name=name[:100], value=name[:100]))
        return choices[:25]

    async def _send_alerts(
        self,
        guild: discord.Guild,
        alert_channel_id: int | None,
        server: dict[str, Any],
        diff: dict[str, Any],
        curr: ServerSnapshot,
    ) -> None:
        if alert_channel_id is None:
            return
        channel = guild.get_channel(alert_channel_id)
        if channel is None or not hasattr(channel, "send"):
            return

        now_str = settings.now().strftime("%H:%M:%S %Z")
        embeds: list[discord.Embed] = []

        if diff["state_changed"] == "online":
            embed = discord.Embed(
                title=f"🟢 Servidor ENCENDIDO — {server['name']}",
                description=f"`{server['address']}` ya está en línea.",
                color=ONLINE_COLOR,
            )
            embed.set_footer(text=f"La Pingüina • {now_str}")
            embeds.append(embed)
        elif diff["state_changed"] == "offline":
            embed = discord.Embed(
                title=f"🔴 Servidor APAGADO — {server['name']}",
                description=f"`{server['address']}` dejó de responder.",
                color=OFFLINE_COLOR,
            )
            embed.set_footer(text=f"La Pingüina • {now_str}")
            embeds.append(embed)
        else:
            lines: list[str] = []
            if diff["joined"]:
                lines.append(f"➕ **Entró:** {', '.join(diff['joined'])}")
            if diff["left"]:
                lines.append(f"➖ **Salió:** {', '.join(diff['left'])}")
            if lines:
                embed = discord.Embed(
                    title=f"👥 Actividad en {server['name']} ({curr.players_online}/{curr.players_max})",
                    description="\n".join(lines),
                    color=PANEL_COLOR,
                )
                embed.set_footer(text=f"La Pingüina • {now_str}")
                embeds.append(embed)

        for embed in embeds:
            try:
                await channel.send(embed=embed)
            except (discord.HTTPException, aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                logger.warning("No se pudo enviar alerta de servidor en guild %s: %s", guild.id, exc)

    async def _update_guild_panel(
        self,
        guild: discord.Guild,
        servers: list[dict[str, Any]],
        cfg: dict[str, int | None],
    ) -> None:
        panel_ch_id = cfg.get("panel_channel_id")
        panel_msg_id = cfg.get("panel_message_id")
        if panel_ch_id is None or panel_msg_id is None:
            return

        channel = guild.get_channel(panel_ch_id)
        if channel is None or not hasattr(channel, "fetch_message"):
            return

        embed = _build_panel_embed(servers, self._snapshots)
        try:
            msg = await channel.fetch_message(panel_msg_id)
            await msg.edit(embed=embed)
        except discord.NotFound:
            logger.warning("Panel de servidores borrado en guild %s; limpiando panel_message_id.", guild.id)
            await self.bot.db.update_server_monitor_config(  # type: ignore[attr-defined]
                guild.id,
                updated_at=settings.now().isoformat(),
                panel_message_id=None,
            )
        except (discord.HTTPException, aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
            logger.warning("No se pudo actualizar panel de servidores en guild %s: %s", guild.id, exc)

    async def _poll_single(self, srv: dict[str, Any]) -> tuple[dict[str, Any], ServerSnapshot]:
        snap = await query_server(
            str(srv["address"]),
            str(srv["server_type"]),
            timeout=settings.server_query_timeout_seconds,
        )
        return srv, snap

    @tasks.loop(seconds=settings.server_monitor_interval_seconds)
    async def _poll_loop(self) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return

        all_servers = await db.list_all_game_servers()
        if not all_servers:
            return

        results = await asyncio.gather(
            *(self._poll_single(srv) for srv in all_servers),
            return_exceptions=False,
        )

        outage_suppressed = await self._update_outage_suppression()
        now = time.monotonic()

        by_guild: dict[int, list[dict[str, Any]]] = {}
        pending_events_by_guild: dict[int, list[tuple[dict[str, Any], dict[str, Any], ServerSnapshot]]] = {}

        for srv, raw_snap in results:
            sid = int(srv["id"])
            guild_id = int(srv["guild_id"])
            by_guild.setdefault(guild_id, []).append(srv)

            # Primera lectura tras arrancar: sembrar estado sin spamear alertas.
            if sid not in self._initialized_ids:
                self._initialized_ids.add(sid)
                self._snapshots[sid] = raw_snap
                self._fail_streaks[sid] = 0 if raw_snap.online else OFFLINE_DEBOUNCE_THRESHOLD
                continue

            # Durante corte de luz, recuperación o gracia de reconexión: actualizar estado y panel en silencio.
            if outage_suppressed:
                self._snapshots[sid] = raw_snap
                self._fail_streaks[sid] = 0 if raw_snap.online else OFFLINE_DEBOUNCE_THRESHOLD
                continue

            prev = self._snapshots.get(sid)
            if raw_snap.online:
                self._fail_streaks[sid] = 0
                effective = raw_snap
            else:
                streak = self._fail_streaks.get(sid, 0) + 1
                self._fail_streaks[sid] = streak
                # Anti-flap: exigir 2 fallos seguidos antes de marcar offline.
                if prev is not None and prev.online and streak < OFFLINE_DEBOUNCE_THRESHOLD:
                    continue
                effective = raw_snap

            self._snapshots[sid] = effective
            diff = diff_snapshots(prev, effective)
            if diff["state_changed"] or diff["joined"] or diff["left"]:
                pending_events_by_guild.setdefault(guild_id, []).append((srv, diff, effective))

        for guild_id, guild_servers in by_guild.items():
            guild = self.bot.get_guild(guild_id)
            if guild is None:
                continue
            cfg = await db.get_server_monitor_config(guild_id)

            events = pending_events_by_guild.get(guild_id, [])
            if events:
                offline_flips = [e for e in events if e[1]["state_changed"] == "offline"]
                online_flips = [e for e in events if e[1]["state_changed"] == "online"]
                multi_guild = len(guild_servers) >= 2

                suppress_mass_offline = multi_guild and len(offline_flips) >= 2
                if suppress_mass_offline:
                    self._all_dropped_recently[guild_id] = now
                    logger.info(
                        "Caída simultánea de %d servidores en guild %s; suprimiendo alertas individuales.",
                        len(offline_flips),
                        guild_id,
                    )

                recent_mass_drop = (
                    now - self._all_dropped_recently.get(guild_id, 0.0)
                ) < MASS_FLAP_WINDOW_SECONDS
                suppress_mass_online = multi_guild and (len(online_flips) >= 2 or (recent_mass_drop and len(online_flips) >= 1))
                if suppress_mass_online:
                    logger.info(
                        "Regreso simultáneo/post-corte de %d servidor(es) en guild %s; suprimiendo alertas individuales.",
                        len(online_flips),
                        guild_id,
                    )

                for srv, diff, effective in events:
                    if diff["state_changed"] == "offline" and suppress_mass_offline:
                        continue
                    if diff["state_changed"] == "online" and suppress_mass_online:
                        continue
                    await self._send_alerts(guild, cfg.get("alert_channel_id"), srv, diff, effective)

            await self._update_guild_panel(guild, guild_servers, cfg)

    @_poll_loop.before_loop
    async def _before_poll_loop(self) -> None:
        await self.bot.wait_until_ready()
        logger.info(
            "Monitor de servidores iniciado (intervalo=%ds, timeout=%.1fs).",
            settings.server_monitor_interval_seconds,
            settings.server_query_timeout_seconds,
        )

    # ------------------------------------------------------------------
    # Comandos Slash
    # ------------------------------------------------------------------

    @app_commands.command(
        name="status",
        description="Consulta al momento el estado de los servidores registrados.",
    )
    @app_commands.describe(nombre="Nombre opcional de un servidor específico.")
    @app_commands.autocomplete(nombre=_server_name_autocomplete)
    async def status_cmd(
        self,
        interaction: discord.Interaction,
        nombre: str | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        db = self.bot.db  # type: ignore[attr-defined]
        servers = await db.list_game_servers(interaction.guild.id)
        if not servers:
            await interaction.response.send_message(
                "ℹ️ No hay servidores registrados todavía. Un Admin puede usar `/server agregar`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        if nombre:
            target = next(
                (s for s in servers if str(s["name"]).lower() == nombre.strip().lower()),
                None,
            )
            if target is None:
                await interaction.followup.send(
                    f"⚠️ No encontré un servidor llamado `{nombre}`.",
                    ephemeral=True,
                )
                return
            _, snap = await self._poll_single(target)
            self._snapshots[int(target["id"])] = snap
            await interaction.followup.send(embed=_build_single_server_embed(target, snap))
            return

        results = await asyncio.gather(*(self._poll_single(srv) for srv in servers))
        for srv, snap in results:
            self._snapshots[int(srv["id"])] = snap
        embed = _build_panel_embed(servers, self._snapshots, title="🖥️ Estado actual de servidores")
        await interaction.followup.send(embed=embed)

    @server_group.command(
        name="agregar",
        description="Registra un servidor de juegos para monitorear (Admin).",
    )
    @app_commands.describe(
        nombre="Nombre corto para identificar el servidor (ej. Minecraft).",
        direccion="Host o IP, con puerto opcional (ej. mc.ejemplo.com:25565).",
        tipo="Tipo de consulta del servidor.",
    )
    @app_commands.choices(
        tipo=[
            app_commands.Choice(name="Minecraft Java", value="mc_java"),
            app_commands.Choice(name="Minecraft Bedrock", value="mc_bedrock"),
            app_commands.Choice(name="Source / Steam (A2S)", value="a2s"),
        ]
    )
    async def server_add(
        self,
        interaction: discord.Interaction,
        nombre: str,
        direccion: str,
        tipo: app_commands.Choice[str],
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

        clean_name = nombre.strip()[:40]
        clean_addr = direccion.strip()
        if not clean_name:
            await interaction.response.send_message("⚠️ Nombre inválido.", ephemeral=True)
            return

        try:
            parse_host_port(clean_addr, DEFAULT_PORTS[tipo.value])
        except ValueError as exc:
            await interaction.response.send_message(f"⚠️ Dirección inválida: {exc}", ephemeral=True)
            return

        db = self.bot.db  # type: ignore[attr-defined]
        inserted = await db.add_game_server(
            interaction.guild.id,
            clean_name,
            clean_addr,
            tipo.value,
            interaction.user.id,
            settings.now().isoformat(),
        )
        if not inserted:
            await interaction.response.send_message(
                f"⚠️ Ya existe un servidor registrado con el nombre **{clean_name}**.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        servers = await db.list_game_servers(interaction.guild.id)
        created = next((s for s in servers if str(s["name"]).lower() == clean_name.lower()), None)
        if created is not None:
            _, snap = await self._poll_single(created)
            sid = int(created["id"])
            self._snapshots[sid] = snap
            self._initialized_ids.add(sid)
            self._fail_streaks[sid] = 0 if snap.online else OFFLINE_DEBOUNCE_THRESHOLD
            cfg = await db.get_server_monitor_config(interaction.guild.id)
            await self._update_guild_panel(interaction.guild, servers, cfg)
            await interaction.followup.send(
                content=f"✅ Servidor **{clean_name}** agregado al monitoreo.",
                embed=_build_single_server_embed(created, snap),
            )
        else:
            await interaction.followup.send(f"✅ Servidor **{clean_name}** agregado.")

    @server_group.command(
        name="quitar",
        description="Elimina un servidor del monitoreo (Admin).",
    )
    @app_commands.describe(nombre="Nombre del servidor registrado.")
    @app_commands.autocomplete(nombre=_server_name_autocomplete)
    async def server_remove(self, interaction: discord.Interaction, nombre: str) -> None:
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
        existing_list = await db.list_game_servers(interaction.guild.id)
        match = next((s for s in existing_list if str(s["name"]).lower() == nombre.strip().lower()), None)
        if match is None:
            await interaction.response.send_message(
                f"⚠️ No encontré un servidor llamado `{nombre}`.",
                ephemeral=True,
            )
            return

        await db.remove_game_server(interaction.guild.id, str(match["name"]))
        sid = int(match["id"])
        self._snapshots.pop(sid, None)
        self._fail_streaks.pop(sid, None)
        self._initialized_ids.discard(sid)

        updated_servers = await db.list_game_servers(interaction.guild.id)
        cfg = await db.get_server_monitor_config(interaction.guild.id)
        await self._update_guild_panel(interaction.guild, updated_servers, cfg)
        await interaction.response.send_message(
            f"🗑️ Servidor **{match['name']}** eliminado del monitoreo."
        )

    @server_group.command(
        name="listar",
        description="Lista los servidores monitoreados y canales configurados.",
    )
    async def server_list(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo dentro del servidor.", ephemeral=True)
            return

        db = self.bot.db  # type: ignore[attr-defined]
        servers = await db.list_game_servers(interaction.guild.id)
        cfg = await db.get_server_monitor_config(interaction.guild.id)

        embed = discord.Embed(
            title="📋 Servidores monitoreados",
            color=PANEL_COLOR,
        )
        if not servers:
            embed.description = "No hay servidores registrados todavía."
        else:
            lines = [
                f"• **{s['name']}** — `{s['address']}` ({SERVER_TYPE_LABELS.get(str(s['server_type']), s['server_type'])})"
                for s in servers
            ]
            embed.description = "\n".join(lines)[:4000]

        alert_txt = f"<#{cfg['alert_channel_id']}>" if cfg["alert_channel_id"] else "Desactivado"
        panel_txt = f"<#{cfg['panel_channel_id']}>" if cfg["panel_channel_id"] else "Desactivado"
        embed.add_field(name="Canal de alertas", value=alert_txt, inline=True)
        embed.add_field(name="Panel permanente", value=panel_txt, inline=True)
        embed.set_footer(
            text=f"Intervalo: {settings.server_monitor_interval_seconds}s • Zona: {settings.timezone_name}"
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @server_group.command(
        name="alertas",
        description="Configura o desactiva el canal de alertas de servidores (Admin).",
    )
    @app_commands.describe(
        canal="Canal donde se avisará si un servidor prende/apaga o entran/salen jugadores.",
        desactivar="Pon True para desactivar las alertas automáticas.",
    )
    async def server_alerts(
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
            await db.update_server_monitor_config(
                interaction.guild.id,
                updated_at=settings.now().isoformat(),
                alert_channel_id=None,
            )
            await interaction.response.send_message("🔕 Alertas de servidores desactivadas.")
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        await db.update_server_monitor_config(
            interaction.guild.id,
            updated_at=settings.now().isoformat(),
            alert_channel_id=target.id,
        )
        await interaction.response.send_message(
            f"🔔 Alertas de servidores configuradas en {target.mention}."
        )

    @server_group.command(
        name="panel",
        description="Crea o desactiva un panel permanente auto-actualizable de servidores (Admin).",
    )
    @app_commands.describe(
        canal="Canal donde publicar el panel fijo (si se omite, usa el actual).",
        desactivar="Pon True para dejar de actualizar el panel fijo.",
    )
    async def server_panel(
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
            await db.update_server_monitor_config(
                interaction.guild.id,
                updated_at=settings.now().isoformat(),
                panel_channel_id=None,
                panel_message_id=None,
            )
            await interaction.response.send_message("🗑️ Panel permanente de servidores desactivado.")
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        servers = await db.list_game_servers(interaction.guild.id)
        embed = _build_panel_embed(servers, self._snapshots)
        try:
            msg = await target.send(embed=embed)
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"⚠️ No pude publicar el panel en {target.mention}: {exc}",
                ephemeral=True,
            )
            return

        await db.update_server_monitor_config(
            interaction.guild.id,
            updated_at=settings.now().isoformat(),
            panel_channel_id=target.id,
            panel_message_id=msg.id,
        )
        await interaction.followup.send(
            f"✅ Panel permanente creado en {target.mention}. Se actualizará cada **{settings.server_monitor_interval_seconds}s**.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ServerMonitorCog(bot))
