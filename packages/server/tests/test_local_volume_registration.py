"""`local_volume` registers only where a folder was allowed.

This is the whole "hidden when unset" mechanism, and it is asserted at the
registry rather than in the UI: `GET /api/extensions` renders from exactly this
map, so a source absent here cannot be offered by any surface. The alternative —
registering always and filtering in the frontend — would be two sources of truth
for "which sources exist", with the interesting failure being the one where they
disagree.
"""

from pathlib import Path

import pytest
from tamtree_kernel import PluginRegistry
from tamtree_nodes.local_volume import LocalVolumeKnowledgeSource
from tamtree_plugin_sdk import GROUP_KNOWLEDGE_SOURCES
from tamtree_plugin_sdk.testing import RecordingRegistrar
from tamtree_server.knowledge.local_volume import register


def _registry() -> PluginRegistry:
    return PluginRegistry()


def test_absent_when_no_roots_are_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_KB_VOLUME_ROOTS", raising=False)
    registrar = RecordingRegistrar()
    register(registrar)
    assert registrar.names(GROUP_KNOWLEDGE_SOURCES) == []


def test_absent_when_the_configured_root_is_unusable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Nothing usable survives parsing, so this is the same state as unset —
    an enabled source that refuses every path would be worse than no source."""
    monkeypatch.setenv("TAMTREE_KB_VOLUME_ROOTS", f"relative/dir:{tmp_path / 'missing'}")
    registrar = RecordingRegistrar()
    register(registrar)
    assert registrar.names(GROUP_KNOWLEDGE_SOURCES) == []


def test_registered_with_its_roots_when_configured(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = tmp_path / "docs"
    second = tmp_path / "archive"
    first.mkdir()
    second.mkdir()
    monkeypatch.setenv("TAMTREE_KB_VOLUME_ROOTS", f"{first}:{second}")

    registrar = RecordingRegistrar()
    register(registrar)

    source = registrar.get(GROUP_KNOWLEDGE_SOURCES, "local_volume")
    assert isinstance(source, LocalVolumeKnowledgeSource)
    assert source.roots == (first.resolve(), second.resolve())


def test_discovery_honours_the_env_through_the_real_entry_point(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Through `registry.discover()`, not a direct `register` call: the entry
    point is what boot actually runs, and a `tamtree.plugins` callable is the
    only registration shape that *can* decline."""
    monkeypatch.delenv("TAMTREE_KB_VOLUME_ROOTS", raising=False)
    without = _registry()
    without.discover()
    assert "local_volume" not in without.knowledge_sources()

    root = tmp_path / "vol"
    root.mkdir()
    monkeypatch.setenv("TAMTREE_KB_VOLUME_ROOTS", str(root))
    with_root = _registry()
    with_root.discover()
    assert "local_volume" in with_root.knowledge_sources()
    # The other built-in sources are unaffected either way — this source's
    # absence is a decision about itself, not a gate on the family.
    assert {"upload", "url", "crawl"} <= set(without.knowledge_sources())
