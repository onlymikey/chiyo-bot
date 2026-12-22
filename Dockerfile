FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Mexico_City

RUN apt-get update && apt-get install -y --no-install-recommends \
    tzdata \
    ffmpeg \
    && ln -snf /usr/share/zoneinfo/America/Mexico_City /etc/localtime \
    && echo "America/Mexico_City" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py main.py ./
COPY utils/ ./utils/
COPY cogs/ ./cogs/

CMD ["python", "main.py"]
