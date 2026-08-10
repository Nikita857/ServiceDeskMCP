"""
Распознавание сканов.

Сам Tesseract не запускается: тесты подменяют движок и проверяют то, что ломается на
самом деле — жизненный цикл фоновой задачи, атомарность записи, сборку итогового текста
из распознанных и обычных страниц и формулировки, по которым модель принимает решения.
"""
import os
import threading
import time

import pytest

from servicedesk_mcp import config
from servicedesk_mcp.instructions import files as instruction_files
from servicedesk_mcp.instructions import text as instruction_text
from servicedesk_mcp.instructions import tools as instruction_tools
from servicedesk_mcp.ocr import engine, files, jobs
from servicedesk_mcp.ocr import tools as ocr_tools

RECOGNIZED = "Распознанный текст: станок.pdf\n\n--- Страница 1 ---\nНажмите кнопку «Пуск».\n"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """Своя папка инструкций, чтобы тесты не трогали боевую."""
    instructions = tmp_path / "instructions"
    instructions.mkdir()

    for module in (config, files, instruction_files, instruction_tools):
        monkeypatch.setattr(module, "BASE_DIR", str(instructions), raising=False)

    # Скан распознаём, движок не трогаем: он живёт отдельной программой на машине.
    monkeypatch.setattr(ocr_tools, "is_probably_scan", lambda path: True)
    monkeypatch.setattr(ocr_tools, "scanned_pages", lambda path: [1, 2, 3])
    monkeypatch.setattr(engine, "ensure_available", lambda: None)

    jobs._reset()
    yield {"instructions": instructions}
    jobs._reset()


def add_pdf(workspace, name="станок.pdf"):
    path = workspace["instructions"] / name
    path.write_bytes(b"%PDF-1.4 not-a-real-pdf")
    return path


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


# --- границы папок ----------------------------------------------------------------------

def test_missing_file_is_reported(workspace):
    assert "File not found" in ocr_tools.ocr_instruction("нет-такого.pdf")


def test_path_traversal_is_rejected(workspace):
    result = ocr_tools.ocr_instruction("../../etc/passwd")
    assert "File not found" in result or "Invalid filename" in result


def test_txt_is_rejected(workspace):
    (workspace["instructions"] / "заметка.txt").write_text("текст", encoding="utf-8")
    assert "only with PDF" in ocr_tools.ocr_instruction("заметка.txt")


# --- запись результата ------------------------------------------------------------------

def test_text_lands_in_instructions_folder(workspace):
    pdf = add_pdf(workspace)
    path = files.write_ocr_text(str(pdf), RECOGNIZED)

    assert os.path.dirname(path) == str(workspace["instructions"])
    assert path.endswith(f"станок{config.OCR_SUFFIX}.txt")
    assert open(path, encoding="utf-8").read() == RECOGNIZED


def test_no_temp_files_left_behind(workspace):
    pdf = add_pdf(workspace)
    files.write_ocr_text(str(pdf), RECOGNIZED)
    assert not [name for name in os.listdir(workspace["instructions"]) if name.endswith(".tmp")]


def test_stale_result_is_not_reused(workspace):
    """Скан перезалили — старый распознанный текст больше не считается готовым."""
    pdf = add_pdf(workspace)
    files.write_ocr_text(str(pdf), RECOGNIZED)
    assert files.ocr_text_is_fresh(str(pdf))

    future = time.time() + 60
    os.utime(pdf, (future, future))
    assert not files.ocr_text_is_fresh(str(pdf))


# --- когда распознавать не нужно ---------------------------------------------------------

def test_ready_text_short_circuits(workspace, monkeypatch):
    pdf = add_pdf(workspace)
    files.write_ocr_text(str(pdf), RECOGNIZED)

    def fail(*args, **kwargs):
        raise AssertionError("распознавание не должно запускаться повторно")

    monkeypatch.setattr(engine, "recognize_document", fail)

    result = ocr_tools.ocr_instruction("станок.pdf")
    assert "уже распознан" in result
    assert f"станок{config.OCR_SUFFIX}.txt" in result


def test_normal_pdf_is_not_recognized(workspace, monkeypatch):
    """Обычный PDF с текстом гнать через OCR незачем — это минуты работы впустую."""
    add_pdf(workspace)
    monkeypatch.setattr(ocr_tools, "is_probably_scan", lambda path: False)
    monkeypatch.setattr(engine, "recognize_document", lambda *a, **k: pytest.fail("не должно вызываться"))

    result = ocr_tools.ocr_instruction("станок.pdf")
    assert "распознавать его не нужно" in result
    assert jobs.get_job("станок.pdf") is None


