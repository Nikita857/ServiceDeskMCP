import pytest

from conftest import jwt
from servicedesk_mcp import auth as auth_module
from servicedesk_mcp.auth import resolve_auth
from servicedesk_mcp.config import (
    MCP_SERVICE_KEY_HEADER,
    MCP_TURN_TOKEN_HEADER,
)

TURN_TOKEN = "sdt_" + "aB3dEfGhIjKlMnOpQrStUvWxYz012345"
SERVICE_KEY = "тестовый-служебный-ключ"


@pytest.fixture
def service_key(monkeypatch):
    monkeypatch.setattr(auth_module, "MCP_SERVICE_KEY", SERVICE_KEY)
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


def test_turn_token_never_sends_conversation_id(service_key):
    auth, _ = resolve_auth(TURN_TOKEN)
    assert "X-MCP-Conversation-Id" not in auth.headers


def test_decorated_token_is_invalid(service_key):
    auth, problem = resolve_auth(f'  "{TURN_TOKEN}"  ')
    assert auth is None
    assert problem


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


def test_jwt_is_rejected_even_with_service_key(service_key):
    auth, problem = resolve_auth(jwt())
    assert auth is None
    assert problem


def test_jwt_is_rejected_without_service_key(monkeypatch):
    monkeypatch.setattr(auth_module, "MCP_SERVICE_KEY", "")
    auth, problem = resolve_auth(jwt())
    assert auth is None
    assert problem


# --- мусор от модели ---------------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "   ", "{{token}}", "не токен вовсе", "sdt_короткий"])
def test_garbage_is_rejected_with_explanation(value, service_key):
    auth, problem = resolve_auth(value)

    assert auth is None
    assert problem


@pytest.mark.parametrize("value", ["", "{{token}}", "very_strong_token"])
def test_unexpanded_prompt_variable_is_rejected(value, service_key):
    auth, problem = resolve_auth(value)

    assert auth is None
    assert problem
