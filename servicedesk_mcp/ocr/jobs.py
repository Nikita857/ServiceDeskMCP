"""
Фоновые задачи распознавания.

Причина та же, что у расшифровки видео (см. video/jobs.py): распознавание идёт минутами,
а вызов тула блокирует ход модели — синхронно ход просто оборвётся по таймауту. Поэтому
тул стартует задачу и сразу отвечает, а готовность модель узнаёт повторным вызовом.

Отдельный модуль, а не общий с видео: там прогресс считается в секундах записи, здесь —
в страницах, и свой замок означает, что распознавание не встаёт в очередь за чужой
часовой расшифровкой. Состояние живёт в памяти процесса: после перезапуска сервера
незавершённая задача пропадает и начнётся заново, это безопасно — результат пишется
на диск атомарно и целиком (см. files.write_ocr_text).
"""
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from ..config import OCR_JOB_TTL_SECONDS

logger = logging.getLogger("servicedesk-mcp")

RUNNING = "running"
DONE = "done"
FAILED = "failed"


@dataclass
class Job:
    document: str
    status: str = RUNNING
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    processed_pages: int = 0
    total_pages: int = 0
    text_path: Optional[str] = None
    error: Optional[str] = None

    @property
    def percent(self) -> int:
        if self.status == DONE:
            return 100
        if self.total_pages <= 0:
            return 0
        return min(99, int(self.processed_pages / self.total_pages * 100))

    @property
    def elapsed_seconds(self) -> int:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return int(end - self.started_at)


_jobs: Dict[str, Job] = {}
_jobs_lock = threading.Lock()
# Одно распознавание за раз: Tesseract сам занимает ядро целиком, а параллельные задачи
# только отнимут память под рендер страниц.
_worker_lock = threading.Lock()


def _drop_expired() -> None:
    now = time.monotonic()
    for name, job in list(_jobs.items()):
        if job.finished_at is not None and now - job.finished_at > OCR_JOB_TTL_SECONDS:
            del _jobs[name]


def get_job(document: str) -> Optional[Job]:
    with _jobs_lock:
        _drop_expired()
        return _jobs.get(document)


def forget(document: str) -> None:
    """Убирает запись о задаче — следующий вызов тула начнёт распознавание заново."""
    with _jobs_lock:
        _jobs.pop(document, None)


def active_job() -> Optional[Job]:
    with _jobs_lock:
        return next((job for job in _jobs.values() if job.status == RUNNING), None)


def start(document: str, work) -> Job:
    """
    Ставит задачу в работу. `work(report_progress)` должна вернуть путь к готовому тексту.
    Возвращает уже созданную задачу, если такая же выполняется — повторный вызов тула
    не должен плодить дубли.
    """
    with _jobs_lock:
        _drop_expired()
        existing = _jobs.get(document)
        if existing is not None and existing.status == RUNNING:
            return existing
        job = Job(document=document)
        _jobs[document] = job

    def report_progress(processed: int, total: int) -> None:
        job.processed_pages = processed
        job.total_pages = total

    def run() -> None:
        # Замок берётся внутри потока, а не в start(): иначе вызов тула повис бы в
        # ожидании чужой работы вместо того, чтобы честно ответить «сервер занят».
        with _worker_lock:
            try:
                job.text_path = work(report_progress)
                job.status = DONE
                logger.info("Распознавание готово: %s -> %s", document, job.text_path)
            except Exception as e:
                job.status = FAILED
                job.error = str(e)
                logger.exception("Распознавание не удалось: %s", document)
            finally:
                job.finished_at = time.monotonic()

    threading.Thread(target=run, name=f"ocr-{document}", daemon=True).start()
    return job


def _reset() -> None:
    """Только для тестов."""
    with _jobs_lock:
        _jobs.clear()
