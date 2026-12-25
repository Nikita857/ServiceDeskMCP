"""
Справочник сотрудников компании: ФИО, отдел, должность.

Результат не зависит от того, кто спрашивает (бэкенд отдаёт всех активных пользователей
без фильтрации по вызывающему), поэтому кэшируется на процесс — так же, как справочник
категорий заявок (см. tickets/categories.py).
"""
import hashlib
import logging
import threading
import time
from typing import Dict, List, Optional

import httpx

from ..config import API_TIMEOUT, USERS_DIRECTORY_CACHE_TTL_SECONDS, USERS_DIRECTORY_PAGE_SIZE, USERS_DIRECTORY_URL

logger = logging.getLogger("servicedesk-mcp")

_directory_cache: Dict[str, object] = {"at": 0.0, "value": None, "key": None}
_directory_lock = threading.Lock()


def _load_directory(headers: dict, page: int = 0, page_size: Optional[int] = None,
                    name: str = "", department: str = "", position: str = "") -> Optional[dict]:
    """
    Первая страница GET /api/v1/users/directory (size=USERS_DIRECTORY_PAGE_SIZE).

    `headers` приходят готовыми из `servicedesk_mcp.auth.resolve_auth` — каким способом
    аутентифицирован запрос, этот модуль не знает и знать не должен.

    Возвращает None при ошибке — это надо отличать от «сотрудников нет», иначе агент
    решит, что справочник и правда пуст, вместо того чтобы сказать «сервис недоступен».
    """
    size = USERS_DIRECTORY_PAGE_SIZE if page_size is None else page_size
    filtered = bool(name or department or position)
    params = {"size": size, "page": page}
    if page_size is not None:
        params["sort"] = ["fio,asc", "id,asc"]
    if filtered:
        params.update({"name": name, "department": department, "position": position})
    url = USERS_DIRECTORY_URL + ("/search" if filtered else "")
    identity = hashlib.sha256(repr(sorted(headers.items())).encode("utf-8")).hexdigest()
    cache_key = (identity, page, size, name, department, position)
    now = time.monotonic()
    with _directory_lock:
        cached = _directory_cache["value"]
        if cached is not None and _directory_cache["key"] == cache_key and now - float(_directory_cache["at"]) < USERS_DIRECTORY_CACHE_TTL_SECONDS:
            return cached  # type: ignore[return-value]

    try:
        response = httpx.get(
            url,
            params=params,
            headers=headers,
            timeout=API_TIMEOUT,
        )
    except httpx.HTTPError as e:
        logger.warning("directory: запрос справочника не удался (%s)", type(e).__name__)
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
        _directory_cache["key"] = cache_key
    return result


def _drop_cache() -> None:
    """Только для тестов: следующий вызов снова пойдёт на бэкенд."""
    with _directory_lock:
        _directory_cache["at"] = 0.0
        _directory_cache["value"] = None
        _directory_cache["key"] = None


def _format_directory(employees: List[dict]) -> str:
    lines = []
    for item in employees:
        meta = ", ".join(part for part in (item["department"], item["position"]) if part)
        lines.append(item["fio"] + (f" — {meta}" if meta else ""))
    return "\n".join(lines)
