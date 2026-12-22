from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import aiosqlite

logger = logging.getLogger(__name__)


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
