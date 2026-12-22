#!/bin/sh
set -eu

fail() { echo "Invalid DEV configuration: $1" >&2; exit 1; }
case "$DEV_API_HOST" in
    ''|*[!a-zA-Z0-9.-]*|.*|*.) fail DEV_API_HOST ;;
esac
case "$(echo "$DEV_API_HOST" | tr '[:upper:]' '[:lower:]')" in
    sd.bormash.ru|192.168.0.111|localhost|127.*|backend|mcp-dev|gateway-dev) fail DEV_API_HOST ;;
esac
export DEV_API_TLS_NAME="${DEV_API_TLS_NAME:-$DEV_API_HOST}"
case "$DEV_API_TLS_NAME" in
    ''|*[!a-zA-Z0-9.-]*|.*|*.) fail DEV_API_TLS_NAME ;;
esac
case "$DEV_API_PORT" in
    ''|*[!0-9]*) fail DEV_API_PORT ;;
esac
[ "$DEV_API_PORT" -ge 1 ] && [ "$DEV_API_PORT" -le 65535 ] || fail DEV_API_PORT
case "$DEV_MCP_EDGE_KEY" in
    *[!a-f0-9]*) fail DEV_MCP_EDGE_KEY ;;
esac
[ "${#DEV_MCP_EDGE_KEY}" = 64 ] || fail DEV_MCP_EDGE_KEY

export DEV_RAGFLOW_URL="${DEV_RAGFLOW_URL:-}"
DEV_RAGFLOW_URL=${DEV_RAGFLOW_URL%/}
if [ -n "$DEV_RAGFLOW_URL" ]; then
    case "$DEV_RAGFLOW_URL" in
        *[!a-zA-Z0-9.:/_-]*) fail RAGFLOW_URL ;;
    esac
    echo "$DEV_RAGFLOW_URL" | grep -Eq '^https?://[A-Za-z0-9._-]+(:[0-9]{1,5})?(/[A-Za-z0-9._-]+)*$' || fail RAGFLOW_URL
fi

exec /docker-entrypoint.sh nginx -g 'daemon off;'
