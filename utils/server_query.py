from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

SERVER_TYPE_LABELS: dict[str, str] = {
    "mc_java": "Minecraft Java",
    "mc_bedrock": "Minecraft Bedrock",
    "a2s": "Source / Steam (A2S)",
}
DEFAULT_PORTS: dict[str, int] = {
    "mc_java": 25565,
    "mc_bedrock": 19132,
    "a2s": 27015,
}
_MC_FORMAT_CODE_RE = re.compile(r"§[0-9a-fk-or]", re.IGNORECASE)
_HIDDEN_PLAYER_NAMES = {"anonymous player", "anonymous", ""}


def clean_motd(text: str) -> str:
    cleaned = _MC_FORMAT_CODE_RE.sub("", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:160]


def parse_host_port(address: str, default_port: int) -> tuple[str, int]:
    """Parsea host, host:puerto o [ipv6]:puerto validando rango de puerto."""
    raw = (address or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError("Dirección vacía o con espacios.")

    host: str
    port_str: str | None = None

    if raw.startswith("["):
        end_idx = raw.find("]")
        if end_idx == -1:
            raise ValueError("Dirección IPv6 inválida (falta ']').")
        host = raw[1:end_idx].strip()
        rest = raw[end_idx + 1 :].strip()
        if rest:
            if not rest.startswith(":"):
                raise ValueError("Formato IPv6 inválido. Usa [ipv6]:puerto.")
            port_str = rest[1:]
    elif raw.count(":") == 1:
        host, port_str = raw.split(":", 1)
        host = host.strip()
    else:
        host = raw

    if not host:
        raise ValueError("Host vacío.")

    if port_str is None or port_str == "":
        port = default_port
    else:
        if not port_str.isdigit():
            raise ValueError(f"Puerto inválido: {port_str!r}.")
        port = int(port_str)

    if not (1 <= port <= 65535):
        raise ValueError(f"Puerto fuera de rango (1–65535): {port}.")

    return host, port


@dataclass(slots=True)
class ServerSnapshot:
    online: bool
    players_online: int = 0
    players_max: int = 0
    player_names: tuple[str, ...] = ()
    player_list_supported: bool = False
    version: str = ""
    map_name: str = ""
    motd: str = ""
    latency_ms: int | None = None
    error: str = ""


def diff_snapshots(prev: ServerSnapshot | None, curr: ServerSnapshot) -> dict[str, Any]:
    """Compara snapshot anterior y actual para detectar cambios de estado y jugadores."""
    if prev is None:
        return {"state_changed": None, "joined": [], "left": []}

    if not prev.online and curr.online:
        return {"state_changed": "online", "joined": [], "left": []}
    if prev.online and not curr.online:
        return {"state_changed": "offline", "joined": [], "left": []}

    joined: list[str] = []
    left: list[str] = []
    if prev.online and curr.online and prev.player_list_supported and curr.player_list_supported:
        prev_set = set(prev.player_names)
        curr_set = set(curr.player_names)
        joined = sorted(curr_set - prev_set, key=str.lower)
        left = sorted(prev_set - curr_set, key=str.lower)

    return {"state_changed": None, "joined": joined, "left": left}


async def _query_mc_java(address: str, timeout: float) -> ServerSnapshot:
    from mcstatus import JavaServer

    server = await asyncio.wait_for(JavaServer.async_lookup(address), timeout=timeout)
    status = await asyncio.wait_for(server.async_status(), timeout=timeout)

    online_count = int(getattr(status.players, "online", 0) or 0)
    max_count = int(getattr(status.players, "max", 0) or 0)
    sample = getattr(status.players, "sample", None) or []
    names = sorted(
        {
            str(p.name).strip()
            for p in sample
            if getattr(p, "name", None) and str(p.name).strip().lower() not in _HIDDEN_PLAYER_NAMES
        },
        key=str.lower,
    )
    player_list_supported = (online_count == 0) or (len(names) == online_count)

    # Si el server no entrega la lista completa en status, intentar query GS4 brevemente.
    if online_count > 0 and not player_list_supported:
        try:
            q = await asyncio.wait_for(server.async_query(), timeout=1.5)
            q_names = sorted(
                {str(n).strip() for n in (q.players.names or []) if str(n).strip()},
                key=str.lower,
            )
            if q_names:
                names = q_names
                player_list_supported = True
        except Exception:
            pass

    motd_raw = ""
    desc = getattr(status, "motd", None)
    if desc is not None and hasattr(desc, "to_plain"):
        motd_raw = str(desc.to_plain())
    elif getattr(status, "description", None) is not None:
        motd_raw = str(status.description)

    version_name = str(getattr(status.version, "name", "") or "")
    latency = round(float(status.latency)) if getattr(status, "latency", None) is not None else None

    return ServerSnapshot(
        online=True,
        players_online=online_count,
        players_max=max_count,
        player_names=tuple(names),
        player_list_supported=player_list_supported,
        version=version_name[:60],
        motd=clean_motd(motd_raw),
        latency_ms=latency,
    )


async def _query_mc_bedrock(address: str, timeout: float) -> ServerSnapshot:
    from mcstatus import BedrockServer

    host, port = parse_host_port(address, DEFAULT_PORTS["mc_bedrock"])
    server = BedrockServer(host, port)
    status = await asyncio.wait_for(server.async_status(), timeout=timeout)

    online_count = int(getattr(status, "players_online", 0) or 0)
    max_count = int(getattr(status, "players_max", 0) or 0)
    if hasattr(status, "players") and status.players is not None:
        online_count = int(getattr(status.players, "online", online_count) or 0)
        max_count = int(getattr(status.players, "max", max_count) or 0)

    motd_raw = ""
    desc = getattr(status, "motd", None)
    if desc is not None and hasattr(desc, "to_plain"):
        motd_raw = str(desc.to_plain())

    version_name = ""
    if getattr(status, "version", None) is not None:
        version_name = str(getattr(status.version, "name", "") or "")

    map_name = str(getattr(status, "map_name", "") or "")
    latency = round(float(status.latency)) if getattr(status, "latency", None) is not None else None

    return ServerSnapshot(
        online=True,
        players_online=online_count,
        players_max=max_count,
        player_names=(),
        player_list_supported=False,
        version=version_name[:60],
        map_name=map_name[:60],
        motd=clean_motd(motd_raw),
        latency_ms=latency,
    )


async def _query_a2s(address: str, timeout: float) -> ServerSnapshot:
    import a2s

    host, port = parse_host_port(address, DEFAULT_PORTS["a2s"])
    info = await a2s.ainfo((host, port), timeout=timeout)

    online_count = int(getattr(info, "player_count", 0) or 0)
    max_count = int(getattr(info, "max_players", 0) or 0)
    names: list[str] = []
    player_list_supported = False
    try:
        players = await a2s.aplayers((host, port), timeout=min(timeout, 3.0))
        names = sorted(
            {
                str(p.name).strip()
                for p in players
                if getattr(p, "name", None) and str(p.name).strip()
            },
            key=str.lower,
        )
        player_list_supported = True
    except Exception:
        player_list_supported = online_count == 0

    latency = round(float(info.ping) * 1000) if getattr(info, "ping", None) is not None else None
    return ServerSnapshot(
        online=True,
        players_online=online_count,
        players_max=max_count,
        player_names=tuple(names),
        player_list_supported=player_list_supported,
        version=str(getattr(info, "version", "") or "")[:60],
        map_name=str(getattr(info, "map_name", "") or "")[:60],
        motd=clean_motd(str(getattr(info, "server_name", "") or "")),
        latency_ms=latency,
    )


async def query_server(
    address: str,
    server_type: str,
    *,
    timeout: float = 5.0,
) -> ServerSnapshot:
    """Consulta un servidor de juegos sin instalar agentes. Nunca lanza excepciones de red."""
    try:
        if server_type == "mc_java":
            return await _query_mc_java(address, timeout)
        if server_type == "mc_bedrock":
            return await _query_mc_bedrock(address, timeout)
        if server_type == "a2s":
            return await _query_a2s(address, timeout)
        return ServerSnapshot(online=False, error=f"Tipo desconocido: {server_type}")
    except Exception as exc:
        err_name = type(exc).__name__
        err_msg = str(exc).strip() or err_name
        return ServerSnapshot(online=False, error=f"{err_name}: {err_msg}"[:160])
