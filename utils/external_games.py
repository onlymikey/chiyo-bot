from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import defaultdict
from typing import Any

logger = logging.getLogger(__name__)

MAX_TTRM_BYTES = 10 * 1024 * 1024  # 10 MB

GAME_META: dict[str, dict[str, str]] = {
    "ppt": {"name": "Piedra, Papel o Tijera", "emoji": "✊"},
    "gato": {"name": "Gato (Tic-Tac-Toe)", "emoji": "⭕"},
    "conecta4": {"name": "Conecta 4", "emoji": "🔴"},
    "ajedrez": {"name": "Ajedrez (Lichess)", "emoji": "♟️"},
    "pokemon": {"name": "Pokémon Showdown", "emoji": "⚡"},
    "tetrio": {"name": "TETR.IO", "emoji": "🧱"},
}

PLATFORM_META: dict[str, str] = {
    "lichess": "Lichess",
    "showdown": "Pokémon Showdown",
    "tetrio": "TETR.IO",
}

LICHESS_API_BASE = "https://lichess.org"
SHOWDOWN_REPLAY_BASE = "https://replay.pokemonshowdown.com"

_LICHESS_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.)?lichess\.org/([A-Za-z0-9]{8})(?:[A-Za-z0-9]{4})?(?:[/?#]|$)",
    re.IGNORECASE,
)
_LICHESS_ID_RE = re.compile(r"^[A-Za-z0-9]{8}$")

_SHOWDOWN_URL_RE = re.compile(
    r"(?:https?://)?replay\.pokemonshowdown\.com/([A-Za-z0-9-]+)(?:\.(?:json|log))?(?:[?#]|$)",
    re.IGNORECASE,
)
_SHOWDOWN_ID_RE = re.compile(r"^[A-Za-z0-9]+-\d+(?:-[A-Za-z0-9]+)?$", re.IGNORECASE)
_SHOWDOWN_TURN_RE = re.compile(r"^\|turn\|(\d+)\s*$", re.MULTILINE)
_SHOWDOWN_WIN_RE = re.compile(r"^\|win\|(.+?)\s*$", re.MULTILINE)
_SHOWDOWN_TIE_RE = re.compile(r"^\|tie\s*$", re.MULTILINE)

LICHESS_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "mate",
        "resign",
        "stalemate",
        "timeout",
        "draw",
        "outoftime",
        "cheat",
        "noStart",
        "unknownFinish",
        "variantEnd",
        "aborted",
    }
)


class ExternalGameError(Exception):
    """Error amigable al consultar o validar partidas externas."""


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ======================================================================
# Lichess helpers
# ======================================================================


