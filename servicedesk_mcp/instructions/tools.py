"""MCP-тулы работы с инструкциями: поиск, чтение, показ картинок."""
import logging
import os
import re
from typing import List, Optional

import pypdf

from ..config import (
    BASE_DIR,
    EXPORT_MAX_HEIGHT,
    FRAGMENT_MAX_HEIGHT,
    IMAGES_DIR,
    INCLUDE_SCREENSHOTS_BY_DEFAULT,
    MAX_EMBEDDED_IMAGES,
    MAX_INLINE_SCREENSHOTS,
    MAX_SEARCH_MATCHES_PER_FILE,
    SCREENSHOT_MAX_HEIGHT,
    SEARCH_SNIPPET_RADIUS,
)
from ..ocr import files as ocr_files
from .files import _has_allowed_extension, _is_pdf, _is_txt, normalize_page_range, resolve_instruction
from .images import (
    _encode_fragment,
    describe_embedded_images,
    extract_images_from_pdf,
    meaningful_page_images,
)
from .render import _data_uri, render_pdf_pages
from .text import extract_text_from_file, get_page_count, is_probably_scan, read_pdf_text

logger = logging.getLogger("servicedesk-mcp")


def _needs_ocr(filepath: str) -> bool:
    """Файл — скан, и распознанного текста для него ещё нет.

    Проверка нужна и поиску, и чтению: без неё модель получает от скана пустоту и
    сообщает пользователю, что в инструкциях ничего нет. Про сам инструмент
    распознавания она не догадается — о нём нужно сказать прямо в ответе тула.
    """
    if not _is_pdf(filepath):
        return False
    try:
        return is_probably_scan(filepath) and not ocr_files.ocr_text_is_fresh(filepath)
    except Exception as e:
        logger.debug("Не удалось определить, скан ли %s: %s", filepath, e)
        return False


def _recognized_text_name(filepath: str) -> Optional[str]:
    """Имя файла с уже распознанным текстом этого скана, если он есть.

    Без этой подсказки модель, открыв сам скан, увидит пустоту и решит, что в инструкции
    ничего нет, — хотя текст лежит рядом отдельным файлом."""
    if not _is_pdf(filepath):
        return None
    try:
        if not ocr_files.ocr_text_is_fresh(filepath) or not is_probably_scan(filepath):
            return None
    except Exception as e:
        logger.debug("Не удалось проверить распознанный текст для %s: %s", filepath, e)
        return None
    return os.path.basename(ocr_files.ocr_text_path(filepath))


def list_instructions() -> str:
    if not os.path.isdir(BASE_DIR):
        return f"Error: Instructions folder not found ({BASE_DIR})"

    with os.scandir(BASE_DIR) as entries:
        files = sorted(
            entry.name for entry in entries
            if entry.is_file() and _has_allowed_extension(entry.name)
        )
    if not files:
        return "No instruction files found"

    return "Available instructions:\n" + "\n".join(f"- {name}" for name in files)


