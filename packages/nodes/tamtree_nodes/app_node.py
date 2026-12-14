"""App node — a published, versioned App as one step (batch 6).

The Code node is a formula cell: a snippet that lives inside the workflow, has
no version and no deploy moment. This is the other half of the pair. An **App**
lives outside any workflow, is published deliberately, and is pinned here as
`app@version#entrypoint` — so a reviewer scanning a canvas can tell "ten-line
snippet" from "calls our deployed pricing engine" without opening a panel, and a
merge to the App's repo never silently changes what a running workflow does.

**Separate from the Code node.** The Code node is built-in code execution and
runs in this app's own sandbox; an App is a hosted application and runs in the
App Runtime, on the driver `build_app_runtime()` picks. They share the
`ToolRuntime` contract, limits shape and audit trail, not a driver.

**There is no fallback.** An App has nowhere to run but the workspace's App
Runtime pod: the image Pipeline B built *is* the App. On a deployment with no
runtime configured the subprocess driver refuses the step by saying so — no App
Runtime is configured here — which is the honest answer, because running an
App's entrypoint out of a worker's sandbox would be executing something else
entirely.
"""

from typing import Any, ClassVar, override

from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    Node,
    NodeConfigurationError,
    NodeManifest,
    StepExecutionError,
    ToolLimits,
    ToolRuntime,
    ToolSpec,
)

from tamtree_nodes._support import node_manifest
from tamtree_nodes.code import (
    SubprocessToolRuntime,
    build_hosts,
    build_inputs,
    resolve_network_level,
    step_failure,
)

__all__ = ["AppNode"]


