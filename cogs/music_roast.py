from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands, tasks
from openai import RateLimitError

from config import settings
from utils.listenbrainz import (
    CATEGORY_BY_KEY,
    CLASSIC_AWARD_CATEGORIES,
    DB_TYPE_LABELS,
    PERIOD_LABELS,
    PERIOD_TO_DB_TYPE,
    ROAST_CATEGORIES,
    ListenBrainzClient,
    ListenBrainzError,
    build_annual_palmares,
    build_compact_user_payload,
    chunk_list,
    compute_period_key,
    extract_json_payload,
    normalize_awards,
    normalize_roasts_map,
    profile_url_for,
    summarize_historical_patterns,
)

logger = logging.getLogger(__name__)

# Hardcodeado: únicamente el dueño puede disparar /roast ahora para proteger la API key del LLM.
ROAST_OWNER_ID: int = 356635618090024964
ROAST_ROLE_NAME: str = "Roasted"

SINGLE_CALL_MAX_USERS: int = 10
ROAST_BATCH_SIZE: int = 8
BATCH_DELAY_SECONDS: float = 4.5
ROASTS_PER_EMBED: int = 5
VOTING_TIMEOUT_SECONDS: float = 86400.0  # 24 horas

ROAST_COLOR = discord.Color.from_rgb(231, 76, 60)
STATS_COLOR = discord.Color.from_rgb(52, 152, 219)
AWARDS_COLOR = discord.Color.from_rgb(241, 196, 15)

ROAST_SYSTEM_PROMPT = """Eres Chiyo-Chan, la bot de Discord del servidor "La Pingüina". Tu trabajo en este módulo es hacer roasts musicales semanales, mensuales y anuales de los usuarios del server.
Reglas de tono:
- Todos aquí son amigos con humor pesado. Suelta la cuerda por completo: sé ácida, burlona, directa y sin filtros.
- NO te pongas moralista, NO pidas disculpas, NO suavices las críticas ni des sermones tipo "pero todos los gustos son válidos".
- Usa español mexicano casual y natural (carrilla real de compas, sin sonar forzada ni robótica).
- Juzga directamente a los artistas, canciones y números de reproducciones que te pasen. Cada roast debe ser corto (2–4 oraciones), punzante y gracioso.
- Si alguien tiene un gusto raro, pretencioso, naco, dolido o de espantaviejas, dilo tal cual sin miedo.
- Si hay notas de historial (obsesiones repetidas o premios previos), úsalas para rematar el roast.
- Responde SIEMPRE únicamente con JSON válido siguiendo el esquema exacto que se te pide."""


def _is_admin_or_owner(member: discord.Member) -> bool:
    return (
        member.id == ROAST_OWNER_ID
        or member.guild_permissions.administrator
        or member.guild_permissions.manage_guild
    )


def _parse_month_year(period: str, period_key: str) -> tuple[int, int]:
    now = settings.now()
    if period == "mensual" and "-" in period_key:
        parts = period_key.split("-", 1)
        try:
            return int(parts[1]), int(parts[0])
        except ValueError:
            pass
    if period == "anual":
        try:
            return 12, int(period_key)
        except ValueError:
            pass
    return now.month, now.year


def _format_top_list(items: list[dict[str, Any]], *, include_artist: bool = False) -> str:
    if not items:
        return "Sin datos en este periodo."
    lines: list[str] = []
    for idx, item in enumerate(items, start=1):
        plays = int(item.get("playcount", 0))
        name = str(item.get("name", "?"))
        if include_artist:
            artist = str(item.get("artist", "?"))
            lines.append(f"`{idx}.` **{artist}** — {name} (*{plays}*)")
        else:
            lines.append(f"`{idx}.` **{name}** (*{plays}*)")
    return "\n".join(lines)[:1000]


