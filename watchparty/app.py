from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from plex_client import (
    QUALITY_PRESETS,
    PlexClient,
    build_hls_relative_url,
    normalize_quality,
)
from room_manager import RoomManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [WatchParty] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"

PLEX_URL = os.getenv("PLEX_URL", "").strip().rstrip("/")
PLEX_PUBLIC_URL = (os.getenv("PLEX_PUBLIC_URL", "").strip().rstrip("/") or PLEX_URL)
PLEX_TOKEN = os.getenv("PLEX_TOKEN", "").strip()
PLEX_TOKEN_FILE = Path(os.getenv("PLEX_TOKEN_FILE", "/app/data/plex_auth.json").strip())
PLEX_PROXY_PREFIX = os.getenv("PLEX_PROXY_PREFIX", "/.proxy/plex").strip().rstrip("/") or "/.proxy/plex"
DISCORD_CLIENT_ID = os.getenv("DISCORD_CLIENT_ID", "").strip()
DISCORD_CLIENT_SECRET = os.getenv("DISCORD_CLIENT_SECRET", "").strip()
WATCHPARTY_INTERNAL_SECRET = os.getenv("WATCHPARTY_INTERNAL_SECRET", "").strip()

plex = PlexClient(PLEX_URL, PLEX_TOKEN, token_file=PLEX_TOKEN_FILE)
rooms = RoomManager()
room_locks: dict[str, asyncio.Lock] = {}
ws_connections: dict[str, set[WebSocket]] = {}


def _get_room_lock(channel_id: str) -> asyncio.Lock:
    cid = str(channel_id)
    lock = room_locks.get(cid)
    if lock is None:
        lock = asyncio.Lock()
        room_locks[cid] = lock
    return lock


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        await plex.ensure_server_token()
    except Exception as exc:
        logger.warning("Aviso resolviendo accessToken del servidor Plex al iniciar: %s", exc)
    logger.info(
        "Watch Party iniciado | plex=%s (%s) | public_url=%s | oauth=%s",
        "ok" if plex.is_configured else "pendiente",
        plex.server_name or "sin nombre",
        PLEX_PUBLIC_URL or "(sin configurar)",
        "ok" if (DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET) else "pendiente",
    )
    yield
    await plex.close()


