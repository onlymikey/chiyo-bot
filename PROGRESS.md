# PROGRESS — Chiyo-Chan & Osaka (La Pingüina)

## Fase 0 (Base) — Completada
- [x] `docker-compose.yml` con servicios `chiyo-bot` (`BOT_ROLE=primary`), `osaka-bot` (`BOT_ROLE=secondary`) y `lavalink` v4.
  - Sin puertos expuestos al host; comunicación interna en red Docker `chiyo-net` (`lavalink:2333`).
  - Directorio `./data` compartido para SQLite en modo WAL (`-wal` / `-shm`).
  - Volumen compartido `./data/tts_cache` montado en `:ro` para Lavalink y `rw` para ambos bots (listo para Fase 1).
  - Volumen nombrado `lavalink_plugins` para evitar conflictos de permisos al descargar plugins de Lavalink.
- [x] `Dockerfile` (Python 3.12-slim + `ffmpeg` + `tzdata` en `America/Mexico_City`) y `requirements.txt`.
- [x] `.env.example` (sin secretos reales) y `.gitignore` actualizado (preservando `.env` y `ROADMAP.md`).
- [x] `lavalink/application.yml` v4 con `youtube-plugin`, `lavasrc-plugin` (`spotify: false` por ahora) y `sources.local: true`.
- [x] `config.py` con soporte `America/Mexico_City`, `BOT_ROLE` y fallback automático de `DISCORD_TOKEN_CHIYO` / `DISCORD_TOKEN_OSAKA` a `CHIYO_BOT_TOKEN` / `OSAKA_BOT_TOKEN`.
- [x] `utils/db.py` (`aiosqlite` en modo `WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, tabla base `bot_meta`).
- [x] `utils/llm_client.py` (cliente `AsyncOpenAI` compatible con OpenAI; default Google AI Studio `gemini-2.5-flash`).
- [x] `main.py` con soporte dual (`primary` / `secondary`), logs en `America/Mexico_City` y sincronización de comandos sin duplicar `/ayuda` en Osaka.
- [x] `cogs/help.py` con comando efímero `/ayuda [modulo]`, autocomplete y `Select Menu` auto-alimentado por `HELP_METADATA`.

## Fase 1 — Progreso
- [x] **Módulo 1: Música** (Chiyo-Chan / `BOT_ROLE=primary`)
  - `utils/audio.py`: subclase `ChiyoPlayer(wavelink.Player)` con control de volumen lógico y hooks listos para TTS (`duck` / `unduck` / `begin_tts_interrupt` / `end_tts_interrupt`) sin pelear por la conexión de voz.
  - `cogs/music.py`: `/play` (búsqueda YouTube con fallback a SoundCloud, URLs directas, playlists y autocomplete), `/nowplaying` con botones interactivos (Pausa/Reanudar, Skip, Stop, Volumen -10%/+10%), `/queue` paginada, `/skip`, `/pause`, `/resume`, `/volumen`, `/loop` y `/stop`.
  - Desconexión automática por inactividad (cola terminada o bot sola en canal de voz tras `MUSIC_INACTIVITY_SECONDS`, default `180s`).
  - `main.py`: conexión no bloqueante a `http://lavalink:2333` (`wavelink.Pool.connect`) y carga de `cogs.music` únicamente en `primary`.
  - `docker-compose.yml` / `lavalink/application.yml`: servicio interno `yt-cipher` en `chiyo-net` (`remoteCipher`, sin puertos expuestos) para resolver el descifrado JS de YouTube.
  - Resiliencia de sesión Lavalink: watchdog cada 30s (`fetch_players`), listener `on_wavelink_node_closed`, reconexión serializada (`reconnect_lavalink`) y reintento automático en `/play` ante errores `404` / `ChannelTimeoutException` si se reinicia `lavalink`.
  - `cogs/help.py`: `/ayuda` detecta automáticamente `musica` y la mueve de "Próximamente" a "Módulos activos".
- [x] **Módulo 2: TTS** (`edge-tts` + audio ducking dual Chiyo-Chan / Osaka)
  - `utils/tts_engine.py`: voces neuronales en español (y extras), apodo limpio (`clean_speaker_name`), lectura opcional de emojis sin `:`, aviso de multimedia (adjuntos/stickers/GIFs/videos) y links, troceo para textos largos, síntesis a `/data/tts_cache` (`0644` para lectura `:ro` de Lavalink) y limpieza automática de temporales/huérfanos.
  - `utils/db.py`: tablas `tts_user_voices`, `tts_guild_settings` (con migración automática de `read_emojis`, `announce_media` y `speaker_repeat_threshold`), `tts_channels` y `tts_jobs` en SQLite WAL para persistencia y coordinación IPC.
  - `cogs/tts.py`: `/tts <texto>`, `/tts-voz`, `/tts-voz-global` (Admin), `/tts-config` (consulta pública / edición Admin), `/tts-canal <agregar|quitar|listar>`, lectura automática en canales vinculados (`Message Content Intent`), colas FIFO acotadas por `(guild, vc)` (`TTS_MAX_QUEUE_SIZE=5` anti-spam), verificación estricta de VC, anuncio inteligente de emisor por apodo con umbral, delegación automática de VC1→VC2 a Osaka, detección de canal lleno (`user_limit`) para que Chiyo-Chan maneje música + TTS, y `HELP_METADATA` (`key="tts"`).
  - `cogs/osaka_tts.py` + `main.py`: Osaka ahora reproduce TTS vía **Lavalink v4** compartido (`la-pinguina-lavalink-secondary`, soporte nativo **DAVE E2EE** que arregla el silencio de `FFmpegPCMAudio`), con watchdog/autorrecuperación de sesión y timeout extendido (`TTS_OSAKA_IDLE_SECONDS=900` / `TTS_INACTIVITY_SECONDS=900`, 15 min).
  - Fallback seguro vía Lavalink `local: true` (`/data/tts_cache`) pausando y reanudando la pista actual en el mismo timestamp cuando Osaka no está disponible.

## Pendientes — Fase 1 (v1 Completa)
Antes de implementar módulos que listen/consulten todos los miembros, activar en el Discord Developer Portal (para Chiyo-Chan):
- **Message Content Intent** (ya requerido desde Módulo 2 para `/tts-canal`).
- **Server Members Intent** (requerido para cumpleaños, roles/permisos y monitoreo de miembros).

Módulos pendientes en orden:
1. Módulo 3: Sleep Timer (`/sleep <minutos>` y `/sleep cancelar`).
2. Módulo 5: Ruleta colaborativa y duelos 1v1 (PPT, Gato, Conecta 4).
3. Módulo 6: Alertas y estado de servidores (`mcstatus` / `python-a2s`).
4. Módulos 10 y 11: Aniversario, cumpleaños, eventos y festivos MX (`holidays`).
5. Módulo 12: Stats musicales (Last.fm / Navidrome) y roast mensual/anual con `utils/llm_client.py`.
6. *(Opcional)* Habilitar `spotify: true` en `lavalink/application.yml` cuando se agreguen `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`.
