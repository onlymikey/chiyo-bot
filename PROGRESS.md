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
- [x] `cogs/help.py` con comando efímero `/ayuda [modulo]`, autocomplete, `Select Menu` auto-alimentado por `HELP_METADATA` y paginación automática (`_add_chunked_fields`) para evitar el límite de 1024 caracteres por field en Discord.

## Fase 1 — Progreso
- [x] **Módulo 1: Música** (Chiyo-Chan / `BOT_ROLE=primary`)
  - `utils/audio.py`: subclase `ChiyoPlayer(wavelink.Player)` con control de volumen lógico y hooks listos para TTS (`duck` / `unduck` / `begin_tts_interrupt` / `end_tts_interrupt`) sin pelear por la conexión de voz.
  - `cogs/music.py`: `/conectar`, `/desconectar`, `/play` (búsqueda YouTube con fallback a SoundCloud, URLs directas, playlists y autocomplete), `/nowplaying` con botones interactivos (Pausa/Reanudar, Skip, Stop, Volumen -10%/+10%), `/queue` paginada, `/skip`, `/pause`, `/resume`, `/volumen`, `/loop` y `/stop`.
  - Soporte multi-instancia completo en **VC #2 con Osaka**: `utils/music_helpers.py` compartido + tabla IPC `osaka_commands` en SQLite WAL (`utils/db.py`); cuando Chiyo-Chan está ocupada en VC #1, Osaka atiende tanto **música** (con su propio *Now Playing* rosa y botones nativos) como **TTS** en VC #2 sin duplicar slash commands.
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
- [x] **Módulo 3: Sleep Timer** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `cogs/sleep.py`: grupo `/sleep` con `/sleep iniciar <1-360>`, `/sleep estado` y `/sleep cancelar` (exclusivo de quien creó el timer), usando `ZoneInfo("America/Mexico_City")` (`CST`/`CDT`) y `HELP_METADATA` (`key="sleep"`).
  - Desconexión **en seco** (sin aviso previo): limpia cola/estado TTS (`TTSCog.clear_vc_state`), detiene música/cola vía `MusicCog.stop_and_disconnect`, desconecta a todos en el VC (`move_to(None)` si hay permiso **Mover miembros**) y deja un registro silencioso (`silent=True`).
  - Autocancelación si Chiyo-Chan se desconecta (`/stop` o manual) o si el canal de voz queda sin humanos.
- [x] **Módulo 5: Ruleta colaborativa y Duelos 1v1** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `utils/games_logic.py`: lógica pura sin dependencias de Discord (`evaluate_rps`, `TicTacToeBoard`, `Connect4Board`).
  - `cogs/games.py`: `/ruleta [titulo]` (modal multilínea, añadir entre varios, girar / quitar ganadora y girar / cerrar exclusivo del dueño) y `/duelo <ppt|gato|conecta4> @rival` con reto Aceptar/Rechazar, validación estricta de turnos/jugadores, temporizador por turno (`15s` Gato, `30s` Conecta 4), rendirse, timeouts limpios, revancha mutua y `HELP_METADATA` (`key="duelos"`).
- [x] **Módulo 6: Alertas y Estado de Servidores** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `requirements.txt`: añadidos `mcstatus>=11.1.0` y `python-a2s>=1.4.0` (consultas salientes, sin agentes ni puertos nuevos).
  - `utils/db.py`: tablas `game_servers` y `server_monitor_config` en SQLite WAL.
  - `utils/server_query.py`: consultas asíncronas para Minecraft Java (`async_lookup`/`async_status`/fallback `async_query`), Minecraft Bedrock y Source/Steam (A2S), validación de `host:puerto` (IPv4/dominio/IPv6) y diff de estado/jugadores.
  - `cogs/server_monitor.py`: `/status [nombre]`, `/server agregar|quitar|listar|alertas|panel`, polling configurable (`SERVER_MONITOR_INTERVAL_SECONDS=45`), anti-flap de 2 fallos antes de alertar offline, semilla silenciosa al arrancar, panel permanente auto-actualizable y `HELP_METADATA` (`key="servidores"`).
