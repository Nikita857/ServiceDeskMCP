"""
Фоновые задачи расшифровки.

Расшифровка идёт минутами, а вызов тула блокирует ход модели — синхронно её выполнять
нельзя, ход просто оборвётся по таймауту. Поэтому тул стартует задачу и сразу отвечает,
а прогресс модель узнаёт повторным вызовом того же тула.

Состояние живёт в памяти процесса: после перезапуска сервера незавершённая задача
пропадает, и следующий вызов начнёт её заново. Это безопасно, потому что расшифровка
пишется на диск атомарно и целиком (см. files.write_transcript).
"""
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional

from ..config import TRANSCRIPTION_JOB_TTL_SECONDS

logger = logging.getLogger("servicedesk-mcp")

RUNNING = "running"
DONE = "done"
FAILED = "failed"


@dataclass
class Job:
    video: str
    status: str = RUNNING
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    processed_seconds: float = 0.0
    total_seconds: float = 0.0
    transcript_path: Optional[str] = None
    error: Optional[str] = None

    @property
    def percent(self) -> int:
        if self.status == DONE:
            return 100
        if self.total_seconds <= 0:
            return 0
        return min(99, int(self.processed_seconds / self.total_seconds * 100))

    @property
    def elapsed_seconds(self) -> int:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return int(end - self.started_at)


_jobs: Dict[str, Job] = {}
_jobs_lock = threading.Lock()
# Одна расшифровка за раз: модель распознавания занимает всю доступную память и весь CPU,
# две параллельные задачи не ускорят ничего, а машину положат.
_worker_lock = threading.Lock()


def _drop_expired() -> None:
    now = time.monotonic()
    for name, job in list(_jobs.items()):
        if job.finished_at is not None and now - job.finished_at > TRANSCRIPTION_JOB_TTL_SECONDS:
            del _jobs[name]


def get_job(video: str) -> Optional[Job]:
    with _jobs_lock:
        _drop_expired()
        return _jobs.get(video)


def forget(video: str) -> None:
    """Убирает запись о задаче — следующий вызов тула начнёт расшифровку заново."""
    with _jobs_lock:
        _jobs.pop(video, None)


def active_job() -> Optional[Job]:
    with _jobs_lock:
        return next((job for job in _jobs.values() if job.status == RUNNING), None)


def start(video: str, work) -> Job:
    """
    Ставит задачу в работу. `work(report_progress)` должна вернуть путь к расшифровке.
    Возвращает уже созданную задачу, если такая же выполняется — повторный вызов тула
    не должен плодить дубли.
    """
    with _jobs_lock:
        _drop_expired()
        existing = _jobs.get(video)
        if existing is not None and existing.status == RUNNING:
            return existing
        job = Job(video=video)
        _jobs[video] = job

    def report_progress(processed: float, total: float) -> None:
        job.processed_seconds = processed
        job.total_seconds = total

    def run() -> None:
        # Лок берётся внутри потока, а не в start(): иначе вызов тула повис бы в ожидании
        # чужой расшифровки вместо того, чтобы честно ответить «сервер занят».
        with _worker_lock:
            try:
                job.transcript_path = work(report_progress)
                job.status = DONE
                logger.info("Расшифровка готова: %s -> %s", video, job.transcript_path)
            except Exception as e:
                job.status = FAILED
                job.error = str(e)
                logger.exception("Расшифровка не удалась: %s", video)
            finally:
                job.finished_at = time.monotonic()

    threading.Thread(target=run, name=f"transcribe-{video}", daemon=True).start()
    return job


def _reset() -> None:
    """Только для тестов."""
    with _jobs_lock:
        _jobs.clear()