def search_instructions(query: str) -> str:
    if not os.path.isdir(BASE_DIR):
        return f"Error: Instructions folder not found ({BASE_DIR})"

    query = (query or "").strip()
    if not query:
        return "Error: query must not be empty"

    results: List[str] = []
    scans: List[str] = []
    query_lower = query.lower()
    pattern = re.compile(
        r".{0,%d}%s.{0,%d}" % (SEARCH_SNIPPET_RADIUS, re.escape(query), SEARCH_SNIPPET_RADIUS),
        re.IGNORECASE | re.DOTALL,
    )

    with os.scandir(BASE_DIR) as scanned:
        entries = sorted(
            (entry for entry in scanned if entry.is_file() and _has_allowed_extension(entry.name)),
            key=lambda e: e.name,
        )

    for entry in entries:
        if query_lower in entry.name.lower():
            results.append(f"[Name match] {entry.name}")
            continue

        try:
            text = extract_text_from_file(entry.path)
        except Exception as e:
            logger.warning("Cannot read %s: %s", entry.name, e)
            results.append(f"[Read error] {entry.name}: {e}")
            continue

        snippets = []
        for match in pattern.finditer(text):
            snippets.append(re.sub(r"\s+", " ", match.group(0)).strip())
            if len(snippets) >= MAX_SEARCH_MATCHES_PER_FILE:
                break

        if snippets:
            joined = "\n".join(f"  ...{snippet}..." for snippet in snippets)
            results.append(f"[Content match] {entry.name}:\n{joined}")
        elif _needs_ocr(entry.path):
            scans.append(entry.name)

    # Про сканы говорим одной сводкой в конце, а не строкой на каждый файл: иначе
    # результаты любого поиска утонут в перечислении нераспознанных документов.
    scans_note = ""
    if scans:
        listed = "\n".join(f"- {name}" for name in scans)
        scans_note = (
            "\n\nПо этим файлам поиск не работает — это сканы без текстового слоя:\n"
            f"{listed}\n"
            "Если ответ может быть в них, запусти распознавание: "
            f"ocr_instruction(\"{scans[0]}\")."
        )

    if not results:
        return "Nothing found" + scans_note
    return "Search results:\n\n" + "\n\n".join(results) + scans_note


def read_instruction(
        filename: str,
        page_start: int = 1,
        page_end: Optional[int] = None,
        include_screenshots: bool = INCLUDE_SCREENSHOTS_BY_DEFAULT
) -> str:
    """
    Читает содержимое файла инструкции.
    Скриншоты страниц по умолчанию не встраиваются: они уходят в ответ как base64 и
    стоят заметного числа токенов. Для показа конкретной страницы есть get_page_screenshot.
    """
    filepath, error = resolve_instruction(filename)
    if error:
        return error

    if _is_txt(filepath):
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    total_pages = get_page_count(filepath)
    start, end, range_error = normalize_page_range(total_pages, page_start, page_end)
    if range_error:
        return f"Error: {range_error}"

    result_parts = [
        f"(Total pages: {total_pages}. Showing {start} to {end})\n",
        read_pdf_text(filepath, start, end),
    ]

    recognized = _recognized_text_name(filepath)
    if recognized:
        result_parts.append(
            f"\n\n=== ЭТО СКАН, ЕГО ТЕКСТ УЖЕ РАСПОЗНАН ===\n"
            f"Читать текст нужно в файле «{recognized}» — здесь его нет, страницы этого "
            f"PDF всего лишь картинки. Сам PDF пригодится, только чтобы показать "
            f"пользователю страницу через get_page_screenshot."
        )

    is_scan = _needs_ocr(filepath)
    if is_scan:
        result_parts.append(
            f"\n\n=== ЧИТАТЬ НЕЧЕГО: ЭТО СКАН ===\n"
            f"Страницы этого PDF — картинки, текстового слоя в них нет, поэтому выше пусто "
            f"и поиск по файлу тоже ничего не находит. Запусти распознавание: "
            f"ocr_instruction(\"{os.path.basename(filepath)}\"). Оно займёт несколько минут "
            f"и создаст отдельную инструкцию с текстом, после чего заработают обычные "
            f"search_instructions и read_instruction. Показать пользователю вид страницы "
            f"можно и сейчас — через get_page_screenshot."
        )

    if not include_screenshots:
        if is_scan:
            return "\n".join(result_parts)
        result_parts.append(
            f"\n\nПодсказка: чтобы показать пользователю иллюстрацию, вызови "
            f"list_instruction_images(filename=\"{os.path.basename(filepath)}\") и покажи "
            f"нужную через get_instruction_image — это даёт исходное качество. "
            f"Скриншот целой страницы (get_page_screenshot) — только если встроенных "
            f"картинок нет."
        )
        return "\n".join(result_parts)

    shown_end = min(end, start + MAX_INLINE_SCREENSHOTS - 1)
    try:
        page_images = render_pdf_pages(filepath, start, shown_end, SCREENSHOT_MAX_HEIGHT)
    except Exception as e:
        result_parts.append(f"\n\n=== СКРИНШОТЫ НЕДОСТУПНЫ: {e} ===\n")
        return "\n".join(result_parts)

    if not page_images:
        result_parts.append("\n\n=== СКРИНШОТЫ НЕ СОЗДАНЫ ===\n")
        return "\n".join(result_parts)

    result_parts.append("\n\n=== ВИЗУАЛЬНАЯ СПРАВКА (СКРИНШОТЫ) ===\n")
    for page_num, img_path in page_images.items():
        try:
            result_parts.append(
                f"\n**Страница {page_num}:**\n"
                f"![Скриншот страницы {page_num}]({_data_uri(img_path)})\n"
            )
        except Exception as img_err:
            logger.warning("Cannot encode %s: %s", img_path, img_err)
            result_parts.append(f"\n**Страница {page_num}:** Ошибка загрузки: {img_err}\n")

    if shown_end < end:
        result_parts.append(
            f"\nПоказаны скриншоты страниц {start}-{shown_end} из запрошенных {start}-{end}. "
            f"Остальные — по одной через get_page_screenshot(page_number=N).\n"
        )

    return "\n".join(result_parts)


