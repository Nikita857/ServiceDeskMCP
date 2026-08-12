"""Карта и заполнение .docx/.xlsx/.pptx через движок OfficeCLI
(github.com/iOfficeAI/OfficeCLI) — самодостаточный бинарник без Office, здесь дёргаемый
через его resident-протокол (пакет officecli-sdk, см. pip install officecli-sdk).

Публичный контракт — build_map/apply_edits — тот же, что был у word.py/excel.py, чтобы
tools.py не пришлось переписывать: разница спрятана здесь. Адреса для модели (p{N},
t{N}:r{R}:c{C}, «Лист!A1», s{N}:sh{M}) — наши собственные, транслируются в родную
path-адресацию OfficeCLI (/body/p[N], /Sheet1/A1, /slide[N]/shape[M]) внутри модуля.

Ключевой приём для Word/PowerPoint — как раньше в word.py: текст кладётся в первый run
абзаца/шейпа (`/…/p[1]/r[1]`), лишние runs и лишние абзацы удаляются. Проверено вживую на
бинарнике: `set …/r[1] --prop text=…` меняет только текст, форматирование рана (bold и
т.п.) остаётся. Абзацный/ячеечный/шейповый шорткат `--prop text=` — НЕ то же самое: по
документации officecli он «создаёт новый абзац с одним raн-ом», то есть теряет
форматирование существующего первого рана, поэтому им здесь не пользуемся.

Клонирование последней строки таблицы (extra_rows) — через `dump` жившей строки и
replay нужных пунктов `batch`'ем на новую (у officecli нет отдельной команды
«duplicate row»); текстовые props при этом отбрасываются, как и раньше — «Итого» не
должно размножиться.

Форматирование (bold/italic/underline/color/fill) — имена свойств у officecli почти
совпадают между docx run и pptx run (проверено вживую), но не везде: заливка текста
(«highlight») у Word — это именованные цвета («yellow», не HEX), а у PowerPoint текстового
хайлайта нет вовсе. Поэтому в `edits_json` — свои нейтральные имена, транслируются в
имена свойств конкретного формата внутри модуля; то, что формат не поддерживает, уходит в
warnings, а не молча пропадает и не считается «адрес не найден» (`unknown`).
"""
import logging
import os
import re
import shutil
import subprocess
from typing import List, Optional, Tuple

from ..config import (
    MAP_TEXT_LIMIT,
    MAX_EXTRA_PARAGRAPHS,
    MAX_EXTRA_ROWS,
    MAX_EXTRA_SLIDES,
    MAX_MAP_PARAGRAPHS,
    MAX_MAP_SHAPES_PER_SLIDE,
    MAX_MAP_SHEET_COLUMNS,
    MAX_MAP_SHEET_ROWS,
    MAX_MAP_SLIDES,
    MAX_MAP_TABLE_ROWS,
    OFFICECLI_BIN,
)

logger = logging.getLogger("servicedesk-mcp")

CELL_TARGET_RE = re.compile(r"^t(\d+):r(\d+):c(\d+)$")
PARAGRAPH_TARGET_RE = re.compile(r"^p(\d+)$")
SHAPE_TARGET_RE = re.compile(r"^s(\d+):sh(\d+)$")
CELL_ADDRESS_RE = re.compile(r"^[A-Za-z]{1,3}[1-9]\d*$")

# Место под заполнение в бланке: подчёркивания, ряд точек или пустая ячейка.
_BLANK_RE = re.compile(r"[_\.]{3,}")

# «12 500,50» и «12500.5» — оба варианта модель присылает регулярно.
_NUMBER_RE = re.compile(r"^-?\d{1,3}(?:[  ]\d{3})*(?:[.,]\d+)?$|^-?\d+(?:[.,]\d+)?$")


def _sdk():
    """Импорт внутри функции — намеренно: пакет должен импортироваться и там, где
    officecli-sdk не установлен (тесты остальных тулов, сервер без документов)."""
    try:
        import officecli
    except ImportError as e:
        raise RuntimeError(
            f"не установлен пакет officecli-sdk ({e}). Установка: pip install -e \".[documents]\""
        ) from e
    return officecli


