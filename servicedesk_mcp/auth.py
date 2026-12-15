"""Служебные заголовки для вызовов ServiceDesk от имени владельца хода."""
from typing import NamedTuple

from .config import MCP_SERVICE_KEY, MCP_SERVICE_KEY_HEADER, MCP_TURN_TOKEN_HEADER
from .tickets.token import is_turn_token
from .util import _short_hash


class Auth(NamedTuple):
    headers: dict[str, str]
    cache_seed: str


def resolve_auth(raw_token: str) -> tuple[Auth | None, str | None]:
    if not is_turn_token(raw_token):
        return None, "Токен хода передан некорректно. Начните новый запрос."
    if not MCP_SERVICE_KEY:
        return None, "Служебный доступ не настроен на сервере. Обратитесь к администратору."
    return Auth(
        headers={MCP_SERVICE_KEY_HEADER: MCP_SERVICE_KEY, MCP_TURN_TOKEN_HEADER: raw_token},
        cache_seed=_short_hash(raw_token),
    ), None
