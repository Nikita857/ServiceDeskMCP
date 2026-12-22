"""Bounded, read-only RAGFlow transport. No default credentials on the shared pool."""
import asyncio
import json
import math
import os
import re
import subprocess
from tempfile import TemporaryFile
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp.exceptions import ToolError
from PIL import Image

from .auth import resolve_auth
from .config import AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL, POPPLER_PATH

INVALID = "Неожиданный ответ RAGFlow."
LIMIT = 20 * 1024 * 1024
FORMATS = {
    "pdf": ("application/pdf", b"%PDF-"),
    "png": ("image/png", b"\x89PNG\r\n\x1a\n"),
    "jpg": ("image/jpeg", b"\xff\xd8\xff"),
    "jpeg": ("image/jpeg", b"\xff\xd8\xff"),
    "gif": ("image/gif", b"GIF8"),
    "webp": ("image/webp", b"RIFF"),
    "bmp": ("image/bmp", b"BM"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", b"PK\x03\x04"),
}


class Missing(ToolError):
    pass


def check(condition, message=INVALID):
    if not condition:
        raise ToolError(message)


def identifier(value):
    check(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value),
          "Некорректный идентификатор.")
    return value


def safe_text(value):
    return str(value or "").replace("[[SD_FILE|", "").replace("data:image/", "image/")


def render_region(stream, box):
    page, left, right, top, bottom = box
    check(1 <= page <= 100000 and page == int(page) and left < right and top < bottom
          and max(right, bottom) <= 100000, "Нет подходящих координат PDF.")
    dpi = min(144, int(1800 * 72 / max(right - left, bottom - top)))
    check(dpi > 0, "Область PDF слишком велика.")
    scale = dpi / 72
    x, y = math.floor(left * scale), math.floor(top * scale)
    width, height = math.ceil(right * scale) - x, math.ceil(bottom * scale) - y
    executable = os.path.join(POPPLER_PATH, "pdftoppm") if POPPLER_PATH else "pdftoppm"
    try:
        result = subprocess.run(
            [executable, "-png", "-singlefile", "-f", str(int(page)), "-l", str(int(page)),
             "-r", str(dpi), "-x", str(x), "-y", str(y), "-W", str(width), "-H", str(height), "-"],
            stdin=stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12, check=True)
    except (OSError, subprocess.SubprocessError):
        raise ToolError("Не удалось отрисовать область PDF.") from None
    check(0 < len(result.stdout) <= LIMIT, "Не удалось получить фрагмент PDF.")
    stream.seek(0)
    stream.truncate()
    stream.write(result.stdout)
    return len(result.stdout)


def inspect_file(stream, name, mime, image):
    stream.seek(0)
    header = stream.read(16)
    if image:
        name = next(("image." + ext for ext, (kind, magic) in FORMATS.items()
                     if kind.startswith("image/") and header.startswith(magic)), "")
    check(name and len(name) <= 200 and not re.search(r'[\x00-\x1f\\/:*?"<>|\[\]]', name)
          and name not in (".", ".."), "Недопустимое имя или формат файла.")
    ext = name.rsplit(".", 1)[-1].lower()
    check(ext in FORMATS, "Неподдерживаемый формат документа.")
    kind, magic = FORMATS[ext]
    check(header.startswith(magic) and mime in (kind, "application/octet-stream"),
          "Тип или сигнатура файла не совпадает.")
    if kind.startswith("image/"):
        try:
            stream.seek(0)
            with Image.open(stream, formats=["JPEG", "PNG", "GIF", "WEBP", "BMP"]) as pic:
                check(Image.MIME.get(pic.format) == kind, "Некорректный MIME изображения.")
                check(pic.width * pic.height <= 32000000, "Слишком большое изображение.")
                pic.verify()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise ToolError("Повреждённое изображение.") from None
    stream.seek(0)
    return name, kind