def test_missing_tesseract_is_reported_as_setup_problem(workspace, monkeypatch):
    add_pdf(workspace)

    def unavailable():
        raise engine.TesseractUnavailable("не найдена программа Tesseract")

    monkeypatch.setattr(engine, "ensure_available", unavailable)

    result = ocr_tools.ocr_instruction("станок.pdf")
    assert "не настроено" in result and "Tesseract" in result
    # Задачу не заводим: чинить нужно установку, повторный вызов ничего не изменит.
    assert jobs.get_job("станок.pdf") is None


# --- жизненный цикл задачи --------------------------------------------------------------

def test_start_then_poll_then_done(workspace, monkeypatch):
    add_pdf(workspace)
    release = threading.Event()

    def slow_recognize(path, on_progress=None):
        on_progress(3, 10)
        release.wait(timeout=5)
        return RECOGNIZED

    monkeypatch.setattr(engine, "recognize_document", slow_recognize)

    started = ocr_tools.ocr_instruction("станок.pdf")
    assert "запущено" in started and "3 страниц" in started

    assert wait_until(lambda: (jobs.get_job("станок.pdf") or None) and jobs.get_job("станок.pdf").percent == 30)
    polled = ocr_tools.ocr_instruction("станок.pdf")
    assert "ещё идёт" in polled and "30%" in polled

    release.set()
    assert wait_until(lambda: jobs.get_job("станок.pdf").status == jobs.DONE)
    assert "уже распознан" in ocr_tools.ocr_instruction("станок.pdf")
    assert (workspace["instructions"] / f"станок{config.OCR_SUFFIX}.txt").exists()


def test_second_document_is_refused_while_busy(workspace, monkeypatch):
    add_pdf(workspace, "станок.pdf")
    add_pdf(workspace, "пресс.pdf")
    release = threading.Event()

    monkeypatch.setattr(engine, "recognize_document",
                        lambda path, on_progress=None: (release.wait(timeout=5), RECOGNIZED)[1])

    ocr_tools.ocr_instruction("станок.pdf")
    assert wait_until(lambda: jobs.active_job() is not None)

    result = ocr_tools.ocr_instruction("пресс.pdf")
    assert "другой документ" in result and "станок.pdf" in result
    release.set()


def test_repeat_call_does_not_start_second_job(workspace, monkeypatch):
    add_pdf(workspace)
    release = threading.Event()
    starts = []

    def slow_recognize(path, on_progress=None):
        starts.append(path)
        release.wait(timeout=5)
        return RECOGNIZED

    monkeypatch.setattr(engine, "recognize_document", slow_recognize)

    ocr_tools.ocr_instruction("станок.pdf")
    assert wait_until(lambda: jobs.active_job() is not None)
    ocr_tools.ocr_instruction("станок.pdf")
    release.set()
    assert wait_until(lambda: jobs.get_job("станок.pdf").status == jobs.DONE)
    assert len(starts) == 1


def test_failure_is_reported_then_retryable(workspace, monkeypatch):
    add_pdf(workspace)

    def boom(path, on_progress=None):
        raise RuntimeError("poppler не найден")

    monkeypatch.setattr(engine, "recognize_document", boom)

    ocr_tools.ocr_instruction("станок.pdf")
    assert wait_until(lambda: jobs.get_job("станок.pdf") and jobs.get_job("станок.pdf").status == jobs.FAILED)

    reported = ocr_tools.ocr_instruction("станок.pdf")
    assert "не удалось" in reported and "poppler не найден" in reported
    # Сообщение об ошибке показывается один раз, дальше можно пробовать снова.
    assert jobs.get_job("станок.pdf") is None


def test_failed_job_leaves_no_text_file(workspace, monkeypatch):
    add_pdf(workspace)
    monkeypatch.setattr(engine, "recognize_document",
                        lambda path, on_progress=None: (_ for _ in ()).throw(RuntimeError("сломалось")))

    ocr_tools.ocr_instruction("станок.pdf")
    assert wait_until(lambda: jobs.get_job("станок.pdf") and jobs.get_job("станок.pdf").status == jobs.FAILED)
    assert os.listdir(workspace["instructions"]) == ["станок.pdf"]


