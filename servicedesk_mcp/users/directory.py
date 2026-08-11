"""
Справочник сотрудников компании: ФИО, отдел, должность.

Результат не зависит от того, кто спрашивает (бэкенд отдаёт всех активных пользователей
без фильтрации по вызывающему), поэтому кэшируется на процесс — так же, как справочник
категорий заявок (см. tickets/categories.py).
"""
import logging
import threading
import time
from typing import Dict, List, Optional

import httpx

from ..config import API_TIMEOUT, USERS_DIRECTORY_CACHE_TTL_SECONDS, USERS_DIRECTORY_PAGE_SIZE, USERS_DIRECTORY_URL

logger = logging.getLogger("servicedesk-mcp")

_directory_cache: Dict[str, object] = {"at": 0.0, "value": None}
_directory_lock = threading.Lock()


def _load_directory(headers: dict) -> Optional[dict]:
    """
    Первая страница GET /api/v1/users/directory (size=USERS_DIRECTORY_PAGE_SIZE).

    `headers` приходят готовыми из `servicedesk_mcp.auth.resolve_auth` — каким способом
    аутентифицирован запрос, этот модуль не знает и знать не должен.

    Возвращает None при ошибке — это надо отличать от «сотрудников нет», иначе агент
    решит, что справочник и правда пуст, вместо того чтобы сказать «сервис недоступен».
    """
    now = time.monotonic()
    with _directory_lock:
        cached = _directory_cache["value"]
        if cached is not None and now - float(_directory_cache["at"]) < USERS_DIRECTORY_CACHE_TTL_SECONDS:
            return cached  # type: ignore[return-value]

    try:
        response = httpx.get(
            USERS_DIRECTORY_URL,
            params={"size": USERS_DIRECTORY_PAGE_SIZE, "page": 0},
            headers=headers,
            timeout=API_TIMEOUT,
        )
    except httpx.HTTPError as e:
        logger.warning("directory: запрос не удался (%s): %s", USERS_DIRECTORY_URL, e)
        return None

    if response.status_code != 200:
        logger.warning("directory: HTTP %s, тело: %s", response.status_code, response.text[:300])
        return None

    try:
        page = response.json().get("data") or {}
        employees = [
            {
                "fio": str(item.get("fio") or "").strip(),
                "department": str(item.get("departmentName") or "").strip(),
                "position": str(item.get("positionName") or "").strip(),
            }
            for item in page.get("content") or []
            if item.get("fio")
        ]
        total = int(page.get("totalElements") if page.get("totalElements") is not None else len(employees))
    except Exception as e:
        logger.warning("directory: не удалось разобрать ответ: %s", e)
        return None

    result = {"employees": employees, "total": total}
    with _directory_lock:
        _directory_cache["at"] = now
        _directory_cache["value"] = result
    return result


def _drop_cache() -> None:
    """Только для тестов: следующий вызов снова пойдёт на бэкенд."""
    with _directory_lock:
        _directory_cache["at"] = 0.0
        _directory_cache["value"] = None


def _format_directory(employees: List[dict]) -> str:
    lines = []
    for item in employees:
        meta = ", ".join(part for part in (item["department"], item["position"]) if part)
        lines.append(item["fio"] + (f" — {meta}" if meta else ""))
    return "\n".join(lines)
