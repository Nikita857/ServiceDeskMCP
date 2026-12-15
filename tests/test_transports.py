import asyncio
import socket
import unittest

import uvicorn
from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client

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
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, timeout=5)

    async def catalog(self, read, write):
        async with ClientSession(read, write) as client:
            await client.initialize()
            await client.send_ping()
            return {tool.name for tool in (await client.list_tools()).tools}
