"""Карта и заполнение .docx.

Ключевой приём — запись через первый run абзаца. Word хранит абзац не одной строкой, а
набором runs (кусков с одинаковым оформлением), и присвоение `paragraph.text = ...`
сносит их все вместе со шрифтом, кеглем и жирностью. Поэтому текст кладём в первый run,
а остальные удаляем: оформление первого куска — это и есть оформление поля бланка.
"""
import copy
import logging
import re
from typing import List, Optional, Tuple

from ..config import (
    MAP_TEXT_LIMIT,
    MAX_EXTRA_ROWS,
    MAX_MAP_PARAGRAPHS,
    MAX_MAP_TABLE_ROWS,
)

logger = logging.getLogger("servicedesk-mcp")

CELL_TARGET_RE = re.compile(r"^t(\d+):r(\d+):c(\d+)$")
PARAGRAPH_TARGET_RE = re.compile(r"^p(\d+)$")

# Место под заполнение в бланке: подчёркивания, ряд точек или пустая ячейка.
_BLANK_RE = re.compile(r"[_\.]{3,}")


def _document(path: str):
    """Импорт внутри функции — намеренно: пакет должен импортироваться и там, где
    python-docx не установлен (тесты остальных тулов, сервер без документов)."""
    try:
        from docx import Document
    except ImportError as e:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            f"не установлен пакет python-docx ({e}). Установка: pip install -e \".[documents]\""
        ) from e
    return Document(path)


def _shorten(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= MAP_TEXT_LIMIT else text[:MAP_TEXT_LIMIT] + "…"


def _looks_empty(text: str) -> bool:
    return not text.strip() or bool(_BLANK_RE.search(text))


def build_map(path: str) -> str:
    """Карта документа для модели: адрес → что сейчас в этом месте написано."""
    doc = _document(path)
    lines: List[str] = []

    paragraphs = [(index, _shorten(p.text)) for index, p in enumerate(doc.paragraphs) if p.text.strip()]
    if paragraphs:
        lines.append("АБЗАЦЫ (адрес — текущий текст):")
        for index, text in paragraphs[:MAX_MAP_PARAGRAPHS]:
            mark = " [место под заполнение]" if _looks_empty(text) else ""
            lines.append(f"  p{index}: {text}{mark}")
        if len(paragraphs) > MAX_MAP_PARAGRAPHS:
            lines.append(f"  … ещё {len(paragraphs) - MAX_MAP_PARAGRAPHS} абзацев не показано.")

    for t_index, table in enumerate(doc.tables):
        rows = table.rows
        columns = len(rows[0].cells) if rows else 0
        lines.append("")
        lines.append(f"ТАБЛИЦА t{t_index}: {len(rows)} строк x {columns} колонок")
        for r_index, row in enumerate(rows[:MAX_MAP_TABLE_ROWS]):
            cells = []
            for c_index, cell in enumerate(row.cells):
                text = _shorten(cell.text)
                cells.append(f"c{c_index}={text if text else '[пусто]'}")
            lines.append(f"  t{t_index}:r{r_index} → " + " | ".join(cells))
        if len(rows) > MAX_MAP_TABLE_ROWS:
            lines.append(f"  … ещё {len(rows) - MAX_MAP_TABLE_ROWS} строк с такими же адресами "
                         f"(t{t_index}:r{MAX_MAP_TABLE_ROWS}:c0 и далее).")

    if not lines:
        return "Документ пуст: ни текста, ни таблиц. Попроси пользователя приложить сам бланк."

    lines.append("")
    lines.append(
        "Адреса: p{номер абзаца}, t{номер таблицы}:r{строка}:c{колонка} — нумерация с нуля. "
        "В правке передаётся ПОЛНЫЙ новый текст места: не «ООО Ромашка», а "
        "«Заказчик: ООО Ромашка», иначе из бланка пропадёт подпись поля."
    )
    return "\n".join(lines)


def _set_paragraph_text(paragraph, value: str) -> None:
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(value)
        return
    runs[0].text = value
    for extra in runs[1:]:
        extra._element.getparent().remove(extra._element)


def _set_cell_text(cell, value: str) -> None:
    _set_paragraph_text(cell.paragraphs[0], value)
    for extra in cell.paragraphs[1:]:
        extra._element.getparent().remove(extra._element)


def _append_rows(table, count: int) -> None:
    """Копия последней строки со всем оформлением — для таблиц с переменным числом позиций.

    add_row() у python-docx делает пустую строку по «умолчанию таблицы», из-за чего в
    бланке с рамками и заливкой новые позиции выглядят иначе, чем заготовленные.

    Текст из копии убираем: последняя строка бланка — это часто «Итого» или строка подписи,
    и без очистки три добавленные позиции превратились бы в три «Итого».
    """
    for _ in range(count):
        source = table.rows[-1]._tr
        source.addnext(copy.deepcopy(source))
        for cell in table.rows[-1].cells:
            _set_cell_text(cell, "")


def apply_edits(path: str, output: str, edits: List[dict],
                extra_rows: Optional[dict] = None) -> Tuple[List[str], List[str]]:
    """Применяет правки и сохраняет результат.

    Возвращает (адреса, которых в документе нет; предупреждения). Неизвестные адреса не
    прерывают работу: модель должна увидеть весь список сразу и исправиться одним вызовом,
    а не выяснять их по одному.
    """
    doc = _document(path)
    warnings: List[str] = []

    # Строки добавляем до правок: адресов новых строк до этого ещё не существует.
    for raw_index, count in (extra_rows or {}).items():
        t_index = int(str(raw_index).lstrip("t"))
        count = min(int(count), MAX_EXTRA_ROWS)
        if not 0 <= t_index < len(doc.tables) or count <= 0:
            warnings.append(f"не удалось добавить строки в таблицу t{raw_index}: такой таблицы нет")
            continue
        if not doc.tables[t_index].rows:
            warnings.append(f"таблица t{t_index} пуста — копировать нечего, строки не добавлены")
            continue
        _append_rows(doc.tables[t_index], count)

    unknown: List[str] = []
    for edit in edits:
        target = str(edit.get("target", "")).strip()
        value = str(edit.get("value", ""))

        match = PARAGRAPH_TARGET_RE.match(target)
        if match:
            index = int(match.group(1))
            if index >= len(doc.paragraphs):
                unknown.append(target)
                continue
            _set_paragraph_text(doc.paragraphs[index], value)
            continue

        match = CELL_TARGET_RE.match(target)
        if not match:
            unknown.append(target)
            continue

        t_index, r_index, c_index = (int(group) for group in match.groups())
        try:
            _set_cell_text(doc.tables[t_index].rows[r_index].cells[c_index], value)
        except IndexError:
            unknown.append(target)

    doc.save(output)
    return unknown, warnings