def list_instruction_images(
        filename: str,
        page_start: int = 1,
        page_end: Optional[int] = None
) -> str:
    """Список встроенных картинок с подписями — чтобы выбрать нужную по смыслу."""
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    try:
        total_pages = get_page_count(filepath)
        start, end, range_error = normalize_page_range(total_pages, page_start, page_end)
        if range_error:
            return f"Error: {range_error}"

        catalog = describe_embedded_images(filepath, start, end)
    except Exception as e:
        logger.exception("list_instruction_images failed for %s", filename)
        return f"Error listing images: {e}"

    if not catalog:
        return (
            f"На страницах {start}-{end} нет встроенных иллюстраций (только текст, "
            f"мелкая графика или векторная вёрстка). Если нужно показать вид страницы, "
            f"используй get_page_screenshot."
        )

    lines = [f"Картинки в «{os.path.basename(filepath)}» (страницы {start}-{end}):", ""]
    for item in catalog:
        caption = item["caption"] or "(без подписи)"
        lines.append(
            f"- страница {item['page']}, image_index={item['index']}, "
            f"{item['width']}x{item['height']} px\n"
            f"    подпись над картинкой: {caption}"
        )

    lines.append("")
    lines.append(
        "Чтобы показать одну из них пользователю: "
        "get_instruction_image(filename, page_number, image_index)."
    )
    return "\n".join(lines)


def get_instruction_image(
        filename: str,
        page_number: int,
        image_index: int = 0,
        max_height: int = FRAGMENT_MAX_HEIGHT
) -> str:
    """
    Отдаёт одну встроенную картинку как есть — без рендера всей страницы.
    Так качество не теряется: в PDF картинка лежит в исходном разрешении, а страница
    целиком при том же размере ответа ужала бы её в несколько раз.
    """
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    max_height = max(100, min(int(max_height), 2000))

    try:
        total_pages = get_page_count(filepath)
        start, _, range_error = normalize_page_range(total_pages, page_number, page_number)
        if range_error:
            return f"Error: {range_error}"

        with open(filepath, "rb") as f:
            reader = pypdf.PdfReader(f)
            # Тот же отфильтрованный список, что и в list_instruction_images, — индексы
            # обоих тулов обязаны совпадать.
            selected = meaningful_page_images(reader.pages[start - 1])

            if not selected:
                return (
                    f"На странице {start} нет встроенных иллюстраций. "
                    f"Покажи страницу целиком через get_page_screenshot."
                )

            if not 0 <= image_index < len(selected):
                return (
                    f"На странице {start} есть иллюстрации с индексами 0..{len(selected) - 1}, "
                    f"запрошен {image_index}. Уточни список через list_instruction_images."
                )

            data_uri, original = _encode_fragment(selected[image_index][0].data, max_height)

        shown = f"{original[0]}x{original[1]}" if original[1] <= max_height else f"уменьшено до высоты {max_height}"
        note = "" if start == page_number else f"(запрошена страница {page_number}, показана {start})\n"
        return (
            f"{note}![Иллюстрация со страницы {start}]({data_uri})\n"
            f"(исходный размер {original[0]}x{original[1]} px, показано: {shown}; "
            f"если мелко — вызови ещё раз с бо́льшим max_height)"
        )

    except Exception as e:
        logger.exception("get_instruction_image failed for %s", filename)
        return f"Error getting image: {e}"