def ensure_available() -> None:
    """Проверяет, что бинарник officecli реально запускается — до начала работы,
    иначе о его отсутствии модель узнала бы только на середине заполнения. Тот же приём,
    что ocr/engine.py::ensure_available для tesseract."""
    _sdk()
    binary = OFFICECLI_BIN
    resolved = binary if os.sep in binary else shutil.which(binary)
    if not resolved:
        raise RuntimeError(
            f"бинарник officecli не найден на PATH ({binary!r}). Установите его на "
            f"сервере: https://github.com/iOfficeAI/OfficeCLI"
        )
    try:
        result = subprocess.run([resolved, "--version"], capture_output=True, timeout=10)
    except OSError as e:
        raise RuntimeError(f"не удалось запустить officecli ({e})") from e
    if result.returncode != 0:
        raise RuntimeError("officecli установлен, но не запускается (--version завершился с ошибкой)")


def _open(path: str):
    """Открывает документ через SDK. auto_install=False: провижининг бинарника в рантайме
    контейнеру не нужен и не должен происходить — он ставится на этапе сборки образа
    (см. Dockerfile), см. ensure_available выше для явной проверки заранее."""
    sdk = _sdk()
    try:
        return sdk.open(path, binary=OFFICECLI_BIN, auto_install=False)
    except sdk.OfficeCliError as e:
        raise RuntimeError(f"officecli недоступен: {e}") from e


def _cmd(doc, **item) -> dict:
    """Отправляет одну команду, возвращает envelope['data']. Бросает RuntimeError на
    success=false — бизнес-ошибки officecli (кривой путь и т.п.) сюда попадать не должны:
    все пути в этом модуле мы строим сами по данным самого документа."""
    resp = doc.send(item)
    if not isinstance(resp, dict) or not resp.get("success", True):
        message = (resp or {}).get("error") if isinstance(resp, dict) else resp
        raise RuntimeError(f"officecli: {message}")
    return resp.get("data") if isinstance(resp, dict) else resp


def _shorten(value) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= MAP_TEXT_LIMIT else text[:MAP_TEXT_LIMIT] + "…"


def _looks_empty(text: str) -> bool:
    return not text.strip() or bool(_BLANK_RE.search(text))


# ------------------------------------------------------------------------- run-уровень
# Свои нейтральные имена в edits_json → имена свойств run у officecli. bold/italic/
# underline/color совпадают дословно у docx и pptx (проверено вживую): один словарь на
# оба формата. Заливка текста («highlight» у Word) — отдельный случай, см. ниже.
_RUN_FORMAT_KEYS = ("bold", "italic", "underline", "color")

# officecli принимает только эти именованные цвета для highlight — HEX не поддерживает.
_HIGHLIGHT_COLORS = {
    "yellow", "green", "cyan", "magenta", "blue", "red",
    "darkblue", "darkcyan", "darkgreen", "darkmagenta", "darkred", "darkyellow",
    "darkgray", "lightgray", "black", "white",
}


def _run_format_props(fmt: dict, supports_fill: bool, label: str, warnings: List[str]) -> dict:
    """Транслирует наш словарь format в --prop для set на run. Свойство, которое формат
    не поддерживает, уходит в warnings — не в unknown (это не «адрес не найден») и не
    молча теряется."""
    props: dict = {}
    for key in _RUN_FORMAT_KEYS:
        if key in fmt:
            value = fmt[key]
            props[key] = "true" if value is True else "false" if value is False else str(value)
    if "fill" in fmt:
        if not supports_fill:
            warnings.append(f"заливка текста не поддерживается для {label} — проигнорирована")
        else:
            named = str(fmt["fill"]).strip().lower()
            if named not in _HIGHLIGHT_COLORS:
                warnings.append(
                    f"заливка «{fmt['fill']}» для {label} не применена: доступны только "
                    f"именованные цвета ({', '.join(sorted(_HIGHLIGHT_COLORS))}), не HEX"
                )
            else:
                props["highlight"] = named
    return props


