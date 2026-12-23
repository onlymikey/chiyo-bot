# Despliegue automático con GitHub Actions (Tailscale + SSH)

El workflow [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) se ejecuta en cada `git push` a `main` (y manualmente con `workflow_dispatch`):

1. **Valida sintaxis** (`py_compile`, `node --check`, `bash -n`).
2. **Se conecta a `the-lab` vía Tailscale** (sin abrir el puerto SSH a internet).
3. Ejecuta `cd ~/containers/chiyo-bot && ./scripts/update_on_server.sh` (`git pull --ff-only && docker compose up -d --build`).
4. Verifica `https://cine.onlymikey.dev/health`.

> El workflow **no** usa el trigger `pull_request`, así que es seguro aunque el repositorio sea público.

---

## Configuración de una sola vez

### 1. Tailscale (`tag:ci` + OAuth client)
En el panel de Tailscale → **Access controls (ACLs)**:
```jsonc
"tagOwners": {
  "tag:ci": ["autogroup:admin"]
},
"acls": [
  // Permite que el runner de GitHub Actions solo alcance SSH en the-lab (puerto 2222)
  { "action": "accept", "src": ["tag:ci"], "dst": ["100.73.70.88:2222"] }
]
```
Después ve a **Settings → OAuth clients → Generate OAuth client**:
- Scope: **`devices:core` (Write)** y **`auth_keys` (Write)** (solo con tag `tag:ci`).
- Guarda el **Client ID** y **Client Secret**.

### 2. Clave SSH dedicada de despliegue en `the-lab`
En tu PC (o en el mismo servidor) genera una llave exclusiva para CI:
```bash
ssh-keygen -t ed25519 -C "github-actions-chiyo-deploy" -f ~/.ssh/chiyo_deploy_key -N ""
```
Agrega el contenido de `~/.ssh/chiyo_deploy_key.pub` a `~/.ssh/authorized_keys` dentro de `the-lab`.

### 3. Secrets en GitHub
En tu repo `onlymikey/chiyo-bot` → **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Valor |
| --- | --- |
| `TS_OAUTH_CLIENT_ID` | Client ID del OAuth client de Tailscale |
| `TS_OAUTH_SECRET` | Client Secret del OAuth client de Tailscale |
| `DEPLOY_SSH_KEY` | Contenido completo de `~/.ssh/chiyo_deploy_key` (llave **privada**) |
| `DEPLOY_HOST` *(opcional)* | `100.73.70.88` (default ya configurado) |
| `DEPLOY_PORT` *(opcional)* | `2222` (default ya configurado) |
| `DEPLOY_USER` *(opcional)* | `mikey` (default ya configurado) |

### 4. Activar `git` en `the-lab` (después de hacer `git push`)
Primero haz `git add`, `git commit` y `git push origin main` desde tu PC. Luego, en `the-lab`:
```bash
cd ~/containers/chiyo-bot
./scripts/init_git_on_server.sh
```
Esto enlaza la carpeta con `origin/main` **sin tocar `.env` ni `data/`**. A partir de ese momento, cada `git push` a `main` desplegará automáticamente.
