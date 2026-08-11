"""
Единственное место, где собираются заголовки аутентификации MCP → бэкенд.

Раньше каждый модуль строил их сам, и способов было два: `Authorization: Bearer <JWT>`
(токен пользователя, скопированный моделью из промпта) и служебная пара
ключ + id диалога. Первый способ означал, что полуторакилобайтный JWT пользователя
уезжает к провайдеру LLM и оседает в истории промптов; второй позволял предъявителю
ключа назвать любой id диалога и действовать за любого пользователя.

Сейчас основной путь — пер-ходовой токен: короткий, привязанный к паре
(диалог, владелец), живущий минуты. Бэкенд резолвит владельца сам, id диалога в
заголовках больше не участвует.

Ветвление по форме значения — это и есть механизм независимого выката: пока в промпт
подставляется JWT (флаг `ai.agent.mcp.turn-token-in-prompt=false` на бэкенде), работает
старый путь; как только там появится `sdt_...`, автоматически включится новый. Ни
сигнатуры тулов, ни имя переменной промпта при этом не меняются.
"""
import logging
import re
from typing import NamedTuple, Optional, Tuple

from .config import (
    MCP_SERVICE_KEY,
    MCP_SERVICE_KEY_HEADER,
    MCP_TURN_TOKEN_HEADER,
    TURN_TOKEN_BODY_LENGTH,
    TURN_TOKEN_PREFIX,
)
from .tickets.token import _normalize_token, _service_auth_headers, _token_problem
from .util import _short_hash

logger = logging.getLogger("servicedesk-mcp")

_TURN_TOKEN_RE = re.compile(
    rf"^{re.escape(TURN_TOKEN_PREFIX)}[A-Za-z0-9]{{{TURN_TOKEN_BODY_LENGTH}}}$"
)

_NO_SERVICE_KEY = (
    "Не удалось выполнить действие: служебный доступ не настроен на сервере. "
    "Повторять вызов бессмысленно — предложи обратиться к живому оператору."
)


class Auth(NamedTuple):
    """
    Готовые заголовки запроса и «затравка» для ключей кэша.

    `cache_seed` — это хэш значения, а не само значение: ключами кэша скачанных
    документов раньше служил хэш JWT, и разделение пользователей должно сохраниться,
    но класть секрет в ключи (и, значит, в имена файлов) незачем.
    """
    headers: dict
    cache_seed: str


def _looks_like_turn_token(value: str) -> bool:
    return bool(_TURN_TOKEN_RE.match(value or ""))


def resolve_auth(raw_token: str, conversation_id=None) -> Tuple[Optional[Auth], Optional[str]]:
    """
    Разбирает значение, которое модель подставила в аргумент `token`.

    Возвращает ровно одно из двух: готовый `Auth` либо текст проблемы для модели
    (`problem`). Текст пишется так, чтобы модель поняла, осмысленно ли повторять вызов:
    «значение испортилось при копировании» — повторить стоит, «на сервере не настроено» —
    нет. Оба варианта одинаково приходили бы как 401, если бы мы просто шли в сеть.
    """
    token = _normalize_token(raw_token)

    # Значение вообще не подставилось: пустая строка, нераскрытая переменная промпта
    # (`{{token}}`) или плейсхолдер бэкенда. Проверять это надо ДО legacy-ветки: там при
    # наличии conversation_id собрались бы валидные служебные заголовки, запрос молча
    # прошёл бы по старой схеме и замаскировал сломанный промпт.
    if not token or "{{" in token or "}}" in token or token == "very_strong_token":
        return None, _token_problem(token)

    if _looks_like_turn_token(token):
        # Новая схема. Служебный ключ обязателен: без него бэкенд ответит 401, и модель
        # получит невнятный отказ вместо понятного объяснения.
        if not MCP_SERVICE_KEY:
            logger.error("resolve_auth: получен токен хода, но MCP_SERVICE_KEY не сконфигурирован")
            return None, _NO_SERVICE_KEY
        return Auth(
            headers={
                MCP_SERVICE_KEY_HEADER: MCP_SERVICE_KEY,
                MCP_TURN_TOKEN_HEADER: token,
            },
            cache_seed=_short_hash(token),
        ), None

    # --- Ниже DEPRECATED-ветка: JWT пользователя. Удаляется после того, как бэкенд
    # переключит turn-token-in-prompt=true и это подтвердится на бою. ---

    service_headers = _service_auth_headers(conversation_id)
    if service_headers:
        # Старая служебная схема: личность выводится из id диалога.
        return Auth(headers=service_headers, cache_seed=_short_hash(token or "")), None

    problem = _token_problem(token)
    if problem:
        return None, problem

    return Auth(
        headers={"Authorization": f"Bearer {token}"},
        cache_seed=_short_hash(token),
    ), None


def is_turn_token_scheme(auth: Auth) -> bool:
    """Для логов и диагностики: по какому пути аутентифицирован запрос."""
    return MCP_TURN_TOKEN_HEADER in auth.headers