class AppNode(Node):
    name: ClassVar[str] = "tamtree.app"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.app",
        display_name="App",
        description=(
            "Runs one entrypoint of an App your workspace has published. The "
            "App's code sees `items` (the incoming items), `inputs` (your "
            "Inputs values) and `variables` (the flow's variables, read-only) "
            "— the same shape a Code step sees."
        ),
        category="Flow",
        params=[
            {
                "name": "app_id",
                "label": "App",
                "type": "options",
                # First-party lookup against Tamtree's own API, so the frontend
                # registry rather than an `load_options` spec.
                "load_options_method": "apps",
                "required": True,
            },
            {
                # A pin, not a preference: the version is what makes this step
                # mean the same thing tomorrow. There is deliberately no
                # "latest" — a floating pointer is a workflow whose behaviour
                # changes because someone merged to main, which is the failure
                # `app_versions` has no `current_version` column in order to
                # prevent. The editor offers the newer version as a prompt the
                # author accepts; it never follows one on their behalf.
                "name": "app_version",
                "label": "Version",
                "type": "string",
                "required": True,
                "description": (
                    "The published version this step runs, like 3. It stays "
                    "put until you change it, so a new publish can't alter a "
                    "flow that is already live."
                ),
            },
            {
                "name": "entrypoint",
                "label": "Entrypoint",
                "type": "string",
                "required": True,
                "description": "The function in the App this step calls.",
            },
            {
                # Labelled and described exactly as the Code node's, because it
                # is the same binding resolved by the same engine at the same
                # moment — two spellings of one wire would be two things to
                # learn for no reason.
                "name": "input_data",
                "label": "Inputs",
                "type": "collection",
                "default": [],
                "description": (
                    "Tamtree works these out before the App runs, then hands "
                    "them over. The App just reads the value — {{ }} never "
                    "goes inside App code."
                ),
            },
            {"name": "timeout_s", "label": "Timeout (seconds)", "type": "number", "default": 60},
            {
                "name": "network",
                "label": "Internet access",
                "type": "options",
                "default": "off",
                "options": [
                    {"value": "off", "label": "No internet access"},
                    {"value": "allowlist", "label": "Only these websites"},
                    {"value": "full", "label": "Full internet access"},
                ],
                "description": (
                    "Apps can't reach the internet unless you allow it. "
                    "Listing specific websites is safer than full access."
                ),
            },
            {
                "name": "network_hosts",
                "label": "Allowed websites",
                "type": "collection",
                "default": [],
                "description": (
                    "One host per row, like api.example.com. Subdomains are "
                    "included. Only used with “Only these websites”."
                ),
            },
        ],
    )

    def __init__(self, runtime: ToolRuntime | None = None) -> None:
        # The same default the Code node carries, and for the same reason: a
        # node registered at import can only build the runtime its own package
        # ships. `set_runtime` is how the boot hands over the driver
        # `build_app_runtime()` actually chose — and where that never happens,
        # the subprocess runtime refuses `kind="app"` by naming the missing App
        # Runtime, which is the message an operator needs rather than a
        # mysterious empty result.
        self._runtime: ToolRuntime = runtime or SubprocessToolRuntime()

    def set_runtime(self, runtime: ToolRuntime) -> None:
        """Which driver this node's steps execute on — bound by
        `bind_node_runtimes()` at boot."""
        self._runtime = runtime

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        # Every refusal here is a `NodeConfigurationError`: a half-configured
        # step is the author's to fix, and classifying it as a platform fault
        # makes the run banner apologise for an outage over a blank field.
        app_id = _required(ctx, "app_id", "choose the App this step runs")
        version = _required(ctx, "app_version", "pin the App version this step runs")
        entrypoint = _required(ctx, "entrypoint", "name the entrypoint this step calls")
        try:
            inputs = build_inputs(ctx.param("input_data"))
        except ValueError as error:
            raise NodeConfigurationError(f"App node failed: {error}") from error
        limits = ToolLimits(
            timeout_s=int(ctx.param("timeout_s") or 60),
            network=resolve_network_level(ctx.param("network")),
            egress_allowlist=build_hosts(ctx.param("network_hosts")),
        )
        items = [item.model_dump(mode="json", by_alias=True) for item in ctx.input_items()]
        result = await self._runtime.execute(
            ToolSpec(id=f"app:{ctx.node_id}", kind="app"),
            {
                # The three keys the driver reads as the *target* rather than
                # forwarding as payload (`_TARGET_KEYS`); everything else in
                # this dict is what the App is run against.
                "app_id": app_id,
                "app_version": version,
                "entrypoint": entrypoint,
                "items": items,
                "inputs": inputs,
                "variables": ctx.variables(),
                "workspace_id": ctx.workspace_id,
            },
            workspace_id=ctx.workspace_id,
            idempotency_key=None,
            limits=limits,
        )
        # (F): report what the App printed **before** the ok check, so a
        # failed step keeps it too — "what did it print before it broke" is the
        # question a failure is asked. `report_logs` puts it on the step row,
        # where the run view shows it to the person who wrote the App;
        # `ctx.logger` keeps its operator-side copy, which is a different
        # audience reading a different log.
        # `.get("logs")`, not `.get("logs", [])`: a refusal that never reached a
        # sandbox — no App Runtime configured, an unknown language — carries no
        # output at all, and reporting `[]` for it would put a measured "it ran
        # and printed nothing" on the step row. Never captured is the truth
        # there, and `None` on the row is how it is told.
        reported = (result.output or {}).get("logs")
        logs = [str(line) for line in reported] if isinstance(reported, list) else []
        if isinstance(reported, list):
            ctx.report_logs(logs)
        if logs:
            ctx.logger.info("App output:\n%s", "\n".join(logs))
        if not result.ok:
            # A refusal from a deployment with no App Runtime is a
            # configuration gap, not a failed run — `step_failure` is what keeps
            # it out of `platform.unexpected` and out of the retry budget.
            raise step_failure("App node failed", result.error)
        raw_items = (result.output or {}).get("items", [])
        if not isinstance(raw_items, list):
            raise StepExecutionError("this App must return `items` as a list of objects")
        outputs: list[Item] = []
        for raw in raw_items:
            if not isinstance(raw, dict):
                raise StepExecutionError("this App must return `items` as a list of objects")
            outputs.append(Item.model_validate(raw if "json" in raw else {"json": raw}))
        return {"main": outputs}


def _required(ctx: ExecutionContext, param: str, what: str) -> str:
    value: Any = ctx.param(param)
    text = "" if value is None else str(value).strip()
    if not text:
        raise NodeConfigurationError(f"App node failed: {what}")
    return text
