"""Plugin-author-kit acceptance, end-to-end against the shipped example.

Ties the three delegated pieces together against the real worked example at
`examples/plugins/tamtree-guardrail-example/`:

* the example passes `tamtree plugin test` (real subprocess run of its contract
  suite);
* once discovered it registers and its detector fires;
* a broken-manifest variant is refused at boot with a clear error;
* `TAMTREE_DEV_PLUGINS_DIR` selects the example dir, makes it importable, and it
  discovers; a prod boot with the variable set refuses to start.

The real `uv pip install -e` step (which writes the dist-info that surfaces the
entry point in `importlib.metadata`) is uv's job, not ours; these tests supply
the entry point the install would register and exercise everything around it —
target selection, prod refusal, in-process importability, discovery/firing.
"""

import importlib
import sys
from collections.abc import Iterator
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
from tamtree_kernel import PluginRegistry
from tamtree_kernel.registry import PluginRefusedError
from tamtree_plugin_sdk.extensions import GuardrailContext
from tamtree_server.cli import main
from tamtree_server.platform.settings import Settings
from tamtree_server.plugins.boot import (
    DevPluginsRefused,
    build_registry,
    dev_plugin_targets,
    install_dev_plugins,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PLUGINS_DIR = REPO_ROOT / "examples" / "plugins"
EXAMPLE_DIR = PLUGINS_DIR / "tamtree-guardrail-example"

_EXAMPLE_EP = EntryPoint(
    name="example",
    value="tamtree_guardrail_example:DETECTORS",
    group="tamtree.guardrails",
)


@pytest.fixture(autouse=True)
def _isolate_sys_state() -> Iterator[None]:
    """Restore sys.path / the example module so tests that put the un-installed
    example dir on the path don't leak into the rest of the suite."""
    original_path = list(sys.path)
    yield
    sys.path[:] = original_path
    for name in list(sys.modules):
        if name == "tamtree_guardrail_example" or name.startswith("tamtree_guardrail_example."):
            del sys.modules[name]


def test_example_dir_exists() -> None:
    assert (EXAMPLE_DIR / "pyproject.toml").is_file()
    assert (EXAMPLE_DIR / "tamtree_guardrail_example" / "tamtree-plugin.toml").is_file()


def test_example_passes_plugin_test() -> None:
    """Accept: the example plugin passes `tamtree plugin test` (real run)."""
    assert main(["plugin", "test", str(EXAMPLE_DIR)]) == 0


async def test_example_detector_discovered_and_fires() -> None:
    """Accept: once discovered, the example's detector registers and fires."""
    sys.path.insert(0, str(EXAMPLE_DIR))
    registry = PluginRegistry()
    registry.discover(provider=lambda: [_EXAMPLE_EP])

    assert "tamtree-guardrail-example" in registry.plugins()
    detector = registry.guardrails()["banned_phrase"]

    ctx = GuardrailContext(workspace_id="ws", direction="in")
    blocked = await detector.check("the secret word is shibboleth", ctx)
    assert blocked.action == "block"
    allowed = await detector.check("nothing to see here", ctx)
    assert allowed.action == "allow"


def test_broken_manifest_variant_refused_at_boot(tmp_path: Path) -> None:
    """Accept: a broken-manifest variant is refused at boot with a clear error."""
    pkg = tmp_path / "tamtree_guardrail_example_broken"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("DETECTORS = []\n", encoding="utf-8")
    # Valid TOML, but the manifest omits the required [contracts] table.
    (pkg / "tamtree-plugin.toml").write_text(
        '[plugin]\nname = "tamtree-guardrail-example-broken"\n'
        'version = "0.1.0"\nkinds = ["guardrail"]\n',
        encoding="utf-8",
    )
    sys.path.insert(0, str(tmp_path))
    ep = EntryPoint(
        name="broken",
        value="tamtree_guardrail_example_broken:DETECTORS",
        group="tamtree.guardrails",
    )
    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError) as excinfo:
        registry.discover(provider=lambda: [ep])
    # A clear, actionable message — names the offending manifest.
    assert "tamtree-plugin.toml" in str(excinfo.value)


async def test_dev_plugins_dir_selects_and_loads_example(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept: TAMTREE_DEV_PLUGINS_DIR selects the example dir, makes it
    importable in-process, and it then discovers."""
    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.setenv("TAMTREE_DEV_PLUGINS_DIR", str(PLUGINS_DIR))
    settings = Settings()

    assert dev_plugin_targets(PLUGINS_DIR) == [EXAMPLE_DIR]

    # Skip the real `uv pip install -e` (a fake runner) — install_dev_plugins
    # still puts the example dir on sys.path so it imports here.
    installed = install_dev_plugins(settings, runner=lambda target: None)
    assert installed == [str(EXAMPLE_DIR)]

    module = importlib.import_module("tamtree_guardrail_example")
    assert module.DETECTORS  # the entry-point target the install would register

    registry = PluginRegistry()
    registry.discover(provider=lambda: [_EXAMPLE_EP])
    assert "banned_phrase" in registry.guardrails()


def test_build_registry_refuses_dev_plugins_dir_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept: a prod boot with TAMTREE_DEV_PLUGINS_DIR set refuses to start."""
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    monkeypatch.setenv("TAMTREE_DEV_PLUGINS_DIR", str(PLUGINS_DIR))
    with pytest.raises(DevPluginsRefused):
        build_registry(Settings())
