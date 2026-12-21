"""Managed `memory.read` / `memory.write` native tools.

Native tools agents call to work with long-term memory explicitly, beyond the
automatic block-⑤ recall and post-conversation extraction: `memory.read(scope,
scope_key, query, k)` recalls durable facts by embedding similarity;
`memory.write(scope, scope_key, text, metadata)` stores one. Both resolve the
workspace's `MemoryStore` by name through the plugin registry (rule 4)
and embed with the workspace default model profile (no dedicated memory-embed
profile in v1 — the same known gap as the harness recall path). Reads and
embedding are best-effort: no profile or an empty embedding yields an empty
read / a text-only write, never a failure — a write must stay inspectable even
when it cannot be vector-recalled.
"""

import time
from typing import Any, Literal, cast

from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.extensions import MemoryRecord, MemoryStore
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

from tamtree_server.agents.memory_stores import UnknownMemoryStoreError, resolve_store

__all__ = ["MemoryReadRuntime", "MemoryWriteRuntime"]

ENTRYPOINT_READ = "memory.read"
ENTRYPOINT_WRITE = "memory.write"
_DEFAULT_K = 5
_MAX_K = 50
_SCOPES = frozenset({"user", "entity", "agent"})

_Scope = Literal["user", "entity", "agent"]


class _MemoryToolBase:
    """Shared plumbing for the two memory tool runtimes: store resolution via
    the registry (never a concrete import) and best-effort embedding with the
    workspace default profile."""

    def __init__(
        self, *, engine: AsyncEngine, registry: PluginRegistry, models: ModelResolver
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._models = models

    def _store(self) -> MemoryStore:
        """Resolve the workspace's memory store. An unregistered store
        is surfaced by the caller as a tool-level failure, not a crash."""
        return resolve_store(self._registry)

    async def _embed(self, workspace_id: str, text: str) -> tuple[list[float] | None, str]:
        """`(embedding, profile_name)` from the Embedding collection's head —
        `(None, "")` when there is no profile or the batch comes back empty.

        Not the workspace default: that is chat-only now, and asking a chat model
        to embed fails outright."""
        from tamtree_ai.providers.embeddings import embed_texts

        profile = await self._models.resolve_builtin(workspace_id, "embedding")
        if profile is None:
            return None, ""
        vectors = (await embed_texts(profile, [text])).vectors
        if not vectors:
            return None, str(profile.get("name") or "")
        return vectors[0], str(profile.get("name") or "")

    def _fail(self, message: str, start: float) -> ToolResult:
        return ToolResult(ok=False, output=None, error=message, duration_ms=_elapsed_ms(start))


class MemoryReadRuntime(_MemoryToolBase):
    """`ToolRuntime` for the managed memory.read native tool."""

    name = ENTRYPOINT_READ

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        scope = str(input.get("scope") or "user")
        scope_key = str(input.get("scope_key") or "")
        query = str(input.get("query") or "")
        if scope not in _SCOPES:
            return self._fail(f"scope must be one of user, entity, agent (got {scope!r})", start)
        if not scope_key or not query:
            return self._fail("scope_key and query are required", start)
        k = min(max(int(input.get("k") or _DEFAULT_K), 1), _MAX_K)

        try:
            store = self._store()
        except UnknownMemoryStoreError as error:
            return self._fail(str(error), start)
        try:
            embedding, _ = await self._embed(workspace_id, query)
            records = (
                await store.recall(workspace_id, scope, scope_key, embedding, k)
                if embedding is not None
                else []  # best-effort, like block-⑤ recall
            )
        except Exception as error:  # surface as a tool error, not a crash
            return self._fail(str(error), start)

        memories = [
            {
                "id": r.id,
                "text": r.text,
                "scope": r.scope,
                "scope_key": r.scope_key,
                "metadata": r.metadata,
            }
            for r in records
        ]
        return ToolResult(
            ok=True, output={"memories": memories}, error=None, duration_ms=_elapsed_ms(start)
        )


class MemoryWriteRuntime(_MemoryToolBase):
    """`ToolRuntime` for the managed memory.write native tool."""

    name = ENTRYPOINT_WRITE

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        scope = str(input.get("scope") or "user")
        scope_key = str(input.get("scope_key") or "")
        text = str(input.get("text") or "")
        raw_metadata = input.get("metadata")
        metadata = dict(raw_metadata) if isinstance(raw_metadata, dict) else {}
        if scope not in _SCOPES:
            return self._fail(f"scope must be one of user, entity, agent (got {scope!r})", start)
        if not scope_key or not text:
            return self._fail("scope_key and text are required", start)

        try:
            store = self._store()
        except UnknownMemoryStoreError as error:
            return self._fail(str(error), start)
        # Best-effort embedding (mirrors extraction's `_embed_facts`
        # degradation): on any failure the memory is stored text-only — still
        # inspectable via /api/memories, just not vector-recalled.
        try:
            embedding, profile_name = await self._embed(workspace_id, text)
        except Exception:
            embedding, profile_name = None, ""
        record_id = str(uuid7())  # minted here so the caller can read it back
        record = MemoryRecord(
            id=record_id,
            scope=cast(_Scope, scope),
            scope_key=scope_key,
            text=text,
            embedding=embedding,
            metadata={**metadata, "embed_profile": profile_name},
        )
        try:
            await store.write(workspace_id, record)
        except Exception as error:  # surface as a tool error, not a crash
            return self._fail(str(error), start)
        return ToolResult(
            ok=True,
            output={"ok": True, "id": record_id},
            error=None,
            duration_ms=_elapsed_ms(start),
        )


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
