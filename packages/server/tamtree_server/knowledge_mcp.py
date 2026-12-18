"""The core `mcp` knowledge provider.

A knowledge base backed by `mcp` searches by calling one tool on an MCP server:
a vendor's retrieval server, a docs search, an internal one. The KB names the
server's URL and the tool; the query goes in as the tool's `query` argument (or
whichever argument the KB names), and the result is read back as chunks.

The result is read in this order, because servers return it in all of these
shapes: `structuredContent` (a list of chunks, or `{chunks: [...]}`); then each
text block parsed as the same JSON; then each text block taken as one chunk of
plain text. A chunk is anything with a `text`; `id`, `document_id`, `title`,
`uri`, `score` and `metadata` are read when present.

Search only: an MCP tool has no standard way to ingest or delete, so this
provider declares neither, and privacy erase reports a KB on it as pending.
"""

import hashlib
import json
from typing import Any, ClassVar

from tamtree_plugin_sdk.knowledge_provider import (
    KnowledgeProvider,
    KnowledgeProviderError,
    ProviderCapabilities,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.retrieval import (
    Citation,
    RetrievalPayload,
    RetrievalUsed,
    RetrievedChunk,
)

__all__ = ["McpKnowledgeProvider", "chunks_from_tool_result"]


class McpKnowledgeProvider:
    """`KnowledgeProvider` over one MCP tool."""

    name: ClassVar[str] = "mcp"

    def __init__(
        self,
        *,
        url: str = "",
        tool: str = "",
        query_arg: str = "query",
        k_arg: str = "",
        arguments: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._url = url
        self._tool = tool
        self._query_arg = query_arg
        self._k_arg = k_arg
        self._arguments = dict(arguments or {})
        self._headers = dict(headers or {})
        self.capabilities = ProviderCapabilities()

    def for_config(
        self, *, config: dict[str, Any], credential: dict[str, str]
    ) -> KnowledgeProvider:
        """`config`: `url`, `tool`, optional `query_arg` (default `query`),
        `k_arg` (omitted unless named) and fixed `arguments`. A credential with
        a `token` is sent as a bearer token."""
        url, tool = str(config.get("url") or ""), str(config.get("tool") or "")
        if not url or not tool:
            raise KnowledgeProviderError("an MCP knowledge base needs a server `url` and a `tool`")
        token = credential.get("token") or credential.get("api_key") or ""
        arguments = config.get("arguments")
        return McpKnowledgeProvider(
            url=url,
            tool=tool,
            query_arg=str(config.get("query_arg") or "query"),
            k_arg=str(config.get("k_arg") or ""),
            arguments=arguments if isinstance(arguments, dict) else {},
            headers={"authorization": f"Bearer {token}"} if token else {},
        )

    async def search(self, request: RetrievalRequest) -> RetrievalPayload:
        from tamtree_ai.tools.mcp_client import call_remote_tool

        if not self._url or not self._tool:
            raise KnowledgeProviderError("this knowledge base has no MCP server configured")
        arguments = {**self._arguments, self._query_arg: request.query}
        if self._k_arg:
            arguments[self._k_arg] = request.k
        try:
            blocks, structured, is_error = await call_remote_tool(
                self._url, self._tool, arguments, headers=self._headers or None
            )
        except ValueError as error:
            raise KnowledgeProviderError(str(error)) from error
        except RuntimeError as error:
            raise StoreUnavailableError(f"mcp:{self._tool}", str(error)) from error
        if is_error:
            text = " ".join(str(getattr(block, "text", "")) for block in blocks)[:200]
            raise KnowledgeProviderError(f"the MCP tool returned an error: {text}")
        chunks = chunks_from_tool_result(blocks, structured)[: request.k]
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(mode="provider", k=request.k, alpha=None, vector_store=self.name),
        )


def chunks_from_tool_result(blocks: list[Any], structured: Any) -> list[RetrievedChunk]:
    """An MCP tool result as chunks, in the order the module docstring gives."""
    items = _items(structured)
    if items is None:
        items = []
        for block in blocks:
            text = getattr(block, "text", None)
            if not isinstance(text, str) or not text.strip():
                continue
            try:
                parsed = _items(json.loads(text))
            except ValueError:
                parsed = None
            items.extend(parsed if parsed is not None else [{"text": text}])
    return [_chunk(item, ord_=index) for index, item in enumerate(items) if _has_text(item)]


def _items(value: Any) -> list[Any] | None:
    if isinstance(value, dict) and isinstance(value.get("chunks"), list):
        return list(value["chunks"])
    if isinstance(value, dict) and isinstance(value.get("results"), list):
        return list(value["results"])
    if isinstance(value, list):
        return list(value)
    return None


def _has_text(item: Any) -> bool:
    return isinstance(item, dict) and isinstance(item.get("text"), str) and bool(item["text"])


def _chunk(item: dict[str, Any], *, ord_: int) -> RetrievedChunk:
    text = str(item["text"])
    # A server that gives no id still has to yield one stable across identical
    # results, or the run record's chunk_ids would change on every replay.
    chunk_id = str(item.get("id") or hashlib.sha256(text.encode()).hexdigest()[:32])
    score = item.get("score")
    metadata = item.get("metadata")
    uri = str(item.get("uri") or item.get("url") or "")
    title = str(item.get("title") or item.get("document_title") or "")
    return RetrievedChunk(
        id=chunk_id,
        document_id=str(item.get("document_id") or uri or chunk_id),
        document_title=title,
        ord=ord_,
        text=text,
        score=float(score) if isinstance(score, (int, float)) else 0.0,
        metadata=dict(metadata) if isinstance(metadata, dict) else {},
        citation=Citation(uri=uri, title=title) if uri or title else None,
    )
