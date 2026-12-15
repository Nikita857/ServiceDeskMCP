"""Справочник категорий: фильтрация, кэш и формат выдачи для модели."""
from conftest import FakeResponse, turn_token
from servicedesk_mcp.tickets.categories import _coerce_category_id, _load_categories, _pick_category
from servicedesk_mcp.tickets.tools import list_ticket_categories

TOKEN = turn_token()


def test_hidden_and_non_selectable_are_filtered(backend):
    categories = _load_categories(TOKEN)
    assert [item["id"] for item in categories] == [3, 4]


def test_recommended_line_is_kept(backend):
    categories = _load_categories(TOKEN)
    assert categories[0]["line_id"] == 7
    assert categories[1]["line_id"] is None


def test_cache_prevents_second_request(backend):
    _load_categories(TOKEN)
    _load_categories(TOKEN)
    assert len(backend.gets) == 1


def test_unavailable_directory_is_not_empty_list(backend):
    """None и [] значат разное: при недоступном бэкенде модель не должна решить,
    что выбирать не из чего."""
    import httpx
    backend.get_response = httpx.HTTPError("connection refused")
    assert _load_categories(TOKEN) is None


def test_http_error_is_not_parsed_as_data(backend):
    backend.get_response = FakeResponse(401, {"message": "Unauthorized"})
    assert _load_categories(TOKEN) is None


def test_tool_lists_categories(backend):
    result = list_ticket_categories(TOKEN)
    assert "3. 1С" in result
    assert "4. Оборудование" in result


def test_tool_hides_support_line_and_token(backend):
    """Линию модели не показываем — иначе она начнёт выбирать её сама."""
    result = list_ticket_categories(TOKEN)
    assert TOKEN not in result
    assert "Внутреннее" not in result and "Служебное" not in result
    assert "line" not in result.lower()


def test_tool_reports_unavailable_directory(backend):
    import httpx
    backend.get_response = httpx.HTTPError("boom")
    assert "справочник недоступен" in list_ticket_categories(TOKEN)


def test_tool_reports_empty_directory(backend):
    backend.get_response = FakeResponse(200, {"data": []})
    assert "справочник пуст" in list_ticket_categories(TOKEN)


def test_tool_checks_token_before_network(backend):
    assert "передан некорректно" in list_ticket_categories("{{token}}")
    assert backend.gets == []


def test_coerce_accepts_what_the_model_actually_sends():
    assert _coerce_category_id(3) == 3
    assert _coerce_category_id("3") == 3
    assert _coerce_category_id("3. Принтеры") == 3
    assert _coerce_category_id(" 12 ") == 12
    assert _coerce_category_id(None) is None
    assert _coerce_category_id("категория") is None
    # bool — подкласс int, но номером категории не является.
    assert _coerce_category_id(True) is None


def test_pick_category():
    categories = [{"id": 3, "name": "1С"}, {"id": 4, "name": "Оборудование"}]
    assert _pick_category(categories, 4)["name"] == "Оборудование"
    assert _pick_category(categories, 999) is None
    assert _pick_category(categories, None) is None
