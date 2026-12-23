# Guía de configuración — Cine / Watch Party (Discord Activity + Plex)

El contenedor `watchparty` y el cog `/cine` ya están implementados y corren en la red interna `chiyo-net` **sin ocupar la voz de Chiyo-Chan ni de Osaka** y **sin exponer puertos al host**.

---

## 1. En el servidor Plex de tu amigo (`plex.onlymikey.dev`)

El stream de video va directo desde su IP pública (para no saturar ni violar el túnel de Cloudflare). Discord obliga a que el endpoint sea **HTTPS válido**.

1. En **Cloudflare DNS**, crea un registro `A` para `plex.onlymikey.dev` apuntando a la **IP pública** de tu amigo en modo **DNS only (nube gris)**.
2. En el router de tu amigo, redirige los puertos `80` y `443` TCP a la máquina donde corre Plex.
3. Instala **Caddy** en esa máquina y usa la configuración de [`docs/Caddyfile.plex.example`](Caddyfile.plex.example).
4. Verifica que `https://plex.onlymikey.dev/identity` responda con XML válido.

---

## 2. Autorizar Plex con flujo oficial PIN/OAuth (sin copiar tokens)

No necesitas sacar ningún `X-Plex-Token` del XML:
1. Una vez levantado el bot, ejecuta **`/cine auth-plex`** en Discord (solo Admin).
2. Pulsa **Autorizar en Plex** e inicia sesión con una cuenta que tenga acceso al servidor de tu amigo.
3. Pulsa **Ya autoricé (verificar)**. El token de aplicación se guarda de forma persistente en `data/plex_auth.json` (`chmod 600`) y el backend ejecuta `/video/:/transcode/universal/decision` antes de cada `start.m3u8` para máxima compatibilidad remota.
z

## 3. Crear el túnel de Cloudflare (`cine.onlymikey.dev`)

Solo el HTML/JS y el WebSocket de sincronización pasan por Cloudflare Tunnel (tráfico mínimo).

1. Entra a **Cloudflare Zero Trust** → **Networks** → **Tunnels** → **Create a tunnel**.
2. Nómbralo `chiyo-watchparty` y copia el **`TUNNEL_TOKEN`**.
3. En **Public Hostname**, agrega:
   - Subdomain: `cine`
   - Domain: `onlymikey.dev`
   - Service: `http://watchparty:8080`
4. Pega el token en `.env` como `CLOUDFLARE_TUNNEL_TOKEN=...`.

---

## 4. Activar la Activity en Discord Developer Portal (misma app de Chiyo-Chan)

1. Ve a `https://discord.com/developers/applications` → tu app de **Chiyo-Chan**.
2. En **Activities → Settings**, activa **Enable Activities**.
3. En **Activities → URL Mappings**, agrega exactamente estos dos mapeos:
   - **Prefix:** `/` → **Target:** `cine.onlymikey.dev`
   - **Prefix:** `/plex` → **Target:** `plex.onlymikey.dev`
4. En **OAuth2**, copia tu **Client ID** y **Client Secret** a `.env`, y agrega como Redirect URL:
   - `https://cine.onlymikey.dev` (y `https://<CLIENT_ID>.discordsays.com` si Discord te lo pide).

---

## 5. Variables en `.env`

```env
PLEX_URL=https://plex.onlymikey.dev
PLEX_PUBLIC_URL=https://plex.onlymikey.dev
PLEX_TOKEN=tu_plex_token
DISCORD_CLIENT_ID=id_de_la_app_de_chiyo
DISCORD_CLIENT_SECRET=secret_de_la_app_de_chiyo
WATCHPARTY_INTERNAL_SECRET=una_clave_larga_aleatoria
CLOUDFLARE_TUNNEL_TOKEN=eyJ...
```

---

## 6. Levantar todo

```bash
# Construir e iniciar Chiyo, Osaka, Lavalink, yt-cipher y WatchParty
docker compose up -d --build

# Iniciar también el túnel de Cloudflare (requiere CLOUDFLARE_TUNNEL_TOKEN en .env)
docker compose --profile tunnel up -d
```

## 7. Uso en Discord

1. Entra a un canal de voz de *La Pingüina*.
2. Ejecuta `/cine ver titulo:<película>` y pulsa **Reproducir en mi VC**.
3. Abre el botón **🚀 Actividades** en el canal de voz y lanza **Chiyo-Chan Watch Party**.
4. Controles extra desde chat: `/cine estado`, `/cine lock`, `/cine unlock`, `/cine transferir @usuario`.
