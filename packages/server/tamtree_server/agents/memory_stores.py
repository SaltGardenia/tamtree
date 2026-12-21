"""Memory-store resolution.

Long-term / per-end-user memory is read and written through the workspace's
`MemoryStore`. Every seam that touches memory — the post-conversation
extraction step, block ⑤ recall, the managed `memory.*` tools, and the
GDPR erase — resolves the store by name against the plugin registry
through the one helper here rather than importing a concrete store. Resolution
is a registry lookup only (rule 4), so swapping the pgvector default for
an external store is a registration change, not a code change here.

v1 ships a single deployment-wide store: `pgvector` unless
`TAMTREE_MEMORY_STORE` names another registered one (a
Mem0 or Zep plugin). The worker's harness reads the same variable, so recall,
extraction, the tools and the erase all use one store.
"""

import os

from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import MemoryStore

__all__ = [
    "DEFAULT_MEMORY_STORE",
    "UnknownMemoryStoreError",
    "configured_store_name",
    "resolve_store",
]

# The zero-extra-service default: pgvector-backed `agent_memories`.
DEFAULT_MEMORY_STORE = "pgvector"


class UnknownMemoryStoreError(LookupError):
    """The named memory store has no registered implementation.

    Callers turn this into the right shape for their surface: a 500-class boot
    error, a tool-level failure for `memory.*`, an extraction/erase error
    otherwise.
    """

    def __init__(self, name: str, registered: list[str]) -> None:
        self.name = name
        self.registered = registered
        listed = ", ".join(registered) or "(none)"
        super().__init__(f"unknown memory store {name!r}; registered stores: {listed}")


def configured_store_name() -> str:
    """`TAMTREE_MEMORY_STORE`, or `pgvector` when unset."""
    return os.environ.get("TAMTREE_MEMORY_STORE", "").strip() or DEFAULT_MEMORY_STORE


def resolve_store(registry: PluginRegistry, name: str | None = None) -> MemoryStore:
    """Return the registered `MemoryStore` named `name` (default: the
    configured one, `pgvector` unless `TAMTREE_MEMORY_STORE` says otherwise).

    Raises `UnknownMemoryStoreError` (naming the store and listing what *is*
    registered) when no implementation matches.
    """
    name = name or configured_store_name()
    stores = registry.memory_stores()
    store = stores.get(name)
    if store is None:
        raise UnknownMemoryStoreError(name, sorted(stores))
    return store
