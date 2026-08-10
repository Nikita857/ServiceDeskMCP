"""Тесты заполнения документов.

Сеть здесь не участвует: скачивание и заливка подменяются, а бланки собираются на лету
в tmp_path. Без установленных python-docx/openpyxl тесты пропускаются — как и остальные
необязательные зависимости сервера.
"""
import json
import shutil

import pytest

from conftest import jwt
from servicedesk_mcp.documents import excel, templates, tools, word
from servicedesk_mcp.documents.files import DocumentError, detect_kind, result_filename

docx_module = pytest.importorskip("docx", reason="python-docx не установлен")
openpyxl_module = pytest.importorskip("openpyxl", reason="openpyxl не установлен")


@pytest.fixture
def order_form(tmp_path):
    """Бланк заказ-наряда: поля с подчёркиваниями и таблица позиций с шапкой."""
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
    """Книга Excel с формулой и объединённой шапкой."""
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
    card = word.build_map(order_form)

    assert "p0: ЗАКАЗ-НАРЯД" in card
    assert "[место под заполнение]" in card
    assert "ТАБЛИЦА t0: 3 строк x 3 колонок" in card
    assert "t0:r1 → c0=[пусто]" in card


def test_word_fill_writes_values_and_keeps_formatting(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = word.apply_edits(order_form, output, [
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
    # Ради этого и пишем в первый run, а не в paragraph.text.
    assert result.paragraphs[0].runs[0].bold is True


def test_word_fill_collects_unknown_targets_instead_of_failing(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, _ = word.apply_edits(order_form, output, [
        {"target": "p1", "value": "Заказчик: ООО «Ромашка»"},
        {"target": "p99", "value": "нет такого абзаца"},
        {"target": "t0:r9:c0", "value": "нет такой строки"},
        {"target": "мусор", "value": "кривой адрес"},
    ])

    assert unknown == ["p99", "t0:r9:c0", "мусор"]
    # Правка с верным адресом всё равно применилась: модель дозаполнит остальное.
    assert docx_module.Document(output).paragraphs[1].text == "Заказчик: ООО «Ромашка»"


def test_word_extra_rows_clone_last_row(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, _ = word.apply_edits(
        order_form, output,
        [{"target": "t0:r4:c1", "value": "Четвёртая позиция"}],
        extra_rows={"t0": 2},
    )

    assert unknown == []
    result = docx_module.Document(output)
    assert len(result.tables[0].rows) == 5
    assert result.tables[0].rows[4].cells[1].text == "Четвёртая позиция"


def test_word_extra_rows_do_not_copy_text_of_last_row(tmp_path):
    """Последняя строка бланка — обычно «Итого» или подпись: копировать её текст нельзя."""
    document = docx_module.Document()
    table = document.add_table(rows=2, cols=2)
    table.rows[0].cells[0].text = "Работа"
    table.rows[1].cells[0].text = "ИТОГО"
    table.rows[1].cells[1].text = "0,00"
    source = str(tmp_path / "смета.docx")
    document.save(source)

    output = str(tmp_path / "результат.docx")
    word.apply_edits(source, output, [], extra_rows={"t0": 2})

    result = docx_module.Document(output)
    assert len(result.tables[0].rows) == 4
    assert [cell.text for cell in result.tables[0].rows[2].cells] == ["", ""]
    assert [cell.text for cell in result.tables[0].rows[3].cells] == ["", ""]


def test_word_extra_rows_for_missing_table_only_warns(order_form, tmp_path):
    output = str(tmp_path / "результат.docx")
    unknown, warnings = word.apply_edits(
        order_form, output,
        [{"target": "p1", "value": "Заказчик: ООО «Ромашка»"}],
        extra_rows={"t5": 2},
    )

    assert unknown == []
    assert warnings and "такой таблицы нет" in warnings[0]


# ---------------------------------------------------------------------------- Excel
def test_excel_map_lists_cells_and_merges(price_sheet):
    card = excel.build_map(price_sheet)

    assert "ЛИСТ «Смета»" in card
    assert "A1=Наименование" in card
    assert "B4==SUM(B2:B3)" in card
    assert "объединённые ячейки: A6:B6" in card


def test_excel_fill_writes_numbers_as_numbers_and_keeps_formula(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = excel.apply_edits(price_sheet, output, [
        {"target": "Смета!A2", "value": "Замена масла"},
        {"target": "Смета!B2", "value": "2 400,50"},
        {"target": "Смета!B3", "value": "650"},
    ])

    assert unknown == []
    sheet = openpyxl_module.load_workbook(output).active
    assert sheet["A2"].value == "Замена масла"
    # Строка «2 400,50» в ячейке превратила бы SUM в #VALUE!.
    assert sheet["B2"].value == 2400.5
    assert sheet["B3"].value == 650
    assert sheet["B4"].value == "=SUM(B2:B3)"


def test_excel_fill_keeps_leading_zeros_as_text(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    excel.apply_edits(price_sheet, output, [
        {"target": "A2", "value": "007"},        # табельный номер, код 1С, номер договора
        {"target": "A3", "value": "0,5"},        # дробное — всё ещё число
    ])

    sheet = openpyxl_module.load_workbook(output).active
    assert sheet["A2"].value == "007"
    assert sheet["A3"].value == 0.5


def test_excel_fill_accepts_bare_address_for_single_sheet(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = excel.apply_edits(price_sheet, output, [{"target": "A2", "value": "Работа"}])

    assert unknown == []
    assert openpyxl_module.load_workbook(output).active["A2"].value == "Работа"


def test_excel_fill_redirects_merged_cell_to_anchor(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    # B6 — часть объединённого A6:B6, писать в неё напрямую нельзя.
    unknown, _ = excel.apply_edits(price_sheet, output, [{"target": "Смета!B6", "value": "Всего"}])

    assert unknown == []
    assert openpyxl_module.load_workbook(output).active["A6"].value == "Всего"


def test_excel_fill_reports_unknown_sheet(price_sheet, tmp_path):
    output = str(tmp_path / "результат.xlsx")
    unknown, _ = excel.apply_edits(price_sheet, output, [{"target": "Лист42!A1", "value": "х"}])

    assert unknown == ["Лист42!A1"]


# ---------------------------------------------------------------------------- разбор аргументов
def test_parse_edits_accepts_object_form():
    edits, error = tools._parse_edits('{"p1": "Заказчик: ООО Ромашка"}')

    assert error is None
    assert edits == [{"target": "p1", "value": "Заказчик: ООО Ромашка"}]


def test_parse_edits_rejects_broken_json():
    edits, error = tools._parse_edits("[{target: p1}]")

    assert edits == []
    assert "не JSON" in error


def test_parse_edits_rejects_item_without_target():
    _, error = tools._parse_edits(json.dumps([{"value": "текст"}]))

    assert "target" in error


def test_parse_extra_rows_ignores_garbage():
    assert tools._parse_extra_rows("не json") == {}
    assert tools._parse_extra_rows('{"t0": "три"}') == {}
    assert tools._parse_extra_rows('{"t0": 3}') == {"t0": 3}


# ---------------------------------------------------------------------------- файлы
def test_detect_kind_distinguishes_word_and_excel(order_form, price_sheet):
    assert detect_kind(order_form) == "docx"
    assert detect_kind(price_sheet) == "xlsx"


def test_detect_kind_rejects_old_binary_format(tmp_path):
    legacy = tmp_path / "бланк.doc"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64)

    with pytest.raises(DocumentError, match="старый .doc"):
        detect_kind(str(legacy))


def test_result_filename_keeps_source_extension():
    assert result_filename("заказ-наряд.docx", None) == "заказ-наряд (заполнено).docx"
    # Модель любит дописать своё расширение — берём расширение исходника.
    assert result_filename("заказ-наряд.docx", "Заказ-наряд 1274.pdf") == "Заказ-наряд 1274.docx"


# ---------------------------------------------------------------------------- тулы целиком
@pytest.fixture
def fake_storage(monkeypatch, order_form):
    """Скачивание отдаёт локальный бланк, заливка запоминает путь и возвращает ссылку."""
    uploaded = {}

    def download(token, file_id):
        return order_form, "заказ-наряд.docx", "docx"

    def upload(token, path, filename, kind, source_file_id):
        uploaded.update(path=path, filename=filename, kind=kind, source_file_id=source_file_id)
        return "https://sd.example/api/v1/agent/files/77/download?sig=abc"

    monkeypatch.setattr(tools, "download_attachment", download)
    monkeypatch.setattr(tools, "upload_result", upload)
    return uploaded


def test_inspect_document_returns_card(fake_storage):
    answer = tools.inspect_document(jwt(), 42)

    assert "заказ-наряд.docx" in answer
    assert "ТАБЛИЦА t0" in answer
    assert "fill_document" in answer


def test_fill_document_returns_marker_with_link(fake_storage):
    answer = tools.fill_document(
        jwt(), 42,
        json.dumps([{"target": "p1", "value": "Заказчик: ООО «Ромашка»"}], ensure_ascii=False),
    )

    assert "[[SD_FILE|https://sd.example/api/v1/agent/files/77/download?sig=abc|" in answer
    assert "заказ-наряд (заполнено).docx" in answer
    assert fake_storage["kind"] == "docx"
    # Диалог для результата бэкенд берёт у исходного бланка — номер обязан доехать.
    assert fake_storage["source_file_id"] == 42


def test_fill_document_warns_about_unknown_targets(fake_storage):
    answer = tools.fill_document(
        jwt(), 42,
        json.dumps([{"target": "p1", "value": "Заказчик"}, {"target": "p99", "value": "х"}],
                   ensure_ascii=False),
    )

    assert "SD_FILE" in answer
    assert "p99" in answer
    # Заполнение всегда идёт от чистого бланка: «дозаполнение» одними исправлениями
    # стёрло бы всё, что модель отправила в прошлый раз.
    assert "ПОЛНЫМ набором правок" in answer


def test_fill_document_refuses_when_every_target_is_wrong(fake_storage):
    answer = tools.fill_document(
        jwt(), 42, json.dumps([{"target": "p99", "value": "х"}], ensure_ascii=False)
    )

    assert "inspect_document" in answer
    assert "SD_FILE" not in answer
    assert not fake_storage


def test_fill_document_rejects_bad_token():
    answer = tools.fill_document("very_strong_token", 42, '[{"target": "p1", "value": "х"}]')

    assert "токен" in answer.lower()


# ---------------------------------------------------------------------------- шаблоны с диска
@pytest.fixture
def templates_dir(monkeypatch, tmp_path, order_form):
    """Подменяет TEMPLATES_DIR на временную папку с копией бланка order_form внутри."""
    directory = tmp_path / "templates"
    directory.mkdir()
    shutil.copyfile(order_form, directory / "заказ-наряд.docx")
    monkeypatch.setattr(templates, "TEMPLATES_DIR", str(directory))
    return str(directory)


@pytest.fixture
def fake_conversation_storage(monkeypatch):
    """Как fake_storage, но заливка происходит по conversation_id, а не source_file_id."""
    uploaded = {}

    def upload(token, path, filename, kind, conversation_id):
        uploaded.update(path=path, filename=filename, kind=kind, conversation_id=conversation_id)
        return "https://sd.example/api/v1/agent/files/78/download?sig=def"

    monkeypatch.setattr(tools, "upload_result_for_conversation", upload)
    return uploaded


def test_list_templates_reports_missing_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(templates, "TEMPLATES_DIR", str(tmp_path / "does-not-exist"))
    assert templates.list_templates() == []


def test_list_document_templates_lists_files(templates_dir):
    answer = tools.list_document_templates()

    assert "заказ-наряд.docx" in answer
    assert "inspect_template" in answer


def test_resolve_template_rejects_path_traversal(templates_dir):
    filepath, error = templates.resolve_template("../secrets.docx")

    assert filepath is None
    assert "нет на сервере" in error


def test_inspect_template_returns_card(templates_dir):
    answer = tools.inspect_template("заказ-наряд.docx")

    assert "ТАБЛИЦА t0" in answer
    assert "fill_template" in answer


def test_fill_template_returns_marker_with_link(templates_dir, fake_conversation_storage):
    answer = tools.fill_template(
        jwt(), 55, "заказ-наряд.docx",
        json.dumps([{"target": "p1", "value": "Заказчик: ООО «Ромашка»"}], ensure_ascii=False),
    )

    assert "[[SD_FILE|https://sd.example/api/v1/agent/files/78/download?sig=def|" in answer
    assert "заказ-наряд (заполнено).docx" in answer
    assert fake_conversation_storage["kind"] == "docx"
    assert fake_conversation_storage["conversation_id"] == 55


def test_fill_template_reports_unknown_template():
    answer = tools.fill_template(jwt(), 55, "нет-такого.docx", '[{"target": "p1", "value": "х"}]')

    assert "нет на сервере" in answer


def test_fill_template_rejects_bad_token(templates_dir):
    answer = tools.fill_template("very_strong_token", 55, "заказ-наряд.docx",
                                 '[{"target": "p1", "value": "х"}]')

    assert "токен" in answer.lower()
