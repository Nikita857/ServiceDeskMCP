#!/bin/bash
# mcp (uvicorn/SSE, 127.0.0.1:8001) -> mcpo (0.0.0.0:8000). Оба процесса выполняются
# от непривилегированного пользователя mcp (USER в Dockerfile) — TLS и публичный
# домен целиком на реверс-прокси перед этим контейнером (см. README «Docker»).
set -euo pipefail

MCP_PORT="${MCP_PORT:-8001}"

/app/docker/run-mcp.sh &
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

/app/docker/run-mcpo.sh &
MCPO_PID=$!

trap 'kill -TERM "$MCP_PID" "$MCPO_PID" 2>/dev/null || true' TERM INT

wait -n "$MCP_PID" "$MCPO_PID"
EXIT_CODE=$?
kill -TERM "$MCP_PID" "$MCPO_PID" 2>/dev/null || true
exit "$EXIT_CODE"
