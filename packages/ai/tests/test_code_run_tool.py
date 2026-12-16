"""The `code_run` built-in's crew side — the approval modes, the tool's
own pre-check, the interrupt it parks on, and the `always` gate."""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError
from tamtree_ai.tools import code_run as code_run_module
from tamtree_ai.tools.builtin import BuiltinToolEntry, builtin_tool_specs
from tamtree_ai.tools.code_run import (
    CODE_RUN_ENTRYPOINT,
    CODE_RUN_MAX_DATA_BYTES,
    always_gate,
    code_run,
    code_run_tool,
    code_run_view,
)


def _spec(approval: str | None = None) -> Any:
    entry = BuiltinToolEntry.model_validate({"id": "code_run", "approval": approval})
    (spec,) = builtin_tool_specs([entry])
    return spec


def test_the_spec_has_no_runtime_and_is_side_effecting() -> None:
    spec = _spec()
    assert spec.entrypoint == CODE_RUN_ENTRYPOINT
    assert spec.side_effecting
    # Its output is what the agent's own code made of inputs it already had.
    assert not spec.untrusted_source


@pytest.mark.parametrize(
    ("approval", "autonomous"),
    [(None, False), ("after_untrusted_content", False), ("always", False), ("never", True)],
)
def test_the_approval_mode_maps_onto_the_existing_gates(
    approval: str | None, autonomous: bool
) -> None:
    assert _spec(approval).allow_autonomous is autonomous


def test_approval_on_another_tool_is_refused() -> None:
    with pytest.raises(ValidationError, match="code_run only"):
        BuiltinToolEntry.model_validate({"id": "web_fetch", "approval": "never"})


def test_allow_autonomous_does_not_open_code_run() -> None:
    """`approval` is code_run's switch; the generic flag is ignored for it."""
    (spec,) = builtin_tool_specs([BuiltinToolEntry(id="code_run", allow_autonomous=True)])
    assert not spec.allow_autonomous


def test_a_refused_program_answers_without_parking(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_interrupt(_value: Any) -> Any:
        raise AssertionError("a refused program must not reach the engine")

    monkeypatch.setattr(code_run_module, "interrupt", no_interrupt)
    answer = json.loads(code_run("import os"))
    assert answer["ok"] is False
    assert "`import os` isn't allowed" in answer["error"]
    big = json.loads(code_run("result = 1", data="x" * (CODE_RUN_MAX_DATA_BYTES + 1)))
    assert "over 256 KB" in big["error"]


def test_an_accepted_program_parks_with_its_inputs(monkeypatch: pytest.MonkeyPatch) -> None:
    parked: list[Any] = []

    def fake_interrupt(value: Any) -> Any:
        parked.append(value)
        return {"ok": True, "result": 6}

    monkeypatch.setattr(code_run_module, "interrupt", fake_interrupt)
    answer = json.loads(code_run("result = sum(data)", data=[1, 2, 3], files=["/a.csv"]))
    assert answer == {"ok": True, "result": 6}
    assert parked == [
        {"kind": "code_run", "code": "result = sum(data)", "data": [1, 2, 3], "files": ["/a.csv"]}
    ]
    assert code_run_view(SimpleNamespace(value=parked[0])) == {
        "code": "result = sum(data)",
        "data": [1, 2, 3],
        "files": ["/a.csv"],
    }


def test_other_interrupts_are_not_code_runs() -> None:
    assert code_run_view(SimpleNamespace(value={"kind": "pipeline_call"})) is None
    assert code_run_view(SimpleNamespace(value={"action_requests": []})) is None
    assert code_run_view(None) is None


def test_the_tool_is_named_for_the_model() -> None:
    tool = code_run_tool()
    assert tool.name == "code_run"
    assert set(tool.args) == {"code", "data", "files"}


def test_always_gate_only_for_always() -> None:
    always = [BuiltinToolEntry.model_validate({"id": "code_run", "approval": "always"})]
    default = [BuiltinToolEntry(id="code_run")]
    assert always_gate(always, [_spec("always")]) is not None
    assert always_gate(default, [_spec()]) is None
    # Not bound (e.g. a catalog tool already took the id): nothing to gate.
    assert always_gate(always, []) is None