class Client:
    def __init__(self, base, key, transport=None):
        url = urlsplit(base)
        check(url.scheme in ("http", "https") and url.hostname and not url.username
              and not url.query and not url.fragment, "Проверьте RAGFLOW_BASE_URL.")
        self.base = base.rstrip("/") + "/api/v1/"
        self.headers = {"Authorization": "Bearer " + key, "Accept-Encoding": "identity"}
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(25, connect=4), trust_env=False,
                                      follow_redirects=False, transport=transport)
        self.slots = asyncio.Semaphore(6)

    async def request(self, path, params=None, body=None, target=None):
        limit = LIMIT if target else 8 * 1024 * 1024
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(.2)
            try:
                async with self.slots, asyncio.timeout(50), self.http.stream(
                    "POST" if body else "GET", self.base + path, headers=self.headers,
                    params=params, json=body,
                ) as response:
                    status = response.status_code
                    if status in (429, 502, 503, 504) and not attempt:
                        continue
                    if status == 404:
                        raise Missing("Документ, фрагмент или изображение не найдено.")
                    check(status not in (401, 403), "RAGFlow отклонил авторизацию.")
                    check(status == 200, "RAGFlow недоступен или отклонил запрос.")
                    mime = response.headers.get("content-type", "").split(";")[0].lower().strip()
                    if target and "json" in mime:
                        raise ToolError("RAGFlow вернул JSON вместо файла. Проверьте права и наличие ресурса.")
                    check(response.headers.get("content-encoding", "identity") == "identity")
                    if target:
                        target.seek(0)
                        target.truncate()
                    buf = bytearray()
                    size = 0
                    async for block in response.aiter_bytes(65536):
                        size += len(block)
                        check(size <= limit, "Превышен лимит размера ответа.")
                        if target:
                            target.write(block)
                        else:
                            buf.extend(block)
                    if target:
                        return mime, size
                    data = json.loads(buf)
                    check(isinstance(data, dict) and type(data.get("code")) is int)
                    if data["code"] == 404:
                        raise Missing("Ресурс не найден.")
                    check(data["code"] not in (102, 401, 403), "RAGFlow отклонил авторизацию.")
                    check(data["code"] == 0, "RAGFlow вернул ошибку API.")
                    check(isinstance(data.get("data"), (dict, list)))
                    return data["data"]
            except (httpx.TransportError, TimeoutError):
                if attempt:
                    raise ToolError("RAGFlow недоступен.") from None
            except (ValueError, httpx.HTTPError, RecursionError):
                raise ToolError(INVALID) from None

    async def attach(self, turn, path, name, fallback=None, box=None):
        auth, error = resolve_auth(turn.token)
        check(auth, "Нет доступа к вложениям ServiceDesk.")
        # Poppler inherits the file descriptor, so Python and the OS must share the offset.
        with TemporaryFile(buffering=0) as stream:
            try:
                mime, size = await self.request(path, target=stream)
            except Missing:
                if not fallback:
                    raise
                mime, size = await self.request(fallback, target=stream)
            name, mime = await asyncio.to_thread(inspect_file, stream, name, mime, bool(fallback))
            if box:
                check(mime == "application/pdf")
                async with self.slots:
                    size = await asyncio.to_thread(render_region, stream, box)
                name, mime = inspect_file(stream, "image.png", "image/png", True)
            try:
                result = await self.http.post(
                    AGENT_FILE_UPLOAD_FROM_TEMPLATE_URL, headers=auth.headers,
                    data={"conversationId": str(turn.conversation_id)},
                    files={"file": (name, stream, mime)})
                result.raise_for_status()
                url = result.json()["data"]["downloadUrl"]
                check(isinstance(url, str) and re.fullmatch(r"https?://[^\s|\[\]()<>]+", url),
                      "Некорректная ссылка ServiceDesk.")
            except (httpx.HTTPError, KeyError, TypeError, ValueError):
                raise ToolError("Не удалось сохранить вложение в диалоге.") from None
            return {"filename": name, "mime_type": mime, "size": size,
                    "attachment": f"[[SD_FILE|{url}|{name}]]"}
