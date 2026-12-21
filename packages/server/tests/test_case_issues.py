"""Which of a run's step settings a saved case
keeps (`kept_config`), and every way a case no longer fits its workflow
(`case_issues`), against the real node manifests. No database."""

import copy
from typing import Any

import pytest
from tamtree_evals import FixtureBasis, FixtureMock, FixtureTrigger, FlowFixture
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_server.evals.case_issues import case_issues, stale_issues
from tamtree_server.evals.case_seeding import kept_config

DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
        {
            "id": "post",
            "type": "tamtree.http_request",
            "position": [2.0, 0.0],
            "params": {"method": "POST", "url": "https://x.invalid/a"},
        },
    ],
    "connections": [
        {"from_node": "start", "to_node": "greet"},
        {"from_node": "greet", "to_node": "post"},
    ],
    "nodes_in_order": ["start", "greet", "post"],
    "variables": [{"name": "tier", "type": "string"}],
}


@pytest.fixture(scope="module")
def manifests() -> dict[str, NodeManifest]:
    registry = PluginRegistry()
    registry.discover()
    return {name: impl.manifest for name, impl in registry.nodes().items()}


def _definition(**changes: dict[str, Any]) -> FlowDefinition:
    """DEFINITION with some steps' fields replaced (`greet={"params": ...}`)."""
    doc = copy.deepcopy(DEFINITION)
    for node in doc["nodes"]:
        node.update(changes.get(node["id"], {}))
    return FlowDefinition.model_validate(doc)


def _fixture(**fields: Any) -> FlowFixture:
    return FlowFixture(trigger=FixtureTrigger(), **fields)


# -- kept_config ---------------------------------------------------------


def test_keep_all_freezes_every_setting_as_it_ran(manifests: dict[str, NodeManifest]) -> None:
    ran = _definition()
    now = _definition(greet={"params": {"fields": {"greeting": "bonjour"}}})
    kept = kept_config(ran, now, manifests, "all")
    assert kept.overrides["greet"] == {"fields": {"greeting": "hello"}, "keep_only_set": False}
    # A setting left unset is kept as its default: the case runs as the run did.
    assert kept.overrides["post"]["method"] == "POST"
    assert kept.overrides["post"]["response_format"] == "auto"
    assert kept.differences == {"greet": ["fields"]}
    assert kept.not_kept == []


def test_keep_differences_keeps_only_what_the_workflow_has_changed(
    manifests: dict[str, NodeManifest],
) -> None:
    ran = _definition()
    now = _definition(
        greet={"params": {"fields": {"greeting": "bonjour"}}},
        # Set to its default: the same setting as leaving it unset.
        post={"params": {"method": "POST", "url": "https://x.invalid/a", "auth": "none"}},
    )
    kept = kept_config(ran, now, manifests, "differences")
    assert kept.overrides == {"greet": {"fields": {"greeting": "hello"}}}


def test_keep_none_and_per_step_choices(manifests: dict[str, NodeManifest]) -> None:
    ran = _definition()
    now = _definition(post={"params": {"method": "PUT", "url": "https://x.invalid/b"}})
    assert kept_config(ran, now, manifests, "none").overrides == {}
    chosen = kept_config(ran, now, manifests, {"post": ["url"], "greet": "all"})
    assert chosen.overrides == {
        "post": {"url": "https://x.invalid/a"},
        "greet": {"fields": {"greeting": "hello"}, "keep_only_set": False},
    }
    assert chosen.differences == {"post": ["method", "url"]}


def test_a_step_gone_or_now_another_kind_keeps_nothing(
    manifests: dict[str, NodeManifest],
) -> None:
    ran = _definition()
    doc = copy.deepcopy(DEFINITION)
    doc["nodes"] = [n for n in doc["nodes"] if n["id"] != "post"]
    doc["connections"] = doc["connections"][:1]
    doc["nodes_in_order"] = ["start", "greet"]
    doc["nodes"][1]["type"] = "tamtree.approval"
    doc["nodes"][1]["params"] = {}
    kept = kept_config(ran, FlowDefinition.model_validate(doc), manifests, "all")
    assert kept.not_kept == ["greet", "post"]
    assert not {"greet", "post"} & set(kept.overrides)


# -- case_issues ---------------------------------------------------------


def test_a_case_that_fits_has_no_issues(manifests: dict[str, NodeManifest]) -> None:
    fixture = _fixture(
        mocks={"greet": FixtureMock(items=[{"json": {"greeting": "hi"}}])},
        overrides={"post": {"method": "PUT"}},
        variables={"tier": "gold"},
        basis=FixtureBasis(definition_hash="x", steps={"greet": "tamtree.set"}),
    )
    assert case_issues(fixture, _definition(), manifests) == []


def test_every_kind_of_issue_names_the_step_and_its_fix(
    manifests: dict[str, NodeManifest],
) -> None:
    fixture = _fixture(
        mocks={"gone": FixtureMock(items=[]), "greet": FixtureMock(port="maybe", items=[])},
        overrides={"post": {"method": "FETCH", "verb": "x"}, "gone": {"url": "x"}},
        variables={"tier": "gold", "region": "eu"},
    )
    issues = case_issues(fixture, _definition(), manifests)
    got = {(i.kind, i.step or i.variable, i.setting, i.fix) for i in issues}
    assert got == {
        ("step_removed", "gone", None, "forget_step"),
        ("stub_port_unknown", "greet", None, "stub_main_port"),
        ("setting_invalid", "post", "method", "use_workflow_value"),
        ("setting_unknown", "post", "verb", "drop_setting"),
        ("variable_undeclared", "region", None, "remove_variable"),
    }
    gone = next(i for i in issues if i.kind == "step_removed")
    assert gone.message == (
        "The workflow has no step `gone` any more; the case still has its stub and kept settings."
    )


def test_a_step_that_is_now_another_kind_is_one_issue(manifests: dict[str, NodeManifest]) -> None:
    fixture = _fixture(
        overrides={"greet": {"fields": {}}},
        basis=FixtureBasis(definition_hash="x", steps={"greet": "tamtree.set"}),
    )
    now = _definition(greet={"type": "tamtree.approval", "params": {}})
    [issue] = case_issues(fixture, now, manifests)
    assert (issue.kind, issue.step, issue.fix) == ("step_type_changed", "greet", "forget_step")
    assert "tamtree.set → tamtree.approval" in issue.message


def test_a_stub_on_a_port_the_step_lacks_and_no_main_must_go(
    manifests: dict[str, NodeManifest],
) -> None:
    doc = copy.deepcopy(DEFINITION)
    doc["nodes"][1] = {"id": "greet", "type": "tamtree.if", "position": [1.0, 0.0]}
    doc["connections"][1]["from_port"] = "true"
    fixture = _fixture(mocks={"greet": FixtureMock(port="maybe", items=[])})
    [issue] = case_issues(fixture, FlowDefinition.model_validate(doc), manifests)
    assert issue.fix == "remove_stub"


def test_an_expression_is_never_judged_before_the_run(manifests: dict[str, NodeManifest]) -> None:
    fixture = _fixture(overrides={"post": {"method": "{{ $vars.verb }}"}})
    assert case_issues(fixture, _definition(), manifests) == []


def test_stale_issues_need_only_ids_and_names() -> None:
    fixture = _fixture(mocks={"gone": FixtureMock(items=[])}, variables={"region": "eu"})
    issues = stale_issues(fixture, {"start", "greet"}, {"tier"})
    assert [(i.kind, i.step or i.variable) for i in issues] == [
        ("step_removed", "gone"),
        ("variable_undeclared", "region"),
    ]
