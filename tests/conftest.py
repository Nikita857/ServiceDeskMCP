"""
Общая обвязка тестов.

`pypdf`, `PIL` и `pdf2image` подменяются заглушками до импорта пакета: они нужны только
половине «инструкций», а ставить их ради тестов тикетов смысла нет. Как только эти
зависимости появятся в окружении, заглушки перестанут применяться сами собой.
"""
import sys
import types

import pytest


def _stub_missing(name: str, **attrs) -> None:
    try:
        __import__(name)
        return
    except ImportError:
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        sys.modules[name] = module


_stub_missing("pypdf", PdfReader=object, PageObject=object)
_stub_missing("PIL", Image=None)
_stub_missing("PIL.Image", open=None)
_stub_missing("pdf2image", convert_from_path=lambda *a, **k: [])


@pytest.fixture(autouse=True)
def mcp_test_service_key(monkeypatch):
    monkeypatch.setattr("servicedesk_mcp.auth.MCP_SERVICE_KEY", "test-service")


def turn_token(owner: str = "ivanov@bormash.ru") -> str:
    import hashlib
    return "sdt_" + hashlib.sha256(owner.encode()).hexdigest()[:32]


def jwt(sub: str = "ivanov@bormash.ru") -> str:
    """Синтаксически настоящий JWT: три base64url-сегмента, в payload есть sub."""
    import base64
    import json

    def segment(obj) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{segment({'alg': 'HS256'})}.{segment({'sub': sub, 'exp': 1})}.signature"


CATEGORIES_PAYLOAD = [
    {"id": 3, "name": "1С", "description": "Проблемы с 1С", "type": "GENERAL",
     "userSelectable": True, "recommendedLineId": 7},
    {"id": 4, "name": "Оборудование", "description": "", "type": "GENERAL",
     "userSelectable": True, "recommendedLineId": None},
    # Скрытая и невыбираемая: модель их видеть не должна.
    {"id": 5, "name": "Внутреннее", "description": "", "type": "HIDDEN",
     "userSelectable": True, "recommendedLineId": 9},
    {"id": 6, "name": "Служебное", "description": "", "type": "GENERAL",
     "userSelectable": False, "recommendedLineId": 9},
]

DIRECTORY_PAYLOAD = {
    "content": [
        {"id": 1, "fio": "Иванов Иван Иванович", "departmentName": "Дирекция", "positionName": "Директор"},
        {"id": 2, "fio": "Петров Пётр Петрович", "departmentName": "Бухгалтерия", "positionName": "Бухгалтер"},
    ],
    "totalElements": 2,
    "totalPages": 1,
    "number": 0,
    "size": 400,
}


class FakeResponse:
    def __init__(self, status_code, payload=None, text=None):
        import json as _json
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else _json.dumps(payload or {}, ensure_ascii=False)

    def json(self):
        return self._payload


class Backend:
    """Подменённый httpx: пишет вызовы и отдаёт заранее заданные ответы."""

    def __init__(self):
        self.posts = []
        self.gets = []
        self.patches = []
        self.post_response = None
        self.get_response = None
        self.directory_response = None
        self.patch_response = None

    def post(self, url, json=None, headers=None, timeout=None):
        self.posts.append({"url": url, "json": json, "headers": headers})
        if isinstance(self.post_response, Exception):
            raise self.post_response
        return self.post_response

    def patch(self, url, json=None, headers=None, timeout=None):
        self.patches.append({"url": url, "json": json, "headers": headers})
        if isinstance(self.patch_response, Exception):
            raise self.patch_response
        if self.patch_response is None:
            return FakeResponse(200, {"data": {"id": 1, "title": (json or {}).get("title")}})
        return self.patch_response

    def get(self, url, headers=None, timeout=None, params=None):
        self.gets.append({"url": url, "headers": headers, "params": params})
        if url.endswith("/users/directory") or url.endswith("/users/directory/search"):
            if isinstance(self.directory_response, Exception):
                raise self.directory_response
            if self.directory_response is None:
                return FakeResponse(200, {"data": DIRECTORY_PAYLOAD})
            return self.directory_response
        if isinstance(self.get_response, Exception):
            raise self.get_response
        if self.get_response is None:
            return FakeResponse(200, {"data": CATEGORIES_PAYLOAD})
        return self.get_response


@pytest.fixture
def backend(monkeypatch):
    """Изолирует тест: свежий кэш категорий/справочника, пустая память дедупа, httpx под контролем."""
    import httpx

    from servicedesk_mcp.conversation import tools as conversation_tools_module
    from servicedesk_mcp.tickets import categories as categories_module
    from servicedesk_mcp.tickets import dedupe as dedupe_module
    from servicedesk_mcp.tickets import tools as tools_module
    from servicedesk_mcp.users import directory as directory_module

    fake = Backend()
    monkeypatch.setattr(tools_module.httpx, "post", fake.post)
    monkeypatch.setattr(categories_module.httpx, "get", fake.get)
    monkeypatch.setattr(directory_module.httpx, "get", fake.get)
    monkeypatch.setattr(conversation_tools_module.httpx, "patch", fake.patch)
    # Реальные классы исключений оставляем: код ловит именно httpx.HTTPError.
    assert issubclass(httpx.TimeoutException, httpx.HTTPError)

    categories_module._drop_cache()
    directory_module._drop_cache()
    dedupe_module._forget_all()
    yield fake
    categories_module._drop_cache()
    directory_module._drop_cache()
    dedupe_module._forget_all()