def extract_lichess_game_id(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if _LICHESS_ID_RE.match(text):
        return text
    match = _LICHESS_URL_RE.search(text)
    if match:
        return match.group(1)
    return None


# ======================================================================
# Pokémon Showdown helpers
# ======================================================================


def extract_showdown_replay_id(raw: str) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    match = _SHOWDOWN_URL_RE.search(text)
    if match:
        return match.group(1)
    if _SHOWDOWN_ID_RE.match(text):
        return text
    return None


def parse_showdown_replay(data: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ExternalGameError("Respuesta inválida del replay de Pokémon Showdown.")

    replay_id = str(data.get("id") or "").strip()
    if not replay_id:
        raise ExternalGameError("El replay de Pokémon Showdown no contiene un ID válido.")

    log_text = str(data.get("log") or "")
    players_raw = data.get("players") or []
    players = [str(p).strip() for p in players_raw if str(p).strip()]
    if len(players) < 2:
        for key in ("p1", "p2"):
            val = str(data.get(key) or "").strip()
            if val and val not in players:
                players.append(val)

    winner = str(data.get("winner") or "").strip() or None
    if winner is None:
        win_match = _SHOWDOWN_WIN_RE.search(log_text)
        if win_match:
            winner = win_match.group(1).strip()

    is_tie = bool(_SHOWDOWN_TIE_RE.search(log_text)) and winner is None

    turns = 0
    for m in _SHOWDOWN_TURN_RE.finditer(log_text):
        t = _safe_int(m.group(1))
        if t > turns:
            turns = t

    fmt = str(data.get("format") or data.get("formatid") or "").strip() or "Showdown"
    return {
        "replay_id": replay_id,
        "format": fmt,
        "players": players[:2],
        "winner": winner,
        "is_tie": is_tie,
        "turns": turns,
        "url": f"{SHOWDOWN_REPLAY_BASE}/{replay_id}",
    }


# ======================================================================
# TETR.IO (.ttrm) replay helpers
# ======================================================================


def _extract_ttrm_player_metrics(entry: dict[str, Any]) -> dict[str, Any]:
    """Extrae wins/apm/pps/vs/garbage desde distintos formatos de TETR.IO."""
    stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
    points = entry.get("points") if isinstance(entry.get("points"), dict) else {}
    extra = points.get("extra") if isinstance(points.get("extra"), dict) else {}
    garbage = stats.get("garbage") if isinstance(stats.get("garbage"), dict) else {}

    apm = _safe_float(
        entry.get("apm")
        if entry.get("apm") is not None
        else stats.get("apm", points.get("secondary", 0.0))
    )
    pps = _safe_float(
        entry.get("pps")
        if entry.get("pps") is not None
        else stats.get("pps", points.get("tertiary", 0.0))
    )
    vs = _safe_float(
        entry.get("vs")
        if entry.get("vs") is not None
        else (
            entry.get("vsscore")
            if entry.get("vsscore") is not None
            else stats.get("vsscore", extra.get("vs", 0.0))
        )
    )
    wins = _safe_int(entry.get("wins", points.get("primary", 0)))
    garbage_sent = _safe_int(garbage.get("sent", stats.get("attack", 0)))
    return {
        "wins": wins,
        "apm": round(apm, 2),
        "pps": round(pps, 2),
        "vs": round(vs, 2),
        "garbage_sent": garbage_sent,
    }


def _parse_ttrm_leaderboard(board: list[Any]) -> list[dict[str, Any]]:
    players: list[dict[str, Any]] = []
    for item in board:
        if not isinstance(item, dict):
            continue
        user_obj = item.get("user") if isinstance(item.get("user"), dict) else {}
        username = str(
            item.get("username")
            or user_obj.get("username")
            or item.get("name")
            or ""
        ).strip()
        if not username:
            continue
        metrics = _extract_ttrm_player_metrics(item)
        # Si v2 guarda el agregado en "stats", preferir wins desde item["wins"].
        if item.get("wins") is not None:
            metrics["wins"] = _safe_int(item.get("wins"))
        players.append({"username": username, **metrics})
    return players


def _parse_ttrm_rounds(rounds: list[Any], users_map: dict[str, Any]) -> list[dict[str, Any]]:
    wins_by_id: dict[str, int] = defaultdict(int)
    apms: dict[str, list[float]] = defaultdict(list)
    ppss: dict[str, list[float]] = defaultdict(list)
    vss: dict[str, list[float]] = defaultdict(list)
    garbage_by_id: dict[str, int] = defaultdict(int)
    names_by_id: dict[str, str] = {}

    if isinstance(users_map, dict):
        for uid, uobj in users_map.items():
            if isinstance(uobj, dict):
                names_by_id[str(uid)] = str(uobj.get("username") or uid).strip()
    elif isinstance(users_map, list):
        for uobj in users_map:
            if isinstance(uobj, dict) and uobj.get("_id"):
                names_by_id[str(uobj["_id"])] = str(uobj.get("username") or uobj["_id"]).strip()

    for rnd in rounds:
        if not isinstance(rnd, dict):
            continue
        winner_id = rnd.get("winner")
        if winner_id is not None:
            wid = str(winner_id).strip()
            if wid:
                wins_by_id[wid] += 1
        board = rnd.get("board")
        if isinstance(board, dict):
            for uid, pdata in board.items():
                if not isinstance(pdata, dict):
                    continue
                suid = str(uid)
                if suid not in names_by_id:
                    uobj = pdata.get("user") if isinstance(pdata.get("user"), dict) else {}
                    names_by_id[suid] = str(uobj.get("username") or suid).strip()
                m = _extract_ttrm_player_metrics(pdata)
                if m["apm"] > 0:
                    apms[suid].append(m["apm"])
                if m["pps"] > 0:
                    ppss[suid].append(m["pps"])
                if m["vs"] > 0:
                    vss[suid].append(m["vs"])
                garbage_by_id[suid] += m["garbage_sent"]
        elif isinstance(board, list):
            for pdata in board:
                if not isinstance(pdata, dict):
                    continue
                uobj = pdata.get("user") if isinstance(pdata.get("user"), dict) else {}
                suid = str(pdata.get("id") or uobj.get("_id") or pdata.get("username") or uobj.get("username") or "").strip()
                if not suid:
                    continue
                if suid not in names_by_id:
                    names_by_id[suid] = str(pdata.get("username") or uobj.get("username") or suid).strip()
                if pdata.get("active") is True or pdata.get("success") is True:
                    wins_by_id[suid] += 0
                m = _extract_ttrm_player_metrics(pdata)
                if m["apm"] > 0:
                    apms[suid].append(m["apm"])
                if m["pps"] > 0:
                    ppss[suid].append(m["pps"])
                if m["vs"] > 0:
                    vss[suid].append(m["vs"])
                garbage_by_id[suid] += m["garbage_sent"]

    all_ids = list(dict.fromkeys([*names_by_id.keys(), *wins_by_id.keys(), *apms.keys()]))
    players: list[dict[str, Any]] = []
    for uid in all_ids:
        avg_apm = (sum(apms[uid]) / len(apms[uid])) if apms[uid] else 0.0
        avg_pps = (sum(ppss[uid]) / len(ppss[uid])) if ppss[uid] else 0.0
        avg_vs = (sum(vss[uid]) / len(vss[uid])) if vss[uid] else 0.0
        players.append(
            {
                "username": names_by_id.get(uid, uid),
                "wins": wins_by_id.get(uid, 0),
                "apm": round(avg_apm, 2),
                "pps": round(avg_pps, 2),
                "vs": round(avg_vs, 2),
                "garbage_sent": garbage_by_id.get(uid, 0),
            }
        )
    return players


def parse_ttrm_replay(raw_bytes: bytes) -> dict[str, Any]:
    """Parsea un archivo .ttrm de TETR.IO soportando esquemas v2, v1 (endcontext) y game.rounds."""
    if not raw_bytes:
        raise ExternalGameError("El archivo `.ttrm` está vacío.")
    if len(raw_bytes) > MAX_TTRM_BYTES:
        raise ExternalGameError("El archivo `.ttrm` excede el límite de 10 MB.")

    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise ExternalGameError(f"El archivo no es un `.ttrm` JSON válido: {exc}") from exc

    if not isinstance(data, dict):
        raise ExternalGameError("Estructura inválida en el archivo `.ttrm`.")

    replay_obj = data.get("replay") if isinstance(data.get("replay"), dict) else {}
    results_obj = data.get("results") if isinstance(data.get("results"), dict) else {}
    replay_results = replay_obj.get("results") if isinstance(replay_obj.get("results"), dict) else {}

    players: list[dict[str, Any]] = []
    rounds_count = 0

    # Layout 1: v2 (replay.results.leaderboard / results.leaderboard / leaderboard)
    lb_candidate = (
        replay_results.get("leaderboard")
        or results_obj.get("leaderboard")
        or data.get("leaderboard")
    )
    if isinstance(lb_candidate, list) and lb_candidate:
        players = _parse_ttrm_leaderboard(lb_candidate)

    # Layout 2: legacy v1 (endcontext)
    if len(players) < 2 and isinstance(data.get("endcontext"), list) and data["endcontext"]:
        players = _parse_ttrm_leaderboard(data["endcontext"])

    # Layout 3: round-based (game.rounds + users)
    game_obj = data.get("game") if isinstance(data.get("game"), dict) else {}
    rounds_list = (
        game_obj.get("rounds")
        or replay_obj.get("rounds")
        or data.get("rounds")
        or []
    )
    if isinstance(rounds_list, list):
        rounds_count = len(rounds_list)

    if len(players) < 2 and isinstance(rounds_list, list) and rounds_list:
        users_map = data.get("users") or replay_obj.get("users") or {}
        players = _parse_ttrm_rounds(rounds_list, users_map)

    if len(players) < 2:
        raise ExternalGameError(
            "No pude detectar al menos 2 jugadores en este `.ttrm`. Asegúrate de subir un replay multijugador válido."
        )

    players.sort(key=lambda p: (-_safe_int(p.get("wins")), -_safe_float(p.get("vs")), -_safe_float(p.get("apm"))))
    p1, p2 = players[0], players[1]
    if p1["wins"] > p2["wins"]:
        winner_username: str | None = p1["username"]
    else:
        winner_username = None

    if rounds_count == 0:
        rounds_count = sum(_safe_int(p.get("wins")) for p in players[:2])

    raw_id = (
        data.get("shortid")
        or data.get("id")
        or replay_obj.get("shortid")
        or replay_obj.get("id")
    )
    match_id = str(raw_id).strip() if raw_id else hashlib.sha256(raw_bytes).hexdigest()[:16]
    score_str = f"{p1['wins']}-{p2['wins']}"

    return {
        "match_id": match_id,
        "players": players,
        "winner_username": winner_username,
        "score_str": score_str,
        "rounds_count": rounds_count,
    }


def build_tetrio_metrics_delta(player_data: dict[str, Any], opponent_wins: int) -> dict[str, Any]:
    apm = round(_safe_float(player_data.get("apm")), 2)
    pps = round(_safe_float(player_data.get("pps")), 2)
    vs = round(_safe_float(player_data.get("vs")), 2)
    return {
        "matches_with_stats": 1,
        "sum_apm": apm,
        "max_apm": apm,
        "sum_pps": pps,
        "max_pps": pps,
        "sum_vs": vs,
        "max_vs": vs,
        "rounds_won": _safe_int(player_data.get("wins")),
        "rounds_lost": _safe_int(opponent_wins),
    }


def format_complex_metrics(game: str, metrics: dict[str, Any]) -> str:
    if not metrics:
        return ""
    if game == "tetrio":
        n = _safe_int(metrics.get("matches_with_stats"))
        if n <= 0:
            return ""
        avg_apm = _safe_float(metrics.get("sum_apm")) / n
        avg_pps = _safe_float(metrics.get("sum_pps")) / n
        avg_vs = _safe_float(metrics.get("sum_vs")) / n
        max_apm = _safe_float(metrics.get("max_apm"))
        max_pps = _safe_float(metrics.get("max_pps"))
        max_vs = _safe_float(metrics.get("max_vs"))
        rw = _safe_int(metrics.get("rounds_won"))
        rl = _safe_int(metrics.get("rounds_lost"))
        return (
            f"APM {avg_apm:.1f} (máx {max_apm:.1f}) • "
            f"PPS {avg_pps:.2f} (máx {max_pps:.2f}) • "
            f"VS {avg_vs:.1f} (máx {max_vs:.1f}) • Rondas {rw}-{rl}"
        )
    if game == "ajedrez":
        parts: list[str] = []
        n = _safe_int(metrics.get("matches_with_moves"))
        if n > 0:
            avg_moves = _safe_float(metrics.get("sum_moves")) / n
            parts.append(f"~{avg_moves:.1f} jugadas/partida")
        mates = _safe_int(metrics.get("count_mate"))
        resigns = _safe_int(metrics.get("count_resign"))
        timeouts = _safe_int(metrics.get("count_timeout"))
        if mates:
            parts.append(f"{mates} mate(s)")
        if resigns:
            parts.append(f"{resigns} rend.")
        if timeouts:
            parts.append(f"{timeouts} tiempo")
        return " • ".join(parts)
    if game == "pokemon":
        n = _safe_int(metrics.get("matches_with_turns"))
        if n > 0:
            avg_turns = _safe_float(metrics.get("sum_turns")) / n
            return f"~{avg_turns:.1f} turnos/batalla"
    return ""


# ======================================================================
# Clientes HTTP asíncronos (lazy aiohttp)
# ======================================================================


class LichessClient:
    def __init__(self, token: str = "") -> None:
        self.token = (token or "").strip()
        self._session: Any = None

    def _get_session(self) -> Any:
        if self._session is None or self._session.closed:
            import aiohttp

            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15.0),
                headers={"User-Agent": "ChiyoChanBot/1.0 (La Pinguina Discord)"},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def create_open_challenge(
        self,
        *,
        clock_limit: int = 300,
        clock_increment: int = 0,
    ) -> dict[str, Any]:
        session = self._get_session()
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        payload = {
            "rated": "false",
            "clock.limit": str(clock_limit),
            "clock.increment": str(clock_increment),
            "variant": "standard",
        }
        try:
            async with session.post(
                f"{LICHESS_API_BASE}/api/challenge/open",
                data=payload,
                headers=headers,
            ) as resp:
                if resp.status == 401:
                    raise ExternalGameError(
                        "Lichess pidió un token opcional para crear salas automáticas (`LICHESS_API_TOKEN` en `.env`). "
                        "También pueden crear una partida en lichess.org y pegar el link con **Verificar otro link**."
                    )
                if resp.status == 429:
                    raise ExternalGameError("Lichess alcanzó el límite temporal de peticiones. Intenta en un minuto.")
                if resp.status >= 400:
                    raise ExternalGameError(f"Lichess rechazó crear el reto (HTTP {resp.status}).")
                data = await resp.json(content_type=None)
        except ExternalGameError:
            raise
        except Exception as exc:
            raise ExternalGameError(f"No se pudo conectar con Lichess: {exc}") from exc

        challenge = (data or {}).get("challenge") or {}
        cid = str(challenge.get("id") or "").strip()
        if not cid:
            raise ExternalGameError("Lichess no devolvió un ID de partida válido.")
        base_url = str(challenge.get("url") or f"{LICHESS_API_BASE}/{cid}")
        return {
            "id": cid,
            "url": base_url,
            "urlWhite": str(data.get("urlWhite") or f"{base_url}?color=white"),
            "urlBlack": str(data.get("urlBlack") or f"{base_url}?color=black"),
        }

    async def fetch_game(self, game_id: str) -> dict[str, Any]:
        cleaned = extract_lichess_game_id(game_id) or game_id.strip()
        if not cleaned:
            raise ExternalGameError("ID o link de partida de Lichess inválido.")
        session = self._get_session()
        try:
            async with session.get(
                f"{LICHESS_API_BASE}/game/export/{cleaned}",
                params={"pgnInJson": "false", "opening": "true", "clocks": "false"},
                headers={"Accept": "application/json"},
            ) as resp:
                if resp.status == 404:
                    raise ExternalGameError(
                        "La partida todavía no empieza o el link no existe en Lichess."
                    )
                if resp.status == 429:
                    raise ExternalGameError("Lichess alcanzó el límite temporal de peticiones. Intenta en un minuto.")
                if resp.status >= 400:
                    raise ExternalGameError(f"Error consultando partida en Lichess (HTTP {resp.status}).")
                data = await resp.json(content_type=None)
        except ExternalGameError:
            raise
        except Exception as exc:
            raise ExternalGameError(f"No se pudo consultar Lichess: {exc}") from exc

        if not isinstance(data, dict):
            raise ExternalGameError("Respuesta inesperada de Lichess.")

        status = str(data.get("status") or "started")
        winner = data.get("winner")
        winner_color = str(winner).lower() if winner in ("white", "black") else None
        finished = status in LICHESS_TERMINAL_STATUSES
        is_draw = finished and winner_color is None and status != "aborted"
        moves_str = str(data.get("moves") or "").strip()
        plies = len(moves_str.split()) if moves_str else 0
        moves_count = (plies + 1) // 2
        opening_obj = data.get("opening") if isinstance(data.get("opening"), dict) else {}
        players = data.get("players") if isinstance(data.get("players"), dict) else {}
        w_user = ((players.get("white") or {}).get("user") or {})
        b_user = ((players.get("black") or {}).get("user") or {})

        return {
            "id": str(data.get("id") or cleaned),
            "status": status,
            "finished": finished,
            "aborted": status == "aborted",
            "winner": winner_color,
            "is_draw": is_draw,
            "moves_count": moves_count,
            "opening": str(opening_obj.get("name") or "").strip(),
            "white_name": str(w_user.get("name") or "Blancas"),
            "black_name": str(b_user.get("name") or "Negras"),
            "speed": str(data.get("speed") or ""),
            "url": f"{LICHESS_API_BASE}/{data.get('id') or cleaned}",
        }


class ShowdownClient:
    def __init__(self) -> None:
        self._session: Any = None

    def _get_session(self) -> Any:
        if self._session is None or self._session.closed:
            import aiohttp

            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15.0),
                headers={"User-Agent": "ChiyoChanBot/1.0 (La Pinguina Discord)"},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def fetch_replay(self, replay_url_or_id: str) -> dict[str, Any]:
        replay_id = extract_showdown_replay_id(replay_url_or_id)
        if not replay_id:
            raise ExternalGameError(
                "Link de replay inválido. Usa un link como `https://replay.pokemonshowdown.com/gen9randombattle-123456`."
            )
        session = self._get_session()
        try:
            async with session.get(f"{SHOWDOWN_REPLAY_BASE}/{replay_id}.json") as resp:
                if resp.status == 404:
                    raise ExternalGameError(
                        "No encontré ese replay en Pokémon Showdown (verifica que sea público y que se haya guardado)."
                    )
                if resp.status == 429:
                    raise ExternalGameError("Pokémon Showdown alcanzó el límite temporal. Intenta en un minuto.")
                if resp.status >= 400:
                    raise ExternalGameError(f"Error consultando Pokémon Showdown (HTTP {resp.status}).")
                data = await resp.json(content_type=None)
        except ExternalGameError:
            raise
        except Exception as exc:
            raise ExternalGameError(f"No se pudo conectar con Pokémon Showdown: {exc}") from exc

        return parse_showdown_replay(data)
