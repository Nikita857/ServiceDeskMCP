"""MCP-тул распознавания текста на отсканированных инструкциях."""
import logging
import os

from ..instructions.files import resolve_instruction
from ..instructions.text import is_probably_scan, scanned_pages
from . import engine, files, jobs

logger = logging.getLogger("servicedesk-mcp")

OCR_DESCRIPTION = (
    "Распознаёт текст в отсканированной инструкции (PDF, внутри которого вместо текста "
    "картинки страниц) и сохраняет его как обычную инструкцию, после чего по ней работают "
    "search_instructions и read_instruction. Вызывай, когда read_instruction или "
    "search_instructions сообщили, что у файла нет текстового слоя, либо когда текст "
    "инструкции подозрительно пуст. Распознавание идёт долго (минуты), поэтому инструмент "
    "НЕ ждёт его окончания: первый вызов запускает работу, повторный вызов с тем же "
    "filename показывает готовность. Скажи пользователю, что распознавание запущено и "
    "займёт несколько минут, и не вызывай инструмент повторно в том же ответе."
)


def _minutes_hint(pages: int) -> str:
    """Грубая оценка «пара секунд на страницу» — она нужна не для точности, а чтобы
    модель назвала пользователю порядок ожидания вместо неопределённого «подождите»."""
    minutes = max(1, round(pages * 2 / 60))
    return f"примерно {minutes} мин" if minutes > 1 else "около минуты"


def ocr_instruction(filename: str) -> str:
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    document = os.path.basename(filepath)

    # Готовый текст важнее любого статуса: если файл на месте и свежий, работу переделывать
    # незачем, даже если запись о задаче не пережила перезапуск сервера.
    if files.ocr_text_is_fresh(filepath):
        recognized = os.path.basename(files.ocr_text_path(filepath))
        return (f"Текст «{document}» уже распознан: файл «{recognized}». "
                f"Ищи ответ в нём через search_instructions и read_instruction.")

    job = jobs.get_job(document)
    if job is not None and job.status == jobs.RUNNING:
        return (f"Распознавание «{document}» ещё идёт: готово примерно {job.percent}% "
                f"({job.processed_pages} из {job.total_pages} страниц). Скажи пользователю "
                f"подождать и предложи вернуться к вопросу позже.")

    if job is not None and job.status == jobs.FAILED:
        # Ошибку показываем один раз и сбрасываем задачу: повторный вызов начнёт заново.
        jobs.forget(document)
        return (f"Распознать «{document}» не удалось: {job.error}. "
                f"Предложи пользователю обратиться к живому оператору.")

    try:
        if not is_probably_scan(filepath):
            return (f"«{document}» — обычный PDF с текстом, распознавать его не нужно. "
                    f"Читай его напрямую через read_instruction и search_instructions.")
        pages = len(scanned_pages(filepath))
    except Exception as e:
        logger.exception("Не удалось прочитать %s перед распознаванием", filename)
        return f"Не удалось открыть «{document}»: {e}"

    try:
        engine.ensure_available()
    except engine.TesseractUnavailable as e:
        # Это поломка установки, а не сбой на конкретном файле: пользователю обещать
        # повтор бессмысленно, чинить должен администратор.
        logger.error("OCR недоступен: %s", e)
        return (f"Распознавание текста на сервере не настроено: {e} "
                f"Скажи пользователю, что скан прочитать нельзя, и предложи обратиться "
                f"к администратору или к живому оператору.")

    busy = jobs.active_job()
    if busy is not None:
        return (f"Сейчас распознаётся другой документ («{busy.document}», примерно "
                f"{busy.percent}%). Одновременно идёт только одно распознавание — скажи "
                f"пользователю, что документ встанет в очередь, и предложи повторить позже.")

    def work(report_progress):
        text = engine.recognize_document(filepath, on_progress=report_progress)
        return files.write_ocr_text(filepath, text)

    jobs.start(document, work)
    return (f"Распознавание «{document}» запущено: {pages} страниц без текста, это займёт "
            f"{_minutes_hint(pages)}. Сообщи об этом пользователю и предложи вернуться к "
            f"вопросу чуть позже. Повторный вызов этого инструмента с тем же именем "
            f"покажет готовность.")


def register(mcp) -> None:
    """См. комментарий в tickets/tools.py: регистрация вынесена из декораторов."""
    mcp.tool(description=OCR_DESCRIPTION)(ocr_instruction)
