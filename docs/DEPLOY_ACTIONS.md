# Despliegue automático con GitHub Actions → GHCR + Watchtower

El workflow [`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml) publica imágenes Docker en **GitHub Container Registry (GHCR)** en cada `git push` a `main` (**0 secrets, 0 Tailscale, 0 llaves SSH, 0 puertos abiertos**).

1. **GitHub Actions (`validate`):** verifica sintaxis de Python (`py_compile`), JS (`node --check`) y Bash (`bash -n`).
2. **GitHub Actions (`publish`):** construye y publica usando el `GITHUB_TOKEN` integrado:
   - `ghcr.io/onlymikey/chiyo-bot:latest` (+ tag `sha-<commit>`)
   - `ghcr.io/onlymikey/chiyo-watchparty:latest` (+ tag `sha-<commit>`)
3. **Watchtower en `the-lab` (`chiyo-watchtower`):** revisa GHCR cada **120 s** solo por tráfico saliente; cuando detecta una imagen nueva, recrea únicamente los contenedores con el label `com.centurylinklabs.watchtower.enable=true` (`chiyo-bot`, `osaka-bot`, `chiyo-watchparty`), conservando intactos `.env` y `data/`.

> **¿Por qué `nickfedor/watchtower:latest`?**
> `the-lab` usa Docker Engine `29.10.2` (`MinAPI=1.40`), y el viejo `containrrr/watchtower` ya no está mantenido y falla con API `1.25`.

---

## Por qué es seguro (incluso en repo público)

- El workflow **no** tiene trigger `pull_request`: un PR externo nunca puede publicar imágenes.
- Solo compila con `GITHUB_TOKEN` (scoped a este repo).
- [`.dockerignore`](../.dockerignore) y [`watchparty/.dockerignore`](../watchparty/.dockerignore) excluyen `.env`, `data/`, `.git/`, etc. del contexto de build.
- `WATCHTOWER_LABEL_ENABLE=true` garantiza que Watchtower **jamás** toque otros servicios de `the-lab` (Immich, Nextcloud, Jellyfin, `linger-backend`, Lavalink, etc.).
- El contenedor no abre puertos nuevos ni usa SSH/Tailscale.

---

## Única revisión tras el primer `git push`

La primera vez que GitHub Actions publique ambos paquetes en GHCR, comprueba que sean **Public** (si GitHub los crea como Private por defecto, `the-lab` no podrá descargarlos sin login):

1. Ve a **GitHub → tu perfil → Packages**:
   - `chiyo-bot` → **Package settings** → **Change visibility** → **Public**
   - `chiyo-watchparty` → **Package settings** → **Change visibility** → **Public**

A partir de ese momento, cada `git push` a `main` actualiza automáticamente `chiyo-bot`, `osaka-bot` y `chiyo-watchparty` en `the-lab` en ~2 minutos.