def get_page_screenshot(
        filename: str,
        page_number: int,
        max_height: int = SCREENSHOT_MAX_HEIGHT
) -> str:
    """
    Отдаёт скриншот одной страницы как встроенное изображение.
    max_height — высота картинки в пикселях (раньше здесь был dpi, который ни на что
    не влиял, потому что результат всё равно ужимался до 400px).
    """
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    max_height = max(100, min(int(max_height), 2000))

    try:
        total_pages = get_page_count(filepath)
        start, end, range_error = normalize_page_range(total_pages, page_number, page_number)
        if range_error:
            return f"Error: {range_error}"

        page_images = render_pdf_pages(filepath, start, end, max_height)
        img_path = page_images.get(start)
        if not img_path:
            return f"Image not found for page {start}"

        note = "" if start == page_number else f"(запрошена страница {page_number}, показана {start} из {total_pages})\n"
        return f"{note}![Страница {start}]({_data_uri(img_path)})"

    except Exception as e:
        logger.exception("get_page_screenshot failed for %s", filename)
        return f"Error getting screenshot: {e}"


def convert_pdf_to_images(
        filename: str,
        page_start: int = 1,
        page_end: Optional[int] = None,
        max_height: int = EXPORT_MAX_HEIGHT
) -> str:
    """
    Конвертирует страницы PDF в файлы изображений на диске.
    Картинки в ответ не встраиваются — чтобы показать страницу пользователю,
    используй get_page_screenshot.
    """
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    max_height = max(100, min(int(max_height), 2000))

    try:
        total_pages = get_page_count(filepath)
        start, end, range_error = normalize_page_range(total_pages, page_start, page_end)
        if range_error:
            return f"Error: {range_error}"

        page_images = render_pdf_pages(filepath, start, end, max_height)
        if not page_images:
            return "No pages converted"

        result = ["=== CONVERTED PAGES TO IMAGES ===\n"]
        for page_num, img_path in page_images.items():
            result.append(
                f"Page {page_num}:\n"
                f"  File: {os.path.basename(img_path)}\n"
                f"  Path: {img_path}\n"
            )

        result.append(f"\nTotal pages converted: {len(page_images)}")
        result.append(f"Images saved to: {IMAGES_DIR}")
        result.append("To show a page to the user call get_page_screenshot(filename, page_number).")
        return "\n".join(result)

    except Exception as e:
        logger.exception("convert_pdf_to_images failed for %s", filename)
        return f"Error converting PDF to images: {e}"


def extract_pdf_images(
        filename: str,
        page_start: int = 1,
        page_end: Optional[int] = None
) -> str:
    """Извлекает встроенные изображения из PDF файла."""
    filepath, error = resolve_instruction(filename, require_pdf=True)
    if error:
        return error

    try:
        total_pages = get_page_count(filepath)
        start, end, range_error = normalize_page_range(total_pages, page_start, page_end)
        if range_error:
            return f"Error: {range_error}"

        images_by_page = extract_images_from_pdf(filepath, start, end)
        if not images_by_page:
            return "No embedded images found in the specified pages"

        result = ["=== EXTRACTED EMBEDDED IMAGES ===\n"]
        total_images = 0

        for page_num, images in images_by_page.items():
            result.append(f"\nPage {page_num}:")
            for img in images:
                total_images += 1
                result.append(
                    f"  {total_images}. {img['name']}\n"
                    f"     Path: {img['path']}\n"
                    f"     Size: {img['size'][0]}x{img['size'][1]} pixels\n"
                )

        result.append(f"\nTotal images extracted: {total_images}")
        if total_images >= MAX_EMBEDDED_IMAGES:
            result.append(f"(limit of {MAX_EMBEDDED_IMAGES} images reached, narrow the page range for the rest)")
        result.append(f"Images saved to: {IMAGES_DIR}")
        return "\n".join(result)

    except Exception as e:
        logger.exception("extract_pdf_images failed for %s", filename)
        return f"Error extracting images: {e}"


