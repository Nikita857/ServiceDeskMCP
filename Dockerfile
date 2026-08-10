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
# mcpo — оборачивает SSE mcp-сервера в OpenAPI/REST с авторизацией по API-ключу.
RUN pip install --no-cache-dir ".[transcribe,ocr,documents]" mcpo

# BASE_DIR по умолчанию считается от каталога пакета (после pip install это site-packages),
# поэтому каталоги данных фиксируем явно и монтируем как volume именно по этим путям.
#
# MCP_HOST — loopback: mcp наружу из контейнера не смотрит, к нему ходит только mcpo
# из того же контейнера. MCP_PORT=8001 — mcpo занимает 8000.
ENV MCP_HOST=127.0.0.1 \
    MCP_PORT=8001 \
    INSTRUCTIONS_DIR=/app/data/instructions \
    INSTRUCTIONS_IMAGES_DIR=/app/data/instructions_images \
    VIDEOS_DIR=/app/data/videos \
    DOCUMENT_TEMPLATES_DIR=/app/data/document_templates

RUN useradd -m mcp && \
    mkdir -p /app/data/instructions /app/data/instructions_images /app/data/videos /app/data/document_templates && \
    chown -R mcp:mcp /app

COPY docker/entrypoint.sh docker/run-mcp.sh docker/run-mcpo.sh /app/docker/
# sed на случай CRLF (Windows-чекаут с autocrlf) — иначе "#!/bin/sh\r" не парсится.
RUN sed -i 's/\r$//' /app/docker/entrypoint.sh /app/docker/run-mcp.sh /app/docker/run-mcpo.sh && \
    chmod +x /app/docker/entrypoint.sh /app/docker/run-mcp.sh /app/docker/run-mcpo.sh && \
    chown -R mcp:mcp /app/docker

# TLS и публичный домен — забота реверс-прокси перед этим контейнером (см. README
# «Docker»), сам он живёт в общей docker-сети и отдаёт mcpo только на 8000.
USER mcp
EXPOSE 8000

ENTRYPOINT ["/app/docker/entrypoint.sh"]
