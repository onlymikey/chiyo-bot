from __future__ import annotations

import asyncio
import logging
import random
from datetime import timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from config import settings
from utils.external_games import (
    ExternalGameError,
    LichessClient,
    ShowdownClient,
    build_tetrio_metrics_delta,
    extract_lichess_game_id,
    parse_ttrm_replay,
)
from utils.games_logic import (
    RPS_EMOJIS,
    RPS_LABELS,
    Connect4Board,
    TicTacToeBoard,
    evaluate_rps,
)

logger = logging.getLogger(__name__)

ROULETTE_COLOR = discord.Color.from_rgb(244, 162, 97)
DUEL_COLOR = discord.Color.from_rgb(108, 92, 231)
WIN_COLOR = discord.Color.from_rgb(46, 204, 113)
DRAW_COLOR = discord.Color.from_rgb(149, 165, 166)
CANCEL_COLOR = discord.Color.from_rgb(231, 76, 60)

MAX_ROULETTE_OPTIONS = 25
MAX_OPTION_LEN = 80
TTT_TURN_SECONDS = 15
C4_TURN_SECONDS = 30

GAME_NAMES: dict[str, str] = {
    "ppt": "Piedra, Papel o Tijera",
    "gato": "Gato (Tic-Tac-Toe)",
    "conecta4": "Conecta 4",
    "ajedrez": "Ajedrez (Lichess)",
    "pokemon": "Pokémon Showdown",
    "tetrio": "TETR.IO",
}
GAME_EMOJIS: dict[str, str] = {
    "ppt": "✊",
    "gato": "⭕",
    "conecta4": "🔴",
    "ajedrez": "♟️",
    "pokemon": "⚡",
    "tetrio": "🧱",
}
LICHESS_POLL_INTERVAL_SECONDS = 20
LICHESS_POLL_MAX_SECONDS = 1800  # 30 minutos
NUM_EMOJIS: tuple[str, ...] = ("1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣")


def _footer_time(prefix: str = "La Pingüina") -> str:
    return f"{prefix} • {settings.now().strftime('%H:%M %Z')}"


def _disable_all(view: discord.ui.View) -> None:
    for item in view.children:
        if isinstance(item, (discord.ui.Button, discord.ui.Select)):
            item.disabled = True


# ======================================================================
# Ruleta colaborativa
# ======================================================================


class AddOptionModal(discord.ui.Modal, title="Añadir opción a la ruleta"):
    options_input = discord.ui.TextInput(
        label="Opciones (una por línea)",
        style=discord.TextStyle.paragraph,
        placeholder="Ej:\nValorant\nMinecraft\nPelícula de terror",
        required=True,
        max_length=500,
    )

    def __init__(self, roulette_view: RouletteView) -> None:
        super().__init__()
        self.roulette_view = roulette_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        rv = self.roulette_view
        if rv.closed:
            await interaction.response.send_message(
                "⚠️ Esta ruleta ya está cerrada.",
                ephemeral=True,
            )
            return

        existing_lower = {opt.lower() for opt, _ in rv.options}
        added: list[str] = []
        skipped_dup = 0
        skipped_limit = 0
        adder_name = interaction.user.display_name

        for raw_line in self.options_input.value.splitlines():
            clean = raw_line.strip()
            if not clean:
                continue
            clean = clean[:MAX_OPTION_LEN]
            if len(rv.options) >= MAX_ROULETTE_OPTIONS:
                skipped_limit += 1
                continue
            if clean.lower() in existing_lower:
                skipped_dup += 1
                continue
            rv.options.append((clean, adder_name))
            existing_lower.add(clean.lower())
            added.append(clean)

        if not added:
            notes: list[str] = []
            if skipped_dup:
                notes.append("ya existía(n)")
            if skipped_limit:
                notes.append(f"se alcanzó el límite de {MAX_ROULETTE_OPTIONS}")
            reason = " y ".join(notes) if notes else "no se escribió texto válido"
            await interaction.response.send_message(
                f"⚠️ No se añadió ninguna opción ({reason}).",
                ephemeral=True,
            )
            return

        rv._sync_buttons()
        await interaction.response.edit_message(embed=rv.build_embed(), view=rv)
        summary = f"✅ Se añadió: **{', '.join(added)}**."
        if skipped_dup:
            summary += f" ({skipped_dup} duplicada(s) omitida(s))."
        if skipped_limit:
            summary += f" (Límite de {MAX_ROULETTE_OPTIONS} alcanzado)."
        await interaction.followup.send(summary, ephemeral=True)


