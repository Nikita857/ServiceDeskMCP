"""Паритет нового движка (officecli) со старым (word.py/excel.py): те же кейсы, что в
test_documents.py, прогнанные через servicedesk_mcp.documents.officecli, — до удаления
python-docx/openpyxl мы должны убедиться, что поведение не изменилось по всем инвариантам
(оформление, формулы, ведущие нули, объединённые ячейки, клонирование строк).

Пропускается, если не установлен officecli-sdk или бинарник officecli недоступен (см.
OFFICECLI_BIN в конфиге) — как остальные необязательные зависимости сервера.
"""
import json

import pytest

pytest.importorskip("officecli", reason="officecli-sdk не установлен")

from servicedesk_mcp.documents import officecli as engine

try:
    engine.ensure_available()
except RuntimeError as e:
    pytest.skip(f"бинарник officecli недоступен: {e}", allow_module_level=True)

docx_module = pytest.importorskip("docx", reason="python-docx не установлен")
openpyxl_module = pytest.importorskip("openpyxl", reason="openpyxl не установлен")


@pytest.fixture
def order_form(tmp_path):
    """Тот же бланк, что в test_documents.py::order_form."""
    document = docx_module.Document()
    title = document.add_paragraph("ЗАКАЗ-НАРЯД № ______ от ____________")
    title.runs[0].bold = True

    document.add_paragraph("Заказчик: _______________________________")
    document.add_paragraph("Гос. номер: ________")

    table = document.add_table(rows=3, cols=3)
    for index, header in enumerate(("№", "Работа", "Стоимость")):
        table.rows[0].cells[index].text = header

    path = tmp_path / "заказ-наряд.docx"
    document.save(path)
    return str(path)


@pytest.fixture
def price_sheet(tmp_path):
    """Тот же бланк, что в test_documents.py::price_sheet."""
    workbook = openpyxl_module.Workbook()
    sheet = workbook.active
    sheet.title = "Смета"
    sheet["A1"] = "Наименование"
    sheet["B1"] = "Сумма"
    sheet["B4"] = "=SUM(B2:B3)"
    sheet.merge_cells("A6:B6")
    sheet["A6"] = "Итого по смете"

    path = tmp_path / "смета.xlsx"
    workbook.save(path)
    return str(path)


# ---------------------------------------------------------------------------- Word
def test_word_map_shows_addresses_and_blanks(order_form):
    card = engine.build_map(order_form)

    assert "p0: ЗАКАЗ-НАРЯД" in card
    assert "[место под заполнение]" in card
    assert "ТАБЛИЦА t0: 3 строк x 3 колонок" in card
    assert "t0:r1 → c0=[пусто]" in card


