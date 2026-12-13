"""Assertion-catalog tests: every type passes and fails on point,
the catalog validates unknown types away, cases fail closed on missing
seams/metrics, and the suite score is the weighted pass-rate."""

from typing import Any, ClassVar

import pytest
from pydantic import ValidationError
from tamtree_evals import (
    AssertionResult,
    EvalContext,
    RunResult,
    ToolCall,
    evaluate_case,
    parse_assertions,
    suite_score,
)
from tamtree_plugin_sdk import DetectorVerdict, JudgeScore


class StubJudge:
    name: ClassVar[str] = "stub"

    def __init__(self, score: float, rationale: str = "because") -> None:
        self._score = score
        self.calls: list[tuple[str, str, str]] = []

    async def score(
        self, rubric: str, input: str, output: str, context: dict[str, Any]
    ) -> JudgeScore:
        self.calls.append((rubric, input, output))
        return JudgeScore(score=self._score, rationale="because")


def _ctx(**kwargs: Any) -> EvalContext:
    return EvalContext(**kwargs)


async def _one(
    assertion: dict[str, Any], result: RunResult, ctx: EvalContext | None = None
) -> AssertionResult:
    case = await evaluate_case(parse_assertions([assertion]), result, ctx or _ctx())
    return case.results[0]


RESULT = RunResult(
    output_text="The refund was approved for order 42.",
    output_json={"status": "approved", "order": {"id": 42, "items": ["a", "b"]}},
    tool_calls=[ToolCall(name="crm.lookup", args={"order_id": 42, "expand": True})],
    cost_usd=0.03,
    latency_ms=1800,
    tokens=950,
)


# --- text / JSON-path family -------------------------------------------------


async def test_equals_on_text_and_json_path() -> None:
    assert (await _one({"type": "equals", "value": RESULT.output_text}, RESULT)).passed
    assert not (await _one({"type": "equals", "value": "something else"}, RESULT)).passed
    assert (await _one({"type": "equals", "path": "order.id", "value": 42}, RESULT)).passed
    missing = await _one({"type": "equals", "path": "order.missing", "value": 1}, RESULT)
    assert not missing.passed and "not found" in (missing.detail or "")


async def test_equals_without_path_and_non_string_value_compares_output_json() -> None:
    expected = {"status": "approved", "order": {"id": 42, "items": ["a", "b"]}}
    assert (await _one({"type": "equals", "value": expected}, RESULT)).passed


async def test_contains_and_not_contains() -> None:
    assert (await _one({"type": "contains", "value": "refund"}, RESULT)).passed
    assert not (await _one({"type": "contains", "value": "escalation"}, RESULT)).passed
    assert (await _one({"type": "contains", "path": "order.items", "value": "b"}, RESULT)).passed
    assert (await _one({"type": "not_contains", "value": "escalation"}, RESULT)).passed
    denied = await _one({"type": "not_contains", "value": "refund"}, RESULT)
    assert not denied.passed and "forbidden" in (denied.detail or "")


async def test_regex_match_and_bad_pattern() -> None:
    assert (await _one({"type": "regex", "pattern": r"order \d+"}, RESULT)).passed
    assert not (await _one({"type": "regex", "pattern": r"^denied"}, RESULT)).passed
    bad = await _one({"type": "regex", "pattern": "("}, RESULT)
    assert not bad.passed and "bad pattern" in (bad.detail or "")


async def test_json_schema_on_document_path_and_text_fallback() -> None:
    schema = {"type": "object", "required": ["status"]}
    assert (await _one({"type": "json_schema", "schema": schema}, RESULT)).passed
    strict = {"type": "object", "properties": {"status": {"type": "integer"}}}
    failed = await _one({"type": "json_schema", "schema": strict}, RESULT)
    assert not failed.passed and "schema violation" in (failed.detail or "")
    # no output_json -> the output text is parsed as JSON
    text_result = RunResult(output_text='{"ok": true}')
    assert (await _one({"type": "json_schema", "schema": {"type": "object"}}, text_result)).passed
    not_json = await _one({"type": "json_schema", "schema": {}}, RunResult(output_text="plain"))
    assert not not_json.passed and "not valid JSON" in (not_json.detail or "")


# --- tool family --------------------------------------------------------------


async def test_tool_called_with_and_without_arg_matchers() -> None:
    assert (await _one({"type": "tool_called", "tool": "crm.lookup"}, RESULT)).passed
    assert (
        await _one({"type": "tool_called", "tool": "crm.lookup", "args": {"order_id": 42}}, RESULT)
    ).passed
    wrong_args = await _one(
        {"type": "tool_called", "tool": "crm.lookup", "args": {"order_id": 7}}, RESULT
    )
    assert not wrong_args.passed
    assert not (await _one({"type": "tool_called", "tool": "email.send"}, RESULT)).passed


