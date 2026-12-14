"""A knowledge service over a JSON file, speaking Tamtree's knowledge HTTP contract.

The reference implementation of `schemas/knowledge-http.yaml`, and the
local stand-in for any cloud-only knowledge provider: point a knowledge base on
the core `http` provider at it and develop against it with no cloud account.

    uvicorn app:app --port 8088
    docker build -t kb-mock . && docker run -p 8088:8088 kb-mock   # or in Docker

Configuration (all optional):

- `KNOWLEDGE_MOCK_FILE` — where documents are kept (default `./data.json`).
- `KNOWLEDGE_MOCK_TOKEN` — require `Authorization: Bearer <token>`.
- `KNOWLEDGE_MOCK_SIGNING_SECRET` — require a valid Standard Webhooks signature.

Search is term overlap, not a real ranker: this exists to exercise the contract,
not to be good at retrieval. Documents are split into paragraphs, one chunk each.
Every read and write is scoped by `(workspace_id, kb_id)`, as the contract asks.

Standalone on purpose: it imports nothing from Tamtree, so it is also a template
for a service someone writes in front of their own store.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response

_WORD = re.compile(r"\w+")
_TOLERANCE_S = 300


class Store:
    """Documents in one JSON file: `{"<ws>/<kb>": {"<document_id>": {...}}}`."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, dict[str, Any]]] = (
            json.loads(path.read_text()) if path.exists() else {}
        )

    def documents(self, ws: str, kb: str) -> dict[str, dict[str, Any]]:
        return self._data.get(f"{ws}/{kb}", {})

    def put(self, ws: str, kb: str, doc: dict[str, Any]) -> int:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", doc["text"]) if p.strip()]
        doc_id = doc["document_id"]
        record = {
            "title": doc.get("title", ""),
            "uri": doc.get("uri", ""),
            "metadata": doc.get("metadata", {}),
            "chunks": [
                {"id": f"{doc_id}:{i}", "ord": i, "text": text} for i, text in enumerate(paragraphs)
            ],
        }
        with self._lock:
            self._data.setdefault(f"{ws}/{kb}", {})[doc_id] = record
            self._save()
        return len(paragraphs)

    def delete(self, ws: str, kb: str, doc_id: str) -> None:
        with self._lock:
            self._data.get(f"{ws}/{kb}", {}).pop(doc_id, None)
            self._save()

    def _save(self) -> None:
        self._path.write_text(json.dumps(self._data, indent=2))


def _terms(text: str) -> set[str]:
    return {word.lower() for word in _WORD.findall(text)}


def create_app(path: Path | None = None) -> FastAPI:  # noqa: C901
    store = Store(path or Path(os.environ.get("KNOWLEDGE_MOCK_FILE", "data.json")))
    token = os.environ.get("KNOWLEDGE_MOCK_TOKEN", "")
    secret = os.environ.get("KNOWLEDGE_MOCK_SIGNING_SECRET", "")
    app = FastAPI(title="Knowledge HTTP mock")

    @app.middleware("http")
    async def authenticate(request: Request, call_next: Any) -> Response:
        if token and request.headers.get("authorization") != f"Bearer {token}":
            return Response('{"error": "bad token"}', status_code=401)
        if secret and not _signature_ok(secret, request.headers, await request.body()):
            return Response('{"error": "bad signature"}', status_code=401)
        return await call_next(request)

    @app.post("/search")
    async def search(body: dict[str, Any]) -> dict[str, Any]:
        wanted = _terms(" ".join([body.get("query", ""), *body.get("variants", [])]))
        filters = body.get("filters") or {}
        threshold = body.get("threshold")
        k = min(int(body.get("k") or 5), 50)
        hits: list[tuple[float, dict[str, Any]]] = []
        for doc_id, doc in store.documents(body["workspace_id"], body["kb_id"]).items():
            if any(doc["metadata"].get(key) != value for key, value in filters.items()):
                continue
            for chunk in doc["chunks"]:
                overlap = len(wanted & _terms(chunk["text"]))
                score = overlap / max(len(wanted), 1)
                if overlap and (threshold is None or score >= threshold):
                    hits.append(
                        (
                            score,
                            {
                                **chunk,
                                "document_id": doc_id,
                                "document_title": doc["title"],
                                "score": score,
                                "metadata": doc["metadata"],
                                "citation": {"uri": doc["uri"], "title": doc["title"]},
                            },
                        )
                    )
        hits.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        return {"chunks": [hit for _, hit in hits[:k]]}

    @app.post("/documents")
    async def ingest(body: dict[str, Any]) -> dict[str, Any]:
        results = []
        for doc in body["documents"]:
            try:
                text = base64.b64decode(doc["content_base64"]).decode("utf-8")
            except (ValueError, UnicodeDecodeError) as error:
                results.append({"document_id": doc["document_id"], "error": str(error)})
                continue
            count = store.put(body["workspace_id"], body["kb_id"], {**doc, "text": text})
            results.append(
                {
                    "document_id": doc["document_id"],
                    "provider_doc_id": doc["document_id"],
                    "chunk_count": count,
                }
            )
        return {"results": results}

    @app.delete("/documents/{document_id}", status_code=204)
    async def delete(document_id: str, workspace_id: str, kb_id: str) -> Response:
        store.delete(workspace_id, kb_id, document_id)
        return Response(status_code=204)

    @app.get("/capabilities")
    async def capabilities() -> dict[str, bool]:
        return {"filters": True, "ingest": True}

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "detail": "knowledge HTTP mock"}

    @app.exception_handler(KeyError)
    async def missing(_request: Request, error: KeyError) -> Response:
        return Response(json.dumps({"error": f"missing field {error}"}), status_code=422)

    return app


def _signature_ok(secret: str, headers: Any, body: bytes) -> bool:
    """Standard Webhooks: HMAC-SHA256 over `id.timestamp.body`, key = base64 of
    the secret after `whsec_`, compared against each `v1,` entry."""
    msg_id, stamp = headers.get("webhook-id", ""), headers.get("webhook-timestamp", "")
    if not msg_id or not stamp.isdigit() or abs(time.time() - int(stamp)) > _TOLERANCE_S:
        return False
    key = base64.b64decode(secret.removeprefix("whsec_"))
    expected = base64.b64encode(
        hmac.new(key, f"{msg_id}.{stamp}.".encode() + body, hashlib.sha256).digest()
    ).decode()
    offered = [
        entry.split(",", 1)[1]
        for entry in headers.get("webhook-signature", "").split()
        if entry.startswith("v1,")
    ]
    return any(hmac.compare_digest(expected, candidate) for candidate in offered)


app = create_app()
