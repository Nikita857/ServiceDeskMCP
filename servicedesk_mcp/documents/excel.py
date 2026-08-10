"""Карта и заполнение .xlsx.

Книга открывается с формулами (`data_only=False`): иначе openpyxl отдаёт последние
посчитанные Excel'ем значения и при сохранении формулы из файла исчезают — «Итого» в
заполненном бланке превратилось бы в застывшее число.
"""
import logging
import re
from typing import List, Optional, Tuple

from ..config import MAP_TEXT_LIMIT, MAX_MAP_SHEET_COLUMNS, MAX_MAP_SHEET_ROWS

logger = logging.getLogger("servicedesk-mcp")

CELL_ADDRESS_RE = re.compile(r"^[A-Za-z]{1,3}[1-9]\d*$")

# «12 500,50» и «12500.5» — оба варианта модель присылает регулярно. Строка в ячейке
# ломает формулы («Итого» станет #VALUE!), поэтому числа записываем числами.
_NUMBER_RE = re.compile(r"^-?\d{1,3}(?:[  ]\d{3})*(?:[.,]\d+)?$|^-?\d+(?:[.,]\d+)?$")


def _openpyxl():
    """Импорт внутри функции — как в word.py: пакет обязан импортироваться без openpyxl."""
    try:
        import openpyxl
    except ImportError as e:  # pragma: no cover - зависит от окружения
        raise RuntimeError(
            f"не установлен пакет openpyxl ({e}). Установка: pip install -e \".[documents]\""
        ) from e
    return openpyxl


def _load(path: str):
    return _openpyxl().load_workbook(path, data_only=False)


def _shorten(value) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= MAP_TEXT_LIMIT else text[:MAP_TEXT_LIMIT] + "…"


def build_map(path: str) -> str:
    """Карта книги: непустые ячейки с адресами. Пустые не перечисляем — их слишком много,
    а адрес пустой ячейки модель составит сама по соседям."""
    workbook = _load(path)
    lines: List[str] = []

    for sheet in workbook.worksheets:
        lines.append("")
        lines.append(f"ЛИСТ «{sheet.title}»: {sheet.max_row} строк x {sheet.max_column} колонок")

        shown = 0
        for row in sheet.iter_rows(min_row=1,
                                   max_row=min(sheet.max_row, MAX_MAP_SHEET_ROWS),
                                   max_col=min(sheet.max_column, MAX_MAP_SHEET_COLUMNS)):
            cells = [f"{cell.coordinate}={_shorten(cell.value)}" for cell in row if cell.value is not None]
            if cells:
                shown += 1
                lines.append("  " + " | ".join(cells))

        if not shown:
            lines.append("  (лист пуст)")
        if sheet.max_row > MAX_MAP_SHEET_ROWS:
            lines.append(f"  … показаны первые {MAX_MAP_SHEET_ROWS} строк из {sheet.max_row}.")

        if sheet.merged_cells.ranges:
            merged = ", ".join(str(item) for item in list(sheet.merged_cells.ranges)[:10])
            lines.append(f"  объединённые ячейки: {merged}"
                         + (" …" if len(sheet.merged_cells.ranges) > 10 else ""))

    lines.append("")
    lines.append(
        "Адреса: «Лист!A1» (если лист один — можно просто «A1»). Значения, начинающиеся "
        "с «=», записываются как формулы. Ячейки, где уже стоит формула, не переписывай — "
        "она посчитает сама."
    )
    return "\n".join(lines).strip()


def _coerce(value: str):
    """Число — числом, формулу — формулой, остальное — текстом."""
    text = str(value).strip()
    if not text:
        return None
    if text.startswith("="):
        return text
    # Ведущий ноль значим: табельный номер, код 1С или номер договора «007» превратился бы
    # в 7 и молча испортил документ. Дробные «0,5» под это правило не попадают.
    if text.startswith("0") and len(text) > 1 and text[1] not in ".,":
        return text
    if _NUMBER_RE.match(text):
        normalized = text.replace(" ", "").replace(" ", "").replace(",", ".")
        try:
            number = float(normalized)
        except ValueError:
            return text
        return int(number) if number.is_integer() and "." not in normalized else number
    return text


def _resolve_sheet(workbook, name: Optional[str]):
    if name is None:
        return workbook.worksheets[0] if len(workbook.worksheets) == 1 else None
    for sheet in workbook.worksheets:
        if sheet.title.strip().lower() == name.strip().strip("'\"").lower():
            return sheet
    return None


def _anchor_of_merged(sheet, coordinate: str) -> str:
    """Верхняя левая ячейка объединённого диапазона.

    Писать в остальные ячейки диапазона нельзя — openpyxl отдаёт для них MergedCell только
    на чтение. Для модели это неразличимо, поэтому молча перенаправляем в якорь.
    """
    for merged in sheet.merged_cells.ranges:
        if coordinate in merged:
            return merged.start_cell.coordinate
    return coordinate


def apply_edits(path: str, output: str, edits: List[dict],
                extra_rows: Optional[dict] = None) -> Tuple[List[str], List[str]]:
    """Применяет правки и сохраняет книгу. Возвращает (неизвестные адреса, предупреждения)."""
    workbook = _load(path)
    warnings: List[str] = []

    # Диаграммы и часть графики openpyxl при пересохранении теряет. Молчать об этом нельзя:
    # пользователь получит файл, в котором пропал график, и решит, что документ испорчен.
    lost = sum(len(getattr(sheet, "_charts", [])) + len(getattr(sheet, "_images", []))
               for sheet in workbook.worksheets)
    if lost:
        warnings.append("в книге есть диаграммы или картинки — при заполнении они не сохранятся; "
                        "предупреди об этом пользователя")

    unknown: List[str] = []
    for edit in edits:
        target = str(edit.get("target", "")).strip()
        value = str(edit.get("value", ""))

        sheet_name, _, coordinate = target.rpartition("!")
        sheet = _resolve_sheet(workbook, sheet_name if sheet_name else None)
        if sheet is None or not CELL_ADDRESS_RE.match(coordinate):
            unknown.append(target)
            continue

        coordinate = _anchor_of_merged(sheet, coordinate.upper())
        try:
            sheet[coordinate] = _coerce(value)
        except (ValueError, AttributeError):
            unknown.append(target)

    if extra_rows:
        warnings.append("добавление строк поддерживается только в Word; в Excel заполняй "
                        "свободные строки листа по их адресам")

    workbook.save(output)
    return unknown, warnings
