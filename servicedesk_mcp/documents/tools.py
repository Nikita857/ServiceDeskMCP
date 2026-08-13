"""MCP-тулы заполнения документов: карта бланка и запись данных по адресам."""
import json
import logging
import os
import tempfile
from typing import List, Optional, Tuple

from ..config import MAX_EDIT_VALUE_LENGTH, MAX_EDITS_PER_CALL
from ..auth import resolve_auth
from . import officecli, templates
from .files import (
    DocumentError,
    download_attachment,
    result_filename,
    upload_result,
    upload_result_for_conversation,
)

logger = logging.getLogger("servicedesk-mcp")

# Маркер, по которому бэкенд достаёт ссылку из сырого результата тула и сам прикрепляет
# файл к ответу. Модель длинную подписанную ссылку воспроизводит ненадёжно — ровно та же
# история, что с base64-картинками в YandexAiAgentLlmGateway.
FILE_MARKER = "[[SD_FILE|{url}|{filename}]]"

INSPECT_DESCRIPTION = (
    "Показывает структуру приложенного пользователем документа Word, Excel или "
    "PowerPoint: адреса мест, куда можно писать, и что в них сейчас написано. Вызывать "
    "ПЕРВЫМ, до fill_document: адреса из этой карты — обязательные аргументы заполнения, "
    "наугад их составлять нельзя. "
    "token — служебный ключ текущего хода из системного промпта, передавать как есть; "
    "он действует только в этом ответе, значения из прошлых сообщений не подходят. "
    "file_id — номер файла из строки «Пользователь приложил файл» в сообщении."
)

FILL_DESCRIPTION = (
    "Заполняет приложенный документ и возвращает готовый файл пользователю. Вызывать "
    "ТОЛЬКО после inspect_document и после того, как пользователь подтвердил показанные "
    "ему данные. "
    "token — служебный ключ текущего хода из системного промпта, передавать как есть; "
    "он действует только в этом ответе, значения из прошлых сообщений не подходят. "
    "file_id — номер приложенного файла (исходный бланк, не результат). "
    "edits_json — JSON-массив правок вида "
    "[{\"target\": \"p3\", \"value\": \"Заказчик: ООО Ромашка\"}], где target — адрес из "
    "карты (p{абзац}, t{таблица}:r{строка}:c{колонка} для Word; «Лист!A1» для Excel; "
    "s{слайд}:sh{объект} для PowerPoint), а value — ПОЛНЫЙ новый текст этого места вместе "
    "с подписью поля. "
    "Правка может нести необязательный format — {\"bold\": true, \"italic\": true, "
    "\"underline\": true, \"color\": \"FF0000\", \"fill\": \"yellow\"} — оформление, "
    "поверх текста этого места. Что формат не поддерживает (например, HEX-заливка текста "
    "в Word — там только именованные цвета, или любая заливка в PowerPoint), уйдёт в "
    "предупреждение, а не молча пропадёт. "
    "output_name — имя итогового файла без расширения, необязательно. "
    "extra_rows_json — только для Word: {\"t0\": 3} добавит 3 строки в конец таблицы t0, "
    "если позиций больше, чем строк в бланке. "
    "extra_paragraphs_json — только для Word: число, сколько новых пустых абзацев "
    "добавить в конец документа. Новые абзацы сразу адресуемы как pN — следующие номера "
    "после последнего абзаца из карты, заполняй их в этом же вызове через edits_json. "
    "extra_slides_json — только для PowerPoint: число, сколько новых слайдов добавить в "
    "конец презентации. У каждого нового слайда один пустой текстовый объект (sh0) — "
    "адресуй его как s{номер нового слайда}:sh0 в этом же вызове через edits_json. "
    "ВАЖНО: каждый вызов заполняет ЧИСТЫЙ исходный бланк, а не результат предыдущего "
    "вызова. Если нужно что-то исправить или дозаполнить, передай ПОЛНЫЙ набор правок "
    "заново, включая те, что уже отправлял, — иначе прежние данные в документ не попадут."
)

_KIND_LABELS = {"docx": "Word", "xlsx": "Excel", "pptx": "PowerPoint"}


