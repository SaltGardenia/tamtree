"""Does a test case still fit its workflow?

A case names steps (its stubs, kept settings, live list, trigger), sets
variables, and keeps step settings of its own (`overrides`). The workflow it
runs against moves on — a step is deleted, replaced by another kind of step, a
setting renamed or given new rules — and a case written earlier may no longer
fit. `case_issues` lists every way it doesn't, each with what to do about it, so
the case is checked when it is loaded (the test list, the case editor, Test
with, import) and refused before it runs, rather than failing partway.

Every issue blocks a run. "The workflow changed since the
case was written" (`basis_changed`) is information, not an issue: it is not
listed here.
"""

from collections.abc import Collection, Mapping
from typing import Any, Literal

from pydantic import BaseModel
from tamtree_engine import check_step_params
from tamtree_evals import FlowFixture
from tamtree_kernel import FlowDefinition
from tamtree_plugin_sdk import NodeManifest, ParamField

__all__ = ["CaseIssue", "case_issues", "incompatible_message", "stale_issues"]

IssueKind = Literal[
    "step_removed",
    "step_type_changed",
    "setting_unknown",
    "setting_invalid",
    "stub_port_unknown",
    "variable_undeclared",
]

#: The one-click fix the editor offers for an issue:
#: `forget_step` removes everything the case says about the step (its stub,
#: kept settings, live flag); `drop_setting` / `use_workflow_value` remove one
#: kept setting (the workflow's value then applies); `stub_main_port` moves a
#: stub to the step's `main` port; `remove_stub`; `remove_variable`.
IssueFix = Literal[
    "forget_step",
    "drop_setting",
    "use_workflow_value",
    "stub_main_port",
    "remove_stub",
    "remove_variable",
]


class CaseIssue(BaseModel):
    kind: IssueKind
    #: The step (or, for `variable_undeclared`, the variable) it concerns.
    step: str | None = None
    setting: str | None = None
    variable: str | None = None
    message: str
    fix: IssueFix | None = None


def _named_steps(fixture: FlowFixture) -> dict[str, list[str]]:
    """Each step the fixture names, and what names it."""
    named: dict[str, list[str]] = {}
    for step in fixture.mocks:
        named.setdefault(step, []).append("stub")
    for step in fixture.overrides:
        named.setdefault(step, []).append("kept settings")
    for step in fixture.live:
        named.setdefault(step, []).append("runs live")
    if fixture.trigger is not None and fixture.trigger.node:
        named.setdefault(fixture.trigger.node, []).append("trigger")
    return named


def _removed(step: str, uses: list[str]) -> CaseIssue:
    return CaseIssue(
        kind="step_removed",
        step=step,
        message=(
            f"The workflow has no step `{step}` any more; the case still has its "
            + " and ".join(uses)
            + "."
        ),
        fix="forget_step",
    )


def _is_expression(value: Any) -> bool:
    return isinstance(value, str) and "{{" in value


def _value_problem(param: ParamField, value: Any) -> str | None:
    """Why a kept value can't be this setting's, by its declared type; None
    when it fits (or can't be judged until the run: an expression)."""
    if value is None or _is_expression(value):
        return None
    if param.type == "number" and (isinstance(value, bool) or not isinstance(value, int | float)):
        return "must be a number"
    if param.type == "boolean" and not isinstance(value, bool):
        return "must be true or false"
    if param.options and param.type in ("options", "multi_options"):
        allowed = {option.value for option in param.options}
        chosen = value if isinstance(value, list) else [value]
        unknown = [str(v) for v in chosen if v not in allowed]
        if unknown:
            return f"is no longer one of its choices ({', '.join(unknown)})"
    return None


