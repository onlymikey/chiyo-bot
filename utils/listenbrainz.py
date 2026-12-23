from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any
from urllib.parse import quote

logger = logging.getLogger(__name__)

LISTENBRAINZ_API_URL = "https://api.listenbrainz.org"

PERIOD_TO_RANGES: dict[str, tuple[str, ...]] = {
    "semanal": ("this_week", "week"),
    "mensual": ("this_month", "month"),
    "anual": ("this_year", "year"),
    "global": ("all_time",),
}

PERIOD_WINDOW_SECONDS: dict[str, int | None] = {
    "semanal": 7 * 86400,
    "mensual": 30 * 86400,
    "anual": 365 * 86400,
    "global": None,
}

PERIOD_LABELS: dict[str, str] = {
    "semanal": "Semanal (7 días)",
    "mensual": "Mensual (30 días)",
    "anual": "Anual (12 meses)",
    "global": "Histórico total",
}

PERIOD_TO_DB_TYPE: dict[str, str] = {
    "semanal": "weekly",
    "mensual": "monthly",
    "anual": "yearly",
}

DB_TYPE_LABELS: dict[str, str] = {
    "weekly": "Semanal",
    "monthly": "Mensual",
    "yearly": "Anual",
}

CLASSIC_AWARD_CATEGORIES: tuple[str, ...] = (
    "El más pretencioso",
    "El más dolido",
    "El que vive en el pasado",
    "Más repeticiones en bucle",
    "Gusto más cuestionable",
    "El más perdedor / espantaviejas",
    "El pinche raro",
    "El más naco",
    "El sin personalidad",
)

ROAST_CATEGORIES: tuple[dict[str, str], ...] = (
    {
        "key": "perdedor",
        "label": "El más perdedor / espantaviejas",
        "emoji": "🥀",
        "description": "Virgin music, emo, anime, vocaloid o cosas que ahuyentan a cualquiera.",
    },
    {
        "key": "pretencioso",
        "label": "El más pretencioso",
        "emoji": "🧐",
        "description": "Música de nicho extremo, experimental o joyas 'incomprendidas'.",
    },
    {
        "key": "raro",
        "label": "El pinche raro",
        "emoji": "🤪",
        "description": "Combinaciones completamente inexplicables en su top.",
    },
    {
        "key": "mecenas",
        "label": "El mecenas de artistas fantasma",
        "emoji": "👻",
        "description": "Apoyo casi exclusivo a artistas pequeñísimos o desconocidos.",
    },
    {
        "key": "revivir_genero",
        "label": "El que quiere revivir el género",
        "emoji": "⚰️",
        "description": "Aferrado a un género o época específica como si siguiera de moda.",
    },
    {
        "key": "dolido",
        "label": "El dolido",
        "emoji": "💔",
        "description": "Exceso de desamor, nostalgia pesada o lloradera musical.",
    },
    {
        "key": "no_supera",
        "label": "El que no puede superar X cosa",
        "emoji": "🔁",
        "description": "Estancado en el mismo álbum, artista o canción todo el periodo.",
    },
    {
        "key": "naco",
        "label": "El más naco",
        "emoji": "🦚",
        "description": "Guilty pleasures descarados y sin ninguna vergüenza.",
    },
    {
        "key": "sin_personalidad",
        "label": "El sin personalidad",
        "emoji": "🤖",
        "description": "Pura música trendy, viral de TikTok o top global sin alma.",
    },
)

CATEGORY_BY_KEY: dict[str, dict[str, str]] = {c["key"]: c for c in ROAST_CATEGORIES}

_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


class ListenBrainzError(Exception):
    """Error amigable al consultar la API pública de ListenBrainz."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _safe_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def compute_period_key(period: str, now: datetime, *, for_scheduled: bool = False) -> str:
    """Calcula una llave única del periodo en zona horaria local para deduplicar y guardar snapshots."""
    if period == "semanal":
        iso_year, iso_week, _ = now.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    if period == "mensual":
        if for_scheduled and now.day == 1:
            year = now.year - 1 if now.month == 1 else now.year
            month = 12 if now.month == 1 else now.month - 1
            return f"{year:04d}-{month:02d}"
        return now.strftime("%Y-%m")
    if period == "anual":
        return f"{now.year:04d}"
    if period == "global":
        return "overall"
    raise ValueError(f"Periodo inválido: {period!r}")


def extract_json_payload(raw_text: str) -> dict[str, Any]:
    """Extrae un objeto JSON desde texto plano, bloques ```json``` o texto con prólogo/epílogo."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("El LLM devolvió una respuesta vacía.")

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    fenced_match = _FENCED_JSON_RE.search(text)
    if fenced_match:
        try:
            parsed = json.loads(fenced_match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"No se pudo parsear JSON de la respuesta del LLM: {exc}") from exc

    raise ValueError("No se encontró ningún objeto JSON válido en la respuesta del LLM.")