def _parse_edits(raw) -> Tuple[List[dict], Optional[str]]:
    """Правки от модели → список {target, value}. Второй элемент — текст ошибки для модели."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return [], "Не переданы правки: edits_json пуст. Собери данные и вызови инструмент снова."

    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            return [], (f"edits_json — не JSON ({e.msg}, позиция {e.pos}). Передай массив вида "
                        f"[{{\"target\": \"p3\", \"value\": \"текст\"}}] и вызови инструмент снова.")

    # Модель регулярно присылает объект {"p3": "текст"} вместо массива — принимаем оба вида,
    # чем возвращать ошибку из-за формы записи.
    if isinstance(data, dict):
        data = [{"target": key, "value": value} for key, value in data.items()]
    if not isinstance(data, list):
        return [], ("edits_json должен быть массивом правок "
                    "[{\"target\": \"p3\", \"value\": \"текст\"}].")
    if not data:
        return [], "Список правок пуст — заполнять нечего."
    if len(data) > MAX_EDITS_PER_CALL:
        return [], (f"Слишком много правок за раз ({len(data)}, предел {MAX_EDITS_PER_CALL}). "
                    f"Заполни документ за несколько вызовов.")

    edits: List[dict] = []
    for item in data:
        if not isinstance(item, dict) or "target" not in item:
            return [], ("Каждая правка — объект с полями target и value. Проблема здесь: "
                        f"{json.dumps(item, ensure_ascii=False)[:200]}")
        value = "" if item.get("value") is None else str(item["value"])
        if len(value) > MAX_EDIT_VALUE_LENGTH:
            return [], (f"Значение для {item['target']} слишком длинное "
                        f"({len(value)} символов, предел {MAX_EDIT_VALUE_LENGTH}).")
        edits.append({
            "target": str(item["target"]).strip(),
            "value": value,
            "format": _parse_format(item.get("format")),
        })
    return edits, None


_FORMAT_BOOL_KEYS = ("bold", "italic", "underline")
_FORMAT_STR_KEYS = ("color", "fill")


def _parse_format(raw) -> dict:
    """Чистит необязательный блок format у правки ({"bold": true, "color": "FF0000", ...}).
    Неизвестные ключи и кривые типы отбрасываются молча, без ошибки: format — необязательное
    украшение поверх текста, опечатка в нём не должна ронять всю правку."""
    if not isinstance(raw, dict):
        return {}
    result: dict = {}
    for key in _FORMAT_BOOL_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool):
            result[key] = value
        elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
            result[key] = value.strip().lower() == "true"
    for key in _FORMAT_STR_KEYS:
        if raw.get(key) not in (None, ""):
            result[key] = str(raw[key]).strip()
    return result


def _parse_extra_count(raw) -> int:
    """extra_paragraphs_json/extra_slides_json — просто число новых мест. Кривое значение
    не должно ронять заполнение — молча превращается в 0, как кривой extra_rows_json ниже."""
    if raw in (None, ""):
        return 0
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _parse_extra_rows(raw) -> dict:
    """Кривой extra_rows_json не должен ронять заполнение: строки — необязательная добавка."""
    if not raw:
        return {}
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.info("fill_document: extra_rows_json не разобран, игнорируем: %r", raw[:120])
            return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for key, value in data.items():
        try:
            result[key] = int(value)
        except (TypeError, ValueError):
            continue
    return result


def inspect_document(token: str, file_id: int) -> str:
    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("inspect_document: не удалось собрать аутентификацию")
        return problem

    try:
        path, filename, kind = download_attachment(auth, int(file_id))
    except (ValueError, TypeError):
        return (f"Номер файла должен быть числом, получено {file_id!r}. Возьми его из строки "
                f"«Пользователь приложил файл» в сообщении пользователя.")
    except DocumentError as e:
        return str(e)

    try:
        module = officecli
        card = module.build_map(path)
    except RuntimeError as e:
        logger.error("inspect_document: окружение не готово: %s", e)
        return ("Работа с документами на сервере не настроена — сообщи пользователю, что "
                "нужно обратиться к администратору.")
    except Exception as e:
        logger.exception("inspect_document: не удалось разобрать %s", filename)
        return (f"Не удалось прочитать файл «{filename}»: {e}. Возможно, он повреждён или "
                f"защищён паролем — попроси приложить его заново.")

    kind_label = _KIND_LABELS.get(kind, kind)
    return (f"Документ «{filename}» ({kind_label}), file_id={file_id}.\n\n{card}\n\n"
            f"Дальше: собери у пользователя недостающие данные, покажи ему, что и куда "
            f"попадёт, дождись подтверждения и вызови fill_document.")


def fill_document(token: str, file_id: int, edits_json: str, output_name: str = "",
                  extra_rows_json: str = "", extra_paragraphs_json: str = "",
                  extra_slides_json: str = "") -> str:
    auth, problem = resolve_auth(token)
    if problem:
        logger.warning("fill_document: не удалось собрать аутентификацию")
        return problem

    edits, error = _parse_edits(edits_json)
    if error:
        return error

    try:
        path, filename, kind = download_attachment(auth, int(file_id))
    except (ValueError, TypeError):
        return f"Номер файла должен быть числом, получено {file_id!r}."
    except DocumentError as e:
        return str(e)

    module = officecli
    output_filename = result_filename(filename, output_name)
    output_path = os.path.join(tempfile.mkdtemp(prefix="sd_doc_out_"), output_filename)

    try:
        unknown, warnings = module.apply_edits(
            path, output_path, edits, _parse_extra_rows(extra_rows_json),
            _parse_extra_count(extra_paragraphs_json), _parse_extra_count(extra_slides_json),
        )
    except RuntimeError as e:
        logger.error("fill_document: окружение не готово: %s", e)
        return ("Работа с документами на сервере не настроена — сообщи пользователю, что "
                "нужно обратиться к администратору.")
    except Exception as e:
        logger.exception("fill_document: не удалось заполнить %s", filename)
        return (f"Не удалось заполнить документ: {e}. Попроси пользователя приложить бланк "
                f"заново или обратиться к живому оператору.")

    # Все адреса мимо — заполнять было нечего, файл отдавать бессмысленно.
    if len(unknown) == len(edits):
        return (f"Ни один из адресов не найден в документе: {', '.join(unknown[:20])}. "
                f"Вызови inspect_document(file_id={file_id}) и возьми адреса оттуда.")

    try:
        url = upload_result(auth, output_path, output_filename, kind, int(file_id))
    except DocumentError as e:
        return str(e)

    logger.info("fill_document: заполнен %s (%s правок, %s мимо, file_id=%s)",
                output_filename, len(edits) - len(unknown), len(unknown), file_id)

    parts = [
        f"Документ заполнен: {output_filename} ({len(edits) - len(unknown)} полей).",
        FILE_MARKER.format(url=url, filename=output_filename),
    ]
    if unknown:
        # Про полный набор правок говорим здесь же: заполнение всегда идёт от чистого
        # бланка, и «дозаполнение» одними лишь исправлениями стёрло бы всё остальное.
        parts.append(f"ВНИМАНИЕ: эти адреса в документе не найдены и остались незаполненными: "
                     f"{', '.join(unknown[:20])}. Сверься с картой документа и, если нужно "
                     f"их заполнить, вызови инструмент ещё раз с ПОЛНЫМ набором правок — "
                     f"и уже применёнными, и исправленными.")
    for warning in warnings:
        parts.append(f"ВНИМАНИЕ: {warning}.")
    parts.append("Ссылку в свой ответ НЕ переписывай — файл уже прикреплён к нему системой. "
                 "Скажи пользователю, что документ готов, и перечисли, что заполнено.")
    return "\n\n".join(parts)


LIST_TEMPLATES_DESCRIPTION = (
    "Список заготовленных бланков-шаблонов, которые администратор заранее положил на "
    "сервер (приказы, акты, заказ-наряды и т.п.) — их не нужно спрашивать у пользователя "
    "как вложение. Вызывай, когда пользователь просит создать документ по типовой форме, "
    "чтобы проверить, есть ли для неё готовый шаблон, прежде чем просить прислать бланк."
)

INSPECT_TEMPLATE_DESCRIPTION = (
    "Показывает структуру ШАБЛОНА С СЕРВЕРА (не вложения пользователя): адреса мест для "
    "заполнения и что там сейчас написано. Вызывать ПЕРВЫМ, до fill_template. "
    "template_name — точное имя файла из list_document_templates."
)

FILL_TEMPLATE_DESCRIPTION = (
    "Заполняет ШАБЛОН С СЕРВЕРА (не вложение пользователя) и возвращает готовый файл "
    "пользователю. Вызывать ТОЛЬКО после inspect_template и после того, как пользователь "
    "подтвердил показанные ему данные. "
    "token — служебный ключ текущего хода из системного промпта, передавать как есть; "
    "он действует только в этом ответе, значения из прошлых сообщений не подходят. "
    "conversation_id — номер этого диалога из системного промпта, передавать как есть. "
    "template_name — точное имя файла из list_document_templates. "
    "edits_json, output_name, extra_rows_json, extra_paragraphs_json, extra_slides_json — "
    "как у fill_document (см. его описание)."
)


def list_document_templates() -> str:
    names = templates.list_templates()
    if not names:
        return (f"На сервере нет ни одного шаблона ({templates.TEMPLATES_DIR}). Если "
                f"пользователь просит типовой документ, попроси его приложить бланк "
                f"вложением и работай через inspect_document/fill_document.")
    listed = "\n".join(f"- {name}" for name in names)
    return f"Доступные шаблоны:\n{listed}\n\nДальше: inspect_template(template_name=...)."


def inspect_template(template_name: str) -> str:
    filepath, error = templates.resolve_template(template_name)
    if error:
        return error
    kind = templates.detect_template_kind(filepath)

    try:
        module = officecli
        card = module.build_map(filepath)
    except RuntimeError as e:
        logger.error("inspect_template: окружение не готово: %s", e)
        return ("Работа с документами на сервере не настроена — сообщи пользователю, что "
                "нужно обратиться к администратору.")
    except Exception as e:
        logger.exception("inspect_template: не удалось разобрать %s", template_name)
        return (f"Не удалось прочитать шаблон «{template_name}»: {e}. Сообщи администратору — "
                f"файл на сервере повреждён или защищён паролем.")

    kind_label = _KIND_LABELS.get(kind, kind)
    return (f"Шаблон «{template_name}» ({kind_label}).\n\n{card}\n\n"
            f"Дальше: собери у пользователя недостающие данные, покажи ему, что и куда "
            f"попадёт, дождись подтверждения и вызови fill_template.")


def fill_template(token: str, conversation_id: int, template_name: str, edits_json: str,
                  output_name: str = "", extra_rows_json: str = "",
                  extra_paragraphs_json: str = "", extra_slides_json: str = "") -> str:
    # conversation_id здесь нужен не для аутентификации, а как параметр самого запроса:
    # шаблон лежит на диске сервера, вложения пользователя нет, и бэкенду нечего резолвить
    # как sourceFileId. Личность по-прежнему определяет только токен хода.
    auth, problem = resolve_auth(token, conversation_id)
    if problem:
        logger.warning("fill_template: не удалось собрать аутентификацию")
        return problem

    edits, error = _parse_edits(edits_json)
    if error:
        return error

    filepath, error = templates.resolve_template(template_name)
    if error:
        return error
    kind = templates.detect_template_kind(filepath)

    module = officecli
    output_filename = result_filename(os.path.basename(filepath), output_name)
    output_path = os.path.join(tempfile.mkdtemp(prefix="sd_doc_out_"), output_filename)

    try:
        unknown, warnings = module.apply_edits(
            filepath, output_path, edits, _parse_extra_rows(extra_rows_json),
            _parse_extra_count(extra_paragraphs_json), _parse_extra_count(extra_slides_json),
        )
    except RuntimeError as e:
        logger.error("fill_template: окружение не готово: %s", e)
        return ("Работа с документами на сервере не настроена — сообщи пользователю, что "
                "нужно обратиться к администратору.")
    except Exception as e:
        logger.exception("fill_template: не удалось заполнить %s", template_name)
        return f"Не удалось заполнить шаблон: {e}. Сообщи администратору — файл на сервере повреждён."

    if len(unknown) == len(edits):
        return (f"Ни один из адресов не найден в шаблоне: {', '.join(unknown[:20])}. "
                f"Вызови inspect_template(template_name={template_name!r}) и возьми адреса оттуда.")

    try:
        conv_id = int(conversation_id)
    except (TypeError, ValueError):
        return f"Номер диалога должен быть числом, получено {conversation_id!r}."

    try:
        url = upload_result_for_conversation(auth, output_path, output_filename, kind, conv_id)
    except DocumentError as e:
        return str(e)

    logger.info("fill_template: заполнен %s из шаблона %s (%s правок, %s мимо)",
                output_filename, template_name, len(edits) - len(unknown), len(unknown))

    parts = [
        f"Документ заполнен: {output_filename} ({len(edits) - len(unknown)} полей).",
        FILE_MARKER.format(url=url, filename=output_filename),
    ]
    if unknown:
        parts.append(f"ВНИМАНИЕ: эти адреса в шаблоне не найдены и остались незаполненными: "
                     f"{', '.join(unknown[:20])}. Сверься с картой шаблона и, если нужно "
                     f"их заполнить, вызови инструмент ещё раз с ПОЛНЫМ набором правок — "
                     f"и уже применёнными, и исправленными.")
    for warning in warnings:
        parts.append(f"ВНИМАНИЕ: {warning}.")
    parts.append("Ссылку в свой ответ НЕ переписывай — файл уже прикреплён к нему системой. "
                 "Скажи пользователю, что документ готов, и перечисли, что заполнено.")
    return "\n\n".join(parts)


def register(mcp) -> None:
    """См. комментарий в tickets/tools.py: регистрация вынесена из декораторов."""
    mcp.tool(description=INSPECT_DESCRIPTION)(inspect_document)
    mcp.tool(description=FILL_DESCRIPTION)(fill_document)
    mcp.tool(description=LIST_TEMPLATES_DESCRIPTION)(list_document_templates)
    mcp.tool(description=INSPECT_TEMPLATE_DESCRIPTION)(inspect_template)
    mcp.tool(description=FILL_TEMPLATE_DESCRIPTION)(fill_template)
