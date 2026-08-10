FROM python:3.11-slim

WORKDIR /app

# poppler-utils — рендер страниц PDF (pdf2image, get_page_screenshot).
# tesseract-ocr(-rus) — распознавание сканов (ocr_instruction).
# nginx — терминирует TLS на 443 и проксирует на mcpo (см. docker/nginx.conf).
# Отдельный ffmpeg не нужен: faster-whisper тянет его внутри PyAV (см. README «Расшифровка видео»).
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-rus \
        nginx \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY servicedesk_mcp servicedesk_mcp

# transcribe/ocr/documents — все опциональные группы тулов включены в боевой образ.
# mcpo — оборачивает SSE mcp-сервера в OpenAPI/REST с авторизацией по API-ключу.
RUN pip install --no-cache-dir ".[transcribe,ocr,documents]" mcpo

# BASE_DIR по умолчанию считается от каталога пакета (после pip install это site-packages),
# поэтому каталоги данных фиксируем явно и монтируем как volume именно по этим путям.
#
# MCP_HOST — loopback, не 0.0.0.0: mcp больше не публикуется наружу отдельно, к нему
# ходит только mcpo из того же контейнера. MCP_PORT=8001 — mcpo занимает 8000.
ENV MCP_HOST=127.0.0.1 \
    MCP_PORT=8001 \
    INSTRUCTIONS_DIR=/app/data/instructions \
    INSTRUCTIONS_IMAGES_DIR=/app/data/instructions_images \
    VIDEOS_DIR=/app/data/videos \
    DOCUMENT_TEMPLATES_DIR=/app/data/document_templates

RUN useradd -m mcp && \
    mkdir -p /app/data/instructions /app/data/instructions_images /app/data/videos /app/data/document_templates && \
    chown -R mcp:mcp /app

# --- nginx: TLS-терминация ---
# Каталог под сертификаты — пустой, реальные cert.pem/key.pem подкладываются снаружи
# через volume (см. README «Docker»), в образе и в git-репозитории их нет и не будет.
RUN mkdir -p /etc/nginx/ssl && \
    rm -f /etc/nginx/sites-enabled/default && \
    sed -i 's/^user www-data;/user mcp;/' /etc/nginx/nginx.conf && \
    chown -R mcp:mcp /var/log/nginx /var/lib/nginx /etc/nginx/ssl && \
    # Debian-пакет nginx (в отличие от официального образа) не линкует логи на
    # stdout/stderr — без этого его запросы не попадают в `docker logs`.
    rm -f /var/log/nginx/access.log /var/log/nginx/error.log && \
    ln -sf /dev/stdout /var/log/nginx/access.log && \
    ln -sf /dev/stderr /var/log/nginx/error.log

COPY docker/nginx.conf /etc/nginx/conf.d/mcp.conf
COPY docker/entrypoint.sh docker/run-mcp.sh docker/run-mcpo.sh /app/docker/
# sed на случай CRLF (Windows-чекаут с autocrlf) — иначе "#!/bin/bash\r" не парсится.
RUN sed -i 's/\r$//' /app/docker/entrypoint.sh /app/docker/run-mcp.sh /app/docker/run-mcpo.sh && \
    chmod +x /app/docker/entrypoint.sh /app/docker/run-mcp.sh /app/docker/run-mcpo.sh

# Контейнер стартует от root: nginx-мастеру нужны права на bind :443, воркеры nginx
# и процессы mcp/mcpo при этом всегда выполняются от непривилегированного mcp (см.
# docker/entrypoint.sh и `user mcp;` выше).
EXPOSE 443

ENTRYPOINT ["/app/docker/entrypoint.sh"]
