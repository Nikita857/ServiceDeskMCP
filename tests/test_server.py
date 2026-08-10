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
    "list_instructions",
    "search_instructions",
    "read_instruction",
    "list_instruction_images",
    "get_instruction_image",
    "get_page_screenshot",
    "convert_pdf_to_images",
    "extract_pdf_images",
    "ocr_instruction",
    "list_ticket_categories",
    "create_ticket",
    "list_users",
    "set_conversation_title",
    "list_videos",
    "transcribe_video",
    "inspect_document",
    "fill_document",
    "list_document_templates",
    "inspect_template",
    "fill_template",
    "get_current_date",
}


def test_all_tools_are_registered():
    from servicedesk_mcp.server import build_server

    tools = asyncio.run(build_server().list_tools())
    assert {tool.name for tool in tools} == EXPECTED_TOOLS
