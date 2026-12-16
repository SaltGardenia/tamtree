"""Shared Composer fixtures: a small node catalog and the op sequences the
parity test replays.

Installable (not test-local) because two suites need the same inputs from two
packages: `packages/ai/tests/test_composer.py` drives `ComposerDraft` with
them, and `packages/server/tests/test_composer_parity.py` replays the same
sequences and feeds each accepted result to the real
`tamtree_engine.graph.validate_flow` — which `packages/ai` may not import
(rule 1). Divergent fixtures would make that parity claim vacuous.

The catalog covers what the composer's rules turn on: a data-port chain
(trigger → http → code → slack), a credential requirement, a
`load_options_method` dropdown, a required param, and an `ai_*` cluster
(agent + tool + model — two distinct `ai_*` port types) so port compatibility
has both matrix halves *and* a way to be mis-wired.
"""

from typing import Any

from tamtree_kernel import FlowDefinition
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

from tamtree_ai.composer.agent import ComposerDraft, OpResult

__all__ = [
    "FAKE_PROFILE",
    "OP_SEQUENCES",
    "FixedProfiles",
    "MemoryObjectStore",
    "RecordingEvents",
    "ScriptedToolRuntime",
    "StaticRegistry",
    "apply_sequence",
    "catalog",
    "empty_flow",
]

_MANIFESTS: list[dict[str, Any]] = [
    {
        "name": "tamtree-nodes.schedule",
        "display_name": "Schedule",
        "description": "Starts the flow on a cron schedule. Nothing runs before it.",
        "category": "Triggers",
        "kind": "trigger",
        "inputs": [],
        "outputs": [{"name": "main", "type": "main"}],
        "params": [{"name": "cron", "label": "Cron", "type": "string", "default": "0 * * * *"}],
    },
    {
        "name": "tamtree-nodes.http",
        "display_name": "HTTP Request",
        "description": "Calls an HTTP endpoint. Returns the response body as items.",
        "category": "Core",
        "kind": "action",
        "inputs": [{"name": "main", "type": "main"}],
        "outputs": [{"name": "main", "type": "main"}, {"name": "error", "type": "error"}],
        "params": [
            {"name": "url", "label": "URL", "type": "string", "required": True},
            {
                "name": "method",
                "label": "Method",
                "type": "options",
                "default": "GET",
                "options": [{"value": "GET", "label": "GET"}, {"value": "POST", "label": "POST"}],
            },
        ],
    },
    {
        "name": "tamtree.code",
        "display_name": "Code",
        "description": "Runs your Python code in a sandbox. Your code sees `items` and `inputs`.",
        "category": "Core",
        "kind": "action",
        "inputs": [{"name": "main", "type": "main"}],
        "outputs": [{"name": "main", "type": "main"}],
        "params": [
            {
                "name": "language",
                "label": "Language",
                "type": "options",
                "default": "python",
                "options": [
                    {"value": "python", "label": "Python"},
                    {"value": "javascript", "label": "JavaScript"},
                ],
            },
            {"name": "code", "label": "Code", "type": "code", "required": True},
            # The params phase 4 reasons about: `packages` suppresses a dry-run
            # (the test run has no package set), and `network` is what the
            # dry-run forces off no matter what the step asks for.
            {"name": "packages", "label": "Packages", "type": "collection", "default": []},
            {"name": "timeout_s", "label": "Timeout (seconds)", "type": "number", "default": 30},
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
            },
        ],
    },
    {
        "name": "tamtree-nodes.slack",
        "display_name": "Slack",
        "description": "Posts a message to a Slack channel.",
        "category": "Communication",
        "kind": "action",
        "inputs": [{"name": "main", "type": "main"}],
        "outputs": [{"name": "main", "type": "main"}],
        "params": [
            {
                "name": "channel",
                "label": "Channel",
                "type": "options",
                "load_options_method": "slack.channels",
            },
            {"name": "text", "label": "Message", "type": "string", "required": True},
        ],
        "credentials": [{"type": "slack_api", "required": True}],
    },
    {
        "name": "tamtree.agent",
        "display_name": "Agent",
        "description": "An LLM agent that plans, calls tools and answers.",
        "category": "AI",
        "kind": "ai_root",
        "inputs": [
            {"name": "main", "type": "main"},
            {"name": "ai_tool", "type": "ai_tool"},
            # A second `ai_*` input, so "like-to-like" has something to get
            # wrong: with only one there is no way to mis-wire a sub-node.
            {"name": "ai_model", "type": "ai_model", "max_connections": 1},
        ],
        "outputs": [{"name": "main", "type": "main"}],
        "params": [
            {"name": "instructions", "label": "Instructions", "type": "string", "required": True},
            # How a crew reaches the rest of the workspace: `agent_id` points at
            # a registry agent, `members` holds the delegates, each based on an
            # agent (an existing `agent_id`, or a `new_agent` to create).
            {"name": "agent_id", "label": "Agent", "type": "agent_reference"},
            {"name": "members", "label": "Members", "type": "collection", "default": []},
        ],
    },
    {
        "name": "tamtree-nodes.calculator_tool",
        "display_name": "Calculator Tool",
        "description": "Arithmetic the agent can call.",
        "category": "AI",
        "kind": "ai_sub",
        "inputs": [],
        "outputs": [{"name": "ai_tool", "type": "ai_tool", "max_connections": 1}],
        "params": [],
    },
    {
        "name": "tamtree-nodes.openai_model",
        "display_name": "OpenAI Model",
        "description": "The model the lead agent thinks with.",
        "category": "AI",
        "kind": "ai_sub",
        "inputs": [],
        "outputs": [{"name": "ai_model", "type": "ai_model", "max_connections": 1}],
        "params": [{"name": "model", "label": "Model", "type": "string", "default": "gpt-4o"}],
    },
]


