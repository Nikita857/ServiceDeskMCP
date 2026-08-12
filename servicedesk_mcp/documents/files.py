"""Обмен файлами с бэкендом ServiceDesk: скачать вложение, залить результат.

Ходим под JWT самого пользователя — как create_ticket. Так права на вложение проверяет
бэкенд (файл принадлежит его диалогу), а MCP-серверу не нужен служебный доступ ко всему
хранилищу.
"""
import logging
import os
import re
import tempfile
import time
import urllib.parse
import zipfile
from typing import Dict, Optional, Tuple

import httpx

from ..config import (
    AGENT_FILE_CONTENT_URL,
    AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL,
    AGENT_FILE_UPLOAD_URL,
    DOCUMENT_CACHE_TTL_SECONDS,
    DOCUMENT_TIMEOUT,
    MAX_DOCUMENT_BYTES,
)
from ..util import _short_hash

logger = logging.getLogger("servicedesk-mcp")

DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_CONTENT_TYPES = {"docx": DOCX_CONTENT_TYPE, "xlsx": XLSX_CONTENT_TYPE, "pptx": PPTX_CONTENT_TYPE}

# Все три формата — это ZIP-архивы, различаются содержимым. Расширению из имени файла не
# доверяем: переименованный .doc → .docx открывался бы с невнятной ошибкой движка.
_ZIP_MAGIC = b"PK\x03\x04"
_DOCX_MARKER = "word/document.xml"
_XLSX_MARKER = "xl/workbook.xml"
_PPTX_MARKER = "ppt/presentation.xml"

_FILENAME_STAR_RE = re.compile(r"filename\*\s*=\s*UTF-8''([^;]+)", re.IGNORECASE)
_FILENAME_RE = re.compile(r'filename\s*=\s*"?([^";]+)"?', re.IGNORECASE)


class DocumentError(Exception):
    """Ошибка, текст которой можно отдать модели как есть: она уже написана для неё."""


# Скачанный шаблон между вызовами: inspect_document и fill_document идут подряд в одном
# ходе модели. Ключ включает хэш значения аутентификации — чужой пользователь не получит
# чужой файл даже при совпадении file_id. С токеном хода значение меняется каждый ответ,
# поэтому кэш живёт в границах хода; пара inspect → fill идёт внутри одного, попадание
# сохраняется.
_cache: Dict[str, Tuple[float, str, str, str]] = {}


def _cache_key(cache_seed: str, file_id: int) -> str:
    return f"{cache_seed}:{file_id}"


def _drop_cache() -> None:
    """Для тестов и для ручного сброса."""
    _cache.clear()


def _cached(key: str) -> Optional[Tuple[str, str, str]]:
    entry = _cache.get(key)
    if entry is None:
        return None
    saved_at, path, filename, kind = entry
    if time.time() - saved_at > DOCUMENT_CACHE_TTL_SECONDS or not os.path.isfile(path):
        _cache.pop(key, None)
        return None
    return path, filename, kind


def _filename_from_headers(headers, fallback: str) -> str:
    disposition = headers.get("Content-Disposition") or ""
    match = _FILENAME_STAR_RE.search(disposition)
    if match:
        return urllib.parse.unquote(match.group(1)).strip('"')
    match = _FILENAME_RE.search(disposition)
    if match:
        return match.group(1).strip()
    return fallback


def detect_kind(path: str) -> str:
    """`docx` | `xlsx` | `pptx` — по содержимому архива, а не по расширению."""
    with open(path, "rb") as f:
        if f.read(4) != _ZIP_MAGIC:
            raise DocumentError(
                "Этот файл не Word, не Excel и не PowerPoint в современном формате. "
                "Скорее всего это старый .doc/.xls/.ppt или PDF — попроси пользователя "
                "пересохранить бланк как .docx/.xlsx/.pptx и приложить снова."
            )
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile as e:
        raise DocumentError("Файл повреждён и не открывается — попроси приложить его заново.") from e

    if _DOCX_MARKER in names:
        return "docx"
    if _XLSX_MARKER in names:
        return "xlsx"
    if _PPTX_MARKER in names:
        return "pptx"
    raise DocumentError(
        "Внутри файла нет ни документа Word, ни книги Excel, ни презентации PowerPoint. "
        "Попроси пользователя приложить сам бланк в формате .docx, .xlsx или .pptx."
    )