- [x] **Módulos 10 y 11: Aniversario, Cumpleaños, Eventos y Festivos MX** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `requirements.txt`: añadido `holidays>=0.65`.
  - `utils/db.py`: tablas `birthdays` y `calendar_config` en SQLite WAL (con deduplicación `last_announced_date`).
  - `utils/calendar_mx.py`: festivos oficiales MX (`language="es"`), fechas culturales editables, manejo de `29/02`, puentes (lunes/viernes), cálculo de aniversario y mensajes contextuales cálidos (`SPECIAL_MESSAGES_MX` + `build_holiday_context_message`).
  - `cogs/calendar_events.py`: `/cumple registrar|listar|borrar`, `/calendario hoy|proximos|canal|probar [publicar]`, validación explícita de permisos (`Ver canal`/`Enviar mensajes`/`Insertar enlaces`), reintento automático si falla por `403` o red (solo marca `last_announced_date` al entregar), tarea matutina diaria en `America/Mexico_City` (`CALENDAR_DAILY_HOUR=9`, `CALENDAR_DAILY_MINUTE=0`), sin requerir `Server Members Intent`, y `HELP_METADATA` (`key="calendario"`).
- [x] **Alertas públicas de The Lab** (`cogs/lab_alerts.py`, `utils/lab_health.py`): cola persistente en SQLite (`lab_pending_alerts`), consolidación de corte+regreso cuando el router pierde internet, detección de reinicio/corte inesperado vía `lab_last_heartbeat` + `lab_clean_shutdown`, aviso de desconexión/reconexión `>= 60s` y validación de permisos en `/lab alertas`.
- [x] **Módulo 12: Stats Musicales y Roast Semanal/Mensual/Anual** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `utils/llm_client.py`: soporte opcional de `response_format` (con fallback si el proveedor lo rechaza) y reintentos con backoff ante `429` (`RateLimitError`).
  - `utils/db.py`: tablas `music_roast_users` (columna `music_username` con migración automática desde `lastfm_username`), `music_roast_config`, `music_snapshots`, `roast_results` y `roast_awards` en SQLite WAL.
  - `utils/listenbrainz.py`: cliente asíncrono público de **ListenBrainz** (gratis, **sin API key**, `Semaphore(3)`), fallback a `listens` recientes cuando ClickHouse devuelve `204` para cuentas nuevas, 9 categorías oficiales de roast + premios clásicos/inventados (`normalize_awards`, `build_annual_palmares`), llaves de periodo, extractor robusto de JSON, batching y resumen de patrones históricos acumulados.
  - `cogs/music_roast.py`: todo unificado bajo `/roast`: `registrar|desvincular|stats|usuarios` (sin LLM, con asignación/retiro automático del rol `@Roasted`), `premios [usuario] [anio]` (vitrina personal o palmarés del servidor), `canal|ahora` (con `ROAST_OWNER_ID = 356635618090024964` hardcodeado en `/roast ahora` y ping `@Roasted` al publicar), premios clásicos + inventados por la IA guardados en `roast_awards`, **Palmarés del año** en el roast anual, scheduler automático en `America/Mexico_City` (semanal dom 21:00, mensual día 1 20:00, anual 31 dic 20:00), votación interactiva de categorías y `HELP_METADATA` (`key="roast"`).
- [x] Comando `/ping` en `cogs/help.py` (latencia WebSocket + API).

## Pendientes — Fase 1 (v1 Completa)
Antes de implementar módulos que listen/consulten todos los miembros, activar en el Discord Developer Portal (para Chiyo-Chan):
- **Message Content Intent** (ya requerido desde Módulo 2 para `/tts-canal`).
- *(Opcional futuro)* **Server Members Intent** solo si algún módulo de Fase 2 lo necesita.

Módulos pendientes en orden:
1. *(Opcional)* Integrar Navidrome (Subsonic API) como fuente adicional en `cogs/music_roast.py`.
2. *(Opcional)* Habilitar `spotify: true` en `lavalink/application.yml` cuando se agreguen `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`.

