"""Acceptance: per-node tests for the data/routing utility nodes,
including If/Switch port routing (untaken branches emit nothing, so the
engine prunes them)."""

from typing import Any

import pytest
from tamtree_nodes import (
    UTILITY_NODES,
    ApprovalNode,
    CrewNode,
    FilterNode,
    IfNode,
    ManualTriggerNode,
    MergeNode,
    NoOpNode,
    RespondToWebhookNode,
    ScheduleTriggerNode,
    SetNode,
    SwitchNode,
    WaitNode,
    WebhookTriggerNode,
)
from tamtree_nodes.testing import NodeTestContext
from tamtree_nodes.utility import RESPONSE_KEY
from tamtree_plugin_sdk import Item


def _items(*jsons: dict[str, Any]) -> list[Item]:
    return [Item.model_validate({"json": json}) for json in jsons]


async def test_manual_trigger_emits_one_empty_item() -> None:
    outputs = await ManualTriggerNode().execute(NodeTestContext())
    assert [item.json_ for item in outputs["main"]] == [{}]


async def test_manual_trigger_passes_injected_items_through() -> None:
    # An eval case / CLI / editor run stages a payload as the trigger's input;
    # the manual trigger must pass it through, not discard it.
    ctx = NodeTestContext(inputs={"main": _items({"body": "hello"})})
    outputs = await ManualTriggerNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"body": "hello"}]


async def test_webhook_trigger_passes_injected_items_through() -> None:
    ctx = NodeTestContext(inputs={"main": _items({"body": {"order": 1}})})
    outputs = await WebhookTriggerNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"body": {"order": 1}}]
    # No injected trigger doc (editor test-run): one empty item, like Manual.
    empty = await WebhookTriggerNode().execute(NodeTestContext())
    assert [item.json_ for item in empty["main"]] == [{}]


async def test_noop_passes_items_through() -> None:
    items = _items({"a": 1}, {"b": 2})
    ctx = NodeTestContext(inputs={"main": items})
    outputs = await NoOpNode().execute(ctx)
    assert outputs == {"main": items}


async def test_wait_passes_items_through_and_is_the_reserved_type() -> None:
    items = _items({"a": 1})
    outputs = await WaitNode().execute(NodeTestContext(inputs={"main": items}))
    assert outputs == {"main": items}
    assert WaitNode.manifest.name == "tamtree.wait"  # engine durable-timer contract


async def test_set_merges_fields_and_preserves_binary() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"keep": 1, "old": "x"})},
        params={"fields": {"added": True, "old": "y"}, "keep_only_set": False},
    )
    outputs = await SetNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"keep": 1, "old": "y", "added": True}]


async def test_set_keep_only_set_drops_other_fields() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"old": 1})},
        params={"fields": {"fresh": 2}, "keep_only_set": True},
    )
    outputs = await SetNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"fresh": 2}]


async def test_if_routes_per_item_and_untaken_port_is_not_emitted() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"x": 5}, {"x": 1})},
        params={"condition": lambda item: item is not None and item.json_["x"] > 3},
    )
    outputs = await IfNode().execute(ctx)
    assert [item.json_ for item in outputs["true"]] == [{"x": 5}]
    assert [item.json_ for item in outputs["false"]] == [{"x": 1}]

    all_true = NodeTestContext(
        inputs={"main": _items({"x": 5})},
        params={"condition": lambda item: True},
    )
    outputs = await IfNode().execute(all_true)
    assert "false" not in outputs  # un-emitted port -> downstream branch prunes


async def test_switch_routes_by_case_index_and_drops_unmatched() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"k": "b"}, {"k": "a"}, {"k": "zzz"})},
        params={
            "value": lambda item: item.json_["k"] if item else None,
            "cases": ["a", "b", "c"],
        },
    )
    outputs = await SwitchNode().execute(ctx)
    assert [item.json_ for item in outputs["0"]] == [{"k": "a"}]
    assert [item.json_ for item in outputs["1"]] == [{"k": "b"}]
    assert "2" not in outputs  # no item matched case "c"
    assert "3" not in outputs  # unmatched items are dropped


async def test_merge_appends_both_inputs_in_order() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"a": 1}), "secondary": _items({"b": 2})},
        params={"mode": "append"},
    )
    outputs = await MergeNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"a": 1}, {"b": 2}]


async def test_filter_keeps_only_matching_items() -> None:
    ctx = NodeTestContext(
        inputs={"main": _items({"n": 1}, {"n": 2}, {"n": 3})},
        params={"condition": lambda item: item is not None and item.json_["n"] % 2 == 1},
    )
    outputs = await FilterNode().execute(ctx)
    assert [item.json_ for item in outputs["main"]] == [{"n": 1}, {"n": 3}]


