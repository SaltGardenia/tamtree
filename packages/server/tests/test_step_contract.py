"""The resolution rules, without a database in the way.

The route's job is IO; this module's job is deciding which of the four
provenances wins, what the samples are, and what counts as drift. Those are the
rules every consumer downstream inherits, so they are tested here rather than
only through an endpoint that also needs Postgres, Redis and Temporal to say
anything.
"""

from typing import Any

from tamtree_kernel.flowdef import NodeInstance
from tamtree_plugin_sdk import NodeManifest, PortSpec
from tamtree_server.flows.step_contract import (
    observed_items,
    resolve_step_contract,
)

CUSTOMER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"email": {"type": "string"}, "plan": {"type": "string"}},
    "required": ["email"],
}


def _manifest(
    kind: str = "action",
    outputs: list[PortSpec] | None = None,
) -> NodeManifest:
    return NodeManifest(
        name="tamtree.thing",
        display_name="Thing",
        description="a node",
        category="Utility",
        kind=kind,  # type: ignore[arg-type]
        inputs=[PortSpec()],
        outputs=outputs if outputs is not None else [PortSpec()],
        params=[],
    )


def _node(**params: Any) -> NodeInstance:
    return NodeInstance(id="step", type="tamtree.thing", position=(0.0, 0.0), params=params)


def _resolve(
    *,
    node: NodeInstance | None = None,
    manifest: NodeManifest | None = None,
    items: list[dict[str, Any]] | None = None,
    sample_source: Any = None,
    run_id: str | None = None,
) -> Any:
    return resolve_step_contract(
        node_id="step",
        port="main",
        node=node,
        manifest=manifest,
        items=items or [],
        sample_source=sample_source,
        run_id=run_id,
    )


# -- nothing known ---------------------------------------------------------------


def test_a_step_nobody_has_described_and_nothing_has_run() -> None:
    """The state every flow starts in — empty, not an error."""
    contract = _resolve(node=_node(), manifest=_manifest())
    assert contract.provenance is None
    assert contract.json_schema == {}
    assert contract.fields == []
    assert contract.sources == []


# -- provenance precedence -------------------------------------------------------


def test_a_manifest_declaration_offers_fields_before_any_run() -> None:
    """Our Schema Preview: typed fields with no execution and no credentials."""
    manifest = _manifest(outputs=[PortSpec(output_schema=CUSTOMER_SCHEMA)])
    contract = _resolve(node=_node(), manifest=manifest)
    assert contract.provenance == "declared"
    assert [(row.name, row.type, row.required) for row in contract.fields] == [
        ("email", "string", True),
        ("plan", "string", False),
    ]
    assert all(row.sample is None for row in contract.fields)  # a promise has no values


def test_a_triggers_input_schema_is_its_authored_output() -> None:
    contract = _resolve(
        node=_node(input_schema=CUSTOMER_SCHEMA), manifest=_manifest(kind="trigger")
    )
    assert contract.provenance == "authored"
    assert [row.name for row in contract.fields] == ["email", "plan"]


def test_input_schema_on_a_non_trigger_is_not_an_output_contract() -> None:
    """`input_schema` means "what this trigger sends". On an action it is some
    other node's param and says nothing about what comes out."""
    contract = _resolve(node=_node(input_schema=CUSTOMER_SCHEMA), manifest=_manifest())
    assert contract.provenance is None


def test_an_author_beats_the_manifest() -> None:
    """Someone typing a schema over a declaration is correcting it on purpose."""
    manifest = _manifest(kind="trigger", outputs=[PortSpec(output_schema=CUSTOMER_SCHEMA)])
    authored = {"type": "object", "properties": {"ticket_id": {"type": "string"}}}
    contract = _resolve(node=_node(input_schema=authored), manifest=manifest)
    assert contract.provenance == "authored"
    assert [row.name for row in contract.fields] == ["ticket_id"]
    assert contract.sources == ["authored", "declared"]


def test_a_worked_out_shape_fills_in_where_nobody_declared_one() -> None:
    """The "Use this shape" writes here, and this is what reads it."""
    contract = _resolve(node=_node(output_schema=CUSTOMER_SCHEMA), manifest=_manifest())
    assert contract.provenance == "inferred"


