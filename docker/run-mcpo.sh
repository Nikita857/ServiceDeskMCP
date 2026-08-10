#!/bin/sh
# mcpo слушает только на loopback — наружу его отдаёт nginx на 443.
exec mcpo --host 127.0.0.1 --port 8000 --api-key "$MCPO_API_KEY" \
    --server-type sse -- "http://127.0.0.1:${MCP_PORT:-8001}/sse"