def test_every_utility_node_declares_a_valid_manifest() -> None:
    names = {node.manifest.name for node in UTILITY_NODES}
    assert names == {
        "tamtree.manual_trigger",
        "tamtree.webhook_trigger",
        "tamtree.schedule_trigger",
        "tamtree.poll_trigger",
        "tamtree.digest_trigger",
        "tamtree.digest_add",
        "tamtree.noop",
        "tamtree.app",
        "tamtree.cloud_function",
        "tamtree.set",
        "tamtree.if",
        "tamtree.switch",
        "tamtree.merge",
        "tamtree.filter",
        "tamtree.split_out",
        "tamtree.aggregate",
        "tamtree.sort",
        "tamtree.set_variable",
        "tamtree.wait",
        "tamtree.approval",
        "tamtree.crew",
        "tamtree.loop",
        "tamtree.subworkflow",
        "tamtree.subworkflow_trigger",
        "tamtree.return",
        "tamtree.error_trigger",
        "tamtree.code",
        "tamtree.http_request",
        "tamtree.media",
        "tamtree.knowledge_search",
        "tamtree.knowledge_upsert",
        "tamtree.knowledge_chunk",
        "tamtree.slack_post_message",
        "tamtree.github_create_issue",
        "tamtree.telegram_send_message",
        "tamtree.notion_create_page",
        "tamtree.google_sheets_append",
        "tamtree.gmail_send",
        "tamtree.s3_put_object",
        "tamtree.s3_get_object",
        "tamtree.s3_list_objects",
        "tamtree.s3_create_signed_url",
        "tamtree.postgres_query",
        "tamtree.save_asset",
        "tamtree.load_asset",
        "tamtree.list_assets",
        "tamtree.records_find",
        "tamtree.records_claim",
        "tamtree.records_update",
        "tamtree.records_add",
        "tamtree.records_trigger",
        "tamtree.retrieve",
        "tamtree.check",
        "tamtree.respond_to_webhook",
        "tamtree.toolbox",
    }
    for node in UTILITY_NODES:
        # The registry keys a node by `manifest.name` and refuses one whose
        # `name` attribute differs, so first-party nodes declare none.
        assert not hasattr(node, "name"), type(node).__name__


async def test_an_approval_node_never_runs_as_an_activity() -> None:
    """Like Crew and Loop: the workflow intercepts the role before an activity
    is dispatched, so reaching `execute` at all means the interception broke."""
    with pytest.raises(AssertionError):
        await ApprovalNode().execute(NodeTestContext(inputs={"main": _items({"n": 1})}))


def test_an_approval_gate_is_never_auto_approved_by_default() -> None:
    """The rule, pinned where an author meets it: silence rejects, and
    approving on silence is a choice someone has to make on purpose."""
    params = {param.name: param for param in ApprovalNode.manifest.params}
    assert params["on_timeout"].default == "reject"
    options = params["on_timeout"].options or []
    assert [option.value for option in options] == ["reject", "approve"]
    # Two decision ports, not the error port: a rejection is a business
    # outcome, not a node failure, and must not meet the on_error matrix.
    assert [port.name for port in ApprovalNode.manifest.outputs] == ["approved", "rejected"]


def test_crew_node_takes_a_crew_reference_under_the_same_param_key() -> None:
    """Phase 4.1: the Crew step gets a picker instead of paste-a-UUID. The
    *control* changes and nothing else — same param name, still required, still
    a flow-id string on the wire — so every stored definition, golden, template
    and the crew-side "run this crew as a step" shortcut keep working."""
    #  and later changes added optional `max_cost_usd` and `output_schema` after it;
    # the reference stays first.
    param, *rest = CrewNode.manifest.params
    assert param.name == "crew_flow_id"
    assert param.type == "crew_reference"
    assert param.required is True
    assert [(p.name, p.required) for p in rest] == [
        ("max_cost_usd", False),
        ("output_schema", False),
    ]


# -- Respond to Webhook ---------------------------------------------------


async def _respond(
    items: list[Item], **params: Any
) -> tuple[dict[str, list[Item]], dict[str, Any]]:
    """Run the node and hand back both its ports and the stamped envelope."""
    ctx = NodeTestContext(inputs={"main": items}, params=params)
    outputs = await RespondToWebhookNode().execute(ctx)
    envelope: dict[str, Any] = outputs["main"][0].json_[RESPONSE_KEY]
    return outputs, envelope


