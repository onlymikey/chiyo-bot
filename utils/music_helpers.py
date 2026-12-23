from __future__ import annotations

import logging
from typing import Any

import discord
import wavelink

from config import settings
from utils.audio import ChiyoPlayer, build_progress_bar, format_duration, get_track_extra

logger = logging.getLogger(__name__)

MUSIC_COLOR = discord.Color.from_rgb(87, 167, 217)
OSAKA_MUSIC_COLOR = discord.Color.from_rgb(231, 127, 173)
QUEUE_PAGE_SIZE = 10


def is_url(text: str) -> bool:
    lowered = text.lower().strip()
    return lowered.startswith("http://") or lowered.startswith("https://")


def is_spotify_url(text: str) -> bool:
    return "open.spotify.com/" in text.lower()


def is_youtube_track(track: wavelink.Playable) -> bool:
    source = (getattr(track, "source", "") or "").lower()
    if "youtube" in source:
        return True
    uri = (track.uri or "").lower()
    return "youtube.com/" in uri or "youtu.be/" in uri


def loop_mode_label(mode: wavelink.QueueMode) -> str:
    if mode == wavelink.QueueMode.loop:
        return "🔂 Canción"
    if mode == wavelink.QueueMode.loop_all:
        return "🔁 Cola"
    return "➡️ Off"


def attach_requester_dict(
    track: wavelink.Playable,
    requester_id: int | None,
    requester_name: str,
) -> None:
    track.extras = {
        "requester_id": requester_id,
        "requester_name": requester_name,
    }


def human_members_in(channel: discord.abc.GuildChannel | None) -> list[discord.Member]:
    if channel is None or not hasattr(channel, "members"):
        return []
    return [m for m in channel.members if not m.bot]


def is_lavalink_ready() -> bool:
    return any(node.status == wavelink.NodeStatus.CONNECTED for node in wavelink.Pool.nodes.values())


def get_chiyo_player(guild: discord.Guild | None) -> ChiyoPlayer | None:
    if guild is None:
        return None
    vc = guild.voice_client
    if isinstance(vc, ChiyoPlayer) and vc.connected:
        return vc
    return None


def is_vc_full_for(
    channel: discord.VoiceChannel | discord.StageChannel,
    bot_user_id: int | None,
) -> bool:
    """True si el canal alcanzó su user_limit y ese bot NO está ya dentro."""
    if not isinstance(channel, discord.VoiceChannel) or channel.user_limit <= 0:
        return False
    if bot_user_id is not None and any(m.id == bot_user_id for m in channel.members):
        return False
    return len(channel.members) >= channel.user_limit


async def search_tracks(query: str) -> wavelink.Search:
    """Busca pista o playlist por URL directa o texto (YouTube con fallback a SoundCloud)."""
    cleaned = query.strip()
    if is_url(cleaned):
        return await wavelink.Playable.search(cleaned)

    try:
        results = await wavelink.Playable.search(cleaned, source=wavelink.TrackSource.YouTube)
        if results:
            return results
    except wavelink.LavalinkLoadException as exc:
        logger.warning("Fallo búsqueda YouTube para %r (%s); intentando SoundCloud.", cleaned, exc)

    return await wavelink.Playable.search(cleaned, source=wavelink.TrackSource.SoundCloud)


async def try_soundcloud_fallback(
    player: ChiyoPlayer,
    failed_track: wavelink.Playable,
    *,
    bot_label: str = "Chiyo-Chan",
) -> bool:
    """Intenta reproducir un respaldo de SoundCloud si una pista de YouTube falla."""
    if not is_youtube_track(failed_track):
        return False
    if get_track_extra(failed_track, "sc_fallback_tried", False):
        return False

    author = (failed_track.author or "").strip()
    queries = [f"{failed_track.title} {author}".strip()]
    if author:
        queries.append(failed_track.title.strip())

    sc_track: wavelink.Playable | None = None
    for q in queries:
        if not q:
            continue
        try:
            results = await wavelink.Playable.search(q, source=wavelink.TrackSource.SoundCloud)
            if results and not isinstance(results, wavelink.Playlist):
                sc_track = results[0]
                break
        except Exception as exc:
            logger.warning("Fallo búsqueda de respaldo en SoundCloud para %r: %s", q, exc)

    if sc_track is None:
        return False

    sc_track.extras = {
        "requester_id": get_track_extra(failed_track, "requester_id"),
        "requester_name": get_track_extra(failed_track, "requester_name", "Desconocido"),
        "sc_fallback_tried": True,
    }

    try:
        if not player.playing and player.current is None:
            await player.play(sc_track, volume=player.user_volume)
        else:
            player.queue.put_at(0, sc_track)
    except Exception as exc:
        logger.warning(
            "[%s] No se pudo iniciar respaldo SoundCloud para '%s': %s",
            bot_label,
            failed_track.title,
            exc,
        )
        return False

    logger.info(
        "[%s] Fallback SoundCloud aplicado en guild %s: '%s' -> '%s'",
        bot_label,
        player.guild.id,
        failed_track.title,
        sc_track.title,
    )
    if player.home_channel is not None:
        try:
            await player.home_channel.send(
                f"☁️ YouTube bloqueó **{failed_track.title}**; usando respaldo de SoundCloud: **{sc_track.title}**."
            )
        except discord.HTTPException:
            pass
    return True


def build_now_playing_embed(
    player: ChiyoPlayer,
    track: wavelink.Playable,
    *,
    stopped: bool = False,
    bot_label: str = "Chiyo-Chan",
    color: discord.Color | None = None,
) -> discord.Embed:
    status_title = (
        "⏹️ Reproducción detenida"
        if stopped
        else ("⏸️ En pausa" if player.paused else f"🎵 Sonando ahora ({bot_label})")
    )
    track_link = f"[{track.title}]({track.uri})" if track.uri else f"**{track.title}**"
    requester = get_track_extra(track, "requester_name", "Desconocido")

    embed = discord.Embed(
        title=status_title,
        description=f"{track_link}\npor **{track.author or 'Artista desconocido'}**",
        color=discord.Color.dark_grey() if stopped else (color or MUSIC_COLOR),
    )

    if track.is_stream:
        progress_text = "🔴 En vivo"
    else:
        pos_str = format_duration(player.position)
        len_str = format_duration(track.length)
        bar = build_progress_bar(player.position, track.length)
        progress_text = f"`{bar}`\n`{pos_str} / {len_str}`"

    if not stopped:
        embed.add_field(name="Progreso", value=progress_text, inline=False)

    vol_label = f"{player.user_volume}%"
    if player.is_ducked:
        vol_label += " (ducked)"
    embed.add_field(name="Volumen", value=vol_label, inline=True)
    embed.add_field(name="Repetición", value=loop_mode_label(player.queue.mode), inline=True)
    embed.add_field(name="En cola", value=f"{len(player.queue)} canción(es)", inline=True)
    embed.add_field(name="Pedida por", value=str(requester), inline=True)

    if track.artwork:
        embed.set_thumbnail(url=track.artwork)

    now_str = settings.now().strftime("%H:%M %Z")
    embed.set_footer(text=f"La Pingüina • {bot_label} • {now_str}")
    return embed


def serialize_track(track: wavelink.Playable) -> dict[str, Any]:
    return {
        "title": track.title,
        "author": track.author or "Artista desconocido",
        "uri": track.uri or "",
        "length": int(track.length or 0),
        "is_stream": bool(track.is_stream),
        "artwork": track.artwork or "",
        "requester_name": str(get_track_extra(track, "requester_name", "Desconocido")),
    }
