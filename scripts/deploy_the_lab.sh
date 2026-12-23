#!/usr/bin/env bash
set -euo pipefail

# Sincroniza el código local hacia the-lab SIN sobrescribir .env ni data/
# y reconstruye todos los contenedores (chiyo-bot, osaka-bot, lavalink, yt-cipher, watchparty).

REMOTE_HOST="${CHIYO_REMOTE_HOST:-mikey@the-lab}"
REMOTE_PORT="${CHIYO_REMOTE_PORT:-2222}"
REMOTE_DIR="${CHIYO_REMOTE_DIR:-~/containers/chiyo-bot}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "→ Sincronizando ${REPO_ROOT} -> ${REMOTE_HOST}:${REMOTE_DIR} (puerto ${REMOTE_PORT})..."
rsync -avz --delete \
  --exclude '.env' \
  --exclude '.env.*' \
  --exclude 'data/' \
  --exclude '.git/' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude '.pytest_cache/' \
  --exclude 'node_modules/' \
  -e "ssh -p ${REMOTE_PORT}" \
  "${REPO_ROOT}/" "${REMOTE_HOST}:${REMOTE_DIR}/"

echo "→ Reconstruyendo y levantando contenedores en ${REMOTE_HOST}..."
ssh -p "${REMOTE_PORT}" "${REMOTE_HOST}" "cd ${REMOTE_DIR} && docker compose up -d --build"

echo "→ Estado de contenedores:"
ssh -p "${REMOTE_PORT}" "${REMOTE_HOST}" "cd ${REMOTE_DIR} && docker compose ps"
