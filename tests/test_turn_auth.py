import asyncio
import unittest
from functools import wraps
from unittest.mock import AsyncMock, patch

import httpx

from servicedesk_mcp import config
from servicedesk_mcp.introspection import AuthError, Turn, introspect
from servicedesk_mcp.server import build_app


TOKEN = "sdt_" + "a" * 32
OTHER = "sdt_" + "b" * 32


@patch.object(config, "MCP_SERVICE_KEY", "test-service")
class IntrospectionTest(unittest.IsolatedAsyncioTestCase):
    async def test_backend_contract(self):
        response = httpx.Response(200, json={"active": True, "userId": 7, "conversationId": 42})
        with patch.object(httpx.AsyncClient, "post", return_value=response) as post:
            turn = await introspect(TOKEN)
            self.assertEqual(turn, Turn(7, 42, TOKEN))
            self.assertNotIn(TOKEN, repr(turn))
            post.assert_awaited_once_with(config.API_BASE_URL + "/api/v1/internal/mcp/introspect",
                                          headers={"X-MCP-Service-Key": "test-service",
                                                   "X-MCP-Turn-Token": TOKEN})

    async def test_failures(self):
        for response, expected in [
            (httpx.Response(401), 401), (httpx.Response(403), 403),
            (httpx.Response(500), 503), (httpx.Response(302), 503),
            (httpx.Response(200, json={"active": False}), 401),
            (httpx.Response(200, json={"active": True}), 503),
            (httpx.Response(200, json={"active": True, "userId": True, "conversationId": 42}), 503),
            (httpx.Response(200, json={"active": True, "userId": 7, "conversationId": 0}), 503),
            (httpx.Response(200, text="unexpected"), 503),
            (httpx.ReadTimeout("timeout"), 503),
        ]:
            with self.subTest(response=response), patch.object(
                httpx.AsyncClient, "post", side_effect=[response]
            ), self.assertRaises(AuthError) as error:
                await introspect(TOKEN)
            self.assertEqual(error.exception.status, expected)

    async def test_service_key_is_required_before_network_call(self):
        with patch.object(config, "MCP_SERVICE_KEY", ""), patch.object(httpx.AsyncClient, "post") as post:
            with self.assertRaises(AuthError) as error:
                await introspect(TOKEN)
            self.assertEqual(error.exception.status, 503)
            post.assert_not_awaited()


def with_server(test):
    @wraps(test)
    async def run(self):
        app = build_app()
        # AnyIO requires lifespan startup and shutdown in the same task.
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8001",
            headers={"Accept": "application/json, text/event-stream"},
        ) as self.client:
            await test(self)
    return run


class TurnAuthTest(unittest.IsolatedAsyncioTestCase):
    @with_server
    async def test_readiness_uses_service_channel_without_a_user(self):
        with patch.object(config, "MCP_SERVICE_KEY", "test-service"), patch.object(
            httpx.AsyncClient, "post", return_value=httpx.Response(204)
        ) as post:
            response = await self.client.get("/health/auth")
            self.assertEqual(response.status_code, 204)
            self.assertEqual(response.headers["cache-control"], "no-store")
            post.assert_awaited_once_with(config.API_BASE_URL + "/api/v1/internal/mcp/readiness",
                                          headers={"X-MCP-Service-Key": "test-service"})

    @with_server
    async def test_readiness_fails_closed_on_missing_key_or_backend_failure(self):
        with patch.object(config, "MCP_SERVICE_KEY", ""), patch.object(httpx.AsyncClient, "post") as post:
            self.assertEqual((await self.client.get("/health/auth")).status_code, 503)
            post.assert_not_awaited()
        with patch.object(config, "MCP_SERVICE_KEY", "test-service"), patch.object(
            httpx.AsyncClient, "post", side_effect=[httpx.Response(401), httpx.Response(503), httpx.ReadTimeout("timeout")]
        ):
            for _ in range(3):
                self.assertEqual((await self.client.get("/health/auth")).status_code, 503)

    async def rpc(self, method, params, token=None, path="/mcp"):
        return await self.client.post(path, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params,
        }, headers={"Authorization": f"Bearer {token}"} if token else {})

    @with_server
    async def test_catalog_contains_only_business_parameters(self):
        response = await self.rpc("tools/list", {})
        for tool in response.json()["result"]["tools"]:
            self.assertFalse({"token", "conversation_id"} & tool["inputSchema"]["properties"].keys())
            self.assertNotIn("token", tool["description"])

    @with_server
    async def test_both_transports_require_bearer_for_tools_and_resources(self):
        for path in ("/mcp", "/messages/"):
            for method in ("tools/call", "resources/read"):
                for token in (None, "invalid"):
                    response = await self.rpc(method, {"name": "get_current_date"}, token, path)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")

    @with_server
    async def test_denied_calls_never_reach_tools(self):
        for status in (401, 403, 503):
            with patch("servicedesk_mcp.auth_middleware.introspect", side_effect=AuthError(status)):
                response = await self.rpc("tools/call", {"name": "get_current_date"}, TOKEN)
                self.assertEqual(response.status_code, status)
                self.assertNotIn(TOKEN, response.text)

    @with_server
    async def test_concurrent_calls_use_their_own_turn(self):
        async def lookup(token):
            await asyncio.sleep(0)
            return Turn(7, 42, token) if token == TOKEN else Turn(8, 43, token)

        async def call(token, title):
            response = await self.rpc("tools/call", {
                "name": "set_conversation_title", "arguments": {"title": title}
            }, token)
            self.assertFalse(response.json()["result"]["isError"], response.text)
            self.assertNotIn(token, response.text)

        with patch("servicedesk_mcp.auth_middleware.introspect", new=AsyncMock(side_effect=lookup)), \
                patch("servicedesk_mcp.auth.MCP_SERVICE_KEY", "test-service"), \
                patch("httpx.patch", return_value=httpx.Response(200)) as update:
            await asyncio.gather(call(TOKEN, "first"), call(OTHER, "second"))
            actual = {(c.args[0], c.kwargs["headers"]["X-MCP-Turn-Token"], c.kwargs["json"]["title"])
                      for c in update.call_args_list}
            self.assertEqual(actual, {
                (config.CONVERSATION_TITLE_URL_TEMPLATE.format(conversation_id=42), TOKEN, "first"),
                (config.CONVERSATION_TITLE_URL_TEMPLATE.format(conversation_id=43), OTHER, "second"),
            })
