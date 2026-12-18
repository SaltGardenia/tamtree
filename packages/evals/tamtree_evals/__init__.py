"""Tamtree built-in evals pack (first-party plugin).

The assertion catalog plus the default LLM-as-judge, registered through
`tamtree.eval_judges` — the kernel ships zero judges; this pack is the
built-in set, loaded like any community plugin.
"""

from tamtree_plugin_sdk import EvalJudge

from tamtree_evals.assertions import (
    AnyAssertion,
    AssertionResult,
    CaseResult,
    EvalContext,
    RetrievedPassage,
    RunResult,
    StepResult,
    ToolCall,
    evaluate_case,
    mentioned_steps,
    parse_assertions,
    suite_score,
)
from tamtree_evals.conversation import (
    CaseAsk,
    CasePage,
    CaseTurn,
    ConversationInput,
    case_input,
    case_turns,
)
from tamtree_evals.fixture import (
    FixtureBasis,
    FixtureMock,
    FixtureRecord,
    FixtureScope,
    FixtureTrigger,
    FlowFixture,
    applied_overrides,
    fixture_node_ids,
    replayed_mocks,
    stale_steps,
    stale_variables,
)
from tamtree_evals.judge import LlmJudge

__version__ = "0.1.0.dev0"

__all__ = [
    "JUDGES",
    "AnyAssertion",
    "AssertionResult",
    "CaseAsk",
    "CasePage",
    "CaseResult",
    "CaseTurn",
    "ConversationInput",
    "EvalContext",
    "FixtureBasis",
    "FixtureMock",
    "FixtureRecord",
    "FixtureScope",
    "FixtureTrigger",
    "FlowFixture",
    "LlmJudge",
    "RetrievedPassage",
    "RunResult",
    "StepResult",
    "ToolCall",
    "applied_overrides",
    "case_input",
    "case_turns",
    "evaluate_case",
    "fixture_node_ids",
    "mentioned_steps",
    "parse_assertions",
    "replayed_mocks",
    "stale_steps",
    "stale_variables",
    "suite_score",
]

# `tamtree.eval_judges` entry-point target — one instance per judge,
# registered under its `name` (same convention as tamtree_guardrails.DETECTORS).
JUDGES: list[EvalJudge] = [LlmJudge()]
