"""Встроенные в PDF растровые картинки: извлечение, каталог с подписями, кодирование."""
import base64
import io
import logging
import os
from functools import lru_cache
from typing import Dict, List, Tuple

import pypdf
from PIL import Image

from ..config import FRAGMENT_JPEG_QUALITY, IMAGES_DIR, MAX_EMBEDDED_IMAGES, MIN_MEANINGFUL_IMAGE_PX
from ..util import _safe_name
from .files import _cache_key, _ensure_images_dir, _file_stamp

logger = logging.getLogger("servicedesk-mcp")


def extract_images_from_pdf(
        filepath: str,
        start: int,
        end: int
) -> Dict[int, List[Dict]]:
    """Извлекает встроенные изображения из страниц [start, end] включительно."""
    _ensure_images_dir()
    images_by_page: Dict[int, List[Dict]] = {}
    extracted = 0

    # Имя исходника в префиксе, иначе встроенные картинки разных PDF затирают друг друга.
    doc_prefix = f"{_safe_name(os.path.splitext(os.path.basename(filepath))[0])}_{_cache_key(filepath)}"

    with open(filepath, "rb") as f:
        reader = pypdf.PdfReader(f)

        for page_num in range(start, end + 1):
            if extracted >= MAX_EMBEDDED_IMAGES:
                break

            page = reader.pages[page_num - 1]
            images: List[Dict] = []

            try:
                for img_idx, img_obj in enumerate(page.images):
                    if extracted >= MAX_EMBEDDED_IMAGES:
                        break
                    try:
                        img_data = img_obj.data
                        img_name = img_obj.name

                        safe_filename = _safe_name(f"{doc_prefix}_page{page_num}_img{img_idx + 1}_{img_name}")
                        img_path = os.path.join(IMAGES_DIR, safe_filename)

                        tmp_path = f"{img_path}.{os.getpid()}.tmp"
                        try:
                            with open(tmp_path, "wb") as img_file:
                                img_file.write(img_data)
                            os.replace(tmp_path, img_path)
                        finally:
                            if os.path.exists(tmp_path):
                                os.remove(tmp_path)

                        # Размер берём из уже прочитанных байт, а не повторным чтением с диска.
                        try:
                            with Image.open(io.BytesIO(img_data)) as img:
                                img_size = img.size
                        except Exception as size_err:
                            logger.debug("Cannot read size of %s: %s", safe_filename, size_err)
                            img_size = (0, 0)

                        images.append({
                            "name": img_name,
                            "path": img_path,
                            "size": img_size,
                            "page": page_num,
                        })
                        extracted += 1

                    except Exception as e:
                        logger.warning("Error extracting image %s from page %s: %s", img_idx, page_num, e)
                        continue

                if images:
                    images_by_page[page_num] = images

            except Exception as e:
                logger.warning("Error processing page %s: %s", page_num, e)

    return images_by_page


# --------------------------------------------------------------------------------------
# Каталог встроенных картинок: что где нарисовано и под какой подписью
# --------------------------------------------------------------------------------------

def _page_draw_operations(page) -> Tuple[List[Dict], List[Tuple[float, str]]]:
    """
    Собирает со страницы: (a) операторы Do — отрисовки XObject вместе с их положением
    из матрицы преобразования, (b) строки текста с их y-координатой.

    Проверено на pypdf 6.x: visitor_operand_before получает (operator, operands, cm, tm),
    для b"Do" в cm лежит размещение — cm[4]=x, cm[5]=y (низ), cm[0]=ширина, cm[3]=высота
    в пунктах PDF, а operands[0] — имя XObject, совпадающее с именем в page.images.
    """
    draws: List[Dict] = []
    texts: List[Tuple[float, str]] = []

    def on_operand(operator, operands, cm, tm):
        if operator != b"Do" or not operands:
            return
        try:
            draws.append({
                "xobject": str(operands[0]).lstrip("/"),
                "y": float(cm[5]),
                "h": float(cm[3]),
            })
        except Exception:  # нестандартная матрица — положение просто неизвестно
            draws.append({"xobject": str(operands[0]).lstrip("/"), "y": None, "h": None})

    def on_text(text, cm, tm, font_dict, font_size):
        if text and text.strip():
            try:
                texts.append((float(tm[5]), " ".join(text.split())))
            except Exception:
                pass

    page.extract_text(visitor_operand_before=on_operand, visitor_text=on_text)
    return draws, texts


