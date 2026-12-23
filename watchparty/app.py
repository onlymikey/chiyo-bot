from __future__ import annotations

import hmac
import logging
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from plex_client import PlexClient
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
ws_connections: dict[str, set[WebSocket]] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info(
        "Watch Party iniciado | plex=%s | public_url=%s | oauth=%s",
        "ok" if plex.is_configured else "pendiente",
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


async def _broadcast_room(channel_id: str) -> None:
    conns = list(ws_connections.get(str(channel_id)) or ())
    if not conns:
        return
    payload = {"type": "state", "state": _room_state_payload(channel_id)}
    stale: list[WebSocket] = []
    for ws in conns:
        try:
            await ws.send_json(payload)
        except Exception:
            stale.append(ws)
    for ws in stale:
        ws_connections.get(str(channel_id), set()).discard(ws)


class TokenExchangeRequest(BaseModel):
    code: str


class LoadRoomRequest(BaseModel):
    rating_key: str
    host_user_id: str
    host_name: str
    locked: bool = True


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
    }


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
        token = await plex.check_pin_auth(pin_id)
    except Exception as exc:
        logger.warning("Error verificando PIN auth de Plex %s: %s", pin_id, exc)
        raise HTTPException(status_code=502, detail=f"Error verificando PIN en plex.tv: {exc}") from exc
    if not token:
        return {"authorized": False}
    await plex.set_token(token)
    logger.info("Token oficial de aplicación Plex guardado correctamente en %s.", PLEX_TOKEN_FILE)
    return {"authorized": True}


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
    try:
        item = await plex.get_metadata(body.rating_key)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando Plex: {exc}") from exc

    room = rooms.get(channel_id)
    room.load_media(
        item,
        host_user_id=body.host_user_id,
        host_name=body.host_name,
        locked=body.locked,
    )
    try:
        burn_subs = bool(room.selected_subtitle_id and room.selected_subtitle_id > 0)
        await plex.prepare_transcode_decision(
            str(item["rating_key"]),
            session_id=room.playback_session_id,
            client_id=plex.client_id,
            burn_subtitles=burn_subs,
        )
    except Exception as exc:
        logger.warning("Aviso preparando decision HLS en Plex (%s): %s", item["rating_key"], exc)
    await _broadcast_room(channel_id)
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