def _set_first_run_text(doc, node_path: str, value: str, format: Optional[dict] = None,
                        supports_fill: bool = True, label: str = "",
                        warnings: Optional[List[str]] = None) -> None:
    """Пишет текст (и, если задан, формат) в первый run узла (абзац Word или текстовый
    бокс PowerPoint), лишние runs удаляет. Аналог word.py::_set_paragraph_text, только
    через officecli: `set …/r[1] --prop text=…` меняет текст, не трогая остальное
    оформление рана — проверено на реальном бинарнике (в отличие от абзацного/шейпового
    шортката `--prop text=`, который создаёт новый ран с нуля и это оформление теряет)."""
    props = {"text": value}
    if format:
        props.update(_run_format_props(format, supports_fill, label, warnings if warnings is not None else []))

    node = _cmd(doc, command="get", path=node_path, depth=1)
    runs = [c for c in (node["results"][0].get("children") or []) if c.get("type") == "run"]
    if not runs:
        _cmd(doc, command="add", parent=node_path, type="run", props=props)
        return
    _cmd(doc, command="set", path=f"{node_path}/r[1]", props=props)
    for _ in range(len(runs) - 1):
        # Каждое удаление сдвигает нумерацию: r[2] после первого remove — это бывший r[3].
        _cmd(doc, command="remove", path=f"{node_path}/r[2]")


# ------------------------------------------------------------------------------- Word
def _docx_body_children(doc) -> List[dict]:
    body = _cmd(doc, command="get", path="/body", depth=1)
    return body["results"][0].get("children") or []


def _build_map_docx(doc) -> str:
    children = _docx_body_children(doc)
    lines: List[str] = []

    # officecli нумерует /body/p[N] по порядку СРЕДИ АБЗАЦЕВ (per-type), не по позиции
    # среди всех детей body — так же, как enumerate(doc.paragraphs) в старом word.py.
    # Нельзя перепутать с позицией в children: между абзацами бывают таблицы.
    #
    # Пустые абзацы показываем как [пусто] (как пустые ячейки таблицы ниже), а не
    # пропускаем: если убрать их из вывода, нумерация станет дырявой (p0, p2, …) и модель
    # не увидит адрес абзаца, который как раз и нужно заполнить — типичная бланочная
    # верстка держит подпись поля и место под неё в РАЗНЫХ абзацах.
    paragraphs = [c for c in children if c.get("type") == "paragraph"]
    if paragraphs:
        lines.append("АБЗАЦЫ (адрес — текущий текст):")
        for index, c in enumerate(paragraphs[:MAX_MAP_PARAGRAPHS]):
            text = _shorten(c.get("text"))
            if not text:
                lines.append(f"  p{index}: [пусто]")
                continue
            mark = " [место под заполнение]" if _looks_empty(text) else ""
            lines.append(f"  p{index}: {text}{mark}")
        if len(paragraphs) > MAX_MAP_PARAGRAPHS:
            lines.append(f"  … ещё {len(paragraphs) - MAX_MAP_PARAGRAPHS} абзацев не показано.")

    tables = [c for c in children if c.get("type") == "table"]
    for t_index, _ in enumerate(tables):
        table = _cmd(doc, command="get", path=f"/body/tbl[{t_index + 1}]", depth=3)["results"][0]
        rows = table.get("children") or []
        columns = len((rows[0].get("children") or [])) if rows else 0
        lines.append("")
        lines.append(f"ТАБЛИЦА t{t_index}: {len(rows)} строк x {columns} колонок")
        for r_index, row in enumerate(rows[:MAX_MAP_TABLE_ROWS]):
            cells = []
            for c_index, cell in enumerate(row.get("children") or []):
                text = _shorten(cell.get("text"))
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


