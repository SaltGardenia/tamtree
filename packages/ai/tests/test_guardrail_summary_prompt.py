"""Acceptance: the DATA
block a real summary call sends to the model must never carry an internal
detector id, and must never state a number that was not actually given to
it. The system prompt's own RULES text also *names* those ids (to forbid
them) — that text is not what's under test here, `render_data_block`'s
output is, since that's the one surface this repo actually controls end to
end (the model's own compliance with RULES is not something a unit test can
verify)."""

import json
import re

from tamtree_ai.guardrails.summary_prompt import (
    SUMMARY_SYSTEM_PROMPT,
    detector_display_name,
    render_data_block,
)

# The eight first-party detector ids (mirrors
# `packages/frontend/src/lib/api/guardrails.ts`'s `DETECTOR_ORDER` — duplicated
# for the same reason `DETECTOR_DISPLAY_NAMES` is: no shared package between
# the TS and Python stacks).
DETECTOR_ORDER = [
    "pii",
    "injection",
    "schema",
    "size_format",
    "injection_llm",
    "moderation",
    "groundedness",
    "policy_compliance",
]

FIXTURE = {
    "window": {"label": "the last 7 days", "from": "2026-07-19", "to": "2026-07-26"},
    "stepped_in": {"total": 23, "breakdown": {"redacted": 14, "sent to a person": 6, "blocked": 3}},
    "sent_to_a_person": 6,
    "could_not_run": 4,
    "ai_reviewer": "guard-judge",
    "written_rules": [
        {"name": "Refund promises", "mandatory": True},
        {"name": "Tone of voice", "mandatory": False},
    ],
    "written_rules_fired_total": 1,
    "automatic_checks": [
        {
            "name": detector_display_name(detector),
            "enabled": detector != "moderation",
            "timing": "async"
            if detector in ("injection_llm", "groundedness", "policy_compliance")
            else "inline",
            "fired_count": 2,
            "error_count": 1 if detector == "groundedness" else 0,
        }
        for detector in DETECTOR_ORDER
    ],
    "recent_events": [
        {
            "headline": detector_display_name("pii"),
            "outcome": "redacted",
            "when": "2026-07-25T10:00:00+00:00",
        },
        {
            "headline": f"{detector_display_name('groundedness')} couldn't run",
            "outcome": "errored",
            "when": "2026-07-24T09:30:00+00:00",
        },
    ],
    "recent_changes": [
        {
            "who": "Priya",
            "what": "downgraded “Tone of voice” to advisory",
            "when": "2026-07-24T08:00:00+00:00",
        }
    ],
}


def _digit_runs(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def test_render_data_block_uses_no_internal_detector_id() -> None:
    rendered = render_data_block(FIXTURE)
    for detector in DETECTOR_ORDER:
        assert not re.search(rf"\b{re.escape(detector)}\b", rendered), (
            f"raw detector id {detector!r} leaked into the DATA block"
        )
    # The display names themselves must actually be present — a passing
    # "no ids" check that also emitted nothing would be a false confidence.
    for detector in DETECTOR_ORDER:
        assert detector_display_name(detector) in rendered


def test_render_data_block_states_no_number_absent_from_the_input() -> None:
    """Every digit run rendered must trace back to something in the fixture —
    catches a hardcoded example number left over from copying the mockup's
    own canned copy (the exact bug class already found and fixed once)."""
    rendered = render_data_block(FIXTURE)
    allowed = _digit_runs(json.dumps(FIXTURE, default=str))
    seen = _digit_runs(rendered)
    assert seen <= allowed, f"numbers not present in the input leaked into DATA: {seen - allowed}"


def test_render_data_block_handles_empty_window_without_fabricating() -> None:
    empty = {
        "window": {"label": "the last 7 days", "from": "2026-07-19", "to": "2026-07-26"},
        "stepped_in": {"total": 0, "breakdown": {}},
        "sent_to_a_person": 0,
        "could_not_run": 0,
        "ai_reviewer": "not set up",
        "written_rules": [],
        "written_rules_fired_total": 0,
        "automatic_checks": [],
        "recent_events": [],
        "recent_changes": [],
    }
    rendered = render_data_block(empty)
    assert "(none written)" in rendered
    assert "(none this window)" in rendered
    assert "(none in the last 14 days)" in rendered


def test_system_prompt_never_reassures_and_bans_jargon_words() -> None:
    """Regression guard on the prompt's own wording (a plain content check,
    not a model-behaviour test — no unit test can verify the model actually
    complies): the RULES section must still forbid reassurance-first framing
    and must still name every jargon word bans."""
    lowered = SUMMARY_SYSTEM_PROMPT.lower()
    assert "do not reassure" in lowered
    for banned in ("detector", "guardrail", "judge", "llm", "model", "token", "prompt injection"):
        assert banned in lowered, f"RULES no longer forbids the word {banned!r}"
