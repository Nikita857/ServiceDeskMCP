"""MCP-тулы работы с заявками: справочник категорий и создание тикета."""
import logging
from typing import Optional

import httpx

from ..auth import resolve_auth
from ..config import API_TIMEOUT, CREATE_TICKET_URL, TICKET_LINK_MAX, TICKET_TITLE_MAX
from .api import _api_error_message, _normalize_priority
from .categories import _coerce_category_id, _format_categories, _load_categories, _pick_category
from .dedupe import _dedupe_key, _recall_recent_ticket, _remember_ticket

logger = logging.getLogger("servicedesk-mcp")

LIST_CATEGORIES_DESCRIPTION = (
    "Возвращает список категорий заявок с их номерами. Вызывать ПЕРЕД create_ticket: "
    "номер категории оттуда — обязательный аргумент category_id. Категория определяет, "
    "на какую линию поддержки уйдёт заявка, поэтому выбирать её надо по сути проблемы "
    "пользователя. token — служебный ключ текущего хода из системного промпта, передавать "
    "как есть; он действует только в этом ответе, значения из прошлых сообщений не подходят."
)

CREATE_TICKET_DESCRIPTION = (
    "Создаёт тикет (заявку в поддержку) от имени пользователя. ЕДИНСТВЕННЫЙ "
    "инструмент, который что-то меняет в системе. Вызывать ТОЛЬКО после того, как "
    "пользователь явно подтвердил показанные ему заголовок и описание. "
    "token — служебный ключ текущего хода из системного промпта, передавать как есть; он "
    "действует только в этом ответе, значения из прошлых сообщений не подходят. Никогда не "
    "показывай его пользователю и не упоминай в ответе. "
    "title — короткая суть проблемы, до 250 символов. "
    "description — подробное описание: что делал пользователь, что пошло не так, "
    "текст ошибки. "
    "category_id — обязателен: номер категории из list_ticket_categories. Именно он "
    "определяет, на какую линию поддержки попадёт заявка, поэтому выбирай категорию по "
    "сути проблемы, а не наугад. "
    "priority — один из LOW, MEDIUM, HIGH, URGENT (по умолчанию MEDIUM). "
    "link1c — ссылка на объект 1С, ТОЛЬКО если пользователь прислал её сам; "
    "не выдумывай и не собирай её из кусков. "
    "Линию поддержки и исполнителя не выбирай — их проставляет система по категории."
)


def list_ticket_categories(token: str) -> str:
    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("list_ticket_categories: не удалось собрать аутентификацию")
        return problem

    categories = _load_categories(auth.headers)
    if categories is None:
        return ("Не удалось получить список категорий: справочник недоступен. "
                "Предложи пользователю обратиться к живому оператору.")
    if not categories:
        return ("Не удалось получить список категорий: справочник пуст. "
                "Предложи пользователю обратиться к живому оператору.")

    return ("Категории заявок (номер — название):\n" + _format_categories(categories)
            + "\n\nВыбери номер по сути проблемы пользователя и передай его в create_ticket "
              "как category_id. Пользователю номера категорий не показывай.")