def _clone_last_row(doc, table_index: int) -> None:
    """Копия последней строки таблицы со всем оформлением (рамки/заливка), текст в копии
    стёрт. У officecli нет команды «duplicate row» — используем его штатный round-trip
    dump→batch: dump строки даёт список команд, которые её воссоздают; реплеим их на
    свежедобавленную пустую строку, выкинув props.text."""
    table_path = f"/body/tbl[{table_index + 1}]"
    table = _cmd(doc, command="get", path=table_path, depth=1)["results"][0]
    row_count = len(table.get("children") or [])
    if row_count == 0:
        raise ValueError("таблица пуста")

    dump = _cmd(doc, command="dump", path=table_path)
    # dump сериализует относительно свежедобавленного элемента: путь строки — не
    # /body/tbl[N]/tr[R], а /body/tbl[last()]/tr[R] (R — фактический номер последней
    # строки на момент dump).
    source_prefix = f"/body/tbl[last()]/tr[{row_count}]"
    new_prefix = f"{table_path}/tr[{row_count + 1}]"

    clone_items = []
    for item in dump if isinstance(dump, list) else []:
        path = item.get("path") or ""
        if path != source_prefix and not path.startswith(source_prefix + "/"):
            continue
        props = dict(item.get("props") or {})
        props.pop("text", None)
        if not props:
            continue
        clone_items.append({
            "command": item.get("command", "set"),
            "path": new_prefix + path[len(source_prefix):],
            "props": props,
        })

    _cmd(doc, command="add", parent=table_path, type="row")
    if clone_items:
        doc.batch(clone_items)


def _apply_edits_docx(doc, edits: List[dict], extra_rows: Optional[dict],
                      extra_paragraphs: int = 0, extra_slides: int = 0) -> Tuple[List[str], List[str]]:
    warnings: List[str] = []
    if extra_slides:
        warnings.append("добавление слайдов поддерживается только в PowerPoint")

    # Строки и абзацы добавляем до правок: адресов новых мест до этого ещё не существует.
    for raw_index, count in (extra_rows or {}).items():
        t_index = int(str(raw_index).lstrip("t"))
        count = min(int(count), MAX_EXTRA_ROWS)
        tables = [c for c in _docx_body_children(doc) if c.get("type") == "table"]
        if not 0 <= t_index < len(tables) or count <= 0:
            warnings.append(f"не удалось добавить строки в таблицу t{raw_index}: такой таблицы нет")
            continue
        try:
            for _ in range(count):
                _clone_last_row(doc, t_index)
        except ValueError:
            warnings.append(f"таблица t{t_index} пуста — копировать нечего, строки не добавлены")

    for _ in range(min(int(extra_paragraphs or 0), MAX_EXTRA_PARAGRAPHS)):
        _cmd(doc, command="add", parent="/body", type="paragraph")

    body_children = _docx_body_children(doc)
    # /body/p[N] и /body/tbl[N] у officecli — per-type порядковые номера (см. build_map),
    # не позиция среди всех детей body: считаем количество каждого типа для проверки границ,
    # а адрес строим прямо по номеру из target (+1 — officecli считает с единицы).
    # body_children уже прочитан ПОСЛЕ цикла добавления абзацев выше — новые абзацы в нём
    # учтены, отдельно прибавлять extra_paragraphs здесь не нужно (иначе паразитный сдвиг
    # границы и обращение к несуществующему p[N] без защиты try/except ниже).
    paragraph_count = sum(1 for c in body_children if c.get("type") == "paragraph")
    table_count = sum(1 for c in body_children if c.get("type") == "table")

    unknown: List[str] = []
    for edit in edits:
        target = str(edit.get("target", "")).strip()
        value = str(edit.get("value", ""))
        fmt = edit.get("format") or {}

        match = PARAGRAPH_TARGET_RE.match(target)
        if match:
            index = int(match.group(1))
            if index >= paragraph_count:
                unknown.append(target)
                continue
            try:
                _set_first_run_text(doc, f"/body/p[{index + 1}]", value, format=fmt,
                                    supports_fill=True, label=target, warnings=warnings)
            except RuntimeError:
                unknown.append(target)
            continue

        match = CELL_TARGET_RE.match(target)
        if not match:
            unknown.append(target)
            continue

        t_index, r_index, c_index = (int(group) for group in match.groups())
        if t_index >= table_count:
            unknown.append(target)
            continue
        try:
            cell_path = f"/body/tbl[{t_index + 1}]/tr[{r_index + 1}]/tc[{c_index + 1}]"
            _set_first_run_text(doc, f"{cell_path}/p[1]", value, format=fmt,
                                supports_fill=True, label=target, warnings=warnings)
        except RuntimeError:
            unknown.append(target)

    return unknown, warnings