def test_word_fill_writes_values_and_keeps_formatting(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(order_form, output, [
        {"target": "p0", "value": "ЗАКАЗ-НАРЯД № 1274 от 05.08.2026"},
        {"target": "p1", "value": "Заказчик: ООО «Ромашка»"},
        {"target": "t0:r1:c1", "value": "Замена масла"},
    ])

    assert unknown == []
    assert warnings == []

    result = docx_module.Document(output)
    assert result.paragraphs[0].text == "ЗАКАЗ-НАРЯД № 1274 от 05.08.2026"
    assert result.paragraphs[1].text == "Заказчик: ООО «Ромашка»"
    assert result.tables[0].rows[1].cells[1].text == "Замена масла"
    # Ради этого и пишем в первый run, а не заменяем текст абзаца целиком.
    assert result.paragraphs[0].runs[0].bold is True


def test_word_fill_collects_unknown_targets_instead_of_failing(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, _ = engine.apply_edits(order_form, output, [
        {"target": "p1", "value": "Заказчик: ООО «Ромашка»"},
        {"target": "p99", "value": "нет такого абзаца"},
        {"target": "t0:r9:c0", "value": "нет такой строки"},
        {"target": "мусор", "value": "кривой адрес"},
    ])

    assert set(unknown) == {"p99", "t0:r9:c0", "мусор"}
    assert docx_module.Document(output).paragraphs[1].text == "Заказчик: ООО «Ромашка»"


def test_word_extra_rows_clone_last_row(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, _ = engine.apply_edits(
        order_form, output,
        [{"target": "t0:r4:c1", "value": "Четвёртая позиция"}],
        extra_rows={"t0": 2},
    )

    assert unknown == []
    result = docx_module.Document(output)
    assert len(result.tables[0].rows) == 5
    assert result.tables[0].rows[4].cells[1].text == "Четвёртая позиция"


def test_word_extra_rows_do_not_copy_text_of_last_row(tmp_path):
    document = docx_module.Document()
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "Работа"
    table.rows[1].cells[0].text = "ИТОГО"
    table.rows[1].cells[1].text = "0,00"
    source = str(tmp_path / "смета.docx")
    document.save(source)

    output = str(tmp_path / "результат.docx")
    engine.apply_edits(source, output, [], extra_rows={"t0": 2})

    result = docx_module.Document(output)
    assert len(result.tables[0].rows) == 4
    assert [cell.text for cell in result.tables[0].rows[2].cells] == ["", ""]
    assert [cell.text for cell in result.tables[0].rows[3].cells] == ["", ""]


# ---------------------------------------------------------------------------- Excel
def test_excel_map_lists_cells_and_merges(price_sheet):
    card = engine.build_map(price_sheet)

    assert "ЛИСТ «Смета»" in card
    assert "A1=Наименование" in card
    assert "B4==SUM(B2:B3)" in card
    assert "объединённые ячейки: A6:B6" in card


def test_excel_fill_writes_numbers_as_numbers_and_keeps_formula(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = engine.apply_edits(price_sheet, output, [
        {"target": "Смета!A2", "value": "Замена масла"},
        {"target": "Смета!B2", "value": "2 400,50"},
        {"target": "Смета!B3", "value": "650"},
    ])

    assert unknown == []
    sheet = openpyxl_module.load_workbook(output).active
    assert sheet["A2"].value == "Замена масла"
    assert sheet["B2"].value == 2400.5
    assert sheet["B3"].value == 650
    assert sheet["B4"].value == "=SUM(B2:B3)"


def test_excel_fill_keeps_leading_zeros_as_text(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    engine.apply_edits(price_sheet, output, [
        {"target": "A2", "value": "007"},
        {"target": "A3", "value": "0,5"},
    ])

    sheet = openpyxl_module.load_workbook(output).active
    assert sheet["A2"].value == "007"
    assert sheet["A3"].value == 0.5


def test_excel_fill_accepts_bare_address_for_single_sheet(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = engine.apply_edits(price_sheet, output, [{"target": "A2", "value": "Работа"}])

    assert unknown == []
    assert openpyxl_module.load_workbook(output).active["A2"].value == "Работа"


def test_excel_fill_redirects_merged_cell_to_anchor(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = engine.apply_edits(price_sheet, output, [{"target": "Смета!B6", "value": "Всего"}])

    assert unknown == []
    assert openpyxl_module.load_workbook(output).active["A6"].value == "Всего"


def test_excel_fill_reports_unknown_sheet(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = engine.apply_edits(price_sheet, output, [{"target": "Лист42!A1", "value": "х"}])

    assert unknown == ["Лист42!A1"]


def test_excel_fill_keeps_chart(tmp_path):
    """officecli, в отличие от openpyxl, диаграмму при пересохранении не теряет — движок
    поэтому не выдаёт предупреждение об этом (см. _apply_edits_xlsx)."""
    from openpyxl.chart import BarChart, Reference

    workbook = openpyxl_module.Workbook()
    sheet = workbook.active
    for row, value in enumerate([10, 20, 30], start=1):
        sheet.cell(row=row, column=1, value=value)
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=1, min_row=1, max_row=3))
    sheet.add_chart(chart, "D2")
    source = str(tmp_path / "с диаграммой.xlsx")
    workbook.save(source)

    output = str(tmp_path / "результат.xlsx")
    unknown, warnings = engine.apply_edits(source, output, [{"target": "A1", "value": "99"}])

    assert unknown == []
    assert warnings == []
    result = openpyxl_module.load_workbook(output).active
    assert len(result._charts) == 1


# --------------------------------------------------------------- регрессия: адресация docx
def test_word_empty_paragraph_between_text_is_addressable(tmp_path):
    """Подпись поля и место под неё нередко лежат в РАЗНЫХ абзацах: label в одном, пустая
    строка для заполнения — в следующем. Если пустые абзацы выкинуть из карты, нумерация
    станет дырявой (p0, p2) и модель не увидит адрес того самого места, которое нужно
    заполнить."""
    document = docx_module.Document()
    document.add_paragraph("Заказчик:")
    document.add_paragraph("")
    document.add_paragraph("Подпись:")
    source = str(tmp_path / "бланк.docx")
    document.save(source)

    card = engine.build_map(source)
    assert "p1: [пусто]" in card

    output = str(tmp_path / "результат.docx")
    unknown, _ = engine.apply_edits(source, output, [{"target": "p1", "value": "ООО «Ромашка»"}])

    assert unknown == []
    assert docx_module.Document(output).paragraphs[1].text == "ООО «Ромашка»"


def test_word_paragraph_address_after_table_matches_map(tmp_path):
    """Абзац ПОСЛЕ таблицы: в officecli /body/p[N] нумерует абзацы отдельно от таблиц
    (per-type), а не по позиции среди всех детей body. build_map и apply_edits обязаны
    считать одинаково, иначе правка попадёт не в тот абзац или сообщит «адрес не найден»."""
    document = docx_module.Document()
    document.add_paragraph("Заказчик: ___")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Работа"
    document.add_paragraph("Подпись: ___")
    source = str(tmp_path / "бланк.docx")
    document.save(source)

    card = engine.build_map(source)
    assert "p0: Заказчик" in card
    assert "p1: Подпись" in card

    output = str(tmp_path / "результат.docx")
    unknown, _ = engine.apply_edits(source, output, [
        {"target": "p0", "value": "Заказчик: ООО «Ромашка»"},
        {"target": "p1", "value": "Подпись: Иванов И.И."},
    ])

    assert unknown == []
    result = docx_module.Document(output)
    body_paragraphs = [p.text for p in result.paragraphs]
    assert "Заказчик: ООО «Ромашка»" in body_paragraphs
    assert "Подпись: Иванов И.И." in body_paragraphs


# --------------------------------------------------------------- регрессия: адресация pptx
def test_pptx_shape_address_after_picture_matches_map(tmp_path):
    """Текстовый объект НЕ первый на слайде (перед ним картинка): officecli адресует
    /slide[N]/shape[M] per-type — картинки в этот счётчик не входят (проверено на реальном
    бинарнике), поэтому карта тоже обязана нумеровать sh{N} только среди текстовых объектов,
    пропуская картинку, а не по общей позиции среди всех детей слайда."""
    sdk = engine._sdk()
    path = str(tmp_path / "слайд.pptx")
    with sdk.create(path, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        engine._cmd(doc, command="add", parent="/", type="slide")
        # Картинка — первый объект на слайде, текстовый бокс — второй среди всех детей,
        # но единственный (и потому нулевой) среди текстовых.
        image_path = str(tmp_path / "pic.png")
        from PIL import Image
        Image.new("RGB", (4, 4)).save(image_path)
        engine._cmd(doc, command="add", parent="/slide[1]", type="picture",
                    props={"src": image_path, "x": "1cm", "y": "1cm"})
        engine._cmd(doc, command="add", parent="/slide[1]", type="shape",
                    props={"text": "Заказчик: ___", "x": "1cm", "y": "5cm"})
        engine._cmd(doc, command="save")

    card = engine.build_map(path)
    assert "2 объектов, из них 1 текстовых" in card
    assert "s0:sh0: Заказчик" in card
    assert "[пусто]" not in card  # картинка не занимает адрес и не показывается как пустой шейп

    output = str(tmp_path / "результат.pptx")
    unknown, _ = engine.apply_edits(path, output, [
        {"target": "s0:sh0", "value": "Заказчик: ООО «Ромашка»"},
    ])

    assert unknown == []
    assert "s0:sh0: Заказчик: ООО «Ромашка»" in engine.build_map(output)


def test_pptx_fill_keeps_formatting_of_multi_run_shape(tmp_path):
    """Как test_word_fill_writes_values_and_keeps_formatting, только для PowerPoint: текст
    пишется в первый run шейпа (r[1]), лишние runs удаляются — форматирование первого рана
    должно пережить заполнение."""
    sdk = engine._sdk()
    path = str(tmp_path / "слайд.pptx")
    with sdk.create(path, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        engine._cmd(doc, command="add", parent="/", type="slide")
        # add --type shape уже создаёт один пустой paragraph[1] — второй добавлять не надо,
        # иначе на слайде окажется два абзаца и text шейпа склеится через "\n".
        engine._cmd(doc, command="add", parent="/slide[1]", type="shape")
        engine._cmd(doc, command="add", parent="/slide[1]/shape[1]/paragraph[1]", type="run",
                    props={"text": "OLD1", "bold": "true"})
        engine._cmd(doc, command="add", parent="/slide[1]/shape[1]/paragraph[1]", type="run",
                    props={"text": "OLD2"})
        engine._cmd(doc, command="save")

    output = str(tmp_path / "результат.pptx")
    unknown, _ = engine.apply_edits(path, output, [{"target": "s0:sh0", "value": "Заказчик: ООО «Ромашка»"}])

    assert unknown == []
    with sdk.open(output, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        node = engine._cmd(doc, command="get", path="/slide[1]/shape[1]", depth=2)
        shape = node["results"][0]
        assert shape["text"] == "Заказчик: ООО «Ромашка»"
        runs = [c for c in shape["children"][0]["children"] if c["type"] == "run"]
        assert len(runs) == 1
        assert runs[0]["format"].get("bold") is True


# ---------------------------------------------------------------------------- форматирование
def test_word_paragraph_format_applies_bold_and_color(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(order_form, output, [
        {"target": "p1", "value": "Заказчик: ООО «Ромашка»", "format": {"bold": True, "color": "FF0000"}},
    ])

    assert unknown == []
    assert warnings == []
    result = docx_module.Document(output)
    run = result.paragraphs[1].runs[0]
    assert run.text == "Заказчик: ООО «Ромашка»"
    assert run.bold is True
    assert run.font.color.rgb is not None


def test_word_run_highlight_only_accepts_named_colors(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(order_form, output, [
        {"target": "p1", "value": "Заказчик", "format": {"fill": "FF0000"}},   # HEX, не именованный
    ])

    assert unknown == []
    assert warnings and "именованные цвета" in warnings[0]

    output2 = str(tmp_path / "результат2.docx")
    unknown2, warnings2 = engine.apply_edits(order_form, output2, [
        {"target": "p1", "value": "Заказчик", "format": {"fill": "yellow"}},
    ])
    assert unknown2 == []
    assert warnings2 == []


def test_excel_cell_format_applies_bold_and_fill(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, warnings = engine.apply_edits(price_sheet, output, [
        {"target": "A2", "value": "Замена масла", "format": {"bold": True, "fill": "FFFF00"}},
    ])

    assert unknown == []
    assert warnings == []
    sheet = openpyxl_module.load_workbook(output).active
    assert sheet["A2"].value == "Замена масла"
    assert sheet["A2"].font.bold is True
    assert sheet["A2"].fill.fgColor.rgb in ("00FFFF00", "FFFFFF00")


def test_pptx_shape_format_warns_about_unsupported_fill(tmp_path):
    sdk = engine._sdk()
    path = str(tmp_path / "слайд.pptx")
    with sdk.create(path, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        engine._cmd(doc, command="add", parent="/", type="slide")
        engine._cmd(doc, command="add", parent="/slide[1]", type="shape")
        engine._cmd(doc, command="save")

    output = str(tmp_path / "результат.pptx")
    unknown, warnings = engine.apply_edits(path, output, [
        {"target": "s0:sh0", "value": "Заказчик", "format": {"bold": True, "fill": "yellow"}},
    ])

    assert unknown == []
    assert warnings and "не поддерживается" in warnings[0]
    with sdk.open(output, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        shape = engine._cmd(doc, command="get", path="/slide[1]/shape[1]", depth=2)["results"][0]
        run = [c for c in shape["children"][0]["children"] if c["type"] == "run"][0]
        assert run["format"].get("bold") is True


# ---------------------------------------------------------------------------- новые элементы
def test_word_extra_paragraphs_are_addressable_in_same_call(order_form, tmp_path):
    # order_form — 3 абзаца (p0, p1, p2) перед таблицей: новый первый добавленный — p3.
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(
        order_form, output, [{"target": "p3", "value": "Примечание: годен"}],
        extra_paragraphs=2,
    )

    assert unknown == []
    result = docx_module.Document(output)
    assert result.paragraphs[3].text == "Примечание: годен"
    assert len(result.paragraphs) == 5


def test_excel_extra_paragraphs_only_warns(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, warnings = engine.apply_edits(price_sheet, output, [], extra_paragraphs=2)

    assert unknown == []
    assert warnings and "только в Word" in warnings[0]


def test_word_extra_paragraphs_do_not_double_count_bounds(order_form, tmp_path):
    # order_form — 3 абзаца (p0..p2) + extra_paragraphs=2 даёт ровно p0..p4 (5 штук).
    # Регрессия: paragraph_count раньше прибавлял extra_paragraphs ПОВЕРХ уже прочитанного
    # после цикла добавления body_children — граница уезжала на 2 дальше настоящей, и p5/p6
    # проходили проверку, упираясь в несуществующий /body/p[N] у officecli.
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(
        order_form, output,
        [{"target": "p4", "value": "последний реальный"}, {"target": "p5", "value": "за границей"}],
        extra_paragraphs=2,
    )

    assert unknown == ["p5"]
    result = docx_module.Document(output)
    assert len(result.paragraphs) == 5
    assert result.paragraphs[4].text == "последний реальный"


def test_pptx_extra_slides_get_one_placeholder_shape(tmp_path):
    sdk = engine._sdk()
    path = str(tmp_path / "презентация.pptx")
    with sdk.create(path, binary=engine.OFFICECLI_BIN, auto_install=False) as doc:
        engine._cmd(doc, command="add", parent="/", type="slide")
        engine._cmd(doc, command="add", parent="/slide[1]", type="shape", props={"text": "Титул"})
        engine._cmd(doc, command="save")

    output = str(tmp_path / "результат.pptx")
    unknown, warnings = engine.apply_edits(path, output, [
        {"target": "s1:sh0", "value": "Новый слайд: содержание"},
    ], extra_slides=1)

    assert unknown == []
    card = engine.build_map(output)
    assert "s1:sh0: Новый слайд: содержание" in card
    assert "s0:sh0: Титул" in card   # исходный слайд не задет


def test_docx_extra_slides_only_warns(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = engine.apply_edits(order_form, output, [], extra_slides=1)

    assert unknown == []
    assert warnings and "только в PowerPoint" in warnings[0]
