from __future__ import annotations

import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

logger = logging.getLogger(__name__)

PLEX_TV_PINS_URL = "https://plex.tv/api/v2/pins"
PLEX_TV_RESOURCES_URL = "https://plex.tv/api/v2/resources"
PLEX_AUTH_APP_URL = "https://app.plex.tv/auth#"
PLEX_PRODUCT = "Chiyo-Chan Watch Party"

QUALITY_PRESETS: dict[str, dict[str, str]] = {
    "auto": {
        "label": "Auto (máx. 1080p)",
        "maxVideoBitrate": "5000",
        "videoResolution": "1920x1080",
        "videoQuality": "85",
    },
    "1080p": {
        "label": "1080p (6 Mbps)",
        "maxVideoBitrate": "6000",
        "videoResolution": "1920x1080",
        "videoQuality": "90",
    },
    "720p": {
        "label": "720p (3.5 Mbps)",
        "maxVideoBitrate": "3500",
        "videoResolution": "1280x720",
        "videoQuality": "75",
    },
    "480p": {
        "label": "480p (1.5 Mbps)",
        "maxVideoBitrate": "1500",
        "videoResolution": "854x480",
        "videoQuality": "60",
    },
    "360p": {
        "label": "360p (720 kbps)",
        "maxVideoBitrate": "720",
        "videoResolution": "640x360",
        "videoQuality": "50",
    },
}

_MACHINE_ID_XML_RE = re.compile(r'machineIdentifier="([^"]+)"')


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


