"""Извлечение текста из инструкций (.pdf и .txt) с кэшем по mtime+размеру."""
import logging
from functools import lru_cache
from typing import List, Tuple

import pypdf

from ..config import OCR_MIN_CHARS_PER_PAGE
from .files import _file_stamp, _is_pdf, _is_txt

logger = logging.getLogger("servicedesk-mcp")


def _page_text(page: "pypdf.PageObject", page_num: int) -> str:
    """Битая страница не должна ронять весь вызов тула."""
    try:
        return page.extract_text() or ""
    except Exception as e:
        logger.warning("Failed to extract text from page %s: %s", page_num, e)
        return f"[Не удалось извлечь текст страницы {page_num}: {e}]"


@lru_cache(maxsize=16)
def _page_texts_cached(filepath: str, stamp: Tuple[int, int]) -> Tuple[str, ...]:
    with open(filepath, "rb") as f:
        reader = pypdf.PdfReader(f)
        return tuple(_page_text(page, idx + 1) for idx, page in enumerate(reader.pages))


def pdf_page_texts(filepath: str) -> Tuple[str, ...]:
    """Текстовый слой каждой страницы по отдельности (индекс 0 — страница 1).

    Нужен распознаванию: гнать через OCR имеет смысл только страницы, где текста нет.
    Кэш общий с extract_text_from_file, поэтому поиск не парсит документ дважды."""
    return _page_texts_cached(filepath, _file_stamp(filepath))


@lru_cache(maxsize=16)
def _extract_text_cached(filepath: str, stamp: Tuple[int, int]) -> str:
    if _is_txt(filepath):
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    if _is_pdf(filepath):
        return "\n".join(_page_texts_cached(filepath, stamp))

    return ""


def extract_text_from_file(filepath: str) -> str:
    """Текст файла целиком. Кэшируется по (путь, mtime, размер) — поиск больше не
    перепарсивает каждый PDF на каждый запрос."""
    return _extract_text_cached(filepath, _file_stamp(filepath))


def page_has_text_layer(page_text: str) -> bool:
    """У отсканированной страницы текстового слоя нет вовсе; редкие символы, которые
    pypdf всё же находит, — это колонтитул или номер страницы, а не содержимое."""
    return len(" ".join((page_text or "").split()).replace(" ", "")) >= OCR_MIN_CHARS_PER_PAGE


def scanned_pages(filepath: str) -> List[int]:
    """Номера страниц (1-based), которые придётся распознавать: текста в них нет.

    Смешанные документы — обычное дело: титул и оглавление свёрстаны текстом, а вклеенные
    схемы и таблицы отсканированы. Такие страницы берём из текстового слоя как есть."""
    return [
        number
        for number, text in enumerate(pdf_page_texts(filepath), start=1)
        if not page_has_text_layer(text)
    ]


def is_probably_scan(filepath: str) -> bool:
    """Документ стоит распознать: текстового слоя нет хотя бы у половины страниц.

    Порог именно долевой. Абсолютное «мало текста во всём файле» врёт на длинных
    документах: три текстовые страницы из ста дают приличный средний объём, а искать
    в остальных девяноста семи всё равно нечего."""
    texts = pdf_page_texts(filepath)
    if not texts:
        return False
    without_text = sum(1 for text in texts if not page_has_text_layer(text))
    return without_text * 2 >= len(texts)


@lru_cache(maxsize=32)
def _page_count_cached(filepath: str, stamp: Tuple[int, int]) -> int:
    with open(filepath, "rb") as f:
        return len(pypdf.PdfReader(f).pages)


def get_page_count(filepath: str) -> int:
    return _page_count_cached(filepath, _file_stamp(filepath))


def read_pdf_text(filepath: str, start: int, end: int) -> str:
    """Текст страниц [start, end] включительно, 1-based."""
    parts = []
    with open(filepath, "rb") as f:
        reader = pypdf.PdfReader(f)
        for page_num in range(start, end + 1):
            parts.append(f"--- Page {page_num} ---\n{_page_text(reader.pages[page_num - 1], page_num)}")
    return "\n".join(parts)
