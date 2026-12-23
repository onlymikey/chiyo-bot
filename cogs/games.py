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
}
GAME_EMOJIS: dict[str, str] = {
    "ppt": "✊",
    "gato": "⭕",
    "conecta4": "🔴",
}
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
        elif result == 1:
            title = f"🏆 ¡Gana {self.p1.display_name}!"
            color = WIN_COLOR
            desc = f"{self.p1.mention} derrotó a {self.p2.mention}."
        else:
            title = f"🏆 ¡Gana {self.p2.display_name}!"
            color = WIN_COLOR
            desc = f"{self.p2.mention} derrotó a {self.p1.mention}."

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
# Cog principal del Módulo 5
# ======================================================================


class GamesCog(commands.Cog):
    """Módulo 5: Ruleta colaborativa y duelos 1v1 (PPT, Gato y Conecta 4)."""

    HELP_METADATA: dict[str, Any] = {
        "key": "duelos",
        "title": "Ruleta y Duelos",
        "emoji": "🎲",
        "description": "Ruleta colaborativa y duelos 1v1 con botones interactivos (PPT, Gato, Conecta 4).",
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
        ],
    }

    duelo_group = app_commands.Group(
        name="duelo",
        description="Reta a otro miembro de La Pingüina a un duelo 1v1.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._active_timed_views: set[_TimedDuelView] = set()

    def register_timed_view(self, view: _TimedDuelView) -> None:
        self._active_timed_views.add(view)

    def unregister_timed_view(self, view: _TimedDuelView) -> None:
        self._active_timed_views.discard(view)

    async def cog_unload(self) -> None:
        for view in list(self._active_timed_views):
            view.cancel_turn_timer()
            view.stop()
        self._active_timed_views.clear()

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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(GamesCog(bot))
