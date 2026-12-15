"""Справочник сотрудников: загрузка, кэш и формат выдачи для модели."""
import httpx

from conftest import DIRECTORY_PAYLOAD, FakeResponse, turn_token
from servicedesk_mcp.users.directory import _load_directory
from servicedesk_mcp.users.tools import list_users

TOKEN = turn_token()
# _load_directory больше не знает про способ аутентификации — заголовки ему собирает
# servicedesk_mcp.auth.resolve_auth, а тут подставляются напрямую.
HEADERS = {"X-MCP-Service-Key": "test-service", "X-MCP-Turn-Token": TOKEN}


def test_directory_is_loaded(backend):
    directory = _load_directory(HEADERS)
    assert [item["fio"] for item in directory["employees"]] == [
        "Иванов Иван Иванович", "Петров Пётр Петрович",
    ]
    assert directory["total"] == 2


def test_request_uses_configured_page_size(backend):
    from servicedesk_mcp.config import USERS_DIRECTORY_PAGE_SIZE

    _load_directory(HEADERS)
    assert backend.gets[-1]["url"].endswith("/api/v1/users/directory")
    assert backend.gets[-1]["params"] == {"size": USERS_DIRECTORY_PAGE_SIZE, "page": 0}
    assert backend.gets[-1]["headers"]["X-MCP-Turn-Token"] == TOKEN


def test_cache_prevents_second_request(backend):
    _load_directory(HEADERS)
    _load_directory(HEADERS)
    assert len(backend.gets) == 1


def test_unavailable_directory_is_not_empty(backend):
    """None и пустой список значат разное: при недоступном бэкенде агент не должен
    решить, что сотрудников и правда нет."""
    backend.directory_response = httpx.HTTPError("connection refused")
    assert _load_directory(HEADERS) is None


def test_http_error_is_not_parsed_as_data(backend):
    backend.directory_response = FakeResponse(401, {"message": "Unauthorized"})
    assert _load_directory(HEADERS) is None


def test_employees_without_fio_are_dropped(backend):
    backend.directory_response = FakeResponse(200, {"data": {
        "content": [{"id": 9, "fio": "", "departmentName": "IT", "positionName": "Инженер"}],
        "totalElements": 1,
    }})
    directory = _load_directory(HEADERS)
    assert directory["employees"] == []


# --- тул ---------------------------------------------------------------------------------

def test_tool_lists_employees(backend):
    result = list_users(TOKEN)
    assert "Иванов Иван Иванович — Дирекция, Директор" in result
    assert "Петров Пётр Петрович — Бухгалтерия, Бухгалтер" in result


def test_tool_reports_total_count_when_complete(backend):
    result = list_users(TOKEN)
    assert "Сотрудники компании (2):" in result
    assert "неполный" not in result


def test_tool_marks_incomplete_list(backend):
    backend.directory_response = FakeResponse(200, {"data": {
        "content": DIRECTORY_PAYLOAD["content"][:1],
        "totalElements": 500,
    }})
    result = list_users(TOKEN)
    assert "1 из 500, список неполный" in result


def test_tool_hides_token(backend):
    assert TOKEN not in list_users(TOKEN)


def test_tool_reports_unavailable_directory(backend):
    backend.directory_response = httpx.HTTPError("boom")
    assert "справочник недоступен" in list_users(TOKEN)


def test_tool_reports_empty_directory(backend):
    backend.directory_response = FakeResponse(200, {"data": {"content": [], "totalElements": 0}})
    assert "справочник пуст" in list_users(TOKEN)


def test_tool_checks_token_before_network(backend):
    assert "передан некорректно" in list_users("{{token}}")
    assert backend.gets == []
