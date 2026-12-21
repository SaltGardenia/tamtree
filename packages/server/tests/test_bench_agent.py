"""Step Workbench Phase 9: the bench's model calls (prompting and parsing).

The routes' gates (authz, budget, rate, redaction, ledger) are code
generation's; the model reply is what is new here, so it is what is tested.
"""

import pytest
from tamtree_plugin_sdk import NodeManifest
from tamtree_server.flows.bench_agent import (
    ExplainIn,
    ProposeIn,
    explain_messages,
    parse_proposal,
    propose_messages,
)

MANIFEST = NodeManifest.model_validate(
    {
        "name": "tamtree.set",
        "display_name": "Set fields",
        "description": "",
        "category": "Data",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [{"name": "fields", "label": "Fields", "type": "json"}],
    }
)


def test_a_proposal_is_parsed_from_json_even_inside_a_fence() -> None:
    reply = (
        '```json\n{"params": {"fields": {"total": "{{ $json[\'amount\'] }}"}},'
        ' "summary": "Map amount"}\n```'
    )
    params, summary = parse_proposal(reply, MANIFEST)
    assert params == {"fields": {"total": "{{ $json['amount'] }}"}}
    assert summary == "Map amount"


def test_a_proposal_naming_unknown_params_is_refused() -> None:
    with pytest.raises(ValueError, match="does not have"):
        parse_proposal('{"params": {"url": "x"}}', MANIFEST)
    with pytest.raises(ValueError, match="did not return"):
        parse_proposal("I would change the mapping.", MANIFEST)


def test_the_prompts_carry_the_wanted_output_and_the_failure() -> None:
    propose = propose_messages(
        node_type="tamtree.set",
        manifest=MANIFEST,
        body=ProposeIn(target_output={"total": 12}, params={"fields": {}}, instruction="round it"),
        sample="[{...}]",
    )
    assert '"total": 12' in propose[1]["content"]
    assert "round it" in propose[1]["content"]
    assert "- fields (json)" in propose[1]["content"]
    explain = explain_messages(
        node_type="tamtree.set",
        manifest=MANIFEST,
        body=ExplainIn(error="expression error: $json['totl'] is missing"),
        sample="",
    )
    assert "It failed with: expression error" in explain[1]["content"]
