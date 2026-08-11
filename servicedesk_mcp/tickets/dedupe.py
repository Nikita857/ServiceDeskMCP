"""
Короткая память «этот пользователь только что просил ровно такой же тикет».

Модель повторяет вызов, если ответ показался ей неудачным (обрыв стрима, таймаут на её
стороне), — а тикет к этому моменту уже создан. Без этого в очередь поддержки уезжает дубль.
"""
import threading
import time
from typing import Dict, Optional, Tuple

from ..config import TICKET_DEDUPE_TTL_SECONDS
from ..util import _short_hash

_recent_tickets: Dict[str, Tuple[float, int]] = {}
_recent_tickets_lock = threading.Lock()


def _dedupe_key(cache_seed: str, title: str, description: str) -> str:
    """
    Ключ памяти о недавно созданном тикете.

    `cache_seed` — уже хэшированная затравка из `auth.resolve_auth`, сам секрет сюда не
    попадает: словарь живёт в памяти процесса и оказывается в дампах.

    Раньше затравка выводилась из claim `sub` JWT и потому переживала обновление
    access-токена. С токеном хода такого свойства нет — значение меняется каждый ответ,
    и память работает в границах хода. Это осознанный размен: повторные вызовы модели
    внутри одного ответа (ровно тот случай, ради которого модуль написан) по-прежнему
    ловятся, а межходовые дубли требуют подтверждения пользователя и так.
    """
    return _short_hash(
        f"{cache_seed}|{title.strip().lower()}|{description.strip().lower()}"
    )


def _recall_recent_ticket(key: str) -> Optional[int]:
    now = time.monotonic()
    with _recent_tickets_lock:
        expired = [k for k, (created, _) in _recent_tickets.items()
                   if now - created > TICKET_DEDUPE_TTL_SECONDS]
        for k in expired:
            del _recent_tickets[k]
        entry = _recent_tickets.get(key)
    return entry[1] if entry else None


def _remember_ticket(key: str, ticket_id: int) -> None:
    with _recent_tickets_lock:
        _recent_tickets[key] = (time.monotonic(), ticket_id)


def _forget_all() -> None:
    """Только для тестов: сбрасывает память между сценариями."""
    with _recent_tickets_lock:
        _recent_tickets.clear()
