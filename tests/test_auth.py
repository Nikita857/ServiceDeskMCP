"""
Сборка заголовков аутентификации MCP → бэкенд.

Здесь проверяется главное свойство миграции: при токене хода наружу не уходит ни JWT
пользователя, ни id диалога как источник личности. И обратное — пока в промпт
подставляется JWT, старый путь продолжает работать: на этом держится независимый выкат
бэкенда и MCP.
"""
import pytest

from conftest import jwt
from servicedesk_mcp import auth as auth_module
from servicedesk_mcp.auth import resolve_auth
from servicedesk_mcp.tickets import token as token_module
from servicedesk_mcp.config import (
    MCP_CONVERSATION_ID_HEADER,
    MCP_SERVICE_KEY_HEADER,
    MCP_TURN_TOKEN_HEADER,
)

TURN_TOKEN = "sdt_" + "aB3dEfGhIjKlMnOpQrStUvWxYz012345"
SERVICE_KEY = "тестовый-служебный-ключ"


@pytest.fixture
def service_key(monkeypatch):
    """
    Ключ импортируется по значению в два модуля (`auth` и legacy-`tickets.token`),
    поэтому подменять надо оба: в проде они читают одну и ту же константу конфига,
    а в тесте патч одного модуля второй не видит.
    """
    monkeypatch.setattr(auth_module, "MCP_SERVICE_KEY", SERVICE_KEY)
    monkeypatch.setattr(token_module, "MCP_SERVICE_KEY", SERVICE_KEY)
    return SERVICE_KEY


# --- новая схема: токен хода -------------------------------------------------------------

def test_turn_token_gives_service_headers(service_key):
    auth, problem = resolve_auth(TURN_TOKEN)

    assert problem is None
    assert auth.headers[MCP_TURN_TOKEN_HEADER] == TURN_TOKEN
    assert auth.headers[MCP_SERVICE_KEY_HEADER] == SERVICE_KEY


def test_turn_token_never_sends_authorization(service_key):
    """JWT-заголовка быть не должно: ровно эту утечку миграция и убирает."""
    auth, _ = resolve_auth(TURN_TOKEN)

    assert "Authorization" not in auth.headers


def test_turn_token_ignores_conversation_id(service_key):
    """Личность резолвит бэкенд по записи токена — id диалога в заголовках не участвует."""
    auth, _ = resolve_auth(TURN_TOKEN, conversation_id=999)

    assert MCP_CONVERSATION_ID_HEADER not in auth.headers


def test_turn_token_survives_model_decoration(service_key):
    """Модель копирует значение из текста и приклеивает оформление — это надо пережить."""
    auth, problem = resolve_auth(f'  "{TURN_TOKEN}"  ')

    assert problem is None
    assert auth.headers[MCP_TURN_TOKEN_HEADER] == TURN_TOKEN


def test_turn_token_without_service_key_fails_loudly(monkeypatch):
    """Без служебного ключа новый путь не работает — повторять вызов бессмысленно."""
    monkeypatch.setattr(auth_module, "MCP_SERVICE_KEY", "")

    auth, problem = resolve_auth(TURN_TOKEN)

    assert auth is None
    assert "не настроен" in problem


def test_cache_seed_does_not_leak_token(service_key):
    """Затравка ключей кэша попадает в имена файлов и логи — сам секрет туда нельзя."""
    auth, _ = resolve_auth(TURN_TOKEN)

    assert TURN_TOKEN not in auth.cache_seed
    assert auth.cache_seed not in TURN_TOKEN


# --- старая схема: JWT (DEPRECATED, до шага 5) -------------------------------------------

def test_jwt_still_works_without_conversation_id(monkeypatch):
    monkeypatch.setattr(auth_module, "MCP_SERVICE_KEY", "")
    token = jwt()

    auth, problem = resolve_auth(token)

    assert problem is None
    assert auth.headers["Authorization"] == f"Bearer {token}"


def test_jwt_with_conversation_id_uses_legacy_service_scheme(service_key):
    auth, problem = resolve_auth(jwt(), conversation_id=42)

    assert problem is None
    assert auth.headers[MCP_CONVERSATION_ID_HEADER] == "42"
    assert "Authorization" not in auth.headers


# --- мусор от модели ---------------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "   ", "{{token}}", "не токен вовсе", "sdt_короткий"])
def test_garbage_is_rejected_with_explanation(value, service_key):
    auth, problem = resolve_auth(value)

    assert auth is None
    assert problem


@pytest.mark.parametrize("value", ["", "{{token}}", "very_strong_token"])
def test_unexpanded_prompt_variable_is_rejected_even_with_conversation_id(value, service_key):
    """
    Регрессия: раньше такое значение вместе с conversation_id собирало валидные служебные
    заголовки по старой схеме, запрос молча проходил, и сломанный промпт не был виден.
    """
    auth, problem = resolve_auth(value, conversation_id=42)

    assert auth is None
    assert problem
