"""Распознавание речи через faster-whisper и оформление результата в текст."""
import logging
import os
import threading
from datetime import datetime
from typing import Callable, Optional

from ..config import (
    MAX_VIDEO_DURATION_SECONDS,
    WHISPER_COMPUTE_TYPE,
    WHISPER_DEVICE,
    WHISPER_LANGUAGE,
    WHISPER_MODEL,
)

logger = logging.getLogger("servicedesk-mcp")

_model = None
_model_lock = threading.Lock()


class VideoTooLong(Exception):
    """Отдельный тип, чтобы тул отличил «слишком длинное» от «распознавание сломалось»."""


def _hhmmss(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _load_model():
    """
    Модель грузится один раз на процесс и живёт дальше: инициализация занимает секунды
    и сотни мегабайт, а расшифровки запускают по одной.

    Импорт внутри функции намеренный — пакет должен импортироваться на машине, где
    faster-whisper не установлен (тесты, да и половина «инструкций» в нём не нуждается).
    """
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            logger.info("Загружаю модель распознавания %s (%s, %s)",
                        WHISPER_MODEL, WHISPER_DEVICE, WHISPER_COMPUTE_TYPE)
            _model = WhisperModel(WHISPER_MODEL, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE_TYPE)
    return _model


def transcribe(video_path: str, on_progress: Optional[Callable[[float, float], None]] = None) -> str:
    """
    Расшифровывает дорожку видео и возвращает готовый текст файла.

    Отдельная распаковка аудио через ffmpeg не нужна: faster-whisper декодирует контейнер
    сам через PyAV, у которого библиотеки ffmpeg внутри.
    """
    model = _load_model()

    segments, info = model.transcribe(
        video_path,
        language=WHISPER_LANGUAGE,
        # Без VAD модель на длинных паузах начинает выдумывать текст («продолжение
        # следует», титры) — в расшифровке, по которой потом ищут ответы, это яд.
        vad_filter=True,
    )

    duration = float(getattr(info, "duration", 0) or 0)
    if duration > MAX_VIDEO_DURATION_SECONDS:
        raise VideoTooLong(
            f"длительность {_hhmmss(duration)} превышает лимит {_hhmmss(MAX_VIDEO_DURATION_SECONDS)}"
        )

    lines = []
    for segment in segments:
        text = (segment.text or "").strip()
        if text:
            lines.append(f"[{_hhmmss(segment.start)}] {text}")
        if on_progress:
            on_progress(float(segment.end), duration)

    header = [
        f"Расшифровка видео: {os.path.basename(video_path)}",
        f"Длительность: {_hhmmss(duration)}",
        f"Расшифровано: {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"Модель распознавания: {WHISPER_MODEL} ({WHISPER_LANGUAGE})",
        "",
        "Текст распознан автоматически и может содержать ошибки в терминах и названиях.",
        "В квадратных скобках — время от начала записи.",
        "",
    ]

    if not lines:
        header.append("Речь в записи не распознана (тишина или только музыка).")

    return "\n".join(header + lines) + "\n"
