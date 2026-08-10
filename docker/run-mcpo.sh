#!/bin/sh
# 0.0.0.0 — другие контейнеры в docker-сети (реверс-прокси) достают mcpo по имени
# сервиса, а не через loopback контейнера.
exec mcpo --host 0.0.0.0 --port 8000 --api-key "$MCPO_API_KEY" \
    --server-type sse -- "http://127.0.0.1:${MCP_PORT:-8001}/sse"
