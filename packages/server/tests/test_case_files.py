"""Without a database: the definition hash, where a
check saved from a run reads, the case template, and the suite file's export
and import parsing. The routes are covered in `test_flow_tests_api.py`."""

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from tamtree_evals import FlowFixture, parse_assertions
from tamtree_kernel import EvalSuiteSpec, FlowDefinition, PluginRegistry
from tamtree_server.evals.case_files import CaseFileError, export_suite, parse_suite_file
from tamtree_server.evals.case_seeding import checked_step, definition_hash
from tamtree_server.evals.case_template import case_template, template_filename

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[3] / "schemas" / "EvalSuite.schema.json").read_text()
)

DEFINITION = FlowDefinition.model_validate(
    {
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
        "variables": [{"name": "tier", "type": "string", "default": "gold"}],
    }
)


@pytest.fixture(scope="module")
def manifests() -> dict[str, Any]:
    registry = PluginRegistry()
    registry.discover()
    return {name: impl.manifest for name, impl in registry.nodes().items()}


def test_the_definition_hash_ignores_layout_but_not_behaviour() -> None:
    moved = DEFINITION.model_copy(deep=True)
    moved.nodes[1].position = (50.0, 50.0)
    moved.nodes[1].note = "a sticky note"
    assert definition_hash(moved) == definition_hash(DEFINITION)
    changed = DEFINITION.model_copy(deep=True)
    changed.nodes[1].params = {"fields": {"greeting": "bonjour"}}
    assert definition_hash(changed) != definition_hash(DEFINITION)


def test_a_check_reads_the_nearest_step_that_really_runs(manifests: dict[str, Any]) -> None:
    assert checked_step(DEFINITION, manifests, "post", set()) == "post"
    assert checked_step(DEFINITION, manifests, "post", {"post"}) == "greet"
    # The trigger is the case's input, not a step under test.
    assert checked_step(DEFINITION, manifests, "post", {"post", "greet"}) is None


def test_the_template_is_valid_as_it_stands(manifests: dict[str, Any]) -> None:
    text = case_template("Invoice reminders", DEFINITION, manifests, flow_version=3)
    doc = yaml.safe_load(text)
    jsonschema.Draft202012Validator(SCHEMA).validate(doc)
    spec = EvalSuiteSpec.model_validate(doc["spec"])
    fixture = FlowFixture.model_validate(spec.cases[0].fixture)
    parse_assertions(spec.cases[0].assertions)
    assert fixture.basis is not None
    assert fixture.basis.flow_version == 3
    assert fixture.basis.definition_hash == definition_hash(DEFINITION)
    # The steps, the variables and a stub on the side-effecting step, in comments.
    assert '#   tier: "gold"' in text
    assert "#   post:" in text
    assert "#   start  tamtree.manual_trigger  (trigger)" in text
    assert template_filename("Invoice reminders") == "invoice-reminders-tests.yaml"


def _cases() -> list[dict[str, Any]]:
    return [
        {
            "name": "Order 42",
            "input": {},
            "weight": 1,
            "fixture": {
                "v": 1,
                "scope": {"kind": "flow", "node": None},
                "trigger": {"node": None, "items": [{"json": {"order": 42}}]},
                "mocks": {"post": {"port": "main", "items": [{"json": {"status": 202}}]}},
                "variables": {},
                "overrides": {"greet": {"fields": {"greeting": "hi"}}},
                "live": [],
                "basis": {"flow_version": None, "definition_hash": "0123456789abcdef"},
            },
            "assertions": [{"type": "equals", "path": "greeting", "value": "hi"}],
        }
    ]


def test_an_exported_suite_reads_back_unchanged() -> None:
    text = export_suite(
        suite_name="Tests · Invoice reminders",
        suite_kind="flow_tests",
        description="",
        flow_name="Invoice reminders",
        cases=_cases(),
    )
    jsonschema.Draft202012Validator(SCHEMA).validate(yaml.safe_load(text))
    assert "v: 1" not in text and "scope:" not in text  # defaults left out
    parsed = parse_suite_file(
        text, suite_kind="flow_tests", flow_slug="invoice-reminders", draft_hash="0123456789abcdef"
    )
    assert parsed.warnings == []
    [case] = parsed.cases
    assert case.name == "Order 42"
    assert case.fixture == FlowFixture.model_validate(_cases()[0]["fixture"])
    assert case.assertions == _cases()[0]["assertions"]


def test_an_import_warns_about_another_flow_or_version() -> None:
    text = export_suite(
        suite_name="t", suite_kind="flow_tests", description="", flow_name="Other", cases=_cases()
    )
    parsed = parse_suite_file(
        text, suite_kind="flow_tests", flow_slug="invoice-reminders", draft_hash="ffffffffffffffff"
    )
    assert any("“other”" in warning for warning in parsed.warnings)
    assert any(
        "another version" in warning and "Order 42" in warning for warning in parsed.warnings
    )


def test_export_refuses_a_secret() -> None:
    cases = _cases()
    cases[0]["fixture"]["trigger"]["items"] = [{"json": {"token": "ghp_" + "a1B2" * 9}}]
    with pytest.raises(CaseFileError) as refused:
        export_suite(
            suite_name="t", suite_kind="flow_tests", description="", flow_name="F", cases=cases
        )
    assert refused.value.code == "secret_material_found"
    assert any("github_token" in line for line in refused.value.detail)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("a: [1,\n b", "line 2"),
        ("- just a list", "a mapping"),
        ("apiVersion: tamtree.dev/v1\nkind: EvalSuite\nspec: {cases: []}\n", "no cases"),
    ],
)
def test_an_unreadable_file_says_why(content: str, expected: str) -> None:
    with pytest.raises(CaseFileError) as refused:
        parse_suite_file(content, suite_kind="flow_tests", flow_slug=None, draft_hash=None)
    assert expected in str(refused.value) + " ".join(refused.value.detail)


def test_a_file_for_another_kind_of_suite_says_so_once() -> None:
    text = export_suite(
        suite_name="t", suite_kind="flow_tests", description="", flow_name="F", cases=_cases()
    )
    with pytest.raises(CaseFileError) as refused:
        parse_suite_file(text, suite_kind="standard", flow_slug=None, draft_hash=None)
    assert refused.value.detail == [
        "spec.suite_kind: the file holds a workflow's test cases;"
        " this suite holds conversation cases"
    ]
