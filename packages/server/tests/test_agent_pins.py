"""Publish pins the agent versions a flow runs; a draft never holds pins.

The stamping rules are pure (`stamp_pins`), so most of this needs no database.
The round trip through Publish, restore and rollback is in
`test_flow_versioning.py`, and the resolver's pinned read in
`test_agentresolver.py`."""

from typing import Any

from tamtree_kernel import FlowDefinition
from tamtree_server.agents.pins import PIN_PARAM, agent_pins, stamp_pins, strip_agent_pins

A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
A_V2 = "aaaaaaaa-0000-4000-8000-000000000002"
A_V1 = "aaaaaaaa-0000-4000-8000-000000000001"
B_V5 = "bbbbbbbb-0000-4000-8000-000000000005"


def _crew(**lead: Any) -> dict[str, Any]:
    return {
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [0.0, 0.0],
                "params": {
                    "agent_id": A,
                    "members": [{"name": "Researcher", "agent_id": B}, {"name": "Solo"}],
                    **lead,
                },
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


def test_stamps_the_lead_and_each_member_with_its_active_version() -> None:
    stamped = stamp_pins(_crew(), {A: A_V2, B: B_V5})
    params = stamped["nodes"][0]["params"]
    assert params[PIN_PARAM] == A_V2
    assert params["members"][0][PIN_PARAM] == B_V5
    assert PIN_PARAM not in params["members"][1]  # a member built here names no agent


def test_leaves_the_input_untouched() -> None:
    crew = _crew()
    stamp_pins(crew, {A: A_V2})
    assert PIN_PARAM not in crew["nodes"][0]["params"]


def test_a_draft_never_decides_the_pin() -> None:
    """A pin already in the draft (hand-edited, imported) is replaced."""
    stamped = stamp_pins(_crew(agent_version_id=A_V1), {A: A_V2})
    assert stamped["nodes"][0]["params"][PIN_PARAM] == A_V2


def test_an_agent_with_no_active_version_stays_unpinned() -> None:
    stamped = stamp_pins(_crew(), {A: A_V2})
    assert PIN_PARAM not in stamped["nodes"][0]["params"]["members"][0]


def test_an_expression_agent_is_not_pinned() -> None:
    stamped = stamp_pins(_crew(agent_id="{{ $json.agent }}"), {A: A_V2})
    assert PIN_PARAM not in stamped["nodes"][0]["params"]


def test_rollback_keeps_the_old_pins_for_the_same_reference() -> None:
    old = stamp_pins(_crew(), {A: A_V1, B: B_V5})
    stamped = stamp_pins(_crew(), {A: A_V2, B: B_V5}, keep=agent_pins(old))
    assert stamped["nodes"][0]["params"][PIN_PARAM] == A_V1


def test_a_kept_pin_for_another_agent_is_not_reused() -> None:
    old = stamp_pins(_crew(), {A: A_V1})
    repointed = _crew(agent_id=B)
    stamped = stamp_pins(repointed, {B: B_V5}, keep=agent_pins(old))
    assert stamped["nodes"][0]["params"][PIN_PARAM] == B_V5


def test_strip_removes_every_pin() -> None:
    pinned = FlowDefinition.model_validate(stamp_pins(_crew(), {A: A_V2, B: B_V5}))
    stripped = strip_agent_pins(pinned).model_dump(mode="json", by_alias=True)
    assert agent_pins(stripped) == {}


def test_reads_the_pins_back_by_place() -> None:
    pins = agent_pins(stamp_pins(_crew(), {A: A_V2, B: B_V5}))
    assert pins == {"lead": (A, A_V2), "lead#members[0]": (B, B_V5)}
