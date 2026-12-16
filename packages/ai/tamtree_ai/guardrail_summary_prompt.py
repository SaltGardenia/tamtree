"""The Trust page AI
summary prompt, adapted from the approved mockup
(`mockups/trust-redesign.html`, *View the prompt*). FORMAT diverges from the
mockup's two free paragraphs: a live-UX pass found the plain paragraph the
model wrote collapsed to a single unbroken block on the page, so FORMAT now
asks for a one-block executive summary and a `- `-prefixed bullet list,
split by a blank line the frontend's `parseSummaryBlocks` (`AiSummary.tsx`)
relies on to render them as separate elements.

`SUMMARY_SYSTEM_PROMPT` is the fixed instructions (system turn); the DATA the
mockup shows inline as part of the same block is dynamic per request, so it
travels as the user turn instead — built by `render_data_block` from real
numbers only, never from the model. `SUMMARY_PROMPT_VERSION` rides in the
stored fingerprint (`guardrails_api.py`) so a future wording change alone is
enough to mark every already-cached summary stale, without touching the
counted numbers that made it stale.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "DETECTOR_DISPLAY_NAMES",
    "SUMMARY_PROMPT_VERSION",
    "SUMMARY_SYSTEM_PROMPT",
    "detector_display_name",
    "render_data_block",
]

SUMMARY_PROMPT_VERSION = "v2"

# Mirrors `packages/frontend/src/lib/api/guardrails.ts`'s `DETECTOR_COPY` names.
# Duplicated, not imported: that module is TypeScript and this stack shares
# no code with the frontend build. Keep the values in sync by hand if either
# changes. A detector missing here (an installed plugin) falls back to its
# own slug, same as the frontend's `detectorCopy` — the prompt's own RULES
# section still forbids the eight *known* internal ids explicitly, since
# those are the ones that would otherwise leak a technical word ("pii",
# "injection_llm") a plugin slug is unlikely to accidentally spell out.
DETECTOR_DISPLAY_NAMES: dict[str, str] = {
    "pii": "Hide personal data",
    "injection": "Block prompt tricks",
    "schema": "Keep structured replies valid",
    "size_format": "Oversized inputs",
    "injection_llm": "Deep prompt-trick check",
    "moderation": "Inappropriate content",
    "groundedness": "Answers must match your documents",
    "policy_compliance": "Follows your policies",
}


def detector_display_name(detector: str) -> str:
    return DETECTOR_DISPLAY_NAMES.get(detector, detector)


SUMMARY_SYSTEM_PROMPT = """You are writing the summary at the top of the Trust page in Tamtree, for
a small business that runs customer-facing AI. The reader is the owner or the operations
lead. They are not technical, and they are reading this before their first coffee.

Answer three questions, in this order:
  1. Is my AI behaving?
  2. Does anything need me to act, and how bad is it?
  3. What is it actually set up to do?

FORMAT
  Two blocks, separated by one blank line — the frontend renders them
  differently, so the blank line matters:
    1. A 1-2 sentence executive summary: the overall health/status, in
       plain language a busy owner can read in five seconds. Lead with
       whatever needs attention; if nothing does, say so in one sentence.
    2. 3-5 bullets, one per line, each starting with "- ". Every bullet
       carries a real number.
  No greeting, no sign-off, no headings, no bold or other markdown emphasis.
  British English. Under 180 words.

RULES
  - Use the plain-language check names exactly as given in DATA. Never use the
    internal ids (pii, injection, injection_llm, schema, size_format, moderation,
    groundedness, policy_compliance) and never use the words "detector",
    "guardrail", "judge", "LLM", "model", "token" or "prompt injection". Say
    "check" and "AI reviewer".
  - Every number you state must appear in DATA. Do not add, round, average, or
    infer a trend that is not there. If a number is missing, leave it out.
  - For anything switched off or failing, say the business consequence in one
    clause ("card numbers are reaching your customers unredacted"), not the
    setting that changed.
  - Do not recommend an action the reader has no control for on this page.
  - Do not reassure. If two things are broken, do not open by saying things are
    mostly fine.

The DATA follows in the next message, one field per line. Only use what is
there."""


def _fmt_bool(value: bool) -> str:
    return "on" if value else "off"


def render_data_block(data: dict[str, Any]) -> str:
    """Deterministic plain-text rendering of the DATA the prompt names —
    pure formatting over the given dict, never a source of a number that
    was not already in it (unit-tested directly: every digit run in the
    output must trace back to the input)."""
    window = data["window"]
    lines = [
        "DATA",
        f"  window:            {window['label']} ({window['from']} → {window['to']})",
    ]
    stepped_in = data["stepped_in"]
    breakdown = ", ".join(f"{count} {label}" for label, count in stepped_in["breakdown"].items())
    lines.append(
        f"  stepped_in:        {stepped_in['total']}"
        + (f"  breakdown: {breakdown}" if breakdown else "")
    )
    lines.append(f"  sent_to_a_person:  {data['sent_to_a_person']}")
    lines.append(f"  could_not_run:     {data['could_not_run']}")
    lines.append(f"  ai_reviewer:       {data['ai_reviewer']}")

    lines.append("  written_rules:")
    for rule in data["written_rules"]:
        state = "mandatory" if rule["mandatory"] else "advisory"
        if not rule.get("enabled", True):
            state += ", SWITCHED OFF - not being applied"
        lines.append(f"    - {rule['name']} ({state})")
    if not data["written_rules"]:
        lines.append("    - (none written)")
    lines.append(f"  written_rules_fired_total: {data['written_rules_fired_total']}")

    lines.append("  automatic_checks:")
    for check in data["automatic_checks"]:
        lines.append(
            f"    - {check['name']}: {_fmt_bool(check['enabled'])}, {check['timing']}, "
            f"fired {check['fired_count']} times, {check['error_count']} errors"
        )

    lines.append("  recent_events:")
    for event in data["recent_events"][:5]:
        lines.append(f"    - {event['headline']} — {event['outcome']} — {event['when']}")
    if not data["recent_events"]:
        lines.append("    - (none this window)")

    lines.append("  recent_changes:")
    for change in data["recent_changes"]:
        lines.append(f"    - {change['who']} {change['what']} — {change['when']}")
    if not data["recent_changes"]:
        lines.append("    - (none in the last 14 days)")

    return "\n".join(lines)
