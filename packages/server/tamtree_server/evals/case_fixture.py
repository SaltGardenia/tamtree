"""A flow's test case as a run's data source (4.1/4.2), for Studio's test runs.

Moved out of `studio.py`: the case's `FlowFixture` (refused when it no longer
fits the flow), and the mocks and kept settings it hands a run.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from tamtree_engine import StepMock
from tamtree_kernel import FlowDefinition, WorkspaceContext

from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps, workspace_tx

__all__ = ["fixture_mocks", "fixture_overrides", "load_case_fixture"]


async def load_case_fixture(
    deps: V1Deps,
    ctx: WorkspaceContext,
    flow_id: str,
    case_id: str,
    definition: FlowDefinition,
) -> Any:
    """A test case of this flow as a run's data source (4.1/4.2): its
    `FlowFixture` — mocks, trigger items, variables and live list. Refused
    (409 `case_incompatible`) when it no longer fits `definition`, the flow
    it would run: the run would fail partway."""
    async with workspace_tx(deps, ctx.workspace_id) as conn:
        raw_fixture = (
            await conn.execute(
                text(
                    "SELECT c.fixture FROM eval_cases c JOIN eval_suites s ON s.id = c.suite_id"
                    " WHERE c.id = :id AND s.flow_id = :flow"
                ),
                {"id": case_id, "flow": flow_id},
            )
        ).scalar_one_or_none()
    if raw_fixture is None:
        raise ApiError(404, "not_found", "that test case is not one of this flow's")
    from tamtree_evals import FlowFixture  # the evals pack may be absent on a kernel boot

    from tamtree_server.evals.case_issues import case_issues, incompatible_message

    fixture = FlowFixture.model_validate(raw_fixture)
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    issues = case_issues(fixture, definition, manifests)
    if issues:
        raise ApiError(
            409,
            "case_incompatible",
            incompatible_message(issues),
            detail=[issue.message for issue in issues],
        )
    return fixture


def fixture_mocks(fixture: Any, start_node_id: str | None) -> dict[str, StepMock]:
    """A case's mocks as run options, minus the step under test (it runs) and
    the steps it unpinned (`replay: false`)."""
    from tamtree_evals import replayed_mocks  # only called with a case's fixture

    return {
        node: StepMock(port=mock.port, items=mock.items)
        for node, mock in replayed_mocks(fixture).items()
        if node != start_node_id
    }


def fixture_overrides(fixture: Any) -> dict[str, dict[str, Any]]:
    """A case's kept settings as run options, minus those of the steps it
    unpinned from a recording: they run with the draft's."""
    from tamtree_evals import applied_overrides  # only called with a case's fixture

    return applied_overrides(fixture)
