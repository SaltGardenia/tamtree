"""The built-in query transforms.

A question as a person asks it is often a poor search query: a follow-up that
only makes sense after the last answer ("and the second one?"), a phrasing that
shares no words with the passage that answers it, two questions in one. Each
transform here rewrites the question into the queries worth running, and the
retrieval pipeline searches them all and fuses the results.

| Name | What it returns |
|---|---|
| `condense` | the follow-up rewritten as a standalone question, *instead of* it |
| `multi_query` | the question, plus `n` differently worded searches for it |
| `decompose` | the question, plus up to `n` simpler sub-questions |
| `hyde` | the question, plus a short passage that would answer it |

Every one is a chat-model call through `ctx.complete`, so the platform resolves
the profile (`params["profile"]`, or the workspace default) and ledgers the spend:
transforms are off unless a knowledge base turns them on, because each costs one
call per search. A transform that cannot parse the model's answer returns the
question alone — searching what was asked is never worse than searching nothing.
A transform whose model call *fails* raises, and the pipeline searches the
question as asked and says so (`transform_unavailable:<name>`).
"""

from __future__ import annotations

import re
from typing import Any, ClassVar

from tamtree_plugin_sdk import QueryTransform
from tamtree_plugin_sdk.extension_manifest import ExtensionManifest
from tamtree_plugin_sdk.pipeline import ConversationTurn, PipelineContext, QueryVariant

__all__ = [
    "QUERY_TRANSFORMS",
    "CondenseTransform",
    "DecomposeTransform",
    "HydeTransform",
    "MultiQueryTransform",
]

#: Variants beyond a handful cost a search each and fuse into noise.
MAX_VARIANTS = 5
#: Enough turns to resolve "it" and "the second one"; more is prompt for nothing.
DEFAULT_TURNS = 6
#: A turn is trimmed to this before it goes into the condense prompt.
_TURN_CHARS = 800

_LIST_MARKER = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def _count(params: dict[str, Any], key: str, default: int) -> int:
    value = params.get(key, default)
    try:
        return max(1, min(int(value), MAX_VARIANTS))
    except (TypeError, ValueError):
        return default


def _weight(params: dict[str, Any]) -> float:
    value = params.get("weight", 1.0)
    try:
        weight = float(value)
    except (TypeError, ValueError):
        return 1.0
    return weight if weight > 0 else 1.0


def _lines(text: str, *, limit: int, exclude: str) -> list[str]:
    """The model's answer as one query per line: list markers and quotes
    stripped, blanks, repeats and the original question dropped."""
    seen = {exclude.strip().casefold()}
    out: list[str] = []
    for raw in text.splitlines():
        line = _LIST_MARKER.sub("", raw).strip().strip("\"'").strip()
        if not line or line.casefold() in seen:
            continue
        seen.add(line.casefold())
        out.append(line)
        if len(out) == limit:
            break
    return out


def _original(query: str) -> QueryVariant:
    return QueryVariant(text=query, kind="original")


def _manifest(name: str, display_name: str, description: str) -> ExtensionManifest:
    return ExtensionManifest(
        name=name,
        display_name=display_name,
        description=description,
        tier="code",
        group_label="Built-in",
        cost_hint="llm_per_query",
    )


