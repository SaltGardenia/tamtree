"""Seams for eval runs and promotion gates: what `EvalRunWorkflow` and
`PromotionWorkflow` need from the server. Re-exported from
`tamtree_engine.stores`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from tamtree_engine.models import (
        CaseRunRefused,
        CaseTurnResult,
        CaseTurnRun,
        EvalCaseOutcome,
        EvalPlan,
        OnlineEvalTarget,
        OnlineJudgeOutcome,
        OnlineRollupResult,
        OnlineSampleRun,
        PromotionGateItem,
        PromotionOutcome,
    )


@runtime_checkable
class EvalGateway(Protocol):
    """Seams for `EvalRunWorkflow`. Implemented in the server —
     rule 4 forbids the engine importing `tamtree_evals`, so everything
    catalog-shaped (assertion parsing, `evaluate_case`, `suite_score`, the
    judge chat callable) lives behind this seam, exactly like `Ingestor`
    keeps the AI stack out of the KB ingest activities."""

    async def load_plan(self, workspace_id: str, eval_run_id: str) -> EvalPlan:
        """Read the `eval_runs` row plus its suite's case ids and the target
        flow's coordinates, and flip the row to `running`. Raises when the
        eval run, suite, or flow no longer resolves (the workflow then
        records the failure via `record_results`)."""
        ...

    async def create_case_run(
        self,
        workspace_id: str,
        *,
        eval_run_id: str,
        case_id: str,
        flow_id: str,
        flow_version: int,
        turn: int = 0,
    ) -> str | CaseTurnRun | CaseRunRefused | None:
        """Create one queued child run (trigger_type `eval`) with the case's
        input staged as its trigger doc, and return its run id. Idempotent
        per (eval_run_id, case_id) — an activity retry returns the original
        run instead of starting a second one. None when the workspace's
        concurrent-run quota refuses the admit — the case then fails
        closed, like any other child-run failure. `CaseRunRefused` when the
        case no longer fits the flow: it fails
        closed with that detail, and no run is created.

        A conversation case of several turns answers `CaseTurnRun` for
        `turn` (0-based): that turn's run, idempotent per (eval run, case,
        turn), whose message the caller passes as the crew's opening input."""
        ...

    async def evaluate_case_run(
        self,
        workspace_id: str,
        *,
        case_id: str,
        run_id: str,
        judge_profile_name: str | None,
        run_status: str,
        run_error: str | None = None,
        answer: str | None = None,
        turns: list[CaseTurnResult] | None = None,
    ) -> EvalCaseOutcome:
        """Assemble the finished child run as a `RunResult` (output doc /
        answer, recorded tool calls, cost/latency/tokens) and evaluate the
        case's assertions against it. Fail-closed: a failed/cancelled child
        run, or anything uncheckable, produces a failed outcome with detail —
        never a pass and never a raise. `turns`: a conversation case's
        finished turns in order, the last being `run_id`."""
        ...

    async def record_results(
        self,
        workspace_id: str,
        eval_run_id: str,
        *,
        outcomes: list[EvalCaseOutcome],
        error: str | None = None,
    ) -> float:
        """Record the terminal eval run: weighted suite score + per-case
        results onto the `eval_runs` row (`failed` when `error` is set, else
        `succeeded`). Returns the recorded score. Idempotent."""
        ...

    # -- Online quality (same seam: judge + catalog stay server-side)

    async def list_online_targets(self) -> list[OnlineEvalTarget]:
        """Workspaces with online sampling enabled (`online_eval_sample_pct`
        setting > 0), each with its sampling rate and drift delta."""
        ...

    async def sample_online_runs(
        self, workspace_id: str, *, sample_pct: float, lookback_hours: float
    ) -> list[OnlineSampleRun]:
        """Sample completed prod runs (succeeded, non-eval trigger, a real
        published version) from the lookback window that have no
        `online_eval_samples` row yet — the anti-join is what makes a
        re-sampled window idempotent."""
        ...

    async def judge_online_sample(
        self, workspace_id: str, *, run_id: str, flow_id: str, flow_version: int
    ) -> OnlineJudgeOutcome:
        """Judge one sampled run's output against the generic quality rubric
        (workspace `eval_judge_model_profile`), normalize the 1-5 verdict to
        0..1, and record the `online_eval_samples` row. Fail-soft: a judge
        failure records an error row (never raises, never blocks anything)."""
        ...

    async def rollup_quality(self, workspace_id: str, *, drift_delta: float) -> OnlineRollupResult:
        """Recompute `quality_rollups` per (flow, version, day) from the
        recent samples, then flag drift: a version whose 7-day sample-weighted
        rolling score sits more than `drift_delta` below its promotion-gate
        baseline (`flow_versions.eval_score`) gets `drift_alert` set and — on
        the false→true transition only — an `audit_log` row."""
        ...


@runtime_checkable
class PromotionGateway(Protocol):
    """Seam for `PromotionWorkflow`. Implemented in the server: after
    each gate's `EvalRunWorkflow` has run, read every gate's `eval_runs` score
    and, when all pass their thresholds, **activate** the candidate flow
    version (move `active_version_id`, stamp `flow_versions.eval_score`,
    re-register triggers for an active flow) — else flip the version to
    `blocked`. Fail-closed: a missing/failed/incomplete eval run never passes
    its gate. Idempotent (safe to replay on activity retry)."""

    async def finalize_promotion(
        self,
        workspace_id: str,
        *,
        flow_id: str,
        version_id: str,
        candidate_version: int,
        gates: list[PromotionGateItem],
    ) -> PromotionOutcome: ...