def catalog() -> dict[str, NodeManifest]:
    """The fixture manifest map, keyed by node type (what `PluginRegistry.
    nodes()` hands the composer at run time)."""
    return {manifest["name"]: NodeManifest.model_validate(manifest) for manifest in _MANIFESTS}


def apply_sequence(draft: ComposerDraft, ops: list[tuple[str, dict[str, Any]]]) -> list[OpResult]:
    """Replay one `OP_SEQUENCES` entry against a draft, in order."""
    return [getattr(draft, method)(**kwargs) for method, kwargs in ops]


def empty_flow(flow_type: str = "pipeline") -> FlowDefinition:
    return FlowDefinition.model_validate(
        {"flow_type": flow_type, "nodes": [], "connections": [], "nodes_in_order": []}
    )


# -- turn doubles ------------------------------------------------------------
# Shared for the same reason as the catalog: `packages/server`'s parity test
# replays a whole scripted turn and hands its `composer_done` definition to the
# real validator, so both suites must drive the runner identically. All four
# are deliberately langchain-free.


class MemoryObjectStore:
    """`ObjectStore` double — the composer only ever reads its input doc."""

    def __init__(self) -> None:
        self.docs: dict[str, Any] = {}

    async def put_json(self, key: str, value: Any) -> None:
        self.docs[key] = value

    async def get_json(self, key: str) -> Any | None:
        return self.docs.get(key)

    async def put_bytes(self, key: str, data: bytes) -> None:  # pragma: no cover - unused
        raise NotImplementedError

    async def get_bytes(self, key: str) -> bytes | None:  # pragma: no cover - unused
        raise NotImplementedError


