"""Helpers the built-in nodes share: manifest defaults, item construction,
and the trigger params several trigger kinds declare.

Package-internal (the module's leading underscore says so); nothing outside
`tamtree_nodes` imports it.
"""

from typing import Any

from tamtree_plugin_sdk import Item, NodeManifest

__all__ = ["filter_param", "make_item", "node_manifest", "payload_schema_param"]


def node_manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "",
        "description": "",
        # Palette section (display only — `category` is never persisted in a
        # FlowDefinition, a run_steps row or a port contract). "Flow" is the
        # fallback because an uncategorised utility usually turns out to be an
        # escape hatch out of the graph; every call site still passes its own,
        # so the palette never silently depends on this.
        "category": "Flow",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


def make_item(json: dict[str, Any], source: Item | None = None) -> Item:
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
def payload_schema_param(shape_note: str = "") -> dict[str, Any]:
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
def filter_param(example: str) -> dict[str, Any]:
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
