"""Название диалога: успешный путь, ошибки бэкенда, проверка токена и номера диалога."""
import httpx
import pytest

from conftest import FakeResponse, turn_token
from servicedesk_mcp.conversation.tools import set_conversation_title

TOKEN = turn_token()


def test_title_is_set(backend):
    result = set_conversation_title(TOKEN, 42, "Не открывается 1С")
    assert "Название диалога установлено" in result
    assert "Не открывается 1С" in result
    assert backend.patches[-1]["url"].endswith("/api/v1/agent/conversations/42/title")
    assert backend.patches[-1]["json"] == {"title": "Не открывается 1С"}
    assert backend.patches[-1]["headers"]["X-MCP-Turn-Token"] == TOKEN


def test_conversation_id_accepts_string(backend):
    set_conversation_title(TOKEN, "42", "Тема")
    assert backend.patches[-1]["url"].endswith("/42/title")


def test_non_numeric_conversation_id_is_rejected(backend):
    result = set_conversation_title(TOKEN, "abc", "Тема")
    assert "должен быть числом" in result
    assert backend.patches == []


def test_blank_title_is_rejected(backend):
    result = set_conversation_title(TOKEN, 1, "   ")
    assert "не может быть пустым" in result
    assert backend.patches == []


def test_long_title_is_truncated_not_rejected(backend):
    from servicedesk_mcp.config import CONVERSATION_TITLE_MAX

    set_conversation_title(TOKEN, 1, "x" * (CONVERSATION_TITLE_MAX + 50))
    assert len(backend.patches[-1]["json"]["title"]) == CONVERSATION_TITLE_MAX


def test_token_never_leaks_into_tool_output(backend):
    assert TOKEN not in set_conversation_title(TOKEN, 1, "Тема")


def test_bad_token_never_reaches_network(backend):
    assert "передан некорректно" in set_conversation_title("{{token}}", 1, "Тема")
    assert backend.patches == []


@pytest.mark.parametrize("status, marker", [
    (401, "сессия пользователя истекла"),
    (403, "доступ запрещён"),
    (404, "диалог не найден"),
    (400, "не прошло проверку"),
])
def test_backend_errors_become_readable_text(backend, status, marker):
    backend.patch_response = FakeResponse(status, {"message": "irrelevant"})
    assert marker in set_conversation_title(TOKEN, 1, "Тема")


def test_raw_body_never_leaks(backend):
    backend.patch_response = FakeResponse(500, None, text="<html>Internal Server Error</html>")
    result = set_conversation_title(TOKEN, 1, "Тема")
    assert "временно недоступен" in result
    assert "<html>" not in result


def test_network_failure(backend):
    backend.patch_response = httpx.HTTPError("connection refused")
    assert "сервис недоступен" in set_conversation_title(TOKEN, 1, "Тема")
