"""MCP-тул справочника сотрудников: кто есть кто в компании (ФИО, отдел, должность)."""
import logging
from typing import Optional

from ..auth import resolve_auth
from ..auth_middleware import bind_turn
from ..config import USERS_DIRECTORY_PAGE_SIZE
from .directory import _format_directory, _load_directory

logger = logging.getLogger("servicedesk-mcp")

LIST_USERS_DESCRIPTION = (
    "Возвращает справочник сотрудников компании: ФИО, отдел, должность. Вызывай, когда "
    "пользователь спрашивает про оргструктуру или конкретного человека/должность — "
    "например «кто у нас директор», «кто работает в бухгалтерии», «есть ли у нас Иванов». "
    f"Отдаёт до {USERS_DIRECTORY_PAGE_SIZE} активных сотрудников; если в компании больше, "
    "в начале ответа будет пометка, что список неполный. "
)


def list_users(token: str, conversation_id: Optional[int] = None) -> str:
    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("list_users: не удалось собрать аутентификацию")
        return problem

    directory = _load_directory(auth.headers)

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
    mcp.tool(description=LIST_USERS_DESCRIPTION)(bind_turn(mcp, list_users))