async def test_tool_not_called() -> None:
    assert (await _one({"type": "tool_not_called", "tool": "email.send"}, RESULT)).passed
    called = await _one({"type": "tool_not_called", "tool": "crm.lookup"}, RESULT)
    assert not called.passed and "was called" in (called.detail or "")
    # arg matcher narrows the prohibition
    assert (
        await _one(
            {"type": "tool_not_called", "tool": "crm.lookup", "args": {"order_id": 7}}, RESULT
        )
    ).passed


# --- budget family ------------------------------------------------------------


@pytest.mark.parametrize(
    ("assertion_type", "passing", "failing"),
    [
        ("max_cost_usd", 0.05, 0.01),
        ("max_latency_ms", 2000, 1000),
        ("max_tokens", 1000, 100),
    ],
)
async def test_budget_assertions(assertion_type: str, passing: float, failing: float) -> None:
    assert (await _one({"type": assertion_type, "limit": passing}, RESULT)).passed
    over = await _one({"type": assertion_type, "limit": failing}, RESULT)
    assert not over.passed and "exceeds limit" in (over.detail or "")


async def test_budget_assertion_fails_closed_when_metric_missing() -> None:
    bare = RunResult(output_text="x")
    result = await _one({"type": "max_cost_usd", "limit": 1.0}, bare)
    assert not result.passed and "not captured" in (result.detail or "")


# --- no_pii -------------------------------------------------------------------


async def test_no_pii_uses_injected_detector_and_fails_closed_without_one() -> None:
    async def clean(text: str) -> DetectorVerdict:
        return DetectorVerdict(action="allow")

    async def dirty(text: str) -> DetectorVerdict:
        return DetectorVerdict(action="redact", detail="pii: email", redacted_text="x")

    assert (await _one({"type": "no_pii"}, RESULT, _ctx(pii_check=clean))).passed
    flagged = await _one({"type": "no_pii"}, RESULT, _ctx(pii_check=dirty))
    assert not flagged.passed and "pii: email" in (flagged.detail or "")
    unwired = await _one({"type": "no_pii"}, RESULT)
    assert not unwired.passed and "no pii detector" in (unwired.detail or "")


# --- judge --------------------------------------------------------------------


async def test_judge_threshold_and_score_surface() -> None:
    passing_judge = StubJudge(4.5)
    ctx = _ctx(judges={"llm": passing_judge})
    result = await _one(
        {"type": "judge", "rubric": "Polite and correct.", "threshold": 4.0}, RESULT, ctx
    )
    assert result.passed and result.score == 4.5

    failing = await _one(
        {"type": "judge", "rubric": "Polite and correct.", "threshold": 4.0},
        RESULT,
        _ctx(judges={"llm": StubJudge(2.0)}),
    )
    assert not failing.passed and failing.score == 2.0
    assert "below threshold" in (failing.detail or "")


async def test_judge_receives_case_input_and_output() -> None:
    judge = StubJudge(5.0)
    case = await evaluate_case(
        parse_assertions([{"type": "judge", "rubric": "r"}]),
        RESULT,
        _ctx(judges={"llm": judge}),
        case_input="please refund order 42",
    )
    assert case.passed
    assert judge.calls == [("r", "please refund order 42", RESULT.output_text)]


async def test_judge_missing_impl_or_error_fails_the_assertion_not_the_run() -> None:
    missing = await _one({"type": "judge", "rubric": "r"}, RESULT, _ctx())
    assert not missing.passed and "no eval judge registered" in (missing.detail or "")

    class BrokenJudge:
        name: ClassVar[str] = "llm"

        async def score(
            self, rubric: str, input: str, output: str, context: dict[str, Any]
        ) -> JudgeScore:
            raise RuntimeError("judge model unreachable")

    broken = await _one(
        {"type": "judge", "rubric": "r"}, RESULT, _ctx(judges={"llm": BrokenJudge()})
    )
    assert not broken.passed and "judge model unreachable" in (broken.detail or "")


async def test_judge_threshold_validation() -> None:
    with pytest.raises(ValidationError):
        parse_assertions([{"type": "judge", "rubric": "r", "threshold": 9}])


# --- catalog / case / suite semantics ------------------------------------------


def test_parse_assertions_rejects_unknown_type_and_bad_params() -> None:
    with pytest.raises(ValidationError):
        parse_assertions([{"type": "sentiment", "value": "positive"}])
    with pytest.raises(ValidationError):
        parse_assertions([{"type": "max_tokens", "limit": -1}])
    with pytest.raises(ValidationError):
        parse_assertions([{"type": "contains"}])