class FixedProfiles:
    """`ProfileSource` double. `None` stands for a workspace with no model
    profile at all — the empty state."""

    def __init__(self, profile: dict[str, Any] | None = None) -> None:
        self.profile = profile if profile is not None else dict(FAKE_PROFILE)
        self.asked: list[str | None] = []

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        self.asked.append(name)
        return dict(self.profile) if self.profile else None

    async def resolve_route(
        self, workspace_id: str, *, tier: str | None = None, profile_name: str | None = None
    ) -> list[dict[str, Any]]:  # pragma: no cover - a turn resolves a profile, not a route
        return [dict(self.profile)] if self.profile else []

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None  # unpriced: turn cost stays 0


class StaticRegistry:
    """The one registry method a turn uses: `nodes()` → impls with manifests."""

    def __init__(self, manifests: dict[str, NodeManifest] | None = None) -> None:
        self._nodes = {
            name: _NodeImpl(manifest) for name, manifest in (manifests or catalog()).items()
        }

    def nodes(self) -> dict[str, Any]:
        return dict(self._nodes)


class _NodeImpl:
    def __init__(self, manifest: NodeManifest) -> None:
        self.manifest = manifest


class RecordingEvents:
    """`EventSink` double, with `of()` for asserting the turn's choreography."""

    def __init__(self) -> None:
        self.lifecycle: list[Any] = []
        self.tokens: list[Any] = []

    async def publish(self, event: Any, *, workspace_id: str = "ws-1") -> str:
        self.lifecycle.append(event)
        return f"1-{len(self.lifecycle)}"

    async def publish_token(self, event: Any) -> None:
        self.tokens.append(event)

    def of(self, name: str) -> list[Any]:
        return [event for event in self.lifecycle if event.event == name]


class ScriptedToolRuntime:
    """`ToolRuntime` double for composer dry-runs.

    `errors` is the queue of outcomes for real bodies, consumed in order: a
    string is that test run's error text, `None` is a pass, and anything past
    the end passes. The environment probe is scripted separately through
    `probe_error`, because "this deployment cannot run code at all" and "the
    model's code is broken" are exactly the two cases the runner has to tell
    apart — a double that conflated them could not test that it does.
    """

    def __init__(self, errors: list[str | None] | None = None, probe_error: str | None = None):
        self.errors = list(errors or [])
        self.probe_error = probe_error
        self.calls: list[dict[str, Any]] = []

    @property
    def bodies(self) -> list[str]:
        """The code of every non-probe run, in order."""
        return [call["input"]["code"] for call in self.calls if not call["probe"]]

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        probe = tool.id.endswith(":probe")
        self.calls.append({"tool": tool, "input": input, "limits": limits, "probe": probe})
        error = self.probe_error if probe else (self.errors.pop(0) if self.errors else None)
        if error is None:
            return ToolResult(ok=True, output={"items": input["items"]}, error=None, duration_ms=1)
        return ToolResult(ok=False, output=None, error=error, duration_ms=1)


#: The profile `FixedProfiles` hands back — the FakeModel ignores it, but the
#: runner resolves one before it builds anything (worker-side, never API).
FAKE_PROFILE: dict[str, Any] = {
    "name": "default",
    "provider": "fake",
    "model": "fake-1",
    "params": {},
}


