"""Тесты тулов заполнения документов и утилит вокруг движка (см. documents/officecli.py
и его прямые тесты паритета в test_documents_officecli.py).

Сеть здесь не участвует: скачивание и заливка подменяются, а бланки собираются на лету
в tmp_path через python-docx — он нужен только тестам как генератор фикстур, движок
сервера на него больше не завязан. Без установленного python-docx тесты пропускаются.
"""
import json
import shutil

import pytest

from conftest import turn_token
from servicedesk_mcp.documents import templates, tools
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


# ---------------------------------------------------------------------------- разбор аргументов
def test_parse_edits_accepts_object_form():
    edits, error = tools._parse_edits('{"p1": "Заказчик: ООО Ромашка"}')

    assert error is None
    assert edits == [{"target": "p1", "value": "Заказчик: ООО Ромашка", "format": {}}]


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


def test_parse_edits_picks_up_format_block():
    edits, error = tools._parse_edits(json.dumps([
        {"target": "p1", "value": "Заказчик", "format": {"bold": True, "color": "FF0000"}},
    ]))

    assert error is None
    assert edits[0]["format"] == {"bold": True, "color": "FF0000"}


def test_parse_format_drops_unknown_keys_and_bad_types():
    assert tools._parse_format({"bold": True, "mystery": "x"}) == {"bold": True}
    assert tools._parse_format({"bold": "yes"}) == {}          # не true/false строкой
    assert tools._parse_format({"bold": "true"}) == {"bold": True}
    assert tools._parse_format({"fill": ""}) == {}
    assert tools._parse_format("не словарь") == {}


def test_parse_extra_count_ignores_garbage():
    assert tools._parse_extra_count("") == 0
    assert tools._parse_extra_count(None) == 0
    assert tools._parse_extra_count("не число") == 0
    assert tools._parse_extra_count("-5") == 0
    assert tools._parse_extra_count("3") == 3


# ---------------------------------------------------------------------------- файлы
def test_detect_kind_distinguishes_word_and_excel(order_form, tmp_path):
    workbook = openpyxl_module.Workbook()
    xlsx_path = tmp_path / "смета.xlsx"
    workbook.save(xlsx_path)

    assert detect_kind(order_form) == "docx"
    assert detect_kind(str(xlsx_path)) == "xlsx"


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
    answer = tools.inspect_document(turn_token(), 42)

    assert "заказ-наряд.docx" in answer
    assert "ТАБЛИЦА t0" in answer
    assert "fill_document" in answer


def test_fill_document_returns_marker_with_link(fake_storage):
    answer = tools.fill_document(
        turn_token(), 42,
        json.dumps([{"target": "p1", "value": "Заказчик: ООО «Ромашка»"}], ensure_ascii=False),
    )

    assert "[[SD_FILE|https://sd.example/api/v1/agent/files/77/download?sig=abc|" in answer
    assert "заказ-наряд (заполнено).docx" in answer
    assert fake_storage["kind"] == "docx"
    # Диалог для результата бэкенд берёт у исходного бланка — номер обязан доехать.
    assert fake_storage["source_file_id"] == 42


def test_fill_document_warns_about_unknown_targets(fake_storage):
    answer = tools.fill_document(
        turn_token(), 42,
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
        turn_token(), 42, json.dumps([{"target": "p99", "value": "х"}], ensure_ascii=False)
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
        turn_token(), 55, "заказ-наряд.docx",
        json.dumps([{"target": "p1", "value": "Заказчик: ООО «Ромашка»"}], ensure_ascii=False),
    )

    assert "[[SD_FILE|https://sd.example/api/v1/agent/files/78/download?sig=def|" in answer
    assert "заказ-наряд (заполнено).docx" in answer
    assert fake_conversation_storage["kind"] == "docx"
    assert fake_conversation_storage["conversation_id"] == 55


def test_fill_template_reports_unknown_template():
    answer = tools.fill_template(turn_token(), 55, "нет-такого.docx", '[{"target": "p1", "value": "х"}]')

    assert "нет на сервере" in answer


def test_fill_template_rejects_bad_token(templates_dir):
    answer = tools.fill_template("very_strong_token", 55, "заказ-наряд.docx",
                                 '[{"target": "p1", "value": "х"}]')

    assert "токен" in answer.lower()
