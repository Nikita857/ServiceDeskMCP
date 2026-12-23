"""Чтение заявок от имени владельца текущего хода через API ServiceDesk."""
import logging

import httpx
from mcp.server.fastmcp.exceptions import ToolError

from ..auth import resolve_auth
from ..auth_middleware import bind_turn
from ..config import API_BASE_URL, API_TIMEOUT

logger = logging.getLogger("servicedesk-mcp")
MAX_PAGE_SIZE = 20


def _clean(value):
    if isinstance(value, str):
        text = value[:2000].replace("[[SD_FILE|", "[SD_FILE ").replace("data:image/", "image/")
        return text + " [текст сокращён]" if len(value) > 2000 else text
    if isinstance(value, list):
        return [_clean(item) for item in value[:50]]
    if isinstance(value, dict):
        return {key: _clean(item) for key, item in value.items()}
    return value


def _fields(value, keys):
    if not isinstance(value, dict):
        raise ToolError("Неожиданный ответ сервиса заявок.")
    return {key: _clean(value[key]) for key in keys if key in value}


def _get(token, path, params=None):
    auth, problem = resolve_auth(token)
    if problem:
        raise ToolError(problem)
    try:
        response = httpx.get(API_BASE_URL + path, params=params, headers=auth.headers, timeout=API_TIMEOUT)
    except httpx.HTTPError as exc:
        logger.warning("ticket read failed: error=%s", type(exc).__name__)
        raise ToolError("Сервис заявок временно недоступен.") from None
    if response.status_code in (401, 403, 404):
        raise ToolError("Заявка не найдена или недоступна текущему пользователю.")
    if response.status_code != 200:
        logger.warning("ticket read failed: status=%d", response.status_code)
        raise ToolError("Не удалось получить данные из сервиса заявок.")
    try:
        envelope = response.json()
        if not isinstance(envelope, dict) or envelope.get("success") is not True or "data" not in envelope:
            raise ValueError()
        return envelope["data"]
    except (ValueError, TypeError):
        raise ToolError("Неожиданный ответ сервиса заявок.") from None


def _page(page, page_size):
    if type(page) is not int or type(page_size) is not int or not 0 <= page <= 10000 or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ToolError("Укажите страницу от 0 и размер страницы от 1 до 20.")
    return {"page": page, "size": page_size}


def _id(ticket_id):
    if type(ticket_id) is not int or not 0 < ticket_id <= 9223372036854775807:
        raise ToolError("Укажите положительный номер заявки.")
    return ticket_id


def _paged(data, fields):
    if not isinstance(data, dict) or not isinstance(data.get("content"), list):
        raise ToolError("Неожиданный ответ сервиса заявок.")
    return {"items": [_fields(item, fields) for item in data["content"][:MAX_PAGE_SIZE]],
            "page": data.get("number"), "total_elements": data.get("totalElements"),
            "total_pages": data.get("totalPages"), "last": data.get("last")}


def list_my_tickets(token: str, page: int = 0, page_size: int = 10) -> dict:
    """Список заявок, созданных текущим пользователем, с пагинацией с нуля."""
    return _paged(_get(token, "/api/v1/tickets/my", _page(page, page_size)),
                  ("id", "title", "status", "priority", "createdAt", "slaDeadline", "assignedTo", "supportLine"))


def get_my_ticket_stats(token: str) -> dict:
    """Общие счётчики и распределение по статусам для заявок текущего пользователя."""
    return _fields(_get(token, "/api/v1/stats/tickets/my"),
                   ("total", "newTickets", "openTickets", "closedTickets", "rejectedTickets", "byStatus"))


def get_ticket_details(token: str, ticket_id: int) -> dict:
    """Карточка доступной пользователю заявки, включая сроки, исполнителя и время работы."""
    return _fields(_get(token, f"/api/v1/tickets/{_id(ticket_id)}"),
                   ("id", "title", "description", "status", "priority", "createdBy", "assignedTo",
                    "supportLine", "categoryUser", "timeSpentSeconds", "messageCount", "slaDeadline",
                    "estimatedCompletionDate", "resolvedAt", "closedAt", "closureDeadline", "createdAt", "updatedAt"))


def get_ticket_messages(token: str, ticket_id: int, page: int = 0, page_size: int = 10) -> dict:
    """Доступная текущему пользователю переписка заявки, новые сообщения сначала, страница с нуля."""
    return _paged(_get(token, f"/api/v1/tickets/{_id(ticket_id)}/messages", _page(page, page_size)),
                  ("id", "ticketId", "content", "sender", "senderType", "internal", "readByUser", "createdAt", "edited"))


def get_ticket_status_history(token: str, ticket_id: int, page: int = 0, page_size: int = 10) -> dict:
    """История статусов и длительности периодов от старых к новым, страница с нуля."""
    _page(page, page_size)
    data = _get(token, f"/api/v1/tickets/{_id(ticket_id)}/status-history")
    if not isinstance(data, list):
        raise ToolError("Неожиданный ответ сервиса заявок.")
    start = page * page_size
    return {"items": [_fields(item, ("status", "enteredAt", "exitedAt", "durationSeconds", "durationFormatted", "comment"))
                      for item in data[start:start + page_size]], "page": page, "total_elements": len(data),
            "total_pages": (len(data) + page_size - 1) // page_size, "last": start + page_size >= len(data)}


def register(mcp):
    for function in (list_my_tickets, get_my_ticket_stats, get_ticket_details, get_ticket_messages, get_ticket_status_history):
        mcp.tool()(bind_turn(mcp, function))
