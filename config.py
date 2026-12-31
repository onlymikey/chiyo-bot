from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

BotRole = Literal["primary", "secondary"]


def _first_env(*names: str, default: str = "") -> str:
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip() != "":
            return value.strip()
    return default


def _parse_optional_int(value: str) -> int | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    return int(cleaned)


@dataclass(frozen=True)
class Settings:
    bot_role: BotRole
    discord_token_chiyo: str
    discord_token_osaka: str
    guild_id: int | None
    timezone_name: str
    tz: ZoneInfo
    db_path: Path
    tts_cache_dir: Path
    lavalink_host: str
    lavalink_port: int
    lavalink_password: str
    music_default_volume: int
    music_inactivity_seconds: int
    tts_default_voice: str
    tts_max_chars: int
    tts_max_queue_size: int
    tts_duck_factor: float
    tts_inactivity_seconds: int
    tts_osaka_idle_seconds: int
    tts_speaker_repeat_threshold: int
    server_monitor_interval_seconds: int
    server_query_timeout_seconds: float
    calendar_daily_hour: int
    calendar_daily_minute: int
    lab_health_url: str
    lab_alerts_interval_seconds: int
    lab_power_grace_seconds: int
    lab_guardian_url: str
    lab_guardian_token: str
    lab_external_guardian: bool
    lastfm_api_key: str
    lichess_api_token: str
    watchparty_internal_url: str
    watchparty_internal_secret: str
    discord_client_id: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str

    @classmethod
    def from_env(cls) -> Settings:
        raw_role = os.getenv("BOT_ROLE", "primary").strip().lower()
        if raw_role not in ("primary", "secondary"):
            raise ValueError(
                f"BOT_ROLE inválido: {raw_role!r}. Usa 'primary' o 'secondary'."
            )

        timezone_name = os.getenv("TIMEZONE", "America/Mexico_City").strip() or "America/Mexico_City"
        tz = ZoneInfo(timezone_name)

        return cls(
            bot_role=raw_role,  # type: ignore[arg-type]
            discord_token_chiyo=_first_env("DISCORD_TOKEN_CHIYO", "CHIYO_BOT_TOKEN"),
            discord_token_osaka=_first_env("DISCORD_TOKEN_OSAKA", "OSAKA_BOT_TOKEN"),
            guild_id=_parse_optional_int(os.getenv("GUILD_ID", "")),
            timezone_name=timezone_name,
            tz=tz,
            db_path=Path(os.getenv("DB_PATH", "data/chiyo.db").strip()),
            tts_cache_dir=Path(os.getenv("TTS_CACHE_DIR", "data/tts_cache").strip()),
            lavalink_host=os.getenv("LAVALINK_HOST", "lavalink").strip(),
            lavalink_port=int(os.getenv("LAVALINK_PORT", "2333").strip()),
            lavalink_password=os.getenv("LAVALINK_PASSWORD", "chiyo_internal_lavalink_pass").strip(),
            music_default_volume=max(
                0, min(100, int(os.getenv("MUSIC_DEFAULT_VOLUME", "80").strip()))
            ),
            music_inactivity_seconds=max(
                30, int(os.getenv("MUSIC_INACTIVITY_SECONDS", "180").strip())
            ),
            tts_default_voice=os.getenv("TTS_DEFAULT_VOICE", "es-MX-DaliaNeural").strip()
            or "es-MX-DaliaNeural",
            tts_max_chars=max(
                50, min(2000, int(os.getenv("TTS_MAX_CHARS", "500").strip()))
            ),
            tts_max_queue_size=max(
                1, min(50, int(os.getenv("TTS_MAX_QUEUE_SIZE", "5").strip()))
            ),
            tts_duck_factor=max(
                0.05, min(0.8, float(os.getenv("TTS_DUCK_FACTOR", "0.25").strip()))
            ),
            tts_inactivity_seconds=max(
                60, int(os.getenv("TTS_INACTIVITY_SECONDS", "900").strip())
            ),
            tts_osaka_idle_seconds=max(
                30, int(os.getenv("TTS_OSAKA_IDLE_SECONDS", "900").strip())
            ),
            tts_speaker_repeat_threshold=max(
                1, min(20, int(os.getenv("TTS_SPEAKER_REPEAT_THRESHOLD", "4").strip()))
            ),
            server_monitor_interval_seconds=max(
                15, min(600, int(os.getenv("SERVER_MONITOR_INTERVAL_SECONDS", "45").strip()))
            ),
            server_query_timeout_seconds=max(
                1.5, min(15.0, float(os.getenv("SERVER_QUERY_TIMEOUT_SECONDS", "5.0").strip()))
            ),
            calendar_daily_hour=max(
                0, min(23, int(os.getenv("CALENDAR_DAILY_HOUR", "9").strip()))
            ),
            calendar_daily_minute=max(
                0, min(59, int(os.getenv("CALENDAR_DAILY_MINUTE", "0").strip()))
            ),
            lab_health_url=os.getenv(
                "LAB_HEALTH_URL", "http://host.docker.internal:3005"
            ).strip(),
            lab_alerts_interval_seconds=max(
                15, min(300, int(os.getenv("LAB_ALERTS_INTERVAL_SECONDS", "30").strip()))
            ),
            lab_power_grace_seconds=max(
                30, min(900, int(os.getenv("LAB_POWER_GRACE_SECONDS", "180").strip()))
            ),
            lab_guardian_url=os.getenv("LAB_GUARDIAN_URL", "").strip(),
            lab_guardian_token=os.getenv("LAB_GUARDIAN_TOKEN", "").strip(),
            lab_external_guardian=os.getenv("LAB_EXTERNAL_GUARDIAN", "false").strip().lower()
            in ("1", "true", "yes"),
            lastfm_api_key=os.getenv("LASTFM_API_KEY", "").strip(),
            lichess_api_token=os.getenv("LICHESS_API_TOKEN", "").strip(),
            watchparty_internal_url=os.getenv(
                "WATCHPARTY_INTERNAL_URL",
                "http://watchparty:8080",
            ).strip(),
            watchparty_internal_secret=os.getenv("WATCHPARTY_INTERNAL_SECRET", "").strip(),
            discord_client_id=os.getenv("DISCORD_CLIENT_ID", "").strip(),
            llm_base_url=os.getenv(
                "LLM_BASE_URL",
                "https://generativelanguage.googleapis.com/v1beta/openai/",
            ).strip(),
            llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
            llm_model=os.getenv("LLM_MODEL", "gemini-3.8-flash").strip(),
        )

    @property
    def is_primary(self) -> bool:
        return self.bot_role == "primary"

    @property
    def is_secondary(self) -> bool:
        return self.bot_role == "secondary"

    @property
    def bot_name(self) -> str:
        return "Chiyo-Chan" if self.is_primary else "Osaka"

    @property
    def active_discord_token(self) -> str:
        if self.is_primary:
            if not self.discord_token_chiyo:
                raise ValueError(
                    "Falta DISCORD_TOKEN_CHIYO (o fallback CHIYO_BOT_TOKEN) en el entorno."
                )
            return self.discord_token_chiyo
        if not self.discord_token_osaka:
            raise ValueError(
                "Falta DISCORD_TOKEN_OSAKA (o fallback OSAKA_BOT_TOKEN) en el entorno."
            )
        return self.discord_token_osaka

    @property
    def lavalink_uri(self) -> str:
        return f"http://{self.lavalink_host}:{self.lavalink_port}"

    def now(self) -> datetime:
        return datetime.now(self.tz)


settings = Settings.from_env()
