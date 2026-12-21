"""`derive_catalog`, `extract_steps`, `extract_shape` — catalog spec.

Pure-function tests: no database, no registry, no network. `_manifest` builds
just enough of a `NodeManifest` for classification (`category`/`kind`/
`display_name`), matching the real node modules' shape closely enough to
exercise `_classify` without importing the whole `tamtree_nodes` package.
"""

from tamtree_kernel import ResourceEnvelope, TemplateManifest
from tamtree_kernel.flowdef import Connection, FlowDefinition, NodeInstance
from tamtree_plugin_sdk import NodeManifest
from tamtree_server.templates.catalog import (
    MAX_SHAPE_NODES,
    derive_catalog,
    extract_shape,
    extract_steps,
)


def _manifest(
    name: str, category: str, kind: str = "action", display_name: str | None = None
) -> NodeManifest:
    return NodeManifest(
        name=name,
        display_name=display_name or name,
        description="",
        category=category,
        kind=kind,  # type: ignore[arg-type]
        inputs=[],
        outputs=[],
        params=[],
    )


MANIFESTS = {
    "tamtree.schedule_trigger": _manifest("tamtree.schedule_trigger", "Triggers", kind="trigger"),
    "tamtree.slack_post_message": _manifest("tamtree.slack_post_message", "Connectors"),
    "tamtree.agent": _manifest("tamtree.agent", "AI", kind="ai_root"),
    "tamtree.approval": _manifest("tamtree.approval", "Human"),
    "tamtree.if": _manifest("tamtree.if", "Logic"),
    "tamtree.subworkflow": _manifest("tamtree.subworkflow", "Flow"),
    "tamtree.crew": _manifest("tamtree.crew", "Flow"),
}


def _node(node_id: str, node_type: str) -> NodeInstance:
    return NodeInstance(id=node_id, type=node_type, position=(0.0, 0.0))


def _pipeline(
    nodes: list[NodeInstance], connections: list[Connection] | None = None
) -> FlowDefinition:
    return FlowDefinition(
        flow_type="pipeline",
        nodes=nodes,
        connections=connections or [],
        nodes_in_order=[n.id for n in nodes],
    )


# -- extract_steps ----------------------------------------------------------------


def test_three_node_pipeline_steps_in_topological_order_with_kinds() -> None:
    flow = _pipeline(
        [
            _node("t", "tamtree.schedule_trigger"),
            _node("a", "tamtree.slack_post_message"),
            _node("h", "tamtree.approval"),
        ],
        connections=[
            Connection(from_node="t", to_node="a"),
            Connection(from_node="a", to_node="h"),
        ],
    )
    steps = extract_steps(flow, MANIFESTS)
    assert [s.source_ref for s in steps] == ["t", "a", "h"]
    assert [s.kind for s in steps] == ["trigger", "action", "human"]
    assert steps[1].glyph == "slack"


def test_flow_kind_reduction_covers_logic_agent_and_sub() -> None:
    flow = _pipeline(
        [
            _node("logic", "tamtree.if"),
            _node("agent", "tamtree.crew"),
            _node("sub", "tamtree.subworkflow"),
        ]
    )
    steps = extract_steps(flow, MANIFESTS)
    assert [s.kind for s in steps] == ["logic", "agent", "sub"]


def test_unknown_node_type_defaults_to_action() -> None:
    flow = _pipeline([_node("x", "some_plugin.custom_node")])
    steps = extract_steps(flow, MANIFESTS)
    assert steps[0].kind == "action"
    assert steps[0].glyph is None
    assert steps[0].label == "some_plugin.custom_node"  # no manifest -> falls back to type


def test_step_label_and_source_ref_never_leak_into_shape() -> None:
    flow = _pipeline([_node("t", "tamtree.schedule_trigger")])
    shape = extract_shape(flow, MANIFESTS)
    serialized = str(shape)
    assert all(isinstance(n.i, int) for n in shape.nodes)  # sanity: i is an int, not the node id
    assert "label" not in serialized
    assert "source_ref" not in serialized


# -- extract_shape ------------------------------------------------------------------


def test_shape_is_deterministic() -> None:
    flow = _pipeline(
        [_node("t", "tamtree.schedule_trigger"), _node("a", "tamtree.slack_post_message")],
        connections=[Connection(from_node="t", to_node="a")],
    )
    assert extract_shape(flow, MANIFESTS) == extract_shape(flow, MANIFESTS)


def test_shape_untruncated_edges_reindex_to_positions() -> None:
    flow = _pipeline(
        [_node("t", "tamtree.schedule_trigger"), _node("a", "tamtree.slack_post_message")],
        connections=[Connection(from_node="t", to_node="a")],
    )
    shape = extract_shape(flow, MANIFESTS)
    assert shape.truncated is False
    assert shape.edges == [(0, 1)]
    assert shape.kind == "pipeline"


def test_crew_flow_kind_is_crew() -> None:
    flow = FlowDefinition(
        flow_type="crew",
        nodes=[_node("lead", "tamtree.agent")],
        connections=[],
        nodes_in_order=["lead"],
    )
    shape = extract_shape(flow, MANIFESTS)
    assert shape.kind == "crew"
    assert shape.nodes[0].k == "agent"