async def test_respond_defaults_to_the_items_reaching_it() -> None:
    outputs, envelope = await _respond(_items({"order": 7}, {"order": 8}))
    assert envelope["body"] == [{"order": 7}, {"order": 8}]
    assert envelope["status_code"] == 200
    assert envelope["headers"]["content-type"] == "application/json"
    # Pass-through: every item survives, and only the first carries the stamp.
    assert [item.json_.get("order") for item in outputs["main"]] == [7, 8]
    assert RESPONSE_KEY not in outputs["main"][1].json_


async def test_respond_with_authored_json_ignores_the_items() -> None:
    _, envelope = await _respond(
        _items({"internal": "secret"}),
        source="json",
        body={"ok": True, "id": "abc"},
        status_code=201,
    )
    assert envelope["body"] == {"ok": True, "id": "abc"}
    assert envelope["status_code"] == 201


async def test_respond_with_text_renders_a_string_body() -> None:
    _, envelope = await _respond(_items({"a": 1}), source="text", body="thanks")
    assert envelope["body"] == "thanks"
    assert envelope["headers"]["content-type"] == "text/plain; charset=utf-8"
    # A body left as the param's `{}` default serializes rather than repr'ing.
    _, defaulted = await _respond(_items({"a": 1}), source="text", body={"a": 1})
    assert defaulted["body"] == '{"a": 1}'


async def test_respond_with_no_body_declares_no_content_type() -> None:
    _, envelope = await _respond(_items({"a": 1}), source="none", status_code=204)
    assert envelope["body"] is None
    assert envelope["status_code"] == 204
    assert envelope["headers"] == {}  # an empty body has no type to declare


async def test_authored_content_type_wins_over_the_source_default() -> None:
    _, envelope = await _respond(
        _items({"a": 1}),
        source="json",
        body={"a": 1},
        headers={"Content-Type": "application/vnd.acme+json", "x-request-id": "r1"},
    )
    assert envelope["headers"]["Content-Type"] == "application/vnd.acme+json"
    assert "content-type" not in envelope["headers"]
    assert envelope["headers"]["x-request-id"] == "r1"


async def test_a_second_respond_node_warns_that_it_is_dead(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ingress takes the earliest respond step, so a downstream one never
    reaches the caller. Detectable because the first one's stamp travels with
    the item — say so instead of leaving the author guessing."""
    first, _ = await _respond(_items({"order": 7}), source="json", body={"first": True})
    with caplog.at_level("WARNING", logger="tamtree.testing"):
        _, envelope = await _respond(first["main"], source="json", body={"second": True})
    assert envelope["body"] == {"second": True}  # it still stamps its own
    assert "already set this run's response" in caplog.text


async def test_respond_with_no_items_still_authors_a_response() -> None:
    outputs, envelope = await _respond([], source="json", body={"empty": True}, status_code=404)
    assert envelope == {
        "status_code": 404,
        "headers": {"content-type": "application/json"},
        "body": {"empty": True},
    }
    assert len(outputs["main"]) == 1


async def test_respond_refuses_headers_that_are_not_an_object() -> None:
    with pytest.raises(ValueError, match="'headers' must resolve to an object"):
        await _respond(_items({"a": 1}), headers=["content-type", "application/json"])


def test_a_param_read_before_any_run_takes_no_expression() -> None:
    """`literal_only`, pinned where a node author meets it.

    A webhook's path goes into the webhook registry at activation and a
    schedule's cron goes to Temporal; there is no run and nothing for `$json`
    to mean, so an expression there is registered as the literal characters
    `{{ … }}` and the webhook answers at a URL nobody meant.
    """
    webhook = {param.name: param for param in WebhookTriggerNode.manifest.params}
    assert webhook["path"].literal_only is True
    assert webhook["idempotency_header"].literal_only is True

    schedule = {param.name: param for param in ScheduleTriggerNode.manifest.params}
    assert schedule["cron"].literal_only is True
    assert schedule["timezone"].literal_only is True


def test_only_start_when_is_left_an_expression_field() -> None:
    """The distinction the flag turns on: "read before the run" is not the same
    as "has no data". The filter is evaluated against each *incoming* item, and
    the manifest's own example is an expression over it — flagging it would take
    the affordances away from the one trigger field that genuinely needs them.
    """
    webhook = {param.name: param for param in WebhookTriggerNode.manifest.params}
    assert webhook["filter"].literal_only is False
    assert "$json['body']['status']" in (webhook["filter"].description or "")
