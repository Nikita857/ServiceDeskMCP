import asyncio
import socket
import unittest
from unittest.mock import patch

import httpx
import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

from servicedesk_mcp import config
from servicedesk_mcp.introspection import Turn
from servicedesk_mcp.server import build_app


class TransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_and_legacy_sse_share_tools(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            base = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(build_app(), log_level="warning"))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                async with asyncio.timeout(20):
                    while not server.started:
                        if task.done():
                            await task
                            self.fail("Server exited before startup")
                        await asyncio.sleep(0.01)
                    async with streamable_http_client(base + "/mcp") as (read, write, session_id):
                        tools = await self.catalog(read, write)
                        self.assertIsNone(session_id())
                        self.assertTrue(tools)
                    async with sse_client(base + "/sse") as (read, write):
                        self.assertEqual(tools, await self.catalog(read, write))
                    await self.check_authenticated_sse(base)
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=5)

    async def catalog(self, read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            await client.send_ping()
            return {tool.name for tool in (await client.list_tools()).tools}

    async def check_authenticated_sse(self, base):
        token = "sdt_" + "a" * 32
        with patch("servicedesk_mcp.auth_middleware.introspect", return_value=Turn(7, 42, token)) as lookup, \
                patch("servicedesk_mcp.auth.MCP_SERVICE_KEY", "test-service"), \
                patch("httpx.patch", return_value=httpx.Response(200)) as update:
            async with sse_client(base + "/sse", headers={"Authorization": f"Bearer {token}"}) as (read, write):
                async with ClientSession(read, write) as client:
                    await client.initialize()
                    result = await client.call_tool("set_conversation_title", {"title": "Test"})
                    self.assertFalse(result.isError, result.content)
            lookup.assert_awaited_once_with(token)
            self.assertEqual(update.call_args.args[0],
                             config.CONVERSATION_TITLE_URL_TEMPLATE.format(conversation_id=42))
