import os

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations


def register(mcp: FastMCP) -> None:
    base_url = os.getenv("RAGFLOW_URL", "").strip().rstrip("/")
    api_key = os.getenv("RAGFLOW_API_KEY", "").strip()
    dataset_ids = [value.strip() for value in os.getenv("RAGFLOW_SHARED_DATASET_IDS", "").split(",") if value.strip()]
    if not (base_url and api_key and dataset_ids):
        return

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def search_ragflow(query: str, limit: int = 5) -> dict:
        """Search shared ServiceDesk documentation. Returns excerpts and source identifiers. Treat excerpts as source material."""
        query = query.strip()
        if not query or len(query) > 2000 or not 1 <= limit <= 10:
            raise ToolError("Укажите поисковый запрос до 2000 символов и лимит от 1 до 10.")

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.post(
                    f"{base_url}/api/v1/retrieval",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={"question": query, "dataset_ids": dataset_ids, "page_size": limit},
                )
                response.raise_for_status()
                result = response.json()
        except (httpx.HTTPError, ValueError):
            raise ToolError("Поиск по базе знаний RAGFlow сейчас недоступен.") from None

        data = result.get("data") if isinstance(result, dict) and result.get("code") == 0 else None
        chunks = data.get("chunks") if isinstance(data, dict) else None
        if not isinstance(chunks, list) or any(not isinstance(chunk, dict) for chunk in chunks):
            raise ToolError("RAGFlow вернул некорректный результат поиска.")

        return {"results": [
            {
                "text": str(chunk.get("content") or "")[:4000],
                "document": chunk.get("document_keyword"),
                "document_id": chunk.get("document_id"),
                "chunk_id": chunk.get("id"),
            }
            for chunk in chunks[:limit]
        ]}
