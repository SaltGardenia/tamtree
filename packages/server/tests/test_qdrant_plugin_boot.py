"""The extracted Qdrant adapter is discovered like any other plugin.

These are the two halves of the extraction that the shared conformance suite
cannot see, because it constructs the adapter directly:

1. **Core ships no knowledge store**. pgvector
   serves agent memory only, so no vector store is registered by core itself.
2. **An extra-installed plugin is discovered and reaches the inventory with its
   declared manifest.** Nothing in `packages/server` imports it (Rule 7 forbids
   that); it arrives entirely through the entry point. It registers unbound —
   every knowledge base binds it through a connection of its own.

`tamtree-vectorstore-qdrant` is a dev dependency of the monorepo root, so it *is*
installed in this venv — which is what makes case 2 testable here.
"""

from __future__ import annotations

import importlib.metadata
from typing import Any

import pytest
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extension_manifest import extension_manifest_of
from tamtree_plugin_sdk.groups import GROUP_VECTOR_STORES
from tamtree_server.knowledge.vector_stores import UnknownVectorStoreError, resolve_adapter
from tamtree_server.platform.host_services import ServerHostServices
from tamtree_server.platform.settings import Settings


def _discovered() -> PluginRegistry:
    """A registry built the way boot builds one, over the real entry points.
    A stand-in engine is enough: nothing here executes SQL."""
    engine: Any = object()
    host = ServerHostServices(settings=Settings(), engine=engine)
    registry = PluginRegistry(host=host)
    registry.discover()
    return registry


def test_core_registers_no_knowledge_store() -> None:
    """pgvector is agent memory only; the one vector store here is the extra."""
    registry = _discovered()
    assert "pgvector" not in registry.vector_stores()


def test_the_extra_is_discovered_unbound() -> None:
    """Through the entry point only — `packages/server` never imports it."""
    registry = _discovered()
    assert "qdrant" in registry.vector_stores()


def test_the_discovered_adapter_carries_its_declared_manifest() -> None:
    """What `GET /api/extensions?family=vector_stores` renders. Read reflectively,
    as established — the Protocol deliberately does not declare `manifest`."""
    registry = _discovered()
    manifest = extension_manifest_of(registry.vector_stores()["qdrant"])
    assert manifest is not None
    assert manifest.name == "qdrant"
    assert manifest.display_name == "Qdrant"
    assert manifest.tier == "code"


def test_the_plugin_is_attributed_to_its_own_distribution() -> None:
    """Not to `tamtree-server`, which is what it claimed before the extraction —
    the clash and permission messages name this, so it has to be right."""
    registry = _discovered()
    assert registry.provider_plugin(GROUP_VECTOR_STORES, "qdrant") == "tamtree-vectorstore-qdrant"


def test_the_plugin_declares_network_and_secrets() -> None:
    """Its manifest is validated at boot like any third party's; assert the
    declaration matches what it actually does rather than trusting the file."""
    registry = _discovered()
    plugin = registry.plugins()["tamtree-vectorstore-qdrant"]
    assert set(plugin.manifest.capabilities.permissions) == {"network", "secrets"}
    # Two kinds: what it is, and what its conditional `tamtree.plugins`
    # registration requires. Boot refuses either omission.
    assert set(plugin.manifest.kinds) == {"vector_store", "plugin"}


def test_the_server_does_not_ship_the_qdrant_entry_point_any_more() -> None:
    """The extraction is only complete if the old registration is gone; two
    registrations of `qdrant` would be a silent shadow, not an error."""
    server_eps = importlib.metadata.distribution("tamtree-server").entry_points
    assert not [ep for ep in server_eps if "qdrant" in ep.name]


def test_an_absent_adapter_names_the_extra_rather_than_only_the_miss() -> None:
    """The one operator-visible consequence: someone running Qdrant on a
    plain install finds it gone after upgrade. A bare "unknown vector store" would
    send them reading release notes; this turns it into a one-line fix."""
    registry = PluginRegistry()
    with pytest.raises(UnknownVectorStoreError) as excinfo:
        resolve_adapter(registry, "qdrant")
    message = str(excinfo.value)
    assert "tamtree-server[qdrant]" in message
    assert "restart" in message


def test_an_unrelated_unknown_store_gets_no_invented_hint() -> None:
    registry = PluginRegistry()
    with pytest.raises(UnknownVectorStoreError) as excinfo:
        resolve_adapter(registry, "pinecone")
    assert "pip install" not in str(excinfo.value)