# --------------------------------------------------------------------------------------
# Resources
# --------------------------------------------------------------------------------------

def _safe_image_path(image_name: str) -> Optional[str]:
    """Не даём выйти за пределы IMAGES_DIR: в тулах эту роль играет os.path.basename,
    а здесь имя раньше подставлялось в join как есть."""
    name = os.path.basename(image_name or "").strip()
    if not name or name in (".", ".."):
        return None

    root = os.path.realpath(IMAGES_DIR)
    candidate = os.path.realpath(os.path.join(root, name))
    try:
        if os.path.commonpath([root, candidate]) != root:
            return None
    except ValueError:
        return None
    return candidate


def get_image_resource(image_name: str) -> str:
    """
    Resource для получения изображения по имени.
    Возвращает data-URI с base64.
    """
    img_path = _safe_image_path(image_name)
    if img_path is None:
        return f"Invalid image name: {image_name}"

    if not os.path.isfile(img_path):
        return f"Image not found: {os.path.basename(image_name)}"

    try:
        return _data_uri(img_path)
    except Exception as e:
        logger.warning("Cannot read image %s: %s", img_path, e)
        return f"Error reading image: {e}"


def register(mcp) -> None:
    """См. комментарий в tickets/tools.py: регистрация вынесена из декораторов."""
    mcp.tool(description="List all available instruction files")(list_instructions)
    mcp.tool(description="Search instructions by filename or content")(search_instructions)
    mcp.tool(
        description=(
            "Читает текст инструкции постранично. Возвращает только текст. "
            "Чтобы показать пользователю картинку, отдельно вызови list_instruction_images "
            "и затем get_instruction_image — страницы скриншотами не выгружай."
        )
    )(read_instruction)
    mcp.tool(
        description=(
            "Каталог картинок (скриншотов интерфейса), встроенных в инструкцию: страница, "
            "индекс, размер и подпись над картинкой. Вызови ЭТОТ инструмент, когда нужно "
            "показать пользователю иллюстрацию, и выбери нужную по подписи. "
            "Сами изображения не возвращаются — только список."
        )
    )(list_instruction_images)
    mcp.tool(
        description=(
            "Возвращает ОДНУ встроенную картинку инструкции в исходном качестве как "
            "изображение. Это основной способ показать пользователю иллюстрацию. "
            "Индекс брать из list_instruction_images. Не вызывай подряд для всех картинок — "
            "только ту, о которой спросили."
        )
    )(get_instruction_image)
    mcp.tool(
        description=(
            "Скриншот ЦЕЛОЙ страницы PDF. Запасной вариант: используй только если в "
            "инструкции нет встроенной картинки (скан, векторная схема) или пользователь "
            "просил именно вид страницы. Для показа иллюстрации предпочитай "
            "get_instruction_image. Не вызывай для нескольких страниц подряд."
        )
    )(get_page_screenshot)
    mcp.tool(
        description=(
            "СЛУЖЕБНЫЙ экспорт страниц в файлы на диске сервера. Пользователь этих файлов "
            "не видит и путей к ним получить не может — не предлагай их и не ссылайся на них. "
            "Для показа картинки используй get_instruction_image."
        )
    )(convert_pdf_to_images)
    mcp.tool(
        description=(
            "СЛУЖЕБНОЕ извлечение встроенных картинок в файлы на диске сервера. "
            "Пользователь этих файлов не видит — не ссылайся на них. Чтобы показать "
            "картинку, используй list_instruction_images + get_instruction_image."
        )
    )(extract_pdf_images)
    mcp.resource("images://{image_name}")(get_image_resource)
