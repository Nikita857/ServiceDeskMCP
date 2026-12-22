FROM python:3.11-slim

WORKDIR /app

# poppler-utils — рендер страниц PDF (pdf2image, get_page_screenshot).
# tesseract-ocr(-rus) — распознавание сканов (ocr_instruction).
# curl/ca-certificates — только для загрузки officecli ниже, apt-пакета для него нет.
# libicu-dev — без него officecli (self-contained .NET) падает при старте с невнятной
# ошибкой Globalization/ICU. На практике libicu уже тянется транзитивно через poppler/
# tesseract, но зависимость от чужого пакета — случайность: уберут их из списка выше —
# officecli молча сломается. Ставим явно; -dev, а не голый рантайм-пакет, потому что имя
# версионного рантайм-пакета (libicu76 и т.п.) меняется при каждом мажорном апдейте ICU
# в Debian, а libicu-dev как мета-зависимость тянет актуальную версию без ручного пиннинга.
# Отдельный ffmpeg не нужен: faster-whisper тянет его внутри PyAV (см. README «Расшифровка видео»).
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        poppler-utils \
        tesseract-ocr \
        tesseract-ocr-rus \
        curl \
        ca-certificates \
        libicu-dev \
    && rm -rf /var/lib/apt/lists/*

# officecli (github.com/iOfficeAI/OfficeCLI) — движок заполнения docx/xlsx/pptx, см.
# servicedesk_mcp/documents/officecli.py. Кладём бинарник на этапе сборки образа и
# сверяем контрольную сумму из релиза, а не полагаемся на auto-install пакета
# officecli-sdk в рантайме: у контейнера нет исходящей сети, а установка «на лету»
# от имени non-root mcp — лишняя точка отказа. Версию фиксируем явно, чтобы обновление
# CLI было осознанным шагом, а не сюрпризом при пересборке образа.
ARG OFFICECLI_VERSION=v1.0.143
RUN curl -fsSL -o /usr/local/bin/officecli \
        "https://github.com/iOfficeAI/OfficeCLI/releases/download/${OFFICECLI_VERSION}/officecli-linux-x64" && \
    curl -fsSL -o /tmp/officecli.sha256sums \
        "https://github.com/iOfficeAI/OfficeCLI/releases/download/${OFFICECLI_VERSION}/SHA256SUMS" && \
    grep "officecli-linux-x64$" /tmp/officecli.sha256sums | sed 's/officecli-linux-x64$/officecli/' \
        | (cd /usr/local/bin && sha256sum -c -) && \
    chmod +x /usr/local/bin/officecli && \
    rm /tmp/officecli.sha256sums

COPY pyproject.toml ./
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_DEFAULT_TIMEOUT=60
# Слой зависимостей сохраняется при изменениях исходного кода.
RUN --mount=type=cache,target=/root/.cache/pip \
    python -c 'import tomllib; p=tomllib.load(open("pyproject.toml","rb")); d=p["project"]; print(*p["build-system"]["requires"], "wheel", *d["dependencies"], *(r for group in ("transcribe","ocr","documents") for r in d["optional-dependencies"][group]), sep="\n")' > /tmp/mcp-requirements.txt && \
    python -m pip install --disable-pip-version-check --retries 2 -r /tmp/mcp-requirements.txt

COPY servicedesk_mcp servicedesk_mcp
RUN --network=none python -m pip install --no-build-isolation --no-index --no-deps .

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
