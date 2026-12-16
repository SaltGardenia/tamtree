"""A node is registered under its `manifest.name` (contracts 2.16.0).

Each case writes a throwaway node plugin to `tmp_path` and discovers it
through a hand-built entry point, so the real loader runs end to end.
"""

import re
import sys
import textwrap
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES

_NODE = """
    from typing import ClassVar
    from tamtree_plugin_sdk import NodeManifest

    class Echo:
        {name_line}
        manifest: ClassVar[NodeManifest] = NodeManifest(
            name="acme.echo",
            display_name="Echo",
            description="Echoes its input.",
            category="Custom",
            kind="action",
            inputs=[],
            outputs=[],
            params=[],
        )

        async def execute(self, ctx):
            return {{}}
"""


def _discover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name_line: str) -> PluginRegistry:
    package = tmp_path / "acme_echo"
    package.mkdir()
    (package / "__init__.py").write_text(textwrap.dedent(_NODE.format(name_line=name_line)))
    (package / "tamtree-plugin.toml").write_text(
        textwrap.dedent(
            """\
            [plugin]
            name = "acme-echo"
            version = "1.0.0"
            kinds = ["node"]

            [contracts]
            sdk = "^2.0"
            """
        )
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "acme_echo", raising=False)  # each case's own copy
    registry = PluginRegistry()
    entry_point = EntryPoint(name="echo", value="acme_echo:Echo", group=GROUP_NODES)
    registry.discover(lambda: [entry_point])
    return registry


def test_a_node_without_name_registers_under_its_manifest_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It used to register under the entry-point name (`echo`), so no flow
    using the type its manifest declares could find it."""
    registry = _discover(tmp_path, monkeypatch, name_line="")
    assert set(registry.nodes()) == {"acme.echo"}


def test_a_matching_name_still_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry = _discover(tmp_path, monkeypatch, name_line='name: ClassVar[str] = "acme.echo"')
    assert set(registry.nodes()) == {"acme.echo"}


def test_a_name_that_differs_from_the_manifest_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(
        PluginRefusedError, match=re.escape("'acme.other' does not match manifest.name")
    ):
        _discover(tmp_path, monkeypatch, name_line='name: ClassVar[str] = "acme.other"')


class _Node:
    manifest = NodeManifest(
        name="acme.direct",
        display_name="Direct",
        description="Registered by hand.",
        category="Custom",
        kind="action",
        inputs=[],
        outputs=[],
        params=[],
    )

    async def execute(self, ctx: object) -> dict[str, list[object]]:
        return {}


def test_register_refuses_a_node_under_another_name() -> None:
    """The registrar path (a `tamtree.plugins` callable) passes the name itself."""
    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match=re.escape("manifest.name is 'acme.direct'")):
        registry.register(GROUP_NODES, "acme.alias", _Node(), plugin="acme")
    registry.register(GROUP_NODES, "acme.direct", _Node(), plugin="acme")
    assert "acme.direct" in registry.nodes()