# ------------------------------------------------------------------------------ Excel
def _sheet_title(sheet: dict) -> str:
    """Имя листа officecli отдаёт в path (`/Имя листа`) и в preview, не в format."""
    return sheet.get("preview") or sheet.get("path", "").lstrip("/")


def _col_index(letters: str) -> int:
    """A→1, B→2, … Z→26, AA→27 — для оценки ширины листа по адресам ячеек."""
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n


def _cell_row_col(address: str) -> Tuple[int, int]:
    match = re.match(r"([A-Za-z]+)(\d+)", address)
    return int(match.group(2)), _col_index(match.group(1))


def _build_map_xlsx(doc) -> str:
    workbook = _cmd(doc, command="get", path="/", depth=3)
    lines: List[str] = []

    for sheet in workbook["results"][0].get("children") or []:
        if sheet.get("type") != "sheet":
            continue
        title = _sheet_title(sheet)
        # officecli отдаёт только непустые строки (без пустых row-узлов между ними) —
        # тот же приём, что и раньше: пустые ячейки не перечисляем, их адрес модель
        # достроит по соседям, а «N строк x M колонок» считаем по факту заполнения.
        rows = [r for r in (sheet.get("children") or []) if r.get("type") == "row"]
        max_row = max_col = 0
        for row in rows:
            for cell in row.get("children") or []:
                r, c = _cell_row_col(cell.get("path", "").rsplit("/", 1)[-1])
                max_row, max_col = max(max_row, r), max(max_col, c)

        lines.append("")
        lines.append(f"ЛИСТ «{title}»: {max_row} строк x {max_col} колонок")

        shown_rows = 0
        merges = []
        for row in rows:
            if shown_rows >= MAX_MAP_SHEET_ROWS:
                break
            cells_out = []
            for cell in (row.get("children") or [])[:MAX_MAP_SHEET_COLUMNS]:
                address = cell.get("path", "").rsplit("/", 1)[-1]
                fmt = cell.get("format") or {}
                value = cell.get("text")
                if fmt.get("formula"):
                    value = "=" + fmt["formula"]
                if value in (None, ""):
                    continue
                cells_out.append(f"{address}={_shorten(value)}")
                if fmt.get("merge") and fmt.get("mergeAnchor"):
                    merges.append(fmt["merge"])
            if cells_out:
                shown_rows += 1
                lines.append("  " + " | ".join(cells_out))
        if not shown_rows:
            lines.append("  (лист пуст)")
        if len(rows) > MAX_MAP_SHEET_ROWS:
            lines.append(f"  … показаны первые {MAX_MAP_SHEET_ROWS} заполненных строк из {len(rows)}.")
        if merges:
            shown_merges = ", ".join(merges[:10])
            lines.append(f"  объединённые ячейки: {shown_merges}" + (" …" if len(merges) > 10 else ""))

    lines.append("")
    lines.append(
        "Адреса: «Лист!A1» (если лист один — можно просто «A1»). Значения, начинающиеся "
        "с «=», записываются как формулы. Ячейки, где уже стоит формула, не переписывай — "
        "она посчитает сама."
    )
    return "\n".join(lines).strip()