def test_a_worked_out_shape_describes_the_main_port_only() -> None:
    """An error port carries an error, not the step's output — and offering the
    output's fields on the branch someone is debugging is worse than none."""
    contract = resolve_step_contract(
        node_id="step",
        port="error",
        node=_node(output_schema=CUSTOMER_SCHEMA),
        manifest=_manifest(outputs=[PortSpec(), PortSpec(name="error", type="error")]),
        items=[],
        sample_source=None,
        run_id=None,
    )
    assert contract.provenance is None


def test_observation_is_the_last_resort_and_carries_its_own_samples() -> None:
    contract = _resolve(
        node=_node(),
        manifest=_manifest(),
        items=[{"json": {"email": "ada@example.com", "seats": 3}}],
        sample_source="run",
        run_id="run-1",
    )
    assert contract.provenance == "observed"
    assert [(row.name, row.type, row.sample) for row in contract.fields] == [
        ("email", "string", "ada@example.com"),
        ("seats", "integer", "3"),
    ]
    assert (contract.sample_source, contract.run_id) == ("run", "run-1")
    assert contract.drift == []  # nothing to disagree with


def test_a_declaration_keeps_the_structure_and_a_run_supplies_the_values() -> None:
    """The half no competitor does: both sources contribute at once."""
    manifest = _manifest(outputs=[PortSpec(output_schema=CUSTOMER_SCHEMA)])
    contract = _resolve(
        node=_node(),
        manifest=manifest,
        items=[{"json": {"email": "ada@example.com", "plan": "pro"}}],
        sample_source="run",
        run_id="run-1",
    )
    assert contract.provenance == "declared"
    assert contract.sources == ["declared", "observed"]
    assert [row.sample for row in contract.fields] == ["ada@example.com", "pro"]


# -- drift -----------------------------------------------------------------------


def test_a_stale_declaration_is_reported_not_silently_overridden() -> None:
    manifest = _manifest(outputs=[PortSpec(output_schema=CUSTOMER_SCHEMA)])
    contract = _resolve(
        node=_node(),
        manifest=manifest,
        items=[{"json": {"email": 7, "seats": 3}}],
        sample_source="run",
    )
    # `plan` is declared but optional, and an optional field the run did not
    # send is that field being optional — not a promise broken.
    assert {(entry.path, entry.kind) for entry in contract.drift} == {
        ("email", "type_changed"),
        ("seats", "extra"),
    }
    # …and the declaration still drives the fields: drift is a report, not a
    # takeover. A mapping the author already wrote keeps resolving.
    assert [row.name for row in contract.fields] == ["email", "plan"]


def test_an_observed_contract_never_drifts_from_itself() -> None:
    contract = _resolve(
        node=_node(), manifest=_manifest(), items=[{"json": {"a": 1}}], sample_source="run"
    )
    assert contract.drift == []


# -- author-typed schemas that are not schemas yet -------------------------------


def test_a_half_typed_schema_falls_through_instead_of_failing() -> None:
    """Someone is mid-edit in a JSON textarea; the panel must still render."""
    contract = _resolve(
        node=_node(input_schema={"type": "objct"}),
        manifest=_manifest(kind="trigger"),
        items=[{"json": {"email": "ada@example.com"}}],
        sample_source="run",
    )
    assert contract.provenance == "observed"
    assert [row.name for row in contract.fields] == ["email"]


def test_a_schema_that_is_not_even_an_object_is_ignored() -> None:
    contract = _resolve(
        node=_node(input_schema="fields go here"), manifest=_manifest(kind="trigger")
    )
    assert contract.provenance is None


# -- which data is observed ------------------------------------------------------


def test_pinned_data_beats_the_last_run() -> None:
    """The author pinned it *because* it is the representative payload."""
    from tamtree_kernel import FlowDefinition

    definition = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [{"id": "step", "type": "tamtree.noop", "position": [0.0, 0.0]}],
            "connections": [],
            "nodes_in_order": ["step"],
            "pinned_data": {"step": [{"json": {"pinned": True}}]},
        }
    )
    items, source = observed_items(definition, "step", {"main": [{"json": {"ran": True}}]}, "main")
    assert (items, source) == ([{"json": {"pinned": True}, "binary": None}], "pinned")


def test_the_run_supplies_the_port_that_was_asked_for() -> None:
    payload = {"main": [{"json": {"a": 1}}], "error": [{"json": {"message": "no"}}]}
    items, source = observed_items(None, "step", payload, "error")
    assert (items, source) == ([{"json": {"message": "no"}}], "run")


def test_no_pinned_data_and_no_run_observes_nothing() -> None:
    assert observed_items(None, "step", None, "main") == ([], None)