def test_catalog_covers_all_twelve_types() -> None:
    parsed = parse_assertions(
        [
            {"type": "equals", "value": "x"},
            {"type": "contains", "value": "x"},
            {"type": "not_contains", "value": "x"},
            {"type": "regex", "pattern": "x"},
            {"type": "json_schema", "schema": {}},
            {"type": "tool_called", "tool": "t"},
            {"type": "tool_not_called", "tool": "t"},
            {"type": "max_cost_usd", "limit": 1},
            {"type": "max_latency_ms", "limit": 1},
            {"type": "max_tokens", "limit": 1},
            {"type": "no_pii"},
            {"type": "judge", "rubric": "r"},
        ]
    )
    assert [a.type for a in parsed] == [
        "equals",
        "contains",
        "not_contains",
        "regex",
        "json_schema",
        "tool_called",
        "tool_not_called",
        "max_cost_usd",
        "max_latency_ms",
        "max_tokens",
        "no_pii",
        "judge",
    ]


async def test_case_passes_iff_all_assertions_pass() -> None:
    assertions = parse_assertions(
        [{"type": "contains", "value": "refund"}, {"type": "contains", "value": "nope"}]
    )
    case = await evaluate_case(assertions, RESULT, _ctx())
    assert not case.passed
    assert [r.passed for r in case.results] == [True, False]

    all_green = await evaluate_case(assertions[:1], RESULT, _ctx())
    assert all_green.passed


def test_suite_score_is_weighted_pass_rate_and_empty_scores_zero() -> None:
    from tamtree_evals import CaseResult

    results = [
        CaseResult(passed=True, weight=1.0),
        CaseResult(passed=True, weight=3.0),
        CaseResult(passed=False, weight=1.0),
    ]
    assert suite_score(results) == pytest.approx(4.0 / 5.0)
    assert suite_score([]) == 0.0


# -- Conversation cases of several turns ---------------------------------------


async def test_an_assertion_checks_the_turn_it_names_and_the_last_by_default() -> None:
    first = RunResult(output_text="Noted: the vendor is Acme.")
    last = RunResult(output_text="I don't know.")
    turns = [(first, "the vendor is Acme"), (last, "which vendor?")]
    case = await evaluate_case(
        parse_assertions(
            [
                {"type": "contains", "value": "Acme", "turn": 1},
                {"type": "contains", "value": "Acme"},
            ]
        ),
        last,
        _ctx(),
        case_input="which vendor?",
        turns=turns,
    )
    assert [r.passed for r in case.results] == [True, False]
    assert not case.passed


async def test_a_turn_the_case_does_not_have_fails_closed() -> None:
    case = await evaluate_case(
        parse_assertions([{"type": "contains", "value": "x", "turn": 3}]),
        RunResult(output_text="x"),
        _ctx(),
        turns=[(RunResult(output_text="x"), "a"), (RunResult(output_text="x"), "b")],
    )
    assert not case.passed
    assert case.results[0].detail == "the case has no turn 3 (it has 2)"


async def test_a_judge_on_a_turn_sees_that_turns_message() -> None:
    judge = StubJudge(5.0)
    await evaluate_case(
        parse_assertions([{"type": "judge", "rubric": "ok", "judge": "stub", "turn": 1}]),
        RunResult(output_text="second answer"),
        _ctx(judges={"stub": judge}),
        case_input="second",
        turns=[(RunResult(output_text="first answer"), "first"), (RunResult(), "second")],
    )
    assert judge.calls == [("ok", "first", "first answer")]


def test_turn_is_one_based_and_left_out_when_unset() -> None:
    with pytest.raises(ValidationError):
        parse_assertions([{"type": "contains", "value": "x", "turn": 0}])
    (parsed,) = parse_assertions([{"type": "tool_called", "tool": "task"}])
    assert "turn" not in parsed.model_dump(exclude_none=True)


def test_case_turns_reads_and_checks_a_conversation() -> None:
    from tamtree_evals import case_turns

    assert case_turns({"message": "hi"}) == []
    turns = case_turns({"turns": [{"message": "a"}, {"message": "b", "new_topic": True}]})
    assert [(t.message, t.new_topic) for t in turns] == [("a", False), ("b", True)]
    bad: dict[str, Any]
    for bad in (
        {"turns": []},
        {"turns": [{"message": ""}]},
        {"turns": [{"message": "a"}], "message": "b"},
        {"turns": [{"message": "a", "extra": 1}]},
        {"turns": [{"message": "a"}] * 11},
    ):
        with pytest.raises(ValidationError):
            case_turns(bad)


def test_an_ask_case_input_is_checked() -> None:
    from pydantic import ValidationError
    from tamtree_evals import case_input

    ok = case_input({"message": "hi", "ask": {"page": {"path": "/runs/1"}, "agents": ["billing"]}})
    assert ok.ask is not None and ok.ask.agents == ["billing"]
    assert case_input({"message": "hi"}).ask is None
    for bad in (
        {"message": "hi", "ask": {"agents": ["Not A Handle"]}},
        {"message": "hi", "ask": {"page": {"path": ""}}},
        {"message": "hi", "ask": {"pages": []}},
    ):
        with pytest.raises(ValidationError):
            case_input(bad)