class RouletteView(discord.ui.View):
    def __init__(
        self,
        owner_id: int,
        owner_name: str,
        title: str,
    ) -> None:
        super().__init__(timeout=600)
        self.owner_id = owner_id
        self.owner_name = owner_name
        self.title = title
        self.options: list[tuple[str, str]] = []
        self.last_winner: str | None = None
        self.history: list[str] = []
        self.closed: bool = False
        self.message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        for item in self.children:
            if not isinstance(item, discord.ui.Button):
                continue
            if self.closed:
                item.disabled = True
            elif item.custom_id == "chiyo_roulette_spin":
                item.disabled = len(self.options) < 2
            elif item.custom_id == "chiyo_roulette_pop_spin":
                item.disabled = self.last_winner is None or len(self.options) < 2
            else:
                item.disabled = False

    def build_embed(self, *, status_note: str | None = None) -> discord.Embed:
        embed = discord.Embed(
            title=f"🎰 {self.title}",
            color=CANCEL_COLOR if self.closed else (WIN_COLOR if self.last_winner else ROULETTE_COLOR),
        )

        if self.last_winner is not None:
            embed.description = f"🏆 **Ganadora:** **{self.last_winner}**"
        elif self.closed:
            embed.description = "🔒 Esta ruleta fue cerrada."
        else:
            embed.description = (
                "Cualquiera puede pulsar **➕ Añadir opción**.\n"
                f"Solo <@{self.owner_id}> puede **Girar**, **Quitar ganadora** o **Cerrar**."
            )

        if self.options:
            lines = [f"`{idx}.` **{opt}** — *{by}*" for idx, (opt, by) in enumerate(self.options, 1)]
            text = "\n".join(lines)
            if len(text) > 1020:
                text = text[:1010].rsplit("\n", 1)[0] + "\n..."
            embed.add_field(
                name=f"Opciones ({len(self.options)}/{MAX_ROULETTE_OPTIONS})",
                value=text,
                inline=False,
            )
        else:
            embed.add_field(
                name=f"Opciones (0/{MAX_ROULETTE_OPTIONS})",
                value="Todavía no hay opciones. ¡Añade la primera!",
                inline=False,
            )

        if self.history:
            hist_text = " → ".join(self.history[-5:])
            embed.add_field(name="Últimas ganadoras", value=hist_text[:1024], inline=False)

        footer = status_note or f"Dueño: {self.owner_name}"
        embed.set_footer(text=_footer_time(footer))
        return embed

    @discord.ui.button(
        label="Añadir opción",
        emoji="➕",
        style=discord.ButtonStyle.primary,
        custom_id="chiyo_roulette_add",
    )
    async def add_option(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.closed:
            await interaction.response.send_message("⚠️ Esta ruleta ya está cerrada.", ephemeral=True)
            return
        if len(self.options) >= MAX_ROULETTE_OPTIONS:
            await interaction.response.send_message(
                f"⚠️ La ruleta ya tiene el máximo de **{MAX_ROULETTE_OPTIONS}** opciones.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(AddOptionModal(self))

    @discord.ui.button(
        label="Girar",
        emoji="🎲",
        style=discord.ButtonStyle.success,
        custom_id="chiyo_roulette_spin",
    )
    async def spin(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                f"⚠️ Solo **{self.owner_name}** puede girar esta ruleta.",
                ephemeral=True,
            )
            return
        if len(self.options) < 2:
            await interaction.response.send_message(
                "⚠️ Necesitas al menos **2 opciones** para girar.",
                ephemeral=True,
            )
            return

        winner, _ = random.choice(self.options)
        self.last_winner = winner
        self.history.append(winner)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(
        label="Quitar ganadora y girar",
        emoji="🗑️",
        style=discord.ButtonStyle.secondary,
        custom_id="chiyo_roulette_pop_spin",
    )
    async def pop_and_spin(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                f"⚠️ Solo **{self.owner_name}** puede usar esta acción.",
                ephemeral=True,
            )
            return
        if self.last_winner is None:
            await interaction.response.send_message("⚠️ Primero gira la ruleta.", ephemeral=True)
            return

        removed = self.last_winner
        self.options = [(opt, by) for opt, by in self.options if opt != removed]

        if len(self.options) == 0:
            self.last_winner = None
            note = f"Se quitó '{removed}' (sin opciones restantes)"
        elif len(self.options) == 1:
            sole_winner, _ = self.options[0]
            self.last_winner = sole_winner
            self.history.append(sole_winner)
            note = f"Se quitó '{removed}' • Última opción restante"
        else:
            winner, _ = random.choice(self.options)
            self.last_winner = winner
            self.history.append(winner)
            note = f"Se quitó '{removed}'"

        self._sync_buttons()
        await interaction.response.edit_message(embed=self.build_embed(status_note=note), view=self)

    @discord.ui.button(
        label="Cerrar",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="chiyo_roulette_close",
    )
    async def close_roulette(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                f"⚠️ Solo **{self.owner_name}** puede cerrar esta ruleta.",
                ephemeral=True,
            )
            return
        self.closed = True
        self._sync_buttons()
        self.stop()
        await interaction.response.edit_message(
            embed=self.build_embed(status_note="Ruleta cerrada"),
            view=self,
        )

    async def on_timeout(self) -> None:
        self.closed = True
        self._sync_buttons()
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=self.build_embed(status_note="Ruleta cerrada por inactividad"),
                    view=self,
                )
            except discord.HTTPException:
                pass


# ======================================================================
# Duelos 1v1: Reto, Revancha, PPT, Gato y Conecta 4
# ======================================================================


class RematchView(discord.ui.View):
    """Botón de revancha rápida con confirmación mutua de ambos jugadores."""

    def __init__(
        self,
        cog: GamesCog,
        game: str,
        p1: discord.Member,
        p2: discord.Member,
    ) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.game = game
        self.p1 = p1
        self.p2 = p2
        self.requested_by: int | None = None
        self.message: discord.Message | None = None

    @discord.ui.button(
        label="Revancha",
        emoji="🔄",
        style=discord.ButtonStyle.primary,
        custom_id="chiyo_duel_rematch",
    )
    async def rematch(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message(
                "⚠️ Solo los jugadores de esta partida pueden pedir revancha.",
                ephemeral=True,
            )
            return

        if self.requested_by is None:
            self.requested_by = interaction.user.id
            other = self.p2 if interaction.user.id == self.p1.id else self.p1
            button.label = f"Aceptar revancha ({other.display_name[:20]})"
            button.emoji = "✅"
            button.style = discord.ButtonStyle.success
            await interaction.response.edit_message(view=self)
            await interaction.followup.send(
                f"🔄 **{interaction.user.display_name}** pidió revancha. {other.mention}, pulsa el botón para aceptar.",
                ephemeral=False,
            )
            return

        if interaction.user.id == self.requested_by:
            await interaction.response.send_message(
                "⏳ Ya pediste revancha; esperando a tu rival.",
                ephemeral=True,
            )
            return

        self.stop()
        await self.cog.start_duel_on_interaction(
            interaction,
            self.game,
            self.p1,
            self.p2,
            edit_message=True,
        )

    async def on_timeout(self) -> None:
        _disable_all(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class DuelChallengeView(discord.ui.View):
    def __init__(
        self,
        cog: GamesCog,
        game: str,
        challenger: discord.Member,
        rival: discord.Member,
    ) -> None:
        super().__init__(timeout=90)
        self.cog = cog
        self.game = game
        self.challenger = challenger
        self.rival = rival
        self.message: discord.Message | None = None

    @discord.ui.button(
        label="Aceptar",
        emoji="✅",
        style=discord.ButtonStyle.success,
        custom_id="chiyo_duel_accept",
    )
    async def accept(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id != self.rival.id:
            await interaction.response.send_message(
                f"⚠️ Solo {self.rival.mention} puede aceptar este reto.",
                ephemeral=True,
            )
            return
        self.stop()
        await self.cog.start_duel_on_interaction(
            interaction,
            self.game,
            self.challenger,
            self.rival,
            edit_message=True,
        )

    @discord.ui.button(
        label="Rechazar",
        emoji="❌",
        style=discord.ButtonStyle.danger,
        custom_id="chiyo_duel_decline",
    )
    async def decline(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id not in (self.challenger.id, self.rival.id):
            await interaction.response.send_message(
                "⚠️ Solo los jugadores del reto pueden rechazarlo o cancelarlo.",
                ephemeral=True,
            )
            return
        self.stop()
        _disable_all(self)
        action_text = (
            f"{self.rival.mention} rechazó el reto."
            if interaction.user.id == self.rival.id
            else f"{self.challenger.mention} canceló el reto."
        )
        embed = discord.Embed(
            title=f"{GAME_EMOJIS[self.game]} Reto cancelado — {GAME_NAMES[self.game]}",
            description=action_text,
            color=CANCEL_COLOR,
        )
        embed.set_footer(text=_footer_time())
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self) -> None:
        _disable_all(self)
        if self.message is not None:
            embed = discord.Embed(
                title=f"{GAME_EMOJIS[self.game]} Reto expirado — {GAME_NAMES[self.game]}",
                description=f"{self.rival.mention} no respondió a tiempo.",
                color=DRAW_COLOR,
            )
            embed.set_footer(text=_footer_time())
            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                pass


class RPSView(discord.ui.View):
    """Piedra, Papel o Tijera con elecciones ocultas y revelación simultánea."""

    def __init__(self, cog: GamesCog, p1: discord.Member, p2: discord.Member) -> None:
        super().__init__(timeout=120)
        self.cog = cog
        self.p1 = p1
        self.p2 = p2
        self.choices: dict[int, str] = {}
        self.finished: bool = False
        self.message: discord.Message | None = None

    def build_embed(self) -> discord.Embed:
        p1_status = "✅ Listo" if self.p1.id in self.choices else "⏳ Pensando..."
        p2_status = "✅ Listo" if self.p2.id in self.choices else "⏳ Pensando..."
        embed = discord.Embed(
            title="✊ Piedra, Papel o Tijera",
            description="Elijan en secreto usando los botones. ¡Se revela cuando ambos hayan elegido!",
            color=DUEL_COLOR,
        )
        embed.add_field(name=self.p1.display_name, value=p1_status, inline=True)
        embed.add_field(name=self.p2.display_name, value=p2_status, inline=True)
        embed.set_footer(text=_footer_time("Elecciones secretas"))
        return embed

    async def _pick(self, interaction: discord.Interaction, choice: str) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Esta partida ya terminó.", ephemeral=True)
            return
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message(
                "⚠️ Solo los dos jugadores pueden elegir.",
                ephemeral=True,
            )
            return

        self.choices[interaction.user.id] = choice
        if len(self.choices) < 2:
            await interaction.response.edit_message(embed=self.build_embed(), view=self)
            other = self.p2 if interaction.user.id == self.p1.id else self.p1
            await interaction.followup.send(
                f"{RPS_EMOJIS[choice]} Elegiste **{RPS_LABELS[choice]}**. Esperando a {other.display_name}...",
                ephemeral=True,
            )
            return

        self.finished = True
        self.stop()
        c1 = self.choices[self.p1.id]
        c2 = self.choices[self.p2.id]
        result = evaluate_rps(c1, c2)

        if result == 0:
            title = "🤝 ¡Empate!"
            color = DRAW_COLOR
            desc = "Nadie ganó esta ronda."
            winner: discord.Member | None = None
        elif result == 1:
            title = f"🏆 ¡Gana {self.p1.display_name}!"
            color = WIN_COLOR
            desc = f"{self.p1.mention} derrotó a {self.p2.mention}."
            winner = self.p1
        else:
            title = f"🏆 ¡Gana {self.p2.display_name}!"
            color = WIN_COLOR
            desc = f"{self.p2.mention} derrotó a {self.p1.mention}."
            winner = self.p2

        await self.cog.record_match_result(
            "ppt",
            self.p1,
            self.p2,
            winner=winner,
            is_draw=(result == 0),
            summary=f"{RPS_LABELS[c1]} vs {RPS_LABELS[c2]}",
        )

        embed = discord.Embed(title=title, description=desc, color=color)
        embed.add_field(
            name=self.p1.display_name,
            value=f"{RPS_EMOJIS[c1]} **{RPS_LABELS[c1]}**",
            inline=True,
        )
        embed.add_field(
            name=self.p2.display_name,
            value=f"{RPS_EMOJIS[c2]} **{RPS_LABELS[c2]}**",
            inline=True,
        )
        embed.set_footer(text=_footer_time("Piedra, Papel o Tijera"))

        rematch = RematchView(self.cog, "ppt", self.p1, self.p2)
        await interaction.response.edit_message(embed=embed, view=rematch)
        rematch.message = interaction.message

    @discord.ui.button(label="Piedra", emoji="🪨", style=discord.ButtonStyle.primary)
    async def piedra(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "piedra")

    @discord.ui.button(label="Papel", emoji="📄", style=discord.ButtonStyle.primary)
    async def papel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "papel")

    @discord.ui.button(label="Tijera", emoji="✂️", style=discord.ButtonStyle.primary)
    async def tijera(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._pick(interaction, "tijera")

    async def on_timeout(self) -> None:
        if self.finished:
            return
        self.finished = True
        _disable_all(self)
        if self.message is not None:
            embed = discord.Embed(
                title="⏱️ Piedra, Papel o Tijera — Tiempo agotado",
                description="Al menos un jugador no eligió a tiempo.",
                color=DRAW_COLOR,
            )
            embed.set_footer(text=_footer_time())
            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                pass


class _TicTacToeCellButton(discord.ui.Button):
    def __init__(self, index: int) -> None:
        super().__init__(
            label="\u200b",
            style=discord.ButtonStyle.secondary,
            row=index // 3,
        )
        self.index = index

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, TicTacToeView):
            await view.handle_move(interaction, self.index)


class _TimedDuelView(discord.ui.View):
    """Base para duelos por turnos con temporizador limpio y cancelación al descargar el cog."""

    def __init__(
        self,
        cog: GamesCog,
        game_key: str,
        p1: discord.Member,
        p2: discord.Member,
        *,
        view_timeout: float,
        turn_seconds: int,
    ) -> None:
        super().__init__(timeout=view_timeout)
        self.cog = cog
        self.game_key = game_key
        players = [p1, p2]
        random.shuffle(players)
        self.p1 = players[0]
        self.p2 = players[1]
        self.turn_mark: int = 1
        self.turn_seconds = turn_seconds
        self.turn_deadline_epoch: int = 0
        self.finished: bool = False
        self.message: discord.Message | None = None
        self._turn_task: asyncio.Task[None] | None = None
        self._turn_seq: int = 0
        cog.register_timed_view(self)

    @property
    def current_player(self) -> discord.Member:
        return self.p1 if self.turn_mark == 1 else self.p2

    @property
    def waiting_player(self) -> discord.Member:
        return self.p2 if self.turn_mark == 1 else self.p1

    def cancel_turn_timer(self) -> None:
        current = asyncio.current_task()
        if self._turn_task is not None and not self._turn_task.done() and self._turn_task is not current:
            self._turn_task.cancel()
        self._turn_task = None

    def start_turn_timer(self) -> None:
        self.cancel_turn_timer()
        self._turn_seq += 1
        seq = self._turn_seq
        deadline = settings.now() + timedelta(seconds=self.turn_seconds)
        self.turn_deadline_epoch = int(deadline.timestamp())
        self._turn_task = asyncio.create_task(self._turn_timeout_worker(seq))

    def finish(self) -> None:
        self.finished = True
        self.cancel_turn_timer()
        self.cog.unregister_timed_view(self)
        self.stop()

    def build_timeout_embed(self, loser: discord.Member, winner: discord.Member) -> discord.Embed:
        embed = discord.Embed(
            title=f"⏱️ ¡Tiempo agotado! Gana {winner.display_name}",
            description=(
                f"{loser.mention} no movió en **{self.turn_seconds}s**.\n"
                f"Victoria automática para {winner.mention}."
            ),
            color=WIN_COLOR,
        )
        embed.set_footer(text=_footer_time(GAME_NAMES[self.game_key]))
        return embed

    async def _turn_timeout_worker(self, seq: int) -> None:
        try:
            await asyncio.sleep(self.turn_seconds)
        except asyncio.CancelledError:
            return
        if self.finished or seq != self._turn_seq:
            return
        loser = self.current_player
        winner = self.waiting_player
        self.finish()
        await self.cog.record_match_result(
            self.game_key,
            self.p1,
            self.p2,
            winner=winner,
            summary="Victoria por tiempo agotado",
        )
        rematch = RematchView(self.cog, self.game_key, self.p1, self.p2)
        if self.message is not None:
            try:
                await self.message.edit(
                    embed=self.build_timeout_embed(loser, winner),
                    view=rematch,
                )
                rematch.message = self.message
            except discord.HTTPException:
                pass

    async def handle_surrender(self, interaction: discord.Interaction) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Esta partida ya terminó.", ephemeral=True)
            return
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message(
                "⚠️ Solo los jugadores pueden rendirse.",
                ephemeral=True,
            )
            return
        loser = self.p1 if interaction.user.id == self.p1.id else self.p2
        winner = self.p2 if loser.id == self.p1.id else self.p1
        self.finish()
        await self.cog.record_match_result(
            self.game_key,
            self.p1,
            self.p2,
            winner=winner,
            summary="Victoria por rendición",
        )
        embed = discord.Embed(
            title=f"🏳️ ¡Gana {winner.display_name}!",
            description=f"{loser.mention} se rindió en **{GAME_NAMES[self.game_key]}**.",
            color=WIN_COLOR,
        )
        embed.set_footer(text=_footer_time(GAME_NAMES[self.game_key]))
        rematch = RematchView(self.cog, self.game_key, self.p1, self.p2)
        await interaction.response.edit_message(embed=embed, view=rematch)
        rematch.message = interaction.message

    async def on_timeout(self) -> None:
        if self.finished:
            return
        self.finish()
        _disable_all(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class TicTacToeView(_TimedDuelView):
    def __init__(self, cog: GamesCog, p1: discord.Member, p2: discord.Member) -> None:
        super().__init__(
            cog,
            "gato",
            p1,
            p2,
            view_timeout=180,
            turn_seconds=TTT_TURN_SECONDS,
        )
        self.board = TicTacToeBoard()
        self.cell_buttons: list[_TicTacToeCellButton] = []
        for idx in range(9):
            btn = _TicTacToeCellButton(idx)
            self.cell_buttons.append(btn)
            self.add_item(btn)

        surrender_btn = discord.ui.Button(
            label="Rendirse",
            emoji="🏳️",
            style=discord.ButtonStyle.danger,
            row=3,
        )
        surrender_btn.callback = self.handle_surrender  # type: ignore[method-assign]
        self.add_item(surrender_btn)
        self.start_turn_timer()

    def _sync_board_buttons(self, winning_line: tuple[int, int, int] | None = None) -> None:
        win_set = set(winning_line) if winning_line else set()
        for idx, btn in enumerate(self.cell_buttons):
            val = self.board.cells[idx]
            if val == 1:
                btn.emoji = None
                btn.label = "X"
                btn.style = discord.ButtonStyle.success if idx in win_set else discord.ButtonStyle.danger
                btn.disabled = True
            elif val == 2:
                btn.emoji = None
                btn.label = "O"
                btn.style = discord.ButtonStyle.success if idx in win_set else discord.ButtonStyle.primary
                btn.disabled = True
            else:
                btn.disabled = self.finished

    def build_embed(self, *, title: str | None = None, description: str | None = None, color: discord.Color | None = None) -> discord.Embed:
        if description is None:
            mark = "🟥 X" if self.turn_mark == 1 else "🟦 O"
            description = (
                f"Turno de {self.current_player.mention} ({mark})\n"
                f"Tiempo límite: <t:{self.turn_deadline_epoch}:R>"
            )
        embed = discord.Embed(
            title=title or "⭕ Gato (Tic-Tac-Toe)",
            description=description,
            color=color or DUEL_COLOR,
        )
        embed.add_field(name="🟥 Jugador 1 (X)", value=self.p1.mention, inline=True)
        embed.add_field(name="🟦 Jugador 2 (O)", value=self.p2.mention, inline=True)
        embed.set_footer(text=_footer_time(f"{TTT_TURN_SECONDS}s por turno"))
        return embed

    async def handle_move(self, interaction: discord.Interaction, index: int) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Esta partida ya terminó.", ephemeral=True)
            return
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message("⚠️ No estás en esta partida.", ephemeral=True)
            return
        if interaction.user.id != self.current_player.id:
            await interaction.response.send_message(
                f"⏳ No es tu turno; le toca a {self.current_player.display_name}.",
                ephemeral=True,
            )
            return
        if not self.board.play(index, self.turn_mark):
            await interaction.response.send_message("⚠️ Esa casilla ya está ocupada.", ephemeral=True)
            return

        winner_mark, win_line = self.board.check_winner()
        if winner_mark != 0:
            winner = self.p1 if winner_mark == 1 else self.p2
            self.finish()
            self._sync_board_buttons(win_line)
            await self.cog.record_match_result(
                "gato",
                self.p1,
                self.p2,
                winner=winner,
                summary="3 en línea",
            )
            embed = self.build_embed(
                title=f"🏆 ¡Gana {winner.display_name}!",
                description=f"{winner.mention} conectó 3 en línea.",
                color=WIN_COLOR,
            )
            rematch = RematchView(self.cog, "gato", self.p1, self.p2)
            # Mostrar el tablero final sin botones activos arriba o con revancha debajo.
            await interaction.response.edit_message(embed=embed, view=self)
            msg = await interaction.followup.send(
                f"🏆 **Gato terminado** — ¿Quieren revancha, {self.p1.mention} y {self.p2.mention}?",
                view=rematch,
            )
            rematch.message = msg
            return

        if self.board.is_full():
            self.finish()
            self._sync_board_buttons()
            await self.cog.record_match_result(
                "gato",
                self.p1,
                self.p2,
                winner=None,
                is_draw=True,
                summary="Empate (tablero lleno)",
            )
            embed = self.build_embed(
                title="🤝 ¡Empate!",
                description="El tablero se llenó sin ganador.",
                color=DRAW_COLOR,
            )
            rematch = RematchView(self.cog, "gato", self.p1, self.p2)
            await interaction.response.edit_message(embed=embed, view=self)
            msg = await interaction.followup.send(
                f"🤝 **Empate** — ¿Revancha, {self.p1.mention} y {self.p2.mention}?",
                view=rematch,
            )
            rematch.message = msg
            return

        self.turn_mark = 2 if self.turn_mark == 1 else 1
        self._sync_board_buttons()
        self.start_turn_timer()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class _Connect4ColButton(discord.ui.Button):
    def __init__(self, col: int) -> None:
        super().__init__(
            emoji=NUM_EMOJIS[col],
            style=discord.ButtonStyle.primary,
            row=0 if col < 4 else 1,
        )
        self.col = col

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if isinstance(view, Connect4View):
            await view.handle_drop(interaction, self.col)


class Connect4View(_TimedDuelView):
    def __init__(self, cog: GamesCog, p1: discord.Member, p2: discord.Member) -> None:
        super().__init__(
            cog,
            "conecta4",
            p1,
            p2,
            view_timeout=300,
            turn_seconds=C4_TURN_SECONDS,
        )
        self.board = Connect4Board()
        self.col_buttons: list[_Connect4ColButton] = []
        for col in range(self.board.COLS):
            btn = _Connect4ColButton(col)
            self.col_buttons.append(btn)
            self.add_item(btn)

        surrender_btn = discord.ui.Button(
            label="Rendirse",
            emoji="🏳️",
            style=discord.ButtonStyle.danger,
            row=1,
        )
        surrender_btn.callback = self.handle_surrender  # type: ignore[method-assign]
        self.add_item(surrender_btn)
        self.start_turn_timer()

    def _sync_buttons(self) -> None:
        for col, btn in enumerate(self.col_buttons):
            btn.disabled = self.finished or not self.board.can_drop(col)

    def build_embed(
        self,
        *,
        title: str | None = None,
        status_text: str | None = None,
        winning_cells: set[tuple[int, int]] | None = None,
        color: discord.Color | None = None,
    ) -> discord.Embed:
        if status_text is None:
            disc = "🔴" if self.turn_mark == 1 else "🟡"
            status_text = (
                f"Turno de {self.current_player.mention} ({disc})\n"
                f"Tiempo límite: <t:{self.turn_deadline_epoch}:R>"
            )
        embed = discord.Embed(
            title=title or "🔴 Conecta 4",
            description=f"{status_text}\n\n{self.board.render_grid(winning_cells)}",
            color=color or DUEL_COLOR,
        )
        embed.add_field(name="🔴 Jugador 1", value=self.p1.mention, inline=True)
        embed.add_field(name="🟡 Jugador 2", value=self.p2.mention, inline=True)
        embed.set_footer(text=_footer_time(f"{C4_TURN_SECONDS}s por turno"))
        return embed

    def build_timeout_embed(self, loser: discord.Member, winner: discord.Member) -> discord.Embed:
        return self.build_embed(
            title=f"⏱️ ¡Tiempo agotado! Gana {winner.display_name}",
            status_text=f"{loser.mention} no movió en **{self.turn_seconds}s**.",
            color=WIN_COLOR,
        )

    async def handle_drop(self, interaction: discord.Interaction, col: int) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Esta partida ya terminó.", ephemeral=True)
            return
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message("⚠️ No estás en esta partida.", ephemeral=True)
            return
        if interaction.user.id != self.current_player.id:
            await interaction.response.send_message(
                f"⏳ No es tu turno; le toca a {self.current_player.display_name}.",
                ephemeral=True,
            )
            return

        row = self.board.drop(col, self.turn_mark)
        if row is None:
            await interaction.response.send_message("⚠️ Esa columna ya está llena.", ephemeral=True)
            return

        winner_disc, coords = self.board.check_winner()
        if winner_disc != 0:
            winner = self.p1 if winner_disc == 1 else self.p2
            self.finish()
            await self.cog.record_match_result(
                "conecta4",
                self.p1,
                self.p2,
                winner=winner,
                summary="4 en línea",
            )
            win_cells = set(coords or [])
            embed = self.build_embed(
                title=f"🏆 ¡Gana {winner.display_name}!",
                status_text=f"{winner.mention} conectó 4 en línea.",
                winning_cells=win_cells,
                color=WIN_COLOR,
            )
            rematch = RematchView(self.cog, "conecta4", self.p1, self.p2)
            await interaction.response.edit_message(embed=embed, view=rematch)
            rematch.message = interaction.message
            return

        if self.board.is_full():
            self.finish()
            await self.cog.record_match_result(
                "conecta4",
                self.p1,
                self.p2,
                winner=None,
                is_draw=True,
                summary="Empate (tablero lleno)",
            )
            embed = self.build_embed(
                title="🤝 ¡Empate!",
                status_text="Todas las columnas se llenaron sin ganador.",
                color=DRAW_COLOR,
            )
            rematch = RematchView(self.cog, "conecta4", self.p1, self.p2)
            await interaction.response.edit_message(embed=embed, view=rematch)
            rematch.message = interaction.message
            return

        self.turn_mark = 2 if self.turn_mark == 1 else 1
        self._sync_buttons()
        self.start_turn_timer()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


# ======================================================================
# Duelos externos: Lichess, Pokémon Showdown y TETR.IO (.ttrm)
# ======================================================================


class LichessLinkModal(discord.ui.Modal, title="Verificar partida de Lichess"):
    game_input = discord.ui.TextInput(
        label="Link o ID de partida de Lichess",
        placeholder="https://lichess.org/ovdODEHx",
        required=True,
        max_length=150,
    )

    def __init__(self, duel_view: LichessDuelView) -> None:
        super().__init__()
        self.duel_view = duel_view

    async def on_submit(self, interaction: discord.Interaction) -> None:
        gid = extract_lichess_game_id(self.game_input.value)
        if not gid:
            await interaction.response.send_message(
                "⚠️ Link o ID de Lichess inválido.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        ok, msg = await self.duel_view.check_game(gid, manual=True)
        await interaction.followup.send(f"{'✅' if ok else 'ℹ️'} {msg}", ephemeral=True)


class LichessDuelView(discord.ui.View):
    def __init__(
        self,
        cog: GamesCog,
        white_player: discord.Member,
        black_player: discord.Member,
        *,
        game_id: str | None = None,
        url_white: str | None = None,
        url_black: str | None = None,
        clock_label: str = "5+0",
    ) -> None:
        super().__init__(timeout=LICHESS_POLL_MAX_SECONDS + 60)
        self.cog = cog
        self.white = white_player
        self.black = black_player
        self.game_id = game_id
        self.clock_label = clock_label
        self.finished: bool = False
        self.message: discord.Message | None = None
        self._poll_task: asyncio.Task[None] | None = None

        if url_white:
            self.add_item(discord.ui.Button(label="Jugar Blancas", emoji="⚪", url=url_white, row=0))
        if url_black:
            self.add_item(discord.ui.Button(label="Jugar Negras", emoji="⚫", url=url_black, row=0))

        verify_btn = discord.ui.Button(
            label="Verificar resultado",
            emoji="✅",
            style=discord.ButtonStyle.success,
            row=1,
        )
        verify_btn.callback = self._on_verify  # type: ignore[method-assign]
        self.add_item(verify_btn)

        other_btn = discord.ui.Button(
            label="Verificar otro link",
            emoji="🔗",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        other_btn.callback = self._on_other_link  # type: ignore[method-assign]
        self.add_item(other_btn)

        if game_id:
            self._poll_task = asyncio.create_task(self._auto_poll())
            cog.register_external_poll(self._poll_task)

    def _cancel_poll(self) -> None:
        current = asyncio.current_task()
        if self._poll_task is not None and not self._poll_task.done() and self._poll_task is not current:
            self._poll_task.cancel()
        if self._poll_task is not None:
            self.cog.unregister_external_poll(self._poll_task)
        self._poll_task = None

    async def _auto_poll(self) -> None:
        elapsed = 0
        try:
            while not self.finished and elapsed < LICHESS_POLL_MAX_SECONDS and self.game_id:
                await asyncio.sleep(LICHESS_POLL_INTERVAL_SECONDS)
                elapsed += LICHESS_POLL_INTERVAL_SECONDS
                if self.finished:
                    return
                try:
                    await self.check_game(self.game_id, manual=False)
                except Exception as exc:
                    logger.debug("Poll Lichess %s: %s", self.game_id, exc)
        except asyncio.CancelledError:
            return

    async def check_game(self, game_id: str, *, manual: bool) -> tuple[bool, str]:
        if self.finished:
            return True, "Esta partida ya fue registrada."
        try:
            data = await self.cog.lichess.fetch_game(game_id)
        except ExternalGameError as exc:
            return False, str(exc)

        if not data["finished"]:
            return False, f"La partida aún sigue en curso (estado: `{data['status']}`)."

        if data["aborted"]:
            self.finished = True
            self._cancel_poll()
            _disable_all(self)
            embed = discord.Embed(
                title="♟️ Partida de Lichess abortada",
                description="La partida se canceló sin resultado; no se registró en el ranking.",
                color=CANCEL_COLOR,
            )
            embed.set_footer(text=_footer_time("Ajedrez (Lichess)"))
            if self.message is not None:
                try:
                    await self.message.edit(embed=embed, view=self)
                except discord.HTTPException:
                    pass
            return True, "La partida fue abortada (no suma al ranking)."

        winner: discord.Member | None = None
        if data["winner"] == "white":
            winner = self.white
        elif data["winner"] == "black":
            winner = self.black
        is_draw = data["is_draw"] or winner is None

        moves_count = int(data["moves_count"])
        status = str(data["status"])
        base_metrics: dict[str, Any] = {
            "matches_with_moves": 1 if moves_count > 0 else 0,
            "sum_moves": moves_count,
        }
        if status == "mate":
            base_metrics["count_mate"] = 1
        elif status == "resign":
            base_metrics["count_resign"] = 1
        elif status in ("timeout", "outoftime"):
            base_metrics["count_timeout"] = 1

        summary_parts = [f"Estado: {status}"]
        if moves_count:
            summary_parts.append(f"{moves_count} jugadas")
        if data["opening"]:
            summary_parts.append(data["opening"][:60])

        recorded = await self.cog.record_match_result(
            "ajedrez",
            self.white,
            self.black,
            winner=winner,
            is_draw=is_draw,
            external_match_id=data["id"],
            summary=" • ".join(summary_parts),
            p1_metrics=base_metrics if winner == self.white else {"matches_with_moves": base_metrics["matches_with_moves"], "sum_moves": moves_count},
            p2_metrics=base_metrics if winner == self.black else {"matches_with_moves": base_metrics["matches_with_moves"], "sum_moves": moves_count},
        )
        if not recorded and manual:
            return False, "Esta partida de Lichess ya estaba registrada previamente."

        self.finished = True
        self._cancel_poll()
        self.stop()
        _disable_all(self)

        if is_draw:
            title = "🤝 ¡Empate en Ajedrez (Lichess)!"
            desc = f"{self.white.mention} y {self.black.mention} empataron ({status})."
            color = DRAW_COLOR
        else:
            assert winner is not None
            title = f"🏆 ¡Gana {winner.display_name} en Ajedrez!"
            desc = f"{winner.mention} se llevó la victoria ({status})."
            color = WIN_COLOR

        embed = discord.Embed(
            title=title,
            description=f"{desc}\n[Ver partida en Lichess]({data['url']})",
            color=color,
        )
        embed.add_field(name="⚪ Blancas", value=self.white.mention, inline=True)
        embed.add_field(name="⚫ Negras", value=self.black.mention, inline=True)
        embed.add_field(name="📊 Detalles", value=" • ".join(summary_parts), inline=False)
        embed.set_footer(text=_footer_time("Guardado en /ranking"))
        if self.message is not None:
            try:
                await self.message.edit(embed=embed, view=self)
            except discord.HTTPException:
                pass
        return True, "Resultado verificado y guardado en el ranking."

    async def _on_verify(self, interaction: discord.Interaction) -> None:
        if interaction.user.id not in (self.white.id, self.black.id):
            await interaction.response.send_message("⚠️ Solo los jugadores pueden verificar.", ephemeral=True)
            return
        if not self.game_id:
            await interaction.response.send_modal(LichessLinkModal(self))
            return
        await interaction.response.defer(ephemeral=True)
        ok, msg = await self.check_game(self.game_id, manual=True)
        await interaction.followup.send(f"{'✅' if ok else 'ℹ️'} {msg}", ephemeral=True)

    async def _on_other_link(self, interaction: discord.Interaction) -> None:
        if interaction.user.id not in (self.white.id, self.black.id):
            await interaction.response.send_message("⚠️ Solo los jugadores pueden verificar.", ephemeral=True)
            return
        await interaction.response.send_modal(LichessLinkModal(self))

    async def on_timeout(self) -> None:
        self._cancel_poll()
        if self.finished:
            return
        _disable_all(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class ShowdownReplayModal(discord.ui.Modal, title="Verificar replay de Pokémon Showdown"):
    replay_url = discord.ui.TextInput(
        label="Link del replay público",
        placeholder="https://replay.pokemonshowdown.com/gen9randombattle-123456",
        required=True,
        max_length=200,
    )
    p1_name_input = discord.ui.TextInput(
        label="Usuario Showdown del retador",
        placeholder="Exacto como sale en el replay",
        required=True,
        max_length=60,
    )
    p2_name_input = discord.ui.TextInput(
        label="Usuario Showdown del rival",
        placeholder="Exacto como sale en el replay",
        required=True,
        max_length=60,
    )

    def __init__(
        self,
        duel_view: ShowdownDuelView,
        p1_default: str = "",
        p2_default: str = "",
    ) -> None:
        super().__init__()
        self.duel_view = duel_view
        if p1_default:
            self.p1_name_input.default = p1_default
        if p2_default:
            self.p2_name_input.default = p2_default

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.duel_view.finished:
            await interaction.response.send_message("ℹ️ Este duelo ya fue registrado.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            replay = await self.duel_view.cog.showdown.fetch_replay(self.replay_url.value)
        except ExternalGameError as exc:
            await interaction.followup.send(f"⚠️ {exc}", ephemeral=True)
            return

        p1_sd = self.p1_name_input.value.strip().lower()
        p2_sd = self.p2_name_input.value.strip().lower()
        if p1_sd == p2_sd:
            await interaction.followup.send("⚠️ Los dos usuarios de Showdown no pueden ser iguales.", ephemeral=True)
            return

        replay_players_lower = {p.lower() for p in replay["players"]}
        if p1_sd not in replay_players_lower or p2_sd not in replay_players_lower:
            found = ", ".join(replay["players"]) or "desconocidos"
            await interaction.followup.send(
                f"⚠️ Los usuarios indicados no coinciden con los del replay (`{found}`).",
                ephemeral=True,
            )
            return

        winner_member: discord.Member | None = None
        is_draw = bool(replay["is_tie"])
        if replay["winner"]:
            wl = replay["winner"].lower()
            if wl == p1_sd:
                winner_member = self.duel_view.p1
            elif wl == p2_sd:
                winner_member = self.duel_view.p2
        elif not is_draw:
            await interaction.followup.send("⚠️ El replay no muestra un ganador ni un empate.", ephemeral=True)
            return

        turns = int(replay["turns"])
        metrics = {"matches_with_turns": 1 if turns > 0 else 0, "sum_turns": turns}
        summary = f"{replay['format']} • {turns} turno(s)" if turns else str(replay["format"])

        recorded = await self.duel_view.cog.record_match_result(
            "pokemon",
            self.duel_view.p1,
            self.duel_view.p2,
            winner=winner_member,
            is_draw=is_draw,
            external_match_id=replay["replay_id"],
            summary=summary,
            p1_metrics=metrics,
            p2_metrics=metrics,
        )
        if not recorded:
            await interaction.followup.send("⚠️ Este replay ya estaba registrado en el ranking.", ephemeral=True)
            return

        self.duel_view.finished = True
        self.duel_view.stop()
        _disable_all(self.duel_view)

        if is_draw:
            title = "🤝 ¡Empate en Pokémon Showdown!"
            desc = f"{self.duel_view.p1.mention} y {self.duel_view.p2.mention} empataron."
            color = DRAW_COLOR
        else:
            assert winner_member is not None
            title = f"🏆 ¡Gana {winner_member.display_name} en Pokémon Showdown!"
            desc = f"{winner_member.mention} ganó la batalla (`{replay['winner']}`)."
            color = WIN_COLOR

        embed = discord.Embed(
            title=title,
            description=f"{desc}\n[Ver replay en Showdown]({replay['url']})",
            color=color,
        )
        embed.add_field(name=self.duel_view.p1.display_name, value=f"`{self.p1_name_input.value.strip()}`", inline=True)
        embed.add_field(name=self.duel_view.p2.display_name, value=f"`{self.p2_name_input.value.strip()}`", inline=True)
        embed.add_field(name="📊 Detalles", value=summary, inline=False)
        embed.set_footer(text=_footer_time("Guardado en /ranking"))

        if self.duel_view.message is not None:
            try:
                await self.duel_view.message.edit(embed=embed, view=self.duel_view)
            except discord.HTTPException:
                pass
        await interaction.followup.send("✅ Replay verificado y guardado en el ranking.", ephemeral=True)


class ShowdownDuelView(discord.ui.View):
    def __init__(
        self,
        cog: GamesCog,
        p1: discord.Member,
        p2: discord.Member,
        format_label: str,
        p1_default: str = "",
        p2_default: str = "",
    ) -> None:
        super().__init__(timeout=1800)
        self.cog = cog
        self.p1 = p1
        self.p2 = p2
        self.format_label = format_label
        self.p1_default = p1_default
        self.p2_default = p2_default
        self.finished: bool = False
        self.message: discord.Message | None = None

        self.add_item(
            discord.ui.Button(
                label="Abrir Pokémon Showdown",
                emoji="🌐",
                url="https://play.pokemonshowdown.com/",
                row=0,
            )
        )
        verify_btn = discord.ui.Button(
            label="Subir replay y verificar",
            emoji="📩",
            style=discord.ButtonStyle.success,
            row=0,
        )
        verify_btn.callback = self._on_submit_replay  # type: ignore[method-assign]
        self.add_item(verify_btn)

    async def _on_submit_replay(self, interaction: discord.Interaction) -> None:
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message("⚠️ Solo los jugadores del duelo pueden subir el replay.", ephemeral=True)
            return
        if self.finished:
            await interaction.response.send_message("ℹ️ Este duelo ya terminó.", ephemeral=True)
            return
        await interaction.response.send_modal(
            ShowdownReplayModal(self, self.p1_default, self.p2_default)
        )

    async def on_timeout(self) -> None:
        if self.finished:
            return
        _disable_all(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class TetrioConfirmView(discord.ui.View):
    """Confirma qué usuario de TETR.IO corresponde a cada miembro de Discord cuando no están vinculados."""

    def __init__(
        self,
        cog: GamesCog,
        p1: discord.Member,
        p2: discord.Member,
        parsed: dict[str, Any],
    ) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.p1 = p1
        self.p2 = p2
        self.parsed = parsed
        self.finished: bool = False
        self.message: discord.Message | None = None

        ta = parsed["players"][0]["username"]
        tb = parsed["players"][1]["username"]
        btn_a = discord.ui.Button(
            label=f"{p1.display_name[:25]} = {ta[:25]}",
            style=discord.ButtonStyle.primary,
            row=0,
        )
        btn_a.callback = self._assign_normal  # type: ignore[method-assign]
        self.add_item(btn_a)

        btn_b = discord.ui.Button(
            label=f"{p1.display_name[:25]} = {tb[:25]}",
            style=discord.ButtonStyle.secondary,
            row=0,
        )
        btn_b.callback = self._assign_swapped  # type: ignore[method-assign]
        self.add_item(btn_b)

    async def _finalize(self, interaction: discord.Interaction, swapped: bool) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Este replay ya fue registrado.", ephemeral=True)
            return
        if interaction.user.id not in (self.p1.id, self.p2.id):
            await interaction.response.send_message("⚠️ Solo los dos jugadores pueden confirmar.", ephemeral=True)
            return

        tp_a = self.parsed["players"][0]
        tp_b = self.parsed["players"][1]
        p1_data, p2_data = (tp_b, tp_a) if swapped else (tp_a, tp_b)
        embed, ok_msg = await self.cog._save_tetrio_result(self.p1, self.p2, p1_data, p2_data, self.parsed)
        self.finished = True
        self.stop()
        _disable_all(self)
        await interaction.response.edit_message(content=ok_msg, embed=embed, view=self)

    async def _assign_normal(self, interaction: discord.Interaction) -> None:
        await self._finalize(interaction, swapped=False)

    async def _assign_swapped(self, interaction: discord.Interaction) -> None:
        await self._finalize(interaction, swapped=True)

    async def on_timeout(self) -> None:
        if self.finished:
            return
        _disable_all(self)
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


# ======================================================================
# Cog principal del Módulo 5 + Duelos Externos
# ======================================================================


class GamesCog(commands.Cog):
    """Módulo 5: Ruleta colaborativa y duelos 1v1 (nativos + Lichess, Showdown, TETR.IO)."""

    HELP_METADATA: dict[str, Any] = {
        "key": "duelos",
        "title": "Ruleta y Duelos",
        "emoji": "🎲",
        "description": "Ruleta colaborativa y duelos 1v1 (PPT, Gato, Conecta 4, Lichess, Showdown, TETR.IO).",
        "commands": [
            {
                "name": "/ruleta",
                "usage": "/ruleta [titulo]",
                "description": (
                    "Inicia una ruleta colaborativa donde cualquiera puede añadir opciones "
                    "y solo quien la abrió puede girar, quitar la ganadora o cerrar."
                ),
                "example": "/ruleta titulo:¿Qué jugamos hoy?",
                "admin": False,
            },
            {
                "name": "/duelo ppt",
                "usage": "/duelo ppt @rival",
                "description": "Reta a un miembro a Piedra, Papel o Tijera (elecciones secretas y revancha).",
                "example": "/duelo ppt rival:@usuario",
                "admin": False,
            },
            {
                "name": "/duelo gato",
                "usage": "/duelo gato @rival",
                "description": f"Reta a un miembro a Gato / Tic-Tac-Toe ({TTT_TURN_SECONDS}s por turno).",
                "example": "/duelo gato rival:@usuario",
                "admin": False,
            },
            {
                "name": "/duelo conecta4",
                "usage": "/duelo conecta4 @rival",
                "description": f"Reta a un miembro a Conecta 4 ({C4_TURN_SECONDS}s por turno).",
                "example": "/duelo conecta4 rival:@usuario",
                "admin": False,
            },
            {
                "name": "/duelo ajedrez",
                "usage": "/duelo ajedrez @rival [ritmo]",
                "description": "Crea o verifica una partida 1v1 de Lichess y la guarda en /ranking.",
                "example": "/duelo ajedrez rival:@usuario ritmo:5+0",
                "admin": False,
            },
            {
                "name": "/duelo pokemon",
                "usage": "/duelo pokemon @rival [formato]",
                "description": "Abre un duelo de Pokémon Showdown y valida el link del replay.",
                "example": "/duelo pokemon rival:@usuario formato:gen9randombattle",
                "admin": False,
            },
            {
                "name": "/duelo tetrio",
                "usage": "/duelo tetrio @rival archivo.ttrm",
                "description": "Valida un replay .ttrm de TETR.IO y guarda ganador + APM/PPS/VS.",
                "example": "/duelo tetrio rival:@usuario archivo:replay.ttrm",
                "admin": False,
            },
        ],
    }

    duelo_group = app_commands.Group(
        name="duelo",
        description="Reta a otro miembro de La Pingüina a un duelo 1v1.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.lichess = LichessClient(settings.lichess_api_token)
        self.showdown = ShowdownClient()
        self._active_timed_views: set[_TimedDuelView] = set()
        self._external_polls: set[asyncio.Task[None]] = set()

    def register_timed_view(self, view: _TimedDuelView) -> None:
        self._active_timed_views.add(view)

    def unregister_timed_view(self, view: _TimedDuelView) -> None:
        self._active_timed_views.discard(view)

    def register_external_poll(self, task: asyncio.Task[None]) -> None:
        self._external_polls.add(task)

    def unregister_external_poll(self, task: asyncio.Task[None]) -> None:
        self._external_polls.discard(task)

    async def cog_unload(self) -> None:
        for view in list(self._active_timed_views):
            view.cancel_turn_timer()
            view.stop()
        self._active_timed_views.clear()
        for task in list(self._external_polls):
            task.cancel()
        self._external_polls.clear()
        await self.lichess.close()
        await self.showdown.close()

    async def record_match_result(
        self,
        game: str,
        p1: discord.Member,
        p2: discord.Member,
        *,
        winner: discord.Member | None,
        is_draw: bool = False,
        external_match_id: str | None = None,
        summary: str = "",
        p1_metrics: dict[str, Any] | None = None,
        p2_metrics: dict[str, Any] | None = None,
    ) -> bool:
        try:
            return await self.bot.db.record_game_match(  # type: ignore[attr-defined]
                p1.guild.id,
                game,
                p1.id,
                p1.display_name,
                p2.id,
                p2.display_name,
                winner_id=winner.id if winner is not None else None,
                is_draw=is_draw,
                external_match_id=external_match_id,
                summary=summary,
                p1_metrics=p1_metrics,
                p2_metrics=p2_metrics,
                created_at=settings.now().isoformat(),
            )
        except Exception as exc:
            logger.warning("No se pudo registrar partida '%s' en SQLite: %s", game, exc)
            return False

    async def _save_tetrio_result(
        self,
        p1: discord.Member,
        p2: discord.Member,
        p1_data: dict[str, Any],
        p2_data: dict[str, Any],
        parsed: dict[str, Any],
    ) -> tuple[discord.Embed, str]:
        p1_wins = int(p1_data["wins"])
        p2_wins = int(p2_data["wins"])
        if p1_wins > p2_wins:
            winner: discord.Member | None = p1
            is_draw = False
        elif p2_wins > p1_wins:
            winner = p2
            is_draw = False
        else:
            winner = None
            is_draw = True

        score_str = f"{p1_wins}-{p2_wins}"
        recorded = await self.record_match_result(
            "tetrio",
            p1,
            p2,
            winner=winner,
            is_draw=is_draw,
            external_match_id=parsed["match_id"],
            summary=f"{score_str} ({p1_data['username']} vs {p2_data['username']})",
            p1_metrics=build_tetrio_metrics_delta(p1_data, p2_wins),
            p2_metrics=build_tetrio_metrics_delta(p2_data, p1_wins),
        )

        if is_draw:
            title = f"🤝 Empate en TETR.IO ({score_str})"
            color = DRAW_COLOR
        else:
            assert winner is not None
            title = f"🏆 ¡Gana {winner.display_name} en TETR.IO! ({score_str})"
            color = WIN_COLOR

        embed = discord.Embed(title=title, color=color)
        embed.add_field(
            name=f"🧱 {p1.display_name} (`{p1_data['username']}`)",
            value=(
                f"Rondas: **{p1_wins}**\n"
                f"APM: **{p1_data['apm']:.2f}** • PPS: **{p1_data['pps']:.2f}** • VS: **{p1_data['vs']:.2f}**"
            ),
            inline=True,
        )
        embed.add_field(
            name=f"🧱 {p2.display_name} (`{p2_data['username']}`)",
            value=(
                f"Rondas: **{p2_wins}**\n"
                f"APM: **{p2_data['apm']:.2f}** • PPS: **{p2_data['pps']:.2f}** • VS: **{p2_data['vs']:.2f}**"
            ),
            inline=True,
        )
        embed.set_footer(text=_footer_time(f"Replay {parsed['match_id']}"))
        msg = (
            "✅ Replay `.ttrm` validado y guardado en `/ranking`."
            if recorded
            else "ℹ️ Este replay ya estaba registrado previamente (no se duplicaron stats)."
        )
        return embed, msg

    async def start_duel_on_interaction(
        self,
        interaction: discord.Interaction,
        game: str,
        p1: discord.Member,
        p2: discord.Member,
        *,
        edit_message: bool,
    ) -> None:
        if game == "ppt":
            view: discord.ui.View = RPSView(self, p1, p2)
            embed = view.build_embed()  # type: ignore[union-attr]
        elif game == "gato":
            view = TicTacToeView(self, p1, p2)
            embed = view.build_embed()  # type: ignore[union-attr]
        else:
            view = Connect4View(self, p1, p2)
            embed = view.build_embed()  # type: ignore[union-attr]

        logger.info(
            "Iniciando duelo '%s' entre %s y %s.",
            game,
            p1.display_name,
            p2.display_name,
        )
        if edit_message:
            await interaction.response.edit_message(embed=embed, view=view)
            view.message = interaction.message  # type: ignore[attr-defined]
        else:
            await interaction.response.send_message(embed=embed, view=view)
            view.message = await interaction.original_response()  # type: ignore[attr-defined]

    async def _send_challenge(
        self,
        interaction: discord.Interaction,
        game: str,
        rival: discord.Member,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return
        if rival.bot:
            await interaction.response.send_message(
                "⚠️ No puedes retar a un bot. Reta a alguien real.",
                ephemeral=True,
            )
            return
        if rival.id == interaction.user.id:
            await interaction.response.send_message(
                "⚠️ No puedes retarte a ti mismo.",
                ephemeral=True,
            )
            return

        view = DuelChallengeView(self, game, interaction.user, rival)
        embed = discord.Embed(
            title=f"{GAME_EMOJIS[game]} Reto de {GAME_NAMES[game]}",
            description=(
                f"{interaction.user.mention} reta a {rival.mention} a un duelo 1v1.\n"
                "Tienes **90 segundos** para aceptar."
            ),
            color=DUEL_COLOR,
        )
        embed.set_footer(text=_footer_time())
        await interaction.response.send_message(
            content=f"{rival.mention}",
            embed=embed,
            view=view,
        )
        view.message = await interaction.original_response()

    @app_commands.command(
        name="ruleta",
        description="Inicia una ruleta colaborativa para decidir entre varias opciones.",
    )
    @app_commands.describe(titulo="Pregunta o título opcional para la ruleta.")
    async def ruleta(
        self,
        interaction: discord.Interaction,
        titulo: str = "Ruleta de La Pingüina",
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message(
                "⚠️ Este comando solo funciona dentro de *La Pingüina*.",
                ephemeral=True,
            )
            return

        clean_title = titulo.strip()[:100] or "Ruleta de La Pingüina"
        view = RouletteView(interaction.user.id, interaction.user.display_name, clean_title)
        await interaction.response.send_message(embed=view.build_embed(), view=view)
        view.message = await interaction.original_response()
        logger.info("Ruleta iniciada por %s: '%s'.", interaction.user.display_name, clean_title)

    @duelo_group.command(name="ppt", description="Reta a otro miembro a Piedra, Papel o Tijera.")
    @app_commands.describe(rival="Usuario al que quieres retar.")
    async def duelo_ppt(self, interaction: discord.Interaction, rival: discord.Member) -> None:
        await self._send_challenge(interaction, "ppt", rival)

    @duelo_group.command(
        name="gato",
        description=f"Reta a otro miembro a Gato / Tic-Tac-Toe ({TTT_TURN_SECONDS}s por turno).",
    )
    @app_commands.describe(rival="Usuario al que quieres retar.")
    async def duelo_gato(self, interaction: discord.Interaction, rival: discord.Member) -> None:
        await self._send_challenge(interaction, "gato", rival)

    @duelo_group.command(
        name="conecta4",
        description=f"Reta a otro miembro a Conecta 4 ({C4_TURN_SECONDS}s por turno).",
    )
    @app_commands.describe(rival="Usuario al que quieres retar.")
    async def duelo_conecta4(self, interaction: discord.Interaction, rival: discord.Member) -> None:
        await self._send_challenge(interaction, "conecta4", rival)

    @duelo_group.command(
        name="ajedrez",
        description="Crea o verifica un duelo 1v1 de Ajedrez en Lichess.",
    )
    @app_commands.describe(
        rival="Usuario al que quieres retar.",
        ritmo="Control de tiempo (minutos + incremento).",
    )
    @app_commands.choices(
        ritmo=[
            app_commands.Choice(name="1+0 Bullet", value="60+0"),
            app_commands.Choice(name="3+2 Blitz", value="180+2"),
            app_commands.Choice(name="5+0 Blitz", value="300+0"),
            app_commands.Choice(name="10+0 Rápida", value="600+0"),
        ]
    )
    async def duelo_ajedrez(
        self,
        interaction: discord.Interaction,
        rival: discord.Member,
        ritmo: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro de *La Pingüina*.", ephemeral=True)
            return
        if rival.bot or rival.id == interaction.user.id:
            await interaction.response.send_message("⚠️ Elige a otro miembro real del servidor.", ephemeral=True)
            return

        clock_str = ritmo.value if ritmo is not None else "300+0"
        limit_s, inc_s = (int(p) for p in clock_str.split("+", 1))
        clock_label = f"{limit_s // 60}+{inc_s}"

        players = [interaction.user, rival]
        random.shuffle(players)
        white_p, black_p = players[0], players[1]

        await interaction.response.defer()
        try:
            challenge = await self.lichess.create_open_challenge(
                clock_limit=limit_s,
                clock_increment=inc_s,
            )
            view = LichessDuelView(
                self,
                white_p,
                black_p,
                game_id=challenge["id"],
                url_white=challenge["urlWhite"],
                url_black=challenge["urlBlack"],
                clock_label=clock_label,
            )
            embed = discord.Embed(
                title=f"♟️ Duelo de Ajedrez — Lichess ({clock_label})",
                description=(
                    f"⚪ **Blancas:** {white_p.mention}\n"
                    f"⚫ **Negras:** {black_p.mention}\n\n"
                    "Entren cada uno a su botón. Chiyo-Chan revisará automáticamente el resultado "
                    "y lo guardará en `/ranking` (o pulsen **Verificar resultado** al terminar)."
                ),
                color=DUEL_COLOR,
            )
            embed.set_footer(text=_footer_time(f"Partida {challenge['id']}"))
            msg = await interaction.followup.send(
                content=f"{white_p.mention} vs {black_p.mention}",
                embed=embed,
                view=view,
            )
            view.message = msg
        except ExternalGameError as exc:
            # Fallback manual si no hay LICHESS_API_TOKEN configurado.
            view = LichessDuelView(self, white_p, black_p, clock_label=clock_label)
            embed = discord.Embed(
                title=f"♟️ Duelo de Ajedrez — Lichess ({clock_label})",
                description=(
                    f"⚪ **Blancas:** {white_p.mention}\n"
                    f"⚫ **Negras:** {black_p.mention}\n\n"
                    f"ℹ️ {exc}\n"
                    "Al terminar, pulsen **Verificar otro link** y peguen el link de la partida."
                ),
                color=DUEL_COLOR,
            )
            embed.set_footer(text=_footer_time("Verificación manual"))
            msg = await interaction.followup.send(
                content=f"{white_p.mention} vs {black_p.mention}",
                embed=embed,
                view=view,
            )
            view.message = msg

    @duelo_group.command(
        name="pokemon",
        description="Abre un duelo de Pokémon Showdown con verificación por replay.",
    )
    @app_commands.describe(
        rival="Usuario al que quieres retar.",
        formato="Formato sugerido de la batalla.",
    )
    @app_commands.choices(
        formato=[
            app_commands.Choice(name="Gen 9 Random Battle", value="gen9randombattle"),
            app_commands.Choice(name="Gen 9 OU", value="gen9ou"),
            app_commands.Choice(name="Gen 9 Doubles Random", value="gen9doublesrandombattle"),
            app_commands.Choice(name="Gen 9 VGC", value="gen9vgc2025regg"),
            app_commands.Choice(name="Libre", value="libre"),
        ]
    )
    async def duelo_pokemon(
        self,
        interaction: discord.Interaction,
        rival: discord.Member,
        formato: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro de *La Pingüina*.", ephemeral=True)
            return
        if rival.bot or rival.id == interaction.user.id:
            await interaction.response.send_message("⚠️ Elige a otro miembro real del servidor.", ephemeral=True)
            return

        fmt_id = formato.value if formato is not None else "gen9randombattle"
        fmt_label = formato.name if formato is not None else "Gen 9 Random Battle"
        p1_links = await self.bot.db.get_game_external_links(interaction.guild.id, interaction.user.id)  # type: ignore[attr-defined]
        p2_links = await self.bot.db.get_game_external_links(interaction.guild.id, rival.id)  # type: ignore[attr-defined]
        p1_sd = p1_links.get("showdown", "").strip()
        p2_sd = p2_links.get("showdown", "").strip()

        view = ShowdownDuelView(
            self,
            interaction.user,
            rival,
            fmt_label,
            p1_default=p1_sd,
            p2_default=p2_sd,
        )
        embed = discord.Embed(
            title=f"⚡ Duelo de Pokémon Showdown — {fmt_label}",
            description=(
                f"{interaction.user.mention} vs {rival.mention}\n\n"
                "1. Entren a **Pokémon Showdown** y échense la batalla.\n"
                "2. Al terminar, denle clic a **Upload and share replay**.\n"
                "3. Pulsen **Subir replay y verificar** aquí para registrar el resultado en `/ranking`."
            ),
            color=DUEL_COLOR,
        )

        challenge_lines: list[str] = []
        fmt_suffix = "" if fmt_id == "libre" else f", {fmt_id}"
        if p2_sd:
            challenge_lines.append(
                f"• Para **{interaction.user.display_name}**: `/challenge {p2_sd}{fmt_suffix}`"
            )
        if p1_sd:
            challenge_lines.append(
                f"• Para **{rival.display_name}**: `/challenge {p1_sd}{fmt_suffix}`"
            )
        if challenge_lines:
            embed.add_field(
                name="📋 Comando rápido para retar en Showdown",
                value="\n".join(challenge_lines),
                inline=False,
            )
        else:
            embed.add_field(
                name="💡 Cómo retarse rápido",
                value=(
                    "Usen **Find a user** en la portada de Showdown "
                    "(o vinculen sus cuentas con `/ranking vincular showdown <usuario>` para mostrar aquí el `/challenge` listo)."
                ),
                inline=False,
            )

        embed.set_footer(text=_footer_time("Tip: usa /ranking vincular showdown <usuario>"))
        await interaction.response.send_message(
            content=f"{rival.mention}",
            embed=embed,
            view=view,
        )
        view.message = await interaction.original_response()

    @duelo_group.command(
        name="tetrio",
        description="Valida un replay .ttrm de TETR.IO y guarda ganador + APM/PPS/VS.",
    )
    @app_commands.describe(
        rival="Usuario contra el que jugaste.",
        archivo="Archivo de replay .ttrm exportado desde TETR.IO.",
        tu_usuario_tetrio="Tu usuario exacto en TETR.IO (opcional si ya lo vinculaste).",
        rival_usuario_tetrio="Usuario exacto del rival en TETR.IO (opcional si ya lo vinculó).",
    )
    async def duelo_tetrio(
        self,
        interaction: discord.Interaction,
        rival: discord.Member,
        archivo: discord.Attachment,
        tu_usuario_tetrio: str | None = None,
        rival_usuario_tetrio: str | None = None,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro de *La Pingüina*.", ephemeral=True)
            return
        if rival.bot or rival.id == interaction.user.id:
            await interaction.response.send_message("⚠️ Elige a otro miembro real del servidor.", ephemeral=True)
            return
        if not archivo.filename.lower().endswith(".ttrm"):
            await interaction.response.send_message(
                "⚠️ El archivo debe ser un replay **`.ttrm`** exportado desde TETR.IO.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        try:
            raw_bytes = await archivo.read()
            parsed = parse_ttrm_replay(raw_bytes)
        except ExternalGameError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return
        except Exception as exc:
            await interaction.followup.send(f"⚠️ No se pudo leer el archivo adjunto: {exc}")
            return

        p1 = interaction.user
        p2 = rival
        p1_links = await self.bot.db.get_game_external_links(interaction.guild.id, p1.id)  # type: ignore[attr-defined]
        p2_links = await self.bot.db.get_game_external_links(interaction.guild.id, p2.id)  # type: ignore[attr-defined]

        p1_name_hint = (tu_usuario_tetrio or p1_links.get("tetrio") or "").strip().lower()
        p2_name_hint = (rival_usuario_tetrio or p2_links.get("tetrio") or "").strip().lower()

        by_user = {str(pl["username"]).lower(): pl for pl in parsed["players"]}
        if p1_name_hint and p2_name_hint and p1_name_hint in by_user and p2_name_hint in by_user and p1_name_hint != p2_name_hint:
            embed, ok_msg = await self._save_tetrio_result(
                p1,
                p2,
                by_user[p1_name_hint],
                by_user[p2_name_hint],
                parsed,
            )
            await interaction.followup.send(content=ok_msg, embed=embed)
            return

        # Si solo uno coincide y hay exactamente 2 jugadores, inferir el otro.
        top2 = parsed["players"][:2]
        if len(top2) == 2:
            a_low = top2[0]["username"].lower()
            b_low = top2[1]["username"].lower()
            if p1_name_hint == a_low or p2_name_hint == b_low:
                embed, ok_msg = await self._save_tetrio_result(p1, p2, top2[0], top2[1], parsed)
                await interaction.followup.send(content=ok_msg, embed=embed)
                return
            if p1_name_hint == b_low or p2_name_hint == a_low:
                embed, ok_msg = await self._save_tetrio_result(p1, p2, top2[1], top2[0], parsed)
                await interaction.followup.send(content=ok_msg, embed=embed)
                return

        view = TetrioConfirmView(self, p1, p2, parsed)
        embed = discord.Embed(
            title="🧱 Confirmar jugadores del replay TETR.IO",
            description=(
                f"Encontré estos jugadores en `{archivo.filename}` (**{parsed['score_str']}**):\n"
                f"• `{top2[0]['username']}` — {top2[0]['wins']} ronda(s), APM {top2[0]['apm']:.1f}, PPS {top2[0]['pps']:.2f}, VS {top2[0]['vs']:.1f}\n"
                f"• `{top2[1]['username']}` — {top2[1]['wins']} ronda(s), APM {top2[1]['apm']:.1f}, PPS {top2[1]['pps']:.2f}, VS {top2[1]['vs']:.1f}\n\n"
                "Elige quién corresponde a cada jugador de Discord:"
            ),
            color=DUEL_COLOR,
        )
        embed.set_footer(text=_footer_time("Tip: usa /ranking vincular tetrio <usuario>"))
        msg = await interaction.followup.send(embed=embed, view=view)
        view.message = msg


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GamesCog(bot))