def test_40_node_flow_truncates_12_ellipsis_8() -> None:
    nodes = [_node(f"n{i}", "tamtree.slack_post_message") for i in range(40)]
    connections = [Connection(from_node=f"n{i}", to_node=f"n{i + 1}") for i in range(39)]
    flow = _pipeline(nodes, connections)
    shape = extract_shape(flow, MANIFESTS)
    assert shape.truncated is True
    assert len(shape.nodes) == 12 + 1 + 8
    assert shape.nodes[12].k == "logic"
    assert shape.nodes[12].g == "ellipsis"
    # first 12 are n0..n11, last 8 are n32..n39 (indices shifted past the ellipsis)
    assert [n.i for n in shape.nodes[:12]] == list(range(12))
    assert [n.i for n in shape.nodes[13:]] == list(range(13, 21))


def test_40_node_flow_projected_shape_matches_extract_shape_directly() -> None:
    """The shape's per-node kind/glyph for a large flow is identical whether
    read straight from `extract_shape` or independently recomputed from
    `extract_steps` — the two must never drift (the `[R#1]` split)."""
    nodes = [_node(f"n{i}", "tamtree.slack_post_message") for i in range(MAX_SHAPE_NODES + 3)]
    flow = _pipeline(nodes)
    steps = extract_steps(flow, MANIFESTS)
    shape = extract_shape(flow, MANIFESTS)
    kept = steps[:12] + steps[len(steps) - 8 :]
    # every kept step's kind appears in the shape in the same relative order
    assert [s.kind for s in kept] == [
        n.k for n in shape.nodes if not (n.i == 12 and n.g == "ellipsis")
    ]


def test_dropped_edge_across_the_truncation_gap_is_omitted() -> None:
    nodes = [_node(f"n{i}", "tamtree.slack_post_message") for i in range(30)]
    # an edge from a dropped middle node (n15) into a kept tail node (n25)
    connections = [Connection(from_node="n15", to_node="n25")]
    flow = _pipeline(nodes, connections)
    shape = extract_shape(flow, MANIFESTS)
    assert shape.edges == []  # n15 isn't in `position`, so the edge is dropped, not crashed on


# -- derive_catalog -----------------------------------------------------------------


def _flow_resource(name: str, flow_type: str, node_types: list[str]) -> ResourceEnvelope:
    nodes = [{"id": f"n{i}", "type": t, "position": [0, 0]} for i, t in enumerate(node_types)]
    return ResourceEnvelope.model_validate(
        {
            "kind": "Flow",
            "metadata": {"name": name},
            "spec": {
                "flow_type": flow_type,
                "nodes": nodes,
                "connections": [],
                "nodes_in_order": [n["id"] for n in nodes],
            },
        }
    )


def test_derive_catalog_title_and_category_absent_block() -> None:
    manifest = TemplateManifest.model_validate({"metadata": {"name": "support-crew"}})
    derived = derive_catalog(manifest, [])
    assert derived.title == "Support crew"
    assert derived.category == "uncategorised"
    assert derived.setup_minutes == 3


def test_derive_catalog_integrations_from_credentials_and_nodes() -> None:
    manifest = TemplateManifest.model_validate(
        {
            "metadata": {"name": "acme"},
            "spec": {"requires": {"credentials": [{"type": "slack_api", "slot": "notify"}]}},
        }
    )
    resources = [
        ("f.yaml", _flow_resource("f", "pipeline", ["tamtree.gmail_send"])),
    ]
    derived = derive_catalog(manifest, resources)
    assert set(derived.integrations) == {"slack", "gmail"}
    assert derived.primitives == ["pipeline"]


def test_derive_catalog_unknown_credential_type_contributes_nothing_no_error() -> None:
    manifest = TemplateManifest.model_validate(
        {
            "metadata": {"name": "acme"},
            "spec": {"requires": {"credentials": [{"type": "some_future_api", "slot": "x"}]}},
        }
    )
    derived = derive_catalog(manifest, [])
    assert derived.integrations == []


def test_derive_catalog_setup_minutes_formula() -> None:
    manifest = TemplateManifest.model_validate(
        {
            "metadata": {"name": "acme"},
            "spec": {
                "requires": {
                    "credentials": [{"type": "slack_api", "slot": "a"}],
                    "models": [{"capability": "chat", "slot": "b"}],
                }
            },
        }
    )
    resources = [
        (
            "kb.yaml",
            ResourceEnvelope.model_validate({"kind": "KnowledgeBase", "metadata": {"name": "kb"}}),
        ),
        ("f.yaml", _flow_resource("f", "pipeline", ["tamtree.code"])),
    ]
    derived = derive_catalog(manifest, resources)
    # 3 + 2*1(cred) + 1*1(model) + 5*1(kb) + 3*1(code node) = 14
    assert derived.setup_minutes == 14


def test_derive_catalog_setup_minutes_clamped_to_120() -> None:
    manifest = TemplateManifest.model_validate(
        {
            "metadata": {"name": "acme"},
            "spec": {
                "requires": {
                    "credentials": [{"type": "slack_api", "slot": f"s{i}"} for i in range(100)]
                }
            },
        }
    )
    derived = derive_catalog(manifest, [])
    assert derived.setup_minutes == 120


def test_derive_catalog_primitives_present_only() -> None:
    manifest = TemplateManifest.model_validate({"metadata": {"name": "acme"}})
    resources = [
        ("a.yaml", ResourceEnvelope.model_validate({"kind": "Agent", "metadata": {"name": "a"}})),
        ("p.yaml", ResourceEnvelope.model_validate({"kind": "Policy", "metadata": {"name": "p"}})),
    ]
    derived = derive_catalog(manifest, resources)
    assert derived.primitives == ["agent", "policy"]
