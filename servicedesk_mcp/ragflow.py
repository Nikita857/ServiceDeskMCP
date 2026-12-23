"""RAGFlow 1.1 tools for authenticated ServiceDesk turns."""
import asyncio
import hashlib
import json
import os
import re
from collections import OrderedDict
from time import monotonic

from mcp.types import ToolAnnotations

from .ragflow_client import Client, Missing, check, identifier, safe_text


def rows(data, key):
    check(isinstance(data, dict) or key == "datasets")
    values = data.get(key) if isinstance(data, dict) else data
    check(isinstance(values, list) and all(isinstance(v, dict) for v in values))
    return values


def paging(page, page_size):
    check(1 <= page <= 10000 and 1 <= page_size <= 20, "Проверьте страницу и размер (1–20).")
    return {"page": page, "page_size": page_size}


def metadata(item):
    value = item.get("meta_fields") or item.get("metadata") or item.get("meta_data") or {}
    if not isinstance(value, dict):
        return {}
    return {safe_text(k)[:80]: safe_text(v)[:256] for k, v in list(value.items())[:20]
            if not re.search("secret|password|token|api.key", k, re.I)}


def document(item, ds):
    check(item.get("dataset_id", ds) == ds and isinstance(item.get("name"), str))
    return dict(dataset_id=ds, document_id=identifier(item.get("id")), name=safe_text(item["name"]),
                size=item.get("size"), type=item.get("suffix") or item.get("type"),
                metadata=metadata(item))


def chunk(item, doc):
    ds, did = doc["dataset_id"], doc["document_id"]
    check(item.get("dataset_id", ds) == ds and item.get("document_id", item.get("doc_id", did)) == did)
    pos = item.get("positions") or item.get("position_int") or []
    check(isinstance(pos, list))
    if pos and isinstance(pos[0], (int, float)):
        pos = [pos[i:i+5] for i in range(0, len(pos), 5)]
    boxes = [b for b in pos if isinstance(b, list) and len(b) == 5
             and all(type(n) in (int, float) and 0 <= n < 1e8 for n in b)]
    pages = sorted({int(b[0]) for b in boxes if b[0] >= 1 and b[0] == int(b[0])
                    and b[1] < b[2] and b[3] < b[4] and doc["name"].lower().endswith(".pdf")})
    content = item.get("content", item.get("content_with_weight"))
    check(isinstance(content, str))
    image_id = item.get("image_id") or item.get("img_id") or None
    check(image_id is None or isinstance(image_id, str))
    return dict(chunk_id=identifier(item.get("id") or item.get("chunk_id")),
                content=safe_text(content)[:4000], truncated=len(content) > 4000,
                dataset_id=ds, document_id=did, document_name=doc["name"],
                document_metadata=doc["metadata"], positions=boxes, pages=pages,
                image_id=safe_text(image_id) if image_id else None,
                **{k: item.get(k) for k in ("similarity", "vector_similarity", "term_similarity")})