def chunk_list(items: list[Any], size: int) -> list[list[Any]]:
    if size <= 0:
        raise ValueError("size debe ser > 0")
    return [items[i : i + size] for i in range(0, len(items), size)]


def normalize_roasts_map(
    raw_roasts: Any,
    user_by_id: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """Normaliza la sección de roasts individuales (lista o dict) sin fallar ante datos parciales."""
    roasts: dict[str, str] = {}
    if isinstance(raw_roasts, list):
        for item in raw_roasts:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("user_id") or "").strip()
            txt = str(item.get("roast") or "").strip()
            if uid in user_by_id and txt:
                roasts[uid] = txt
    elif isinstance(raw_roasts, dict):
        for raw_uid, raw_txt in raw_roasts.items():
            uid = str(raw_uid or "").strip()
            txt = str(raw_txt or "").strip()
            if uid in user_by_id and txt:
                roasts[uid] = txt
    return roasts


def normalize_awards(
    raw_awards: Any,
    user_by_id: dict[str, dict[str, Any]],
    *,
    max_awards: int = 8,
) -> list[dict[str, Any]]:
    """Valida y limpia los premios devueltos por el LLM (clásicos e inventados)."""
    if not isinstance(raw_awards, list):
        return []
    cleaned: list[dict[str, Any]] = []
    seen_cats: set[str] = set()
    for item in raw_awards:
        if not isinstance(item, dict):
            continue
        cat_name = str(item.get("category_name") or item.get("category") or "").strip()
        uid = str(item.get("user_id") or "").strip()
        reason = str(item.get("reason") or "Se lo ganó a pulso.").strip()
        if not cat_name or uid not in user_by_id:
            continue
        cat_key = cat_name.lower()
        if cat_key in seen_cats:
            continue
        seen_cats.add(cat_key)
        raw_custom = item.get("is_custom", False)
        is_custom = bool(raw_custom) if isinstance(raw_custom, bool) else str(raw_custom).lower() == "true"
        cleaned.append(
            {
                "user_id": int(uid),
                "display_name": str(user_by_id[uid]["display_name"]),
                "category_name": cat_name[:80],
                "reason": (reason or "Se lo ganó a pulso.")[:180],
                "is_custom": is_custom,
            }
        )
        if len(cleaned) >= max_awards:
            break
    return cleaned


