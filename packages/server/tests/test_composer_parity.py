"""Composer ↔ engine validator parity (phase 1, decision (a)).

`packages/ai` may not import `tamtree_engine` (rule 1), so
`ComposerDraft` re-implements the port/param/cycle rules of
`tamtree_engine.graph.validate_flow` against sdk types. This test is what keeps
the copy honest: it replays the shared op sequences through the draft and feeds
every intermediate definition to the **real** validator. It lives here because
the server's test suite is where both packages are importable.

The one deliberate divergence is the advisory carve-out: the draft accepts
definitions the validator rejects for an unresolved credential slot or for crew
topology, because those are mid-build states the user finishes in the editor
(they surface as `composer_done.open_items` instead). Every *other* validator
issue is a parity break and fails here.
"""

from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage
from tamtree_ai.composer.agent import ComposerDraft
from tamtree_ai.composer.runner import COMPOSER_INPUT_KEY, ComposerRunner
from tamtree_ai.testing.composer_fixtures import (
    OP_SEQUENCES,
    FixedProfiles,
    MemoryObjectStore,
    RecordingEvents,
    StaticRegistry,
    apply_sequence,
    catalog,
    empty_flow,
)
from tamtree_ai.testing.fakes import FakeModel
from tamtree_engine.graph import (
    _CREW_DEAD_STEP,
    _CREW_NO_LEAD,
    _CREW_SECOND_LEAD,
    _CREW_TRIGGER,
    FlowValidationError,
    ValidationIssue,
    validate_flow,
)
from tamtree_kernel import FlowDefinition

_CREW_ADVISORIES = frozenset({_CREW_NO_LEAD, _CREW_SECOND_LEAD, _CREW_TRIGGER, _CREW_DEAD_STEP})


def _is_advisory(issue: ValidationIssue) -> bool:
    """Whether the validator's complaint is one the Composer deliberately
    reports as an open item instead of refusing the op."""
    if issue.message in _CREW_ADVISORIES:
        return True
    return issue.message.startswith("required credential slot")


def _parity_breaks(definition: Any) -> list[str]:
    try:
        validate_flow(definition, catalog())
    except FlowValidationError as error:
        return [str(issue) for issue in error.issues if not _is_advisory(issue)]
    return []


@pytest.mark.parametrize("name,flow_type,ops", OP_SEQUENCES, ids=lambda value: str(value))
def test_every_accepted_op_leaves_an_engine_valid_definition(
    name: str, flow_type: str, ops: list[tuple[str, dict[str, Any]]]
) -> None:
    draft = ComposerDraft(empty_flow(flow_type), catalog())

    for index, (method, kwargs) in enumerate(ops):
        result = getattr(draft, method)(**kwargs)
        assert result.ok, f"{name} op {index} ({method}) was rejected: {result.issues}"
        assert not _parity_breaks(draft.definition), (
            f"{name}: after op {index} ({method}) the engine rejects the definition: "
            f"{_parity_breaks(draft.definition)}"
        )


def test_a_clean_sequence_passes_the_validator_outright() -> None:
    """Negative control: without this, a carve-out predicate that matched
    everything would make the test above pass vacuously."""
    _, flow_type, ops = next(entry for entry in OP_SEQUENCES if entry[0] == "diamond")
    draft = ComposerDraft(empty_flow(flow_type), catalog())
    apply_sequence(draft, ops)

    validate_flow(draft.definition, catalog())  # raises on any issue at all


def test_the_carve_outs_are_exactly_the_issues_the_composer_reports() -> None:
    """The other half of the contract: what the validator refuses and the draft
    allowed must be visible to the user as an open item."""
    draft = ComposerDraft(empty_flow("crew"), catalog())
    draft.add_node("tamtree-nodes.slack", {"text": "hi"})  # credential unresolved + dead step

    with pytest.raises(FlowValidationError) as raised:
        validate_flow(draft.definition, catalog())

    assert all(_is_advisory(issue) for issue in raised.value.issues)
    open_items = draft.advisory_issues()
    assert any("slack_api credential" in item for item in open_items)
    assert any("will never run" in item for item in open_items)
    assert any("no lead agent" in item for item in open_items)


def test_the_composer_refuses_what_the_validator_refuses() -> None:
    """Spot-check the other direction on the blocking rules: each of these ops
    would produce a definition `validate_flow` rejects, and the draft rejects
    the op instead of building it."""
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node("tamtree-nodes.http", {"url": "https://a.test"})
    draft.add_node("tamtree.code", {"code": "items = items"}, after_node_id="http_1")

    rejected = [
        draft.add_node("tamtree-nodes.nope"),
        draft.add_node("tamtree-nodes.http", {"headers": {}}),
        draft.connect("http_1", "code_1", from_port="nope"),
        draft.connect("code_1", "http_1"),  # cycle
    ]

    assert not any(result.ok for result in rejected)
    validate_flow(draft.definition, catalog())


async def test_a_whole_scripted_turn_ends_at_an_engine_valid_definition() -> None:
    """The phase-1 accept criterion end to end: a FakeModel turn — including a
    rejected op it recovers from — produces a `composer_done.definition` the
    real validator accepts."""
    store = MemoryObjectStore()
    store.docs[COMPOSER_INPUT_KEY.format(workspace_id="ws-1", turn_id="turn-1")] = {
        "flow_type": "pipeline",
        "content": "fetch the orders and post the count to Slack",
        "messages": [],
    }
    events = RecordingEvents()
    runner = ComposerRunner(
        registry=cast(Any, StaticRegistry()),
        models=cast(Any, FixedProfiles()),
        object_store=cast(Any, store),
        events=events,
        model_factory=lambda profile: FakeModel(
            responses=[
                _tool_call("add_node", {"node_type": "tamtree-nodes.schedule"}),
                _tool_call(
                    "add_node",
                    {
                        "node_type": "tamtree-nodes.http",
                        "params": {"url": "https://example.test/orders"},
                        "after_node_id": "schedule_1",
                    },
                ),
                _tool_call(
                    "add_node",
                    {
                        "node_type": "tamtree.code",
                        "params": {"code": "items = [{'n': len(items)}]"},
                        "after_node_id": "http_1",
                    },
                ),
                # Rejected: a port the manifest does not declare.
                _tool_call(
                    "connect_nodes",
                    {"from_node": "http_1", "to_node": "code_1", "from_port": "body"},
                ),
                _tool_call(
                    "add_node",
                    {
                        "node_type": "tamtree-nodes.slack",
                        "params": {"text": "{{ $json['n'] }} orders"},
                        "after_node_id": "code_1",
                    },
                ),
                AIMessage(content="Built it — connect your Slack account to finish."),
            ]
        ),
    )

    await runner.run_turn({"workspace_id": "ws-1", "turn_id": "turn-1"}, heartbeat=lambda: None)

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    definition = FlowDefinition.model_validate(done.definition)
    assert [node.id for node in definition.nodes] == [
        "schedule_1",
        "http_1",
        "code_1",
        "slack_1",
    ]
    assert not _parity_breaks(definition)


def _tool_call(name: str, args: dict[str, Any]) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{name}"}])
