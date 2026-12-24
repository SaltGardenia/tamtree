"""Run tool: one vetted Toolbox image against the workspace's verified Targets
(capability packs B1).

The node is thin on purpose. It reads which image, which addresses and which
settings, and calls `ctx.run_toolbox`, where the engine refuses an unverified
Target before anything runs and the Toolbox agent runs the image behind an
egress proxy that allows only those Targets. Each result the image reports
becomes one item.
"""

from __future__ import annotations

import json
import re
from typing import Any, ClassVar, override

from tamtree_plugin_sdk import ExecutionContext, Item, Node, NodeManifest
from tamtree_plugin_sdk.context import NodeConfigurationError, StepExecutionError

from tamtree_nodes._support import make_item, node_manifest

__all__ = ["RunToolNode", "parse_targets"]

_SPLIT = re.compile(r"[\s,]+")


def parse_targets(raw: Any) -> list[str]:
    """Addresses from the param: a list, or text split on commas and whitespace."""
    if raw is None:
        return []
    values = [str(v) for v in raw] if isinstance(raw, list | tuple) else _SPLIT.split(str(raw))
    seen: dict[str, None] = {}
    for value in values:
        value = value.strip()
        if value:
            seen.setdefault(value, None)
    return list(seen)


def _settings(raw: Any) -> dict[str, Any]:
    if raw in (None, ""):
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw))
    except ValueError as error:
        raise NodeConfigurationError("Tool settings must be a JSON object.") from error
    if not isinstance(parsed, dict):
        raise NodeConfigurationError("Tool settings must be a JSON object.")
    return parsed


class RunToolNode(Node):
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.toolbox",
        display_name="Run tool",
        category="Flow",
        description=(
            "Runs a vetted security tool, such as httpx, against Targets this workspace"
            " has verified. The tool can reach only those Targets. Each result becomes"
            " one item."
        ),
        params=[
            {
                "name": "image",
                "label": "Tool",
                "type": "options",
                "default": "httpx",
                "options": [{"value": "httpx", "label": "httpx: probe web hosts"}],
            },
            {
                "name": "targets",
                "label": "Targets",
                "type": "string",
                "default": "",
                "description": (
                    "Hosts or URLs to point the tool at, separated by commas or new lines."
                    " Each must be covered by a verified Target on the Targets page."
                ),
            },
            {
                "name": "settings",
                "label": "Tool settings",
                "type": "json",
                "default": {},
                "description": (
                    'Options for the tool, as JSON. For httpx: {"follow_redirects": true,'
                    ' "tech_detect": true, "timeout_s": 10, "retries": 1}.'
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        image = str(ctx.param("image") or "").strip()
        if not image:
            raise NodeConfigurationError("Choose a tool to run.")
        targets = parse_targets(ctx.param("targets"))
        settings = _settings(ctx.param("settings"))
        result = await ctx.run_toolbox(image, settings, targets)
        if not result.ok:
            detail = f" {result.stderr_tail.strip()[-300:]}" if result.stderr_tail.strip() else ""
            raise StepExecutionError(f"{result.error or 'The tool failed.'}{detail}")
        refused = [e for e in result.egress if not e.allowed]
        if refused:
            hosts = ", ".join(sorted({e.host for e in refused})[:5])
            ctx.logger.warning("the tool tried to reach hosts outside its Targets: %s", hosts)
        return {"main": [make_item(payload) for payload in result.items]}
