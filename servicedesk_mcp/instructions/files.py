"""Пути к файлам инструкций, ключи кэша и нормализация диапазонов страниц."""
import logging
import os
from typing import List, Optional, Tuple

from ..config import ALLOWED_EXTENSIONS, BASE_DIR, IMAGES_DIR
from ..util import _short_hash

logger = logging.getLogger("servicedesk-mcp")


def _ensure_images_dir() -> None:
    """Создаём папку картинок лениво, а не побочным эффектом импорта модуля."""
    os.makedirs(IMAGES_DIR, exist_ok=True)


def _has_allowed_extension(path: str) -> bool:
    return path.lower().endswith(ALLOWED_EXTENSIONS)


def _is_pdf(path: str) -> bool:
    return path.lower().endswith(".pdf")


def _is_txt(path: str) -> bool:
    return path.lower().endswith(".txt")


def resolve_instruction(filename: str, require_pdf: bool = False) -> Tuple[Optional[str], Optional[str]]:
    """
    Единая точка резолва имени файла инструкции.
    Возвращает (путь, None) либо (None, текст ошибки).
    """
    safe_filename = os.path.basename(filename or "").strip()
    if not safe_filename or safe_filename in (".", ".."):
        return None, f"Invalid filename: {filename}"

    filepath = os.path.join(BASE_DIR, safe_filename)
    if not os.path.isfile(filepath):
        return None, f"File not found: {safe_filename}"

    # Сравнение регистронезависимое: раньше MANUAL.PDF попадал в list_instructions,
    # но проваливался во всех остальных тулах.
    if not _has_allowed_extension(filepath):
        return None, f"Unsupported file type: {safe_filename} (supported: .pdf, .txt)"

    if require_pdf and not _is_pdf(filepath):
        return None, f"Error: This tool works only with PDF files (got {safe_filename})"

    return filepath, None


def _file_stamp(filepath: str) -> Tuple[int, int]:
    stat = os.stat(filepath)
    return stat.st_mtime_ns, stat.st_size


def _doc_id(filepath: str) -> str:
    """Стабильный идентификатор документа. Нужен отдельно от версии, потому что
    _safe_name() схлопывает кириллицу в подчёркивания и разные файлы могут дать
    одинаковый префикс имени."""
    return _short_hash(os.path.abspath(filepath))


def _version_stamp(filepath: str) -> str:
    """Меняется при изменении файла — этим инвалидируется кэш картинок."""
    mtime_ns, size = _file_stamp(filepath)
    return _short_hash(f"{mtime_ns}:{size}")


def _cache_key(filepath: str) -> str:
    return f"{_doc_id(filepath)}_{_version_stamp(filepath)}"


def normalize_page_range(
        total_pages: int,
        page_start: Optional[int],
        page_end: Optional[int]
) -> Tuple[int, int, Optional[str]]:
    """
    Приводит запрошенный диапазон к 1-based включительному [start, end] внутри документа.
    Возвращает (start, end, ошибка). Используется всеми тулами, чтобы текст и скриншоты
    гарантированно шли по одному и тому же диапазону.
    """
    if total_pages <= 0:
        return 1, 0, "Document has no pages"

    start = 1 if page_start is None else max(1, min(int(page_start), total_pages))
    end = total_pages if page_end is None else max(1, min(int(page_end), total_pages))

    if end < start:
        return start, end, f"Invalid page range: page_end ({page_end}) is before page_start ({page_start})"

    return start, end, None


def _contiguous_runs(pages: List[int]) -> List[List[int]]:
    runs: List[List[int]] = []
    for page in pages:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    return runs
