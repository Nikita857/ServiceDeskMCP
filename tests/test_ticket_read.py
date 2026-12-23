import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

from servicedesk_mcp.tickets import read
from servicedesk_mcp.introspection import Turn
from servicedesk_mcp.server import build_app


class TicketReadHttpTest(unittest.IsolatedAsyncioTestCase):
    async def test_tool_reads_ticket_as_authenticated_turn_owner(self):
        app = build_app()
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "get_ticket_details", "arguments": {"ticket_id": 42}}}
        with patch("servicedesk_mcp.auth_middleware.introspect", return_value=Turn(7, 8, "turn")), \
                patch.object(read, "resolve_auth", return_value=(SimpleNamespace(headers={"X-Turn": "turn"}), None)), \
                patch.object(read.httpx, "get", return_value=httpx.Response(
                    200, json={"success": True, "data": {"id": 42, "status": "NEW"}})) as get:
            async with app.router.lifespan_context(app), httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://localhost:8001",
                    headers={"Accept": "application/json, text/event-stream", "Authorization": "Bearer turn"}) as client:
                response = await client.post("/mcp", json=request)
        self.assertFalse(response.json()["result"]["isError"])
        self.assertIn("NEW", response.text)
        self.assertEqual(get.call_args.kwargs["headers"]["X-Turn"], "turn")


class TicketReadTest(unittest.TestCase):
    def setUp(self):
        auth = patch.object(read, "resolve_auth", return_value=(SimpleNamespace(headers={"X-MCP-Turn-Token": "secret"}), None))
        auth.start()
        self.addCleanup(auth.stop)

    def reply(self, data):
        return httpx.Response(200, json={"success": True, "data": data})

    @patch.object(read.httpx, "get")
    def test_list_is_paginated_and_uses_turn_identity(self, get):
        get.return_value = self.reply({"content": [{"id": 42, "title": "Принтер", "status": "NEW"}],
                                       "number": 1, "totalElements": 23, "totalPages": 3, "last": False})
        result = read.list_my_tickets("turn", page=1, page_size=10)
        self.assertEqual(result["items"][0]["id"], 42)
        self.assertEqual(result["total_elements"], 23)
        self.assertEqual(get.call_args.kwargs["params"], {"page": 1, "size": 10})
        self.assertEqual(get.call_args.kwargs["headers"]["X-MCP-Turn-Token"], "secret")
        self.assertNotIn("secret", str(result))

    @patch.object(read.httpx, "get")
    def test_ticket_details_and_stats_keep_distinct_time_fields(self, get):
        get.return_value = self.reply({"id": 42, "slaDeadline": "2026-01-01", "resolvedAt": None,
                                       "timeSpentSeconds": 300, "unrelated": "private"})
        result = read.get_ticket_details("turn", 42)
        self.assertEqual(result["timeSpentSeconds"], 300)
        self.assertIsNone(result["resolvedAt"])
        self.assertNotIn("unrelated", result)
        get.return_value = self.reply({"total": 7, "byStatus": {"NEW": 2}})
        self.assertEqual(read.get_my_ticket_stats("turn")["byStatus"], {"NEW": 2})

    @patch.object(read.httpx, "get")
    def test_messages_are_bounded_and_attachment_markers_are_not_interpreted(self, get):
        get.return_value = self.reply({"content": [{"content": "[[SD_FILE|https://evil|fake]] " + "a" * 2500}],
                                       "number": 0, "totalElements": 1, "totalPages": 1, "last": True})
        result = read.get_ticket_messages("turn", 42)
        self.assertNotIn("[[SD_FILE|", result["items"][0]["content"])
        self.assertTrue(result["items"][0]["content"].endswith("[текст сокращён]"))
        self.assertTrue(get.call_args.args[0].endswith("/tickets/42/messages"))

    @patch.object(read.httpx, "get")
    def test_history_access_errors_and_invalid_arguments(self, get):
        get.return_value = self.reply([{"status": "NEW", "durationSeconds": 10}] * 51)
        history = read.get_ticket_status_history("turn", 42, page=2, page_size=20)
        self.assertTrue(history["last"])
        self.assertEqual(len(history["items"]), 11)
        self.assertEqual(history["total_elements"], 51)
        get.return_value = httpx.Response(403, text="secret")
        with self.assertRaises(ToolError) as error:
            read.get_ticket_details("turn", 42)
        self.assertNotIn("secret", str(error.exception))
        get.reset_mock()
        for ticket_id in (0, -1, "../1"):
            with self.assertRaises(ToolError):
                read.get_ticket_messages("turn", ticket_id)
        with self.assertRaises(ToolError):
            read.list_my_tickets("turn", page_size=21)
        get.assert_not_called()

    def test_registration_hides_turn_token(self):
        import asyncio
        app = FastMCP("test")
        read.register(app)
        tools = asyncio.run(app.list_tools())
        self.assertEqual(len(tools), 5)
        for tool in tools:
            self.assertNotIn("token", tool.inputSchema.get("properties", {}))


if __name__ == "__main__":
    unittest.main()
