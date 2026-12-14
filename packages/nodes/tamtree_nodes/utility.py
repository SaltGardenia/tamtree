"""Core utility nodes (semantics).

Programmatic nodes over the `ExecutionContext`: parameters resolve
their `{{ }}` expressions per item via `ctx.param(name, item=...)`; routing
nodes emit on named ports and downstream branches prune on un-emitted ports.
Wait's behavior lives in the workflow (durable timer + item
pass-through); its `execute()` mirrors the pass-through so the node
also behaves sanely outside a workflow.
"""

import json
from typing import Any, ClassVar, override

from tamtree_plugin_sdk import ExecutionContext, Item, Node, NodeManifest

__all__ = [
    "RESPONSE_CONTENT_TYPES",
    "RESPONSE_KEY",
    "ApprovalNode",
    "CrewNode",
    "ErrorTriggerNode",
    "FilterNode",
    "IfNode",
    "ManualTriggerNode",
    "MergeNode",
    "NoOpNode",
    "RespondToWebhookNode",
    "ScheduleTriggerNode",
    "SetNode",
    "SubworkflowNode",
    "SubworkflowTriggerNode",
    "SwitchNode",
    "WaitNode",
    "WebhookTriggerNode",
]

SWITCH_PORTS = 4  # Switch routes to named ports "0".."3"


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "",
        "description": "",
        # Palette section (display only — `category` is never persisted in a
        # FlowDefinition, a run_steps row or a port contract). "Flow" is the
        # fallback because an uncategorised utility usually turns out to be an
        # escape hatch out of the graph; every call site below still passes its
        # own, so the palette never silently depends on this.
        "category": "Flow",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


def _item(json: dict[str, Any], source: Item | None = None) -> Item:
    return Item.model_validate({"json": json, "binary": source.binary if source else None})


# The "what does this trigger send?" declaration, shared by the
# kinds whose payload only the author knows (manual/webhook/poll). Same value
# shape as `subworkflow_trigger.input_schema` — JSON Schema over an item's json
# payload — so one editor control and one mental model cover all of them.
#
# Unlike the sub-workflow trigger's, this one is **descriptive, not enforced**:
# nothing is rejected for failing to match. It exists so the very first step of
# a flow can offer real fields to pick from (pills) before the trigger
# has ever fired. Enforcing it would mean a webhook silently 4xx-ing a tenant's
# live events over a stale declaration — a much worse trade than a wrong pill.
#
# A factory, not a shared dict: the schema describes the item's *json payload*,
# and that shape differs per kind — a webhook wraps the request in
# {'body': …, 'headers': …, 'query': …}, a poll's item is the feed entry
# itself. A shared description would coach webhook authors into declaring
# fields the pills then reference at the wrong depth.
def _payload_schema_param(shape_note: str = "") -> dict[str, Any]:
    return {
        "name": "input_schema",
        "label": "Fields it sends to later steps",
        "type": "json",
        "description": (
            # The sentence leads with what this is *not*, because that is the
            # mistake authors actually make: a shape one line under a box that
            # wants JSON reads as the place to put the payload, and a flow
            # described but never supplied runs with `{}`. Said at the source,
            # so every surface that renders the manifest says it too.
            "This does not change what a test run starts with — set that under "
            "Test data. Optional JSON Schema describing the data this trigger "
            "produces, so later steps can offer its fields before it has ever "
            "run. Nothing is rejected for not matching." + shape_note
        ),
    }


# The ingress filter, shared by the kinds that receive items from
# outside (webhook/poll). Evaluated per item at ingress — an item that does not
# match starts no run at all, which is the point: it costs nothing.
#
# A factory for the same reason as the schema param: the in-product example is
# what authors copy, so it must match the kind's item shape — a webhook's
# request body sits under `$json['body']`, a poll's feed entry IS `$json`. A
# flat example on the webhook kind would make a copied filter compare a key
# that resolves to None, silently dropping every delivery.
#
# Field access is subscript-only (the expression language has no dot access on dicts), so the
# example must read `$json['status']`, never `$json.status`.
def _filter_param(example: str) -> dict[str, Any]:
    return {
        "name": "filter",
        "label": "Only start when",
        "type": "string",
        "description": (
            f"Optional condition each item must meet to start a run, e.g. "
            f"{example}. Items that do not match are ignored. "
            f"Leave empty to accept everything."
        ),
    }


