from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

import edge_tts

logger = logging.getLogger(__name__)

# Voces neuronales gratuitas verificadas de edge-tts (prioridad español).
TTS_VOICES: tuple[tuple[str, str], ...] = (
    ("es-MX-DaliaNeural", "México — Dalia (Femenina)"),
    ("es-MX-JorgeNeural", "México — Jorge (Masculina)"),
    ("es-ES-ElviraNeural", "España — Elvira (Femenina)"),
    ("es-ES-AlvaroNeural", "España — Álvaro (Masculina)"),
    ("es-AR-ElenaNeural", "Argentina — Elena (Femenina)"),
    ("es-AR-TomasNeural", "Argentina — Tomás (Masculina)"),
    ("es-CO-SalomeNeural", "Colombia — Salomé (Femenina)"),
    ("es-CO-GonzaloNeural", "Colombia — Gonzalo (Masculina)"),
    ("es-CL-CatalinaNeural", "Chile — Catalina (Femenina)"),
    ("es-CL-LorenzoNeural", "Chile — Lorenzo (Masculina)"),
    ("es-PE-CamilaNeural", "Perú — Camila (Femenina)"),
    ("es-PE-AlexNeural", "Perú — Alex (Masculina)"),
    ("es-VE-PaolaNeural", "Venezuela — Paola (Femenina)"),
    ("es-VE-SebastianNeural", "Venezuela — Sebastián (Masculina)"),
    ("es-US-PalomaNeural", "EE. UU. Español — Paloma (Femenina)"),
    ("es-US-AlonsoNeural", "EE. UU. Español — Alonso (Masculina)"),
    ("en-US-AriaNeural", "Inglés (US) — Aria (Femenina)"),
    ("en-US-GuyNeural", "Inglés (US) — Guy (Masculina)"),
    ("ja-JP-NanamiNeural", "Japonés — Nanami (Femenina)"),
    ("ja-JP-KeitaNeural", "Japonés — Keita (Masculina)"),
)

_VOICE_MAP: dict[str, str] = dict(TTS_VOICES)

_CODE_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_URL_RE = re.compile(r"(?:https?://\S+|www\.\S+)", re.IGNORECASE)
_MEDIA_URL_RE = re.compile(
    r"(?:https?://(?:[\w.-]+\.)?(?:tenor\.com|giphy\.com|klipy\.com)/\S+"
    r"|https?://\S+\.(?:gif|png|jpe?g|webp|mp4|mov|webm)(?:\?\S*)?)",
    re.IGNORECASE,
)
_CUSTOM_EMOJI_RE = re.compile(r"<a?:(\w+):\d+>")
_SHORTCODE_EMOJI_RE = re.compile(r":([A-Za-z0-9_]{2,32}):")
_RAW_MENTION_RE = re.compile(r"<(?:@!?|@&|#)\d+>")
_MARKDOWN_RE = re.compile(r"[*_~|]+")
# Bloques Unicode típicos de emojis/pictogramas (se quitan cuando read_emojis=False).
_UNICODE_EMOJI_RE = re.compile(
    "["
    "\U0001F1E6-\U0001F1FF"
    "\U0001F300-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U0000FE0E-\U0000FE0F"
    "\U0000200D"
    "\U000020E3"
    "]+",
    flags=re.UNICODE,
)
_REPEATED_PUNCT_RE = re.compile(r"([!?.,;:])\1{2,}")
_WHITESPACE_RE = re.compile(r"\s+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")


def is_valid_voice(voice: str) -> bool:
    return voice in _VOICE_MAP


def voice_label(voice: str) -> str:
    return _VOICE_MAP.get(voice, voice)


