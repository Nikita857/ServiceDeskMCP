"""
Приведение и проверка JWT, который модель копирует из текста промпта.

Всё в этом модуле существует по одной причине: модель воспроизводит полуторакилобайтную
случайную строку вручную и делает это ненадёжно. Бэкенд на испорченное значение отвечает
`Malformed protected header JSON` — сообщением, по которому причина не читается.
"""
import base64
import json
import logging
import re
from typing import Optional

from ..config import MCP_CONVERSATION_ID_HEADER, MCP_SERVICE_KEY, MCP_SERVICE_KEY_HEADER
from ..util import _short_hash

logger = logging.getLogger("servicedesk-mcp")

_JWT_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_BEARER_PREFIX_RE = re.compile(r"^\s*bearer\s+", re.IGNORECASE)
# Заголовок любого JWT — base64url от JSON, то есть всегда начинается с `eyJ` (это `{"`).
_JWT_HEADER_PREFIX = "eyJ"
_JWT_GARBAGE_PREFIX_MAX = 8


def _normalize_token(raw: str) -> str:
    """
    Приводит то, что подставила модель, к «голому» JWT.

    Модель копирует токен из текста промпта, а не из структурированного поля, и по дороге
    к нему прилипает оформление: кавычки, обратные апострофы, угловые скобки, префикс
    `Bearer `, перенос строки посередине.
    """
    token = (raw or "").strip().strip("\"'`<>")
    token = _BEARER_PREFIX_RE.sub("", token).strip("\"'`<>")
    # Внутри JWT пробелов и переносов не бывает — всё, что есть, добавила модель.
    token = "".join(token.split())

    # Модель копирует полуторакилобайтную случайную строку из текста промпта и иногда
    # приклеивает к её началу пару лишних символов (поймано на бою: 'gwt' перед eyJhbGciO...,
    # остальные 1486 символов при этом целые). Срезаем короткий мусор перед заголовком JWT.
    # Ошибиться здесь не опасно: подпись проверяет бэкенд, неверная починка даёт обычный 401,
    # а не проход мимо аутентификации. Длинный префикс не трогаем — это уже не опечатка при
    # копировании, а другое значение, и его надо отвергать, а не чинить.
    if not token.startswith(_JWT_HEADER_PREFIX):
        start = token.find(_JWT_HEADER_PREFIX)
        if 0 < start <= _JWT_GARBAGE_PREFIX_MAX:
            logger.warning("create_ticket: отрезан мусорный префикс перед JWT: %r", token[:start])
            token = token[start:]

    return token


def _token_problem(token: str) -> Optional[str]:
    """
    Проверка токена до похода в сеть. Три разные причины — три разных текста, иначе
    любая из них приходит как 401 «сессия истекла» и чинить идут не туда.
    """
    # Здесь и ниже формулировки без слова «тикет»: тем же кодом пользуется
    # list_ticket_categories. И «повторить нечего» отделено от «повтори аккуратнее» —
    # модель выполняет ту инструкцию, которую видит в результате тула, а не ту, что
    # в промпте, так что призыв к повтору должен стоять ровно там, где повтор осмыслен.
    if not token:
        return ("Не удалось выполнить действие: токен пользователя не передан. "
                "Предложи обратиться к живому оператору.")

    # Плейсхолдер из YandexAiAgentLlmGateway.buildPrompt(): бэкенд не положил в промпт
    # настоящий токен — повторный вызов ничего не изменит.
    if token == "very_strong_token":
        return ("Не удалось выполнить действие: токен пользователя не передан. "
                "Предложи обратиться к живому оператору.")

    # Модель подставила саму переменную промпта вместо её значения, либо обрезала JWT.
    segments = token.split(".")
    if ("{{" in token or "}}" in token
            or len(segments) != 3
            or not all(_JWT_SEGMENT_RE.match(segment) for segment in segments)
            # Заголовок любого JWT — это base64url от JSON, то есть всегда начинается с
            # `eyJ` (закодированное `{"`). Проверка дешёвая и ловит ровно тот случай, когда
            # мусор доезжает до бэкенда и падает там как Malformed protected header JSON.
            or not segments[0].startswith("eyJ")):
        # Значение испортилось при копировании — один аккуратный повтор здесь оправдан
        # (поймано на бою: к целому токену приклеились три лишних символа).
        return ("Токен передан некорректно: значение изменилось при копировании. "
                "Скопируй его целиком, ничего не дописывая до и после, и вызови инструмент "
                "ещё раз. Если и на этот раз не выйдет — предложи обратиться к живому оператору.")

    return None


def _service_auth_headers(conversation_id) -> Optional[dict]:
    """
    Заголовки служебной аутентификации MCP → бэкенд вместо JWT пользователя.

    Проверено эмпирически: ни транспортный заголовок от провайдера (`.authorization()`
    на `Tool.Mcp`), ни подстановка `{{token}}` в заголовке коннектора MCP Hub — не
    работают, Yandex AI Studio ни то ни другое не поддерживает. Вместо этого MCP
    предъявляет общий с бэкендом статический секрет (`MCP_SERVICE_KEY`) и id диалога —
    бэкенд сам находит владельца диалога и аутентифицирует запрос от его имени
    (см. `McpServiceAuthFilter` в бэкенде). JWT пользователя тут вообще не участвует.

    `None`, если секрет не сконфигурирован или `conversation_id` не похож на число —
    тогда вызывающий код падает обратно на JWT из аргумента `token`, как раньше.
    """
    if not MCP_SERVICE_KEY or conversation_id is None:
        return None
    try:
        conv_id = int(conversation_id)
    except (TypeError, ValueError):
        return None
    return {
        MCP_SERVICE_KEY_HEADER: MCP_SERVICE_KEY,
        MCP_CONVERSATION_ID_HEADER: str(conv_id),
    }


def _token_log_fields(token: str) -> tuple:
    """
    То, что можно писать в лог: длина, длины сегментов и короткий хэш — но не значение.

    Раньше сюда входили первые 12 символов. Для JWT это безобидный префикс заголовка
    (`eyJhbGciOiJ...`), одинаковый у всех токенов. Для непрозрачного 36-символьного
    токена хода те же 12 символов — треть секрета, а логи уезжают в logstash. Хэш
    сохраняет то, ради чего префикс и добавляли: два разных значения в логе различимы.
    """
    return len(token), [len(s) for s in token.split(".")], _short_hash(token)


def _token_subject(token: str) -> str:
    """
    Идентификатор пользователя из payload JWT. Подпись не проверяем — это работа бэкенда,
    здесь значение нужно только как часть ключа дедупликации.

    Ключ на самом токене был бы хрупким: фронт может обновить access-токен между первым
    вызовом и повтором модели, ключ бы поменялся, и дедуп молча перестал бы работать
    ровно в том сценарии, ради которого он существует.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        subject = str(json.loads(base64.urlsafe_b64decode(payload)).get("sub") or "").strip()
        if subject:
            return subject
    except Exception as e:
        logger.debug("Не удалось прочитать sub из токена: %s", e)
    return _short_hash(token)
