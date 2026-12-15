"""Создание заявки: маршрутизация по категории, дедуп, ошибки бэкенда."""
import httpx
import pytest

from conftest import FakeResponse, turn_token
from servicedesk_mcp.tickets.tools import create_ticket

TOKEN = turn_token()


def created(ticket_id=4211, status="NEW"):
    return FakeResponse(201, {"success": True, "data": {"id": ticket_id, "status": status}})


def make(backend, token=TOKEN, title="Не открывается 1С", description="Ошибка «Файл не найден»",
         category_id=3, **kwargs):
    return create_ticket(token, title, description, category_id=category_id, **kwargs)


# --- успешный путь ---------------------------------------------------------------------

def test_ticket_is_created(backend):
    backend.post_response = created()
    result = make(backend, priority="HIGH")

    assert "№4211" in result
    assert "1С" in result  # название категории — модель называет его пользователю
    assert backend.posts[-1]["url"].endswith("/api/v1/tickets")
    assert backend.posts[-1]["headers"]["X-MCP-Turn-Token"] == TOKEN


def test_support_line_comes_from_category(backend):
    """Бэкенд сам recommendedLine не применяет — линию подставляем мы."""
    backend.post_response = created()
    make(backend, category_id=3)
    assert backend.posts[-1]["json"] == {
        "title": "Не открывается 1С",
        "description": "Ошибка «Файл не найден»",
        "priority": "MEDIUM",
        "categoryUserId": 3,
        "supportLineId": 7,
    }


def test_category_without_line_sends_no_support_line(backend):
    backend.post_response = created(5000)
    make(backend, category_id=4)
    assert "supportLineId" not in backend.posts[-1]["json"]
    assert backend.posts[-1]["json"]["categoryUserId"] == 4


def test_token_never_leaks_into_tool_output(backend):
    backend.post_response = created()
    assert TOKEN not in make(backend)


@pytest.mark.parametrize("value, expected", [
    ("HIGH", "HIGH"), ("high", "HIGH"), ("высокий", "MEDIUM"), (None, "MEDIUM"),
])
def test_priority_normalization(backend, value, expected):
    backend.post_response = created()
    make(backend, title=f"Тема {value}", priority=value)
    assert backend.posts[-1]["json"]["priority"] == expected


# --- категория обязательна -------------------------------------------------------------

def test_missing_category_blocks_creation(backend):
    result = make(backend, category_id=None)
    assert backend.posts == []
    assert "категория не указана" in result


def test_missing_category_error_carries_the_list(backend):
    """Список внутри ошибки — чтобы модель исправилась в этом же ходе."""
    result = make(backend, category_id=None)
    assert "3. 1С" in result and "4. Оборудование" in result
    assert "Внутреннее" not in result


def test_unknown_category_blocks_creation(backend):
    result = make(backend, category_id=999)
    assert backend.posts == []
    assert "не найдена" in result


def test_unavailable_directory_blocks_creation(backend):
    """Иначе заявка молча уедет на дефолтную линию — исходный баг маршрутизации."""
    backend.get_response = httpx.HTTPError("connection refused")
    result = make(backend)
    assert backend.posts == []
    assert "справочник категорий недоступен" in result


# --- дедупликация ----------------------------------------------------------------------

def test_repeat_does_not_reach_backend(backend):
    backend.post_response = created()
    make(backend)
    before = len(backend.posts)
    result = make(backend)
    assert len(backend.posts) == before
    assert "№4211" in result


def test_dedupe_survives_repeated_calls_in_one_turn(backend):
    """В пределах хода повторный вызов не создаёт вторую заявку."""
    backend.post_response = created()
    make(backend)
    before = len(backend.posts)
    result = make(backend, token=turn_token("ivanov@bormash.ru"))
    assert len(backend.posts) == before
    assert "№4211" in result


def test_other_user_is_not_deduped(backend):
    backend.post_response = created()
    make(backend)
    backend.post_response = created(5000)
    result = make(backend, token=turn_token("petrov@bormash.ru"))
    assert "№5000" in result


def test_failed_attempt_is_not_remembered(backend):
    backend.post_response = FakeResponse(401, {"message": "Unauthorized"})
    make(backend)
    backend.post_response = created(6000)
    assert "№6000" in make(backend)


# --- валидация до сети -----------------------------------------------------------------

@pytest.mark.parametrize("title, description, marker", [
    ("  ", "описание", "не заполнен заголовок"),
    ("тема", "", "не заполнено описание"),
    ("x" * 251, "описание", "слишком длинный"),
])
def test_local_validation(backend, title, description, marker):
    result = make(backend, title=title, description=description)
    assert marker in result
    assert backend.posts == []


def test_long_link_is_rejected(backend):
    result = make(backend, link1c="x" * 1001)
    assert "слишком длинная" in result
    assert backend.posts == []


def test_bad_token_never_reaches_network(backend):
    assert "передан некорректно" in make(backend, token="{{token}}")
    assert backend.posts == [] and backend.gets == []


# --- ошибки бэкенда --------------------------------------------------------------------

@pytest.mark.parametrize("status, payload, marker", [
    (401, {"message": "Unauthorized"}, "сессия пользователя истекла"),
    (403, {"message": "Forbidden"}, "нет прав"),
    (403, {"message": "Access Denied (CSRF_ERROR)"}, "настройкам безопасности"),
    (400, {"message": "Title is required"}, "Title is required"),
    (429, {"message": "Too many"}, "слишком много запросов"),
])
def test_backend_errors_become_readable_text(backend, status, payload, marker):
    backend.post_response = FakeResponse(status, payload)
    assert marker in make(backend, title=f"Тема {status} {marker}")


def test_raw_body_never_leaks(backend):
    backend.post_response = FakeResponse(500, None, text="<html>Internal Server Error</html>")
    result = make(backend)
    assert "временно недоступен" in result
    assert "<html>" not in result


def test_timeout_warns_about_possible_duplicate(backend):
    backend.post_response = httpx.TimeoutException("timeout")
    assert "проверить список своих заявок" in make(backend)


def test_network_failure(backend):
    backend.post_response = httpx.HTTPError("connection refused")
    assert "сервис недоступен" in make(backend)


def test_unparseable_response(backend):
    backend.post_response = FakeResponse(201, {"data": None})
    assert "номер получить не удалось" in make(backend)