#: `(name, flow_type, [(method, kwargs), ...])`. Every op here is one the draft
#: **accepts**; the parity test asserts the resulting definition is one the
#: engine's validator also accepts (modulo the advisory carve-outs it owns).
OP_SEQUENCES: list[tuple[str, str, list[tuple[str, dict[str, Any]]]]] = [
    (
        "linear pipeline",
        "pipeline",
        [
            ("add_node", {"node_type": "tamtree-nodes.schedule"}),
            (
                "add_node",
                {
                    "node_type": "tamtree-nodes.http",
                    "params": {"url": "https://example.test/orders"},
                    "after_node_id": "schedule_1",
                },
            ),
            (
                "add_node",
                {
                    "node_type": "tamtree.code",
                    "params": {"code": "items = [{'n': len(items)}]"},
                    "after_node_id": "http_1",
                },
            ),
            (
                "add_node",
                {
                    "node_type": "tamtree-nodes.slack",
                    "params": {"text": "{{ $json['n'] }} orders"},
                    "after_node_id": "code_1",
                },
            ),
        ],
    ),
    (
        "branch and error port",
        "pipeline",
        [
            ("add_node", {"node_type": "tamtree-nodes.http", "params": {"url": "https://a.test"}}),
            ("add_node", {"node_type": "tamtree.code", "params": {"code": "items = items"}}),
            ("add_node", {"node_type": "tamtree-nodes.slack", "params": {"text": "failed"}}),
            ("connect", {"from_node": "http_1", "to_node": "code_1"}),
            ("connect", {"from_node": "http_1", "from_port": "error", "to_node": "slack_1"}),
        ],
    ),
    (
        "diamond",
        "pipeline",
        [
            ("add_node", {"node_type": "tamtree-nodes.http", "params": {"url": "https://a.test"}}),
            ("add_node", {"node_type": "tamtree.code", "params": {"code": "items = items"}}),
            ("add_node", {"node_type": "tamtree.code", "params": {"code": "items = items"}}),
            ("add_node", {"node_type": "tamtree.code", "params": {"code": "items = items"}}),
            ("connect", {"from_node": "http_1", "to_node": "code_1"}),
            ("connect", {"from_node": "http_1", "to_node": "code_2"}),
            ("connect", {"from_node": "code_1", "to_node": "code_3"}),
            ("connect", {"from_node": "code_2", "to_node": "code_3"}),
        ],
    ),
    (
        "edits and removals",
        "pipeline",
        [
            ("add_node", {"node_type": "tamtree-nodes.http", "params": {"url": "https://a.test"}}),
            ("add_node", {"node_type": "tamtree.code", "params": {"code": "items = items"}}),
            ("connect", {"from_node": "http_1", "to_node": "code_1"}),
            ("update_node", {"node_id": "http_1", "params": {"method": "POST"}}),
            ("update_node", {"node_id": "http_1", "settings": {"retry_on_fail": True}}),
            (
                "disconnect",
                {
                    "from_node": "http_1",
                    "from_port": "main",
                    "to_node": "code_1",
                    "to_port": "main",
                },
            ),
            ("remove_node", {"node_id": "code_1"}),
            ("set_flow_settings", {"error_flow_id": "11111111-1111-1111-1111-111111111111"}),
        ],
    ),
    (
        "crew with an ai_* cluster",
        "crew",
        [
            (
                "add_node",
                {"node_type": "tamtree.agent", "params": {"instructions": "Answer questions."}},
            ),
            ("add_node", {"node_type": "tamtree-nodes.calculator_tool"}),
            ("add_node", {"node_type": "tamtree-nodes.openai_model"}),
            (
                "connect",
                {
                    "from_node": "calculator_tool_1",
                    "from_port": "ai_tool",
                    "to_node": "agent_1",
                    "to_port": "ai_tool",
                },
            ),
            (
                "connect",
                {
                    "from_node": "openai_model_1",
                    "from_port": "ai_model",
                    "to_node": "agent_1",
                    "to_port": "ai_model",
                },
            ),
        ],
    ),
    (
        # The two ways a crew reaches the workspace — a registry agent by
        # id, and delegates on the lead (a member the Composer asks a new
        # agent for carries a `new_agent` record). Both are ordinary params, so
        # the engine has to accept them as readily as it accepts a URL.
        "crew referencing a workspace agent",
        "crew",
        [
            (
                "add_node",
                {
                    "node_type": "tamtree.agent",
                    "params": {
                        "instructions": "Answer support questions.",
                        "agent_id": "ag_support",
                    },
                },
            ),
            (
                "update_node",
                {
                    "node_id": "agent_1",
                    "params": {
                        "members": [
                            {
                                "name": "Researcher",
                                "description": "Looks things up.",
                                "new_agent": {"instructions": "Find sources."},
                            }
                        ]
                    },
                },
            ),
        ],
    ),
]