def _resolve_sheet_name(doc, name: Optional[str]) -> Optional[str]:
    workbook = _cmd(doc, command="get", path="/", depth=1)
    sheets = [c for c in (workbook["results"][0].get("children") or []) if c.get("type") == "sheet"]
    names = [_sheet_title(s) for s in sheets]
    if name is None:
        return names[0] if len(names) == 1 else None
    stripped = name.strip().strip("'\"").lower()
    for candidate in names:
        if (candidate or "").strip().lower() == stripped:
            return candidate
    return None


def _coerce_props(value: str) -> dict:
    """Число — числом, формулу — формулой, остальное — текстом. Аналог excel.py::_coerce,
    только вместо возврата python-значения строит набор --prop под officecli: officecli
    сам умеет распознавать числовые строки (см. `officecli help xlsx cell`), но ведущий
    ноль («007») он бы тоже съел — поэтому решение оставляем на своей стороне, как раньше."""
    text = value.strip()
    if not text:
        return {"value": ""}
    if text.startswith("="):
        return {"formula": text[1:]}
    # Ведущий ноль значим: табельный номер, код 1С или номер договора «007» превратился бы
    # в 7 и молча испортил документ. Дробные «0,5» под это правило не попадают.
    if text.startswith("0") and len(text) > 1 and text[1] not in ".,":
        return {"value": text, "type": "string"}
    if _NUMBER_RE.match(text):
        normalized = text.replace(" ", "").replace(" ", "").replace(",", ".")
        return {"value": normalized, "type": "number"}
    return {"value": text, "type": "string"}


def _anchor_of_merged(doc, sheet_name: str, coordinate: str) -> str:
    """Верхняя левая ячейка объединённого диапазона. officecli, в отличие от openpyxl,
    НЕ отказывает писать в не-якорную ячейку слияния — молча кладёт значение в скрытую
    часть диапазона (проверено на реальном бинарнике), поэтому редирект на якорь делаем
    сами, как раньше в excel.py."""
    cell = _cmd(doc, command="get", path=f"/{sheet_name}/{coordinate}")
    fmt = cell["results"][0].get("format") or {}
    merge = fmt.get("merge")
    if merge and not fmt.get("mergeAnchor"):
        return merge.split(":")[0]
    return coordinate


# Ячейка xlsx — не run, а самостоятельный элемент со своими прямыми prop-именами (не
# «первый ран», как в Word/PowerPoint): font.bold/font.italic/font.color/fill применяются
# сразу на весь текст ячейки. Бинарный (bare) "color" на ячейке officecli отклоняет —
# двусмысленно с фоном ("fill"), поэтому только font.color.
def _cell_format_props(fmt: dict) -> dict:
    props: dict = {}
    if "bold" in fmt:
        props["font.bold"] = "true" if fmt["bold"] else "false"
    if "italic" in fmt:
        props["font.italic"] = "true" if fmt["italic"] else "false"
    if "underline" in fmt:
        props["underline"] = "single" if fmt["underline"] else "none"
    if "color" in fmt:
        props["font.color"] = str(fmt["color"])
    if "fill" in fmt:
        props["fill"] = str(fmt["fill"])
    return props


