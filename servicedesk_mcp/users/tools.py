"""MCP-тул справочника сотрудников: кто есть кто в компании (ФИО, отдел, должность)."""
import logging
from typing import Optional

from ..auth import resolve_auth
from ..auth_middleware import bind_turn
from .directory import _format_directory, _load_directory

logger = logging.getLogger("servicedesk-mcp")

LIST_USERS_DESCRIPTION = (
    "Возвращает справочник сотрудников компании: ФИО, отдел, должность. Вызывай, когда "
    "пользователь спрашивает про оргструктуру или конкретного человека/должность — "
    "например «кто у нас директор», «кто работает в бухгалтерии», «есть ли у нас Иванов». "
    "Фильтры name (ФИО), department (отдел), position (должность) ищут подстроку без учёта регистра. "
    "Параметры page (с нуля) и page_size (1–100, по умолчанию 50) задают страницу. "
    "Для полного списка переходи по страницам; уточнение имени передавай в name."
)


def list_users(token: str, conversation_id: Optional[int] = None, name: str = "", department: str = "",
               position: str = "", page: int = 0, page_size: int = 50) -> str:
    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("list_users: не удалось собрать аутентификацию")
        return problem

    if any(not isinstance(value, str) or len(value.strip()) > 100 for value in (name, department, position)):
        return "Ошибка: каждый фильтр должен быть строкой длиной не более 100 символов."
    if type(page) is not int or page < 0 or page > 10000 or type(page_size) is not int or not 1 <= page_size <= 100:
        return "Ошибка: page должен быть от 0 до 10000, page_size — от 1 до 100."
    name, department, position = (value.strip() for value in (name, department, position))
    directory = _load_directory(auth.headers, page, page_size, name, department, position)

    if directory is None:
        return ("Не удалось получить справочник сотрудников: справочник недоступен. "
                "Предложи пользователю обратиться к живому оператору.")

    employees = directory["employees"]
    if not employees:
        if directory["total"] == 0:
            return "Сотрудники по заданным условиям не найдены (справочник пуст или совпадений нет)."
        return f"На странице {page} сотрудников нет; всего совпадений: {directory['total']}."

    header = f"Сотрудники компании ({len(employees)}"
    if directory["total"] > len(employees):
        header += f" из {directory['total']}, список неполный"
    header += "):"

    next_page = page + 1 if (page + 1) * page_size < directory["total"] else None
    paging = f"Страница: {page}; размер: {page_size}; всего совпадений: {directory['total']}."
    if next_page is not None:
        paging += f" Следующая страница: page={next_page}."
    return f"{header}\n{paging}\n{_format_directory(employees)}"


def register(mcp) -> None:
    """Регистрация вынесена из декораторов — см. tickets/tools.py."""
    mcp.tool(description=LIST_USERS_DESCRIPTION)(bind_turn(mcp, list_users))
