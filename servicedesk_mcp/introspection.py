"""Проверка токена хода через ServiceDesk. Результат действует в пределах одного запроса."""
from dataclasses import dataclass, field

import httpx

from . import config
from .tickets.token import is_turn_token


@dataclass(frozen=True, slots=True)
class Turn:
    user_id: int
    conversation_id: int
    token: str = field(repr=False)


class AuthError(Exception):
    def __init__(self, status: int):
        self.status = status
        super().__init__(status)


async def introspect(token: str) -> Turn:
    if not is_turn_token(token):
        raise AuthError(401)
    if not config.MCP_SERVICE_KEY:
        raise AuthError(503)

    try:
        async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
            response = await client.post(config.INTROSPECTION_URL, headers={
                config.MCP_SERVICE_KEY_HEADER: config.MCP_SERVICE_KEY,
                config.MCP_TURN_TOKEN_HEADER: token,
            })
        if response.status_code in (401, 403):
            raise AuthError(response.status_code)
        if response.status_code != 200:
            raise AuthError(503)
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AuthError(503) from exc

    if not isinstance(data, dict) or type(data.get("active")) is not bool:
        raise AuthError(503)
    if not data["active"]:
        raise AuthError(401)
    for key in ("userId", "conversationId"):
        if type(data.get(key)) is not int or data[key] <= 0:
            raise AuthError(503)
    return Turn(data["userId"], data["conversationId"], token)


async def authorization_ready() -> bool:
    """Проверка канала до бэкенда и Redis без выпуска токена пользователя."""
    if not config.MCP_SERVICE_KEY:
        return False
    try:
        async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
            response = await client.post(config.READINESS_URL, headers={
                config.MCP_SERVICE_KEY_HEADER: config.MCP_SERVICE_KEY,
            })
        return response.status_code == 204
    except httpx.HTTPError:
        return False
