"""Путь к результату распознавания и его атомарная запись.

Устроено так же, как у расшифровки видео: результат — обычный .txt в папке инструкций,
поэтому дальше по нему работают search_instructions и read_instruction, и ни модели,
ни пользователю не нужно знать, что текст получен распознаванием.
"""
import logging
import os

from ..config import BASE_DIR, OCR_SUFFIX

logger = logging.getLogger("servicedesk-mcp")


def ocr_text_path(pdf_path: str) -> str:
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    return os.path.join(BASE_DIR, f"{stem}{OCR_SUFFIX}.txt")


def ocr_text_is_fresh(pdf_path: str) -> bool:
    """Распознанный текст есть и сделан после последнего изменения PDF."""
    path = ocr_text_path(pdf_path)
    if not os.path.isfile(path):
        return False
    try:
        return os.stat(path).st_mtime_ns >= os.stat(pdf_path).st_mtime_ns
    except OSError as e:
        logger.debug("Не удалось сравнить время файлов: %s", e)
        return False


def write_ocr_text(pdf_path: str, text: str) -> str:
    """Атомарная запись: недораспознанный файл не должен попасть в поиск, иначе модель
    ответит по половине инструкции и не узнает об этом."""
    os.makedirs(BASE_DIR, exist_ok=True)
    path = ocr_text_path(pdf_path)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    return path
