#!/bin/bash
# Единый контейнер: mcp (uvicorn/SSE, 127.0.0.1:8001) -> mcpo (127.0.0.1:8000) -> nginx (:443, TLS).
# nginx стартует master-процессом от root (иначе не забиндить 443), сам процесс
# при этом сконфигурирован опустить воркеры до пользователя mcp (см. docker/nginx.conf
# и `user mcp;` в /etc/nginx/nginx.conf). mcp/mcpo всегда выполняются от mcp через su.
set -euo pipefail

MCP_PORT="${MCP_PORT:-8001}"

su -p -s /bin/sh mcp /app/docker/run-mcp.sh &
MCP_PID=$!

echo "Waiting for MCP server on 127.0.0.1:${MCP_PORT}..."
ready=0
for _ in $(seq 1 30); do
    if python3 -c "import socket; socket.create_connection(('127.0.0.1', ${MCP_PORT}), timeout=1)" 2>/dev/null; then
        ready=1
        break
    fi
    sleep 1
done
if [ "$ready" -ne 1 ]; then
    echo "MCP server did not start in time" >&2
    exit 1
fi

su -p -s /bin/sh mcp /app/docker/run-mcpo.sh &
MCPO_PID=$!

nginx -g "daemon off;" &
NGINX_PID=$!

trap 'kill -TERM "$MCP_PID" "$MCPO_PID" "$NGINX_PID" 2>/dev/null || true' TERM INT

wait -n "$MCP_PID" "$MCPO_PID" "$NGINX_PID"
EXIT_CODE=$?
kill -TERM "$MCP_PID" "$MCPO_PID" "$NGINX_PID" 2>/dev/null || true
exit "$EXIT_CODE"
