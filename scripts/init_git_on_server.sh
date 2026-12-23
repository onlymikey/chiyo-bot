#!/usr/bin/env bash
set -euo pipefail

# Ejecutar UNA SOLA VEZ dentro de the-lab (en ~/containers/chiyo-bot)
# DESPUÉS de haber hecho git push de tus cambios locales a origin/main.
# Mantiene intactos .env, data/ y cualquier archivo ignorado por .gitignore.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_URL="${CHIYO_REPO_URL:-https://github.com/onlymikey/chiyo-bot.git}"

cd "${REPO_ROOT}"

if [ -d ".git" ]; then
  echo "Este directorio ya es un repositorio git:"
  git remote -v
  exit 0
fi

echo "→ Inicializando git en ${REPO_ROOT} (sin tocar .env ni data/)..."
git init -b main
git remote add origin "${REPO_URL}"
git fetch origin main

echo "→ Alineando índice y archivos versionados con origin/main..."
git reset --mixed origin/main
git checkout -- .

echo "→ Estado final:"
git status -sb
echo "Listo. A partir de ahora ./scripts/update_on_server.sh funciona con git pull --ff-only."
