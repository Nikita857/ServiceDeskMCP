"""
Проверки сборки сервера.

Здесь ловится единственная поломка, которую разбиение на модули делает возможной:
тул описан, но забыт в register() — тогда для модели он просто не существует, а сервер
при этом стартует нормально.

Тест требует настоящих зависимостей (SDK mcp и PDF-стек), поэтому на машине без них
скипается. Тесты тикетов от них не зависят и идут всегда.
"""
import asyncio

import pytest

pytest.importorskip("mcp.server.fastmcp", reason="нужен настоящий SDK mcp")
pytest.importorskip("pypdf", reason="сборка сервера тянет реальные PDF-зависимости")
pytest.importorskip("PIL", reason="сборка сервера тянет реальные PDF-зависимости")
pytest.importorskip("pdf2image", reason="сборка сервера тянет реальные PDF-зависимости")

EXPECTED_TOOLS = {
    "list_ticket_categories",
    "create_ticket",
    "list_my_tickets",
    "get_my_ticket_stats",
    "get_ticket_details",
    "get_ticket_messages",
    "get_ticket_status_history",
    "list_users",
    "set_conversation_title",
    "inspect_document",
    "fill_document",
    "list_document_templates",
    "inspect_template",
    "fill_template",
    "get_current_date",
}


def test_all_tools_are_registered(monkeypatch):
    from servicedesk_mcp.server import build_server

    monkeypatch.delenv("RAGFLOW_BASE_URL", raising=False)
    monkeypatch.delenv("RAGFLOW_URL", raising=False)
    tools = asyncio.run(build_server().list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS


def test_user_search_parameters_are_exposed_without_turn_secrets():
    from servicedesk_mcp.server import build_server

    tool = next(t for t in asyncio.run(build_server().list_tools()) if t.name == "list_users")
    params = tool.inputSchema["properties"]
    assert {"name", "department", "position", "page", "page_size"} <= set(params)
    assert "token" not in params and "conversation_id" not in params


def test_legacy_tools_are_not_registered_with_ragflow(monkeypatch):
    from servicedesk_mcp.server import build_server

    monkeypatch.setenv("RAGFLOW_BASE_URL", "http://rag.test")
    monkeypatch.setenv("RAGFLOW_API_KEY", "test-key")
    monkeypatch.setenv("RAGFLOW_SHARED_DATASET_IDS", "kb")
    tools = {tool.name for tool in asyncio.run(build_server().list_tools())}
    assert {"ragflow_search", "ragflow_download_document", "ragflow_get_image"} <= tools
    assert tools.isdisjoint({"list_instructions", "search_instructions", "read_instruction",
                             "list_instruction_images", "get_instruction_image", "get_page_screenshot",
                             "convert_pdf_to_images", "extract_pdf_images", "ocr_instruction",
                             "list_videos", "transcribe_video"})
