# Etapa 1: Empaquetar @discord/embedded-app-sdk y hls.js localmente (sin CDNs externos).
FROM node:20-alpine AS vendor
WORKDIR /build
RUN npm init -y >/dev/null 2>&1 \
    && npm install --no-audit --no-fund @discord/embedded-app-sdk hls.js esbuild \
    && mkdir -p /vendor \
    && printf "export * from '@discord/embedded-app-sdk';\n" > entry.js \
    && ./node_modules/.bin/esbuild entry.js \
        --bundle \
        --format=esm \
        --platform=browser \
        --minify \
        --outfile=/vendor/discord-sdk.js \
    && cp ./node_modules/hls.js/dist/hls.min.js /vendor/hls.min.js

# Etapa 2: Backend FastAPI + WebSocket de sincronización + archivos estáticos.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Mexico_City

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && ln -snf /usr/share/zoneinfo/America/Mexico_City /etc/localtime \
    && echo "America/Mexico_City" > /etc/timezone

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py plex_client.py room_manager.py ./
COPY static ./static
COPY --from=vendor /vendor ./static/vendor

EXPOSE 8080

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8080"]
