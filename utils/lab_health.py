from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PublicServiceStatus:
    key: str
    name: str
    group: str
    online: bool


@dataclass(frozen=True)
class LabPublicStatus:
    timestamp: str
    ac_online: bool | None
    on_battery: bool
    media_ready: bool
    services: list[PublicServiceStatus] = field(default_factory=list)


def parse_public_status(data: dict[str, Any]) -> LabPublicStatus:
    """Parsea el payload sanitizado de GET /api/public-status."""
    power = data.get("power") if isinstance(data.get("power"), dict) else {}
    storage = data.get("storage") if isinstance(data.get("storage"), dict) else {}
    raw_services = data.get("services") if isinstance(data.get("services"), list) else []

    ac_raw = power.get("acOnline")
    ac_online: bool | None = ac_raw if isinstance(ac_raw, bool) else None
    on_battery = bool(power.get("onBattery")) or (ac_online is False)
    media_ready = bool(storage.get("mediaReady", True))

    services: list[PublicServiceStatus] = []
    for item in raw_services:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        name = str(item.get("name") or key).strip()
        group = str(item.get("group") or "Otros").strip()
        if not key:
            continue
        services.append(
            PublicServiceStatus(
                key=key,
                name=name,
                group=group,
                online=bool(item.get("online")),
            )
        )

    return LabPublicStatus(
        timestamp=str(data.get("timestamp") or ""),
        ac_online=ac_online,
        on_battery=on_battery,
        media_ready=media_ready,
        services=services,
    )


class LabHealthClient:
    """Cliente HTTP ligero con caché para consultar /api/public-status de thelab-health."""

    def __init__(
        self,
        base_url: str,
        *,
        cache_ttl: float = 10.0,
        timeout: float = 2.5,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.cache_ttl = cache_ttl
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None
        self._cached: LabPublicStatus | None = None
        self._cached_at: float = 0.0

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout)
            )
        return self._session

    async def fetch(self, *, force: bool = False) -> LabPublicStatus | None:
        if not self.base_url:
            return None

        now = time.monotonic()
        if not force and self._cached is not None and (now - self._cached_at) < self.cache_ttl:
            return self._cached

        url = f"{self.base_url}/api/public-status"
        if force:
            url += "?refresh=1"

        try:
            session = self._get_session()
            async with session.get(url) as resp:
                if resp.status != 200:
                    logger.debug("thelab-health devolvió HTTP %s en %s", resp.status, url)
                    return None
                data = await resp.json()
                if not isinstance(data, dict):
                    return None
                parsed = parse_public_status(data)
                self._cached = parsed
                self._cached_at = time.monotonic()
                return parsed
        except Exception as exc:
            logger.debug("No se pudo consultar thelab-health (%s): %s", url, exc)
            return None

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None
