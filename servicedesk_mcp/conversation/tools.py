"""MCP-тул названия диалога: агент сам придумывает короткий заголовок по первому сообщению."""
import logging
from typing import Optional

import httpx

from ..config import API_TIMEOUT, CONVERSATION_TITLE_MAX, CONVERSATION_TITLE_URL_TEMPLATE
from ..tickets.token import _normalize_token, _service_auth_headers, _token_log_fields, _token_problem

logger = logging.getLogger("servicedesk-mcp")

SET_TITLE_DESCRIPTION = (
    "Устанавливает название диалога — оно показывается пользователю в списке диалогов "
    "(по умолчанию диалог создаётся без названия). Вызывай РОВНО ОДИН РАЗ за весь диалог: "
    "на самом первом сообщении пользователя в новом диалоге. На последующих сообщениях "
    "этого же диалога НЕ вызывай повторно, даже если тема разговора меняется. "
    "token — значение токена из системного промпта, передавать как есть. "
    "conversation_id — номер этого диалога из системного промпта, передавать как есть. "
    f"title — короткое название сути вопроса, 3-6 слов, без кавычек и точки в конце "
    f"(например «Не открывается 1С после обновления»), до {CONVERSATION_TITLE_MAX} символов."
)


def _check_token(token: str, tool: str) -> Optional[str]:
    problem = _token_problem(token)
    if problem:
        logger.warning("%s: отклонён токен (длина %s, сегменты %s, начало %r)",
                       tool, *_token_log_fields(token))
    return problem


def _title_error_message(status: int, body: str) -> str:
    """Ответ бэкенда → текст для модели, без сырого тела/стектрейса."""
    if status == 401:
        return "Не удалось назвать диалог: сессия пользователя истекла."
    if status == 403:
        return "Не удалось назвать диалог: доступ запрещён."
    if status == 404:
        return "Не удалось назвать диалог: диалог не найден."
    if status in (400, 422):
        return "Не удалось назвать диалог: название не прошло проверку."
    return "Не удалось назвать диалог: сервис временно недоступен."


def set_conversation_title(token: str, conversation_id: int, title: str) -> str:
    try:
        conv_id = int(conversation_id)
    except (TypeError, ValueError):
        return f"Номер диалога должен быть числом, получено {conversation_id!r}."

    # Служебная аутентификация (см. _service_auth_headers): бэкенд сам резолвит
    # владельца диалога по conv_id, JWT из аргумента token не используется и не может
    # быть испорчен моделью. Аргумент token — запасной путь, если служебный ключ не
    # сконфигурирован (MCP_SERVICE_KEY пуст).
    request_headers = _service_auth_headers(conv_id)
    if request_headers:
        logger.info("set_conversation_title: аутентификация через service key")
    else:
        token = _normalize_token(token)
        problem = _check_token(token, "set_conversation_title")
        if problem:
            return problem
        logger.info("set_conversation_title: аутентификация через аргумент token")
        request_headers = {"Authorization": f"Bearer {token}"}

    title = (title or "").strip()
    if not title:
        return "Не удалось назвать диалог: название не может быть пустым."
    # Мягкое ограничение вместо отказа: бэкенд всё равно проверит длину, но модель
    # обычно и так укладывается в пару десятков символов — обрезка нужна только
    # как страховка от 400 на редкий длинный вариант.
    if len(title) > CONVERSATION_TITLE_MAX:
        title = title[:CONVERSATION_TITLE_MAX]

    url = CONVERSATION_TITLE_URL_TEMPLATE.format(conversation_id=conv_id)
    try:
        response = httpx.patch(
            url,
            json={"title": title},
            headers=request_headers,
            timeout=API_TIMEOUT,
        )
    except httpx.HTTPError as e:
        logger.warning("set_conversation_title: сеть недоступна (%s): %s", url, e)
        return "Не удалось назвать диалог: сервис недоступен."

    if response.status_code != 200:
        logger.warning("set_conversation_title: HTTP %s, тело: %s",
                       response.status_code, response.text[:300])
        if response.status_code == 401 and "Authorization" in request_headers:
            logger.warning("set_conversation_title: длина токена %s, сегменты %s, начало %r",
                           *_token_log_fields(token))
        return _title_error_message(response.status_code, response.text)

    logger.info("set_conversation_title: диалог %s назван %r", conv_id, title)
    return f"Название диалога установлено: «{title}»."


def register(mcp) -> None:
    mcp.tool(description=SET_TITLE_DESCRIPTION)(set_conversation_title)