def _caption_for(draw: Dict, texts: List[Tuple[float, str]]) -> str:
    """Ближайшая строка текста над картинкой — в инструкциях это подпись вида «Шаг 2. …»."""
    if draw.get("y") is None or draw.get("h") is None:
        return ""
    image_top = draw["y"] + draw["h"]
    above = [(y, t) for y, t in texts if y >= image_top - 2]
    if not above:
        return ""
    return min(above, key=lambda pair: pair[0] - image_top)[1]


def meaningful_page_images(page) -> List[Tuple[object, Tuple[int, int], int]]:
    """
    Растровые объекты страницы без декоративной мелочи (маркеры списков, логотипы,
    линейки), в порядке их появления в PDF.

    **image_index во всех тулах — это позиция в ЭТОМ списке, а не в page.images.**
    Иначе типовой случай ломается: в PDF из Word первым растром на странице часто
    идёт маркер списка 16x16, и запрос картинки с индексом 0 отдаёт красную точку
    вместо скриншота.
    """
    try:
        images = list(page.images)
    except Exception as e:
        logger.warning("Cannot list page images: %s", e)
        return []

    # Третий элемент — позиция в исходном page.images: нужна, чтобы сопоставить
    # картинку с её отрисовкой по порядку, когда имена XObject не совпали.
    result: List[Tuple[object, Tuple[int, int], int]] = []
    for raw_idx, img in enumerate(images):
        try:
            with Image.open(io.BytesIO(img.data)) as pil:
                size = pil.size
        except Exception as e:
            logger.debug("Cannot read image size: %s", e)
            continue
        if size[0] >= MIN_MEANINGFUL_IMAGE_PX and size[1] >= MIN_MEANINGFUL_IMAGE_PX:
            result.append((img, size, raw_idx))
    return result


@lru_cache(maxsize=16)
def _describe_embedded_images_cached(filepath: str, start: int, end: int,
                                     stamp: Tuple[int, int]) -> Tuple[Dict, ...]:
    catalog: List[Dict] = []

    with open(filepath, "rb") as f:
        reader = pypdf.PdfReader(f)

        for page_num in range(start, end + 1):
            page = reader.pages[page_num - 1]

            selected = meaningful_page_images(page)
            if not selected:
                continue

            try:
                draws, texts = _page_draw_operations(page)
                total_raw = len(list(page.images))
            except Exception as e:
                logger.warning("Cannot read layout of page %s: %s", page_num, e)
                draws, texts, total_raw = [], [], 0

            # Сопоставляем картинку с её отрисовкой по имени XObject (проверено: имя в
            # page.images — это имя XObject плюс расширение). Если генератор PDF назвал
            # их иначе и совпадений нет — берём по порядку: порядок page.images совпадает
            # с порядком операторов Do в content stream.
            by_name: Dict[str, List[Dict]] = {}
            for draw in draws:
                by_name.setdefault(draw["xobject"], []).append(draw)

            for idx, (img, size, raw_idx) in enumerate(selected):
                stem = os.path.splitext(img.name or "")[0]
                bucket = by_name.get(stem)
                if bucket:
                    draw = bucket.pop(0)
                elif len(draws) == total_raw and raw_idx < len(draws):
                    draw = draws[raw_idx]
                else:
                    draw = {}

                catalog.append({
                    "page": page_num,
                    "index": idx,
                    "name": img.name,
                    "width": size[0],
                    "height": size[1],
                    "caption": _caption_for(draw, texts) if draw else "",
                })

    return tuple(catalog)


def describe_embedded_images(filepath: str, start: int, end: int) -> List[Dict]:
    """
    Каталог содержательных картинок страниц [start, end]: где лежит, какого размера
    и под какой подписью. Именно по подписи модель выбирает нужный фрагмент.

    Кэшируется по (путь, диапазон, mtime+размер): это первый тул, который вызывает
    модель, когда нужна картинка, а он декодирует каждое изображение документа,
    чтобы узнать его размер.
    """
    return list(_describe_embedded_images_cached(filepath, start, end, _file_stamp(filepath)))


def _encode_fragment(img_bytes: bytes, max_height: int) -> Tuple[str, Tuple[int, int]]:
    """Встроенная картинка → data-URI. Без похода на диск: её показывают, а не хранят."""
    with Image.open(io.BytesIO(img_bytes)) as pil:
        pil.load()
        original = pil.size
        frame = pil
        if frame.height > max_height:
            frame = frame.copy()
            frame.thumbnail((10 * max_height, max_height))
        buffer = io.BytesIO()
        frame.convert("RGB").save(buffer, "JPEG", quality=FRAGMENT_JPEG_QUALITY, optimize=True)

    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}", original