def register(mcp):
    base = (os.getenv("RAGFLOW_BASE_URL") or os.getenv("RAGFLOW_URL", "")).strip()
    key = os.getenv("RAGFLOW_API_KEY", "").strip()
    shared = [v.strip() for v in os.getenv("RAGFLOW_SHARED_DATASET_IDS", "").split(",") if v.strip()]
    if not (base and key):
        return
    grants = json.loads(os.getenv("RAGFLOW_USER_DATASETS") or "{}")
    if not (shared or grants):
        return
    check(isinstance(grants, dict) and all(isinstance(v, list) for v in grants.values()))
    client = Client(base, key)
    attachments = OrderedDict()
    locks = [asyncio.Lock() for _ in range(16)]
    rerankers = os.getenv("RAGFLOW_LOCAL_RERANK_IDS", "").split(",")

    def current():
        turn = mcp.get_context().request_context.request.state.turn
        check(turn and turn.user_id > 0 and turn.conversation_id > 0, "Требуется авторизация.")
        return turn

    def allowed():
        ids = shared + grants.get(str(current().user_id), [])
        return list(dict.fromkeys(identifier(v) for v in ids))

    def authorize(ds):
        check(identifier(ds) in allowed(), "Нет доступа к базе знаний.")

    async def get_doc(ds, did):
        authorize(ds)
        data = await client.request(f"datasets/{ds}/documents", {"id": identifier(did), "page_size": 1})
        for d in rows(data, "docs"):
            if d.get("id") == did:
                return document(d, ds)
        raise Missing("Документ недоступен.")

    async def attach(ds, did, image, path, name, fallback=None, box=None):
        turn = current()
        token_hash = hashlib.sha256(turn.token.encode()).digest()
        cache_key = (turn.user_id, turn.conversation_id, token_hash, ds, did, image, tuple(box or []))
        async with locks[hash(cache_key) % len(locks)]:
            while attachments and next(iter(attachments.values()))[0] < monotonic():
                attachments.popitem(last=False)
            if cache_key in attachments:
                return attachments[cache_key][1]
            file = await client.attach(turn, path, name, fallback, box)
            result = dict(dataset_id=ds, document_id=did, image_id=image, **file)
            attachments[cache_key] = monotonic() + 60, result
            if len(attachments) > 128:
                attachments.popitem(last=False)
            return result

    read = ToolAnnotations(readOnlyHint=True)

    @mcp.tool(annotations=read)
    async def ragflow_list_datasets() -> dict:
        """Доступные пользователю базы знаний."""
        async def one(ds):
            data = await client.request("datasets", {"id": ds})
            for d in rows(data, "datasets"):
                if d.get("id") == ds:
                    return dict(dataset_id=ds, name=safe_text(d.get("name")),
                                description=safe_text(d.get("description"))[:500],
                                document_count=d.get("document_count", d.get("doc_num", d.get("doc_count"))),
                                metadata=metadata(d))
        values = await asyncio.gather(*(one(ds) for ds in allowed()))
        return {"datasets": [v for v in values if v]}

    @mcp.tool(annotations=read)
    async def ragflow_list_documents(dataset_id: str, name: str = "", page: int = 1,
                                     page_size: int = 10, file_type: str = "", document_id: str = "") -> dict:
        """Поиск по названию, расширению (pdf, docx и др.) или ID."""
        authorize(dataset_id)
        params = paging(page, page_size)
        check(len(name) <= 256)
        if name:
            params["keywords"] = name
        if file_type:
            params["suffix"] = identifier(file_type.lstrip(".").lower())
        if document_id:
            params["id"] = identifier(document_id)
        data = await client.request(f"datasets/{dataset_id}/documents", params)
        docs = {d.get("id"): document(d, dataset_id) for d in rows(data, "docs")
                if not document_id or d.get("id") == document_id}
        return {"documents": list(docs.values())[:page_size], "total": data.get("total"), "page": page}

    @mcp.tool(annotations=read)
    async def ragflow_search(question: str, dataset_ids: list[str] | None = None,
                             document_ids: list[str] | None = None, similarity_threshold: float = .2,
                             keywords_similarity_weight: float = .3, page: int = 1, page_size: int = 5,
                             knn_top_k: int = 1024, rerank_id: str | None = None) -> dict:
        """Поиск по технической документации. Сохрани ID для получения файлов и соседних чанков."""
        scope = allowed()
        ids = list(dict.fromkeys(scope if dataset_ids is None else dataset_ids))
        check(ids and all(ds in scope for ds in ids), "Нет доступа к базе знаний.")
        check(0 < len(question.strip()) <= 2000 and 0 <= similarity_threshold <= 1
              and 0 <= keywords_similarity_weight <= 1 and 1 <= knn_top_k <= 4096,
              "Проверьте параметры поиска.")
        body = dict(question=question.strip(), dataset_ids=ids, similarity_threshold=similarity_threshold,
                    keywords_similarity_weight=keywords_similarity_weight, knn_top_k=knn_top_k,
                    **paging(page, page_size))
        docs = {}
        if document_ids is not None:
            check(1 <= len(document_ids) <= 20 and len(ids) <= 10)
            for did in dict.fromkeys(document_ids):
                for ds in ids:
                    try:
                        docs[ds, did] = await get_doc(ds, did)
                        break
                    except Missing:
                        continue
                else:
                    raise Missing("Документ недоступен.")
            body["document_ids"] = list(dict.fromkeys(document_ids))
        if rerank_id:
            check(rerank_id in rerankers, "Разрешены только настроенные локальные реранкеры.")
            body["rerank_id"] = rerank_id
        data = await client.request("retrieval", body=body)
        hits = rows(data, "chunks")[:page_size]
        pairs = []
        for hit in hits:
            pair = (identifier(hit.get("dataset_id")), identifier(hit.get("document_id")))
            check(pair[0] in ids and (not document_ids or pair in docs))
            pairs.append(pair)
        missing = list(dict.fromkeys(pair for pair in pairs if pair not in docs))
        docs.update(zip(missing, await asyncio.gather(*(get_doc(*pair) for pair in missing))))
        results = {}
        for hit, pair in zip(hits, pairs):
            value = chunk(hit, docs[pair])
            results[pair, value["chunk_id"]] = value
        return {"chunks": list(results.values()), "total": data.get("total"), "page": page}

    @mcp.tool(annotations=read)
    async def search_ragflow(query: str, limit: int = 5) -> dict:
        """Совместимость со старыми клиентами. Для новых запросов используй ragflow_search."""
        check(1 <= limit <= 10)
        data = await ragflow_search(query, page_size=limit)
        return {"results": [dict(text=c["content"], document=c["document_name"],
                                 document_id=c["document_id"], chunk_id=c["chunk_id"]) for c in data["chunks"]]}

    @mcp.tool(annotations=read)
    async def ragflow_get_chunk(dataset_id: str, document_id: str, chunk_id: str) -> dict:
        """Фрагмент и координаты источника по точным ID."""
        doc = await get_doc(dataset_id, document_id)
        path = f"datasets/{dataset_id}/documents/{document_id}/chunks/{identifier(chunk_id)}"
        item = await client.request(path)
        check(isinstance(item, dict))
        value = chunk(item, doc)
        check(value["chunk_id"] == chunk_id)
        return value

    @mcp.tool(annotations=read)
    async def ragflow_list_document_chunks(dataset_id: str, document_id: str, page: int = 1,
                                            page_size: int = 5, keywords: str = "") -> dict:
        """Последовательные фрагменты документа. Для соседнего контекста листай без keywords."""
        doc = await get_doc(dataset_id, document_id)
        params = paging(page, page_size)
        check(len(keywords) <= 256)
        if keywords:
            params["keywords"] = keywords
        data = await client.request(f"datasets/{dataset_id}/documents/{document_id}/chunks", params)
        return {"chunks": [chunk(c, doc) for c in rows(data, "chunks")[:page_size]],
                "page": page, "total": data.get("total")}

    @mcp.tool()
    async def ragflow_download_document(dataset_id: str, document_id: str) -> dict:
        """Прикрепить оригинальный файл целиком. Вызывай, когда пользователь просит PDF, файл или документ целиком. dataset_id и document_id бери из поиска или списка документов."""
        doc = await get_doc(dataset_id, document_id)
        return await attach(dataset_id, document_id, None,
                            f"datasets/{dataset_id}/documents/{document_id}", doc["name"])

    async def image_source(dataset_id, document_id, chunk_id, image_id, position_index):
        source = await ragflow_get_chunk(dataset_id, document_id, chunk_id)
        if position_index is not None:
            check(not image_id and 0 <= position_index < len(source["positions"]),
                  "Выберите одну область из positions без image_id.")
            box = source["positions"][position_index]
            check(box[0] in source["pages"], "Нет подтверждённой страницы PDF.")
            return f"datasets/{dataset_id}/documents/{document_id}", source["document_name"], None, box
        check(image_id and source["image_id"] == image_id, "У фрагмента нет такого изображения.")
        check(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,255}", image_id) and ".." not in image_id)
        return (f"documents/{document_id}/images/{image_id}", "",
                f"documents/images/{image_id}", None)

    @mcp.tool(annotations=read)
    async def ragflow_inspect_image(dataset_id: str, document_id: str, chunk_id: str,
                                    image_id: str = "", position_index: int | None = None) -> dict:
        """Посмотреть одно найденное изображение или область PDF локальной vision-моделью, не отправляя в чат. После проверки прикрепи подходящее через ragflow_get_image."""
        path, name, fallback, box = await image_source(dataset_id, document_id, chunk_id, image_id, position_index)
        data = await client.preview(path, name, fallback, box)
        return {"image_base64": data, "mime_type": "image/jpeg"}

    @mcp.tool()
    async def ragflow_get_image(dataset_id: str, document_id: str, chunk_id: str,
                                image_id: str = "", position_index: int | None = None) -> dict:
        """Прикрепить изображение по image_id или вырезку PDF по индексу positions с нуля. Это не полный документ. Для оригинального файла используй ragflow_download_document."""
        path, name, fallback, box = await image_source(dataset_id, document_id, chunk_id, image_id, position_index)
        result = await attach(dataset_id, document_id, image_id or None,
                              path, name, fallback, box)
        return dict(result, chunk_id=chunk_id, **({"position": box} if box else {}))

    return client
