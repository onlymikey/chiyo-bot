from __future__ import annotations

import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

PLEX_TV_PINS_URL = "https://plex.tv/api/v2/pins"
PLEX_AUTH_APP_URL = "https://app.plex.tv/auth#"
PLEX_PRODUCT = "Chiyo-Chan Watch Party"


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
        "part_id": part_id,
        "audio_streams": audio_streams,
        "subtitle_streams": subtitle_streams,
    }


def build_transcode_params(
    rating_key: str,
    *,
    plex_token: str,
    session_id: str,
    client_id: str,
    burn_subtitles: bool = False,
) -> dict[str, str]:
    """Parámetros compartidos entre /decision y /start.m3u8 (clave para streaming remoto HLS)."""
    return {
        "hasMDE": "1",
        "path": f"/library/metadata/{rating_key}",
        "mediaIndex": "0",
        "partIndex": "0",
        "protocol": "hls",
        "fastSeek": "1",
        "directPlay": "0",
        "directStream": "1",
        "directStreamAudio": "1",
        "subtitleSize": "100",
        "audioBoost": "100",
        "location": "wan",
        "subtitles": "burn" if burn_subtitles else "none",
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
) -> str:
    """Construye la ruta relativa HLS del transcoder universal de Plex."""
    params = build_transcode_params(
        rating_key,
        plex_token=plex_token,
        session_id=session_id,
        client_id=client_id,
        burn_subtitles=burn_subtitles,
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
        payload = {"token": self.token, "client_id": self.client_id}
        self.token_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass

    async def set_token(self, token: str) -> None:
        self.token = (token or "").strip()
        self._save_auth_file()
        await self.close()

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
    ) -> bool:
        """Llama a /video/:/transcode/universal/decision antes de start.m3u8 (mejor estabilidad remota)."""
        self._require_configured()
        params = build_transcode_params(
            rating_key,
            plex_token=self.token,
            session_id=session_id,
            client_id=client_id,
            burn_subtitles=burn_subtitles,
        )
        client = self._get_client()
        resp = await client.get("/video/:/transcode/universal/decision", params=params)
        return resp.status_code < 400

    async def search(self, query: str, *, limit: int = 15) -> list[dict[str, Any]]:
        self._require_configured()
        cleaned = (query or "").strip()
        if not cleaned:
            return []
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
                if item_type not in ("movie", "episode"):
                    continue
                rkey = str(raw.get("ratingKey") or "")
                if not rkey or rkey in seen_keys:
                    continue
                seen_keys.add(rkey)
                results.append(normalize_plex_item(raw))
                if len(results) >= limit:
                    return results
        return results

    async def get_metadata(self, rating_key: str) -> dict[str, Any]:
        self._require_configured()
        client = self._get_client()
        resp = await client.get(f"/library/metadata/{rating_key}")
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
