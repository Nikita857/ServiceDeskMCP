"""Разговор с бэкендом ServiceDesk: нормализация приоритета и перевод ошибок в текст."""
import json
import logging
from typing import Optional

from ..config import VALID_PRIORITIES

logger = logging.getLogger("servicedesk-mcp")


def _normalize_priority(priority: Optional[str]) -> str:
    """Неизвестное значение не роняет вызов: у CreateTicketRequest дефолт MEDIUM."""
    value = (priority or "").strip().upper()
    return value if value in VALID_PRIORITIES else "MEDIUM"


def _api_error_message(status: int, body: str) -> str:
    """
    Ответ бэкенда → текст, который модель может пересказать пользователю.
    Сырой JSON наружу не отдаём: модель перескажет его дословно вместе со стектрейсом.
    """
    if status == 401:
        return ("Не удалось создать тикет: сессия пользователя истекла. "
                "Попроси пользователя обновить страницу и повторить.")
    if status == 403:
        # Бэкенд отдаёт 403 и на нехватку прав, и на CSRF — различаются только маркером
        # в message (SecurityConfig#accessDeniedHandler). Без этой развилки конфиг-проблема
        # выглядит как «у пользователя нет прав» и уводит отладку не туда.
        if "CSRF" in body.upper():
            logger.error("create_ticket: бэкенд отклонил запрос по CSRF — "
                         "проверь исключение для Bearer-запросов в SecurityConfig")
            return ("Не удалось создать тикет: сервис заявок отклонил запрос по настройкам "
                    "безопасности. Предложи обратиться к живому оператору.")
        return "Не удалось создать тикет: у пользователя нет прав на создание заявок."
    if status in (400, 422):
        try:
            detail = str(json.loads(body).get("message") or "").strip()
        except Exception:
            detail = ""
        return f"Не удалось создать тикет: данные не прошли проверку{f' ({detail})' if detail else ''}."
    if status == 404:
        return "Не удалось создать тикет: сервис создания заявок недоступен."
    if status == 429:
        return ("Не удалось создать тикет: слишком много запросов подряд. "
                "Попроси пользователя повторить через минуту.")
    return "Не удалось создать тикет: сервис временно недоступен. Предложи обратиться к оператору."