def _truncate_clean(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    last_space = truncated.rfind(" ")
    if last_space > max_chars // 2:
        truncated = truncated[:last_space]
    return truncated.rstrip(" ,;:") + "..."


def clean_speaker_name(display_name: str, fallback: str = "Alguien") -> str:
    """Limpia el apodo de servidor para que se pronuncie de forma natural."""
    text = _CUSTOM_EMOJI_RE.sub(" ", display_name or "")
    text = _UNICODE_EMOJI_RE.sub(" ", text)
    text = _SHORTCODE_EMOJI_RE.sub(" ", text)
    text = _MARKDOWN_RE.sub("", text)
    text = re.sub(r"[\[\]{}()<>]+", " ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip(" .,-_:")
    if not text or not any(ch.isalnum() for ch in text):
        return fallback
    return text[:40]


def clean_tts_text(
    raw_text: str,
    *,
    max_chars: int = 500,
    read_emojis: bool = True,
) -> str:
    """Limpia URLs, bloques de código, markdown y (opcionalmente) emojis antes de sintetizar."""
    if not raw_text:
        return ""

    text = _CODE_BLOCK_RE.sub(" ", raw_text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _MEDIA_URL_RE.sub(" ", text)
    text = _URL_RE.sub(" un link ", text)
    text = _RAW_MENTION_RE.sub(" ", text)

    if read_emojis:
        text = _CUSTOM_EMOJI_RE.sub(lambda m: f" {m.group(1).replace('_', ' ')} ", text)
        text = _SHORTCODE_EMOJI_RE.sub(lambda m: f" {m.group(1).replace('_', ' ')} ", text)
    else:
        text = _CUSTOM_EMOJI_RE.sub(" ", text)
        text = _SHORTCODE_EMOJI_RE.sub(" ", text)
        text = _UNICODE_EMOJI_RE.sub(" ", text)

    text = _MARKDOWN_RE.sub("", text)
    text = _REPEATED_PUNCT_RE.sub(r"\1\1", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()

    # Si no queda ningún carácter alfanumérico (solo signos/emojis unicode), evaluar si read_emojis aplica.
    has_alnum = any(ch.isalnum() for ch in text)
    has_unicode_emoji = bool(_UNICODE_EMOJI_RE.search(text))
    if not has_alnum and not (read_emojis and has_unicode_emoji):
        return ""

    return _truncate_clean(text, max_chars)


def prepare_tts_message(
    raw_text: str,
    *,
    has_attachments: bool = False,
    has_stickers: bool = False,
    read_emojis: bool = True,
    announce_media: bool = True,
    speaker_name: str | None = None,
    max_chars: int = 500,
) -> str:
    """Construye la frase final a leer incluyendo avisos de multimedia, links, emojis y emisor."""
    raw = raw_text or ""
    found_media_url = bool(_MEDIA_URL_RE.search(raw))
    raw_without_media = _MEDIA_URL_RE.sub(" ", raw)
    found_regular_url = bool(_URL_RE.search(raw_without_media))
    has_media = has_attachments or has_stickers or found_media_url

    # Texto sin URLs para detectar si el mensaje fue exclusivamente un enlace.
    text_no_urls = _URL_RE.sub(" ", raw_without_media)
    cleaned_no_urls = clean_tts_text(text_no_urls, max_chars=max_chars, read_emojis=read_emojis)
    only_link = found_regular_url and not cleaned_no_urls

    # Si solo contenía un link (sin otro texto), usar phrasing natural.
    if only_link and not (has_media and announce_media):
        if speaker_name:
            return _truncate_clean(f"{speaker_name} envió un link", max_chars)
        return "Envió un link"

    cleaned_body = clean_tts_text(raw, max_chars=max_chars, read_emojis=read_emojis)

    # Si el usuario subió multimedia + solo un link (sin otro texto).
    if only_link and has_media and announce_media:
        if speaker_name:
            return _truncate_clean(f"{speaker_name} envió un archivo multimedia y un link", max_chars)
        return "Envió un archivo multimedia y un link"

    if has_media and announce_media:
        if cleaned_body:
            if speaker_name:
                return _truncate_clean(
                    f"{speaker_name} envió un archivo multimedia y dice: {cleaned_body}",
                    max_chars,
                )
            return _truncate_clean(f"Envió un archivo multimedia: {cleaned_body}", max_chars)
        if speaker_name:
            return _truncate_clean(f"{speaker_name} envió un archivo multimedia", max_chars)
        return "Envió un archivo multimedia"

    if not cleaned_body:
        return ""

    if speaker_name:
        return _truncate_clean(f"{speaker_name} dice: {cleaned_body}", max_chars)
    return cleaned_body


def split_text_chunks(text: str, max_chunk_chars: int = 220) -> list[str]:
    """Divide textos largos en fragmentos naturales para evitar límites de edge-tts."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chunk_chars:
        return [cleaned]

    chunks: list[str] = []
    current = ""

    def _push_long_piece(piece: str) -> None:
        nonlocal current
        words = piece.split(" ")
        for word in words:
            if not word:
                continue
            if len(word) > max_chunk_chars:
                if current:
                    chunks.append(current)
                    current = ""
                for idx in range(0, len(word), max_chunk_chars):
                    chunks.append(word[idx : idx + max_chunk_chars])
                continue
            candidate = f"{current} {word}".strip() if current else word
            if len(candidate) <= max_chunk_chars:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = word

    for sentence in _SENTENCE_SPLIT_RE.split(cleaned):
        sentence = sentence.strip()
        if not sentence:
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= max_chunk_chars:
            current = candidate
        elif len(sentence) <= max_chunk_chars:
            if current:
                chunks.append(current)
            current = sentence
        else:
            _push_long_piece(sentence)

    if current:
        chunks.append(current)

    return chunks


def cleanup_files(paths: Iterable[Path | str]) -> None:
    """Elimina archivos temporales de TTS ignorando si ya fueron borrados."""
    for item in paths:
        path = Path(item)
        if path.name == ".gitkeep":
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("No se pudo eliminar temporal TTS %s: %s", path, exc)


def cleanup_stale_cache(cache_dir: Path, max_age_seconds: int = 600) -> int:
    """Limpia archivos tts_*.mp3 huérfanos más viejos que max_age_seconds."""
    if not cache_dir.exists():
        return 0
    now = time.time()
    removed = 0
    for entry in cache_dir.glob("tts_*.mp3"):
        try:
            if now - entry.stat().st_mtime > max_age_seconds:
                entry.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


_FFMPEG_TTS_FILTER = (
    "aformat=sample_rates=48000:channel_layouts=stereo,"
    "afade=t=in:st=0:d=0.02,"
    "adelay=60|60,apad=pad_dur=0.12,"
    "asetpts=PTS-STARTPTS"
)


async def _polish_audio_with_ffmpeg(path: Path) -> None:
    """Convierte a 48kHz estéreo con micro-fades y silencio inicial/final para evitar pops."""
    tmp_path = path.with_name(f"{path.stem}_polished.mp3")
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-af",
            _FFMPEG_TTS_FILTER,
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(tmp_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=10.0)
        if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
            os.replace(tmp_path, path)
            return
    except TimeoutError:
        if proc is not None and proc.returncode is None:
            proc.kill()
            await proc.wait()
        logger.warning("Timeout puliendo clip TTS con ffmpeg: %s", path.name)
    except Exception as exc:
        logger.warning("No se pudo pulir clip TTS con ffmpeg (%s): %s", path.name, exc)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


async def synthesize_chunks(chunks: list[str], voice: str, cache_dir: Path) -> list[Path]:
    """Genera archivos MP3 en cache_dir con permisos legibles para Lavalink (:ro) y Osaka."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    job_token = uuid.uuid4().hex[:12]
    created: list[Path] = []

    try:
        for idx, chunk in enumerate(chunks):
            out_path = cache_dir / f"tts_{job_token}_{idx}.mp3"
            communicate = edge_tts.Communicate(text=chunk, voice=voice)
            await communicate.save(str(out_path))
            await _polish_audio_with_ffmpeg(out_path)
            try:
                os.chmod(out_path, 0o644)
            except OSError:
                pass
            created.append(out_path)
    except Exception:
        cleanup_files(created)
        raise

    return created