class ManualTriggerNode(Node):
    name: ClassVar[str] = "tamtree.manual_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.manual_trigger",
        display_name="Manual Trigger",
        description="Starts the flow only when you run it, from the editor or the CLI.",
        category="Triggers",
        kind="trigger",
        inputs=[],
        params=[_payload_schema_param()],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        # Pass through any payload injected as the trigger's input — an eval
        # case's staged input, a CLI/editor run's payload — falling back to a
        # single empty item for a plain no-input manual run (mirrors the webhook
        # trigger). Without this a manual-trigger flow can never receive input.
        return {"main": ctx.input_items() or [Item()]}


class WebhookTriggerNode(Node):
    """Webhook trigger: the ingress persists the inbound request as the
    run's trigger items (auth headers already stripped) and the engine
    injects them as this node's "main" input — execute passes them through.
    `respond` picks the respond mode the ingress serves."""

    name: ClassVar[str] = "tamtree.webhook_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.webhook_trigger",
        display_name="Webhook Trigger",
        description="Starts the flow when an HTTP request hits its URL.",
        category="Triggers",
        kind="trigger",
        inputs=[],
        credentials=[{"type": "webhook_secret", "required": False}],
        params=[
            {
                "name": "path",
                "label": "Path",
                "type": "string",
                "required": True,
                # Copied into the `webhooks` registry at activation, before any
                # run exists — there is nothing for an expression to read.
                "literal_only": True,
                "description": "The URL is /webhook/<path>; keep it long and unguessable.",
            },
            {
                # Payload authentication. Checked at ingress before the
                # filter, the stored sample or any run; the secret is the
                # trigger's `webhook_secret` credential.
                "name": "verify",
                "label": "Verify sender",
                "type": "options",
                "default": "none",
                "options": [
                    {"value": "none", "label": "No check (the URL is the secret)"},
                    {
                        "value": "hmac_sha256",
                        "label": "Signed (X-Tamtree-Signature, HMAC-SHA256)",
                    },
                    {"value": "shared_secret", "label": "Secret header (X-Tamtree-Secret)"},
                ],
                "literal_only": True,
                "description": (
                    "Signed: the sender sends X-Tamtree-Timestamp and "
                    "X-Tamtree-Signature = sha256=HMAC(secret, '<timestamp>.<body>'), "
                    "and deliveries older than 5 minutes are refused. Needs a "
                    "Webhook signing secret credential."
                ),
            },
            {
                "name": "respond",
                "label": "Respond",
                "type": "options",
                "default": "immediately",
                "options": [
                    {"value": "immediately", "label": "Right away (poll for the result)"},
                    {"value": "when_finished", "label": "When the flow finishes"},
                ],
            },
            {
                "name": "idempotency_header",
                "label": "Idempotency header",
                "type": "string",
                # Names a header on the *inbound* request, read by the ingress
                # before the run it might start.
                "literal_only": True,
                "description": (
                    "Optional request header (e.g. X-Idempotency-Key) whose value "
                    "makes redeliveries safe: a repeat with the same value returns "
                    "the original run instead of starting a new one."
                ),
            },
            # The webhook item wraps the request: the payload the caller sent is
            # `$json['body']`, next to `headers` and `query` — both the filter
            # example and the schema note must say so, or a copied filter/pill
            # compares a top-level key that is never there.
            _filter_param("{{ $json['body']['status'] == 'open' }}"),
            _payload_schema_param(
                " A webhook's data is {'body': …, 'headers': …, 'query': …} — "
                "declare those top-level keys (the request payload goes under "
                "'body'), not the payload's own fields."
            ),
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}


