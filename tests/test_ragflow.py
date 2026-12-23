import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from PIL import Image

from servicedesk_mcp import ragflow, ragflow_client
from servicedesk_mcp.introspection import Turn
from servicedesk_mcp.server import build_app


class RagflowHttpTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_catalog_and_call(self):
        with patch.dict(os.environ, dict(RAGFLOW_BASE_URL="http://rag.test", RAGFLOW_API_KEY="private-key",
                                        RAGFLOW_SHARED_DATASET_IDS="kb", RAGFLOW_USER_DATASETS="")):
            app = build_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8001",
            headers={"Accept": "application/json, text/event-stream"},
        ) as http:
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            catalog = (await http.post("/mcp", json=request)).json()["result"]["tools"]
            self.assertEqual(len([t for t in catalog if t["name"].startswith("ragflow_")]), 8)
            names = {t["name"] for t in catalog}
            self.assertTrue({"create_ticket", "list_users", "fill_document", "get_current_date",
                             "list_my_tickets", "get_my_ticket_stats", "get_ticket_details",
                             "get_ticket_messages", "get_ticket_status_history"} <= names)
            self.assertTrue(names.isdisjoint({"list_instructions", "search_instructions", "read_instruction",
                                             "list_instruction_images", "get_instruction_image", "get_page_screenshot",
                                             "convert_pdf_to_images", "extract_pdf_images", "ocr_instruction",
                                             "list_videos", "transcribe_video"}))
            request.update(method="tools/call", params={"name": "ragflow_list_datasets", "arguments": {}})
            self.assertEqual((await http.post("/mcp", json=request)).status_code, 401)
            with patch("servicedesk_mcp.auth_middleware.introspect", return_value=Turn(7, 8, "turn")), \
                    patch.object(ragflow.Client, "request", return_value=[{"id": "kb", "name": "Manuals"}]):
                response = await http.post("/mcp", json=request, headers={"Authorization": "Bearer turn"})
            result = response.json()["result"]
            self.assertFalse(result["isError"])
            self.assertIn("Manuals", str(result))
            self.assertNotIn("private-key", response.text)


class RagflowTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.server = FastMCP("test")
        self.turn = Turn(7, 8, "test-turn")
        context = SimpleNamespace(request_context=SimpleNamespace(
            request=SimpleNamespace(state=SimpleNamespace(turn=self.turn))))
        self.server.get_context = lambda: context
        with patch.dict(os.environ, dict(RAGFLOW_BASE_URL="http://rag.test", RAGFLOW_API_KEY="private-key",
                                        RAGFLOW_SHARED_DATASET_IDS="", RAGFLOW_USER_DATASETS='{"7":["kb"]}')):
            self.client = ragflow.register(self.server)
        await self.client.http.aclose()
        self.client.http = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.client.http.aclose)
        auth = patch.object(ragflow_client, "resolve_auth",
                            return_value=(SimpleNamespace(headers={"X-Test": "ok"}), None))
        auth.start()
        self.addCleanup(auth.stop)
        self.doc = dict(dataset_id="kb", document_id="d")
        self.hit = dict(id="c", content="насос", image_id="kb-i.png", positions=[[3, 1, 2, 4, 8]], **self.doc)
        self.binary = b"%PDF-1.4\n%%EOF"
        self.failure = None

    def respond(self, req):
        path = req.url.path
        self.calls.append(req)
        if path.endswith("generated-from-template"):
            self.assertNotIn("authorization", req.headers)
            self.assertEqual(req.headers["x-test"], "ok")
            self.assertIn(b'name="conversationId"\r\n\r\n8', req.content)
            if getattr(self, "crop", False):
                image = Image.open(io.BytesIO(req.content[req.content.index(b"\x89PNG"):]))
                self.assertEqual(image.size, (100, 80))
            else:
                self.assertIn(self.binary, req.content)
            return httpx.Response(201, json={"data": {"downloadUrl": "https://store.test/file?sig=abc"}})
        self.assertEqual(req.headers["authorization"], "Bearer private-key")
        self.assertEqual(req.url.host, "rag.test")
        if self.failure:
            return self.failure
        if path == "/api/v1/datasets":
            data = [{"id": "kb", "name": "База", "document_count": 1}, {"id": "other"}]
        elif path.endswith("/kb/documents"):
            data = {"docs": [{"id": "d", "name": "План.pdf", "meta_fields": {"model": "M"}}], "total": 1}
        elif path.endswith("/retrieval") or path.endswith("/chunks"):
            data = {"chunks": [self.hit], "total": 1}
        elif path.endswith("/chunks/c"):
            data = {"id": "c", "doc_id": "d", "img_id": self.hit["image_id"],
                    "position_int": self.hit["positions"], "content_with_weight": "насос"}
        elif path.endswith("/documents/d") or "/images/" in path:
            if getattr(self, "fallback", False) and "/d/images/" in path:
                return httpx.Response(404)
            return httpx.Response(200, content=self.binary, headers={"content-type": "application/octet-stream"})
        else:
            self.fail(path)
        return httpx.Response(200, json={"data": data, "code": 0})

    async def call(self, tool, **args):
        result = await self.server.call_tool("ragflow_" + tool, args)
        self.assertNotIn("private-key", str(result))
        return result[1] if isinstance(result, tuple) else json.loads(result[0].text)

    async def test_catalog(self):
        result = await self.call("list_datasets")
        self.assertEqual([d["dataset_id"] for d in result["datasets"]], ["kb"])
        docs = await self.call("list_documents", name="План", file_type="pdf", **self.doc)
        self.assertEqual(docs["documents"][0]["metadata"], {"model": "M"})
        self.assertEqual(self.calls[-1].url.params["suffix"], "pdf")
        self.assertEqual(self.calls[-1].url.params["keywords"], "План")

    async def test_search(self):
        result = await self.call("search", question="насос", document_ids=["d"], keywords_similarity_weight=0)
        self.assertEqual(result["chunks"][0]["pages"], [3])
        self.assertEqual(result["chunks"][0]["image_id"], "kb-i.png")
        self.assertEqual(json.loads(self.calls[-1].content)["keywords_similarity_weight"], 0)
        self.assertIn("План.pdf", str(await self.server.call_tool("search_ragflow", {"query": "насос"})))

    async def test_chunks(self):
        self.hit["positions"] = [""]
        result = await self.call("get_chunk", chunk_id="c", **self.doc)
        self.assertEqual(result["pages"], [])
        result = await self.call("list_document_chunks", page=2, keywords="насос", **self.doc)
        self.assertEqual(result["chunks"][0]["content"], "насос")

    async def test_pdf(self):
        result = await self.call("download_document", **self.doc)
        self.assertEqual(result["mime_type"], "application/pdf")
        self.assertIn("[[SD_FILE|https://", result["attachment"])
        self.assertNotIn("%PDF", str(result))
        await self.call("download_document", **self.doc)
        self.assertEqual(sum(r.method == "POST" for r in self.calls), 1)

    async def test_pdf_larger_than_twenty_mib_is_attached(self):
        self.binary = b"%PDF-" + b"x" * (20 * 1024 * 1024) + b"\n%%EOF"
        result = await self.call("download_document", **self.doc)
        self.assertEqual(result["size"], len(self.binary))
        self.assertIn("[[SD_FILE|https://", result["attachment"])

    async def test_image(self):
        buf = io.BytesIO()
        Image.new("RGB", (2, 2)).save(buf, "PNG")
        self.binary = buf.getvalue()
        self.fallback = True
        result = await self.call("get_image", image_id="kb-i.png", chunk_id="c", **self.doc)
        self.assertEqual(result["mime_type"], "image/png")
        self.assertEqual(self.calls[-2].url.path, "/api/v1/documents/images/kb-i.png")

    async def test_missing_image(self):
        self.hit["image_id"] = ""
        with self.assertRaises(ToolError):
            await self.call("get_image", image_id="other", chunk_id="c", **self.doc)
        self.assertFalse(any("/images/" in r.url.path for r in self.calls))

    async def test_scope(self):
        for ds, did in [("other", "d"), ("kb", "../bad")]:
            with self.assertRaises(ToolError):
                await self.call("download_document", dataset_id=ds, document_id=did)
        self.assertEqual(self.calls, [])

    async def test_error(self):
        self.failure = httpx.Response(200, json={"code": 1, "message": "private-key"})
        with self.assertRaises(ToolError) as error:
            await self.call("search", question="q")
        self.assertNotIn("private-key", str(error.exception))

    async def test_http_auth_error(self):
        self.failure = httpx.Response(403, text="private-key")
        with self.assertRaises(ToolError) as error:
            await self.call("list_datasets")
        self.assertNotIn("private-key", str(error.exception))
        self.assertEqual(len(self.calls), 1)

    async def test_empty_and_retry(self):
        responses = [httpx.Response(503), httpx.Response(200, json={"code": 0, "data": {"chunks": []}})]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: responses.pop(0))) as http:
            with patch.object(self.client, "http", http):
                self.assertEqual((await self.call("search", question="q"))["chunks"], [])
        self.assertFalse(responses)

    async def test_foreign_document(self):
        with self.assertRaises(ToolError):
            await self.call("download_document", dataset_id="kb", document_id="foreign")
        self.assertEqual(len(self.calls), 1)

    async def test_image_primary(self):
        buf = io.BytesIO()
        Image.new("RGB", (1, 1)).save(buf, "JPEG")
        self.binary = buf.getvalue()
        result = await self.call("get_image", image_id="kb-i.png", chunk_id="c", **self.doc)
        self.assertEqual(result["mime_type"], "image/jpeg")
        self.assertEqual(self.calls[-2].url.path, "/api/v1/documents/d/images/kb-i.png")

    async def test_image_preview_does_not_upload_to_chat(self):
        import base64
        buf = io.BytesIO()
        Image.new("RGB", (20, 10), "red").save(buf, "PNG")
        self.binary = buf.getvalue()
        result = await self.call("inspect_image", image_id="kb-i.png", chunk_id="c", **self.doc)
        self.assertEqual(result["mime_type"], "image/jpeg")
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(result["image_base64"]))).size, (20, 10))
        self.assertFalse(any(r.method == "POST" for r in self.calls))

    async def test_preview_rejects_image_not_linked_to_chunk(self):
        with self.assertRaises(ToolError):
            await self.call("inspect_image", image_id="foreign-image", chunk_id="c", **self.doc)
        self.assertFalse(any("/images/" in r.url.path for r in self.calls))

    async def test_image_falls_back_when_ragflow_reports_missing_in_json(self):
        buf = io.BytesIO()
        Image.new("RGB", (1, 1)).save(buf, "PNG")
        self.binary = buf.getvalue()
        def missing_primary(req):
            if "/d/images/" in req.url.path:
                return httpx.Response(200, json={"code": 102, "message": "Image not found: unavailable"})
            return self.respond(req)
        async with httpx.AsyncClient(transport=httpx.MockTransport(missing_primary)) as http:
            with patch.object(self.client, "http", http):
                result = await self.call("get_image", image_id="kb-i.png", chunk_id="c", **self.doc)
        self.assertEqual(result["mime_type"], "image/png")
        self.assertTrue(any(r.url.path == "/api/v1/documents/images/kb-i.png" for r in self.calls))

    async def test_crop(self):
        self.crop = True
        self.hit.update(image_id="", positions=[[1, 10, 60, 20, 60]])
        buf = io.BytesIO()
        Image.new("RGB", (100, 100), "white").save(buf, "PDF", resolution=72)
        self.binary = buf.getvalue()
        result = await self.call("get_image", position_index=0, chunk_id="c", **self.doc)
        self.assertEqual(result["mime_type"], "image/png")
        self.assertIsNone(result["image_id"])

    async def test_fake_pdf_and_limit(self):
        self.binary = b'{"code":1}'
        with self.assertRaises(ToolError):
            await self.call("download_document", **self.doc)
        with patch.object(ragflow_client, "DOCUMENT_LIMIT", 3), self.assertRaises(ToolError):
            await self.call("download_document", **self.doc)
        self.assertFalse(any(r.method == "POST" for r in self.calls))

    async def test_download_network_failure_identifies_ragflow_without_exposing_secrets(self):
        def fail_download(req):
            if req.url.path.endswith("/documents/d"):
                raise httpx.ReadError("private-key", request=req)
            return self.respond(req)
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_download)) as http:
            with patch.object(self.client, "http", http), self.assertRaises(ToolError) as error:
                await self.call("download_document", **self.doc)
        self.assertIn("[SD_RAGFLOW_UNAVAILABLE]", str(error.exception))
        self.assertNotIn("private-key", str(error.exception))

    async def test_attachment_upload_failure_identifies_servicedesk_without_exposing_secrets(self):
        def fail_upload(req):
            if req.url.path.endswith("generated-from-template"):
                raise httpx.WriteError("private-key", request=req)
            return self.respond(req)
        async with httpx.AsyncClient(transport=httpx.MockTransport(fail_upload)) as http:
            with patch.object(self.client, "http", http), self.assertRaises(ToolError) as error:
                await self.call("download_document", **self.doc)
        self.assertIn("[SD_ATTACHMENT_UPLOAD_FAILED]", str(error.exception))
        self.assertNotIn("private-key", str(error.exception))
