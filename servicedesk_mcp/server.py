"""Точка входа MCP-сервера: собирает инстанс FastMCP и регистрирует в нём тулы."""
import logging
from contextlib import asynccontextmanager
import os
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from .introspection import authorization_ready
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .config import BASE_DIR, IMAGES_DIR, MCP_HOST, MCP_PORT, POPPLER_PATH, TEMPLATES_DIR, TESSERACT_CMD, TESSERACT_LANG, VIDEO_DIR
from . import datetime_tool
from .auth_middleware import TurnAuthMiddleware
from .conversation import tools as conversation_tools
from .documents import tools as document_tools
from .instructions import tools as instruction_tools
from .ocr import tools as ocr_tools
from . import ragflow
from .tickets import tools as ticket_tools
from .users import tools as user_tools
from .video import tools as video_tools

logger = logging.getLogger("servicedesk-mcp")


def build_server() -> FastMCP:
    """Инстанс с зарегистрированными тулами. Отдельной функцией — чтобы тесты могли
    собрать сервер и проверить состав тулов, ничего не запуская."""
    # host= обязательно передавать в конструктор, а не выставлять потом через
    # server.settings.host — FastMCP решает, включать ли DNS rebinding protection
    # (allowed_hosts только под localhost/127.0.0.1), один раз при __init__ по host,
    # который на тот момент известен. Поздняя правка settings.host на этот выбор уже
    # не влияет — снаружи (за mcp-nginx) реальный Host будет sd.bormash.ru, и без
    # allowed_hosts сервер отвечает 421 "Invalid Host header" на любой не-localhost Host.
    mcp = FastMCP(
        "ServiceDesk Instructions Server",
        host=MCP_HOST,
        port=MCP_PORT,
        stateless_http=True,
        json_response=True,
        streamable_http_path="/mcp",
        transport_security=TransportSecuritySettings(
            allowed_hosts=["sd.bormash.ru", "127.0.0.1:*", "localhost:*"],
            allowed_origins=["https://sd.bormash.ru"],
        ),
    )
    conversation_tools.register(mcp)
    instruction_tools.register(mcp)
    ocr_tools.register(mcp)
    ticket_tools.register(mcp)
    user_tools.register(mcp)
    video_tools.register(mcp)
    document_tools.register(mcp)
    datetime_tool.register(mcp)
    mcp.ragflow_client = ragflow.register(mcp)
    return mcp


async def auth_health(request: Request) -> Response:
    ready = await authorization_ready()
    return Response(status_code=204 if ready else 503, headers={"Cache-Control": "no-store"})


def build_app() -> Starlette:
    server = build_server()
    # The outer app owns the Streamable HTTP session manager lifespan.
    app = server.streamable_http_app()
    session_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        try:
            async with session_lifespan(application) as state:
                yield state
        finally:
            if server.ragflow_client:
                await server.ragflow_client.http.aclose()

    app.router.lifespan_context = lifespan
    app.router.routes.append(Route("/health/auth", auth_health, methods=["GET"]))
    app.mount("/", server.sse_app())
    app.add_middleware(TurnAuthMiddleware)
    return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    os.environ["FORWARDED_ALLOW_IPS"] = "*"

    logger.info("Starting MCP server...")
    logger.info("Instructions directory: %s", BASE_DIR)
    logger.info("Images directory: %s", IMAGES_DIR)
    logger.info("Videos directory: %s", VIDEO_DIR)
    logger.info("Document templates directory: %s", TEMPLATES_DIR)
    logger.info("Poppler path: %s", POPPLER_PATH or "(from PATH)")
    logger.info("Tesseract: %s (%s)", TESSERACT_CMD, TESSERACT_LANG)

    if not os.path.isdir(BASE_DIR):
        logger.warning("Instructions directory does not exist: %s", BASE_DIR)

    logger.info("Listening on %s:%s", MCP_HOST, MCP_PORT)
    uvicorn.run(build_app(), host=MCP_HOST, port=MCP_PORT)


if __name__ == "__main__":
    main()
