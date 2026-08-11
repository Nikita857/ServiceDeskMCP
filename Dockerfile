FROM python:3.11-slim

WORKDIR /app

# poppler-utils — рендер страниц PDF (pdf2image, get_page_screenshot).
# tesseract-ocr(-rus) — распознавание сканов (ocr_instruction).
# Отдельный ffmpeg не нужен: faster-whisper тянет его внутри PyAV (см. README «Расшифровка видео»).
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY servicedesk_mcp servicedesk_mcp

# transcribe/ocr/documents — все опциональные группы тулов включены в боевой образ.
RUN pip install --no-cache-dir ".[transcribe,ocr,documents]"

# BASE_DIR по умолчанию считается от каталога пакета (после pip install это site-packages),
# поэтому каталоги данных фиксируем явно и монтируем как volume именно по этим путям.
#
# MCP_HOST=0.0.0.0 — сервер слушает на всех интерфейсах контейнера: наружу из docker-сети
# порт всё равно не публикуется (см. compose.yml), к нему по имени сервиса ходит только
# сайдкар mcp-nginx (TLS + проверка заголовка авторизации, см. README «Docker»).
ENV MCP_HOST=0.0.0.0 \
    MCP_PORT=8001 \
    INSTRUCTIONS_DIR=/app/data/instructions \
    INSTRUCTIONS_IMAGES_DIR=/app/data/instructions_images \
    VIDEOS_DIR=/app/data/videos \
    DOCUMENT_TEMPLATES_DIR=/app/data/document_templates

RUN useradd -m mcp && \
    mkdir -p /app/data/instructions /app/data/instructions_images /app/data/videos /app/data/document_templates && \
    chown -R mcp:mcp /app

COPY docker/run-mcp.sh /app/docker/
# sed на случай CRLF (Windows-чекаут с autocrlf) — иначе "#!/bin/sh\r" не парсится.
RUN sed -i 's/\r$//' /app/docker/run-mcp.sh && \
    chmod +x /app/docker/run-mcp.sh && \
    chown -R mcp:mcp /app/docker

# TLS, публичный домен и авторизация — забота сайдкара mcp-nginx перед этим контейнером
# (см. README «Docker»); сам он живёт в общей docker-сети и наружу не публикуется.
USER mcp
EXPOSE 8001

ENTRYPOINT ["/app/docker/run-mcp.sh"]
