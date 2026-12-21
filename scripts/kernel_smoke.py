"""`tamtree-kernel-smoke` — the microkernel claim, falsifiable.

Boots the API + one worker with **zero plugins registered** and runs the
`examples/flows/kernel-smoke.flow.json` pipeline (Set → Wait → Set behind a manual
trigger), asserting the run succeeds with its items intact.

It must run in a kernel-only environment — sdk + engine + server and their
third-party deps, **no plugin packages installed** (`make kernel-smoke`
builds it via `uv sync --package tamtree-server`). The node implementations
are trivial fixtures registered directly below: the kernel ships zero nodes,
so the fixtures prove the *machinery* — plugin discovery, API boot,
worker, workflow walk, durable Wait timer, expression-resolved params —
works without any plugin package. If a change makes core code import a
plugin package, this environment lacks it and the build breaks: the
regression net against accidental core growth (release-blocking since).
"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, ClassVar

REPO_ROOT = Path(__file__).resolve().parents[1]
FLOW_PATH = REPO_ROOT / "examples" / "flows" / "kernel-smoke.flow.json"

PLUGIN_PACKAGES = (
    "tamtree_nodes",
    "tamtree_ai",
    "tamtree_guardrails",
    "tamtree_evals",
    "tamtree_runner",
)


def _fixture_nodes() -> list[object]:
    """Manifest-compatible stand-ins for the flow's three node types,
    defined here so the run exercises kernel machinery only."""
    from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest

    def make_manifest(**overrides: Any) -> NodeManifest:
        base: dict[str, Any] = {
            "display_name": "Kernel smoke fixture",
            "description": "kernel-smoke fixture node",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [],
        }
        return NodeManifest.model_validate(base | overrides)

    class TriggerFixture:
        manifest: ClassVar[NodeManifest] = make_manifest(
            name="tamtree.manual_trigger", kind="trigger", inputs=[]
        )

        async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
            return {"main": [Item()]}

    class SetFixture:
        manifest: ClassVar[NodeManifest] = make_manifest(
            name="tamtree.set",
            params=[{"name": "fields", "label": "Fields", "type": "json", "default": {}}],
        )

        async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
            outputs: list[Item] = []
            for item in ctx.input_items():
                fields = ctx.param("fields", item=item) or {}
                outputs.append(Item.model_validate({"json": dict(item.json_) | dict(fields)}))
            return {"main": outputs}

    class WaitFixture:
        """Manifest-only: the engine turns Wait into a durable timer."""

        manifest: ClassVar[NodeManifest] = make_manifest(
            name="tamtree.wait",
            params=[{"name": "seconds", "label": "Seconds", "type": "number", "default": 0}],
        )

        async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
            raise AssertionError("wait nodes never execute as activities")

    return [TriggerFixture(), SetFixture(), WaitFixture()]


async def _boot_api() -> None:
    """Boot the API exactly as production does (lifespan: plugin discovery,
    Core default hooks, best-effort infra) and hit /api/health."""
    import httpx
    from tamtree_server.platform.app import create_app

    app = create_app()
    async with app.router.lifespan_context(app):
        registry = app.state.registry
        assert registry.nodes() == {}, "API booted with node plugins registered"
        assert sorted(registry.plugins()) == ["tamtree-kernel", "tamtree-server"], (
            f"API discovered unexpected plugins: {sorted(registry.plugins())}"
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://kernel") as client:
            response = await client.get("/api/health")
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "ok", "plugins_failed": 0}, response.text
    print("kernel-smoke: API booted with zero plugins; /api/health ok")


async def _run_flow() -> None:
    """One worker, zero plugins: run Set → Wait → Set and check the items."""
    from tamtree_engine.local import run_flow_locally
    from tamtree_kernel import FlowDefinition, PluginRegistry
    from tamtree_plugin_sdk.groups import GROUP_NODES
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.testing import WorkflowEnvironment

    registry = PluginRegistry()
    registry.discover()  # kernel-only env: finds only tamtree-kernel's defaults
    for impl in _fixture_nodes():
        name = impl.manifest.name  # type: ignore[attr-defined]
        registry.register(GROUP_NODES, name, impl, plugin="kernel-smoke-fixture")

    definition = FlowDefinition.model_validate(json.loads(FLOW_PATH.read_text()))
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        result = await run_flow_locally(environment.client, definition, registry=registry)
    finally:
        await environment.shutdown()

    assert result.output.status == "succeeded", result.output
    final = result.node_outputs["farewell"]["main"]
    assert [item["json"] for item in final] == [{"greeting": "hello", "farewell": "bye"}], final
    print("kernel-smoke: Set -> Wait -> Set succeeded; items intact")


async def _smoke() -> int:
    await _boot_api()
    await _run_flow()
    imported = [pkg for pkg in PLUGIN_PACKAGES if pkg in sys.modules]
    assert not imported, f"plugin modules were imported during the smoke: {imported}"
    print("kernel-smoke: PASS")
    return 0


def main() -> int:
    installed = [pkg for pkg in PLUGIN_PACKAGES if importlib.util.find_spec(pkg) is not None]
    if installed:
        print(
            "kernel-smoke: plugin packages are installed in this environment "
            f"({', '.join(installed)}) — the claim needs the kernel-only "
            "environment; run `make kernel-smoke`"
        )
        return 2
    return asyncio.run(_smoke())


if __name__ == "__main__":
    sys.exit(main())
