"""Распознавание текста: рендер страниц PDF в картинки + Tesseract.

Отличие от рендера в instructions/render.py: там страницы делаются маленькими, чтобы
показать их пользователю и не раздуть ответ, а здесь наоборот — 300 dpi в оттенках серого
и никакого кэша на диске, потому что картинка нужна ровно один раз, а результат работы —
текст.
"""
import logging
import os
from datetime import datetime
from typing import Callable, Dict, List, Optional

from pdf2image import convert_from_path

from ..config import (
    MAX_OCR_PAGES,
    OCR_DPI,
    OCR_PAGE_CHUNK,
    POPPLER_PATH,
    TESSERACT_CMD,
    TESSERACT_LANG,
)
from ..instructions.files import _contiguous_runs
from ..instructions.text import pdf_page_texts, scanned_pages

logger = logging.getLogger("servicedesk-mcp")

ProgressCallback = Callable[[int, int], None]


class TesseractUnavailable(Exception):
    """Отдельный тип, чтобы тул отличил «программа не установлена» от «распознавание
    сломалось на конкретном файле» и сказал администратору, что именно доставить."""


class TooManyPages(Exception):
    """Документ слишком велик для одного прохода."""


def _pytesseract():
    """Импорт внутри функции — намеренно: пакет должен импортироваться и на машине, где
    OCR не установлен (тесты, да и остальным тулам он не нужен)."""
    import pytesseract

    if TESSERACT_CMD:
        pytesseract.pytesseract.tesseract_cmd = TESSERACT_CMD
    return pytesseract


def ensure_available() -> None:
    """Проверяет, что распознавать есть чем. Вызывается до старта фоновой задачи —
    иначе про отсутствующий Tesseract модель узнала бы только через минуту ожидания."""
    try:
        pt = _pytesseract()
    except ImportError as e:
        raise TesseractUnavailable(
            f"не установлен пакет pytesseract ({e}). Установка: pip install -e \".[ocr]\""
        ) from e

    try:
        pt.get_tesseract_version()
    except Exception as e:
        raise TesseractUnavailable(
            f"не найдена программа Tesseract по пути «{TESSERACT_CMD}» ({e}). "
            f"Установи Tesseract 5 и при необходимости укажи путь в переменной TESSERACT_CMD."
        ) from e

    # Языковые пакеты ставятся отдельно от самой программы: без rus.traineddata
    # распознавание не падает, а молча выдаёт латиницу вместо кириллицы.
    try:
        installed = set(pt.get_languages(config=""))
    except Exception as e:
        logger.debug("Не удалось получить список языков Tesseract: %s", e)
        return

    missing = [lang for lang in TESSERACT_LANG.split("+") if lang and lang not in installed]
    if missing:
        raise TesseractUnavailable(
            f"в Tesseract нет языковых пакетов: {', '.join(missing)} "
            f"(установлены: {', '.join(sorted(installed)) or 'нет'}). "
            f"Для русского нужен rus.traineddata."
        )


def recognize_pages(
        filepath: str,
        pages: List[int],
        on_progress: Optional[ProgressCallback] = None
) -> Dict[int, str]:
    """Распознаёт указанные страницы и возвращает {номер страницы: текст}.

    Страницы рендерятся пачками: одна страница A4 при 300 dpi занимает в памяти около
    8 МБ, и разворачивать ради распознавания весь документ незачем.
    """
    pt = _pytesseract()
    recognized: Dict[int, str] = {}
    done = 0
    total = len(pages)

    for run in _contiguous_runs(pages):
        for offset in range(0, len(run), OCR_PAGE_CHUNK):
            chunk = run[offset:offset + OCR_PAGE_CHUNK]
            images = convert_from_path(
                filepath,
                dpi=OCR_DPI,
                first_page=chunk[0],
                last_page=chunk[-1],
                # Tesseract всё равно приводит картинку к чёрно-белой, так что цвет —
                # это только втрое больше памяти и времени на распаковку.
                grayscale=True,
                poppler_path=POPPLER_PATH,
            )
            for index, image in enumerate(images):
                page_number = chunk[0] + index
                try:
                    text = pt.image_to_string(image, lang=TESSERACT_LANG) or ""
                    recognized[page_number] = text.strip()
                except Exception as e:
                    # Одна сбойная страница не должна отменять работу над остальными:
                    # лучше инструкция с дыркой, чем никакой.
                    logger.warning("Не удалось распознать страницу %s: %s", page_number, e)
                    recognized[page_number] = f"[Страницу {page_number} распознать не удалось: {e}]"
                finally:
                    image.close()

                done += 1
                if on_progress:
                    on_progress(done, total)

    return recognized


def recognize_document(filepath: str, on_progress: Optional[ProgressCallback] = None) -> str:
    """Готовый текст файла: распознанные страницы вперемешку с теми, где текстовый слой
    уже был. Номера страниц проставлены, чтобы модель могла сослаться на страницу
    исходного PDF, а не на позицию в расшифровке."""
    layer = pdf_page_texts(filepath)
    to_recognize = scanned_pages(filepath)

    if len(to_recognize) > MAX_OCR_PAGES:
        raise TooManyPages(
            f"страниц без текста {len(to_recognize)}, а за один раз распознаётся "
            f"не больше {MAX_OCR_PAGES}"
        )

    recognized = recognize_pages(filepath, to_recognize, on_progress) if to_recognize else {}

    body: List[str] = []
    for number in range(1, len(layer) + 1):
        text = recognized.get(number, layer[number - 1]).strip()
        body.append(f"--- Страница {number} ---\n{text}" if text else f"--- Страница {number} ---\n[пусто]")

    header = [
        f"Распознанный текст: {os.path.basename(filepath)}",
        f"Страниц: {len(layer)} (распознано со скана: {len(recognized)}, "
        f"взято из текстового слоя: {len(layer) - len(recognized)})",
        f"Распознано: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Распознавание: Tesseract ({TESSERACT_LANG}), {OCR_DPI} dpi",
        "",
        "Текст распознан автоматически со скана и может содержать ошибки в терминах, "
        "числах и обозначениях.",
        "Иллюстрации и схемы в него не попали — их показывай из исходного PDF "
        "через get_page_screenshot.",
        "",
    ]

    return "\n".join(header + body) + "\n"
