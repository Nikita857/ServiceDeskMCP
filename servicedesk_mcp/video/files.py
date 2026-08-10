"""Резолв видеофайлов и путь к готовой расшифровке."""
import logging
import os
from typing import List, Optional, Tuple

from ..config import BASE_DIR, TRANSCRIPT_SUFFIX, VIDEO_DIR, VIDEO_EXTENSIONS

logger = logging.getLogger("servicedesk-mcp")


def _has_video_extension(name: str) -> bool:
    return name.lower().endswith(VIDEO_EXTENSIONS)


def list_videos() -> List[str]:
    if not os.path.isdir(VIDEO_DIR):
        return []
    with os.scandir(VIDEO_DIR) as entries:
        return sorted(entry.name for entry in entries if entry.is_file() and _has_video_extension(entry.name))


def resolve_video(filename: str) -> Tuple[Optional[str], Optional[str]]:
    """
    То же, что resolve_instruction, но для VIDEO_DIR.
    Возвращает (путь, None) либо (None, текст ошибки).
    """
    safe_filename = os.path.basename(filename or "").strip()
    if not safe_filename or safe_filename in (".", ".."):
        return None, f"Некорректное имя файла: {filename}"

    if not os.path.isdir(VIDEO_DIR):
        return None, f"Папка с видео не найдена ({VIDEO_DIR})"

    filepath = os.path.join(VIDEO_DIR, safe_filename)
    if not os.path.isfile(filepath):
        return None, f"Видео не найдено: {safe_filename}"

    if not _has_video_extension(filepath):
        return None, (f"Неподдерживаемый формат: {safe_filename} "
                      f"(поддерживаются: {', '.join(VIDEO_EXTENSIONS)})")

    return filepath, None


def transcript_path(video_path: str) -> str:
    """
    Расшифровка кладётся в папку инструкций — оттуда её сразу видят search_instructions
    и read_instruction, отдельной регистрации не нужно.
    """
    stem = os.path.splitext(os.path.basename(video_path))[0]
    return os.path.join(BASE_DIR, f"{stem}{TRANSCRIPT_SUFFIX}.txt")


def transcript_is_fresh(video_path: str) -> bool:
    """Расшифровка есть и сделана после последнего изменения видео."""
    path = transcript_path(video_path)
    if not os.path.isfile(path):
        return False
    try:
        return os.stat(path).st_mtime_ns >= os.stat(video_path).st_mtime_ns
    except OSError as e:
        logger.debug("Не удалось сравнить время файлов: %s", e)
        return False


def write_transcript(video_path: str, text: str) -> str:
    """
    Атомарная запись: недописанная расшифровка не должна попасть в поиск, иначе модель
    ответит пользователю по половине видео и не узнает об этом.
    """
    os.makedirs(BASE_DIR, exist_ok=True)
    path = transcript_path(video_path)
    tmp_path = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
    return path
