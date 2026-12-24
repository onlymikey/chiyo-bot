from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import aiosqlite

logger = logging.getLogger(__name__)
_UNSET: Any = object()


class Database:
    """Wrapper asíncrono de SQLite en modo WAL compartido entre Chiyo-Chan y Osaka."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None
        self._write_lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._conn is not None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("La base de datos no está conectada. Llama a connect() primero.")
        return self._conn

    async def connect(self) -> str:
        """Abre la conexión, activa modo WAL y crea las tablas base de Fase 0."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.db_path, timeout=30.0)
        conn.row_factory = aiosqlite.Row

        async with conn.execute("PRAGMA journal_mode=WAL;") as cursor:
            row = await cursor.fetchone()
            journal_mode = str(row[0]).lower() if row else "unknown"

        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA busy_timeout=5000;")
        await conn.execute("PRAGMA foreign_keys=ON;")

        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tts_user_voices (
                user_id INTEGER PRIMARY KEY,
                voice TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tts_guild_settings (
                guild_id INTEGER PRIMARY KEY,
                default_voice TEXT NOT NULL,
                read_emojis INTEGER NOT NULL DEFAULT 1,
                announce_media INTEGER NOT NULL DEFAULT 1,
                speaker_repeat_threshold INTEGER NOT NULL DEFAULT 4,
                updated_at TEXT NOT NULL
            )
            """
        )
        # Migración segura para bases creadas antes de agregar flags de TTS.
        async with conn.execute("PRAGMA table_info(tts_guild_settings);") as cursor:
            existing_cols = {str(row[1]) for row in await cursor.fetchall()}
        migrations = (
            ("read_emojis", "INTEGER NOT NULL DEFAULT 1"),
            ("announce_media", "INTEGER NOT NULL DEFAULT 1"),
            ("speaker_repeat_threshold", "INTEGER NOT NULL DEFAULT 4"),
        )
        for col_name, col_def in migrations:
            if col_name not in existing_cols:
                await conn.execute(
                    f"ALTER TABLE tts_guild_settings ADD COLUMN {col_name} {col_def};"
                )
                logger.info("Migración SQLite: agregada columna tts_guild_settings.%s", col_name)
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tts_channels (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                added_by INTEGER,
                created_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, channel_id)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS tts_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                voice_channel_id INTEGER NOT NULL,
                file_paths TEXT NOT NULL,
                status TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS osaka_commands (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                voice_channel_id INTEGER NOT NULL,
                text_channel_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_servers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                address TEXT NOT NULL,
                server_type TEXT NOT NULL,
                created_by INTEGER,
                created_at TEXT NOT NULL,
                UNIQUE(guild_id, name COLLATE NOCASE)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS server_monitor_config (
                guild_id INTEGER PRIMARY KEY,
                alert_channel_id INTEGER,
                panel_channel_id INTEGER,
                panel_message_id INTEGER,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lab_alerts_config (
                guild_id INTEGER PRIMARY KEY,
                alert_channel_id INTEGER,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS birthdays (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                day INTEGER NOT NULL,
                month INTEGER NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS calendar_config (
                guild_id INTEGER PRIMARY KEY,
                announce_channel_id INTEGER,
                last_announced_date TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS music_roast_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                music_username TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        # Migración segura si la tabla se creó antes con la columna lastfm_username.
        async with conn.execute("PRAGMA table_info(music_roast_users);") as cursor:
            mr_cols = {str(row[1]) for row in await cursor.fetchall()}
        if "lastfm_username" in mr_cols and "music_username" not in mr_cols:
            await conn.execute(
                "ALTER TABLE music_roast_users RENAME COLUMN lastfm_username TO music_username;"
            )
            logger.info("Migración SQLite: music_roast_users.lastfm_username -> music_username")
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS music_roast_config (
                guild_id INTEGER PRIMARY KEY,
                channel_id INTEGER,
                roast_role_id INTEGER,
                last_weekly_key TEXT,
                last_monthly_key TEXT,
                last_annual_key TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        # Migración segura para bases creadas antes de agregar roast_role_id.
        async with conn.execute("PRAGMA table_info(music_roast_config);") as cursor:
            mrc_cols = {str(row[1]) for row in await cursor.fetchall()}
        if "roast_role_id" not in mrc_cols:
            await conn.execute(
                "ALTER TABLE music_roast_config ADD COLUMN roast_role_id INTEGER;"
            )
            logger.info("Migración SQLite: agregada columna music_roast_config.roast_role_id")
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS music_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                period_type TEXT NOT NULL,
                period_key TEXT NOT NULL,
                top_artists_json TEXT NOT NULL,
                top_tracks_json TEXT NOT NULL,
                total_plays INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(guild_id, user_id, period_type, period_key)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS roast_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                category TEXT NOT NULL,
                period_type TEXT NOT NULL,
                period_key TEXT NOT NULL,
                month INTEGER NOT NULL,
                year INTEGER NOT NULL,
                votes INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                UNIQUE(guild_id, category, period_type, period_key)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS roast_awards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                period_type TEXT NOT NULL,
                period_key TEXT NOT NULL,
                category_name TEXT NOT NULL,
                reason TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_roast_awards_lookup
            ON roast_awards (guild_id, period_type, period_key, user_id)
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                game TEXT NOT NULL,
                p1_id INTEGER NOT NULL,
                p1_name TEXT NOT NULL,
                p2_id INTEGER NOT NULL,
                p2_name TEXT NOT NULL,
                winner_id INTEGER,
                is_draw INTEGER NOT NULL DEFAULT 0,
                external_match_id TEXT,
                summary TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        await conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_game_matches_ext
            ON game_matches (guild_id, game, external_match_id)
            WHERE external_match_id IS NOT NULL
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_player_stats (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                display_name TEXT NOT NULL,
                game TEXT NOT NULL,
                wins INTEGER NOT NULL DEFAULT 0,
                losses INTEGER NOT NULL DEFAULT 0,
                draws INTEGER NOT NULL DEFAULT 0,
                current_streak INTEGER NOT NULL DEFAULT 0,
                best_streak INTEGER NOT NULL DEFAULT 0,
                metrics_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id, game)
            )
            """
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS game_external_links (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                platform TEXT NOT NULL,
                username TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (guild_id, user_id, platform)
            )
            """
        )
        await conn.commit()

        self._conn = conn
        logger.info("SQLite conectada en %s (journal_mode=%s)", self.db_path, journal_mode)
        return journal_mode

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
            logger.info("Conexión SQLite cerrada.")

    async def execute(
        self,
        query: str,
        params: tuple[Any, ...] = (),
        *,
        commit: bool = True,
    ) -> aiosqlite.Cursor:
        conn = self._require_conn()
        async with self._write_lock:
            cursor = await conn.execute(query, params)
            if commit:
                await conn.commit()
            return cursor

    async def fetchone(
        self,
        query: str,
        params: tuple[Any, ...] = (),
    ) -> aiosqlite.Row | None:
        conn = self._require_conn()
        async with conn.execute(query, params) as cursor:
            return await cursor.fetchone()

    async def fetchall(
        self,
        query: str,
        params: tuple[Any, ...] = (),
    ) -> list[aiosqlite.Row]:
        conn = self._require_conn()
        async with conn.execute(query, params) as cursor:
            rows = await cursor.fetchall()
            return list(rows)

    async def set_meta(self, key: str, value: str, updated_at: str) -> None:
        await self.execute(
            """
            INSERT INTO bot_meta (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, updated_at),
        )

    async def get_meta(self, key: str) -> str | None:
        row = await self.fetchone("SELECT value FROM bot_meta WHERE key = ?", (key,))
        return str(row["value"]) if row is not None else None

    async def healthcheck(self) -> dict[str, str | bool]:
        if self._conn is None:
            return {"connected": False, "journal_mode": "disconnected", "path": str(self.db_path)}
        row = await self.fetchone("PRAGMA journal_mode;")
        journal_mode = str(row[0]).lower() if row is not None else "unknown"
        return {
            "connected": True,
            "journal_mode": journal_mode,
            "path": str(self.db_path),
        }

    # ------------------------------------------------------------------
    # Helpers de TTS (voces, canales automáticos y cola IPC con Osaka)
    # ------------------------------------------------------------------

    async def get_user_tts_voice(self, user_id: int) -> str | None:
        row = await self.fetchone(
            "SELECT voice FROM tts_user_voices WHERE user_id = ?",
            (user_id,),
        )
        return str(row["voice"]) if row is not None else None

    async def set_user_tts_voice(self, user_id: int, voice: str, updated_at: str) -> None:
        await self.execute(
            """
            INSERT INTO tts_user_voices (user_id, voice, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                voice = excluded.voice,
                updated_at = excluded.updated_at
            """,
            (user_id, voice, updated_at),
        )

    async def get_guild_tts_voice(self, guild_id: int) -> str | None:
        row = await self.fetchone(
            "SELECT default_voice FROM tts_guild_settings WHERE guild_id = ?",
            (guild_id,),
        )
        return str(row["default_voice"]) if row is not None else None

    async def set_guild_tts_voice(self, guild_id: int, voice: str, updated_at: str) -> None:
        await self.update_guild_tts_config(
            guild_id,
            default_voice=voice,
            updated_at=updated_at,
        )

    async def get_guild_tts_config(
        self,
        guild_id: int,
        *,
        default_voice: str = "es-MX-DaliaNeural",
        default_threshold: int = 4,
    ) -> dict[str, Any]:
        row = await self.fetchone(
            """
            SELECT default_voice, read_emojis, announce_media, speaker_repeat_threshold
            FROM tts_guild_settings
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        if row is None:
            return {
                "default_voice": default_voice,
                "read_emojis": True,
                "announce_media": True,
                "speaker_repeat_threshold": default_threshold,
            }
        return {
            "default_voice": str(row["default_voice"]) if row["default_voice"] else default_voice,
            "read_emojis": bool(int(row["read_emojis"])),
            "announce_media": bool(int(row["announce_media"])),
            "speaker_repeat_threshold": max(1, int(row["speaker_repeat_threshold"])),
        }

    async def update_guild_tts_config(
        self,
        guild_id: int,
        *,
        default_voice: str | None = None,
        read_emojis: bool | None = None,
        announce_media: bool | None = None,
        speaker_repeat_threshold: int | None = None,
        updated_at: str,
        fallback_voice: str = "es-MX-DaliaNeural",
        fallback_threshold: int = 4,
    ) -> dict[str, Any]:
        current = await self.get_guild_tts_config(
            guild_id,
            default_voice=fallback_voice,
            default_threshold=fallback_threshold,
        )
        new_voice = default_voice if default_voice is not None else current["default_voice"]
        new_emojis = read_emojis if read_emojis is not None else current["read_emojis"]
        new_media = announce_media if announce_media is not None else current["announce_media"]
        new_threshold = (
            max(1, min(20, int(speaker_repeat_threshold)))
            if speaker_repeat_threshold is not None
            else current["speaker_repeat_threshold"]
        )
        await self.execute(
            """
            INSERT INTO tts_guild_settings (
                guild_id, default_voice, read_emojis, announce_media, speaker_repeat_threshold, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                default_voice = excluded.default_voice,
                read_emojis = excluded.read_emojis,
                announce_media = excluded.announce_media,
                speaker_repeat_threshold = excluded.speaker_repeat_threshold,
                updated_at = excluded.updated_at
            """,
            (
                guild_id,
                new_voice,
                1 if new_emojis else 0,
                1 if new_media else 0,
                new_threshold,
                updated_at,
            ),
        )
        return {
            "default_voice": new_voice,
            "read_emojis": bool(new_emojis),
            "announce_media": bool(new_media),
            "speaker_repeat_threshold": new_threshold,
        }

    async def add_tts_channel(
        self,
        guild_id: int,
        channel_id: int,
        added_by: int | None,
        created_at: str,
    ) -> bool:
        cursor = await self.execute(
            """
            INSERT OR IGNORE INTO tts_channels (guild_id, channel_id, added_by, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (guild_id, channel_id, added_by, created_at),
        )
        return (cursor.rowcount or 0) > 0

    async def remove_tts_channel(self, guild_id: int, channel_id: int) -> bool:
        cursor = await self.execute(
            "DELETE FROM tts_channels WHERE guild_id = ? AND channel_id = ?",
            (guild_id, channel_id),
        )
        return (cursor.rowcount or 0) > 0

    async def list_tts_channels(self, guild_id: int) -> list[int]:
        rows = await self.fetchall(
            "SELECT channel_id FROM tts_channels WHERE guild_id = ? ORDER BY created_at ASC",
            (guild_id,),
        )
        return [int(r["channel_id"]) for r in rows]

    @staticmethod
    def _decode_job_row(row: aiosqlite.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "guild_id": int(row["guild_id"]),
            "voice_channel_id": int(row["voice_channel_id"]),
            "file_paths": json.loads(str(row["file_paths"])),
            "status": str(row["status"]),
            "error": row["error"],
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    async def create_tts_job(
        self,
        guild_id: int,
        voice_channel_id: int,
        file_paths: list[str],
        now_iso: str,
    ) -> int:
        cursor = await self.execute(
            """
            INSERT INTO tts_jobs (guild_id, voice_channel_id, file_paths, status, error, created_at, updated_at)
            VALUES (?, ?, ?, 'pending', NULL, ?, ?)
            """,
            (guild_id, voice_channel_id, json.dumps(file_paths), now_iso, now_iso),
        )
        return int(cursor.lastrowid or 0)

    async def claim_next_tts_job(self, now_iso: str) -> dict[str, Any] | None:
        conn = self._require_conn()
        async with self._write_lock:
            async with conn.execute(
                """
                SELECT id, guild_id, voice_channel_id, file_paths, status, error, created_at, updated_at
                FROM tts_jobs
                WHERE status = 'pending'
                ORDER BY id ASC
                LIMIT 1
                """
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None

            job_id = int(row["id"])
            await conn.execute(
                """
                UPDATE tts_jobs
                SET status = 'playing', updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (now_iso, job_id),
            )
            await conn.commit()
            data = self._decode_job_row(row)
            data["status"] = "playing"
            data["updated_at"] = now_iso
            return data

    async def update_tts_job(
        self,
        job_id: int,
        status: str,
        now_iso: str,
        error: str | None = None,
    ) -> None:
        await self.execute(
            """
            UPDATE tts_jobs
            SET status = ?, error = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, error, now_iso, job_id),
        )

    async def get_tts_job(self, job_id: int) -> dict[str, Any] | None:
        row = await self.fetchone(
            """
            SELECT id, guild_id, voice_channel_id, file_paths, status, error, created_at, updated_at
            FROM tts_jobs
            WHERE id = ?
            """,
            (job_id,),
        )
        return self._decode_job_row(row) if row is not None else None

    async def fail_stale_tts_jobs(self, cutoff_iso: str, now_iso: str) -> int:
        cursor = await self.execute(
            """
            UPDATE tts_jobs
            SET status = 'failed', error = 'Job expirado o huérfano', updated_at = ?
            WHERE status IN ('pending', 'playing') AND updated_at < ?
            """,
            (now_iso, cutoff_iso),
        )
        return cursor.rowcount or 0

    # ------------------------------------------------------------------
    # Helpers IPC para comandos de música/voz delegados a Osaka (VC #2)
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_osaka_cmd_row(row: aiosqlite.Row) -> dict[str, Any]:
        raw_payload = row["payload"]
        raw_result = row["result"]
        return {
            "id": int(row["id"]),
            "guild_id": int(row["guild_id"]),
            "voice_channel_id": int(row["voice_channel_id"]),
            "text_channel_id": int(row["text_channel_id"]),
            "action": str(row["action"]),
            "payload": json.loads(str(raw_payload)) if raw_payload else {},
            "status": str(row["status"]),
            "result": json.loads(str(raw_result)) if raw_result else None,
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    async def create_osaka_command(
        self,
        guild_id: int,
        voice_channel_id: int,
        text_channel_id: int,
        action: str,
        payload: dict[str, Any],
        now_iso: str,
    ) -> int:
        cursor = await self.execute(
            """
            INSERT INTO osaka_commands (
                guild_id, voice_channel_id, text_channel_id, action, payload, status, result, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 'pending', NULL, ?, ?)
            """,
            (
                guild_id,
                voice_channel_id,
                text_channel_id,
                action,
                json.dumps(payload),
                now_iso,
                now_iso,
            ),
        )
        return int(cursor.lastrowid or 0)

    async def claim_next_osaka_command(self, now_iso: str) -> dict[str, Any] | None:
        conn = self._require_conn()
        async with self._write_lock:
            async with conn.execute(
                """
                SELECT id, guild_id, voice_channel_id, text_channel_id, action, payload, status, result, created_at, updated_at
                FROM osaka_commands
                WHERE status = 'pending'
                ORDER BY id ASC
                LIMIT 1
                """
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                return None

            cmd_id = int(row["id"])
            await conn.execute(
                """
                UPDATE osaka_commands
                SET status = 'running', updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (now_iso, cmd_id),
            )
            await conn.commit()
            data = self._decode_osaka_cmd_row(row)
            data["status"] = "running"
            data["updated_at"] = now_iso
            return data

    async def complete_osaka_command(
        self,
        cmd_id: int,
        status: str,
        result: dict[str, Any],
        now_iso: str,
    ) -> None:
        await self.execute(
            """
            UPDATE osaka_commands
            SET status = ?, result = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, json.dumps(result), now_iso, cmd_id),
        )

    async def get_osaka_command(self, cmd_id: int) -> dict[str, Any] | None:
        row = await self.fetchone(
            """
            SELECT id, guild_id, voice_channel_id, text_channel_id, action, payload, status, result, created_at, updated_at
            FROM osaka_commands
            WHERE id = ?
            """,
            (cmd_id,),
        )
        return self._decode_osaka_cmd_row(row) if row is not None else None

    async def fail_stale_osaka_commands(self, cutoff_iso: str, now_iso: str) -> int:
        cursor = await self.execute(
            """
            UPDATE osaka_commands
            SET status = 'failed', result = ?, updated_at = ?
            WHERE status IN ('pending', 'running') AND updated_at < ?
            """,
            (json.dumps({"ok": False, "message": "Comando expirado"}), now_iso, cutoff_iso),
        )
        return cursor.rowcount or 0

    # ------------------------------------------------------------------
    # Helpers de Monitoreo de Servidores (Módulo 6)
    # ------------------------------------------------------------------

    async def add_game_server(
        self,
        guild_id: int,
        name: str,
        address: str,
        server_type: str,
        created_by: int | None,
        created_at: str,
    ) -> bool:
        cursor = await self.execute(
            """
            INSERT OR IGNORE INTO game_servers (guild_id, name, address, server_type, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (guild_id, name.strip(), address.strip(), server_type.strip(), created_by, created_at),
        )
        return (cursor.rowcount or 0) > 0

    async def remove_game_server(self, guild_id: int, name: str) -> bool:
        cursor = await self.execute(
            """
            DELETE FROM game_servers
            WHERE guild_id = ? AND name = ? COLLATE NOCASE
            """,
            (guild_id, name.strip()),
        )
        return (cursor.rowcount or 0) > 0

    async def list_game_servers(self, guild_id: int) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT id, guild_id, name, address, server_type, created_by, created_at
            FROM game_servers
            WHERE guild_id = ?
            ORDER BY name COLLATE NOCASE ASC
            """,
            (guild_id,),
        )
        return [dict(r) for r in rows]

    async def list_all_game_servers(self) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT id, guild_id, name, address, server_type, created_by, created_at
            FROM game_servers
            ORDER BY guild_id ASC, name COLLATE NOCASE ASC
            """
        )
        return [dict(r) for r in rows]

    async def get_server_monitor_config(self, guild_id: int) -> dict[str, int | None]:
        row = await self.fetchone(
            """
            SELECT alert_channel_id, panel_channel_id, panel_message_id
            FROM server_monitor_config
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        if row is None:
            return {
                "alert_channel_id": None,
                "panel_channel_id": None,
                "panel_message_id": None,
            }
        return {
            "alert_channel_id": int(row["alert_channel_id"]) if row["alert_channel_id"] is not None else None,
            "panel_channel_id": int(row["panel_channel_id"]) if row["panel_channel_id"] is not None else None,
            "panel_message_id": int(row["panel_message_id"]) if row["panel_message_id"] is not None else None,
        }

    async def update_server_monitor_config(
        self,
        guild_id: int,
        *,
        updated_at: str,
        alert_channel_id: int | None = _UNSET,
        panel_channel_id: int | None = _UNSET,
        panel_message_id: int | None = _UNSET,
    ) -> dict[str, int | None]:
        current = await self.get_server_monitor_config(guild_id)
        new_alert = current["alert_channel_id"] if alert_channel_id is _UNSET else alert_channel_id
        new_panel_ch = current["panel_channel_id"] if panel_channel_id is _UNSET else panel_channel_id
        new_panel_msg = current["panel_message_id"] if panel_message_id is _UNSET else panel_message_id

        await self.execute(
            """
            INSERT INTO server_monitor_config (
                guild_id, alert_channel_id, panel_channel_id, panel_message_id, updated_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                alert_channel_id = excluded.alert_channel_id,
                panel_channel_id = excluded.panel_channel_id,
                panel_message_id = excluded.panel_message_id,
                updated_at = excluded.updated_at
            """,
            (guild_id, new_alert, new_panel_ch, new_panel_msg, updated_at),
        )
        return {
            "alert_channel_id": new_alert,
            "panel_channel_id": new_panel_ch,
            "panel_message_id": new_panel_msg,
        }

    # ------------------------------------------------------------------
    # Helpers de Alertas Públicas de The Lab (lab_alerts_config)
    # ------------------------------------------------------------------

    async def get_lab_alerts_config(self, guild_id: int) -> dict[str, int | None]:
        row = await self.fetchone(
            """
            SELECT alert_channel_id
            FROM lab_alerts_config
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        if row is None:
            return {"alert_channel_id": None}
        return {
            "alert_channel_id": int(row["alert_channel_id"]) if row["alert_channel_id"] is not None else None,
        }

    async def update_lab_alerts_config(
        self,
        guild_id: int,
        *,
        updated_at: str,
        alert_channel_id: int | None,
    ) -> dict[str, int | None]:
        await self.execute(
            """
            INSERT INTO lab_alerts_config (guild_id, alert_channel_id, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                alert_channel_id = excluded.alert_channel_id,
                updated_at = excluded.updated_at
            """,
            (guild_id, alert_channel_id, updated_at),
        )
        return {"alert_channel_id": alert_channel_id}

    async def list_lab_alerts_configs(self) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT guild_id, alert_channel_id, updated_at
            FROM lab_alerts_config
            WHERE alert_channel_id IS NOT NULL
            ORDER BY guild_id ASC
            """
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Helpers de Calendario, Cumpleaños y Aniversario (Módulos 10 y 11)
    # ------------------------------------------------------------------

    async def set_birthday(
        self,
        guild_id: int,
        user_id: int,
        display_name: str,
        day: int,
        month: int,
        updated_at: str,
    ) -> None:
        await self.execute(
            """
            INSERT INTO birthdays (guild_id, user_id, display_name, day, month, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                display_name = excluded.display_name,
                day = excluded.day,
                month = excluded.month,
                updated_at = excluded.updated_at
            """,
            (guild_id, user_id, display_name, day, month, updated_at),
        )

    async def delete_birthday(self, guild_id: int, user_id: int) -> bool:
        cursor = await self.execute(
            "DELETE FROM birthdays WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return (cursor.rowcount or 0) > 0

    async def list_birthdays(self, guild_id: int) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT guild_id, user_id, display_name, day, month, updated_at
            FROM birthdays
            WHERE guild_id = ?
            ORDER BY month ASC, day ASC, display_name COLLATE NOCASE ASC
            """,
            (guild_id,),
        )
        return [dict(r) for r in rows]

    async def get_calendar_config(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetchone(
            """
            SELECT guild_id, announce_channel_id, last_announced_date
            FROM calendar_config
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        if row is None:
            return {
                "guild_id": guild_id,
                "announce_channel_id": None,
                "last_announced_date": None,
            }
        return {
            "guild_id": int(row["guild_id"]),
            "announce_channel_id": (
                int(row["announce_channel_id"]) if row["announce_channel_id"] is not None else None
            ),
            "last_announced_date": (
                str(row["last_announced_date"]) if row["last_announced_date"] is not None else None
            ),
        }

    async def update_calendar_config(
        self,
        guild_id: int,
        *,
        updated_at: str,
        announce_channel_id: int | None = _UNSET,
        last_announced_date: str | None = _UNSET,
    ) -> dict[str, Any]:
        current = await self.get_calendar_config(guild_id)
        new_channel = (
            current["announce_channel_id"]
            if announce_channel_id is _UNSET
            else announce_channel_id
        )
        new_last_date = (
            current["last_announced_date"]
            if last_announced_date is _UNSET
            else last_announced_date
        )
        await self.execute(
            """
            INSERT INTO calendar_config (guild_id, announce_channel_id, last_announced_date, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                announce_channel_id = excluded.announce_channel_id,
                last_announced_date = excluded.last_announced_date,
                updated_at = excluded.updated_at
            """,
            (guild_id, new_channel, new_last_date, updated_at),
        )
        return {
            "guild_id": guild_id,
            "announce_channel_id": new_channel,
            "last_announced_date": new_last_date,
        }

    async def list_calendar_configs(self) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT guild_id, announce_channel_id, last_announced_date
            FROM calendar_config
            WHERE announce_channel_id IS NOT NULL
            """
        )
        return [
            {
                "guild_id": int(r["guild_id"]),
                "announce_channel_id": int(r["announce_channel_id"]),
                "last_announced_date": (
                    str(row_val) if (row_val := r["last_announced_date"]) is not None else None
                ),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Helpers de Stats Musicales y Roast (Módulo 12)
    # ------------------------------------------------------------------

    async def set_music_roast_user(
        self,
        guild_id: int,
        user_id: int,
        display_name: str,
        music_username: str,
        updated_at: str,
    ) -> None:
        await self.execute(
            """
            INSERT INTO music_roast_users (guild_id, user_id, display_name, music_username, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                display_name = excluded.display_name,
                music_username = excluded.music_username,
                updated_at = excluded.updated_at
            """,
            (guild_id, user_id, display_name.strip(), music_username.strip(), updated_at),
        )

    async def delete_music_roast_user(self, guild_id: int, user_id: int) -> bool:
        cursor = await self.execute(
            "DELETE FROM music_roast_users WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return (cursor.rowcount or 0) > 0

    async def get_music_roast_user(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        row = await self.fetchone(
            """
            SELECT guild_id, user_id, display_name, music_username, updated_at
            FROM music_roast_users
            WHERE guild_id = ? AND user_id = ?
            """,
            (guild_id, user_id),
        )
        return dict(row) if row is not None else None

    async def list_music_roast_users(self, guild_id: int) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT guild_id, user_id, display_name, music_username, updated_at
            FROM music_roast_users
            WHERE guild_id = ?
            ORDER BY display_name COLLATE NOCASE ASC
            """,
            (guild_id,),
        )
        return [dict(r) for r in rows]

    async def get_music_roast_config(self, guild_id: int) -> dict[str, Any]:
        row = await self.fetchone(
            """
            SELECT guild_id, channel_id, roast_role_id, last_weekly_key, last_monthly_key, last_annual_key
            FROM music_roast_config
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        if row is None:
            return {
                "guild_id": guild_id,
                "channel_id": None,
                "roast_role_id": None,
                "last_weekly_key": None,
                "last_monthly_key": None,
                "last_annual_key": None,
            }
        return {
            "guild_id": int(row["guild_id"]),
            "channel_id": int(row["channel_id"]) if row["channel_id"] is not None else None,
            "roast_role_id": int(row["roast_role_id"]) if row["roast_role_id"] is not None else None,
            "last_weekly_key": str(row["last_weekly_key"]) if row["last_weekly_key"] is not None else None,
            "last_monthly_key": str(row["last_monthly_key"]) if row["last_monthly_key"] is not None else None,
            "last_annual_key": str(row["last_annual_key"]) if row["last_annual_key"] is not None else None,
        }

    async def update_music_roast_config(
        self,
        guild_id: int,
        *,
        updated_at: str,
        channel_id: int | None = _UNSET,
        roast_role_id: int | None = _UNSET,
        last_weekly_key: str | None = _UNSET,
        last_monthly_key: str | None = _UNSET,
        last_annual_key: str | None = _UNSET,
    ) -> dict[str, Any]:
        current = await self.get_music_roast_config(guild_id)
        new_channel = current["channel_id"] if channel_id is _UNSET else channel_id
        new_role = current["roast_role_id"] if roast_role_id is _UNSET else roast_role_id
        new_weekly = current["last_weekly_key"] if last_weekly_key is _UNSET else last_weekly_key
        new_monthly = current["last_monthly_key"] if last_monthly_key is _UNSET else last_monthly_key
        new_annual = current["last_annual_key"] if last_annual_key is _UNSET else last_annual_key

        await self.execute(
            """
            INSERT INTO music_roast_config (
                guild_id, channel_id, roast_role_id, last_weekly_key, last_monthly_key, last_annual_key, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                channel_id = excluded.channel_id,
                roast_role_id = excluded.roast_role_id,
                last_weekly_key = excluded.last_weekly_key,
                last_monthly_key = excluded.last_monthly_key,
                last_annual_key = excluded.last_annual_key,
                updated_at = excluded.updated_at
            """,
            (guild_id, new_channel, new_role, new_weekly, new_monthly, new_annual, updated_at),
        )
        return {
            "guild_id": guild_id,
            "channel_id": new_channel,
            "roast_role_id": new_role,
            "last_weekly_key": new_weekly,
            "last_monthly_key": new_monthly,
            "last_annual_key": new_annual,
        }

    async def list_music_roast_configs(self) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT guild_id, channel_id, roast_role_id, last_weekly_key, last_monthly_key, last_annual_key
            FROM music_roast_config
            WHERE channel_id IS NOT NULL
            """
        )
        return [
            {
                "guild_id": int(r["guild_id"]),
                "channel_id": int(r["channel_id"]),
                "roast_role_id": int(r["roast_role_id"]) if r["roast_role_id"] is not None else None,
                "last_weekly_key": str(r["last_weekly_key"]) if r["last_weekly_key"] is not None else None,
                "last_monthly_key": str(r["last_monthly_key"]) if r["last_monthly_key"] is not None else None,
                "last_annual_key": str(r["last_annual_key"]) if r["last_annual_key"] is not None else None,
            }
            for r in rows
        ]

    async def upsert_music_snapshot(
        self,
        guild_id: int,
        user_id: int,
        period_type: str,
        period_key: str,
        top_artists: list[dict[str, Any]],
        top_tracks: list[dict[str, Any]],
        total_plays: int,
        created_at: str,
    ) -> None:
        await self.execute(
            """
            INSERT INTO music_snapshots (
                guild_id, user_id, period_type, period_key,
                top_artists_json, top_tracks_json, total_plays, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, period_type, period_key) DO UPDATE SET
                top_artists_json = excluded.top_artists_json,
                top_tracks_json = excluded.top_tracks_json,
                total_plays = excluded.total_plays,
                created_at = excluded.created_at
            """,
            (
                guild_id,
                user_id,
                period_type,
                period_key,
                json.dumps(top_artists, ensure_ascii=False),
                json.dumps(top_tracks, ensure_ascii=False),
                int(total_plays),
                created_at,
            ),
        )

    async def list_music_snapshots(
        self,
        guild_id: int,
        *,
        period_type: str | None = None,
        since_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [guild_id]
        if period_type is not None:
            clauses.append("period_type = ?")
            params.append(period_type)
        if since_iso is not None:
            clauses.append("created_at >= ?")
            params.append(since_iso)
        where_sql = " AND ".join(clauses)
        rows = await self.fetchall(
            f"""
            SELECT id, guild_id, user_id, period_type, period_key,
                   top_artists_json, top_tracks_json, total_plays, created_at
            FROM music_snapshots
            WHERE {where_sql}
            ORDER BY created_at ASC, id ASC
            """,
            tuple(params),
        )
        result: list[dict[str, Any]] = []
        for r in rows:
            result.append(
                {
                    "id": int(r["id"]),
                    "guild_id": int(r["guild_id"]),
                    "user_id": int(r["user_id"]),
                    "period_type": str(r["period_type"]),
                    "period_key": str(r["period_key"]),
                    "top_artists": json.loads(str(r["top_artists_json"])) if r["top_artists_json"] else [],
                    "top_tracks": json.loads(str(r["top_tracks_json"])) if r["top_tracks_json"] else [],
                    "total_plays": int(r["total_plays"]),
                    "created_at": str(r["created_at"]),
                }
            )
        return result

    async def upsert_roast_result(
        self,
        guild_id: int,
        user_id: int,
        display_name: str,
        category: str,
        period_type: str,
        period_key: str,
        month: int,
        year: int,
        votes: int,
        created_at: str,
    ) -> None:
        await self.execute(
            """
            INSERT INTO roast_results (
                guild_id, user_id, display_name, category,
                period_type, period_key, month, year, votes, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, category, period_type, period_key) DO UPDATE SET
                user_id = excluded.user_id,
                display_name = excluded.display_name,
                month = excluded.month,
                year = excluded.year,
                votes = excluded.votes,
                created_at = excluded.created_at
            """,
            (
                guild_id,
                user_id,
                display_name.strip(),
                category,
                period_type,
                period_key,
                int(month),
                int(year),
                int(votes),
                created_at,
            ),
        )

    async def list_roast_results(
        self,
        guild_id: int,
        *,
        year: int | None = None,
        period_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [guild_id]
        if year is not None:
            clauses.append("year = ?")
            params.append(int(year))
        if period_type is not None:
            clauses.append("period_type = ?")
            params.append(period_type)
        where_sql = " AND ".join(clauses)
        rows = await self.fetchall(
            f"""
            SELECT id, guild_id, user_id, display_name, category,
                   period_type, period_key, month, year, votes, created_at
            FROM roast_results
            WHERE {where_sql}
            ORDER BY year DESC, month DESC, period_key DESC, category ASC
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    async def replace_roast_awards(
        self,
        guild_id: int,
        period_type: str,
        period_key: str,
        awards: list[dict[str, Any]],
        created_at: str,
    ) -> int:
        """Reemplaza atómicamente los premios de un periodo específico para evitar duplicados al re-ejecutar."""
        conn = self._require_conn()
        async with self._write_lock:
            await conn.execute(
                """
                DELETE FROM roast_awards
                WHERE guild_id = ? AND period_type = ? AND period_key = ?
                """,
                (guild_id, period_type, period_key),
            )
            rows_to_insert = [
                (
                    guild_id,
                    int(a["user_id"]),
                    str(a["display_name"]).strip(),
                    period_type,
                    period_key,
                    str(a["category_name"]).strip(),
                    str(a["reason"]).strip(),
                    created_at,
                )
                for a in awards
            ]
            if rows_to_insert:
                await conn.executemany(
                    """
                    INSERT INTO roast_awards (
                        guild_id, user_id, display_name, period_type,
                        period_key, category_name, reason, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )
            await conn.commit()
            return len(rows_to_insert)

    async def list_roast_awards(
        self,
        guild_id: int,
        *,
        user_id: int | None = None,
        year: int | None = None,
        period_type: str | None = None,
        exclude_period_type: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [guild_id]
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(int(user_id))
        if year is not None:
            clauses.append("period_key LIKE ?")
            params.append(f"{int(year)}%")
        if period_type is not None:
            clauses.append("period_type = ?")
            params.append(period_type)
        if exclude_period_type is not None:
            clauses.append("period_type != ?")
            params.append(exclude_period_type)
        where_sql = " AND ".join(clauses)
        rows = await self.fetchall(
            f"""
            SELECT id, guild_id, user_id, display_name, period_type,
                   period_key, category_name, reason, created_at
            FROM roast_awards
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Helpers de Leaderboard y Duelos Externos (Juegos)
    # ------------------------------------------------------------------

    @staticmethod
    def _merge_game_metrics(existing: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
        merged: dict[str, Any] = dict(existing or {})
        for key, value in (delta or {}).items():
            if value is None:
                continue
            if key.startswith(("sum_", "count_", "rounds_", "matches_")):
                prev = merged.get(key, 0)
                if isinstance(prev, float) or isinstance(value, float):
                    merged[key] = round(float(prev) + float(value), 4)
                else:
                    merged[key] = int(prev) + int(value)
            elif key.startswith("max_"):
                prev = merged.get(key)
                if prev is None:
                    merged[key] = value
                else:
                    merged[key] = max(float(prev), float(value)) if (isinstance(prev, float) or isinstance(value, float)) else max(int(prev), int(value))
            else:
                merged[key] = value
        return merged

    async def record_game_match(
        self,
        guild_id: int,
        game: str,
        p1_id: int,
        p1_name: str,
        p2_id: int,
        p2_name: str,
        *,
        winner_id: int | None,
        is_draw: bool = False,
        external_match_id: str | None = None,
        summary: str = "",
        p1_metrics: dict[str, Any] | None = None,
        p2_metrics: dict[str, Any] | None = None,
        created_at: str,
    ) -> bool:
        """Registra una partida y actualiza stats/rachas/métricas de ambos jugadores atómicamente."""
        conn = self._require_conn()
        ext_id = external_match_id.strip() if external_match_id else None
        async with self._write_lock:
            if ext_id is not None:
                async with conn.execute(
                    """
                    SELECT 1 FROM game_matches
                    WHERE guild_id = ? AND game = ? AND external_match_id = ?
                    LIMIT 1
                    """,
                    (guild_id, game, ext_id),
                ) as cursor:
                    if await cursor.fetchone() is not None:
                        return False

            await conn.execute(
                """
                INSERT INTO game_matches (
                    guild_id, game, p1_id, p1_name, p2_id, p2_name,
                    winner_id, is_draw, external_match_id, summary, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    game,
                    int(p1_id),
                    p1_name.strip(),
                    int(p2_id),
                    p2_name.strip(),
                    int(winner_id) if winner_id is not None else None,
                    1 if is_draw else 0,
                    ext_id,
                    summary[:300],
                    created_at,
                ),
            )

            players_info = (
                (int(p1_id), p1_name.strip(), p1_metrics or {}),
                (int(p2_id), p2_name.strip(), p2_metrics or {}),
            )
            for uid, uname, metrics_delta in players_info:
                async with conn.execute(
                    """
                    SELECT wins, losses, draws, current_streak, best_streak, metrics_json
                    FROM game_player_stats
                    WHERE guild_id = ? AND user_id = ? AND game = ?
                    """,
                    (guild_id, uid, game),
                ) as cursor:
                    row = await cursor.fetchone()

                if row is None:
                    wins = losses = draws = cur_streak = best_streak = 0
                    existing_metrics: dict[str, Any] = {}
                else:
                    wins = int(row["wins"])
                    losses = int(row["losses"])
                    draws = int(row["draws"])
                    cur_streak = int(row["current_streak"])
                    best_streak = int(row["best_streak"])
                    existing_metrics = json.loads(str(row["metrics_json"])) if row["metrics_json"] else {}

                if is_draw:
                    draws += 1
                    cur_streak = 0
                elif winner_id is not None and uid == int(winner_id):
                    wins += 1
                    cur_streak += 1
                    best_streak = max(best_streak, cur_streak)
                else:
                    losses += 1
                    cur_streak = 0

                merged_metrics = self._merge_game_metrics(existing_metrics, metrics_delta)
                await conn.execute(
                    """
                    INSERT INTO game_player_stats (
                        guild_id, user_id, display_name, game,
                        wins, losses, draws, current_streak, best_streak, metrics_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, game) DO UPDATE SET
                        display_name = excluded.display_name,
                        wins = excluded.wins,
                        losses = excluded.losses,
                        draws = excluded.draws,
                        current_streak = excluded.current_streak,
                        best_streak = excluded.best_streak,
                        metrics_json = excluded.metrics_json,
                        updated_at = excluded.updated_at
                    """,
                    (
                        guild_id,
                        uid,
                        uname,
                        game,
                        wins,
                        losses,
                        draws,
                        cur_streak,
                        best_streak,
                        json.dumps(merged_metrics, ensure_ascii=False),
                        created_at,
                    ),
                )

            await conn.commit()
            return True

    async def get_leaderboard(
        self,
        guild_id: int,
        *,
        game: str | None = None,
        limit: int = 15,
    ) -> list[dict[str, Any]]:
        if game is not None:
            rows = await self.fetchall(
                """
                SELECT user_id, display_name, game, wins, losses, draws,
                       current_streak, best_streak, metrics_json, updated_at
                FROM game_player_stats
                WHERE guild_id = ? AND game = ?
                ORDER BY wins DESC, best_streak DESC, losses ASC, display_name COLLATE NOCASE ASC
                LIMIT ?
                """,
                (guild_id, game, int(limit)),
            )
            return [
                {
                    "user_id": int(r["user_id"]),
                    "display_name": str(r["display_name"]),
                    "game": str(r["game"]),
                    "wins": int(r["wins"]),
                    "losses": int(r["losses"]),
                    "draws": int(r["draws"]),
                    "current_streak": int(r["current_streak"]),
                    "best_streak": int(r["best_streak"]),
                    "metrics": json.loads(str(r["metrics_json"])) if r["metrics_json"] else {},
                }
                for r in rows
            ]

        rows = await self.fetchall(
            """
            SELECT user_id,
                   MAX(display_name) AS display_name,
                   SUM(wins) AS wins,
                   SUM(losses) AS losses,
                   SUM(draws) AS draws,
                   MAX(best_streak) AS best_streak
            FROM game_player_stats
            WHERE guild_id = ?
            GROUP BY user_id
            ORDER BY wins DESC, best_streak DESC, losses ASC, display_name COLLATE NOCASE ASC
            LIMIT ?
            """,
            (guild_id, int(limit)),
        )
        return [
            {
                "user_id": int(r["user_id"]),
                "display_name": str(r["display_name"]),
                "game": None,
                "wins": int(r["wins"]),
                "losses": int(r["losses"]),
                "draws": int(r["draws"]),
                "current_streak": 0,
                "best_streak": int(r["best_streak"]),
                "metrics": {},
            }
            for r in rows
        ]

    async def get_player_game_stats(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        rows = await self.fetchall(
            """
            SELECT user_id, display_name, game, wins, losses, draws,
                   current_streak, best_streak, metrics_json, updated_at
            FROM game_player_stats
            WHERE guild_id = ? AND user_id = ?
            ORDER BY wins DESC, game ASC
            """,
            (guild_id, int(user_id)),
        )
        return [
            {
                "user_id": int(r["user_id"]),
                "display_name": str(r["display_name"]),
                "game": str(r["game"]),
                "wins": int(r["wins"]),
                "losses": int(r["losses"]),
                "draws": int(r["draws"]),
                "current_streak": int(r["current_streak"]),
                "best_streak": int(r["best_streak"]),
                "metrics": json.loads(str(r["metrics_json"])) if r["metrics_json"] else {},
            }
            for r in rows
        ]

    async def list_recent_matches(
        self,
        guild_id: int,
        *,
        user_id: int | None = None,
        game: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        clauses = ["guild_id = ?"]
        params: list[Any] = [guild_id]
        if user_id is not None:
            clauses.append("(p1_id = ? OR p2_id = ?)")
            params.extend([int(user_id), int(user_id)])
        if game is not None:
            clauses.append("game = ?")
            params.append(game)
        params.append(int(limit))
        where_sql = " AND ".join(clauses)
        rows = await self.fetchall(
            f"""
            SELECT id, guild_id, game, p1_id, p1_name, p2_id, p2_name,
                   winner_id, is_draw, external_match_id, summary, created_at
            FROM game_matches
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [dict(r) for r in rows]

    async def get_head_to_head(
        self,
        guild_id: int,
        user1_id: int,
        user2_id: int,
        *,
        game: str | None = None,
    ) -> dict[str, Any]:
        u1 = int(user1_id)
        u2 = int(user2_id)
        clauses = [
            "guild_id = ?",
            "((p1_id = ? AND p2_id = ?) OR (p1_id = ? AND p2_id = ?))",
        ]
        params: list[Any] = [guild_id, u1, u2, u2, u1]
        if game is not None:
            clauses.append("game = ?")
            params.append(game)
        where_sql = " AND ".join(clauses)
        rows = await self.fetchall(
            f"""
            SELECT id, game, p1_id, p1_name, p2_id, p2_name,
                   winner_id, is_draw, summary, created_at
            FROM game_matches
            WHERE {where_sql}
            ORDER BY created_at DESC, id DESC
            """,
            tuple(params),
        )
        u1_wins = u2_wins = draws = 0
        for r in rows:
            if int(r["is_draw"]):
                draws += 1
            elif r["winner_id"] is not None:
                wid = int(r["winner_id"])
                if wid == u1:
                    u1_wins += 1
                elif wid == u2:
                    u2_wins += 1
        return {
            "u1_wins": u1_wins,
            "u2_wins": u2_wins,
            "draws": draws,
            "total": len(rows),
            "recent": [dict(r) for r in rows[:5]],
        }

    async def set_game_external_link(
        self,
        guild_id: int,
        user_id: int,
        platform: str,
        username: str,
        updated_at: str,
    ) -> None:
        await self.execute(
            """
            INSERT INTO game_external_links (guild_id, user_id, platform, username, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, platform) DO UPDATE SET
                username = excluded.username,
                updated_at = excluded.updated_at
            """,
            (guild_id, int(user_id), platform.strip().lower(), username.strip(), updated_at),
        )

    async def get_game_external_links(self, guild_id: int, user_id: int) -> dict[str, str]:
        rows = await self.fetchall(
            """
            SELECT platform, username
            FROM game_external_links
            WHERE guild_id = ? AND user_id = ?
            """,
            (guild_id, int(user_id)),
        )
        return {str(r["platform"]): str(r["username"]) for r in rows}

    async def find_user_by_external_link(
        self,
        guild_id: int,
        platform: str,
        username: str,
    ) -> int | None:
        row = await self.fetchone(
            """
            SELECT user_id
            FROM game_external_links
            WHERE guild_id = ? AND platform = ? AND username = ? COLLATE NOCASE
            LIMIT 1
            """,
            (guild_id, platform.strip().lower(), username.strip()),
        )
        return int(row["user_id"]) if row is not None else None