def download_attachment(auth, file_id: int) -> Tuple[str, str, str]:
    """Скачивает вложение диалога во временный файл.

    `auth` — результат `servicedesk_mcp.auth.resolve_auth`: готовые заголовки и затравка
    для ключа кэша. Возвращает (путь, имя файла, вид документа). Ошибки — уже текстом
    для модели.
    """
    key = _cache_key(auth.cache_seed, file_id)
    hit = _cached(key)
    if hit is not None:
        return hit

    url = AGENT_FILE_CONTENT_URL.format(file_id=file_id)
    try:
        response = httpx.get(url, headers=auth.headers, timeout=DOCUMENT_TIMEOUT)
    except httpx.TimeoutException as e:
        raise DocumentError("Файл не удалось получить: хранилище не ответило вовремя. "
                            "Попроси пользователя повторить через минуту.") from e
    except httpx.HTTPError as e:
        logger.warning("download_attachment: сеть недоступна (%s): %s", url, e)
        raise DocumentError("Файл не удалось получить: сервис хранения недоступен. "
                            "Предложи обратиться к живому оператору.") from e

    if response.status_code == 404:
        raise DocumentError(f"Файла с номером {file_id} нет. Проверь номер в сообщении "
                            f"пользователя или попроси приложить файл ещё раз.")
    if response.status_code in (401, 403):
        raise DocumentError("Нет доступа к этому файлу: он приложен в другом диалоге или "
                            "сессия пользователя истекла. Попроси приложить файл в этот чат.")
    if response.status_code != 200:
        logger.warning("download_attachment: HTTP %s для file_id=%s", response.status_code, file_id)
        raise DocumentError("Файл не удалось получить: хранилище вернуло ошибку. "
                            "Предложи обратиться к живому оператору.")

    content = response.content
    if len(content) > MAX_DOCUMENT_BYTES:
        raise DocumentError(
            f"Файл слишком большой ({len(content) // (1024 * 1024)} МБ, предел "
            f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} МБ). Попроси прислать только бланк, "
            f"без вложенных сканов и фотографий."
        )

    filename = _filename_from_headers(response.headers, f"file_{file_id}")
    # Каталог не удаляем: путь живёт в кэше до следующего обращения. Временные файлы
    # чистит система — документы небольшие и складываются в общий tmp.
    directory = tempfile.mkdtemp(prefix="sd_doc_")
    path = os.path.join(directory, os.path.basename(filename) or f"file_{file_id}")
    with open(path, "wb") as f:
        f.write(content)

    kind = detect_kind(path)
    _cache[key] = (time.time(), path, filename, kind)
    logger.info("Скачан шаблон file_id=%s (%s, %s байт, аутентификация %s)",
                file_id, kind, len(content), auth.cache_seed)
    return path, filename, kind


