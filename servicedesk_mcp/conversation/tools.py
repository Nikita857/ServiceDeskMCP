"""MCP-тул названия диалога: агент сам придумывает короткий заголовок по первому сообщению."""
import logging
from typing import Optional

import httpx

from ..auth import resolve_auth
from ..config import API_TIMEOUT, CONVERSATION_TITLE_MAX, CONVERSATION_TITLE_URL_TEMPLATE

logger = logging.getLogger("servicedesk-mcp")

SET_TITLE_DESCRIPTION = (
    "Устанавливает название диалога — оно показывается пользователю в списке диалогов "
    "(по умолчанию диалог создаётся без названия). Вызывай РОВНО ОДИН РАЗ за весь диалог: "
    "на самом первом сообщении пользователя в новом диалоге. На последующих сообщениях "
    "этого же диалога НЕ вызывай повторно, даже если тема разговора меняется. "
    "token — служебный ключ текущего хода из системного промпта, передавать как есть; "
    "он действует только в этом ответе, значения из прошлых сообщений не подходят. "
    "conversation_id — номер этого диалога из системного промпта, передавать как есть. "
    f"title — короткое название сути вопроса, 3-6 слов, без кавычек и точки в конце "
    f"(например «Не открывается 1С после обновления»), до {CONVERSATION_TITLE_MAX} символов."
)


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

    auth, problem = resolve_auth(token, conv_id)
    if problem:
        logger.warning("set_conversation_title: не удалось собрать аутентификацию")
        return problem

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
            headers=auth.headers,
            timeout=API_TIMEOUT,
        )
    except httpx.HTTPError as e:
        logger.warning("set_conversation_title: сеть недоступна (%s): %s", url, e)
        return "Не удалось назвать диалог: сервис недоступен."

    if response.status_code != 200:
        logger.warning("set_conversation_title: HTTP %s (аутентификация %s), тело: %s",
                       response.status_code, auth.cache_seed, response.text[:300])
        return _title_error_message(response.status_code, response.text)

    logger.info("set_conversation_title: диалог %s назван %r", conv_id, title)
    return f"Название диалога установлено: «{title}»."


def register(mcp) -> None:
    mcp.tool(description=SET_TITLE_DESCRIPTION)(set_conversation_title)
