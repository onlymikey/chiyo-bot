from __future__ import annotations

import logging
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from config import settings

logger = logging.getLogger(__name__)

CINE_COLOR = discord.Color.from_rgb(230, 126, 34)
OK_COLOR = discord.Color.from_rgb(46, 204, 113)
CANCEL_COLOR = discord.Color.from_rgb(149, 165, 166)


def _format_duration(seconds: float | int) -> str:
    s = max(0, int(seconds or 0))
    hrs, rem = divmod(s, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h {mins:02d}m"
    return f"{mins}m {secs:02d}s"


def _format_clock(seconds: float | int) -> str:
    s = max(0, int(seconds or 0))
    hrs, rem = divmod(s, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _is_admin(member: discord.Member) -> bool:
    perms = member.guild_permissions
    return perms.administrator or perms.manage_guild


class PlexAuthView(discord.ui.View):
    """Flujo oficial de autorización de app de Plex (PIN/OAuth vía plex.tv/api/v2/pins)."""

    def __init__(self, cog: CineCog, requester_id: int, pin_id: int, auth_url: str) -> None:
        super().__init__(timeout=600)
        self.cog = cog
        self.requester_id = requester_id
        self.pin_id = pin_id
        self.add_item(discord.ui.Button(label="Autorizar en Plex", emoji="🔗", url=auth_url, row=0))
        verify_btn = discord.ui.Button(
            label="Ya autoricé (verificar)",
            emoji="✅",
            style=discord.ButtonStyle.success,
            row=0,
        )
        verify_btn.callback = self._verify  # type: ignore[method-assign]
        self.add_item(verify_btn)

    async def _verify(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "⚠️ Solo quien inició la autorización puede verificarla.",
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            res = await self.cog._api_get(f"/internal/plex/pin/{self.pin_id}")
        except Exception as exc:
            await interaction.followup.send(f"⚠️ Error verificando PIN: {exc}", ephemeral=True)
            return

        if not res.get("authorized"):
            await interaction.followup.send(
                "⏳ Plex todavía no confirma la autorización. Abre el enlace, aprueba **Chiyo-Chan Watch Party** y vuelve a pulsar verificar.",
                ephemeral=True,
            )
            return

        self.stop()
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.url is None:
                child.disabled = True
        await interaction.edit_original_response(
            content="✅ **¡Plex autorizado correctamente!** El token de aplicación quedó guardado de forma persistente.",
            view=self,
        )
        await interaction.followup.send("🎬 Ya puedes usar `/cine ver <título>`.", ephemeral=True)


class CinePreviewView(discord.ui.View):
    def __init__(self, cog: CineCog, requester_id: int, item: dict[str, Any]) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.requester_id = requester_id
        self.item = item
        self.finished: bool = False
        self.message: discord.Message | None = None

    def _disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    @discord.ui.button(label="Reproducir en mi VC", emoji="🎬", style=discord.ButtonStyle.success)
    async def play_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self.finished:
            await interaction.response.send_message("ℹ️ Esta vista previa ya fue usada.", ephemeral=True)
            return
        if not isinstance(interaction.user, discord.Member):
            return
        if interaction.user.id != self.requester_id and not _is_admin(interaction.user):
            await interaction.response.send_message(
                "⚠️ Solo quien buscó la película o un Administrador puede cargarla.",
                ephemeral=True,
            )
            return
        vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None:
            await interaction.response.send_message(
                "⚠️ Debes estar dentro de un canal de voz para cargar el Watch Party.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        try:
            await self.cog._api_post(
                f"/internal/rooms/{vc.id}/load",
                {
                    "rating_key": str(self.item["rating_key"]),
                    "host_user_id": str(interaction.user.id),
                    "host_name": interaction.user.display_name,
                    "locked": True,
                },
            )
        except Exception as exc:
            await interaction.followup.send(f"⚠️ No se pudo cargar en la sala: {exc}", ephemeral=True)
            return

        self.finished = True
        self.stop()
        self._disable_all()

        launch_view: discord.ui.View = self
        invite_hint = (
            "Para verla juntos, entren al canal de voz, pulsen el botón **🚀 Actividades** "
            "y abran **Chiyo-Chan Watch Party**."
        )
        if settings.discord_client_id.isdigit():
            try:
                invite = await vc.create_invite(
                    target_type=discord.InviteTarget.embedded_application,
                    target_application_id=int(settings.discord_client_id),
                    max_age=3600,
                    reason="Invitación directa a Watch Party",
                )
                if invite and invite.url:
                    launch_view = discord.ui.View(timeout=None)
                    launch_view.add_item(
                        discord.ui.Button(
                            label="Abrir Watch Party",
                            emoji="🚀",
                            url=invite.url,
                        )
                    )
                    invite_hint = (
                        "Pulsa **🚀 Abrir Watch Party** abajo para entrar directo en tu VC "
                        "(Discord no permite que los bots abran Activities automáticamente)."
                    )
            except Exception as exc:
                logger.warning(
                    "No se pudo crear invitación de Activity en %s (%s): %s",
                    vc.name,
                    vc.id,
                    exc,
                )

        embed = discord.Embed(
            title=f"🎬 Función cargada en {vc.name}",
            description=(
                f"**{self.item['title']}**\n"
                f"Host inicial: {interaction.user.mention} (control bloqueado 🔒)\n\n"
                f"{invite_hint}\n"
                "*(Esto NO ocupa a Chiyo-Chan ni a Osaka en voz; música y TTS siguen libres.)*"
            ),
            color=OK_COLOR,
        )
        embed.set_footer(text=f"Usa /cine unlock, /cine estado o 🔍 Catálogo dentro • {settings.timezone_name}")
        await interaction.edit_original_response(embed=embed, view=launch_view)

    @discord.ui.button(label="Cancelar", emoji="❌", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("⚠️ Solo quien abrió la búsqueda puede cancelar.", ephemeral=True)
            return
        self.finished = True
        self.stop()
        self._disable_all()
        embed = discord.Embed(
            title="Vista previa cancelada",
            description=f"Se descartó **{self.item['title']}**.",
            color=CANCEL_COLOR,
        )
        await interaction.response.edit_message(embed=embed, view=self)

    async def on_timeout(self) -> None:
        if self.finished:
            return
        self._disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class CineCog(commands.Cog):
    """Módulo X: Control de Cine / Watch Party (Discord Activity + Plex) desde Discord."""

    HELP_METADATA: dict[str, Any] = {
        "key": "cine",
        "title": "Cine / Watch Party",
        "emoji": "🎬",
        "description": "Watch Party sincronizado con Plex en una Discord Activity (sin ocupar voz).",
        "commands": [
            {
                "name": "/cine ver",
                "usage": "/cine ver <titulo>",
                "description": "Busca en Plex con autocompletado, muestra vista previa y carga la sala.",
                "example": "/cine ver titulo:Interstellar",
                "admin": False,
            },
            {
                "name": "/cine estado",
                "usage": "/cine estado",
                "description": "Muestra qué se está viendo en tu canal de voz, minuto actual y host.",
                "example": "/cine estado",
                "admin": False,
            },
            {
                "name": "/cine lock",
                "usage": "/cine lock",
                "description": "Bloquea los controles de la Activity al host actual.",
                "example": "/cine lock",
                "admin": False,
            },
            {
                "name": "/cine unlock",
                "usage": "/cine unlock",
                "description": "Permite que cualquier espectador controle play/pausa/seek.",
                "example": "/cine unlock",
                "admin": False,
            },
            {
                "name": "/cine transferir",
                "usage": "/cine transferir @usuario",
                "description": "Transfiere el control de host del Watch Party a otro usuario.",
                "example": "/cine transferir usuario:@amigo",
                "admin": False,
            },
            {
                "name": "/cine auth-plex",
                "usage": "/cine auth-plex",
                "description": "Autoriza la app oficial en plex.tv (flujo PIN/OAuth sin copiar tokens).",
                "example": "/cine auth-plex",
                "admin": True,
            },
        ],
    }

    cine_group = app_commands.Group(
        name="cine",
        description="Controla el Watch Party de Plex (Discord Activity) en tu canal de voz.",
    )

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._session: aiohttp.ClientSession | None = None

    def _headers(self) -> dict[str, str]:
        if settings.watchparty_internal_secret:
            return {"X-WatchParty-Secret": settings.watchparty_internal_secret}
        return {}

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15.0))
        return self._session

    async def cog_unload(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def _api_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{settings.watchparty_internal_url.rstrip('/')}{path}"
        session = self._get_session()
        async with session.get(url, params=params, headers=self._headers()) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else resp.status
                raise RuntimeError(str(detail))
            return data

    async def _api_post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{settings.watchparty_internal_url.rstrip('/')}{path}"
        session = self._get_session()
        async with session.post(url, json=payload, headers=self._headers()) as resp:
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else resp.status
                raise RuntimeError(str(detail))
            return data

    async def _title_autocomplete(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        query = (current or "").strip()
        if len(query) < 2:
            return []
        try:
            data = await self._api_get("/internal/plex/search", params={"q": query, "limit": 15})
        except Exception:
            return []
        choices: list[app_commands.Choice[str]] = []
        for item in data.get("items") or []:
            year_txt = f" ({item['year']})" if item.get("year") else ""
            label = f"{item['title']}{year_txt}"[:100]
            choices.append(app_commands.Choice(name=label, value=str(item["rating_key"])))
        return choices[:25]

    @cine_group.command(
        name="ver",
        description="Busca una película o episodio en Plex y prepáralo en tu canal de voz.",
    )
    @app_commands.describe(titulo="Escribe para buscar en Plex (autocompletado en tiempo real).")
    @app_commands.autocomplete(titulo=_title_autocomplete)
    async def cine_ver(self, interaction: discord.Interaction, titulo: str) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro de *La Pingüina*.", ephemeral=True)
            return

        await interaction.response.defer()
        rating_key = titulo.strip()
        try:
            if rating_key.isdigit():
                data = await self._api_get(f"/internal/plex/item/{rating_key}")
                item = data["item"]
            else:
                search_data = await self._api_get("/internal/plex/search", params={"q": rating_key, "limit": 1})
                items = search_data.get("items") or []
                if not items:
                    await interaction.followup.send(f"ℹ️ No encontré resultados en Plex para `{rating_key}`.")
                    return
                item = items[0]
        except Exception as exc:
            await interaction.followup.send(
                f"⚠️ No se pudo consultar Plex / Watch Party: {exc}\n"
                "*(Verifica que `PLEX_URL` y `PLEX_TOKEN` estén configurados en `.env`.)*"
            )
            return

        year_txt = f" ({item['year']})" if item.get("year") else ""
        embed = discord.Embed(
            title=f"🎬 {item['title']}{year_txt}",
            description=item.get("summary") or "Sin sinopsis disponible.",
            color=CINE_COLOR,
        )
        meta_parts = [f"⏱️ {_format_duration(item.get('duration_sec') or 0)}"]
        if item.get("rating"):
            meta_parts.append(f"⭐ {item['rating']}/10")
        embed.add_field(name="Info", value=" • ".join(meta_parts), inline=False)

        audio_list = item.get("audio_streams") or []
        sub_list = item.get("subtitle_streams") or []
        audio_txt = ", ".join(sorted({str(s.get("language") or "?") for s in audio_list})) or "—"
        sub_txt = ", ".join(sorted({str(s.get("language") or "?") for s in sub_list})) or "Ninguno"
        embed.add_field(name="Audio disponible", value=audio_txt[:500], inline=True)
        embed.add_field(name="Subtítulos", value=sub_txt[:500], inline=True)
        embed.set_footer(text=f"ID Plex: {item['rating_key']} • Pulsa 'Reproducir en mi VC' para cargar")

        view = CinePreviewView(self, interaction.user.id, item)
        msg = await interaction.followup.send(embed=embed, view=view)
        view.message = msg

    async def _set_lock(self, interaction: discord.Interaction, locked: bool) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None:
            await interaction.response.send_message("⚠️ Debes estar en el canal de voz de la función.", ephemeral=True)
            return
        try:
            await self._api_post(
                f"/internal/rooms/{vc.id}/lock",
                {
                    "locked": locked,
                    "requester_id": str(interaction.user.id),
                    "is_admin": _is_admin(interaction.user),
                },
            )
        except Exception as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return

        if locked:
            await interaction.response.send_message(f"🔒 Controles bloqueados al host en **{vc.name}**.")
        else:
            await interaction.response.send_message(f"🔓 Controles desbloqueados para todos en **{vc.name}**.")

    @cine_group.command(name="lock", description="Bloquea los controles de reproducción al host actual.")
    async def cine_lock(self, interaction: discord.Interaction) -> None:
        await self._set_lock(interaction, True)

    @cine_group.command(name="unlock", description="Permite que cualquiera en la sala controle el video.")
    async def cine_unlock(self, interaction: discord.Interaction) -> None:
        await self._set_lock(interaction, False)

    @cine_group.command(name="transferir", description="Transfiere el rol de host del Watch Party a otro miembro.")
    @app_commands.describe(usuario="Nuevo host del Watch Party.")
    async def cine_transfer(self, interaction: discord.Interaction, usuario: discord.Member) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None:
            await interaction.response.send_message("⚠️ Debes estar en el canal de voz de la función.", ephemeral=True)
            return
        if usuario.bot:
            await interaction.response.send_message("⚠️ Elige a un usuario real.", ephemeral=True)
            return
        try:
            await self._api_post(
                f"/internal/rooms/{vc.id}/lock",
                {
                    "requester_id": str(interaction.user.id),
                    "is_admin": _is_admin(interaction.user),
                    "new_host_id": str(usuario.id),
                    "new_host_name": usuario.display_name,
                },
            )
        except Exception as exc:
            await interaction.response.send_message(f"⚠️ {exc}", ephemeral=True)
            return
        await interaction.response.send_message(f"👑 Control transferido a {usuario.mention} en **{vc.name}**.")

    @cine_group.command(
        name="auth-plex",
        description="Autoriza Chiyo-Chan Watch Party en Plex mediante el flujo oficial PIN/OAuth (Admin).",
    )
    async def cine_auth_plex(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        if not _is_admin(interaction.user):
            await interaction.response.send_message(
                "⚠️ Solo un **Administrador** puede autorizar la conexión con Plex.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            data = await self._api_post("/internal/plex/pin", {})
        except Exception as exc:
            await interaction.followup.send(
                f"⚠️ No se pudo iniciar la autorización de Plex: {exc}",
                ephemeral=True,
            )
            return

        view = PlexAuthView(
            self,
            interaction.user.id,
            int(data["pin_id"]),
            str(data["auth_url"]),
        )
        await interaction.followup.send(
            content=(
                "🔐 **Autorización oficial de Plex (`Chiyo-Chan Watch Party`)**\n"
                f"1. Pulsa **Autorizar en Plex** (o ingresa el código `{data['code']}` en `https://plex.tv/link`).\n"
                "2. Inicia sesión con una cuenta que tenga acceso al servidor de Plex.\n"
                "3. Regresa aquí y pulsa **Ya autoricé (verificar)**."
            ),
            view=view,
            ephemeral=True,
        )

    @cine_group.command(name="estado", description="Muestra el estado actual del Watch Party en tu canal de voz.")
    async def cine_status(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("⚠️ Solo disponible dentro del servidor.", ephemeral=True)
            return
        vc = interaction.user.voice.channel if interaction.user.voice else None
        if vc is None:
            await interaction.response.send_message("⚠️ Entra al canal de voz que quieres consultar.", ephemeral=True)
            return
        try:
            data = await self._api_get(f"/internal/rooms/{vc.id}/state")
            state = data["state"]
        except Exception as exc:
            await interaction.response.send_message(f"⚠️ No se pudo consultar el Watch Party: {exc}", ephemeral=True)
            return

        media = state.get("media")
        if not media:
            await interaction.response.send_message(
                f"ℹ️ No hay ninguna película cargada en **{vc.name}**. Usa `/cine ver <título>`.",
                ephemeral=True,
            )
            return

        pos = _format_clock(state.get("effective_position_sec") or 0)
        dur = _format_clock(media.get("duration_sec") or 0)
        play_state = "▶️ Reproduciendo" if state.get("playing") else "⏸️ En pausa"
        lock_state = "🔒 Bloqueado al host" if state.get("locked") else "🔓 Control libre"
        viewers = state.get("viewers") or []

        embed = discord.Embed(
            title=f"🎬 Estado de Cine — {vc.name}",
            description=f"**{media['title']}**\n{play_state} • `{pos} / {dur}`",
            color=CINE_COLOR,
        )
        embed.add_field(name="Host", value=f"<@{state['host_user_id']}>" if state.get("host_user_id") else "—", inline=True)
        embed.add_field(name="Control", value=lock_state, inline=True)
        embed.add_field(name="Espectadores", value=str(len(viewers)), inline=True)
        embed.set_footer(text=f"La Pingüina • {settings.timezone_name}")
        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(CineCog(bot))
