from __future__ import annotations

import logging
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import settings
from utils.external_games import GAME_META, PLATFORM_META, format_complex_metrics

logger = logging.getLogger(__name__)

RANKING_COLOR = discord.Color.from_rgb(241, 196, 15)
PROFILE_COLOR = discord.Color.from_rgb(52, 152, 219)
VERSUS_COLOR = discord.Color.from_rgb(155, 89, 182)


def _winrate_pct(wins: int, losses: int, draws: int) -> float:
    total = wins + losses + draws
    return (wins / total) * 100.0 if total > 0 else 0.0


def _medal(rank: int) -> str:
    if rank == 1:
        return "🥇"
    if rank == 2:
        return "🥈"
    if rank == 3:
        return "🥉"
    return f"`{rank}.`"


class LeaderboardCog(commands.Cog):
    """Leaderboard local persistente en SQLite y perfiles de duelos."""

    HELP_METADATA: dict[str, Any] = {
        "key": "ranking",
        "title": "Ranking y Stats",
        "emoji": "🏆",
        "description": "Leaderboard local de duelos y métricas avanzadas (Lichess, Showdown, TETR.IO).",
        "commands": [
            {
                "name": "/ranking top",
                "usage": "/ranking top [juego]",
                "description": "Top 15 de victorias, winrate, racha y métricas complejas (APM/PPS/VS en TETR.IO).",
                "example": "/ranking top juego:tetrio",
                "admin": False,
            },
            {
                "name": "/ranking perfil",
                "usage": "/ranking perfil [usuario]",
                "description": "Ficha personal con record por juego, métricas y últimas 5 partidas.",
                "example": "/ranking perfil usuario:@Mikey",
                "admin": False,
            },
            {
                "name": "/ranking versus",
                "usage": "/ranking versus @rival [juego]",
                "description": "Historial cara a cara contra otro miembro del servidor.",
                "example": "/ranking versus rival:@usuario",
                "admin": False,
            },
            {
                "name": "/ranking vincular",
                "usage": "/ranking vincular <plataforma> <usuario>",
                "description": "Vincula tu usuario de Lichess, Showdown o TETR.IO para auto-emparejar replays.",
                "example": "/ranking vincular plataforma:tetrio usuario:mi_user",
                "admin": False,
            },
        ],
    }

    ranking_group = app_commands.Group(
        name="ranking",
        description="Leaderboard local de juegos y estadísticas avanzadas de La Pingüina.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @ranking_group.command(
        name="top",
        description="Muestra el top 15 local del servidor (general o por juego).",
    )
    @app_commands.describe(juego="Filtra por un juego específico (vacío = ranking general).")
    @app_commands.choices(
        juego=[
            app_commands.Choice(name="General (todos)", value="all"),
            app_commands.Choice(name="Piedra, Papel o Tijera", value="ppt"),
            app_commands.Choice(name="Gato (Tic-Tac-Toe)", value="gato"),
            app_commands.Choice(name="Conecta 4", value="conecta4"),
            app_commands.Choice(name="Ajedrez (Lichess)", value="ajedrez"),
            app_commands.Choice(name="Pokémon Showdown", value="pokemon"),
            app_commands.Choice(name="TETR.IO", value="tetrio"),
        ]
    )
    async def ranking_top(
        self,
        interaction: discord.Interaction,
        juego: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        selected = juego.value if juego is not None else "all"
        game_filter = None if selected == "all" else selected
        rows = await self.bot.db.get_leaderboard(interaction.guild.id, game=game_filter, limit=15)  # type: ignore[attr-defined]
        if not rows:
            label = GAME_META[game_filter]["name"] if game_filter else "general"
            await interaction.response.send_message(
                f"ℹ️ Todavía no hay partidas registradas en el ranking **{label}**.",
                ephemeral=True,
            )
            return

        lines: list[str] = []
        for idx, r in enumerate(rows, start=1):
            w, l, d = int(r["wins"]), int(r["losses"]), int(r["draws"])
            wr = _winrate_pct(w, l, d)
            streak = int(r["best_streak"])
            line = (
                f"{_medal(idx)} <@{r['user_id']}> (**{r['display_name']}**) — "
                f"**{w}V**-{l}D-{d}E (`{wr:.0f}%` • racha máx `{streak}`)"
            )
            if game_filter:
                extra = format_complex_metrics(game_filter, r.get("metrics") or {})
                if extra:
                    line += f"\n   *{extra}*"
            lines.append(line)

        if game_filter:
            meta = GAME_META[game_filter]
            title = f"{meta['emoji']} Ranking de {meta['name']}"
        else:
            title = f"🏆 Ranking General — {interaction.guild.name}"

        embed = discord.Embed(
            title=title,
            description="\n".join(lines)[:4000],
            color=RANKING_COLOR,
        )
        embed.set_footer(text=f"Top {len(rows)} • {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)

    @ranking_group.command(
        name="perfil",
        description="Muestra el historial y estadísticas por juego de un miembro.",
    )
    @app_commands.describe(usuario="Miembro a consultar (opcional, por defecto tú).")
    async def ranking_profile(
        self,
        interaction: discord.Interaction,
        usuario: discord.Member | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        target = usuario or interaction.user
        stats_rows = await self.bot.db.get_player_game_stats(interaction.guild.id, target.id)  # type: ignore[attr-defined]
        links = await self.bot.db.get_game_external_links(interaction.guild.id, target.id)  # type: ignore[attr-defined]
        recent = await self.bot.db.list_recent_matches(interaction.guild.id, user_id=target.id, limit=5)  # type: ignore[attr-defined]

        if not stats_rows and not links:
            await interaction.response.send_message(
                f"ℹ️ {target.display_name} todavía no tiene partidas ni cuentas vinculadas.",
                ephemeral=True,
            )
            return

        total_w = sum(int(r["wins"]) for r in stats_rows)
        total_l = sum(int(r["losses"]) for r in stats_rows)
        total_d = sum(int(r["draws"]) for r in stats_rows)
        total_wr = _winrate_pct(total_w, total_l, total_d)

        embed = discord.Embed(
            title=f"🎮 Perfil de Duelos — {target.display_name}",
            description=f"**Global:** **{total_w}V**-{total_l}D-{total_d}E (`{total_wr:.0f}%` winrate)",
            color=PROFILE_COLOR,
        )
        embed.set_thumbnail(url=target.display_avatar.url)

        if stats_rows:
            g_lines: list[str] = []
            for r in stats_rows:
                gkey = str(r["game"])
                meta = GAME_META.get(gkey, {"emoji": "🎮", "name": gkey})
                w, l, d = int(r["wins"]), int(r["losses"]), int(r["draws"])
                wr = _winrate_pct(w, l, d)
                line = f"{meta['emoji']} **{meta['name']}:** {w}V-{l}D-{d}E (`{wr:.0f}%`, racha `{r['best_streak']}`)"
                extra = format_complex_metrics(gkey, r.get("metrics") or {})
                if extra:
                    line += f"\n   *{extra}*"
                g_lines.append(line)
            embed.add_field(
                name="Estadísticas por juego",
                value="\n".join(g_lines)[:1024],
                inline=False,
            )

        if links:
            l_lines = [
                f"• **{PLATFORM_META.get(plat, plat)}:** `{uname}`"
                for plat, uname in links.items()
            ]
            embed.add_field(name="Cuentas vinculadas", value="\n".join(l_lines)[:1024], inline=False)

        if recent:
            m_lines: list[str] = []
            for m in recent:
                gmeta = GAME_META.get(str(m["game"]), {"emoji": "🎮", "name": str(m["game"])})
                if int(m["is_draw"]):
                    res = "🤝 Empate"
                elif m["winner_id"] is not None and int(m["winner_id"]) == target.id:
                    res = "✅ Victoria"
                else:
                    res = "❌ Derrota"
                opp_name = m["p2_name"] if int(m["p1_id"]) == target.id else m["p1_name"]
                summ = f" — *{m['summary']}*" if m.get("summary") else ""
                m_lines.append(f"{gmeta['emoji']} {res} vs **{opp_name}**{summ}")
            embed.add_field(name="Últimas 5 partidas", value="\n".join(m_lines)[:1024], inline=False)

        embed.set_footer(text=f"La Pingüina • {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)

    @ranking_group.command(
        name="versus",
        description="Muestra el historial cara a cara contra otro miembro.",
    )
    @app_commands.describe(
        rival="Otro miembro del servidor.",
        juego="Filtrar por un juego específico (opcional).",
    )
    @app_commands.choices(
        juego=[
            app_commands.Choice(name="Todos los juegos", value="all"),
            app_commands.Choice(name="Piedra, Papel o Tijera", value="ppt"),
            app_commands.Choice(name="Gato (Tic-Tac-Toe)", value="gato"),
            app_commands.Choice(name="Conecta 4", value="conecta4"),
            app_commands.Choice(name="Ajedrez (Lichess)", value="ajedrez"),
            app_commands.Choice(name="Pokémon Showdown", value="pokemon"),
            app_commands.Choice(name="TETR.IO", value="tetrio"),
        ]
    )
    async def ranking_versus(
        self,
        interaction: discord.Interaction,
        rival: discord.Member,
        juego: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        if rival.id == interaction.user.id:
            await interaction.response.send_message("⚠️ Elige a otro miembro para comparar.", ephemeral=True)
            return

        selected = juego.value if juego is not None else "all"
        game_filter = None if selected == "all" else selected
        h2h = await self.bot.db.get_head_to_head(  # type: ignore[attr-defined]
            interaction.guild.id,
            interaction.user.id,
            rival.id,
            game=game_filter,
        )
        if h2h["total"] == 0:
            await interaction.response.send_message(
                f"ℹ️ Todavía no hay partidas registradas entre tú y {rival.display_name}.",
                ephemeral=True,
            )
            return

        scope = GAME_META[game_filter]["name"] if game_filter else "Todos los juegos"
        embed = discord.Embed(
            title=f"⚔️ {interaction.user.display_name} vs {rival.display_name}",
            description=(
                f"**{scope}** ({h2h['total']} partida(s))\n"
                f"• {interaction.user.mention}: **{h2h['u1_wins']}** victoria(s)\n"
                f"• {rival.mention}: **{h2h['u2_wins']}** victoria(s)\n"
                f"• Empates: **{h2h['draws']}**"
            ),
            color=VERSUS_COLOR,
        )
        recent_lines: list[str] = []
        for m in h2h["recent"]:
            gmeta = GAME_META.get(str(m["game"]), {"emoji": "🎮", "name": str(m["game"])})
            if int(m["is_draw"]):
                outcome = "Empate"
            elif m["winner_id"] is not None and int(m["winner_id"]) == interaction.user.id:
                outcome = f"Ganó {interaction.user.display_name}"
            else:
                outcome = f"Ganó {rival.display_name}"
            summ = f" (*{m['summary']}*)" if m.get("summary") else ""
            recent_lines.append(f"{gmeta['emoji']} **{gmeta['name']}:** {outcome}{summ}")
        if recent_lines:
            embed.add_field(name="Últimos enfrentamientos", value="\n".join(recent_lines)[:1024], inline=False)
        embed.set_footer(text=f"La Pingüina • {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)

    @ranking_group.command(
        name="vincular",
        description="Vincula tu usuario de Lichess, Showdown o TETR.IO para auto-emparejar replays.",
    )
    @app_commands.describe(
        plataforma="Plataforma externa.",
        usuario="Tu nombre de usuario exacto en esa plataforma.",
    )
    @app_commands.choices(
        plataforma=[
            app_commands.Choice(name="Lichess", value="lichess"),
            app_commands.Choice(name="Pokémon Showdown", value="showdown"),
            app_commands.Choice(name="TETR.IO", value="tetrio"),
        ]
    )
    async def ranking_link(
        self,
        interaction: discord.Interaction,
        plataforma: app_commands.Choice[str],
        usuario: str,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        cleaned = usuario.strip()[:64]
        if not cleaned:
            await interaction.response.send_message("⚠️ Escribe un nombre de usuario válido.", ephemeral=True)
            return

        await self.bot.db.set_game_external_link(  # type: ignore[attr-defined]
            interaction.guild.id,
            interaction.user.id,
            plataforma.value,
            cleaned,
            settings.now().isoformat(),
        )
        await interaction.response.send_message(
            f"✅ Vinculaste tu cuenta de **{PLATFORM_META[plataforma.value]}**: `{cleaned}`.",
            ephemeral=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(LeaderboardCog(bot))
