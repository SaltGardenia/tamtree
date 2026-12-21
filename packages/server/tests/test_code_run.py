"""Run Code helpers — the fast, container-free half: log/error
sanitization (ST-8) and Input Data resolution (ST-3). The HTTP
endpoint's gates + execution are covered in test_studio_code.py."""

import pytest
from tamtree_kernel import FlowDefinition, VariableSpec
from tamtree_plugin_sdk import Item
from tamtree_server.code.run import (
    build_editor_scope,
    resolve_inputs,
    sanitize_error,
    strip_control,
    variable_defaults,
)


@pytest.mark.code_security
def test_st_8_strip_control_removes_ansi_and_control_chars() -> None:
    # ST-8: ANSI colour + a raw control byte + a script-looking string — the
    # escapes/control chars go, the (inert) text stays for text-only rendering.
    dirty = "\x1b[31mred\x1b[0m\x07 <script>alert(1)</script>"
    assert strip_control(dirty) == "red <script>alert(1)</script>"


def test_sanitize_error_is_inert_and_capped() -> None:
    assert sanitize_error("\x1b[1mboom\x1b[0m") == "boom"
    assert sanitize_error("") == "code failed"
    assert len(sanitize_error("x" * 5000)) <= 601


def test_resolve_inputs_flattens_literals_and_expressions() -> None:
    inputs = resolve_inputs(
        [
            {"key": "a", "value": 5},
            {"key": "b", "value": '{{ $json["n"] }}'},
        ],
        sample_items=[{"json": {"n": 7}}],
        node_items={},
    )
    assert inputs == {"a": 5, "b": 7}


def test_resolve_inputs_rejects_duplicate_names() -> None:
    with pytest.raises(ValueError, match="can't share the name"):
        resolve_inputs(
            [{"key": "x", "value": 1}, {"key": "x", "value": 2}],
            sample_items=[{"json": {}}],
            node_items={},
        )


@pytest.mark.code_security
def test_st_3_resolve_inputs_cannot_reach_credential_material() -> None:
    # ST-3: there is no credentials accessor in the scope, so an Input
    # Data expression reaching for one fails with a plain-language error — it
    # can never resolve to a secret value.
    with pytest.raises(ValueError) as excinfo:
        resolve_inputs(
            [{"key": "leak", "value": '{{ $credentials["api_key"] }}'}],
            sample_items=[{"json": {}}],
            node_items={},
        )
    message = str(excinfo.value)
    # The label is "Inputs" now (the vocabulary lock): one word per concept,
    # and "input" belongs to the items arriving from the step before.
    assert "Inputs" in message
    assert "credentials" in message  # the refusal names the unknown variable


# ---------------------------------------------------------------------------
#  — `$vars` in the editor's scope.
#
# The bug these pin: `resolve_inputs` built its `ExpressionScope` inline and
# left `variables` at its empty default, so `{{ $vars['x'] }}` resolved to
# `None` in Run Code and to the real value in a real run — the same expression,
# two answers, and no error on either path to say so.
# ---------------------------------------------------------------------------


def test_resolve_inputs_reads_vars_from_the_flows_declared_defaults() -> None:
    inputs = resolve_inputs(
        [{"key": "attempts", "value": "{{ $vars['retries'] }}"}],
        sample_items=[{"json": {}}],
        node_items={},
        variables={"retries": 3},
    )
    assert inputs == {"attempts": 3}


def test_resolve_inputs_without_variables_is_the_original_behaviour() -> None:
    # Every caller predating omits the argument, and an omitted `$vars` is
    # empty rather than absent: reading one is not an error, it is `None`.
    assert resolve_inputs(
        [{"key": "x", "value": "{{ $vars['anything'] }}"}],
        sample_items=[{"json": {}}],
        node_items={},
    ) == {"x": None}


def test_an_undeclared_variable_still_resolves_to_none_without_raising() -> None:
    # Splits the two sides on purpose: an undeclared *write* fails at save,
    # an undeclared *read* is a lint, because a `{{ $vars['typo'] }}` that
    # blocked publishing would make a flow unsaveable mid-edit. The editor must
    # not be stricter than the runtime it is approximating.
    assert resolve_inputs(
        [{"key": "x", "value": "{{ $vars['typo'] }}"}],
        sample_items=[{"json": {}}],
        node_items={},
        variables={"declared": 1},
    ) == {"x": None}


def test_a_declared_variable_with_no_default_reads_as_none_not_undeclared() -> None:
    # `variable_defaults` keeps a `None` default rather than dropping the key.
    # The two look identical through `$vars[…]` and are different facts; the
    # distinction is what the Run Code pane prints.
    definition = FlowDefinition(
        flow_type="pipeline",
        nodes=[],
        nodes_in_order=[],
        connections=[],
        variables=[VariableSpec(name="unset", type="string")],
    )
    assert variable_defaults(definition) == {"unset": None}


def test_variable_defaults_matches_what_a_real_run_seeds() -> None:
    # The editor's starting values are the run's starting values — the same
    # comprehension `load_execution_plan` uses for `plan.variable_defaults`.
    definition = FlowDefinition(
        flow_type="pipeline",
        nodes=[],
        nodes_in_order=[],
        connections=[],
        variables=[
            VariableSpec(name="retries", type="number", default=3),
            VariableSpec(name="label", type="string", default="draft"),
        ],
    )
    assert variable_defaults(definition) == {"retries": 3, "label": "draft"}


def test_variable_defaults_of_no_draft_is_empty_not_an_error() -> None:
    # The editor routinely has no parseable draft; a scope with no variables is
    # the right answer there, not a 500.
    assert variable_defaults(None) == {}


@pytest.mark.code_security
def test_st_3_vars_in_scope_adds_no_credential_reachability() -> None:
    # The scope grew by one accessor, and the ST-3 argument is unchanged: what
    # `$vars` holds is flow-declared data an author typed into Flow settings,
    # and there is still no credentials accessor to resolve.
    with pytest.raises(ValueError) as excinfo:
        resolve_inputs(
            [{"key": "leak", "value": '{{ $credentials["api_key"] }}'}],
            sample_items=[{"json": {}}],
            node_items={},
            variables={"retries": 3},
        )
    assert "credentials" in str(excinfo.value)


def test_build_editor_scope_carries_items_upstream_and_vars_together() -> None:
    scope = build_editor_scope(
        sample_items=[{"json": {"n": 1}}],
        node_items={"fetch": {"main": [Item(json={"id": "a"})]}},
        variables={"retries": 3},
    )
    assert scope.item.json_ == {"n": 1}
    assert scope.node_items["fetch"]["main"][0].json_ == {"id": "a"}
    assert scope.variables == {"retries": 3}
    # Deliberately absent: the editor has no run to name, and the node's own
    # params are the thing being edited.
    assert scope.workflow_id == ""
    assert scope.execution_id == ""
    assert scope.params == {}
    # `$env()` is gated by an allowlist the API host answers differently from a
    # worker, and reading the wrong environment is worse than reading none.
    assert scope.env == {}