def _apply_edits_xlsx(doc, edits: List[dict], extra_rows: Optional[dict],
                      extra_paragraphs: int = 0, extra_slides: int = 0) -> Tuple[List[str], List[str]]:
    """В отличие от openpyxl, officecli диаграммы при пересохранении НЕ теряет — проверено
    эмпирически (BarChart переживает apply_edits) и подтверждается тем, что officecli
    читает/пишет chart и picture как полноценные элементы схемы (`officecli help xlsx
    chart`/`picture`), а не просто копирует байты. Поэтому предупреждение из excel.py про
    потерю графики здесь не нужно."""
    warnings: List[str] = []

    unknown: List[str] = []
    for edit in edits:
        target = str(edit.get("target", "")).strip()
        value = str(edit.get("value", ""))

        sheet_raw, _, coordinate = target.rpartition("!")
        sheet_name = _resolve_sheet_name(doc, sheet_raw if sheet_raw else None)
        if sheet_name is None or not CELL_ADDRESS_RE.match(coordinate):
            unknown.append(target)
            continue

        coordinate = coordinate.upper()
        try:
            coordinate = _anchor_of_merged(doc, sheet_name, coordinate)
            props = _coerce_props(value)
            props.update(_cell_format_props(edit.get("format") or {}))
            _cmd(doc, command="set", path=f"/{sheet_name}/{coordinate}", props=props)
        except RuntimeError:
            unknown.append(target)

    if extra_rows:
        warnings.append("добавление строк поддерживается только в Word; в Excel заполняй "
                        "свободные строки листа по их адресам")
    if extra_paragraphs:
        warnings.append("добавление абзацев поддерживается только в Word")
    if extra_slides:
        warnings.append("добавление слайдов поддерживается только в PowerPoint")

    return unknown, warnings


# ---------------------------------------------------------------------------- PowerPoint
def _build_map_pptx(doc) -> str:
    presentation = _cmd(doc, command="get", path="/", depth=3)
    lines: List[str] = []
    slides = presentation["results"][0].get("children") or []

    for s_index, slide in enumerate(slides[:MAX_MAP_SLIDES]):
        # officecli нумерует /slide[N]/shape[M] per-type — только текстовые объекты
        # (shape/textbox), картинки и прочее у него свой счётчик (/slide[N]/picture[M]) и
        # под "shape" не подставляются (проверено на реальном бинарнике: картинка первым
        # объектом на слайде не сдвигает номер идущего за ней shape[1]). У текстового
        # объекта в JSON всегда есть ключ "text" (даже пустой), у картинки его нет вовсе —
        # этим и отличаем адресуемые объекты, как paragraph/table в docx.
        all_children = slide.get("children") or []
        shapes = [c for c in all_children if "text" in c]
        lines.append("")
        lines.append(f"СЛАЙД s{s_index}: {len(all_children)} объектов, из них {len(shapes)} текстовых")
        for sh_index, shape in enumerate(shapes[:MAX_MAP_SHAPES_PER_SLIDE]):
            text = _shorten(shape.get("text"))
            if not text:
                lines.append(f"  s{s_index}:sh{sh_index}: [пусто]")
                continue
            mark = " [место под заполнение]" if _looks_empty(text) else ""
            lines.append(f"  s{s_index}:sh{sh_index}: {text}{mark}")
        if len(shapes) > MAX_MAP_SHAPES_PER_SLIDE:
            lines.append(f"  … ещё {len(shapes) - MAX_MAP_SHAPES_PER_SLIDE} текстовых объектов не показано.")
    if len(slides) > MAX_MAP_SLIDES:
        lines.append(f"\n… ещё {len(slides) - MAX_MAP_SLIDES} слайдов не показано.")

    if not lines:
        return "Презентация пуста. Попроси пользователя приложить сам файл."

    lines.append("")
    lines.append(
        "Адреса: s{номер слайда}:sh{номер текстового объекта на слайде} — нумерация с нуля, "
        "только текстовые объекты (картинки и другая графика не адресуются). В правке "
        "передаётся ПОЛНЫЙ новый текст места."
    )
    return "\n".join(lines)


