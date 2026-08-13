"""Шаблоны документов на диске сервера: администратор кладёт их заранее, агент заполняет
без вложения от пользователя.

Резолв имени устроен как resolve_instruction в instructions/files.py — тот же приём с
os.path.basename против выхода за пределы папки.
"""
import logging
import os
from typing import List, Optional, Tuple

from ..config import DOCUMENT_EXTENSIONS, TEMPLATES_DIR

logger = logging.getLogger("servicedesk-mcp")


def list_templates() -> List[str]:
    """Имена файлов-шаблонов, отсортированные по имени. Пустой список — если папки нет
    или в ней ничего подходящего."""
    if not os.path.isdir(TEMPLATES_DIR):
        return []
    with os.scandir(TEMPLATES_DIR) as entries:
        return sorted(
            entry.name for entry in entries
            if entry.is_file() and entry.name.lower().endswith(DOCUMENT_EXTENSIONS)
        )


def resolve_template(filename: str) -> Tuple[Optional[str], Optional[str]]:
    """Имя шаблона → (путь, None) либо (None, текст ошибки для модели)."""
    safe_filename = os.path.basename((filename or "").strip())
    if not safe_filename or safe_filename in (".", ".."):
        return None, f"Не указано имя шаблона: {filename!r}. Список доступных — list_document_templates()."

    filepath = os.path.join(TEMPLATES_DIR, safe_filename)
    if not os.path.isfile(filepath):
        return None, (f"Шаблона «{safe_filename}» нет на сервере. "
                      f"Список доступных — list_document_templates().")

    if not filepath.lower().endswith(DOCUMENT_EXTENSIONS):
        return None, (f"Шаблон «{safe_filename}» не .docx, не .xlsx и не .pptx — "
                      f"заполнение недоступно.")

    return filepath, None


def detect_template_kind(filepath: str) -> str:
    """docx/xlsx/pptx уже проверены в resolve_template — здесь просто читаем расширение."""
    lower = filepath.lower()
    if lower.endswith(".docx"):
        return "docx"
    if lower.endswith(".pptx"):
        return "pptx"
    return "xlsx"
