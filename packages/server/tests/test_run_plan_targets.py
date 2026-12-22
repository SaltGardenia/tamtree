"""The run plan says what a live send reaches (`target`) and
which steps will receive a dry step's placeholder (`fed_by_dry_run`)."""

import logging
from collections.abc import Mapping
from typing import Any, override

import pytest
from tamtree_engine import ScopedPlan
from tamtree_kernel import FlowDefinition
from tamtree_kernel.registry import PluginRegistry
from tamtree_nodes.connectors.launch import S3PutObjectNode
from tamtree_nodes.http import HttpRequestNode
from tamtree_nodes.utility import ManualTriggerNode, SetNode
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.flows.draft_test_api import _target_describer
from tamtree_server.runs.plan import plan_steps

NODES: dict[str, Any] = {
    impl.manifest.name: impl
    for impl in (ManualTriggerNode, SetNode, HttpRequestNode, S3PutObjectNode)
}
MANIFESTS = {name: impl.manifest for name, impl in NODES.items()}

# trigger → voice (POST) → s3 → after
DEFINITION = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "voice",
                "type": "tamtree.http_request",
                "position": [1.0, 0.0],
                "params": {"method": "POST", "url": "https://openrouter.ai/api/v1/audio"},
            },
            {
                "id": "s3",
                "type": "tamtree.s3_put_object",
                "position": [2.0, 0.0],
                "params": {"bucket": "stickstage-audio", "key": "a.mp3"},
            },
            {
                "id": "after",
                "type": "tamtree.set",
                "position": [3.0, 0.0],
                "params": {"fields": {"done": "yes"}},
            },
        ],
        "connections": [
            {"from_node": "start", "to_node": "voice"},
            {"from_node": "voice", "to_node": "s3"},
            {"from_node": "s3", "to_node": "after"},
        ],
        "nodes_in_order": ["start", "voice", "s3", "after"],
    }
)
EVERYTHING = ScopedPlan(
    executes=frozenset({"start", "voice", "s3", "after"}),
    sources={"start": "run", "voice": "run", "s3": "run", "after": "run"},
)


def describe(node_type: str, params: Mapping[str, Any]) -> str | None:
    hook = getattr(NODES.get(node_type), "describe_target", None)
    return hook(params) if hook is not None else None


def by_id(**kwargs: Any) -> dict[str, Any]:
    steps = plan_steps(DEFINITION, MANIFESTS, EVERYTHING, describe_target=describe, **kwargs)
    return {step.node_id: step for step in steps}


def test_targets_name_what_a_live_send_reaches() -> None:
    steps = by_id(guarded=True)
    assert steps["voice"].target == "POST openrouter.ai"
    assert steps["s3"].target == "s3://stickstage-audio"
    assert steps["start"].target is None
    assert steps["after"].target is None


def test_a_dry_step_feeds_a_placeholder_to_the_next_one_only() -> None:
    steps = by_id(guarded=True, live=["s3"])
    assert steps["voice"].mode == "dry_run"
    assert steps["s3"].mode == "live"
    assert steps["s3"].fed_by_dry_run == ["voice"]
    assert steps["after"].fed_by_dry_run == []


def test_an_unguarded_run_feeds_no_placeholders() -> None:
    steps = by_id(guarded=False)
    assert all(step.fed_by_dry_run == [] for step in steps.values())


def test_no_describer_means_no_target() -> None:
    steps = plan_steps(DEFINITION, MANIFESTS, EVERYTHING, guarded=True)
    assert all(step.target is None for step in steps)


def test_http_target_with_an_expression_url_names_the_method_only() -> None:
    assert HttpRequestNode.describe_target({"method": "POST", "url": "{{ $json.url }}"}) == "POST"
    assert HttpRequestNode.describe_target({"url": "api.example.com/x"}) == "GET api.example.com"


def test_s3_target_with_an_expression_bucket_is_unknown() -> None:
    assert S3PutObjectNode.describe_target({"bucket": "{{ $json.bucket }}"}) is None
    assert S3PutObjectNode.describe_target({}) is None


class _BrokenTargetNode(HttpRequestNode):
    @override
    @classmethod
    def describe_target(cls, params: Mapping[str, Any]) -> str | None:
        raise RuntimeError("plugin bug")


def _describer(*nodes: tuple[str, object]) -> Any:
    registry = PluginRegistry()
    for name, node in nodes:
        registry.register(GROUP_NODES, name, node, plugin="test")
    return _target_describer(registry)


def test_the_studio_describer_asks_each_registered_node() -> None:
    describe = _describer(("tamtree.http_request", HttpRequestNode()), ("tamtree.set", SetNode()))
    assert describe("tamtree.http_request", {"method": "post", "url": "https://a.example/x"}) == (
        "POST a.example"
    )
    assert describe("tamtree.set", {}) is None  # no hook: no target
    assert describe("not.registered", {}) is None


def test_a_failing_hook_has_no_target_and_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    describe = _describer(("tamtree.http_request", _BrokenTargetNode()))
    with caplog.at_level(logging.WARNING, logger="tamtree_server.flows.draft_test_api"):
        assert describe("tamtree.http_request", {}) is None
        assert describe("tamtree.http_request", {}) is None
    failures = [r for r in caplog.records if "describe_target failed" in r.getMessage()]
    assert len(failures) == 1
    assert "tamtree.http_request" in failures[0].getMessage()
