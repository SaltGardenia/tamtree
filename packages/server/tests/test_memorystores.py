"""Which `MemoryStore` agent memory uses.

`pgvector` unless `TAMTREE_MEMORY_STORE` names another registered store — the
same variable the worker's harness reads, so recall, extraction, the memory
tools and the GDPR erase all agree on one store.
"""

import pytest
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import MemoryRecord, TextRecallable
from tamtree_plugin_sdk.groups import GROUP_MEMORY_STORES
from tamtree_server.agents.memory_stores import (
    UnknownMemoryStoreError,
    configured_store_name,
    resolve_store,
)


class MemoryService:
    """A store that owns extraction and embedding."""

    async def write(self, workspace_id: str, record: MemoryRecord) -> None: ...

    async def recall(
        self, workspace_id: str, scope: str, scope_key: str, query_embedding: list[float], k: int
    ) -> list[MemoryRecord]:
        return []

    async def erase(self, workspace_id: str, *, scope_key: str | None = None) -> None: ...

    async def recall_text(
        self, workspace_id: str, scope: str, scope_key: str, query: str, k: int
    ) -> list[MemoryRecord]:
        return []

    async def write_text(
        self,
        workspace_id: str,
        *,
        scope: str,
        scope_key: str,
        text: str,
        metadata: dict[str, object] | None = None,
    ) -> None: ...


def test_pgvector_unless_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_MEMORY_STORE", raising=False)
    assert configured_store_name() == "pgvector"
    monkeypatch.setenv("TAMTREE_MEMORY_STORE", " mem0 ")
    assert configured_store_name() == "mem0"


def test_the_configured_store_resolves_and_an_unknown_one_says_what_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = PluginRegistry()
    service = MemoryService()
    registry.register(GROUP_MEMORY_STORES, "mem0", service, plugin="p")
    monkeypatch.setenv("TAMTREE_MEMORY_STORE", "mem0")
    assert resolve_store(registry) is service
    assert isinstance(service, TextRecallable)
    monkeypatch.setenv("TAMTREE_MEMORY_STORE", "zep")
    with pytest.raises(UnknownMemoryStoreError, match="mem0"):
        resolve_store(registry)