def build_annual_palmares(year_awards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Agrupa premios acumulados del año por usuario, ordenados de mayor a menor total."""
    grouped: dict[int, dict[str, Any]] = {}
    for row in year_awards:
        uid = int(row["user_id"])
        display_name = str(row.get("display_name") or uid)
        cat_name = str(row.get("category_name") or "").strip()
        entry = grouped.get(uid)
        if entry is None:
            entry = {
                "user_id": uid,
                "display_name": display_name,
                "total": 0,
                "counter": Counter(),
            }
            grouped[uid] = entry
        entry["total"] += 1
        if cat_name:
            entry["counter"][cat_name] += 1

    result: list[dict[str, Any]] = []
    for entry in grouped.values():
        result.append(
            {
                "user_id": entry["user_id"],
                "display_name": entry["display_name"],
                "total": entry["total"],
                "categories": entry["counter"].most_common(),
            }
        )
    result.sort(key=lambda item: (-item["total"], item["display_name"].lower()))
    return result


def summarize_historical_patterns(
    snapshots: list[dict[str, Any]],
    past_wins: list[dict[str, Any]],
    past_awards: list[dict[str, Any]] | None = None,
) -> dict[int, list[str]]:
    """Resume obsesiones repetidas en snapshots, votos y premios previos por user_id."""
    top1_counter: dict[int, Counter[str]] = defaultdict(Counter)
    snap_counts: dict[int, int] = defaultdict(int)
    snap_plays: dict[int, int] = defaultdict(int)

    for snap in snapshots:
        uid = int(snap["user_id"])
        snap_counts[uid] += 1
        snap_plays[uid] += int(snap.get("total_plays", 0))
        artists = snap.get("top_artists") or []
        if artists and isinstance(artists[0], dict):
            name = str(artists[0].get("name", "")).strip()
            if name:
                top1_counter[uid][name] += 1

    win_counter: dict[int, Counter[str]] = defaultdict(Counter)
    for win in past_wins:
        uid = int(win["user_id"])
        cat_key = str(win.get("category", "")).strip()
        label = CATEGORY_BY_KEY.get(cat_key, {}).get("label", cat_key)
        if label:
            win_counter[uid][label] += 1

    award_counter: dict[int, Counter[str]] = defaultdict(Counter)
    for aw in past_awards or []:
        uid = int(aw["user_id"])
        cat_name = str(aw.get("category_name", "")).strip()
        if cat_name:
            award_counter[uid][cat_name] += 1

    notes: dict[int, list[str]] = {}
    all_uids = set(snap_counts.keys()) | set(win_counter.keys()) | set(award_counter.keys())
    for uid in all_uids:
        user_notes: list[str] = []
        repeated_top1 = [(name, cnt) for name, cnt in top1_counter[uid].most_common(2) if cnt >= 2]
        if repeated_top1:
            desc = ", ".join(f"{name} ({cnt}x #1)" for name, cnt in repeated_top1)
            user_notes.append(f"Obsesiones repetidas en snapshots previos: {desc}")
        elif snap_counts[uid] >= 2:
            user_notes.append(
                f"Historial acumulado: {snap_counts[uid]} snapshots ({snap_plays[uid]} plays registrados)"
            )

        if award_counter[uid]:
            aw_str = ", ".join(f"{label} ({cnt}x)" for label, cnt in award_counter[uid].most_common(4))
            user_notes.append(f"Premios acumulados en roast_awards: {aw_str}")
        if win_counter[uid]:
            wins_str = ", ".join(f"{label} ({cnt}x)" for label, cnt in win_counter[uid].most_common(3))
            user_notes.append(f"Premios ganados por votación: {wins_str}")

        if user_notes:
            notes[uid] = user_notes
    return notes


def build_compact_user_payload(
    entry: dict[str, Any],
    history_notes: list[str] | None = None,
    *,
    ultra_compact: bool = False,
) -> dict[str, Any]:
    """Genera un resumen compacto de stats musicales para ahorrar tokens en el LLM."""
    artists = entry.get("top_artists") or []
    tracks = entry.get("top_tracks") or []
    total_plays = int(entry.get("total_plays", 0))
    top_artist_plays = int(artists[0].get("playcount", 0)) if artists else 0
    top1_pct = round((top_artist_plays / total_plays) * 100) if total_plays > 0 else 0

    artist_limit = 4 if ultra_compact else 8
    track_limit = 3 if ultra_compact else 5

    payload: dict[str, Any] = {
        "user_id": str(entry["user_id"]),
        "nombre": str(entry["display_name"]),
        "plays_periodo": total_plays,
        "concentracion_top1_pct": top1_pct,
        "top_artistas": [f"{a['name']} ({a['playcount']})" for a in artists[:artist_limit]],
        "top_canciones": [
            f"{t['artist']} - {t['name']} ({t['playcount']})" for t in tracks[:track_limit]
        ],
    }
    if history_notes:
        payload["historial"] = history_notes[: (1 if ultra_compact else 3)]
    return payload


def aggregate_raw_listens(
    listens: list[dict[str, Any]],
    *,
    min_timestamp: int | None,
    artist_limit: int = 8,
    track_limit: int = 6,
    album_limit: int = 4,
) -> dict[str, Any]:
    """Agrega listens recientes de ListenBrainz cuando aún no existen stats precalculadas (HTTP 204)."""
    artist_counts: Counter[str] = Counter()
    track_counts: Counter[tuple[str, str]] = Counter()
    album_counts: Counter[tuple[str, str]] = Counter()
    total_plays = 0

    for item in listens:
        if not isinstance(item, dict):
            continue
        listened_at = _safe_int(item.get("listened_at"))
        if min_timestamp is not None and listened_at < min_timestamp:
            continue
        meta = item.get("track_metadata") or {}
        if not isinstance(meta, dict):
            continue
        artist = str(meta.get("artist_name") or "").strip()
        track = str(meta.get("track_name") or "").strip()
        release = str(meta.get("release_name") or "").strip()
        if not artist and not track:
            continue
        total_plays += 1
        if artist:
            artist_counts[artist] += 1
        if track:
            track_counts[(artist or "?", track)] += 1
        if release:
            album_counts[(artist or "?", release)] += 1

    top_artists = [
        {"name": name, "playcount": cnt}
        for name, cnt in artist_counts.most_common(artist_limit)
    ]
    top_tracks = [
        {"artist": artist, "name": track, "playcount": cnt}
        for (artist, track), cnt in track_counts.most_common(track_limit)
    ]
    top_albums = [
        {"artist": artist, "name": release, "playcount": cnt}
        for (artist, release), cnt in album_counts.most_common(album_limit)
    ]

    return {
        "top_artists": top_artists,
        "top_tracks": top_tracks,
        "top_albums": top_albums,
        "total_plays": total_plays,
        "has_activity": bool(top_artists or top_tracks),
    }


def profile_url_for(username: str) -> str:
    return f"https://listenbrainz.org/user/{quote((username or '').strip(), safe='')}/"


class ListenBrainzClient:
    """Cliente asíncrono para la API pública de ListenBrainz (gratis y sin API key)."""

    def __init__(self, *, concurrency: int = 3) -> None:
        self._semaphore = asyncio.Semaphore(max(1, concurrency))
        self._session: Any = None

    @property
    def is_configured(self) -> bool:
        return True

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

    async def _get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any] | None]:
        url = f"{LISTENBRAINZ_API_URL}{path}"
        session = self._get_session()
        retried = False

        while True:
            retry_delay: float | None = None
            async with self._semaphore:
                try:
                    async with session.get(url, params=params) as resp:
                        status = resp.status
                        if status == 204:
                            return 204, None
                        if status == 404:
                            raise ListenBrainzError(
                                "No se encontró ese usuario en ListenBrainz. Verifica que esté bien escrito.",
                                status=404,
                            )
                        if status == 429:
                            if not retried:
                                raw_reset = resp.headers.get("X-RateLimit-Reset-In", "")
                                try:
                                    reset_in = float(raw_reset)
                                except (TypeError, ValueError):
                                    reset_in = 2.0
                                retry_delay = max(1.0, min(6.0, reset_in))
                            else:
                                raise ListenBrainzError(
                                    "ListenBrainz alcanzó temporalmente el límite de peticiones. Intenta en un minuto.",
                                    status=429,
                                )
                        elif status >= 500:
                            if not retried:
                                retry_delay = 1.5
                            else:
                                raise ListenBrainzError(
                                    f"ListenBrainz respondió con error temporal ({status}).",
                                    status=status,
                                )
                        elif status >= 400:
                            raise ListenBrainzError(
                                f"Error consultando ListenBrainz (HTTP {status}).",
                                status=status,
                            )
                        else:
                            data = await resp.json(content_type=None)
                            if not isinstance(data, dict):
                                return status, None
                            return status, data
                except ListenBrainzError:
                    raise
                except Exception as exc:
                    if not retried:
                        retry_delay = 1.5
                    else:
                        raise ListenBrainzError(f"No se pudo conectar con ListenBrainz: {exc}") from exc

            if retry_delay is not None:
                retried = True
                logger.warning(
                    "Reintento único contra ListenBrainz %s en %.1fs...",
                    path,
                    retry_delay,
                )
                await asyncio.sleep(retry_delay)

    async def validate_user(self, username: str) -> dict[str, Any]:
        """Valida que el usuario exista en ListenBrainz y devuelve su conteo total de listens."""
        cleaned = (username or "").strip()
        if not cleaned or len(cleaned) > 64:
            raise ListenBrainzError("Escribe un nombre de usuario válido de ListenBrainz.")
        quoted = quote(cleaned, safe="")
        _, data = await self._get_json(f"/1/user/{quoted}/listen-count")
        payload = (data or {}).get("payload") or {}
        return {
            "name": cleaned,
            "playcount": _safe_int(payload.get("count")),
            "url": profile_url_for(cleaned),
        }

    async def fetch_now_playing(self, username: str) -> dict[str, Any] | None:
        """Devuelve la canción actual (playing-now) o la última reproducida."""
        quoted = quote((username or "").strip(), safe="")
        try:
            status, data = await self._get_json(f"/1/user/{quoted}/playing-now")
            if status == 200 and data:
                listens = ((data.get("payload") or {}).get("listens")) or []
                if listens and isinstance(listens[0], dict):
                    meta = listens[0].get("track_metadata") or {}
                    name = str(meta.get("track_name") or "").strip()
                    artist = str(meta.get("artist_name") or "").strip()
                    if name or artist:
                        return {
                            "name": name or "Desconocida",
                            "artist": artist or "Desconocido",
                            "now_playing": True,
                        }
        except ListenBrainzError:
            pass

        try:
            status, data = await self._get_json(f"/1/user/{quoted}/listens", {"count": 1})
            if status == 200 and data:
                listens = ((data.get("payload") or {}).get("listens")) or []
                if listens and isinstance(listens[0], dict):
                    meta = listens[0].get("track_metadata") or {}
                    name = str(meta.get("track_name") or "").strip()
                    artist = str(meta.get("artist_name") or "").strip()
                    if name or artist:
                        return {
                            "name": name or "Desconocida",
                            "artist": artist or "Desconocido",
                            "now_playing": False,
                        }
        except ListenBrainzError:
            return None
        return None

    async def fetch_user_period_stats(
        self,
        username: str,
        period: str,
        *,
        artist_limit: int = 8,
        track_limit: int = 6,
        album_limit: int = 4,
    ) -> dict[str, Any]:
        """Consulta top artistas, canciones y álbumes; cae a listens recientes si ClickHouse devuelve 204."""
        cleaned = (username or "").strip()
        quoted = quote(cleaned, safe="")
        ranges = PERIOD_TO_RANGES.get(period, ("this_month", "month"))

        for rng in ranges:
            # Consultar artistas primero para evitar ráfagas innecesarias si ClickHouse devuelve 204.
            artists_status, artists_data = await self._get_json(
                f"/1/stats/user/{quoted}/artists",
                {"range": rng, "count": artist_limit},
            )
            raw_artists = (
                (((artists_data or {}).get("payload") or {}).get("artists") or [])
                if artists_status == 200
                else []
            )
            top_artists = [
                {
                    "name": str(a.get("artist_name") or "?"),
                    "playcount": _safe_int(a.get("listen_count")),
                }
                for a in raw_artists[:artist_limit]
                if isinstance(a, dict) and a.get("artist_name")
            ]

            if not top_artists:
                continue

            tracks_res, albums_res = await asyncio.gather(
                self._get_json(
                    f"/1/stats/user/{quoted}/recordings",
                    {"range": rng, "count": track_limit},
                ),
                self._get_json(
                    f"/1/stats/user/{quoted}/releases",
                    {"range": rng, "count": album_limit},
                ),
            )
            _, tracks_data = tracks_res
            _, albums_data = albums_res

            raw_tracks = ((tracks_data or {}).get("payload") or {}).get("recordings") or []
            top_tracks = [
                {
                    "name": str(t.get("track_name") or "?"),
                    "artist": str(t.get("artist_name") or "?"),
                    "playcount": _safe_int(t.get("listen_count")),
                }
                for t in raw_tracks[:track_limit]
                if isinstance(t, dict) and t.get("track_name")
            ]

            raw_albums = ((albums_data or {}).get("payload") or {}).get("releases") or []
            top_albums = [
                {
                    "name": str(al.get("release_name") or "?"),
                    "artist": str(al.get("artist_name") or "?"),
                    "playcount": _safe_int(al.get("listen_count")),
                }
                for al in raw_albums[:album_limit]
                if isinstance(al, dict) and al.get("release_name")
            ]

            total_plays = sum(a["playcount"] for a in top_artists)
            if total_plays == 0:
                total_plays = sum(t["playcount"] for t in top_tracks)
            return {
                "username": cleaned,
                "period": period,
                "top_artists": top_artists,
                "top_tracks": top_tracks,
                "top_albums": top_albums,
                "total_plays": total_plays,
                "has_activity": True,
                "from_recent_fallback": False,
            }

        # Fallback para cuentas recién creadas cuyas stats aún devuelven 204 No Content.
        status, data = await self._get_json(f"/1/user/{quoted}/listens", {"count": 100})
        listens = ((data or {}).get("payload") or {}).get("listens") or [] if status == 200 else []
        window = PERIOD_WINDOW_SECONDS.get(period)
        min_ts = (int(time.time()) - window) if window is not None else None
        agg = aggregate_raw_listens(
            listens,
            min_timestamp=min_ts,
            artist_limit=artist_limit,
            track_limit=track_limit,
            album_limit=album_limit,
        )
        return {
            "username": cleaned,
            "period": period,
            **agg,
            "from_recent_fallback": True,
        }
