"""Polling & ingress trigger nodes (Triggers v1.1).

These are `kind="trigger"` nodes: activation registers them (a Temporal
Schedule for polling, per-kind ingress rows for the rest) and each fire
injects the fetched/received items as the node's "main" input — `execute`
passes them through, exactly like `WebhookTriggerNode`. The node carries only
config + credential *references* (no secret material); the worker
resolves and decrypts credentials at fire time.

Split out of `utility.py` (which was getting long); registered through the
same `tamtree.nodes` entry point via `UTILITY_NODES`.
"""

from typing import ClassVar, override

from tamtree_plugin_sdk import ExecutionContext, Item, Node, NodeManifest

from tamtree_nodes._support import filter_param, node_manifest, payload_schema_param

__all__ = ["DigestTriggerNode", "PollTriggerNode"]


class PollTriggerNode(Node):
    """Generic polling trigger: on a Temporal-Schedule interval the worker
    fetches `url`, extracts items via `items_path`, deduplicates them against a
    durable per-trigger cursor, and starts a run for the new items. Optional
    HTTP auth resolves from the credential store (decrypted in the worker).
    `execute` passes the injected new items through (empty item on editor
    test-runs, like Manual)."""

    name: ClassVar[str] = "tamtree.poll_trigger"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.poll_trigger",
        display_name="Poll for new data",
        description="Checks an address on a schedule and starts the flow for anything new.",
        category="Triggers",
        kind="trigger",
        inputs=[],
        # Optional HTTP auth via the store — the flow supplies the credential
        # id (type -> id), never an inline secret. All three are optional;
        # the poll activity uses whichever one the flow supplies (at most one
        # kind of HTTP auth per poll). Covers token-in-header/query, HTTP basic,
        # and bearer feeds.
        credentials=[
            {"type": "api_key", "required": False},
            {"type": "basic_auth", "required": False},
            {"type": "bearer", "required": False},
        ],
        params=[
            {
                "name": "url",
                "label": "Address to check",
                "type": "string",
                "required": True,
                # The check happens outside any run — that is the whole point of
                # a poll — so there is no run data to reference. `items_path`
                # below is deliberately *not* flagged: it is read at the same
                # moment and is a real expression, because by then there is a
                # response to read.
                "literal_only": True,
                "description": "The HTTP address fetched on each check.",
            },
            {
                "name": "interval_minutes",
                "label": "How often to check (minutes)",
                "type": "number",
                "default": 5,
                "description": "Minutes between checks.",
            },
            {
                "name": "items_path",
                "label": "Where the items are",
                "type": "string",
                "description": (
                    "Expression selecting the list of items in the response, "
                    "e.g. {{ $json['items'] }}. Leave empty to treat the whole "
                    "response as one item (a top-level list becomes its elements)."
                ),
            },
            {
                "name": "dedupe_key",
                "label": "Unique field",
                "type": "string",
                "default": "id",
                # A field *name*, looked up with `item.get(...)` — not a path
                # and not an expression (`polling.py:_key`).
                "literal_only": True,
                "description": "The field on each item that says whether it has been seen before.",
            },
            {
                "name": "fire_mode",
                "label": "Start a run",
                "type": "options",
                "default": "batch",
                "options": [
                    {"value": "batch", "label": "Once for all new items"},
                    {"value": "per_item", "label": "Once per new item"},
                ],
            },
            {
                # Polling keeps overlap SKIP (a check that overruns the
                # next one must never double-fetch) and needs no catch-up — the
                # durable cursor means a missed check loses nothing, the next
                # one picks the items up. Jitter is the policy that does apply:
                # it spreads popular intervals across tenants (fairness).
                "name": "jitter_seconds",
                "label": "Spread the check time (seconds)",
                "type": "number",
                "default": 0,
                "description": (
                    "Run each check at a random moment up to N seconds after it is "
                    "due, instead of exactly on the interval."
                ),
            },
            # A poll item is the feed entry itself, so its fields are top-level
            # — unlike the webhook's wrapped {'body': …} shape.
            filter_param("{{ $json['status'] == 'open' }}"),
            payload_schema_param(),
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}


class DigestTriggerNode(Node):
    """Digest: the receiving end of a digest. *Add to Digest* steps in
    other workflows drop items into the digest named here; once a key goes
    quiet (or has waited long enough, or has enough items) the digest releases
    and this flow starts with one item:
    `{key, items, count, firstAt, lastAt, truncated}`.

    Nothing about it is scheduled or addressed — activation registers the name
    and the release rule, and the engine's `DigestWorkflow` starts the runs.
    `execute` passes the injected item through (an empty item on an editor
    test-run, like Manual)."""

    name: ClassVar[str] = "tamtree.digest_trigger"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.digest_trigger",
        display_name="Digest Trigger",
        description=(
            "Starts the flow once with everything collected by Add to Digest steps, "
            "after the items stop arriving."
        ),
        category="Triggers",
        kind="trigger",
        inputs=[],
        params=[
            {
                "name": "digest_name",
                "label": "Digest name",
                "type": "string",
                "required": True,
                # Registered at activation and chosen by name in Add to Digest,
                # before any run exists.
                "literal_only": True,
                "description": (
                    "The name Add to Digest steps choose to send items here. Letters, "
                    "digits, '-' and '_'; unique in this workspace."
                ),
            },
            {
                "name": "quiet_seconds",
                "label": "Release when quiet for (seconds)",
                "type": "number",
                "default": 900,
                "literal_only": True,
                "description": (
                    "Release a key's items once no new item has arrived for this long. "
                    "Each new item starts the wait again."
                ),
            },
            {
                "name": "max_wait_seconds",
                "label": "Wait at most (seconds)",
                "type": "number",
                "default": 3600,
                "literal_only": True,
                "description": (
                    "Release anyway once the first item has waited this long, so a "
                    "steady stream still goes out. At least the quiet period."
                ),
            },
            {
                "name": "max_items",
                "label": "Release after this many items",
                "type": "number",
                "default": 100,
                "max_value": 1000,
                "literal_only": True,
                "description": (
                    "Release straight away once this many items are waiting (up to 1,000)."
                ),
            },
            {
                "name": "fire_mode",
                "label": "Start a run",
                "type": "options",
                "default": "batch",
                "literal_only": True,
                "options": [
                    {"value": "batch", "label": "Once per key, with all its items"},
                    {"value": "per_key_item", "label": "Once per item"},
                ],
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": ctx.input_items() or [Item()]}
