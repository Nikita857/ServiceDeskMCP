"""Авторизация сообщений обоих транспортов до передачи в FastMCP."""
from functools import wraps
from inspect import signature

from mcp.types import JSONRPCMessage
from starlette.requests import ClientDisconnect, Request
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .introspection import AuthError, introspect


# Эти операции выполняет общий Java-клиент до появления пользовательского хода.
SERVICE_METHODS = frozenset({"initialize", "notifications/initialized", "ping", "tools/list"})
MAX_MESSAGE_BYTES = 1024 * 1024


class TurnAuthMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_MESSAGE_BYTES:
                    raise AuthError(413)
                body.extend(chunk)
            try:
                message = JSONRPCMessage.model_validate_json(body).root
            except ValueError:
                raise AuthError(400) from None
            if getattr(message, "method", None) not in SERVICE_METHODS:
                values = request.headers.getlist("authorization")
                if len(values) != 1:
                    raise AuthError(401)
                scheme, _, token = values[0].partition(" ")
                if scheme.lower() != "bearer":
                    raise AuthError(401)
                request.state.turn = await introspect(token)
        except ClientDisconnect:
            return
        except AuthError as exc:
            headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else {}
            await Response(status_code=exc.status, headers=headers)(scope, receive, send)
            return

        # FastMCP читает тот же POST. Последующие receive нужны для http.disconnect.
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


def bind_turn(mcp, function):
    """Скрываем служебные параметры от SDK и подставляем их из текущего POST."""
    original = signature(function)
    public = [p for p in original.parameters.values() if p.name not in {"token", "conversation_id"}]

    @wraps(function)
    def bound(*args, **kwargs):
        request = mcp.get_context().request_context.request
        turn = request.state.turn
        kwargs["token"] = turn.token
        if "conversation_id" in original.parameters:
            kwargs["conversation_id"] = turn.conversation_id
        return function(*args, **kwargs)

    bound.__signature__ = original.replace(parameters=public)
    return bound
