"""
Справочник категорий заявок.

Категория здесь не украшение: бэкенд при создании тикета берёт линию поддержки только из
supportLineId, а при его отсутствии кладёт заявку на первую линию по displayOrder
(TicketCrudService.resolveSupportLine). Соответствие «категория → линия» применяет клиент,
поэтому линию выводим отсюда и подставляем сами.
"""
import logging
import re
import threading
import time
from typing import Dict, List, Optional

import httpx

from ..config import API_TIMEOUT, CATEGORIES_CACHE_TTL_SECONDS, CATEGORIES_URL

logger = logging.getLogger("servicedesk-mcp")

_categories_cache: Dict[str, object] = {"at": 0.0, "value": None}
_categories_lock = threading.Lock()


def _load_categories(headers: dict) -> Optional[List[dict]]:
    """
    Категории, доступные пользователю при создании заявки, из GET /api/v1/categories.

    `headers` приходят готовыми из `servicedesk_mcp.auth.resolve_auth` — способ
    аутентификации (токен хода или JWT) этот модуль не различает и различать не должен.

    Возвращает None, если справочник получить не удалось — это надо отличать от «категорий
    нет», иначе при недоступном бэкенде модель получит пустой список и решит, что выбирать
    не из чего.
    """
    now = time.monotonic()
    with _categories_lock:
        cached = _categories_cache["value"]
        if cached is not None and now - float(_categories_cache["at"]) < CATEGORIES_CACHE_TTL_SECONDS:
            return cached  # type: ignore[return-value]

    try:
        response = httpx.get(
            CATEGORIES_URL,
            headers=headers,
            timeout=API_TIMEOUT,
        )
    except httpx.HTTPError as e:
        logger.warning("categories: запрос не удался (%s): %s", CATEGORIES_URL, e)
        return None

    if response.status_code != 200:
        logger.warning("categories: HTTP %s, тело: %s", response.status_code, response.text[:300])
        return None

    try:
        raw = response.json().get("data") or []
    except Exception as e:
        logger.warning("categories: не удалось разобрать ответ: %s", e)
        return None

    categories = [
        {
            "id": int(item["id"]),
            "name": str(item.get("name") or "").strip(),
            "description": str(item.get("description") or "").strip(),
            "line_id": item.get("recommendedLineId"),
        }
        for item in raw
        # HIDDEN — категории специалистов, их пользователь при создании выбрать не может.
        if item.get("userSelectable") and item.get("type") == "GENERAL" and item.get("id") is not None
    ]

    with _categories_lock:
        _categories_cache["at"] = now
        _categories_cache["value"] = categories
    return categories


def _drop_cache() -> None:
    """Только для тестов: следующий вызов снова пойдёт на бэкенд."""
    with _categories_lock:
        _categories_cache["at"] = 0.0
        _categories_cache["value"] = None


def _format_categories(categories: List[dict]) -> str:
    """
    Список для модели: только id, название и описание.

    Рекомендованную линию поддержки сюда НЕ кладём: линию проставляет сам тул по категории,
    а лишнее поле в выдаче — это приглашение модели начать выбирать линию самостоятельно.
    """
    return "\n".join(
        f"{item['id']}. {item['name']}" + (f" — {item['description']}" if item["description"] else "")
        for item in categories
    )


def _coerce_category_id(value) -> Optional[int]:
    """Модель отдаёт номер то числом, то строкой «3», то строкой «3. Принтеры»."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    match = re.match(r"\s*(\d+)", str(value))
    return int(match.group(1)) if match else None


def _pick_category(categories: List[dict], category_id: Optional[int]) -> Optional[dict]:
    if category_id is None:
        return None
    return next((item for item in categories if item["id"] == category_id), None)