def _format_awards_lines(awards: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for a in awards:
        icon = "✨" if a.get("is_custom") else "🏆"
        lines.append(
            f"{icon} **{a['category_name']}** — <@{a['user_id']}> "
            f"(**{a['display_name']}**): *{a['reason']}*"
        )
    return lines


def _format_palmares_lines(palmares: list[dict[str, Any]], *, max_users: int = 12) -> str:
    lines: list[str] = []
    for idx, item in enumerate(palmares[:max_users], start=1):
        cats_parts = [
            f"{cat} (x{cnt})" if cnt > 1 else cat
            for cat, cnt in item["categories"][:5]
        ]
        extra = len(item["categories"]) - 5
        cats_str = ", ".join(cats_parts)
        if extra > 0:
            cats_str += f" (+{extra} más)"
        medal = "🥇" if idx == 1 else "🥈" if idx == 2 else "🥉" if idx == 3 else f"`{idx}.`"
        lines.append(
            f"{medal} <@{item['user_id']}> (**{item['display_name']}**) — "
            f"**{item['total']}** premio(s)\n   {cats_str}"
        )
    return "\n".join(lines)[:4000]


def _embed_char_count(embed: discord.Embed) -> int:
    total = len(embed.title or "") + len(embed.description or "")
    if embed.footer and embed.footer.text:
        total += len(embed.footer.text)
    for field in embed.fields:
        total += len(field.name or "") + len(field.value or "")
    return total


def _normalize_nominations(
    raw_nominations: Any,
    user_by_id: dict[str, dict[str, Any]],
    *,
    allowed_keys: set[str],
) -> list[dict[str, Any]]:
    if not isinstance(raw_nominations, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen_cats: set[str] = set()
    for item in raw_nominations:
        if not isinstance(item, dict):
            continue
        cat_key = str(item.get("category") or "").strip()
        if cat_key not in allowed_keys or cat_key in seen_cats or cat_key not in CATEGORY_BY_KEY:
            continue
        raw_nominees = item.get("nominees")
        if not isinstance(raw_nominees, list):
            continue
        nominees: list[dict[str, str]] = []
        seen_uids: set[str] = set()
        for nom in raw_nominees:
            if not isinstance(nom, dict):
                continue
            uid = str(nom.get("user_id") or "").strip()
            if uid not in user_by_id or uid in seen_uids:
                continue
            seen_uids.add(uid)
            nominees.append(
                {
                    "user_id": uid,
                    "display_name": str(user_by_id[uid]["display_name"]),
                    "reason": str(nom.get("reason") or "Se lo ganó a pulso.")[:180],
                }
            )
            if len(nominees) >= 3:
                break
        if len(nominees) >= 2:
            seen_cats.add(cat_key)
            cleaned.append(
                {
                    "category": cat_key,
                    "nominees": nominees,
                }
            )
    return cleaned


class RoastCategorySelect(discord.ui.Select):
    def __init__(self, view_owner: RoastVotingView) -> None:
        self.view_owner = view_owner
        options: list[discord.SelectOption] = []
        for idx, nom_entry in enumerate(view_owner.nominations):
            meta = CATEGORY_BY_KEY[nom_entry["category"]]
            options.append(
                discord.SelectOption(
                    label=meta["label"][:100],
                    value=str(idx),
                    emoji=meta["emoji"],
                    description=meta["description"][:100],
                    default=(idx == view_owner.current_index),
                )
            )
        super().__init__(
            placeholder="Elige una categoría para votar...",
            min_values=1,
            max_values=1,
            options=options,
            row=0,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        self.view_owner.current_index = int(self.values[0])
        self.view_owner.rebuild_components()
        await interaction.response.edit_message(
            embed=self.view_owner.build_embed(),
            view=self.view_owner,
        )


class RoastVoteButton(discord.ui.Button):
    def __init__(
        self,
        view_owner: RoastVotingView,
        category_key: str,
        nominee: dict[str, str],
        vote_count: int,
        *,
        row: int,
    ) -> None:
        self.view_owner = view_owner
        self.category_key = category_key
        self.nominee_uid = nominee["user_id"]
        label = f"{nominee['display_name'][:60]} ({vote_count})"
        super().__init__(
            label=label,
            style=discord.ButtonStyle.primary,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if self.view_owner.closed:
            await interaction.response.send_message(
                "ℹ️ Esta votación ya está cerrada.",
                ephemeral=True,
            )
            return

        cat_votes = self.view_owner.votes.setdefault(self.category_key, {})
        previous = cat_votes.get(interaction.user.id)
        cat_votes[interaction.user.id] = self.nominee_uid

        await self.view_owner.persist_category_leader(self.category_key)
        self.view_owner.rebuild_components()
        await interaction.response.edit_message(
            embed=self.view_owner.build_embed(),
            view=self.view_owner,
        )

        target_name = self.view_owner.display_name_for(self.category_key, self.nominee_uid)
        if previous == self.nominee_uid:
            msg = f"🗳️ Tu voto sigue registrado para **{target_name}**."
        elif previous is not None:
            msg = f"🔄 Cambiaste tu voto a **{target_name}**."
        else:
            msg = f"✅ Voto registrado para **{target_name}**."
        await interaction.followup.send(msg, ephemeral=True)


class RoastCloseButton(discord.ui.Button):
    def __init__(self, view_owner: RoastVotingView) -> None:
        self.view_owner = view_owner
        super().__init__(
            label="Cerrar votación",
            emoji="🏁",
            style=discord.ButtonStyle.danger,
            row=3,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not _is_admin_or_owner(interaction.user):
            await interaction.response.send_message(
                "⚠️ Solo **Mikey** o un **Administrador** pueden cerrar la votación.",
                ephemeral=True,
            )
            return
        if self.view_owner.closed:
            await interaction.response.send_message("ℹ️ La votación ya fue cerrada.", ephemeral=True)
            return

        self.view_owner.closed = True
        self.view_owner.stop()
        await self.view_owner.persist_all_leaders()
        self.view_owner.rebuild_components()
        await interaction.response.edit_message(
            embed=self.view_owner.build_embed(),
            view=self.view_owner,
        )
        summary = self.view_owner.build_winners_embed()
        if summary is not None and interaction.channel is not None and hasattr(interaction.channel, "send"):
            await interaction.channel.send(embed=summary)


class RoastVotingView(discord.ui.View):
    """Vista interactiva con selector de categorías y votación por botones para roasts mensuales/anuales."""

    def __init__(
        self,
        bot: commands.Bot,
        guild_id: int,
        period: str,
        period_key: str,
        nominations: list[dict[str, Any]],
    ) -> None:
        super().__init__(timeout=VOTING_TIMEOUT_SECONDS)
        self.bot = bot
        self.guild_id = guild_id
        self.period = period
        self.period_key = period_key
        self.nominations = nominations
        self.current_index: int = 0
        self.votes: dict[str, dict[int, str]] = {}  # category_key -> {voter_id: nominee_uid_str}
        self.closed: bool = False
        self.message: discord.Message | None = None
        self.month, self.year = _parse_month_year(period, period_key)
        self.rebuild_components()

    def display_name_for(self, category_key: str, nominee_uid: str) -> str:
        for entry in self.nominations:
            if entry["category"] == category_key:
                for nom in entry["nominees"]:
                    if nom["user_id"] == nominee_uid:
                        return nom["display_name"]
        return nominee_uid

    def _category_counts(self, category_key: str) -> dict[str, int]:
        cat_votes = self.votes.get(category_key, {})
        counts: dict[str, int] = {}
        for nominee_uid in cat_votes.values():
            counts[nominee_uid] = counts.get(nominee_uid, 0) + 1
        return counts

    def _leader_for(self, entry: dict[str, Any]) -> tuple[dict[str, str] | None, int]:
        counts = self._category_counts(entry["category"])
        if not counts:
            return None, 0
        best_nom: dict[str, str] | None = None
        best_votes = -1
        for nom in entry["nominees"]:
            c = counts.get(nom["user_id"], 0)
            if c > best_votes:
                best_votes = c
                best_nom = nom
        return best_nom, max(0, best_votes)

    async def persist_category_leader(self, category_key: str) -> None:
        entry = next((n for n in self.nominations if n["category"] == category_key), None)
        if entry is None:
            return
        leader, vote_count = self._leader_for(entry)
        if leader is None or vote_count <= 0:
            return
        await self.bot.db.upsert_roast_result(  # type: ignore[attr-defined]
            self.guild_id,
            int(leader["user_id"]),
            leader["display_name"],
            category_key,
            self.period,
            self.period_key,
            self.month,
            self.year,
            vote_count,
            settings.now().isoformat(),
        )

    async def persist_all_leaders(self) -> None:
        for entry in self.nominations:
            await self.persist_category_leader(entry["category"])

    def rebuild_components(self) -> None:
        self.clear_items()
        select = RoastCategorySelect(self)
        select.disabled = self.closed
        self.add_item(select)

        active_entry = self.nominations[self.current_index]
        cat_key = active_entry["category"]
        counts = self._category_counts(cat_key)
        for idx, nom in enumerate(active_entry["nominees"][:3]):
            btn = RoastVoteButton(
                self,
                cat_key,
                nom,
                counts.get(nom["user_id"], 0),
                row=1,
            )
            btn.disabled = self.closed
            self.add_item(btn)

        close_btn = RoastCloseButton(self)
        close_btn.disabled = self.closed
        self.add_item(close_btn)

    def build_embed(self) -> discord.Embed:
        entry = self.nominations[self.current_index]
        cat_key = entry["category"]
        meta = CATEGORY_BY_KEY[cat_key]
        counts = self._category_counts(cat_key)
        total_votes = sum(counts.values())

        lines: list[str] = []
        for nom in entry["nominees"]:
            c = counts.get(nom["user_id"], 0)
            lines.append(
                f"• <@{nom['user_id']}> (**{nom['display_name']}**) — **{c}** voto(s)\n"
                f"  *{nom['reason']}*"
            )

        status = "🏁 **Votación cerrada**" if self.closed else "🗳️ **Votación abierta** (1 voto por categoría; puedes cambiarlo)"
        embed = discord.Embed(
            title=f"{meta['emoji']} Premio: {meta['label']}",
            description=f"{meta['description']}\n\n{status}\n\n" + "\n\n".join(lines),
            color=AWARDS_COLOR,
        )
        embed.set_footer(
            text=(
                f"Categoría {self.current_index + 1}/{len(self.nominations)} • "
                f"{total_votes} voto(s) en esta categoría • {PERIOD_LABELS.get(self.period, self.period)} ({self.period_key})"
            )
        )
        return embed

    def build_winners_embed(self) -> discord.Embed | None:
        lines: list[str] = []
        for entry in self.nominations:
            meta = CATEGORY_BY_KEY[entry["category"]]
            leader, vote_count = self._leader_for(entry)
            if leader is not None and vote_count > 0:
                lines.append(
                    f"{meta['emoji']} **{meta['label']}:** <@{leader['user_id']}> "
                    f"(**{leader['display_name']}**) — {vote_count} voto(s)"
                )
        if not lines:
            return None
        embed = discord.Embed(
            title=f"🏆 Ganadores del Roast {self.period.capitalize()} ({self.period_key})",
            description="\n".join(lines)[:4000],
            color=AWARDS_COLOR,
        )
        embed.set_footer(text=f"Guardados en la base de datos • {settings.timezone_name}")
        return embed

    async def on_timeout(self) -> None:
        self.closed = True
        try:
            await self.persist_all_leaders()
        except Exception as exc:
            logger.warning("Error guardando ganadores al expirar votación: %s", exc)
        self.rebuild_components()
        if self.message is not None:
            try:
                await self.message.edit(embed=self.build_embed(), view=self)
                summary = self.build_winners_embed()
                if summary is not None:
                    await self.message.channel.send(embed=summary)
            except discord.HTTPException:
                pass


class MusicRoastCog(commands.Cog):
    """Módulo 12: Stats musicales con ListenBrainz y Roast semanal/mensual/anual con LLM."""

    HELP_METADATA: dict[str, Any] = {
        "key": "roast",
        "title": "Roast Musical",
        "emoji": "🔥",
        "description": "Stats de ListenBrainz (gratis, sin API key) y roast semanal/mensual/anual con IA.",
        "commands": [
            {
                "name": "/roast registrar",
                "usage": "/roast registrar <usuario_listenbrainz>",
                "description": "Vincula tu cuenta pública de ListenBrainz y te asigna @Roasted.",
                "example": "/roast registrar usuario:mi_usuario_lb",
                "admin": False,
            },
            {
                "name": "/roast desvincular",
                "usage": "/roast desvincular",
                "description": "Elimina tu vínculo con ListenBrainz y te quita @Roasted.",
                "example": "/roast desvincular",
                "admin": False,
            },
            {
                "name": "/roast stats",
                "usage": "/roast stats [usuario] [periodo]",
                "description": "Consulta top artistas, canciones y álbumes (sin usar LLM).",
                "example": "/roast stats periodo:mensual",
                "admin": False,
            },
            {
                "name": "/roast usuarios",
                "usage": "/roast usuarios",
                "description": "Lista los usuarios vinculados a ListenBrainz en el servidor.",
                "example": "/roast usuarios",
                "admin": False,
            },
            {
                "name": "/roast premios",
                "usage": "/roast premios [usuario] [anio]",
                "description": "Vitrina personal de premios o palmarés del servidor del año actual.",
                "example": "/roast premios usuario:@Mikey",
                "admin": False,
            },
            {
                "name": "/roast canal",
                "usage": "/roast canal [canal] [desactivar]",
                "description": "Configura el canal donde se publican los roasts programados.",
                "example": "/roast canal canal:#roasts",
                "admin": True,
            },
            {
                "name": "/roast ahora",
                "usage": "/roast ahora <periodo> [canal]",
                "description": "[Solo Mikey] Ejecuta un roast instantáneo consumiendo la API del LLM.",
                "example": "/roast ahora periodo:semanal",
                "admin": True,
            },
        ],
    }

    roast_group = app_commands.Group(
        name="roast",
        description="Stats de ListenBrainz, registro (@Roasted), premios y roasts musicales.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.listenbrainz = ListenBrainzClient(concurrency=3)
        self._guild_locks: dict[int, asyncio.Lock] = {}

    def _get_guild_lock(self, guild_id: int) -> asyncio.Lock:
        lock = self._guild_locks.get(guild_id)
        if lock is None:
            lock = asyncio.Lock()
            self._guild_locks[guild_id] = lock
        return lock

    async def cog_load(self) -> None:
        if not self._roast_scheduler.is_running():
            self._roast_scheduler.start()

    async def cog_unload(self) -> None:
        if self._roast_scheduler.is_running():
            self._roast_scheduler.cancel()
        await self.listenbrainz.close()

    # ------------------------------------------------------------------
    # Helpers de rol @Roasted
    # ------------------------------------------------------------------

    async def _get_or_create_roast_role(
        self,
        guild: discord.Guild,
    ) -> tuple[discord.Role | None, str | None]:
        """Obtiene o crea el rol @Roasted para mencionar a los usuarios registrados en cada roast."""
        cfg = await self.bot.db.get_music_roast_config(guild.id)  # type: ignore[attr-defined]
        saved_role_id = cfg.get("roast_role_id")
        if saved_role_id is not None:
            existing = guild.get_role(int(saved_role_id))
            if existing is not None:
                return existing, None

        for role in guild.roles:
            if role.name.lower() == ROAST_ROLE_NAME.lower():
                await self.bot.db.update_music_roast_config(  # type: ignore[attr-defined]
                    guild.id,
                    updated_at=settings.now().isoformat(),
                    roast_role_id=role.id,
                )
                return role, None

        try:
            created = await guild.create_role(
                name=ROAST_ROLE_NAME,
                color=ROAST_COLOR,
                mentionable=True,
                reason="Rol automático para avisos del Roast Musical",
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("No se pudo crear el rol %s en guild %s: %s", ROAST_ROLE_NAME, guild.id, exc)
            return None, "No tengo permiso de **Gestionar roles** para crear/gestionar el rol Roasted."

        await self.bot.db.update_music_roast_config(  # type: ignore[attr-defined]
            guild.id,
            updated_at=settings.now().isoformat(),
            roast_role_id=created.id,
        )
        logger.info("Rol '%s' creado en guild %s (id=%s).", created.name, guild.id, created.id)
        return created, None

    async def _ensure_member_has_roast_role(
        self,
        guild: discord.Guild,
        member: discord.Member,
        role: discord.Role,
    ) -> tuple[bool, str | None]:
        if role in member.roles:
            return True, None
        try:
            await member.add_roles(role, reason="Registrado en Roast Musical")
            return True, None
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "No se pudo asignar el rol %s a %s en guild %s: %s",
                role.name,
                member.id,
                guild.id,
                exc,
            )
            return (
                False,
                "No pude asignar el rol @Roasted (verifica permiso **Gestionar roles** y jerarquía de roles).",
            )

    async def _remove_roast_role(self, guild: discord.Guild, member: discord.Member) -> None:
        cfg = await self.bot.db.get_music_roast_config(guild.id)  # type: ignore[attr-defined]
        role: discord.Role | None = None
        if cfg.get("roast_role_id") is not None:
            role = guild.get_role(int(cfg["roast_role_id"]))
        if role is None:
            role = next((r for r in guild.roles if r.name.lower() == ROAST_ROLE_NAME.lower()), None)
        if role is None or role not in member.roles:
            return
        try:
            await member.remove_roles(role, reason="Desvinculado de Roast Musical")
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning(
                "No se pudo quitar el rol %s a %s en guild %s: %s",
                role.name,
                member.id,
                guild.id,
                exc,
            )

    # ------------------------------------------------------------------
    # Comandos /roast de registro y stats (sin LLM)
    # ------------------------------------------------------------------

    @roast_group.command(
        name="registrar",
        description="Vincula tu cuenta pública de ListenBrainz y te asigna @Roasted.",
    )
    @app_commands.describe(usuario="Tu nombre de usuario exacto en ListenBrainz.")
    async def roast_register(self, interaction: discord.Interaction, usuario: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        try:
            profile = await self.listenbrainz.validate_user(usuario)
        except ListenBrainzError as exc:
            await interaction.followup.send(f"⚠️ {exc}", ephemeral=True)
            return

        await self.bot.db.set_music_roast_user(  # type: ignore[attr-defined]
            interaction.guild.id,
            interaction.user.id,
            interaction.user.display_name,
            profile["name"],
            settings.now().isoformat(),
        )

        role, role_err = await self._get_or_create_roast_role(interaction.guild)
        role_note = ""
        if role is not None:
            assigned, assign_err = await self._ensure_member_has_roast_role(
                interaction.guild,
                interaction.user,
                role,
            )
            if assigned:
                role_note = f"\n🏷️ Te asigné el rol {role.mention} para avisarte cuando haya roast."
            elif assign_err:
                role_note = f"\n⚠️ {assign_err}"
        elif role_err:
            role_note = f"\n⚠️ {role_err}"

        await interaction.followup.send(
            (
                f"🎵 ¡Listo! Vinculaste tu cuenta de ListenBrainz [**{profile['name']}**]({profile['url']}) "
                f"({profile['playcount']:,} listens totales).{role_note}"
            ),
            ephemeral=True,
        )

    @roast_group.command(
        name="desvincular",
        description="Elimina tu cuenta de ListenBrainz vinculada y te quita @Roasted.",
    )
    async def roast_unlink(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        deleted = await self.bot.db.delete_music_roast_user(  # type: ignore[attr-defined]
            interaction.guild.id,
            interaction.user.id,
        )
        if not deleted:
            await interaction.response.send_message(
                "ℹ️ No tenías ninguna cuenta de ListenBrainz vinculada.",
                ephemeral=True,
            )
            return
        if isinstance(interaction.user, discord.Member):
            await self._remove_roast_role(interaction.guild, interaction.user)
        await interaction.response.send_message(
            f"🗑️ Tu cuenta de ListenBrainz fue desvinculada (y te quité el rol **{ROAST_ROLE_NAME}** si lo tenías).",
            ephemeral=True,
        )

    @roast_group.command(
        name="stats",
        description="Muestra los tops musicales de ListenBrainz (sin gastar cuota de IA).",
    )
    @app_commands.describe(
        usuario="Miembro del servidor (opcional, por defecto tú).",
        periodo="Periodo de tiempo a consultar.",
    )
    @app_commands.choices(
        periodo=[
            app_commands.Choice(name="Semanal (7 días)", value="semanal"),
            app_commands.Choice(name="Mensual (30 días)", value="mensual"),
            app_commands.Choice(name="Anual (12 meses)", value="anual"),
            app_commands.Choice(name="Histórico total", value="global"),
        ]
    )
    async def roast_stats(
        self,
        interaction: discord.Interaction,
        usuario: discord.Member | None = None,
        periodo: app_commands.Choice[str] | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        target = usuario or interaction.user
        period_key_name = periodo.value if periodo is not None else "mensual"
        linked = await self.bot.db.get_music_roast_user(interaction.guild.id, target.id)  # type: ignore[attr-defined]
        if linked is None:
            who = "No has vinculado" if target.id == interaction.user.id else f"{target.display_name} no ha vinculado"
            await interaction.response.send_message(
                f"ℹ️ {who} una cuenta de ListenBrainz. Usa `/roast registrar <usuario>`.",
                ephemeral=True,
            )
            return

        music_user = str(linked["music_username"])
        await interaction.response.defer()
        try:
            stats, recent = await asyncio.gather(
                self.listenbrainz.fetch_user_period_stats(music_user, period_key_name),
                self.listenbrainz.fetch_now_playing(music_user),
            )
        except ListenBrainzError as exc:
            await interaction.followup.send(f"⚠️ {exc}")
            return

        embed = discord.Embed(
            title=f"🎧 Stats de {target.display_name} — {PERIOD_LABELS[period_key_name]}",
            description=(
                f"ListenBrainz: [**{music_user}**]({profile_url_for(music_user)}) "
                f"• ~**{stats['total_plays']:,}** listens en el top"
            ),
            color=STATS_COLOR,
        )
        if recent is not None:
            prefix = "▶️ Escuchando ahora:" if recent["now_playing"] else "⏮️ Última escuchada:"
            embed.add_field(
                name=prefix,
                value=f"**{recent['artist']}** — {recent['name']}",
                inline=False,
            )
        embed.add_field(
            name="Top Artistas",
            value=_format_top_list(stats["top_artists"][:6]),
            inline=True,
        )
        embed.add_field(
            name="Top Canciones",
            value=_format_top_list(stats["top_tracks"][:6], include_artist=True),
            inline=True,
        )
        if stats["top_albums"]:
            embed.add_field(
                name="Top Álbumes",
                value=_format_top_list(stats["top_albums"][:4], include_artist=True),
                inline=False,
            )
        footer_text = f"Datos de ListenBrainz • {settings.timezone_name}"
        if stats.get("from_recent_fallback"):
            footer_text += " • calculado desde escuchas recientes"
        embed.set_footer(text=footer_text)
        await interaction.followup.send(embed=embed)

    @roast_group.command(
        name="usuarios",
        description="Lista los miembros registrados con ListenBrainz en La Pingüina.",
    )
    async def roast_users(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        rows = await self.bot.db.list_music_roast_users(interaction.guild.id)  # type: ignore[attr-defined]
        if not rows:
            await interaction.response.send_message(
                "ℹ️ Aún no hay usuarios registrados. Usa `/roast registrar <usuario_listenbrainz>`.",
                ephemeral=True,
            )
            return

        lines = [
            f"• <@{r['user_id']}> (**{r['display_name']}**) → `{r['music_username']}`"
            for r in rows[:40]
        ]
        embed = discord.Embed(
            title=f"🎶 Cuentas ListenBrainz en {interaction.guild.name}",
            description="\n".join(lines)[:4000],
            color=STATS_COLOR,
        )
        embed.set_footer(text=f"Total registrados: {len(rows)}")
        await interaction.response.send_message(embed=embed)

    # ------------------------------------------------------------------
    # Comandos /roast
    # ------------------------------------------------------------------

    @roast_group.command(
        name="ahora",
        description="[Solo Mikey] Ejecuta un roast instantáneo con IA y ListenBrainz.",
    )
    @app_commands.describe(
        periodo="Periodo a roastear.",
        canal="Canal donde publicar el roast (opcional).",
    )
    @app_commands.choices(
        periodo=[
            app_commands.Choice(name="Semanal (7 días)", value="semanal"),
            app_commands.Choice(name="Mensual (30 días)", value="mensual"),
            app_commands.Choice(name="Anual (12 meses)", value="anual"),
        ]
    )
    async def roast_now(
        self,
        interaction: discord.Interaction,
        periodo: app_commands.Choice[str],
        canal: discord.TextChannel | None = None,
    ) -> None:
        # Bloqueo estricto hardcodeado antes de tocar Last.fm o el LLM.
        if interaction.user.id != ROAST_OWNER_ID:
            await interaction.response.send_message(
                "🔒 Solo **Mikey** puede disparar el roast instantáneo para proteger la API key.",
                ephemeral=True,
            )
            return
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        cfg = await self.bot.db.get_music_roast_config(interaction.guild.id)  # type: ignore[attr-defined]
        target_channel = canal
        if target_channel is None and cfg["channel_id"] is not None:
            maybe_ch = interaction.guild.get_channel(int(cfg["channel_id"]))
            if isinstance(maybe_ch, discord.TextChannel):
                target_channel = maybe_ch
        if target_channel is None and isinstance(interaction.channel, discord.TextChannel):
            target_channel = interaction.channel
        if target_channel is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        lock = self._get_guild_lock(interaction.guild.id)
        if lock.locked():
            await interaction.response.send_message(
                "⏳ Ya hay un roast en curso en este servidor. Espera a que termine.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        now = settings.now()
        period_key = compute_period_key(periodo.value, now, for_scheduled=False)
        ok, message = await self._run_roast_for_guild(
            interaction.guild,
            target_channel,
            periodo.value,
            period_key=period_key,
            trigger_label="manual",
        )
        prefix = "✅" if ok else "⚠️"
        await interaction.followup.send(f"{prefix} {message}", ephemeral=True)

    @roast_group.command(
        name="canal",
        description="Configura o desactiva el canal para los roasts automáticos (Admin).",
    )
    @app_commands.describe(
        canal="Canal donde se publicarán los roasts automáticos.",
        desactivar="Pon True para desactivar los roasts programados.",
    )
    async def roast_channel(
        self,
        interaction: discord.Interaction,
        canal: discord.TextChannel | None = None,
        desactivar: bool = False,
    ) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        if not _is_admin_or_owner(interaction.user):
            await interaction.response.send_message(
                "⚠️ Solo **Mikey** o un **Administrador** pueden configurar este canal.",
                ephemeral=True,
            )
            return

        if desactivar:
            await self.bot.db.update_music_roast_config(  # type: ignore[attr-defined]
                interaction.guild.id,
                updated_at=settings.now().isoformat(),
                channel_id=None,
            )
            await interaction.response.send_message("🔕 Roasts automáticos desactivados.")
            return

        target = canal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if target is None:
            await interaction.response.send_message("⚠️ Indica un canal de texto válido.", ephemeral=True)
            return

        await self.bot.db.update_music_roast_config(  # type: ignore[attr-defined]
            interaction.guild.id,
            updated_at=settings.now().isoformat(),
            channel_id=target.id,
        )
        await interaction.response.send_message(
            (
                f"🔥 Roasts automáticos configurados en {target.mention}.\n"
                f"• **Semanal:** domingos a las `21:00 {settings.timezone_name}`\n"
                f"• **Mensual:** día 1 de cada mes a las `20:00 {settings.timezone_name}`\n"
                f"• **Anual:** 31 de diciembre a las `20:00 {settings.timezone_name}`"
            )
        )

    @roast_group.command(
        name="premios",
        description="Consulta tu vitrina de premios o el palmarés del servidor.",
    )
    @app_commands.describe(
        usuario="Miembro cuya vitrina quieres ver (opcional; vacío = palmarés del server).",
        anio="Año a consultar (opcional, por defecto el año actual).",
    )
    async def roast_awards(
        self,
        interaction: discord.Interaction,
        usuario: discord.Member | None = None,
        anio: int | None = None,
    ) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return

        target_year = anio or settings.now().year

        if usuario is not None:
            awards_rows = await self.bot.db.list_roast_awards(  # type: ignore[attr-defined]
                interaction.guild.id,
                user_id=usuario.id,
                year=target_year,
            )
            if not awards_rows:
                await interaction.response.send_message(
                    f"ℹ️ {usuario.display_name} todavía no tiene premios guardados en **{target_year}**.",
                    ephemeral=True,
                )
                return

            counts_by_type = {"weekly": 0, "monthly": 0, "yearly": 0}
            for row in awards_rows:
                pt = str(row.get("period_type") or "")
                if pt in counts_by_type:
                    counts_by_type[pt] += 1

            lines = [
                f"🏆 **{row['category_name']}** (`{row['period_key']}` • {DB_TYPE_LABELS.get(str(row['period_type']), row['period_type'])})\n"
                f"   *{row['reason']}*"
                for row in awards_rows[:15]
            ]
            if len(awards_rows) > 15:
                lines.append(f"*… y {len(awards_rows) - 15} premio(s) más.*")

            embed = discord.Embed(
                title=f"🏆 Vitrina de Premios — {usuario.display_name} ({target_year})",
                description="\n".join(lines)[:4000],
                color=AWARDS_COLOR,
            )
            embed.set_footer(
                text=(
                    f"Total: {len(awards_rows)} • Sem: {counts_by_type['weekly']} • "
                    f"Mes: {counts_by_type['monthly']} • Anual: {counts_by_type['yearly']}"
                )
            )
            await interaction.response.send_message(embed=embed)
            return

        awards_rows = await self.bot.db.list_roast_awards(  # type: ignore[attr-defined]
            interaction.guild.id,
            year=target_year,
        )
        vote_rows = await self.bot.db.list_roast_results(  # type: ignore[attr-defined]
            interaction.guild.id,
            year=target_year,
        )
        if not awards_rows and not vote_rows:
            await interaction.response.send_message(
                f"ℹ️ Todavía no hay premios registrados para el año **{target_year}**.",
                ephemeral=True,
            )
            return

        embed = discord.Embed(
            title=f"🏆 Palmarés y Premios — {target_year}",
            color=AWARDS_COLOR,
        )
        if awards_rows:
            palmares = build_annual_palmares(awards_rows)
            embed.description = _format_palmares_lines(palmares, max_users=10)
            latest_lines = [
                f"• **{r['category_name']}** — <@{r['user_id']}> (`{r['period_key']}`)"
                for r in awards_rows[:8]
            ]
            embed.add_field(
                name="🆕 Premios más recientes",
                value="\n".join(latest_lines)[:1024],
                inline=False,
            )

        if vote_rows:
            vote_lines: list[str] = []
            for r in vote_rows[:10]:
                meta = CATEGORY_BY_KEY.get(str(r["category"]), {"emoji": "🏅", "label": str(r["category"])})
                vote_lines.append(
                    f"{meta['emoji']} **{meta['label']}:** <@{r['user_id']}> "
                    f"— `{r['period_key']}` ({r['votes']} votos)"
                )
            embed.add_field(
                name="🗳️ Ganadores por votación",
                value="\n".join(vote_lines)[:1024],
                inline=False,
            )

        embed.set_footer(
            text=f"Premios guardados: {len(awards_rows)} • Votaciones: {len(vote_rows)} • {settings.timezone_name}"
        )
        await interaction.response.send_message(embed=embed)

    # ------------------------------------------------------------------
    # Pipeline de generación de roast (batching + snapshots + votación)
    # ------------------------------------------------------------------

    async def _call_llm_json(self, prompt: str, *, max_tokens: int = 2200) -> dict[str, Any]:
        raw = await self.bot.llm.complete(  # type: ignore[attr-defined]
            prompt,
            system_prompt=ROAST_SYSTEM_PROMPT,
            temperature=0.9,
            max_tokens=max_tokens,
            response_format={"type": "json_object"},
        )
        return extract_json_payload(raw)

    async def _generate_roast_data(
        self,
        period: str,
        period_key: str,
        active_users: list[dict[str, Any]],
        history_notes: dict[int, list[str]],
    ) -> tuple[str, dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
        """Genera intro, roasts, premios (clásicos + inventados) y nominaciones."""
        user_by_id = {str(u["user_id"]): u for u in active_users}
        include_voting = period in ("mensual", "anual") and len(active_users) >= 2
        allowed_keys = {c["key"] for c in ROAST_CATEGORIES}

        categories_spec = [
            {"category": c["key"], "label": c["label"], "desc": c["description"]}
            for c in ROAST_CATEGORIES
        ]
        classic_list_str = json.dumps(list(CLASSIC_AWARD_CATEGORIES), ensure_ascii=False)

        if period == "anual":
            award_instructions = (
                "En `awards`, otorga trofeos anuales especiales (incluye categorías clásicas que apliquen "
                "Y 2 categorías nuevas/inventadas basadas en lo que escucharon y sus premios acumulados del año). "
                "Cada premio lleva `category_name`, `user_id` exacto, `reason` (1 línea graciosa) e `is_custom` (`true` si es inventada)."
            )
            max_awards = 4 if len(active_users) == 1 else 8
        elif len(active_users) == 1:
            award_instructions = (
                "En `awards`, otorga entre 2 y 3 premios para este usuario: 1–2 de `categorias_clasicas` que encajen "
                "Y exactamente 1 categoría NUEVA inventada y graciosa según su música (ej. `Premio \"Saludos a su terapeuta\"`). "
                "Marca las inventadas con `\"is_custom\": true` y usa el `user_id` exacto."
            )
            max_awards = 3
        else:
            award_instructions = (
                "En `awards`, otorga entre 4 y 7 premios repartidos entre los usuarios: usa categorías de `categorias_clasicas` que encajen "
                "Y agrega 1 o 2 categorías NUEVAS inventadas y graciosas según lo que escucharon este periodo "
                "(ej. `Premio \"Saludos a su terapeuta\"`). Marca las inventadas con `\"is_custom\": true` y usa `user_id` exactos."
            )
            max_awards = 7

        roasts: dict[str, str] = {}
        awards: list[dict[str, Any]] = []
        intro = ""
        nominations: list[dict[str, Any]] = []

        if len(active_users) <= SINGLE_CALL_MAX_USERS:
            payload_users = [
                build_compact_user_payload(u, history_notes.get(int(u["user_id"])))
                for u in active_users
            ]
            nom_instructions = (
                "Incluye `nominations` para TODAS las categorías en `categorias` donde aplique "
                "(2 a 3 nominados distintos por categoría, usando `user_id` exactos de la lista)."
                if include_voting
                else "Deja `nominations` como lista vacía `[]`."
            )
            prompt = (
                f"Periodo: {PERIOD_LABELS.get(period, period)} ({period_key}).\n"
                f"{award_instructions}\n"
                f"{nom_instructions}\n\n"
                "Devuelve ÚNICAMENTE un JSON con esta estructura exacta:\n"
                '{"intro": "1-2 oraciones ácidas presentando el roast del server", '
                '"roasts": [{"user_id": "123", "roast": "2-4 oraciones directas"}], '
                '"awards": [{"category_name": "Nombre del premio", "user_id": "123", "reason": "justificación en 1 línea", "is_custom": false}], '
                '"nominations": [{"category": "clave", "nominees": [{"user_id": "123", "reason": "motivo corto y gracioso"}]}]}\n\n'
                f"categorias_clasicas: {classic_list_str}\n"
                f"categorias: {json.dumps(categories_spec, ensure_ascii=False)}\n"
                f"usuarios: {json.dumps(payload_users, ensure_ascii=False)}"
            )
            data = await self._call_llm_json(prompt, max_tokens=3400)
            intro = str(data.get("intro") or "").strip()
            roasts = normalize_roasts_map(data.get("roasts"), user_by_id)
            awards = normalize_awards(data.get("awards"), user_by_id, max_awards=max_awards)
            if include_voting:
                nominations = _normalize_nominations(
                    data.get("nominations"),
                    user_by_id,
                    allowed_keys=allowed_keys,
                )
            return intro, roasts, awards, nominations

        # Batching para muchos usuarios (protege RPM/TPM del Free Tier)
        batches = chunk_list(active_users, ROAST_BATCH_SIZE)
        for batch_idx, batch in enumerate(batches):
            if batch_idx > 0:
                await asyncio.sleep(BATCH_DELAY_SECONDS)
            payload_batch = [
                build_compact_user_payload(u, history_notes.get(int(u["user_id"])))
                for u in batch
            ]
            prompt = (
                f"Periodo: {PERIOD_LABELS.get(period, period)} ({period_key}). "
                f"Lote {batch_idx + 1}/{len(batches)}.\n"
                "Haz un roast corto (2–4 oraciones) para CADA usuario de la lista.\n"
                'Devuelve ÚNICAMENTE JSON: {"roasts": [{"user_id": "123", "roast": "..."}]}\n\n'
                f"usuarios: {json.dumps(payload_batch, ensure_ascii=False)}"
            )
            data = await self._call_llm_json(prompt, max_tokens=2400)
            roasts.update(normalize_roasts_map(data.get("roasts"), user_by_id))

        await asyncio.sleep(BATCH_DELAY_SECONDS)
        ultra_users = [
            build_compact_user_payload(
                u,
                history_notes.get(int(u["user_id"])),
                ultra_compact=True,
            )
            for u in active_users
        ]
        nom_instructions = (
            "Elige 2 a 3 nominados distintos por cada categoría en `categorias` usando `user_id` exactos."
            if include_voting
            else "Deja `nominations` como lista vacía `[]`."
        )
        synth_prompt = (
            f"Periodo: {PERIOD_LABELS.get(period, period)} ({period_key}).\n"
            f"Escribe una `intro` ácida de 1–2 oraciones para todo el servidor.\n"
            f"{award_instructions}\n{nom_instructions}\n"
            'Devuelve ÚNICAMENTE JSON: {"intro": "...", '
            '"awards": [{"category_name": "...", "user_id": "123", "reason": "...", "is_custom": false}], '
            '"nominations": [{"category": "clave", "nominees": [{"user_id": "123", "reason": "..."}]}]}\n\n'
            f"categorias_clasicas: {classic_list_str}\n"
            f"categorias: {json.dumps(categories_spec, ensure_ascii=False)}\n"
            f"usuarios: {json.dumps(ultra_users, ensure_ascii=False)}"
        )
        synth = await self._call_llm_json(synth_prompt, max_tokens=2800)
        intro = str(synth.get("intro") or "").strip()
        awards = normalize_awards(synth.get("awards"), user_by_id, max_awards=max_awards)
        if include_voting:
            nominations = _normalize_nominations(
                synth.get("nominations"),
                user_by_id,
                allowed_keys=allowed_keys,
            )
        return intro, roasts, awards, nominations

    async def _run_roast_for_guild(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        period: str,
        *,
        period_key: str,
        trigger_label: str,
    ) -> tuple[bool, str]:
        if not self.bot.llm.is_configured:  # type: ignore[attr-defined]
            return False, "Falta configurar `LLM_API_KEY` en `.env`."

        lock = self._get_guild_lock(guild.id)
        async with lock:
            registered = await self.bot.db.list_music_roast_users(guild.id)  # type: ignore[attr-defined]
            if not registered:
                return False, "No hay usuarios vinculados con ListenBrainz todavía (`/roast registrar`)."

            roast_role, _ = await self._get_or_create_roast_role(guild)
            if roast_role is not None:
                for row in registered:
                    uid = int(row["user_id"])
                    member = guild.get_member(uid)
                    if member is None:
                        try:
                            member = await guild.fetch_member(uid)
                        except (discord.NotFound, discord.HTTPException):
                            continue
                    await self._ensure_member_has_roast_role(guild, member, roast_role)

            async def _fetch_one(row: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
                music_user = str(row["music_username"])
                try:
                    stats = await self.listenbrainz.fetch_user_period_stats(
                        music_user,
                        period,
                        artist_limit=8,
                        track_limit=6,
                        album_limit=4,
                    )
                    if not stats["has_activity"]:
                        return None, None
                    return (
                        {
                            "user_id": int(row["user_id"]),
                            "display_name": str(row["display_name"]),
                            "music_username": music_user,
                            **stats,
                        },
                        None,
                    )
                except ListenBrainzError as exc:
                    logger.warning(
                        "Saltando usuario %s (%s) en roast %s/%s: %s",
                        row["display_name"],
                        music_user,
                        period,
                        period_key,
                        exc,
                    )
                    return None, str(exc)

            fetched = await asyncio.gather(*(_fetch_one(r) for r in registered))
            active_users = [u for u, _ in fetched if u is not None]
            fetch_errors = [err for _, err in fetched if err is not None]
            if not active_users:
                if fetch_errors:
                    return (
                        False,
                        f"No se pudieron consultar los datos en ListenBrainz ({fetch_errors[0]}). "
                        "Intenta de nuevo en unos segundos.",
                    )
                return False, f"Ningún usuario registrado tuvo listens en ListenBrainz para el periodo `{period}`."

            now = settings.now()
            now_iso = now.isoformat()

            # Guardar snapshot fresco para acumular historial con el tiempo.
            for u in active_users:
                await self.bot.db.upsert_music_snapshot(  # type: ignore[attr-defined]
                    guild.id,
                    int(u["user_id"]),
                    period,
                    period_key,
                    u["top_artists"],
                    u["top_tracks"],
                    int(u["total_plays"]),
                    now_iso,
                )

            # Cargar contexto histórico acumulado según periodo.
            _, target_year = _parse_month_year(period, period_key)
            year_awards: list[dict[str, Any]] = []
            if period == "semanal":
                since_iso = (now - timedelta(days=28)).isoformat()
                past_snaps = await self.bot.db.list_music_snapshots(guild.id, since_iso=since_iso)  # type: ignore[attr-defined]
                past_wins: list[dict[str, Any]] = []
                past_awards: list[dict[str, Any]] = []
            elif period == "mensual":
                since_iso = (now - timedelta(days=45)).isoformat()
                past_snaps = await self.bot.db.list_music_snapshots(guild.id, since_iso=since_iso)  # type: ignore[attr-defined]
                past_wins = await self.bot.db.list_roast_results(guild.id, year=target_year)  # type: ignore[attr-defined]
                past_awards = await self.bot.db.list_roast_awards(  # type: ignore[attr-defined]
                    guild.id,
                    year=target_year,
                    exclude_period_type="yearly",
                )
            else:
                since_iso = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
                past_snaps = await self.bot.db.list_music_snapshots(guild.id, since_iso=since_iso)  # type: ignore[attr-defined]
                past_wins = await self.bot.db.list_roast_results(  # type: ignore[attr-defined]
                    guild.id,
                    year=target_year,
                    period_type="mensual",
                )
                year_awards = await self.bot.db.list_roast_awards(  # type: ignore[attr-defined]
                    guild.id,
                    year=target_year,
                    exclude_period_type="yearly",
                )
                past_awards = year_awards

            history_notes = summarize_historical_patterns(past_snaps, past_wins, past_awards)

            try:
                intro, roasts, awards, nominations = await self._generate_roast_data(
                    period,
                    period_key,
                    active_users,
                    history_notes,
                )
            except RateLimitError:
                return False, "Se alcanzó temporalmente el límite de cuota (429) de la API del LLM. Intenta más tarde."
            except ValueError as exc:
                logger.warning("Respuesta inválida del LLM en roast: %s", exc)
                return False, "La respuesta del LLM no vino en formato JSON válido. Intenta de nuevo."
            except Exception as exc:
                active_model = getattr(self.bot.llm, "default_model", "desconocido")  # type: ignore[attr-defined]
                logger.exception(
                    "Error llamando al LLM (modelo=%s) en roast %s/%s: %s",
                    active_model,
                    period,
                    period_key,
                    exc,
                )
                return False, f"Error generando el roast con IA (modelo `{active_model}`): {exc}"

            if not roasts:
                return False, "El LLM no generó roasts utilizables en esta corrida."

            # Persistir premios en SQLite (roast_awards).
            db_period_type = PERIOD_TO_DB_TYPE.get(period, period)
            saved_awards = 0
            if awards:
                try:
                    saved_awards = await self.bot.db.replace_roast_awards(  # type: ignore[attr-defined]
                        guild.id,
                        db_period_type,
                        period_key,
                        awards,
                        now_iso,
                    )
                except Exception as exc:
                    logger.warning("Error guardando premios en roast_awards: %s", exc)

            # Paginar embeds para respetar límites de Discord (4096 chars / 6000 total / 25 fields).
            user_pages = chunk_list(active_users, ROASTS_PER_EMBED)
            embeds: list[discord.Embed] = []
            for page_idx, page_users in enumerate(user_pages):
                title = f"🔥 Roast Musical {period.capitalize()} — {period_key}"
                if len(user_pages) > 1:
                    title += f" ({page_idx + 1}/{len(user_pages)})"
                desc = intro if (page_idx == 0 and intro) else ""
                embed = discord.Embed(title=title, description=desc[:4000], color=ROAST_COLOR)
                for u in page_users:
                    uid_str = str(u["user_id"])
                    roast_text = roasts.get(uid_str) or "Ni la IA quiso perder el tiempo contigo esta vez."
                    top_artist = u["top_artists"][0]["name"] if u["top_artists"] else "—"
                    field_name = f"🎧 {u['display_name']} ({u['total_plays']} plays • #1: {top_artist})"[:256]
                    field_value = f"<@{uid_str}>\n{roast_text}"[:1024]
                    embed.add_field(name=field_name, value=field_value, inline=False)
                embed.set_footer(
                    text=f"{PERIOD_LABELS.get(period, period)} • {len(active_users)} usuarios activos • {trigger_label}"
                )
                embeds.append(embed)

            # Insertar premios en el mismo embed si cabe limpio; si no, embed secundario.
            extra_embeds: list[discord.Embed] = []
            if period == "anual" and year_awards:
                palmares = build_annual_palmares(year_awards)
                palm_embed = discord.Embed(
                    title=f"🏅 Palmarés del Año {target_year}",
                    description=_format_palmares_lines(palmares, max_users=15),
                    color=AWARDS_COLOR,
                )
                palm_embed.set_footer(
                    text=f"{len(year_awards)} premio(s) acumulados durante {target_year} • {settings.timezone_name}"
                )
                extra_embeds.append(palm_embed)

            if awards:
                awards_lines = _format_awards_lines(awards)
                awards_block = "\n".join(awards_lines)
                awards_field_name = (
                    "🏆 Trofeos Anuales Especiales" if period == "anual" else "🏆 Premios y Categorías"
                )
                if (
                    period != "anual"
                    and len(embeds) == 1
                    and len(awards_block) <= 950
                    and _embed_char_count(embeds[0]) + len(awards_block) + 40 < 3800
                ):
                    embeds[0].add_field(
                        name=awards_field_name,
                        value=awards_block,
                        inline=False,
                    )
                else:
                    aw_embed = discord.Embed(
                        title=f"{awards_field_name} — {period_key}",
                        description=awards_block[:4000],
                        color=AWARDS_COLOR,
                    )
                    aw_embed.set_footer(
                        text=f"🏆 Clásica • ✨ Inventada por Chiyo-Chan • {settings.timezone_name}"
                    )
                    extra_embeds.append(aw_embed)

            for idx, embed in enumerate([*embeds, *extra_embeds]):
                try:
                    if idx == 0 and roast_role is not None:
                        await channel.send(
                            content=f"🔥 {roast_role.mention}",
                            embed=embed,
                            allowed_mentions=discord.AllowedMentions(roles=[roast_role]),
                        )
                    else:
                        await channel.send(embed=embed)
                except discord.HTTPException as exc:
                    logger.warning("Error enviando embed de roast en guild %s: %s", guild.id, exc)
                    return False, f"No se pudo publicar el roast en {channel.mention}: {exc}"

            if nominations:
                view = RoastVotingView(self.bot, guild.id, period, period_key, nominations)
                try:
                    msg = await channel.send(
                        content="🗳️ **¡A votar en las categorías del Roast!**",
                        embed=view.build_embed(),
                        view=view,
                    )
                    view.message = msg
                except discord.HTTPException as exc:
                    logger.warning("Error enviando votación de roast en guild %s: %s", guild.id, exc)

            parts = [
                f"Roast **{period}** (`{period_key}`) publicado en {channel.mention} "
                f"para **{len(active_users)}** usuario(s) activo(s)"
            ]
            if saved_awards:
                parts.append(f"**{saved_awards}** premio(s) guardado(s)")
            if nominations:
                parts.append(f"**{len(nominations)}** categoría(s) de votación")
            return True, ", ".join(parts) + "."

    # ------------------------------------------------------------------
    # Scheduler automático (hora America/Mexico_City)
    # ------------------------------------------------------------------

    @tasks.loop(minutes=5)
    async def _roast_scheduler(self) -> None:
        db = getattr(self.bot, "db", None)
        if db is None or not db.is_connected:
            return
        if not self.bot.llm.is_configured:  # type: ignore[attr-defined]
            return

        now = settings.now()
        due_jobs: list[tuple[str, str, str]] = []
        if now.weekday() == 6 and (now.hour, now.minute) >= (21, 0):
            due_jobs.append(("semanal", "last_weekly_key", compute_period_key("semanal", now, for_scheduled=True)))
        if now.day == 1 and (now.hour, now.minute) >= (20, 0):
            due_jobs.append(("mensual", "last_monthly_key", compute_period_key("mensual", now, for_scheduled=True)))
        if now.month == 12 and now.day == 31 and (now.hour, now.minute) >= (20, 0):
            due_jobs.append(("anual", "last_annual_key", compute_period_key("anual", now, for_scheduled=True)))

        if not due_jobs:
            return

        configs = await db.list_music_roast_configs()
        for cfg in configs:
            guild_id = int(cfg["guild_id"])
            guild = self.bot.get_guild(guild_id)
            channel = guild.get_channel(int(cfg["channel_id"])) if guild else None
            if guild is None or not isinstance(channel, discord.TextChannel):
                continue

            for period, col_name, pkey in due_jobs:
                if cfg.get(col_name) == pkey:
                    continue
                # Marcar antes de correr para evitar duplicados ante reinicios o errores parciales.
                await db.update_music_roast_config(
                    guild_id,
                    updated_at=now.isoformat(),
                    **{col_name: pkey},
                )
                ok, msg = await self._run_roast_for_guild(
                    guild,
                    channel,
                    period,
                    period_key=pkey,
                    trigger_label="automático",
                )
                logger.info(
                    "Roast programado %s (%s) en guild %s: ok=%s | %s",
                    period,
                    pkey,
                    guild_id,
                    ok,
                    msg,
                )

    @_roast_scheduler.before_loop
    async def _before_roast_scheduler(self) -> None:
        await self.bot.wait_until_ready()
        logger.info(
            "Scheduler de Roast Musical iniciado (semanal dom 21:00, mensual día 1 20:00, anual 31 dic 20:00 %s).",
            settings.timezone_name,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MusicRoastCog(bot))