app = FastAPI(title="Chiyo-Chan Watch Party", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _verify_internal(secret: str | None) -> None:
    if not WATCHPARTY_INTERNAL_SECRET:
        return
    if not secret or not hmac.compare_digest(secret, WATCHPARTY_INTERNAL_SECRET):
        raise HTTPException(status_code=401, detail="Unauthorized internal request")


def _room_state_payload(channel_id: str, *, include_stream_url: bool = True) -> dict[str, Any]:
    room = rooms.get(channel_id)
    return room.to_public_dict(
        plex_token=plex.token,
        plex_client_id=plex.client_id,
        plex_proxy_prefix=PLEX_PROXY_PREFIX,
        plex_public_url=PLEX_PUBLIC_URL,
        include_stream_url=include_stream_url,
    )


async def _broadcast_message(channel_id: str, payload: dict[str, Any]) -> None:
    conns = list(ws_connections.get(str(channel_id)) or ())
    if not conns:
        return
    stale: list[WebSocket] = []
    for ws in conns:
        try:
            await ws.send_json(payload)
        except Exception:
            stale.append(ws)
    for ws in stale:
        ws_connections.get(str(channel_id), set()).discard(ws)


async def _broadcast_room(channel_id: str) -> None:
    await _broadcast_message(channel_id, {"type": "state", "state": _room_state_payload(channel_id)})


async def _load_item_into_room(
    channel_id: str,
    rating_key: str,
    *,
    host_user_id: str,
    host_name: str,
    locked: bool = True,
    auto_play: bool = False,
    preserve_lock_and_host: bool = False,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    item = await plex.get_metadata(rating_key)
    next_ep: dict[str, Any] | None = None
    try:
        next_ep = await plex.get_next_episode_summary(item)
    except Exception as exc:
        logger.warning("No se pudo resolver siguiente episodio para %s: %s", rating_key, exc)

    room = rooms.get(channel_id)
    eff_host_id = room.host_user_id if (preserve_lock_and_host and room.host_user_id) else host_user_id
    eff_host_name = room.host_name if (preserve_lock_and_host and room.host_name) else host_name
    eff_locked = room.locked if preserve_lock_and_host else locked

    room.load_media(
        item,
        host_user_id=str(eff_host_id),
        host_name=str(eff_host_name),
        locked=eff_locked,
        next_episode=next_ep,
        auto_play=auto_play,
    )
    try:
        burn_subs = bool(room.selected_subtitle_id and room.selected_subtitle_id > 0)
        await plex.prepare_transcode_decision(
            str(item["rating_key"]),
            session_id=room.playback_session_id,
            client_id=plex.client_id,
            burn_subtitles=burn_subs,
            source_height=item.get("video_height"),
            source_bitrate_kbps=item.get("video_bitrate_kbps"),
        )
    except Exception as exc:
        logger.warning("Aviso preparando decision HLS en Plex (%s): %s", item["rating_key"], exc)
    await _broadcast_room(channel_id)
    return item, next_ep


class TokenExchangeRequest(BaseModel):
    code: str


class LoadRoomRequest(BaseModel):
    rating_key: str
    host_user_id: str
    host_name: str
    locked: bool = True


class PublicLoadRoomRequest(BaseModel):
    rating_key: str
    user_id: str = "anon"
    user_name: str = "Invitado"
    auto_play: bool = False


class StreamRequest(BaseModel):
    viewer_id: str = "anon"
    quality: str = "auto"


class LockRoomRequest(BaseModel):
    locked: bool | None = None
    requester_id: str
    is_admin: bool = False
    new_host_id: str | None = None
    new_host_name: str | None = None


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "plex_configured": plex.is_configured,
        "discord_oauth_configured": bool(DISCORD_CLIENT_ID and DISCORD_CLIENT_SECRET),
    }


@app.get("/api/config")
async def public_config() -> dict[str, Any]:
    # Nunca exponer PLEX_TOKEN ni DISCORD_CLIENT_SECRET aquí.
    return {
        "client_id": DISCORD_CLIENT_ID,
        "plex_proxy_prefix": PLEX_PROXY_PREFIX,
        "plex_public_url": PLEX_PUBLIC_URL,
        "plex_configured": plex.is_configured,
        "quality_presets": [
            {"key": key, "label": info["label"]} for key, info in QUALITY_PRESETS.items()
        ],
    }


@app.post("/api/rooms/{channel_id}/stream")
async def create_viewer_stream(channel_id: str, body: StreamRequest) -> dict[str, Any]:
    room = rooms.get(channel_id)
    quality = normalize_quality(body.quality)
    viewer_hash = hashlib.sha1((body.viewer_id or "anon").encode("utf-8")).hexdigest()[:8]
    session_id = f"{room.playback_session_id}-{viewer_hash}"
    viewer_client_id = f"{plex.client_id}-{viewer_hash}"

    if room.media is None or not plex.is_configured:
        return {"stream_path": "", "quality": quality, "session_id": session_id}

    burn_subs = bool(room.selected_subtitle_id and room.selected_subtitle_id > 0)
    rating_key = str(room.media["rating_key"])
    source_height = room.media.get("video_height")
    source_bitrate_kbps = room.media.get("video_bitrate_kbps")
    try:
        await plex.prepare_transcode_decision(
            rating_key,
            session_id=session_id,
            client_id=viewer_client_id,
            burn_subtitles=burn_subs,
            quality=quality,
            source_height=source_height,
            source_bitrate_kbps=source_bitrate_kbps,
        )
    except Exception as exc:
        logger.warning(
            "Aviso preparando decision HLS por espectador (%s, q=%s): %s",
            rating_key,
            quality,
            exc,
        )

    stream_path = build_hls_relative_url(
        rating_key,
        plex_token=plex.token,
        session_id=session_id,
        client_id=viewer_client_id,
        burn_subtitles=burn_subs,
        quality=quality,
        source_height=source_height,
        source_bitrate_kbps=source_bitrate_kbps,
    )
    return {"stream_path": stream_path, "quality": quality, "session_id": session_id}


@app.get("/api/plex/search")
async def public_plex_search(
    q: str = Query(..., min_length=1, max_length=120),
    limit: int = Query(15, ge=1, le=25),
) -> dict[str, Any]:
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    try:
        items = await plex.search(q, limit=limit, include_shows=True)
    except Exception as exc:
        logger.warning("Error buscando catálogo en Plex '%s': %s", q, exc)
        raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc
    return {"items": items}


@app.get("/api/plex/shows/{show_rating_key}/episodes")
async def public_plex_show_episodes(show_rating_key: str) -> dict[str, Any]:
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    if not show_rating_key.isdigit():
        raise HTTPException(status_code=400, detail="rating_key inválido.")
    try:
        episodes = await plex.get_show_episodes(show_rating_key)
    except Exception as exc:
        logger.warning("Error leyendo episodios de la serie %s: %s", show_rating_key, exc)
        raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc
    return {"episodes": episodes}


@app.get("/api/plex/thumb")
async def public_plex_thumb(
    path: str = Query(..., min_length=1, max_length=400),
    w: int = Query(320, ge=64, le=1280),
    h: int = Query(480, ge=64, le=1280),
) -> Response:
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    cleaned = (path or "").strip()
    if not cleaned.startswith("/library/") or ".." in cleaned or "://" in cleaned:
        raise HTTPException(status_code=400, detail="Ruta de imagen inválida.")
    try:
        data, ctype = await plex.fetch_thumb(cleaned, width=w, height=h)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Error descargando miniatura Plex '%s': %s", cleaned, exc)
        raise HTTPException(status_code=502, detail="No se pudo obtener la imagen.") from exc
    return Response(
        content=data,
        media_type=ctype,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.post("/api/rooms/{channel_id}/load")
async def public_load_room(channel_id: str, body: PublicLoadRoomRequest) -> dict[str, Any]:
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    if not body.rating_key.strip().isdigit():
        raise HTTPException(status_code=400, detail="rating_key inválido.")

    room = rooms.get(channel_id)
    if room.media is not None and not room.can_control(body.user_id):
        raise HTTPException(status_code=403, detail="El control está bloqueado por el host actual.")

    async with _get_room_lock(channel_id):
        preserve_host = room.media is not None and not room.locked
        eff_locked = room.locked if room.media is not None else True
        try:
            item, _ = await _load_item_into_room(
                channel_id,
                body.rating_key.strip(),
                host_user_id=body.user_id or "anon",
                host_name=(body.user_name or "Invitado")[:60],
                locked=eff_locked,
                auto_play=body.auto_play,
                preserve_lock_and_host=preserve_host,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc

    await _broadcast_message(
        channel_id,
        {"type": "toast", "message": f"🎬 Cargado: {item['title']}"},
    )
    return {"ok": True, "state": _room_state_payload(channel_id, include_stream_url=False)}


@app.post("/api/discord/token")
async def exchange_discord_token(body: TokenExchangeRequest) -> JSONResponse:
    if not DISCORD_CLIENT_ID or not DISCORD_CLIENT_SECRET:
        raise HTTPException(
            status_code=503,
            detail="Falta configurar DISCORD_CLIENT_ID y DISCORD_CLIENT_SECRET en .env.",
        )
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            "https://discord.com/api/oauth2/token",
            data={
                "client_id": DISCORD_CLIENT_ID,
                "client_secret": DISCORD_CLIENT_SECRET,
                "grant_type": "authorization_code",
                "code": body.code,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    if resp.status_code >= 400:
        logger.warning("Fallo intercambio OAuth Discord (%s): %s", resp.status_code, resp.text[:300])
        raise HTTPException(status_code=400, detail="No se pudo validar el código OAuth de Discord.")
    data = resp.json()
    return JSONResponse({"access_token": data.get("access_token")})


# ----------------------------------------------------------------------
# Endpoints internos usados únicamente por Chiyo-Chan (red chiyo-net)
# ----------------------------------------------------------------------


@app.post("/internal/plex/pin")
async def internal_plex_pin_start(
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    try:
        return await plex.start_pin_auth()
    except Exception as exc:
        logger.warning("Error iniciando PIN auth de Plex: %s", exc)
        raise HTTPException(status_code=502, detail=f"Error iniciando auth con plex.tv: {exc}") from exc


@app.get("/internal/plex/pin/{pin_id}")
async def internal_plex_pin_check(
    pin_id: int,
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    try:
        account_token = await plex.check_pin_auth(pin_id)
    except Exception as exc:
        logger.warning("Error verificando PIN auth de Plex %s: %s", pin_id, exc)
        raise HTTPException(status_code=502, detail=f"Error verificando PIN en plex.tv: {exc}") from exc
    if not account_token:
        return {"authorized": False}
    try:
        server_token, server_name = await plex.resolve_server_access_token(account_token)
    except Exception as exc:
        logger.warning("No se pudo resolver accessToken del servidor Plex: %s", exc)
        server_token, server_name = account_token, ""
    await plex.set_token(server_token, account_token=account_token, server_name=server_name)
    logger.info(
        "Token oficial de aplicación Plex guardado en %s (servidor=%s).",
        PLEX_TOKEN_FILE,
        server_name or "desconocido",
    )
    return {"authorized": True, "server_name": server_name}


@app.get("/internal/plex/search")
async def internal_plex_search(
    q: str = Query(..., min_length=1, max_length=120),
    limit: int = Query(15, ge=1, le=25),
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    try:
        items = await plex.search(q, limit=limit)
    except Exception as exc:
        logger.warning("Error buscando en Plex '%s': %s", q, exc)
        raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc
    return {"items": items}


@app.get("/internal/plex/item/{rating_key}")
async def internal_plex_item(
    rating_key: str,
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    try:
        item = await plex.get_metadata(rating_key)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Error leyendo metadata Plex %s: %s", rating_key, exc)
        raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc
    return {"item": item}


@app.post("/internal/rooms/{channel_id}/load")
async def internal_load_room(
    channel_id: str,
    body: LoadRoomRequest,
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    if not plex.is_configured:
        raise HTTPException(status_code=503, detail="Plex no está configurado.")
    async with _get_room_lock(channel_id):
        try:
            await _load_item_into_room(
                channel_id,
                body.rating_key,
                host_user_id=body.host_user_id,
                host_name=body.host_name,
                locked=body.locked,
                auto_play=False,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc
    return {"ok": True, "state": _room_state_payload(channel_id, include_stream_url=False)}


@app.post("/internal/rooms/{channel_id}/lock")
async def internal_lock_room(
    channel_id: str,
    body: LockRoomRequest,
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    room = rooms.get(channel_id)
    if body.new_host_id is not None:
        ok, err = room.apply_action(
            body.requester_id,
            "transfer_host",
            {"new_host_id": body.new_host_id, "new_host_name": body.new_host_name or body.new_host_id},
            is_admin=body.is_admin,
        )
    else:
        ok, err = room.apply_action(
            body.requester_id,
            "toggle_lock",
            {"locked": body.locked},
            is_admin=body.is_admin,
        )
    if not ok:
        raise HTTPException(status_code=403, detail=err or "Acción no permitida.")
    await _broadcast_room(channel_id)
    return {"ok": True, "state": _room_state_payload(channel_id, include_stream_url=False)}


@app.get("/internal/rooms/{channel_id}/state")
async def internal_room_state(
    channel_id: str,
    x_watchparty_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    _verify_internal(x_watchparty_secret)
    return {"state": _room_state_payload(channel_id, include_stream_url=False)}


# ----------------------------------------------------------------------
# WebSocket de sincronización en tiempo real para la Activity
# ----------------------------------------------------------------------


@app.websocket("/ws/{channel_id}")
async def websocket_room(websocket: WebSocket, channel_id: str) -> None:
    await websocket.accept()
    cid = str(channel_id)
    room = rooms.get(cid)
    ws_connections.setdefault(cid, set()).add(websocket)

    viewer_key = uuid.uuid4().hex[:12]
    user_id = f"anon-{viewer_key}"
    user_name = "Invitado"

    await websocket.send_json({"type": "state", "state": _room_state_payload(cid)})

    try:
        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            action = str(msg.get("type") or "").strip().lower()

            if action == "ping":
                await websocket.send_json({"type": "pong"})
                continue

            if action == "join":
                user_id = str(msg.get("user_id") or user_id).strip()
                user_name = str(msg.get("name") or user_name).strip()[:60]
                room.viewers[viewer_key] = {"user_id": user_id, "name": user_name}
                await _broadcast_room(cid)
                continue

            if action == "set_tracks":
                if room.media is None:
                    await websocket.send_json({"type": "error", "message": "No hay nada cargado."})
                    continue
                if not room.can_control(user_id):
                    await websocket.send_json(
                        {"type": "error", "message": "El control está bloqueado por el host."}
                    )
                    continue
                audio_id = msg.get("audio_stream_id")
                sub_id = msg.get("subtitle_stream_id")
                part_id = room.media.get("part_id")
                try:
                    if part_id and plex.is_configured:
                        await plex.select_streams(
                            str(part_id),
                            audio_stream_id=int(audio_id) if audio_id is not None else None,
                            subtitle_stream_id=int(sub_id) if sub_id is not None else None,
                        )
                    if audio_id is not None:
                        room.selected_audio_id = int(audio_id)
                    if sub_id is not None:
                        room.selected_subtitle_id = int(sub_id)
                    room.rotate_session(preserve_position=True)
                    try:
                        burn_subs = bool(room.selected_subtitle_id and room.selected_subtitle_id > 0)
                        await plex.prepare_transcode_decision(
                            str(room.media["rating_key"]),
                            session_id=room.playback_session_id,
                            client_id=plex.client_id,
                            burn_subtitles=burn_subs,
                            source_height=room.media.get("video_height"),
                            source_bitrate_kbps=room.media.get("video_bitrate_kbps"),
                        )
                    except Exception as exc:
                        logger.warning("Aviso preparando decision HLS tras cambio de pistas: %s", exc)
                    await _broadcast_room(cid)
                except Exception as exc:
                    logger.warning("Error cambiando pistas en Plex: %s", exc)
                    await websocket.send_json(
                        {"type": "error", "message": f"No se pudieron cambiar las pistas: {exc}"}
                    )
                continue

            if action == "next_episode":
                if room.media is None:
                    await websocket.send_json({"type": "error", "message": "No hay nada cargado."})
                    continue
                if not room.can_control(user_id):
                    await websocket.send_json(
                        {"type": "error", "message": "El control está bloqueado por el host."}
                    )
                    continue
                async with _get_room_lock(cid):
                    nxt = room.next_episode
                    if not nxt:
                        await websocket.send_json(
                            {"type": "error", "message": "No hay un siguiente capítulo disponible."}
                        )
                        continue
                    try:
                        item, _ = await _load_item_into_room(
                            cid,
                            str(nxt["rating_key"]),
                            host_user_id=room.host_user_id or user_id,
                            host_name=room.host_name or user_name,
                            locked=room.locked,
                            auto_play=True,
                            preserve_lock_and_host=True,
                        )
                        await _broadcast_message(
                            cid,
                            {"type": "toast", "message": f"⏭️ Siguiente capítulo: {item['title']}"},
                        )
                    except Exception as exc:
                        logger.warning("Error avanzando al siguiente capítulo: %s", exc)
                        await websocket.send_json(
                            {"type": "error", "message": f"No se pudo cargar el siguiente capítulo: {exc}"}
                        )
                continue

            if action == "media_ended":
                ended_key = str(msg.get("rating_key") or "").strip()
                if not ended_key:
                    continue
                async with _get_room_lock(cid):
                    if room.media is None:
                        continue
                    if str(room.media.get("rating_key") or "") != ended_key:
                        # Otro espectador ya avanzó la sala.
                        continue
                    nxt = room.next_episode
                    if nxt:
                        try:
                            item, _ = await _load_item_into_room(
                                cid,
                                str(nxt["rating_key"]),
                                host_user_id=room.host_user_id or user_id,
                                host_name=room.host_name or user_name,
                                locked=room.locked,
                                auto_play=True,
                                preserve_lock_and_host=True,
                            )
                            await _broadcast_message(
                                cid,
                                {"type": "toast", "message": f"⏭️ Siguiente capítulo: {item['title']}"},
                            )
                        except Exception as exc:
                            logger.warning("Error auto-avanzando al siguiente capítulo: %s", exc)
                    elif room.playing:
                        room.apply_action(
                            room.host_user_id or user_id,
                            "pause",
                            {"position_sec": room.media.get("duration_sec") or room.effective_position()},
                            is_admin=True,
                        )
                        await _broadcast_room(cid)
                continue

            ok, err = room.apply_action(user_id, action, msg)
            if not ok:
                await websocket.send_json({"type": "error", "message": err or "Acción rechazada."})
                continue
            await _broadcast_room(cid)

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("WebSocket cerrado en sala %s: %s", cid, exc)
    finally:
        ws_connections.get(cid, set()).discard(websocket)
        if viewer_key in room.viewers:
            room.viewers.pop(viewer_key, None)
            await _broadcast_room(cid)
