#!/usr/bin/env bash
set -euo pipefail

# Ejecutar DENTRO de the-lab cuando ~/containers/chiyo-bot sea un clone de GitHub.
# Mantiene .env y data/ intactos (están en .gitignore).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

cd "${REPO_ROOT}"

if [ ! -d ".git" ]; then
  echo "ERROR: ${REPO_ROOT} no es un repositorio git todavía."
  echo "Para migrar este directorio a git pull, clona https://github.com/onlymikey/chiyo-bot.git y conserva tu .env y data/."
  exit 1
fi

echo "→ Descargando últimos cambios desde origin..."
git pull --ff-only

echo "→ Reconstruyendo y reiniciando todos los servicios..."
docker compose up -d --build

echo "→ Estado actual:"
docker compose ps