class ScheduleTriggerNode(Node):
    """Cron trigger: activation creates a Temporal Schedule from the
    `cron` param; each fire creates a run whose trigger items — if the fire
    recorded any — are injected like any other trigger's. Execute passes them
    through (empty item on editor test-runs, like Manual).

    `overlap`/`catchup_minutes`/`jitter_seconds` expose the
    Temporal schedule policy the registration used to hard-code (overlap SKIP,
    no catch-up, no jitter — still the defaults)."""

    name: ClassVar[str] = "tamtree.schedule_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.schedule_trigger",
        display_name="Schedule Trigger",
        description="Starts the flow on a repeating schedule.",
        category="Triggers",
        kind="trigger",
        inputs=[],
        params=[
            {
                "name": "cron",
                "label": "Cron expression",
                "type": "string",
                "required": True,
                # Handed to Temporal at activation. The schedule outlives every
                # run it starts, so no run's data is in scope here.
                "literal_only": True,
                "description": "Five fields: minute hour day-of-month month day-of-week.",
            },
            {
                "name": "timezone",
                "label": "Time zone",
                "type": "string",
                "default": "UTC",
                "literal_only": True,  # read with `cron`, at the same moment
                "description": "IANA name, e.g. Europe/Berlin.",
            },
            {
                "name": "overlap",
                "label": "If the previous run is still going",
                "type": "options",
                "default": "skip",
                "options": [
                    {"value": "skip", "label": "Skip if the previous run is still going"},
                    {"value": "buffer_one", "label": "Queue one and run it after"},
                    {"value": "allow", "label": "Run anyway, in parallel"},
                ],
                "description": (
                    "What to do when the schedule comes round again before the "
                    "last run finished. Running in parallel does not raise your "
                    "workspace's run limit — that limit still applies."
                ),
            },
            {
                "name": "catchup_minutes",
                "label": "Catch up on missed schedules (minutes)",
                "type": "number",
                "default": 0,
                "description": (
                    "If Tamtree was down, run schedules missed in the last N "
                    "minutes once it is back. 0 means skip anything missed."
                ),
            },
            {
                "name": "jitter_seconds",
                "label": "Spread the start time (seconds)",
                "type": "number",
                "default": 0,
                "description": (
                    "Start each run at a random moment up to N seconds after the "
                    "scheduled time. Useful on popular times like the top of the hour."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}


class NoOpNode(Node):
    name: ClassVar[str] = "tamtree.noop"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.noop",
        display_name="No Operation",
        description="Passes items through unchanged.",
        category="Logic",
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items()}


class SetNode(Node):
    name: ClassVar[str] = "tamtree.set"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.set",
        display_name="Set Fields",
        description="Sets or edits fields on every item; values may use expressions.",
        category="Data",
        params=[
            {
                "name": "fields",
                "label": "Fields",
                "type": "json",
                "default": {},
                "description": (
                    "Each key becomes a field on every item. A value is text, "
                    "or a reference to an earlier step's data."
                ),
            },
            {
                "name": "keep_only_set",
                "label": "Keep only set fields",
                "type": "boolean",
                "default": False,
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        keep_only_set = bool(ctx.param("keep_only_set"))
        outputs: list[Item] = []
        for item in ctx.input_items():
            fields = ctx.param("fields", item=item) or {}
            if not isinstance(fields, dict):
                raise ValueError("'fields' must resolve to an object of name -> value")
            json_ = {} if keep_only_set else dict(item.json_)
            json_.update(fields)
            outputs.append(_item(json_, item))
        return {"main": outputs}


class IfNode(Node):
    name: ClassVar[str] = "tamtree.if"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.if",
        display_name="If",
        description="Routes each item to the true or false branch.",
        category="Logic",
        outputs=[{"name": "true"}, {"name": "false"}],
        params=[{"name": "condition", "label": "Condition", "type": "string", "required": True}],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routed: dict[str, list[Item]] = {"true": [], "false": []}
        for item in ctx.input_items():
            port = "true" if ctx.param("condition", item=item) else "false"
            routed[port].append(item)
        return {port: items for port, items in routed.items() if items}


class SwitchNode(Node):
    name: ClassVar[str] = "tamtree.switch"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.switch",
        display_name="Switch",
        description=(
            "Routes each item to the output whose case matches the value; "
            "items matching no case are dropped."
        ),
        category="Logic",
        outputs=[{"name": str(index)} for index in range(SWITCH_PORTS)],
        params=[
            {"name": "value", "label": "Value", "type": "string", "required": True},
            {
                "name": "cases",
                "label": "Cases",
                "type": "json",
                "default": [],
                "description": f"Up to {SWITCH_PORTS} values matched by equality, in port order.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routed: dict[str, list[Item]] = {}
        for item in ctx.input_items():
            cases = ctx.param("cases", item=item) or []
            if not isinstance(cases, list):
                raise ValueError("'cases' must resolve to a list")
            value = ctx.param("value", item=item)
            for index, case in enumerate(cases[:SWITCH_PORTS]):
                if value == case:
                    routed.setdefault(str(index), []).append(item)
                    break
        return routed


class MergeNode(Node):
    name: ClassVar[str] = "tamtree.merge"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.merge",
        display_name="Merge",
        description="Combines two branches into one stream of items.",
        category="Logic",
        inputs=[{"name": "main"}, {"name": "secondary"}],
        params=[
            {
                "name": "mode",
                "label": "Mode",
                "type": "options",
                "default": "append",
                "options": [{"value": "append", "label": "Append"}],
            }
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items("main") + ctx.input_items("secondary")}


class FilterNode(Node):
    name: ClassVar[str] = "tamtree.filter"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.filter",
        display_name="Filter",
        description="Keeps only the items whose condition is true.",
        category="Logic",
        params=[{"name": "condition", "label": "Condition", "type": "string", "required": True}],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        kept = [item for item in ctx.input_items() if ctx.param("condition", item=item)]
        return {"main": kept}


class ApprovalNode(Node):
    """Registered as `tamtree.approval` — the reserved type the engine parks
    on until a person decides (in a pipeline, not only in a crew).

    The run transitions to `awaiting_human`, the workflow waits on the same
    `human_input` signal a crew parks on, and the decision routes the step's
    items to `approved` or `rejected`. Two named ports rather than the `error`
    port on purpose: a rejection is a business outcome ("the draft was not good
    enough"), not a node failure, and routing it through `error` would entangle
    it with `on_error`/`retry_on_fail`. `execute()` never runs (the workflow
    intercepts the "approval" role), but fails loudly if it somehow does."""

    name: ClassVar[str] = "tamtree.approval"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.approval",
        display_name="Approval",
        description="Pauses the run until someone approves or rejects, then continues.",
        category="Human",
        outputs=[{"name": "approved"}, {"name": "rejected"}],
        params=[
            {
                "name": "title",
                "label": "Headline",
                "type": "string",
                "default": "Approval needed",
                "description": "What the reviewer sees first, e.g. 'Send this refund?'.",
            },
            {
                "name": "message",
                "label": "Context for the reviewer",
                "type": "string",
                "default": "",
                "description": (
                    "What they need in order to decide. Expressions resolve here against "
                    "this step's first input item, e.g. {{ $json['amount'] }}."
                ),
            },
            {
                "name": "subject",
                "label": "What exactly is approved",
                "type": "string",
                "default": "",
                "description": (
                    "A short identifier for the thing being decided — an invoice number, a "
                    "content digest — shown to the reviewer and recorded with the decision, "
                    "so the audit says what was approved and not only that something was. "
                    "Expressions resolve against the first input item."
                ),
            },
            {
                "name": "preview",
                "label": "Attachment to preview",
                "type": "string",
                "default": "",
                "description": (
                    "The attachment the reviewer should watch, hear or see before deciding, "
                    "e.g. video. Leave blank to offer every video, audio or image attachment "
                    "the step is holding (up to six)."
                ),
            },
            {
                "name": "timeout_s",
                "label": "Wait for",
                "type": "number",
                "default": 86400,
                "description": (
                    "Seconds to wait for a decision; 0 waits forever. Like the Wait step's "
                    "delay this reads the stored value — {{ }} expressions do not resolve "
                    "here, so it cannot depend on upstream data."
                ),
            },
            {
                "name": "on_timeout",
                "label": "If nobody answers",
                "type": "options",
                "default": "reject",
                "options": [
                    {"value": "reject", "label": "Reject"},
                    {"value": "approve", "label": "Approve"},
                ],
                "description": (
                    "An approval gate is never auto-approved by default: silence rejects. "
                    "Approve exists only as a deliberate choice — pick it and you are "
                    "saying nobody's answer means yes."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("approval nodes park in the workflow, not in an activity")


class WaitNode(Node):
    """Registered as `tamtree.wait` — the reserved type the engine turns
    into a durable `workflow.sleep` timer; items pass through."""

    name: ClassVar[str] = "tamtree.wait"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.wait",
        display_name="Wait",
        description=(
            "Pauses the flow for a duration, until a moment, or until a webhook is called,"
            " then carries on."
        ),
        category="Logic",
        params=[
            {
                "name": "mode",
                "label": "Wait",
                "type": "options",
                "default": "duration",
                "options": [
                    {"value": "duration", "label": "For a duration"},
                    {"value": "until", "label": "Until a moment"},
                    {"value": "webhook", "label": "Until a webhook is called"},
                ],
            },
            {
                "name": "seconds",
                "label": "Seconds",
                "type": "number",
                "default": 0,
                "display_options": {"show": {"mode": ["duration"]}},
            },
            {
                "name": "until",
                "label": "Until",
                "type": "string",
                "default": "",
                "display_options": {"show": {"mode": ["until"]}},
                "description": (
                    "An ISO-8601 moment, e.g. 2026-08-01T09:00:00Z; no zone is read as "
                    "UTC. A moment already past does not wait. Like Seconds, this reads "
                    "the stored value — {{ }} expressions do not resolve here, so the "
                    "delay cannot depend on upstream data."
                ),
            },
            # The flow stops here until something calls this step's
            # resume URL — send it from an earlier step with
            # {{ $execution.resume_url }}. The callback's JSON body becomes this
            # step's one output item.
            {
                "name": "max_wait_s",
                "label": "Give up after (seconds)",
                "type": "number",
                "default": 86400,
                "max_value": 7 * 24 * 3600,
                "display_options": {"show": {"mode": ["webhook"]}},
                "description": (
                    "How long to wait for the call. Send the URL from an earlier step with"
                    " {{ $execution.resume_url }}; the JSON it is called with becomes this"
                    " step's output."
                ),
            },
            {
                "name": "on_timeout",
                "label": "If nobody calls",
                "type": "options",
                "default": "fail",
                "options": [
                    {"value": "fail", "label": "Fail the step"},
                    {"value": "continue", "label": "Carry on with the items it received"},
                ],
                "display_options": {"show": {"mode": ["webhook"]}},
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items()}


class CrewNode(Node):
    """Registered as `tamtree.crew` — the reserved type the engine runs as a
    child `CrewWorkflow` (crew-as-node), not as an activity. It
    references a published crew flow by id; the workflow pins that flow's
    version and routes the child to `tq-crew`. The crew's final answer lands
    as this node's "main" output. `execute()` never runs (the workflow
    intercepts the "crew" role before dispatching an activity), but mirrors
    the WaitNode pattern of failing loudly if it somehow does."""

    name: ClassVar[str] = "tamtree.crew"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.crew",
        display_name="Crew",
        description="Runs a whole crew as one step; its final answer becomes this step's output.",
        category="Flow",
        params=[
            {
                "name": "crew_flow_id",
                "label": "Crew",
                # Same key, same stored value (the flow id string) — only the
                # control changes, so every stored definition, golden, template
                # and the crew-side "run this crew as a step" shortcut keep
                # working untouched.
                "type": "crew_reference",
                "required": True,
                # The step has no message param of its own, so say where
                # the crew's opening message comes from.
                "description": (
                    "The published crew to run at this step. It reads its message from the"
                    " items it receives: a `message`, `text` or `prompt` field."
                ),
            },
            {
                "name": "max_cost_usd",
                "label": "Cost limit (USD)",
                "type": "number",
                "description": (
                    "Stop the crew once this step has spent this much. Replaces the crew's"
                    " own limit here; leave empty to keep it."
                ),
            },
            {
                # Named like the Code step's, so later steps can offer
                # these fields before the step has run.
                "name": "output_schema",
                "label": "Answer shape",
                "type": "json",
                "description": (
                    "Fields the crew answers with; they become this step's output, so"
                    " later steps can read them. Replaces the crew's own answer shape"
                    " here; leave empty to keep it."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("crew nodes run as child workflows, not activities")


class SubworkflowTriggerNode(Node):
    """Sub-workflow trigger: marks a pipeline as callable from a parent
    flow's Run Sub-workflow step and declares the input contract. The parent's
    staging activity validates each incoming item against `input_schema`
    (JSON Schema, optional) before the child runs, and injects the items as
    this node's "main" input — execute passes them through (empty item on
    editor test-runs, like Manual)."""

    name: ClassVar[str] = "tamtree.subworkflow_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.subworkflow_trigger",
        display_name="Sub-workflow Trigger",
        description="Starts the flow when another flow runs it as a step.",
        category="Triggers",
        kind="trigger",
        inputs=[],
        params=[
            {
                "name": "input_schema",
                "label": "Expected input",
                "type": "json",
                "description": (
                    "Optional JSON Schema each incoming item must match; "
                    "leave empty to accept anything."
                ),
            }
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}


class SubworkflowNode(Node):
    """Registered as `tamtree.subworkflow` — the reserved type the engine runs
    as a child `PipelineWorkflow` (Execute Sub-workflow), not as an
    activity. It references a published pipeline flow that carries a
    Sub-workflow Trigger; this step's input items become the child's trigger
    items (validated against the trigger's input schema) and the child's last
    output becomes this step's output. `execute()` never runs (the workflow
    intercepts the "subflow" role), but fails loudly if it somehow does."""

    name: ClassVar[str] = "tamtree.subworkflow"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.subworkflow",
        display_name="Run Sub-workflow",
        description="Runs another flow as one step; its output becomes this step's output.",
        category="Flow",
        params=[
            {
                "name": "flow_id",
                "label": "Sub-workflow",
                # The Loop node's picker, verbatim: both params name a
                # *published pipeline* carrying a Sub-workflow Trigger, and
                # `build_plan` resolves both statically at plan time, so an
                # expression here never resolved anyway. Same key, same stored
                # value (the flow id string) — only the control changes, so
                # every stored definition, golden and template keeps working,
                # exactly as the Crew node's `crew_reference` switch did.
                "type": "loop_body_reference",
                "required": True,
                "description": (
                    "The published flow to run at this step; it must start "
                    "with a Sub-workflow Trigger."
                ),
            }
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("sub-workflow nodes run as child workflows, not activities")


class LoopNode(Node):
    """Registered as `tamtree.loop` — the reserved type the engine runs as a
    *repeated* child `PipelineWorkflow` (Loop), not as an activity. The
    loop body is a separate published pipeline carrying a Sub-workflow
    Trigger, run once per pass; the graph itself stays acyclic, so branch
    pruning, `nodes_in_order` and every determinism golden are untouched.

    Two modes share the machinery. `for_each` hands the body one batch of this
    step's input items per pass and concatenates every pass's output;
    `while` feeds each pass's output back in as the next pass's input and
    emits only the last one, repeating while the condition holds. `execute()`
    never runs (the workflow intercepts the "loop" role), but fails loudly if
    it somehow does.

    Three output ports, and the third is the one that answers "what happened to
    item 37". `main` concatenates the passes' *items*, so a pass that emitted
    none vanishes from it; `failed` holds only the passes that broke, and only
    under `on_item_error: skip`. `status` emits exactly one item per pass
    regardless — its iteration, its outcome, the input it was given and the
    output it produced — because the correlation between the two is not
    recoverable downstream (`Merge` appends, it does not zip)."""

    name: ClassVar[str] = "tamtree.loop"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.loop",
        display_name="Loop",
        description=(
            "Runs another flow repeatedly — once per batch of input items, "
            "or again and again until a condition stops being true."
        ),
        category="Flow",
        outputs=[{"name": "main"}, {"name": "failed"}, {"name": "status"}],
        params=[
            {
                "name": "flow_id",
                "label": "Loop body",
                "type": "loop_body_reference",
                "required": True,
                "description": (
                    "The published flow to run each pass; it must start with a "
                    "Sub-workflow Trigger."
                ),
            },
            {
                "name": "mode",
                "label": "Repeat",
                "type": "options",
                "default": "for_each",
                "options": [
                    {"value": "for_each", "label": "Once per batch of items"},
                    {"value": "while", "label": "While a condition holds"},
                ],
            },
            {
                "name": "batch_size",
                "label": "Items per pass",
                "type": "number",
                "default": 1,
                "display_options": {"show": {"mode": ["for_each"]}},
                "description": "How many input items each pass of the body receives.",
            },
            {
                "name": "condition",
                "label": "Repeat while",
                "type": "string",
                "default": "",
                "display_options": {"show": {"mode": ["while"]}},
                "description": (
                    "Checked AFTER each pass, so the body always runs at least once; "
                    "the loop repeats while this is truthy. It reads the pass's output "
                    "($json is the first output item) and the run's variables ($vars, "
                    "read-only and unchanging for the whole loop — the signal that stops "
                    "the loop has to come out of the body). Fields are read by subscript, "
                    "e.g. {{ $json['draft_ready'] != \"YES\" }}."
                ),
            },
            {
                "name": "max_iterations",
                "label": "Maximum passes",
                "type": "number",
                "default": 25,
                "description": "Safety cap on how many times the body runs (1 to 500).",
            },
            {
                "name": "on_max_iterations",
                "label": "When the cap is reached",
                "type": "options",
                "default": "fail",
                "options": [
                    {"value": "fail", "label": "Fail the run"},
                    {"value": "continue", "label": "Carry on with what fits"},
                ],
                # Shown for both modes. It used to be gated on `while`, which
                # left `for_each` with no policy at all — so a list longer than
                # the cap was silently cut short and the run went green. Both
                # modes now answer the same question; only the reason differs.
                "description": (
                    "Once per batch: fail if the list needs more passes than the cap allows — "
                    "checked before the first pass, so nothing is half-processed; carry on is "
                    'the deliberate "just the first N" pattern. While a condition holds: fail '
                    "says the condition never came true and that is a defect; carry on is the "
                    'deliberate "at most N rounds" pattern.'
                ),
            },
            {
                "name": "on_item_error",
                "label": "When a pass fails",
                "type": "options",
                "default": "stop",
                "options": [
                    {"value": "stop", "label": "Stop the loop"},
                    {"value": "skip", "label": "Skip that batch and carry on"},
                ],
                "display_options": {"show": {"mode": ["for_each"]}},
                "description": (
                    "Skip sends one error item to the 'failed' output and moves to the "
                    "next batch, so one bad item does not lose the other ninety-nine."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        raise AssertionError("loop nodes run as child workflows, not activities")


#: The key a Return step stamps its envelope under, read back by
#: `collect_loop_iteration` and `persist_subflow_node_output`. Same underscore
#: convention as `_response`, `_check` and `_approval`.
RETURN_KEY = "_return"

#: The outcomes a Return step offers by name. `failed` is deliberately one of
#: them: a body that decides its work did not succeed should fail its pass
#: through the caller's `on_item_error` exactly as a crash would, rather than
#: reporting success with a sad message attached.
RETURN_STATUSES = ("succeeded", "skipped", "failed")


class ReturnNode(Node):
    """Ends a sub-workflow or loop body by saying what it produced, and how it went.

    Without it the caller guesses: the pass's output is whichever node sorts
    last in `nodes_in_order` with a non-empty `main`, which is wrong in two
    ordinary shapes. A body that ends in a notification returns the Slack API's
    reply; a body whose worker legitimately emits nothing falls back further
    still and returns the **trigger's** items, so the caller is handed the
    pass's own input dressed up as its output. Neither is visible from the
    caller, and the tie-break in `nodes_in_order` is the editor's node list
    order, so which tail wins can change when an unrelated step is dropped on
    the canvas.

    It also carries the thing no engine can infer: whether the body *meant* to
    do nothing. "Skipped — already indexed" and "processed 42 chunks" both look
    like success from outside, and only the body knows the difference.

    A shaping node, like Respond to Webhook — an ordinary activity, no engine
    role. `status` and `message` resolve against the FIRST input item, because
    one pass has one outcome; `data` is per item, because a pass may legitimately
    return many."""

    name: ClassVar[str] = "tamtree.return"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.return",
        display_name="Return",
        description="Ends a sub-workflow or loop body with the result and outcome it chooses.",
        category="Flow",
        params=[
            {
                "name": "status",
                "label": "Outcome",
                "type": "string",
                "default": "succeeded",
                "description": (
                    "How this pass went: succeeded, skipped, or failed — or a word of your "
                    "own. It lands on the caller's status output. An expression works, e.g. "
                    "{{ 'skipped' if $json['already_done'] else 'succeeded' }}."
                ),
            },
            {
                "name": "message",
                "label": "Note",
                "type": "string",
                "default": "",
                "description": (
                    "A short human-readable reason, shown beside the outcome — "
                    '"already indexed", "no rows matched".'
                ),
            },
            {
                "name": "source",
                "label": "Return",
                "type": "options",
                "default": "items",
                "options": [
                    {"value": "items", "label": "The items reaching this step"},
                    {"value": "json", "label": "JSON you write below"},
                    {"value": "none", "label": "Nothing"},
                ],
            },
            {
                "name": "data",
                "label": "Result",
                "type": "json",
                "default": {},
                "display_options": {"show": {"source": ["json"]}},
                "description": "Resolved per item, so one pass can return many results.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        first = items[0] if items else Item()
        status = str(ctx.param("status", item=first) or "succeeded").strip() or "succeeded"
        message = str(ctx.param("message", item=first) or "").strip()
        source = str(ctx.param("source", item=first) or "items")
        envelope: dict[str, Any] = {"status": status}
        if message:
            envelope["message"] = message

        if source == "none":
            # An explicit empty return still has to leave *something* behind, or
            # the caller's fallback walks back up the body and echoes the input
            # — the exact defect this node exists to remove. One envelope-only
            # item says "nothing, deliberately" in a way an empty list cannot.
            return {"main": [Item.model_validate({"json": {RETURN_KEY: envelope}})]}

        if source == "json":
            return {
                "main": [
                    Item.model_validate(
                        {
                            "json": {
                                **_as_json_object(ctx.param("data", item=item)),
                                RETURN_KEY: envelope,
                            },
                            "binary": item.binary,
                        }
                    )
                    for item in (items or [Item()])
                ]
            }

        return {
            "main": [
                Item.model_validate(
                    {"json": {**item.json_, RETURN_KEY: envelope}, "binary": item.binary}
                )
                for item in (items or [Item()])
            ]
        }


#: The key the respond node stamps its envelope under, and the key the webhook
#: ingress reads back off the persisted step output. A leading underscore so it
#: cannot collide with an author's own field, the same convention Check's
#: `_check` and the approval gate's `_approval` follow.
RESPONSE_KEY = "_response"

#: `source` → the `content-type` the ingress sends when the author set none.
#: `none` is absent on purpose: an empty body has no type to declare.
RESPONSE_CONTENT_TYPES = {
    "items": "application/json",
    "json": "application/json",
    "text": "text/plain; charset=utf-8",
}


class RespondToWebhookNode(Node):
    """Respond to Webhook: the author decides what the webhook caller
    gets back, instead of being handed whichever node happened to sort last.

    A pure shaping node — it runs as an ordinary activity and the ingress reads
    its persisted output, so there is no engine change behind it. Items pass
    through on `main` (the run carries on after the response is decided) with
    the envelope stamped onto the first one under `_response`.

    `body`, `headers` and `status_code` resolve against the **first** input
    item, not per item: there is exactly one HTTP response no matter how many
    items flow through, and resolving per item would silently discard all but
    one answer."""

    name: ClassVar[str] = "tamtree.respond_to_webhook"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.respond_to_webhook",
        display_name="Respond to Webhook",
        description="Sets the HTTP response this run's webhook caller receives.",
        category="Flow",
        params=[
            {
                "name": "source",
                "label": "Response body",
                "type": "options",
                "default": "items",
                "options": [
                    {"value": "items", "label": "The items reaching this step"},
                    {"value": "json", "label": "JSON you write below"},
                    {"value": "text", "label": "Text you write below"},
                    {"value": "none", "label": "Empty (for a 204)"},
                ],
            },
            {
                "name": "body",
                "label": "Body",
                "type": "json",
                "default": {},
                "display_options": {"show": {"source": ["json", "text"]}},
                "description": (
                    "Expressions resolve here against this step's FIRST input item, "
                    "e.g. {{ $json['order_id'] }} — one request gets one response."
                ),
            },
            {
                "name": "status_code",
                "label": "Status code",
                "type": "number",
                "default": 200,
                "description": "Any code from 100 to 599; anything else falls back to 200.",
            },
            {
                "name": "headers",
                "label": "Headers",
                "type": "json",
                "default": {},
                "description": (
                    "Extra response headers. Content-Type is set from the body kind "
                    "unless you name it here."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        first = items[0] if items else None
        source = str(ctx.param("source", item=first) or "items")

        body: Any
        if source == "none":
            body = None
        elif source == "items":
            body = [item.json_ for item in items]
        else:
            raw = ctx.param("body", item=first)
            body = raw if source == "json" else _as_text(raw)

        headers = ctx.param("headers", item=first) or {}
        if not isinstance(headers, dict):
            raise ValueError("'headers' must resolve to an object of name -> value")
        content_type = RESPONSE_CONTENT_TYPES.get(source)
        if content_type and not any(name.lower() == "content-type" for name in headers):
            headers = {"content-type": content_type, **headers}

        # Unset params resolve to None (the engine reads the stored
        # definition, it does not fill in manifest defaults), so a hand-written
        # flow that names no status code still gets 200 rather than a null the
        # ingress has to guess about. Whether the number is a *legal* status is
        # the ingress's business: the stored doc is author data crossing a
        # trust boundary, and it clamps whatever it finds.
        status_code = ctx.param("status_code", item=first)
        envelope = {
            "status_code": 200 if status_code is None else status_code,
            "headers": {str(name): str(value) for name, value in headers.items()},
            "body": body,
        }

        if first is not None and RESPONSE_KEY in first.json_:
            # An upstream Respond to Webhook already decided this run's answer.
            # The ingress takes the earliest respond step, so this one is dead —
            # say so rather than let the author wonder why their second one had
            # no effect. Only the linear case is detectable; two respond nodes on
            # separate branches never meet, and the ingress's ordering rule is
            # what makes even that deterministic.
            ctx.logger.warning(
                "an earlier Respond to Webhook already set this run's response; "
                "this step's response will not be sent"
            )

        if not items:
            return {"main": [_item({RESPONSE_KEY: envelope})]}
        return {"main": [_item({**items[0].json_, RESPONSE_KEY: envelope}, items[0]), *items[1:]]}


def _as_json_object(value: Any) -> dict[str, Any]:
    """A `json` param as the mapping a Return step merges onto its item.

    Empty rather than fatal for anything that is not an object, matching how
    `knowledge_upsert` treats a broken metadata param: a malformed Result costs
    that pass its payload, while raising would cost the whole run — and the
    envelope, which is the part the caller reads, survives either way."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        try:
            value = json.loads(text)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _as_text(value: Any) -> str:
    """`source: text` renders whatever the body param resolved to. A string is
    already the answer; anything else is serialized rather than `repr`'d, so a
    body left as the param's `{}` default reads as `{}` and not as Python."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value)


class ErrorTriggerNode(Node):
    """Error workflows: the entry node of an error-handler pipeline.
    When a flow that names this pipeline in its settings fails, the engine
    starts a run of this flow with the error payload as the trigger items —
    execute passes them through (empty item on editor test-runs)."""

    name: ClassVar[str] = "tamtree.error_trigger"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.error_trigger",
        display_name="Error Trigger",
        description="Starts the flow when another flow fails and names this one as its handler.",
        category="Triggers",
        kind="trigger",
        inputs=[],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}