def test_percent_never_reports_hundred_while_running():
    job = jobs.Job(document="x.pdf")
    job.processed_pages, job.total_pages = 10, 10
    assert job.percent == 99
    job.status = jobs.DONE
    assert job.percent == 100


def test_percent_without_known_total():
    assert jobs.Job(document="x.pdf").percent == 0


# --- сборка итогового текста -------------------------------------------------------------

def _fake_document(monkeypatch, layer, recognized):
    monkeypatch.setattr(engine, "pdf_page_texts", lambda path: tuple(layer))
    monkeypatch.setattr(engine, "scanned_pages", lambda path: sorted(recognized))
    monkeypatch.setattr(engine, "recognize_pages",
                        lambda path, pages, on_progress=None: {page: recognized[page] for page in pages})


def test_document_mixes_layer_and_recognized_pages(monkeypatch):
    """Смешанный документ: оглавление свёрстано текстом, схема вклеена сканом."""
    _fake_document(monkeypatch, layer=["Оглавление", ""], recognized={2: "Схема подключения"})

    text = engine.recognize_document("станок.pdf")

    assert "--- Страница 1 ---\nОглавление" in text
    assert "--- Страница 2 ---\nСхема подключения" in text
    assert "распознано со скана: 1" in text
    assert "взято из текстового слоя: 1" in text


def test_document_reports_progress_by_pages(monkeypatch):
    _fake_document(monkeypatch, layer=["", ""], recognized={1: "раз", 2: "два"})
    calls = []
    monkeypatch.setattr(engine, "recognize_pages",
                        lambda path, pages, on_progress=None: (on_progress(len(pages), len(pages)), {1: "раз", 2: "два"})[1])

    engine.recognize_document("станок.pdf", on_progress=lambda done, total: calls.append((done, total)))
    assert calls == [(2, 2)]


def test_too_many_pages_is_refused(monkeypatch):
    _fake_document(monkeypatch, layer=["", "", ""], recognized={1: "a", 2: "b", 3: "c"})
    monkeypatch.setattr(engine, "MAX_OCR_PAGES", 2)

    with pytest.raises(engine.TooManyPages):
        engine.recognize_document("станок.pdf")


# --- обнаружение скана -------------------------------------------------------------------

@pytest.mark.parametrize("page_text, has_layer", [
    ("", False),
    ("   \n  ", False),
    ("12", False),                       # только номер страницы
    ("Приложение А", False),             # колонтитул
    ("Перед началом работы проверьте наличие заземления станка.", True),
])
def test_page_has_text_layer(page_text, has_layer):
    assert instruction_text.page_has_text_layer(page_text) is has_layer


def test_scan_note_is_added_to_search_results(workspace, monkeypatch):
    """Без этой подсказки модель просто ответит «в инструкциях этого нет»."""
    add_pdf(workspace, "станок.pdf")
    (workspace["instructions"] / "памятка.txt").write_text("Про заземление", encoding="utf-8")

    monkeypatch.setattr(instruction_tools, "extract_text_from_file",
                        lambda path: "" if path.endswith(".pdf") else "Про заземление")
    monkeypatch.setattr(instruction_tools, "_needs_ocr", lambda path: path.endswith(".pdf"))

    result = instruction_tools.search_instructions("заземление")
    assert "памятка.txt" in result
    assert "сканы без текстового слоя" in result
    assert 'ocr_instruction("станок.pdf")' in result


def test_read_points_to_already_recognized_text(workspace, monkeypatch):
    """Открыв сам скан после распознавания, модель должна узнать, где лежит текст."""
    pdf = add_pdf(workspace)
    monkeypatch.setattr(instruction_tools, "is_probably_scan", lambda path: True)

    assert instruction_tools._recognized_text_name(str(pdf)) is None

    files.write_ocr_text(str(pdf), RECOGNIZED)
    assert instruction_tools._recognized_text_name(str(pdf)) == f"станок{config.OCR_SUFFIX}.txt"


def test_search_suggests_ocr_even_when_nothing_found(workspace, monkeypatch):
    add_pdf(workspace, "станок.pdf")
    monkeypatch.setattr(instruction_tools, "extract_text_from_file", lambda path: "")
    monkeypatch.setattr(instruction_tools, "_needs_ocr", lambda path: True)

    result = instruction_tools.search_instructions("заземление")
    assert "Nothing found" in result
    assert 'ocr_instruction("станок.pdf")' in result