## Fase 2 — Progreso
- [x] **Leaderboard local + Duelos externos permitidos** (`Chiyo-Chan` / `BOT_ROLE=primary`)
  - `config.py` / `.env.example`: variable opcional `LICHESS_API_TOKEN` para salas automáticas de Lichess.
  - `utils/db.py`: tablas `game_matches` (con índice único parcial para deduplicar `external_match_id`), `game_player_stats` (con `metrics_json` para APM/PPS/VS, jugadas y turnos) y `game_external_links` en SQLite WAL.
  - `utils/external_games.py`: parsers y clientes asíncronos para **Lichess** (`/api/challenge/open` + `/game/export`), **Pokémon Showdown** (`replay.pokemonshowdown.com/*.json`) y **TETR.IO `.ttrm`** (soporta esquemas v2 `leaderboard`, v1 `endcontext` y `game.rounds`).
  - `cogs/games.py`: todos los duelos nativos (`ppt`, `gato`, `conecta4`) ahora guardan resultados en SQLite; nuevos comandos `/duelo ajedrez`, `/duelo pokemon` y `/duelo tetrio`.
  - `cogs/leaderboard.py`: `/ranking top [juego]`, `/ranking perfil [usuario]`, `/ranking versus @rival [juego]` y `/ranking vincular <plataforma> <usuario>` con `HELP_METADATA` (`key="ranking"`).
- [ ] Módulos IA del roadmap: *The Archivist*, Periódico del servidor y Tribunal comunitario.

## Módulo X: Cine / Watch Party (Discord Activity + Plex)
- [x] Servicio separado `watchparty/` (FastAPI + WebSocket + frontend con `@discord/embedded-app-sdk` y `hls.js` empaquetados localmente, bound solo a `127.0.0.1:8088` para `cloudflared` del host).
- [x] Flujo oficial **Plex App PIN/OAuth** (`/cine auth-plex`) con `data/plex_auth.json` persistente (resuelve `accessToken` específico para servidores compartidos) y llamada previa a `/video/:/transcode/universal/decision` para HLS remoto estable.
- [x] Watch Party v2/v3: selector de calidad individual por espectador con **tope estricto de 1080p** (`Auto (máx. 1080p)` con tope `5 Mbps` si el archivo supera `6.5 Mbps` o `1080p`, `1080p (6 Mbps)`, `720p`, `480p`, `360p` con sesiones HLS independientes), barras laterales/superiores en **negro puro** (`#000`), soporte **móvil** (`100dvh`, `safe-area-inset`, controles táctiles centrales `-10s`/`Play`/`+10s`, HUD de `6s` sin carrera `touchstart`/`click`, gestos tap/doble-tap, bottom-sheet para ajustes, catálogo pantalla completa y rotación libre en Discord Mobile), manejo de internet lento/buffering (buffer `hls.js` ajustado `20s/45s`, catch-up suave por `playbackRate` `1.06`/`0.94` sin vaciar el buffer, pausa de re-sync durante buffering y sugerencia de bajar calidad), modo cine/zen para iframe de Discord, auto-avance al siguiente capítulo en series (con lock por sala, botón **Reproducir ahora** corregido fuera del stacking context de `#stage` y tarjeta flotante **Up Next**), botones **Saltar intro / outro / créditos** desde marcadores reales de Plex (`includeMarkers=1`), proxy seguro de miniaturas (`/api/plex/thumb` sin exponer `X-Plex-Token`), rediseño cinema-grade del reproductor (HUD flotante auto-ocultable, íconos SVG, scrubber interactivo con buffer y tooltip, popover de ajustes, atajos de teclado y catálogo visual con pósters y pestañas de temporadas).
- [x] Cog `cogs/cine.py` (`/cine ver <titulo>` con autocomplete en vivo desde Plex y botón de invitación `🚀 Abrir Watch Party`, `/cine auth-plex`, `/cine lock`, `/cine unlock`, `/cine transferir`, `/cine estado`), sin ocupar voz ni bloquear música/TTS.
- [x] Despliegue y CI/CD: `.dockerignore` + `watchparty/.dockerignore`, workflow `.github/workflows/deploy.yml` (GitHub Actions → GHCR con **0 secrets**, solo `push` a `main` / `workflow_dispatch`), servicio `watchtower` (`nickfedor/watchtower:latest`, `WATCHTOWER_LABEL_ENABLE=true`, compatible con Docker Engine 29.10.2) en `docker-compose.yml`, guía `docs/DEPLOY_ACTIONS.md` y scripts auxiliares en `scripts/`.
- [x] `docker-compose.yml`: servicios `watchparty` y `cloudflared` (perfil opcional `tunnel`).
- [x] Guía de despliegue: `docs/WATCHPARTY_SETUP.md` y `docs/Caddyfile.plex.example` (desplegado y verificado en vivo en `https://cine.onlymikey.dev` y `https://plex.onlymikey.dev`).
