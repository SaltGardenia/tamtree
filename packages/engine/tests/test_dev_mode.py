"""Part 2 — dev-mode node-step scheduling.

Under `TAMTREE_ENV=dev` (plumbed as `EngineSettings.dev_mode` →
`WorkflowPlan.dev_mode`), a node activity gets an hour, no heartbeat timeout, and
a single attempt — so a breakpoint-paused step is not timed out or retried out
from under the debugger. Prod scheduling is unchanged. The decision functions are
pure, so they are asserted directly (and their determinism keeps replays stable).
"""

from datetime import timedelta
from typing import Any

from tamtree_engine.models import PlanNode, WorkflowPlan
from tamtree_engine.runtime import EngineSettings
from tamtree_engine.workflows.pipeline import (
    _DEV_NODE_TIMEOUT,
    _node_step_heartbeat,
    _node_step_retry,
    _node_step_timeout,
)


def _node(**overrides: Any) -> PlanNode:
    return PlanNode(id="n1", type="tamtree.set", **overrides)


# -- timeout --------------------------------------------------------------------


def test_timeout_stretched_in_dev() -> None:
    assert _node_step_timeout(_node(timeout_s=30), dev_mode=True) == _DEV_NODE_TIMEOUT
    assert _DEV_NODE_TIMEOUT == timedelta(hours=1)  # noqa: SIM300


def test_timeout_unchanged_in_prod() -> None:
    assert _node_step_timeout(_node(timeout_s=30), dev_mode=False) == timedelta(seconds=30)
    # default node timeout stays 120s in prod.
    assert _node_step_timeout(_node(), dev_mode=False) == timedelta(seconds=120)


# -- heartbeat ------------------------------------------------------------------


def test_heartbeat_disabled_in_dev_kept_in_prod() -> None:
    assert _node_step_heartbeat(dev_mode=True) is None
    assert _node_step_heartbeat(dev_mode=False) == timedelta(seconds=30)


# -- retry ----------------------------------------------------------------------


def test_retry_pinned_to_one_in_dev() -> None:
    # a node that would retry up to 4 times in prod gets exactly one attempt in dev.
    node = _node(retry_on_fail=True, max_retries=3)
    assert _node_step_retry(node, dev_mode=True).maximum_attempts == 1


def test_retry_respected_in_prod() -> None:
    node = _node(retry_on_fail=True, max_retries=3)
    assert _node_step_retry(node, dev_mode=False).maximum_attempts == 4
    assert _node_step_retry(_node(retry_on_fail=False), dev_mode=False).maximum_attempts == 1


# -- plumbing default -----------------------------------------------------------


def test_defaults_are_prod_safe() -> None:
    # append-only: a plan/settings without dev_mode reads False (prod path), so
    # replayed histories and default boots never stretch anything.
    assert EngineSettings().dev_mode is False
    assert WorkflowPlan(task_queue="tq", nodes=[], edges=[]).dev_mode is False
