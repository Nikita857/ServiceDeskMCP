"""Текущая дата и время сервера — модель не может знать «сегодня» сама.

Часовой пояс зашит явно (Europe/Moscow), а не берётся из локали хоста: сервер может
оказаться в любом окружении, а неверная дата в документе или тикете — это молчаливая
ошибка, которую пользователь заметит не сразу.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

SERVER_TIMEZONE = ZoneInfo("Europe/Moscow")

_WEEKDAYS_RU = ("понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье")

GET_CURRENT_DATE_DESCRIPTION = (
    "Возвращает текущие дату, день недели и время (часовой пояс Europe/Moscow). Вызывай "
    "перед тем, как подставить дату в документ или заявку по словам «сегодня», «сейчас», "
    "«текущая дата» — не вычисляй дату по памяти, обучающие данные устаревают."
)


def get_current_date() -> str:
    now = datetime.now(SERVER_TIMEZONE)
    weekday = _WEEKDAYS_RU[now.weekday()]
    return f"{now.strftime('%d.%m.%Y')}, {weekday}, время {now.strftime('%H:%M')} (Europe/Moscow)."


def register(mcp) -> None:
    """См. комментарий в tickets/tools.py: регистрация вынесена из декораторов."""
    mcp.tool(description=GET_CURRENT_DATE_DESCRIPTION)(get_current_date)