class CondenseTransform:
    """A follow-up question, rewritten to stand on its own.

    Returns the rewrite *instead of* the question — a follow-up searched as
    asked ("what about the second one?") matches nothing useful. With no
    conversation to condense against, the question is returned unchanged and no
    model is called. `params`: `turns` (how many recent turns to read, default 6),
    `profile`.
    """

    name: ClassVar[str] = "condense"
    manifest: ClassVar[ExtensionManifest] = _manifest(
        "condense",
        "Condense follow-ups",
        "Rewrites a follow-up question into one that makes sense on its own, using"
        " the conversation so far.",
    )

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        if not history:
            return [_original(query)]
        turns = history[-max(1, int(params.get("turns", DEFAULT_TURNS) or DEFAULT_TURNS)) :]
        transcript = "\n".join(f"{turn.role}: {turn.text[:_TURN_CHARS]}" for turn in turns)
        answer = await ctx.complete(
            f"Conversation:\n{transcript}\n\nLatest question: {query}",
            profile=str(params.get("profile") or ""),
            system=(
                "Rewrite the latest question as a standalone search query, resolving"
                " anything it refers to from the conversation. Reply with the query"
                " only, on one line."
            ),
        )
        rewritten = next(iter(_lines(answer, limit=1, exclude="")), "")
        if not rewritten:
            return [_original(query)]
        return [QueryVariant(text=rewritten, kind="rewrite")]


class MultiQueryTransform:
    """The question and `n` (default 3, at most 5) differently worded searches
    for it, so a passage phrased unlike the question is still found."""

    name: ClassVar[str] = "multi_query"
    manifest: ClassVar[ExtensionManifest] = _manifest(
        "multi_query",
        "Search several phrasings",
        "Searches the question as asked plus a few rewordings of it, and merges the results.",
    )

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        n = _count(params, "n", 3)
        answer = await ctx.complete(
            f"Question: {query}",
            profile=str(params.get("profile") or ""),
            system=(
                f"Write {n} different search queries that would find passages answering"
                " the question: vary the wording and the terms, keep the meaning. One"
                " query per line, nothing else."
            ),
        )
        weight = _weight(params)
        return [_original(query)] + [
            QueryVariant(text=line, kind="rewrite", weight=weight)
            for line in _lines(answer, limit=n, exclude=query)
        ]


class DecomposeTransform:
    """The question and up to `n` (default 3) simpler sub-questions that
    together answer it — for a question that is really two."""

    name: ClassVar[str] = "decompose"
    manifest: ClassVar[ExtensionManifest] = _manifest(
        "decompose",
        "Split compound questions",
        "Breaks a question that asks several things into simpler ones and searches for each.",
    )

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        n = _count(params, "n", 3)
        answer = await ctx.complete(
            f"Question: {query}",
            profile=str(params.get("profile") or ""),
            system=(
                f"Split the question into at most {n} simpler sub-questions that"
                " together answer it. One per line, nothing else. If it is already a"
                " single simple question, reply with it unchanged."
            ),
        )
        weight = _weight(params)
        return [_original(query)] + [
            QueryVariant(text=line, kind="sub_question", weight=weight)
            for line in _lines(answer, limit=n, exclude=query)
        ]


class HydeTransform:
    """The question and a short passage that would answer it (HyDE).

    The passage is searched, not shown: a hypothetical answer sits closer to the
    real one in embedding space than the question does. It may be wrong in
    every detail and still find the right passage, which is why it is never
    returned to the reader.
    """

    name: ClassVar[str] = "hyde"
    manifest: ClassVar[ExtensionManifest] = _manifest(
        "hyde",
        "Search with a draft answer",
        "Drafts a short answer to the question and searches for passages like it."
        " Best on knowledge bases searched by meaning.",
    )

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        answer = await ctx.complete(
            f"Question: {query}",
            profile=str(params.get("profile") or ""),
            system=(
                "Write a short passage, two to four sentences, that answers the question"
                " the way a reference document would. State it plainly; do not hedge."
            ),
        )
        passage = " ".join(answer.split())
        if not passage or passage.casefold() == query.strip().casefold():
            return [_original(query)]
        return [
            _original(query),
            QueryVariant(text=passage, kind="hypothetical", weight=_weight(params)),
        ]


#: Entry-point target (`packages/ai/pyproject.toml`).
QUERY_TRANSFORMS: list[type[QueryTransform]] = [
    CondenseTransform,
    MultiQueryTransform,
    DecomposeTransform,
    HydeTransform,
]