def create_ticket(
        token: str,
        title: str,
        description: str,
        category_id: Optional[int] = None,
        priority: str = "MEDIUM",
        link1c: Optional[str] = None,
) -> str:
    """
    Создаёт тикет обычным POST /api/v1/tickets под JWT пользователя.

    Наружу отдаётся только человекочитаемый текст: модель пересказывает результат
    тула пользователю, поэтому ни токена, ни сырого JSON, ни стектрейсов здесь быть
    не должно.
    """
    title = (title or "").strip()
    description = (description or "").strip()

    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("create_ticket: не удалось собрать аутентификацию")
        return problem

    if not title:
        return "Не удалось создать тикет: не заполнен заголовок. Уточни у пользователя суть проблемы."
    if not description:
        return "Не удалось создать тикет: не заполнено описание. Уточни у пользователя детали проблемы."
    if len(title) > TICKET_TITLE_MAX:
        return (f"Заголовок слишком длинный ({len(title)} символов, максимум {TICKET_TITLE_MAX}). "
                f"Сократи заголовок, подробности перенеси в описание, и вызови инструмент снова.")
    if link1c and len(link1c) > TICKET_LINK_MAX:
        return f"Ссылка слишком длинная (максимум {TICKET_LINK_MAX} символов)."

    # Категория обязательна: без supportLineId бэкенд кладёт заявку на первую линию по
    # displayOrder (TicketCrudService.resolveSupportLine), то есть маршрутизация ломается
    # молча. Лучше вернуть модели ошибку, которую она исправит в этом же ходе, чем создать
    # заявку в неправильной очереди.
    categories = _load_categories(auth.headers)
    if categories is None:
        return ("Не удалось создать тикет: справочник категорий недоступен, а без категории "
                "заявка уйдёт не на ту линию поддержки. Предложи обратиться к живому оператору.")

    category = _pick_category(categories, _coerce_category_id(category_id))
    if category is None:
        # Список кладём прямо в текст ошибки: так модель исправляется здесь же, не тратя
        # отдельный вызов list_ticket_categories.
        return (f"Не удалось создать тикет: категория не указана или не найдена "
                f"(category_id={category_id!r}). Выбери номер из списка и вызови инструмент "
                f"снова:\n{_format_categories(categories)}")

    # Дедуп в границах хода: при токене хода значение меняется каждый ответ, поэтому
    # память «этот же пользователь просил такой же тикет» больше не переживает границу
    # хода. Повторы модели внутри одного ответа — основной сценарий — по-прежнему ловятся.
    key = _dedupe_key(auth.cache_seed, title, description)
    already_created = _recall_recent_ticket(key)
    if already_created is not None:
        return (f"Такой тикет уже создан минуту назад — это тикет №{already_created}. "
                f"Повторно создавать не нужно, просто назови пользователю номер.")

    payload = {
        "title": title,
        "description": description,
        "priority": _normalize_priority(priority),
        "categoryUserId": category["id"],
    }
    # Линию выводим из категории здесь, а не доверяем модели: recommendedLine — это то же
    # соответствие, по которому линию подставляет интерфейс. Бэкенд сам его не применяет.
    if category["line_id"] is not None:
        payload["supportLineId"] = int(category["line_id"])
    if link1c:
        payload["link1c"] = link1c.strip()

    try:
        response = httpx.post(
            CREATE_TICKET_URL,
            json=payload,
            headers=auth.headers,
            timeout=API_TIMEOUT,
        )
    except httpx.TimeoutException:
        logger.warning("create_ticket: таймаут запроса к %s", CREATE_TICKET_URL)
        return ("Не удалось создать тикет: сервис не ответил вовремя. Возможно, тикет всё же "
                "создан — попроси пользователя проверить список своих заявок, прежде чем "
                "создавать новый.")
    except httpx.HTTPError as e:
        logger.warning("create_ticket: сеть недоступна (%s): %s", CREATE_TICKET_URL, e)
        return "Не удалось создать тикет: сервис недоступен. Предложи обратиться к живому оператору."

    if response.status_code not in (200, 201):
        # Тело логируем, наружу отдаём только сообщение. В лог идёт хэш значения, а не оно
        # само: для непрозрачного токена хода даже первые 12 символов — треть секрета.
        # Хэша достаточно для того, ради чего префикс и логировался: отличить 401 «токен
        # протух» от 401 «доехало другое значение» — во втором случае хэш будет другим.
        logger.warning("create_ticket: HTTP %s (аутентификация %s), тело: %s",
                       response.status_code, auth.cache_seed, response.text[:500])
        return _api_error_message(response.status_code, response.text)

    try:
        data = response.json().get("data") or {}
        ticket_id = int(data["id"])
    except Exception as e:
        logger.warning("create_ticket: не удалось разобрать ответ бэкенда: %s", e)
        return ("Тикет, судя по всему, создан, но номер получить не удалось. "
                "Попроси пользователя проверить список своих заявок.")

    _remember_ticket(key, ticket_id)
    logger.info("create_ticket: создан тикет %s (аутентификация %s, категория %s, линия %s)",
                ticket_id, auth.cache_seed, category["id"], category["line_id"])

    status = data.get("status") or "NEW"
    return (f"Тикет №{ticket_id} создан. Категория: {category['name']}, статус: {status}, "
            f"приоритет: {payload['priority']}. Сообщи пользователю номер тикета и что заявка "
            f"передана в поддержку.")


def register(mcp) -> None:
    """
    Регистрация в FastMCP вынесена из декораторов, чтобы модуль не зависел от инстанса
    сервера: иначе tools импортирует server, server импортирует tools — цикл.
    Побочный эффект: функции остаются обычными и тестируются напрямую.
    """
    mcp.tool(description=LIST_CATEGORIES_DESCRIPTION)(list_ticket_categories)
    mcp.tool(description=CREATE_TICKET_DESCRIPTION)(create_ticket)
