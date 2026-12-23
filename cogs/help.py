from __future__ import annotations

import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import settings

# Resumen de módulos planeados para mostrar contexto mientras se implementan.
UPCOMING_MODULES: tuple[tuple[str, str, str], ...] = (
    ("musica", "🎵 Música", "Reproducción con Lavalink v4 (YouTube / Spotify / SoundCloud)."),
    ("tts", "🗣️ TTS", "edge-tts con canales automáticos, voces por usuario y audio ducking."),
    ("sleep", "😴 Sleep Timer", "Desconexión en seco programada del canal de voz."),
    ("duelos", "🎲 Ruleta y Duelos", "Ruleta colaborativa y duelos 1v1 (PPT, Gato, Conecta 4, Lichess, Showdown, TETR.IO)."),
    ("ranking", "🏆 Ranking y Stats", "Leaderboard local de duelos y métricas avanzadas (Lichess, Showdown, TETR.IO)."),
    ("servidores", "🖥️ Servidores", "Monitoreo y alertas de servidores Minecraft y Source/Steam."),
    ("calendario", "📅 Calendario MX", "Aniversario, cumpleaños, eventos y festivos de México."),
    ("roast", "🔥 Roast Musical", "Stats de ListenBrainz (sin API key) y roast semanal/mensual/anual con IA."),
    ("cine", "🎬 Cine / Watch Party", "Watch Party sincronizado con Plex en una Discord Activity."),
)

CHIYO_COLOR = discord.Color.from_rgb(244, 162, 97)


def _add_chunked_fields(
    embed: discord.Embed,
    name: str,
    lines: list[str],
    max_len: int = 1000,
) -> None:
    """Divide listas largas en múltiples fields <= 1024 caracteres (límite de Discord)."""
    if not lines:
        return
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for raw_line in lines:
        line = raw_line if len(raw_line) <= max_len else f"{raw_line[: max_len - 1]}…"
        added = len(line) + (1 if current else 0)
        if current and current_len + added > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += added
    if current:
        chunks.append("\n".join(current))

    for idx, chunk in enumerate(chunks):
        if len(embed.fields) >= 25:
            break
        field_name = name if idx == 0 else f"{name} (cont.)"
        embed.add_field(name=field_name[:256], value=chunk[:1024], inline=False)


def _build_overview_embed(modules: dict[str, dict[str, Any]]) -> discord.Embed:
    embed = discord.Embed(
        title="🐧 Ayuda de Chiyo-Chan — La Pingüina",
        description=(
            "Usa el menú desplegable de abajo o ejecuta `/ayuda <modulo>` para ver "
            "los comandos disponibles y ejemplos de uso.\n\n"
            "*Este mensaje es efímero: solo tú puedes verlo.*"
        ),
        color=CHIYO_COLOR,
    )

    if modules:
        active_lines = [
            f"{meta.get('emoji', '📦')} **{meta['title']}** (`{meta['key']}`) — {meta['description']}"
            for meta in modules.values()
        ]
        _add_chunked_fields(embed, "Módulos activos", active_lines)

    pending_modules = [
        f"• {name}: {desc}"
        for key, name, desc in UPCOMING_MODULES
        if key not in modules
    ]
    if pending_modules:
        _add_chunked_fields(embed, "Próximamente (Fase 1)", pending_modules)

    embed.set_footer(
        text=(
            f"Zona horaria: {settings.timezone_name} | "
            "Arquitectura dual: Chiyo-Chan (principal) + Osaka (voz/apoyo)"
        )
    )
    return embed


def _build_module_embed(meta: dict[str, Any]) -> discord.Embed:
    emoji = meta.get("emoji", "📦")
    embed = discord.Embed(
        title=f"{emoji} {meta['title']}"[:256],
        description=str(meta.get("description", ""))[:4096],
        color=CHIYO_COLOR,
    )

    cmds: list[dict[str, Any]] = meta.get("commands", [])
    if cmds:
        for cmd in cmds[:25]:
            admin_badge = " `[Admin]`" if cmd.get("admin") else ""
            usage = cmd.get("usage", cmd["name"])
            desc = cmd.get("description", "")
            example = cmd.get("example")
            value = desc
            if example:
                value = f"{desc}\nEjemplo: `{example}`"
            embed.add_field(
                name=f"`{usage}`{admin_badge}"[:256],
                value=(value or "Sin descripción.")[:1024],
                inline=False,
            )
    else:
        embed.add_field(
            name="Comandos",
            value="Este módulo aún no tiene comandos registrados.",
            inline=False,
        )

    embed.set_footer(text=f"Módulo: {meta['key']} | Respuesta efímera")
    return embed