def _setting_issues(
    step: str, kept: Mapping[str, Any], node: Any, manifest: NodeManifest
) -> list[CaseIssue]:
    issues: list[CaseIssue] = []
    params = {param.name: param for param in manifest.params}
    for name in sorted(kept):
        if name not in params:
            issues.append(
                CaseIssue(
                    kind="setting_unknown",
                    step=step,
                    setting=name,
                    message=(
                        f"Step `{step}` has no setting `{name}` any more; the case keeps a value"
                        " for it."
                    ),
                    fix="drop_setting",
                )
            )
            continue
        problem = _value_problem(params[name], kept[name])
        if problem is not None:
            issues.append(
                CaseIssue(
                    kind="setting_invalid",
                    step=step,
                    setting=name,
                    message=f"Step `{step}`: the kept value of `{name}` {problem}.",
                    fix="use_workflow_value",
                )
            )
    flagged = {issue.setting for issue in issues}
    # The step's own rules (max values, refused combinations), on its
    # settings as the case would run it.
    merged = node.model_copy(update={"params": {**node.params, **dict(kept)}})
    for found in check_step_params(merged, manifest):
        if found.field is None or found.field not in kept or found.field in flagged:
            continue
        flagged.add(found.field)
        issues.append(
            CaseIssue(
                kind="setting_invalid",
                step=step,
                setting=found.field,
                message=f"Step `{step}`: the kept value of `{found.field}`: {found.message}",
                fix="use_workflow_value",
            )
        )
    return issues


def case_issues(
    fixture: FlowFixture,
    definition: FlowDefinition,
    manifests: Mapping[str, NodeManifest],
) -> list[CaseIssue]:
    """Every way `fixture` doesn't fit `definition` — the workflow it will
    run against — steps first in the order the case names them, then
    variables."""
    nodes = {node.id: node for node in definition.nodes}
    issues: list[CaseIssue] = []
    for step, uses in _named_steps(fixture).items():
        node = nodes.get(step)
        if node is None:
            issues.append(_removed(step, uses))
            continue
        was = fixture.basis.steps.get(step) if fixture.basis is not None else None
        if was is not None and was != node.type:
            issues.append(
                CaseIssue(
                    kind="step_type_changed",
                    step=step,
                    message=(
                        f"Step `{step}` is another kind of step now ({was} → {node.type}); the"
                        f" case's " + " and ".join(uses) + " were written for the old one."
                    ),
                    fix="forget_step",
                )
            )
            continue
        manifest = manifests.get(node.type)
        if manifest is None:
            continue  # an unknown node type is the workflow's problem, reported there
        kept = fixture.overrides.get(step)
        if kept:
            issues.extend(_setting_issues(step, kept, node, manifest))
        mock = fixture.mocks.get(step)
        if mock is not None:
            ports = {port.name for port in manifest.outputs}
            if mock.port not in ports:
                issues.append(
                    CaseIssue(
                        kind="stub_port_unknown",
                        step=step,
                        message=(
                            f"Step `{step}` has no output `{mock.port}` any more; the case's stub"
                            " is on it."
                        ),
                        fix="stub_main_port" if "main" in ports else "remove_stub",
                    )
                )
    declared = {variable.name for variable in definition.variables}
    issues.extend(stale_issues(fixture, nodes, declared, steps=False))
    return issues


def stale_issues(
    fixture: FlowFixture,
    node_ids: Collection[str],
    declared: Collection[str],
    *,
    steps: bool = True,
) -> list[CaseIssue]:
    """The issues that need only the workflow's step ids and variable names:
    what is listed while the draft doesn't validate (and `case_issues` can't
    run), and the variable half of `case_issues`."""
    issues: list[CaseIssue] = []
    if steps:
        known = set(node_ids)
        for step, uses in _named_steps(fixture).items():
            if step not in known:
                issues.append(_removed(step, uses))
    known_variables = set(declared)
    for name in sorted(fixture.variables):
        if name not in known_variables:
            issues.append(
                CaseIssue(
                    kind="variable_undeclared",
                    variable=name,
                    message=f"The workflow no longer declares `$vars.{name}`; the case sets it.",
                    fix="remove_variable",
                )
            )
    return issues


def incompatible_message(issues: Collection[CaseIssue]) -> str:
    """The reason a case is refused before it runs."""
    return "This test case no longer fits the workflow. " + " ".join(
        issue.message for issue in issues
    )
