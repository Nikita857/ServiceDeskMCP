"""MCP-тул справочника сотрудников: кто есть кто в компании (ФИО, отдел, должность)."""
import logging
from typing import Optional

from ..config import USERS_DIRECTORY_PAGE_SIZE
from ..tickets.token import _normalize_token, _service_auth_headers, _token_log_fields, _token_problem
from .directory import _format_directory, _load_directory

logger = logging.getLogger("servicedesk-mcp")

LIST_USERS_DESCRIPTION = (
    "Возвращает справочник сотрудников компании: ФИО, отдел, должность. Вызывай, когда "
    "пользователь спрашивает про оргструктуру или конкретного человека/должность — "
    "например «кто у нас директор», «кто работает в бухгалтерии», «есть ли у нас Иванов». "
    f"Отдаёт до {USERS_DIRECTORY_PAGE_SIZE} активных сотрудников; если в компании больше, "
    "в начале ответа будет пометка, что список неполный. "
    "token — значение токена из системного промпта, передавать как есть. "
    "conversation_id — номер этого диалога из системного промпта, передавать как есть."
)


def list_users(token: str, conversation_id: Optional[int] = None) -> str:
    # Служебная аутентификация (см. _service_auth_headers): бэкенд сам резолвит
    # владельца диалога по conversation_id, JWT из аргумента token не используется и
    # не может быть испорчен моделью. Аргумент token — запасной путь на случай, если
    # служебный ключ не сконфигурирован (MCP_SERVICE_KEY пуст) или conversation_id
    # не передан.
    service_headers = _service_auth_headers(conversation_id)
    if service_headers:
        directory = _load_directory(token, headers=service_headers)
        logger.info("list_users: аутентификация через service key")
    else:
        resolved_token = _normalize_token(token)
        token_problem = _token_problem(resolved_token)
        if token_problem:
            logger.warning("list_users: отклонён токен (длина %s, сегменты %s, начало %r)",
                           *_token_log_fields(resolved_token))
            return token_problem
        logger.info("list_users: аутентификация через аргумент token")
        directory = _load_directory(resolved_token)

    if directory is None:
        return ("Не удалось получить справочник сотрудников: справочник недоступен. "
                "Предложи пользователю обратиться к живому оператору.")

    employees = directory["employees"]
    if not employees:
        return "Не удалось получить справочник сотрудников: справочник пуст."

    header = f"Сотрудники компании ({len(employees)}"
    if directory["total"] > len(employees):
        header += f" из {directory['total']}, список неполный"
    header += "):"

    return f"{header}\n{_format_directory(employees)}"


def register(mcp) -> None:
    """Регистрация вынесена из декораторов — см. tickets/tools.py."""
    mcp.tool(description=LIST_USERS_DESCRIPTION)(list_users)