class HelpCategorySelect(discord.ui.Select):
    def __init__(self, modules: dict[str, dict[str, Any]]) -> None:
        self.modules = modules
        options = [
            discord.SelectOption(
                label="Inicio",
                value="__home__",
                emoji="🏠",
                description="Resumen general y módulos activos/próximos.",
            )
        ]
        for key, meta in modules.items():
            options.append(
                discord.SelectOption(
                    label=str(meta["title"])[:100],
                    value=key,
                    emoji=meta.get("emoji", "📦"),
                    description=str(meta.get("description", ""))[:100],
                )
            )
        super().__init__(
            placeholder="Selecciona un módulo para ver sus comandos...",
            min_values=1,
            max_values=1,
            options=options[:25],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        choice = self.values[0]
        if choice == "__home__":
            embed = _build_overview_embed(self.modules)
        else:
            meta = self.modules.get(choice)
            embed = _build_module_embed(meta) if meta else _build_overview_embed(self.modules)
        await interaction.response.edit_message(embed=embed, view=self.view)


class HelpView(discord.ui.View):
    def __init__(self, modules: dict[str, dict[str, Any]]) -> None:
        super().__init__(timeout=180)
        self.add_item(HelpCategorySelect(modules))


class HelpCog(commands.Cog):
    """Cog base de documentación interactiva. Lee HELP_METADATA de cada cog cargado."""

    # Convención para futuros cogs (Fase 1–3): definir HELP_METADATA con esta estructura.
    HELP_METADATA: dict[str, Any] = {
        "key": "general",
        "title": "General y Ayuda",
        "emoji": "📘",
        "description": "Documentación interactiva de los módulos de Chiyo-Chan.",
        "commands": [
            {
                "name": "/ayuda",
                "usage": "/ayuda [modulo]",
                "description": "Muestra esta guía interactiva (efímera) o salta directo a un módulo.",
                "example": "/ayuda modulo:general",
                "admin": False,
            },
            {
                "name": "/ping",
                "usage": "/ping",
                "description": "Responde Pong y muestra la latencia en ms entre el bot y Discord.",
                "example": "/ping",
                "admin": False,
            },
        ],
    }

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    def _collect_modules(self) -> dict[str, dict[str, Any]]:
        modules: dict[str, dict[str, Any]] = {}
        for cog in self.bot.cogs.values():
            meta = getattr(cog, "HELP_METADATA", None)
            if isinstance(meta, dict) and "key" in meta and "title" in meta:
                modules[str(meta["key"]).lower()] = meta
        return modules

    async def _module_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        modules = self._collect_modules()
        needle = current.lower().strip()
        choices: list[app_commands.Choice[str]] = []
        for key, meta in modules.items():
            title = str(meta["title"])
            if not needle or needle in key or needle in title.lower():
                choices.append(app_commands.Choice(name=f"{title} ({key})", value=key))
        return choices[:25]

    @app_commands.command(
        name="ayuda",
        description="Muestra la ayuda interactiva de los módulos de Chiyo-Chan.",
    )
    @app_commands.describe(modulo="Nombre opcional del módulo para consultar directamente.")
    @app_commands.autocomplete(modulo=_module_autocomplete)
    async def ayuda(
        self,
        interaction: discord.Interaction,
        modulo: str | None = None,
    ) -> None:
        modules = self._collect_modules()
        view = HelpView(modules)

        if modulo:
            key = modulo.lower().strip()
            meta = modules.get(key)
            if meta is None:
                available = ", ".join(f"`{k}`" for k in modules) or "ninguno"
                await interaction.response.send_message(
                    f"No encontré el módulo `{modulo}`. Módulos activos: {available}.",
                    ephemeral=True,
                )
                return
            embed = _build_module_embed(meta)
        else:
            embed = _build_overview_embed(modules)

        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(
        name="ping",
        description="Responde Pong y muestra la latencia en ms con Discord.",
    )
    async def ping(self, interaction: discord.Interaction) -> None:
        ws_ms = round(self.bot.latency * 1000)
        started = time.perf_counter()
        await interaction.response.send_message("🏓 Pong! Midiendo latencia...")
        api_ms = round((time.perf_counter() - started) * 1000)
        await interaction.edit_original_response(
            content=f"🏓 **Pong!** • WebSocket: **{ws_ms} ms** | API: **{api_ms} ms**"
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(HelpCog(bot))
