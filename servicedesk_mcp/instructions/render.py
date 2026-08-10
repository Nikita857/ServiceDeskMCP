"""Рендер страниц PDF в JPEG на диске + отдача картинок как data-URI."""
import base64
import logging
import mimetypes
import os
import re
from typing import Dict, List

from pdf2image import convert_from_path

from ..config import (
    IMAGES_DIR,
    JPEG_QUALITY,
    MAX_PAGES_PER_RENDER,
    POPPLER_PATH,
    RENDER_CHUNK_SIZE,
    SCREENSHOT_MAX_HEIGHT,
)
from ..util import _safe_name
from .files import _contiguous_runs, _doc_id, _ensure_images_dir, _version_stamp

logger = logging.getLogger("servicedesk-mcp")


def _drop_stale_cache(prefix: str, current_stamp: str) -> None:
    """Удаляет отрендеренные страницы этого же документа от прежних версий файла.
    Работает строго по нашему шаблону имени внутри IMAGES_DIR, чужие файлы не трогает."""
    pattern = re.compile(rf"^{re.escape(prefix)}_p\d+_h\d+_([0-9a-f]{{8}})\.jpg$")
    try:
        with os.scandir(IMAGES_DIR) as entries:
            stale = [
                entry.path for entry in entries
                if entry.is_file()
                and (match := pattern.match(entry.name)) is not None
                and match.group(1) != current_stamp
            ]
    except OSError as e:
        logger.debug("Cannot scan image cache: %s", e)
        return

    for path in stale:
        try:
            os.remove(path)
            logger.info("Dropped stale cached page: %s", os.path.basename(path))
        except OSError as e:
            logger.debug("Cannot remove stale cache file %s: %s", path, e)


def render_pdf_pages(
        filepath: str,
        start: int,
        end: int,
        max_height: int = SCREENSHOT_MAX_HEIGHT
) -> Dict[int, str]:
    """
    Рендерит страницы [start, end] в JPEG и возвращает {номер_страницы: путь}.

    Отличия от прежней реализации:
      * результат кэшируется на диске по mtime+размеру исходника и высоте рендера,
        поэтому повторный вызов ничего не рендерит заново;
      * масштабирование делает сам poppler (size=), а не PIL.thumbnail() после
        рендера в полном разрешении;
      * рендер идёт чанками, чтобы не держать весь документ в памяти;
      * запись атомарная (tmp + os.replace) — параллельные запросы к одному файлу
        не наступают друг другу на результат.
    """
    if end < start:
        return {}

    requested = end - start + 1
    if requested > MAX_PAGES_PER_RENDER:
        raise ValueError(
            f"Too many pages requested: {requested} (max {MAX_PAGES_PER_RENDER}). "
            f"Narrow the range with page_start/page_end."
        )

    _ensure_images_dir()

    base = _safe_name(os.path.splitext(os.path.basename(filepath))[0])
    doc_id = _doc_id(filepath)
    stamp = _version_stamp(filepath)
    prefix = f"{base}_{doc_id}"

    result: Dict[int, str] = {}
    pending: List[int] = []
    path_by_page: Dict[int, str] = {}

    for page in range(start, end + 1):
        path = os.path.join(IMAGES_DIR, f"{prefix}_p{page}_h{max_height}_{stamp}.jpg")
        path_by_page[page] = path
        if os.path.isfile(path):
            result[page] = path
        else:
            pending.append(page)

    if pending:
        _drop_stale_cache(prefix, stamp)

    for run in _contiguous_runs(pending):
        for chunk_start in range(0, len(run), RENDER_CHUNK_SIZE):
            chunk = run[chunk_start:chunk_start + RENDER_CHUNK_SIZE]
            first_page, last_page = chunk[0], chunk[-1]
            try:
                images = convert_from_path(
                    filepath,
                    first_page=first_page,
                    last_page=last_page,
                    size=(None, max_height),
                    poppler_path=POPPLER_PATH,
                )
            except Exception as e:
                logger.exception("PDF rendering failed for %s pages %s-%s", filepath, first_page, last_page)
                raise RuntimeError(
                    f"Failed to render pages {first_page}-{last_page}: {e}. "
                    f"Make sure poppler is installed and available in PATH."
                ) from e

            for idx, image in enumerate(images):
                page_num = first_page + idx
                path = path_by_page.get(page_num)
                if path is None:
                    image.close()
                    continue
                tmp_path = f"{path}.{os.getpid()}.tmp"
                try:
                    image.convert("RGB").save(tmp_path, "JPEG", quality=JPEG_QUALITY, optimize=True)
                    os.replace(tmp_path, path)
                    result[page_num] = path
                finally:
                    image.close()
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)

    return dict(sorted(result.items()))


def get_image_base64(img_path: str) -> str:
    """Картинка в base64. Бросает исключение при ошибке — вызывающий сам решает,
    что показать пользователю (раньше функция возвращала текст ошибки, который
    молча уехал бы в поле data:image)."""
    with open(img_path, "rb") as f:
        return base64.b64encode(f.read()).decode("ascii")


def _data_uri(img_path: str) -> str:
    mime = mimetypes.guess_type(img_path)[0] or "image/jpeg"
    return f"data:{mime};base64,{get_image_base64(img_path)}"
