"""The sufficiency judge behind `deep_search`.

Deep search is retrieval in rounds: search, ask a model whether what was found
answers the question, and if not, search again for what it says is missing.
This is the asking. The loop itself — rounds, budget, merging — is the server's
retrieval pipeline; the judge only reads passages and answers.

The verdict is strict JSON, and anything else is read as "enough": a judge that
cannot be understood must stop the loop, never spin it, because every further
round is a search and a model call somebody pays for.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from tamtree_plugin_sdk.pipeline import PipelineContext

__all__ = ["MAX_FOLLOW_UPS", "Verdict", "judge_sufficiency"]

#: Follow-up queries a round may add; more is a fan-out, not a follow-up.
MAX_FOLLOW_UPS = 3
#: How much of each passage the judge reads, and how many passages: enough to
#: tell what is covered, bounded so a large round cannot overflow its prompt.
_PASSAGE_CHARS = 500
_MAX_PASSAGES = 20

_SYSTEM = (
    "You decide whether retrieved passages are enough to answer a question."
    ' Reply with JSON only: {"sufficient": true} when they are, or'
    ' {"sufficient": false, "missing": "<what is missing>",'
    ' "follow_up": ["<search query>", ...]} with at most {n} short search'
    " queries for what is missing. Never answer the question itself."
)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


@dataclass(frozen=True)
class Verdict:
    sufficient: bool
    follow_up: list[str] = field(default_factory=list)
    missing: str = ""


def _parse(reply: str, *, limit: int) -> Verdict:
    """The judge's JSON, tolerating a fenced block; anything else is "enough"."""
    try:
        data: Any = json.loads(_FENCE.sub("", reply.strip()))
    except (ValueError, TypeError):
        return Verdict(sufficient=True)
    if not isinstance(data, dict) or data.get("sufficient") is not False:
        return Verdict(sufficient=True)
    raw = data.get("follow_up")
    queries = [str(q).strip() for q in raw if str(q).strip()] if isinstance(raw, list) else []
    if not queries:
        return Verdict(sufficient=True)
    return Verdict(
        sufficient=False,
        follow_up=list(dict.fromkeys(queries))[:limit],
        missing=str(data.get("missing") or ""),
    )


async def judge_sufficiency(
    question: str,
    passages: list[str],
    *,
    ctx: PipelineContext,
    profile: str = "",
    max_follow_ups: int = MAX_FOLLOW_UPS,
) -> Verdict:
    """Whether `passages` answer `question`, and if not, what to search next."""
    limit = max(1, min(max_follow_ups, MAX_FOLLOW_UPS))
    listed = "\n\n".join(
        f"{i + 1}. {' '.join(p.split())[:_PASSAGE_CHARS]}"
        for i, p in enumerate(passages[:_MAX_PASSAGES])
    )
    reply = await ctx.complete(
        f"Question: {question}\n\nPassages:\n{listed or '(none found)'}",
        profile=profile,
        system=_SYSTEM.replace("{n}", str(limit)),
    )
    return _parse(reply, limit=limit)