def _apply_edits_pptx(doc, edits: List[dict], extra_rows: Optional[dict],
                      extra_paragraphs: int = 0, extra_slides: int = 0) -> Tuple[List[str], List[str]]:
    warnings: List[str] = []
    if extra_rows:
        warnings.append("добавление строк не поддерживается в PowerPoint")
    if extra_paragraphs:
        warnings.append("добавление абзацев поддерживается только в Word")

    # Слайды добавляем до правок — как строки таблицы в Word: адресов новых мест до этого
    # ещё не существует. Каждый новый слайд получает один пустой текстовый объект (sh0) —
    # у officecli нет отдельного add --type slide-with-content, а слайд без единого шейпа
    # был бы неадресуемым (в отличие от нового абзаца Word — тот сразу пишущийся элемент).
    presentation = _cmd(doc, command="get", path="/", depth=1)
    slide_count = len(presentation["results"][0].get("children") or [])
    for _ in range(min(int(extra_slides or 0), MAX_EXTRA_SLIDES)):
        slide_count += 1
        _cmd(doc, command="add", parent="/", type="slide")
        _cmd(doc, command="add", parent=f"/slide[{slide_count}]", type="shape")

    presentation = _cmd(doc, command="get", path="/", depth=1)
    slides = presentation["results"][0].get("children") or []

    unknown: List[str] = []
    for edit in edits:
        target = str(edit.get("target", "")).strip()
        value = str(edit.get("value", ""))
        fmt = edit.get("format") or {}

        match = SHAPE_TARGET_RE.match(target)
        if not match:
            unknown.append(target)
            continue
        s_index, sh_index = (int(g) for g in match.groups())
        if s_index >= len(slides):
            unknown.append(target)
            continue
        slide = _cmd(doc, command="get", path=f"/slide[{s_index + 1}]", depth=1)["results"][0]
        # Тот же фильтр по ключу "text", что и в build_map — иначе номер разойдётся, как
        # только на слайде появится картинка или другой нетекстовый объект.
        shapes = [c for c in (slide.get("children") or []) if "text" in c]
        if sh_index >= len(shapes):
            unknown.append(target)
            continue
        shape_path = f"/slide[{s_index + 1}]/shape[{sh_index + 1}]"
        try:
            para_node = _cmd(doc, command="get", path=shape_path, depth=1)
            paragraphs = [c for c in (para_node["results"][0].get("children") or []) if c.get("type") == "paragraph"]
            if not paragraphs:
                _cmd(doc, command="add", parent=shape_path, type="paragraph")
            _set_first_run_text(doc, f"{shape_path}/paragraph[1]", value, format=fmt,
                                supports_fill=False, label=target, warnings=warnings)
        except RuntimeError:
            unknown.append(target)

    return unknown, warnings


# ------------------------------------------------------------------------------ публичное
_BUILDERS = {"docx": _build_map_docx, "xlsx": _build_map_xlsx, "pptx": _build_map_pptx}
_APPLIERS = {"docx": _apply_edits_docx, "xlsx": _apply_edits_xlsx, "pptx": _apply_edits_pptx}


def build_map(path: str) -> str:
    """Карта документа для модели: адрес → что сейчас в этом месте написано."""
    kind = path.rsplit(".", 1)[-1].lower()
    builder = _BUILDERS.get(kind)
    if builder is None:
        raise RuntimeError(f"неизвестный тип документа: {kind}")
    doc = _open(path)
    try:
        return builder(doc)
    finally:
        doc.close()


def apply_edits(path: str, output: str, edits: List[dict], extra_rows: Optional[dict] = None,
                extra_paragraphs: int = 0, extra_slides: int = 0) -> Tuple[List[str], List[str]]:
    """Применяет правки и сохраняет результат в output (path остаётся нетронутым — как у
    word.py/excel.py). Возвращает (адреса, которых в документе нет; предупреждения).

    extra_rows — только Word (строки таблицы), extra_paragraphs — только Word (абзацы),
    extra_slides — только PowerPoint; на «чужом» формате параметр не ошибка, а warning."""
    kind = path.rsplit(".", 1)[-1].lower()
    applier = _APPLIERS.get(kind)
    if applier is None:
        raise RuntimeError(f"неизвестный тип документа: {kind}")

    os.makedirs(os.path.dirname(output), exist_ok=True)
    shutil.copyfile(path, output)
    doc = _open(output)
    try:
        unknown, warnings = applier(doc, edits, extra_rows, extra_paragraphs, extra_slides)
        _cmd(doc, command="save")
    finally:
        doc.close()
    return unknown, warnings
