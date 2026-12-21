"""Per-KB vector store resolution.

A KB names its backing store in `knowledge_bases.vector_store`; every seam that
touches vectors (the managed `knowledge.search` tool, the ingest pipeline, and
the KB CRUD API) resolves that name against the plugin registry through the one
helper here rather than hardcoding `"pgvector"`. Resolution is a registry
lookup only — no concrete adapter is imported outside `packages/server`, so
swapping in Qdrant (next batch) or an external store is a registration change,
not a code change here.
"""

from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter

__all__ = ["UnknownVectorStoreError", "resolve_adapter"]

# The one operator-visible consequence: adapters that used to be part of
# `packages/server` are now optional extras, so an upgrade can leave a KB naming
# a store that is simply not installed. A name here is a *string*, never an
# import — Rule 7 forbids the core from reaching into `plugins/`, and this file
# is the reason that rule needs stating: a hint is not a dependency.
_EXTRA_HINTS: dict[str, str] = {
    "qdrant": (
        "The Qdrant adapter ships as an extra — install it with "
        "`pip install 'tamtree-server[qdrant]'` and restart (plugin discovery is "
        "boot-time), then add a Qdrant connection."
    ),
}


class UnknownVectorStoreError(LookupError):
    """The KB names a vector store that no registered adapter provides.

    Callers turn this into the right shape for their surface: a 422 on the KB
    API, a tool-level failure for `knowledge.search`, an ingest error otherwise.
    """

    def __init__(self, name: str, registered: list[str], *, quarantined: str = "") -> None:
        self.name = name
        self.registered = registered
        listed = ", ".join(registered) or "(none)"
        message = f"unknown vector store {name!r}; registered stores: {listed}"
        hint = _EXTRA_HINTS.get(name)
        if hint is not None:
            message += f". {hint}"
        if quarantined:
            message += f". {quarantined}"
        super().__init__(message)


def quarantine_hint(registry: object, kind: str) -> str:
    """Why an implementation of `kind` may be missing: a plugin that declares
    that kind and was quarantined at boot. `""` when none was.

    The quarantined plugin's registrations are gone, so which *name* it would
    have provided is unknowable here; naming every failed plugin of the kind
    is the honest answer, and in practice it is one."""
    failed = getattr(registry, "failed", None)
    if failed is None:
        return ""
    culprits = [plugin for plugin in failed().values() if kind in plugin.kinds]
    return "; ".join(f"plugin {p.name!r} failed to load: {p.error}" for p in culprits)


def resolve_adapter(registry: PluginRegistry, name: str) -> VectorStoreAdapter:
    """Return the registered `VectorStoreAdapter` named `name`.

    Raises `UnknownVectorStoreError` (naming the store and listing what *is*
    registered) when no adapter matches.
    """
    stores = registry.vector_stores()
    adapter = stores.get(name)
    if adapter is None:
        raise UnknownVectorStoreError(
            name, sorted(stores), quarantined=quarantine_hint(registry, "vector_store")
        )
    return adapter
