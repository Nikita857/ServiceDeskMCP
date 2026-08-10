"""MCP-тулы расшифровки видео."""
import logging
import os

from . import files, jobs
from .transcribe import _hhmmss, transcribe

logger = logging.getLogger("servicedesk-mcp")

LIST_VIDEOS_DESCRIPTION = (
    "Список видеозаписей, доступных для расшифровки. Вызывай, когда пользователь просит "
    "найти ответ в видео, а точное имя файла неизвестно."
)

TRANSCRIBE_DESCRIPTION = (
    "Расшифровывает речь из видеозаписи в текст и сохраняет его как обычную инструкцию, "
    "после чего по ней работают search_instructions и read_instruction. "
    "Расшифровка идёт долго (минуты), поэтому инструмент НЕ ждёт её окончания: первый "
    "вызов запускает работу, повторный вызов с тем же filename показывает готовность. "
    "Скажи пользователю, что расшифровка запущена и займёт несколько минут, и не вызывай "
    "инструмент повторно в том же ответе. Если расшифровка уже готова, инструмент сразу "
    "вернёт имя файла — тогда ищи ответ в нём обычным поиском."
)


def list_videos() -> str:
    names = files.list_videos()
    if not names:
        return "Видеозаписей нет."
    return "Доступные видеозаписи:\n" + "\n".join(f"- {name}" for name in names)


def _available_videos_hint() -> str:
    names = files.list_videos()
    if not names:
        return ""
    return "\nДоступные записи:\n" + "\n".join(f"- {name}" for name in names)


def transcribe_video(filename: str) -> str:
    video_path, error = files.resolve_video(filename)
    if error:
        return error + _available_videos_hint()

    video_name = os.path.basename(video_path)

    # Готовая расшифровка важнее любого статуса: если файл на месте и свежий, работу
    # переделывать незачем, даже если запись о задаче не пережила перезапуск сервера.
    if files.transcript_is_fresh(video_path):
        transcript = os.path.basename(files.transcript_path(video_path))
        return (f"Расшифровка «{video_name}» уже готова: файл «{transcript}». "
                f"Ищи ответ в нём через search_instructions и read_instruction.")

    job = jobs.get_job(video_name)
    if job is not None and job.status == jobs.RUNNING:
        return (f"Расшифровка «{video_name}» ещё идёт: готово примерно {job.percent}%, "
                f"прошло {_hhmmss(job.elapsed_seconds)}. Скажи пользователю подождать и "
                f"предложи вернуться к вопросу позже.")

    if job is not None and job.status == jobs.FAILED:
        # Ошибку показываем один раз и сбрасываем задачу: повторный вызов начнёт заново.
        jobs.forget(video_name)
        return (f"Расшифровать «{video_name}» не удалось: {job.error}. "
                f"Предложи пользователю обратиться к живому оператору.")

    busy = jobs.active_job()
    if busy is not None:
        return (f"Сейчас расшифровывается другая запись («{busy.video}», примерно "
                f"{busy.percent}%). Одновременно идёт только одна расшифровка — скажи "
                f"пользователю, что запись встанет в очередь, и предложи повторить позже.")

    def work(report_progress):
        text = transcribe(video_path, on_progress=report_progress)
        return files.write_transcript(video_path, text)

    jobs.start(video_name, work)
    return (f"Расшифровка «{video_name}» запущена. Это занимает несколько минут — сообщи "
            f"об этом пользователю и предложи вернуться к вопросу чуть позже. Повторный "
            f"вызов этого инструмента с тем же именем покажет готовность.")


def register(mcp) -> None:
    """См. комментарий в tickets/tools.py: регистрация вынесена из декораторов."""
    mcp.tool(description=LIST_VIDEOS_DESCRIPTION)(list_videos)
    mcp.tool(description=TRANSCRIBE_DESCRIPTION)(transcribe_video)
