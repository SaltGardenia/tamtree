"""Eval runs (tamtree-system): what `EvalRunWorkflow` and its activities pass
each other. Re-exported from `tamtree_engine.models`."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class EvalRunInput(BaseModel):
    """`EvalRunWorkflow` argument (tamtree-system): which `eval_runs`
    row to execute. Everything else (suite, cases, flow coordinates) is read
    activity-side through the `EvalGateway` seam — refs-not-payloads."""

    workspace_id: str
    eval_run_id: str


class EvalPlan(BaseModel):
    """What `load_eval_plan` hands the workflow: the pinned target flow and
    the case ids to fan out. Case payloads (input/assertions) stay
    activity-side — each `run_eval_case` re-reads its case row."""

    workspace_id: str
    eval_run_id: str
    flow_id: str
    flow_version: int
    flow_type: str  # "pipeline" | "crew" — picks the child workflow class
    task_queue: str
    judge_profile_name: str | None = None  # suite override; workspace fallback
    case_ids: list[str] = Field(default_factory=list)


class EvalCaseRunInput(BaseModel):
    """One `run_eval_case` activity invocation: run this case against the
    plan's flow as a fresh child run in simulate mode, then evaluate its
    assertions against the finished run."""

    workspace_id: str
    eval_run_id: str
    case_id: str
    flow_id: str
    flow_version: int
    flow_type: str
    task_queue: str
    judge_profile_name: str | None = None


class CaseRunRefused(BaseModel):
    """`EvalGateway.create_case_run`'s answer when a case can't run at all —
    its test case no longer fits the flow it runs against.
    The case fails closed with `detail`, the
    same as a refused or failed child run."""

    detail: str


class CaseTurnRun(BaseModel):
    """`EvalGateway.create_case_run`'s answer for one turn of a conversation
    case of several: the run, the message it opens on, the conversation
    (thread) it runs on, and how many turns the case has."""

    run_id: str
    message: str
    conversation_id: str
    turns: int


class CaseTurnResult(BaseModel):
    """One finished turn of a conversation case, for `evaluate_case_run`."""

    run_id: str
    answer: str | None = None


class EvalCaseOutcome(BaseModel):
    """One case's verdict through history: pass/fail plus the per-assertion
    results (small dicts — details are clipped by the evals package). `detail`
    carries a case-level failure reason when the child run itself failed,
    timed out, or could not be evaluated (fail-closed)."""

    case_id: str
    run_id: str | None = None
    name: str = ""
    passed: bool = False
    weight: float = 1.0
    detail: str | None = None
    results: list[dict[str, Any]] = Field(default_factory=list)


class FinalizeEvalRunInput(BaseModel):
    """`finalize_eval_run` payload: the collected outcomes (the gateway
    computes the weighted suite score and records everything on the
    `eval_runs` row), or the load/dispatch error that failed the eval run."""

    workspace_id: str
    eval_run_id: str
    outcomes: list[EvalCaseOutcome] = Field(default_factory=list)
    error: str | None = None


class EvalRunOutput(BaseModel):
    eval_run_id: str
    status: Literal["succeeded", "failed"]
    score: float = 0.0
    cases: int = 0