def upload_result(auth, path: str, filename: str, kind: str, source_file_id: int) -> str:
    """Заливает готовый документ в бэкенд и возвращает ссылку на скачивание.

    source_file_id — номер исходного бланка: по нему бэкенд определяет диалог, к которому
    относится документ, и проверяет права (номера диалога MCP-сервер не знает).
    """
    content_type = _CONTENT_TYPES[kind]
    logger.info("upload_result: отправляю %r (kind=%s, source_file_id=%s)", filename, kind, source_file_id)
    try:
        with open(path, "rb") as f:
            response = httpx.post(
                AGENT_FILE_UPLOAD_URL,
                files={"file": (filename, f, content_type)},
                data={"sourceFileId": str(source_file_id)},
                headers=auth.headers,
                timeout=DOCUMENT_TIMEOUT,
            )
    except httpx.TimeoutException as e:
        raise DocumentError("Документ заполнен, но сохранить его не удалось: хранилище не "
                            "ответило вовремя. Попроси повторить запрос.") from e
    except httpx.HTTPError as e:
        logger.warning("upload_result: сеть недоступна (%s): %s", AGENT_FILE_UPLOAD_URL, e)
        raise DocumentError("Документ заполнен, но сохранить его не удалось: сервис хранения "
                            "недоступен. Предложи обратиться к живому оператору.") from e

    if response.status_code not in (200, 201):
        logger.warning("upload_result: HTTP %s, тело: %s", response.status_code, response.text[:500])
        raise DocumentError("Документ заполнен, но сохранить его не удалось. "
                            "Предложи обратиться к живому оператору.")

    try:
        url = str((response.json().get("data") or {})["downloadUrl"]).strip()
    except Exception as e:
        logger.warning("upload_result: не удалось разобрать ответ бэкенда: %s", e)
        raise DocumentError("Документ заполнен и сохранён, но ссылку на него получить не "
                            "удалось. Предложи обратиться к живому оператору.") from e

    if not url:
        raise DocumentError("Документ заполнен и сохранён, но ссылка пришла пустой. "
                            "Предложи обратиться к живому оператору.")
    return url


def upload_result_for_conversation(auth, path: str, filename: str, kind: str, conversation_id: int) -> str:
    """Заливает документ, заполненный из ШАБЛОНА С ДИСКА СЕРВЕРА, и возвращает ссылку.

    В отличие от upload_result: исходного вложения пользователя здесь нет, поэтому бэкенду
    нечего резолвить как sourceFileId. Вместо него шлём conversation_id — бэкенд проверяет
    права по владению диалогом напрямую.
    """
    content_type = _CONTENT_TYPES[kind]
    logger.info("upload_result_for_conversation: отправляю %r (kind=%s, conversation_id=%s)",
                filename, kind, conversation_id)
    try:
        with open(path, "rb") as f:
            response = httpx.post(
                AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL,
                files={"file": (filename, f, content_type)},
                data={"conversationId": str(conversation_id)},
                headers=auth.headers,
                timeout=DOCUMENT_TIMEOUT,
            )
    except httpx.TimeoutException as e:
        raise DocumentError("Документ заполнен, но сохранить его не удалось: хранилище не "
                            "ответило вовремя. Попроси повторить запрос.") from e
    except httpx.HTTPError as e:
        logger.warning("upload_result_for_conversation: сеть недоступна (%s): %s",
                       AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL, e)
        raise DocumentError("Документ заполнен, но сохранить его не удалось: сервис хранения "
                            "недоступен. Предложи обратиться к живому оператору.") from e

    if response.status_code not in (200, 201):
        logger.warning("upload_result_for_conversation: HTTP %s, тело: %s",
                       response.status_code, response.text[:500])
        raise DocumentError("Документ заполнен, но сохранить его не удалось. "
                            "Предложи обратиться к живому оператору.")

    try:
        url = str((response.json().get("data") or {})["downloadUrl"]).strip()
    except Exception as e:
        logger.warning("upload_result_for_conversation: не удалось разобрать ответ бэкенда: %s", e)
        raise DocumentError("Документ заполнен и сохранён, но ссылку на него получить не "
                            "удалось. Предложи обратиться к живому оператору.") from e

    if not url:
        raise DocumentError("Документ заполнен и сохранён, но ссылка пришла пустой. "
                            "Предложи обратиться к живому оператору.")
    return url


def result_filename(source_name: str, requested: Optional[str]) -> str:
    """Имя итогового файла: либо предложенное моделью, либо «исходное (заполнено)»."""
    base, extension = os.path.splitext(os.path.basename(source_name))
    if requested:
        candidate = os.path.basename(requested.strip())
        if candidate:
            name, requested_extension = os.path.splitext(candidate)
            # Расширение всегда берём от исходника: модель любит дописать .doc или .pdf.
            return f"{name or base}{extension}"
    return f"{base} (заполнено){extension}"
