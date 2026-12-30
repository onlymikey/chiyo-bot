from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime

import discord
import wavelink
from discord.ext import commands

from config import settings
from utils.db import Database
from utils.lab_health import LabHealthClient
from utils.llm_client import LLMClient

PRIMARY_COGS: tuple[str, ...] = (
    "cogs.help",
    "cogs.music",
    "cogs.tts",
    "cogs.sleep",
    "cogs.games",
    "cogs.leaderboard",
    "cogs.server_monitor",
    "cogs.lab_alerts",
    "cogs.calendar_events",
    "cogs.music_roast",
    "cogs.cine",
)
# Osaka ejecuta el worker de voz secundario para audio ducking de TTS sin duplicar slash commands.
SECONDARY_COGS: tuple[str, ...] = ("cogs.osaka_tts",)


class MexicoCityFormatter(logging.Formatter):
    """Formatter que estampa todos los logs en la zona horaria configurada."""

    def converter(self, timestamp: float | None) -> time.struct_time:
        ts = timestamp if timestamp is not None else time.time()
        return datetime.fromtimestamp(ts, tz=settings.tz).timetuple()


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(
        MexicoCityFormatter(
            fmt=f"%(asctime)s [%(levelname)s] [{settings.bot_name}] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S %Z",
        )
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers.clear()
    root.addHandler(handler)
    logging.getLogger("discord.http").setLevel(logging.WARNING)


logger = logging.getLogger(__name__)


class ChiyoBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        if settings.is_primary:
            # Requerido para leer mensajes en canales automáticos de TTS (/tts-canal).
            intents.message_content = True
        super().__init__(command_prefix="!", intents=intents, help_command=None)
        self.settings = settings
        self.db = Database(settings.db_path)
        self.lab_health = LabHealthClient(settings.lab_health_url)
        self.llm = LLMClient(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            default_model=settings.llm_model,
        )
        self._journal_mode = "unknown"
        self._closing: bool = False
        self._lavalink_lock = asyncio.Lock()
        self._lavalink_task: asyncio.Task[None] | None = None

    def _build_lavalink_node(self) -> wavelink.Node:
        idle_timeout = (
            self.settings.music_inactivity_seconds
            if self.settings.is_primary
            else self.settings.tts_osaka_idle_seconds
        )
        return wavelink.Node(
            identifier=f"la-pinguina-lavalink-{self.settings.bot_role}",
            uri=self.settings.lavalink_uri,
            password=self.settings.lavalink_password,
            retries=None,
            inactive_player_timeout=idle_timeout,
        )

    async def reconnect_lavalink(self, reason: str = "manual") -> bool:
        """Cierra sesiones vencidas y abre una conexión fresca contra Lavalink."""
        if self._closing:
            return False

        async with self._lavalink_lock:
            if self._closing:
                return False

            logger.info(
                "Reconectando nodo Lavalink (motivo=%s) en %s...",
                reason,
                self.settings.lavalink_uri,
            )

            # Desconectar clientes de voz huérfanos para evitar sesiones fantasma.
            if reason != "startup":
                for guild in list(self.guilds):
                    vc = guild.voice_client
                    if vc is not None:
                        try:
                            await vc.disconnect(force=True)
                        except Exception:
                            pass

            try:
                if wavelink.Pool.nodes:
                    await wavelink.Pool.close()
            except Exception as exc:
                logger.warning("Aviso cerrando pool anterior de Lavalink: %s", exc)

            try:
                await wavelink.Pool.connect(
                    nodes=[self._build_lavalink_node()],
                    client=self,
                    cache_capacity=100,
                )
            except asyncio.CancelledError:
                return False
            except Exception as exc:
                logger.error("Error reconectando a Lavalink (motivo=%s): %s", reason, exc)
                return False

            return any(
                node.status == wavelink.NodeStatus.CONNECTED
                for node in wavelink.Pool.nodes.values()
            )

    def schedule_lavalink_reconnect(self, reason: str) -> None:
        """Programa una reconexión en segundo plano si no hay una en curso."""
        if self._closing or self._lavalink_lock.locked():
            return
        if self._lavalink_task is None or self._lavalink_task.done():
            self._lavalink_task = asyncio.create_task(self.reconnect_lavalink(reason))

    async def _connect_lavalink(self) -> None:
        await self.reconnect_lavalink("startup")

    async def setup_hook(self) -> None:
        self.settings.tts_cache_dir.mkdir(parents=True, exist_ok=True)
        self._journal_mode = await self.db.connect()
        await self.db.set_meta(
            key=f"last_boot_{self.settings.bot_role}",
            value=self.settings.now().isoformat(),
            updated_at=self.settings.now().isoformat(),
        )

        cogs_to_load = PRIMARY_COGS if self.settings.is_primary else SECONDARY_COGS
        for extension in cogs_to_load:
            await self.load_extension(extension)
            logger.info("Cog cargado: %s", extension)

        if not cogs_to_load:
            logger.info("Sin cogs de Fase 0 para BOT_ROLE=%s (solo presencia y apoyo).", self.settings.bot_role)

        # Ambas instancias (Chiyo-Chan y Osaka) usan Lavalink v4 (soporte nativo DAVE E2EE).
        # Conectar en segundo plano para no bloquear el arranque si Lavalink está reiniciando.
        self._lavalink_task = asyncio.create_task(self._connect_lavalink())

        await self._sync_commands()

    async def _sync_commands(self) -> None:
        if self.settings.guild_id:
            guild = discord.Object(id=self.settings.guild_id)
            if self.settings.is_primary:
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                names = ", ".join(f"/{cmd.name}" for cmd in synced) or "ninguno"
                logger.info(
                    "Slash commands sincronizados en guild %s (%d): %s",
                    self.settings.guild_id,
                    len(synced),
                    names,
                )
            else:
                # Osaka no duplica /ayuda ni comandos generales en Fase 0.
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                logger.info(
                    "Árbol de comandos de guild %s limpiado para %s (sin duplicar /ayuda).",
                    self.settings.guild_id,
                    self.settings.bot_name,
                )
            return

        if self.settings.is_primary:
            logger.warning("GUILD_ID no definido; sincronizando comandos de forma global.")
            synced = await self.tree.sync()
            logger.info("Slash commands globales sincronizados: %d", len(synced))

    async def on_ready(self) -> None:
        if self.settings.is_primary:
            activity = discord.Activity(
                type=discord.ActivityType.watching,
                name="La Pingüina | /ayuda",
            )
        else:
            activity = discord.Activity(
                type=discord.ActivityType.listening,
                name="La Pingüina (Voz/Apoyo)",
            )
        await self.change_presence(status=discord.Status.online, activity=activity)

        guild_status = "no configurado"
        if self.settings.guild_id is not None:
            target = self.get_guild(self.settings.guild_id)
            if target is not None:
                guild_status = f"conectado a '{target.name}' (ID {target.id})"
            else:
                guild_status = f"NO encontrado guild ID {self.settings.guild_id} (verifica invitación)"

        llm_status = (
            f"configurado (modelo={self.settings.llm_model})"
            if self.llm.is_configured
            else "pendiente (falta LLM_API_KEY)"
        )

        logger.info(
            "Listo: %s | rol=%s | user=%s (ID %s) | servidor=%s | sqlite_mode=%s | lavalink=%s | llm=%s | tz=%s",
            self.settings.bot_name,
            self.settings.bot_role,
            self.user,
            self.user.id if self.user else "?",
            guild_status,
            self._journal_mode,
            self.settings.lavalink_uri,
            llm_status,
            self.settings.timezone_name,
        )

    async def close(self) -> None:
        self._closing = True
        if self._lavalink_task is not None and not self._lavalink_task.done():
            self._lavalink_task.cancel()
            try:
                await self._lavalink_task
            except asyncio.CancelledError:
                pass
        try:
            await wavelink.Pool.close()
        except Exception:
            pass
        if self.settings.is_primary and self.db.is_connected:
            try:
                await self.db.set_meta(
                    key="lab_clean_shutdown",
                    value="1",
                    updated_at=self.settings.now().isoformat(),
                )
            except Exception:
                pass
        await self.lab_health.close()
        await self.llm.close()
        await self.db.close()
        await super().close()


def main() -> None:
    setup_logging()
    token = settings.active_discord_token
    bot = ChiyoBot()
    try:
        bot.run(token, log_handler=None)
    except discord.PrivilegedIntentsRequired:
        logger.error(
            "Falta habilitar un Intent privilegiado para %s. "
            "Ve al Discord Developer Portal -> Tu App -> Bot -> activa 'Message Content Intent' "
            "y vuelve a levantar el contenedor.",
            settings.bot_name,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    main()