def extract_media_streams(
    raw: dict[str, Any],
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Extrae part_id, pistas de audio y subtítulos desde un objeto Metadata de Plex."""
    media_list = raw.get("Media") or []
    if not isinstance(media_list, list) or not media_list:
        return None, [], []
    media = media_list[0] if isinstance(media_list[0], dict) else {}
    parts = media.get("Part") or []
    if not isinstance(parts, list) or not parts:
        return None, [], []
    part = parts[0] if isinstance(parts[0], dict) else {}
    part_id = str(part.get("id")) if part.get("id") is not None else None
    streams = part.get("Stream") or []

    audio_streams: list[dict[str, Any]] = []
    subtitle_streams: list[dict[str, Any]] = []
    for s in streams:
        if not isinstance(s, dict):
            continue
        stype = _safe_int(s.get("streamType"))
        sid = _safe_int(s.get("id"), -1)
        if sid < 0:
            continue
        entry = {
            "id": sid,
            "language": str(s.get("language") or s.get("languageTag") or "Und").strip(),
            "codec": str(s.get("codec") or "").strip(),
            "title": str(s.get("extendedDisplayTitle") or s.get("displayTitle") or s.get("title") or "").strip(),
            "selected": bool(s.get("selected", False)),
        }
        if stype == 2:
            entry["channels"] = _safe_int(s.get("channels"), 0)
            audio_streams.append(entry)
        elif stype == 3:
            subtitle_streams.append(entry)

    return part_id, audio_streams, subtitle_streams


def extract_markers(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Extrae marcadores de intro y créditos/outro reportados por Plex."""
    markers_raw = raw.get("Marker") or []
    if not isinstance(markers_raw, list):
        return []
    result: list[dict[str, Any]] = []
    for m in markers_raw:
        if not isinstance(m, dict):
            continue
        mtype = str(m.get("type") or "").strip().lower()
        if mtype not in ("intro", "credits"):
            continue
        start_ms = _safe_int(m.get("startTimeOffset"), -1)
        end_ms = _safe_int(m.get("endTimeOffset"), -1)
        if start_ms < 0 or end_ms <= start_ms:
            continue
        result.append(
            {
                "type": mtype,
                "start_sec": round(start_ms / 1000.0, 2),
                "end_sec": round(end_ms / 1000.0, 2),
                "final": bool(m.get("final", False)),
            }
        )
    result.sort(key=lambda item: item["start_sec"])
    return result


def normalize_plex_item(raw: dict[str, Any]) -> dict[str, Any]:
    """Normaliza una película o episodio de Plex a un esquema uniforme."""
    item_type = str(raw.get("type") or "movie").strip().lower()
    raw_title = str(raw.get("title") or "Sin título").strip()
    grandparent = str(raw.get("grandparentTitle") or "").strip()
    parent_idx = raw.get("parentIndex")
    ep_idx = raw.get("index")

    if item_type == "episode" and grandparent:
        code = ""
        if parent_idx is not None and ep_idx is not None:
            code = f"S{int(parent_idx):02d}E{int(ep_idx):02d} — "
        display_title = f"{grandparent} • {code}{raw_title}"
    else:
        display_title = raw_title

    duration_ms = _safe_int(raw.get("duration"))
    duration_sec = round(duration_ms / 1000.0, 2) if duration_ms > 0 else 0.0
    rating_val = raw.get("audienceRating")
    if rating_val is None:
        rating_val = raw.get("rating")
    rating = round(_safe_float(rating_val), 1) if rating_val is not None else None

    part_id, audio_streams, subtitle_streams = extract_media_streams(raw)
    media_list = raw.get("Media") or []
    media0 = media_list[0] if isinstance(media_list, list) and media_list and isinstance(media_list[0], dict) else {}
    video_height = _safe_int(media0.get("height")) or None
    video_bitrate_kbps = _safe_int(media0.get("bitrate")) or None
    markers = extract_markers(raw)

    season_num = _safe_int(parent_idx, -1) if parent_idx is not None else None
    if season_num is not None and season_num < 0:
        season_num = None
    episode_num = _safe_int(ep_idx, -1) if ep_idx is not None else None
    if episode_num is not None and episode_num < 0:
        episode_num = None

    return {
        "rating_key": str(raw.get("ratingKey") or ""),
        "type": item_type,
        "title": display_title,
        "raw_title": raw_title,
        "year": _safe_int(raw.get("year")) or None,
        "duration_sec": duration_sec,
        "summary": str(raw.get("summary") or "").strip()[:800],
        "rating": rating,
        "thumb": str(raw.get("thumb") or raw.get("grandparentThumb") or "").strip(),
        "art": str(raw.get("art") or raw.get("grandparentArt") or "").strip(),
        "parent_rating_key": str(raw.get("parentRatingKey") or "").strip() or None,
        "grandparent_rating_key": str(raw.get("grandparentRatingKey") or "").strip() or None,
        "grandparent_title": grandparent or None,
        "season_num": season_num,
        "episode_num": episode_num,
        "leaf_count": _safe_int(raw.get("leafCount")) or None,
        "video_height": video_height,
        "video_bitrate_kbps": video_bitrate_kbps,
        "markers": markers,
        "part_id": part_id,
        "audio_streams": audio_streams,
        "subtitle_streams": subtitle_streams,
    }


def normalize_quality(quality: str | None) -> str:
    q = (quality or "auto").strip().lower()
    return q if q in QUALITY_PRESETS else "auto"


def build_transcode_params(
    rating_key: str,
    *,
    plex_token: str,
    session_id: str,
    client_id: str,
    burn_subtitles: bool = False,
    quality: str = "auto",
    source_height: int | None = None,
    source_bitrate_kbps: int | None = None,
) -> dict[str, str]:
    """Parámetros compartidos entre /decision y /start.m3u8 (tope estricto de 1080p y bitrate eficiente)."""
    preset_key = normalize_quality(quality)
    preset = QUALITY_PRESETS[preset_key]
    force_transcode = (
        preset_key != "auto"
        or (source_height is not None and source_height > 1080)
        or (source_bitrate_kbps is not None and source_bitrate_kbps > 6500)
    )
    return {
        "hasMDE": "1",
        "path": f"/library/metadata/{rating_key}",
        "mediaIndex": "0",
        "partIndex": "0",
        "protocol": "hls",
        "fastSeek": "1",
        "directPlay": "0",
        "directStream": "0" if force_transcode else "1",
        "directStreamAudio": "1",
        "subtitleSize": "100",
        "audioBoost": "100",
        "location": "wan",
        "subtitles": "burn" if burn_subtitles else "none",
        "autoAdjustQuality": "1" if preset_key == "auto" else "0",
        "videoQuality": preset["videoQuality"],
        "maxVideoBitrate": preset["maxVideoBitrate"],
        "videoResolution": preset["videoResolution"],
        "session": session_id,
        "X-Plex-Session-Identifier": session_id,
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Product": PLEX_PRODUCT,
        "X-Plex-Platform": "Chrome",
        "X-Plex-Device": "Browser",
        "X-Plex-Token": plex_token,
    }


def build_hls_relative_url(
    rating_key: str,
    *,
    plex_token: str,
    session_id: str,
    client_id: str,
    burn_subtitles: bool = False,
    quality: str = "auto",
    source_height: int | None = None,
    source_bitrate_kbps: int | None = None,
) -> str:
    """Construye la ruta relativa HLS del transcoder universal de Plex."""
    params = build_transcode_params(
        rating_key,
        plex_token=plex_token,
        session_id=session_id,
        client_id=client_id,
        burn_subtitles=burn_subtitles,
        quality=quality,
        source_height=source_height,
        source_bitrate_kbps=source_bitrate_kbps,
    )
    return f"/video/:/transcode/universal/start.m3u8?{urlencode(params)}"


class PlexClient:
    """Cliente HTTP asíncrono contra Plex (soporta flujo oficial PIN/OAuth y token persistente)."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        token_file: Path | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token_file = token_file
        self.token = (token or "").strip()
        self.account_token = ""
        self.server_name = ""
        self.client_id = f"chiyo-wp-{uuid.uuid4().hex[:16]}"
        self._load_auth_file()
        self._client: Any = None

    def _load_auth_file(self) -> None:
        if self.token_file is None or not self.token_file.exists():
            return
        try:
            data = json.loads(self.token_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                saved_cid = str(data.get("client_id") or "").strip()
                if saved_cid:
                    self.client_id = saved_cid
                self.account_token = str(data.get("account_token") or "").strip()
                self.server_name = str(data.get("server_name") or "").strip()
                if not self.token:
                    saved_tok = str(data.get("token") or "").strip()
                    if saved_tok:
                        self.token = saved_tok
        except Exception as exc:
            logger.warning("No se pudo leer %s: %s", self.token_file, exc)

    def _save_auth_file(self) -> None:
        if self.token_file is None:
            return
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "token": self.token,
            "account_token": self.account_token,
            "server_name": self.server_name,
            "client_id": self.client_id,
        }
        self.token_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass

    async def set_token(
        self,
        token: str,
        *,
        account_token: str | None = None,
        server_name: str | None = None,
    ) -> None:
        self.token = (token or "").strip()
        if account_token is not None:
            self.account_token = account_token.strip()
        if server_name is not None:
            self.server_name = server_name.strip()
        self._save_auth_file()
        await self.close()

    async def _fetch_target_machine_id(self) -> str | None:
        if not self.base_url:
            return None
        import httpx

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    f"{self.base_url}/identity",
                    headers={"Accept": "application/json"},
                )
            if resp.status_code >= 400:
                return None
            try:
                data = resp.json()
                mid = (data.get("MediaContainer") or {}).get("machineIdentifier")
                if mid:
                    return str(mid).strip()
            except Exception:
                pass
            match = _MACHINE_ID_XML_RE.search(resp.text)
            if match:
                return match.group(1).strip()
        except Exception as exc:
            logger.debug("No se pudo leer /identity de Plex: %s", exc)
        return None

    async def resolve_server_access_token(self, account_token: str) -> tuple[str, str]:
        """Obtiene el accessToken específico del servidor Plex (obligatorio para servidores compartidos)."""
        import httpx

        target_mid = await self._fetch_target_machine_id()
        target_host = (urlparse(self.base_url).hostname or "").lower()

        headers = {
            **self._plex_tv_headers(),
            "X-Plex-Token": account_token,
        }
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                PLEX_TV_RESOURCES_URL,
                params={"includeHttps": "1"},
                headers=headers,
            )
            resp.raise_for_status()
            resources = resp.json()

        servers = [
            item
            for item in (resources if isinstance(resources, list) else [])
            if isinstance(item, dict)
            and "server" in str(item.get("provides") or "")
            and str(item.get("accessToken") or "").strip()
        ]
        if not servers:
            return account_token, ""

        chosen: dict[str, Any] | None = None
        if target_mid:
            chosen = next(
                (s for s in servers if str(s.get("clientIdentifier") or "").strip() == target_mid),
                None,
            )
        if chosen is None and target_host:
            for s in servers:
                for conn in s.get("connections") or []:
                    uri = str((conn or {}).get("uri") or "")
                    if target_host in uri.lower():
                        chosen = s
                        break
                if chosen is not None:
                    break
        if chosen is None:
            chosen = servers[0]

        access_tok = str(chosen.get("accessToken") or "").strip() or account_token
        name = str(chosen.get("name") or "").strip()
        return access_tok, name

    async def ensure_server_token(self) -> None:
        """Actualiza automáticamente plex_auth.json si solo tiene el token de cuenta sin accessToken del servidor."""
        if not self.base_url or not self.token or self.server_name:
            return
        if self.token_file is None or not self.token_file.exists():
            return
        source_tok = self.account_token or self.token
        server_tok, srv_name = await self.resolve_server_access_token(source_tok)
        if server_tok and (server_tok != self.token or srv_name):
            await self.set_token(
                server_tok,
                account_token=source_tok,
                server_name=srv_name,
            )
            logger.info(
                "Token actualizado al accessToken específico del servidor Plex '%s'.",
                srv_name or "desconocido",
            )

    def _plex_tv_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "X-Plex-Client-Identifier": self.client_id,
            "X-Plex-Product": PLEX_PRODUCT,
            "X-Plex-Device": "Server",
            "X-Plex-Platform": "Linux",
            "X-Plex-Version": "1.0.0",
        }

    async def start_pin_auth(self) -> dict[str, Any]:
        """Inicia el flujo oficial de autorización de app de Plex (api/v2/pins?strong=true)."""
        import httpx

        # Asegurar client_id persistente antes de enviar el PIN a plex.tv.
        self._save_auth_file()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                PLEX_TV_PINS_URL,
                params={"strong": "true"},
                headers=self._plex_tv_headers(),
            )
            resp.raise_for_status()
            data = resp.json()

        pin_id = int(data["id"])
        code = str(data["code"])
        auth_query = urlencode(
            {
                "clientID": self.client_id,
                "code": code,
                "context[device][product]": PLEX_PRODUCT,
            }
        )
        return {
            "pin_id": pin_id,
            "code": code,
            "auth_url": f"{PLEX_AUTH_APP_URL}?{auth_query}",
        }

    async def check_pin_auth(self, pin_id: int) -> str | None:
        """Verifica si el usuario ya autorizó el PIN; devuelve authToken o None."""
        import httpx

        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{PLEX_TV_PINS_URL}/{int(pin_id)}",
                headers=self._plex_tv_headers(),
            )
            resp.raise_for_status()
            data = resp.json()
        token = data.get("authToken")
        return str(token).strip() if token else None

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.token)

    def _get_client(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=15.0,
                headers={
                    "Accept": "application/json",
                    "X-Plex-Token": self.token,
                    "X-Plex-Product": PLEX_PRODUCT,
                    "X-Plex-Client-Identifier": self.client_id,
                },
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _require_configured(self) -> None:
        if not self.is_configured:
            raise RuntimeError(
                "Plex no está autorizado. Configura PLEX_URL y ejecuta /cine auth-plex en Discord."
            )

    async def prepare_transcode_decision(
        self,
        rating_key: str,
        *,
        session_id: str,
        client_id: str,
        burn_subtitles: bool = False,
        quality: str = "auto",
        source_height: int | None = None,
        source_bitrate_kbps: int | None = None,
    ) -> bool:
        """Llama a /video/:/transcode/universal/decision antes de start.m3u8 (mejor estabilidad remota)."""
        self._require_configured()
        params = build_transcode_params(
            rating_key,
            plex_token=self.token,
            session_id=session_id,
            client_id=client_id,
            burn_subtitles=burn_subtitles,
            quality=quality,
            source_height=source_height,
            source_bitrate_kbps=source_bitrate_kbps,
        )
        client = self._get_client()
        resp = await client.get("/video/:/transcode/universal/decision", params=params)
        return resp.status_code < 400

    async def search(
        self,
        query: str,
        *,
        limit: int = 15,
        include_shows: bool = False,
    ) -> list[dict[str, Any]]:
        self._require_configured()
        cleaned = (query or "").strip()
        if not cleaned:
            return []
        allowed_types = ("movie", "episode", "show") if include_shows else ("movie", "episode")
        client = self._get_client()
        resp = await client.get("/hubs/search", params={"query": cleaned, "limit": limit})
        resp.raise_for_status()
        data = resp.json()
        hubs = ((data.get("MediaContainer") or {}).get("Hub")) or []

        results: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for hub in hubs:
            if not isinstance(hub, dict):
                continue
            for raw in hub.get("Metadata") or []:
                if not isinstance(raw, dict):
                    continue
                item_type = str(raw.get("type") or "").lower()
                if item_type not in allowed_types:
                    continue
                rkey = str(raw.get("ratingKey") or "")
                if not rkey or rkey in seen_keys:
                    continue
                seen_keys.add(rkey)
                results.append(normalize_plex_item(raw))
                if len(results) >= limit:
                    return results
        return results

    async def get_show_episodes(self, show_rating_key: str) -> list[dict[str, Any]]:
        """Obtiene todos los episodios de una serie ordenados por (temporada, capítulo)."""
        self._require_configured()
        client = self._get_client()
        resp = await client.get(f"/library/metadata/{show_rating_key}/allLeaves")
        resp.raise_for_status()
        data = resp.json()
        raw_items = ((data.get("MediaContainer") or {}).get("Metadata")) or []
        episodes = [
            normalize_plex_item(raw)
            for raw in raw_items
            if isinstance(raw, dict) and str(raw.get("type") or "").lower() == "episode"
        ]
        episodes.sort(
            key=lambda ep: (
                ep["season_num"] if ep.get("season_num") is not None else 9999,
                ep["episode_num"] if ep.get("episode_num") is not None else 9999,
                str(ep.get("raw_title") or ""),
            )
        )
        return episodes

    async def get_next_episode_summary(self, item: dict[str, Any]) -> dict[str, Any] | None:
        """Devuelve un resumen del siguiente episodio (incluyendo cambio de temporada) o None."""
        if str(item.get("type") or "").lower() != "episode":
            return None
        show_key = item.get("grandparent_rating_key")
        if not show_key:
            return None
        episodes = await self.get_show_episodes(str(show_key))
        current_key = str(item.get("rating_key") or "")
        for idx, ep in enumerate(episodes):
            if str(ep.get("rating_key") or "") == current_key:
                if idx + 1 >= len(episodes):
                    return None
                nxt = episodes[idx + 1]
                return {
                    "rating_key": nxt["rating_key"],
                    "title": nxt["title"],
                    "raw_title": nxt["raw_title"],
                    "season_num": nxt.get("season_num"),
                    "episode_num": nxt.get("episode_num"),
                    "duration_sec": nxt.get("duration_sec", 0.0),
                    "thumb": nxt.get("thumb", ""),
                }
        return None

    async def fetch_thumb(
        self,
        path: str,
        *,
        width: int = 320,
        height: int = 480,
    ) -> tuple[bytes, str]:
        """Descarga un poster/miniatura desde Plex /photo/:/transcode validando que sea ruta /library/."""
        self._require_configured()
        cleaned = (path or "").strip()
        if not cleaned.startswith("/library/") or ".." in cleaned or "://" in cleaned:
            raise ValueError("Ruta de imagen inválida.")
        client = self._get_client()
        resp = await client.get(
            "/photo/:/transcode",
            params={
                "url": cleaned,
                "width": str(int(width)),
                "height": str(int(height)),
                "minSize": "1",
                "upscale": "1",
            },
        )
        if resp.status_code == 404:
            raise LookupError("Imagen no encontrada en Plex.")
        resp.raise_for_status()
        ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        if not ctype.startswith("image/"):
            ctype = "image/jpeg"
        return resp.content, ctype

    async def get_metadata(self, rating_key: str) -> dict[str, Any]:
        self._require_configured()
        client = self._get_client()
        resp = await client.get(
            f"/library/metadata/{rating_key}",
            params={"includeMarkers": "1"},
        )
        resp.raise_for_status()
        data = resp.json()
        items = ((data.get("MediaContainer") or {}).get("Metadata")) or []
        if not items:
            raise LookupError(f"No se encontró el elemento Plex ratingKey={rating_key}.")
        return normalize_plex_item(items[0])

    async def select_streams(
        self,
        part_id: str,
        *,
        audio_stream_id: int | None = None,
        subtitle_stream_id: int | None = None,
    ) -> None:
        """Actualiza pistas de audio y subtítulos activas en Plex para el archivo dado."""
        self._require_configured()
        params: dict[str, Any] = {"allParts": "1"}
        if audio_stream_id is not None:
            params["audioStreamID"] = str(int(audio_stream_id))
        if subtitle_stream_id is not None:
            params["subtitleStreamID"] = str(int(subtitle_stream_id))
        client = self._get_client()
        resp = await client.put(f"/library/parts/{part_id}", params=params)
        resp.raise_for_status()
