"""Packing retrieved chunks into a model's context.

Retrieval answers "which chunks"; packing answers "which of them fit, in what
order, said once". It runs when the caller says what the context is for — a
token budget, or the model profile it will be sent to — and otherwise leaves
the result exactly as retrieved.

- **Budget.** A profile's context window minus room for everything else the
  call carries (instructions, the conversation, the answer): a quarter of the
  window, and never less than `MIN_RESERVE_TOKENS`. The packed chunks never
  exceed it. A hit that does not fit is skipped and a smaller one after it may
  still go in; a hit's context chunks go in only after the hit itself.
- **Said once.** A chunk whose text is the same as one already packed (after
  whitespace and case) is dropped, and so is a near-duplicate: five-word
  shingles overlapping by `NEAR_DUPLICATE` or more. Two knowledge bases holding
  the same policy, or a document ingested twice, otherwise spend the budget
  twice on one passage.
- **Order.** `rank` keeps retrieval's order. `edges` puts the strongest hits at
  the start and the end and the weakest in the middle, because models read the
  middle of a long context least well ("lost in the middle"): ranks 1, 3, 5, …
  then …, 6, 4, 2.

Groups, not chunks, are the unit: a hit and the context chunks its store pulled
in around it move, fit and are deduplicated together, so a neighbour never ends
up beside a hit it does not belong to.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from tamtree_plugin_sdk.retrieval import RetrievedChunk

__all__ = [
    "DEFAULT_CONTEXT_WINDOW",
    "MIN_RESERVE_TOKENS",
    "NEAR_DUPLICATE",
    "PackOrder",
    "PackResult",
    "budget_for_window",
    "pack",
]

PackOrder = Literal["rank", "edges"]

#: Assumed when neither the profile nor LiteLLM's catalogue states a window:
#: small enough to be safe on any current chat model.
DEFAULT_CONTEXT_WINDOW = 8192
MIN_RESERVE_TOKENS = 2048
#: Shingle overlap at which two chunks are the same passage.
NEAR_DUPLICATE = 0.85
_SHINGLE = 5
_WORD = re.compile(r"\w+")


def budget_for_window(window: int | None) -> int:
    """The tokens retrieved knowledge may take in a context of `window`."""
    size = window if window and window > 0 else DEFAULT_CONTEXT_WINDOW
    return max(0, size - max(MIN_RESERVE_TOKENS, size // 4))


@dataclass
class _Group:
    hit: RetrievedChunk
    context: list[RetrievedChunk] = field(default_factory=list)


@dataclass(frozen=True)
class PackResult:
    chunks: list[RetrievedChunk]
    tokens: int
    duplicates: int
    dropped: int


def pack(
    chunks: Sequence[RetrievedChunk],
    *,
    budget: int | None,
    count: Callable[[str], int],
    order: PackOrder = "rank",
) -> PackResult:
    """`chunks` (hits, each followed by its context) deduplicated, fitted to
    `budget` tokens (`None`: no limit) and ordered."""
    groups = _groups(chunks)
    seen_keys: set[str] = set()
    seen_shingles: list[frozenset[tuple[str, ...]]] = []
    duplicates = 0

    def is_duplicate(text: str) -> bool:
        key = _content_key(text)
        if key in seen_keys:
            return True
        shingles = _shingles(text)
        if shingles and any(_jaccard(shingles, other) >= NEAR_DUPLICATE for other in seen_shingles):
            return True
        seen_keys.add(key)
        if shingles:
            seen_shingles.append(shingles)
        return False

    kept: list[_Group] = []
    used = 0
    dropped = 0
    for group in groups:
        if is_duplicate(group.hit.text):
            duplicates += 1 + len(group.context)
            continue
        cost = count(group.hit.text)
        if budget is not None and used + cost > budget:
            dropped += 1 + len(group.context)
            continue
        used += cost
        packed = _Group(group.hit)
        for chunk in group.context:
            if is_duplicate(chunk.text):
                duplicates += 1
                continue
            cost = count(chunk.text)
            if budget is not None and used + cost > budget:
                dropped += 1
                continue
            used += cost
            packed.context.append(chunk)
        kept.append(packed)

    if order == "edges":
        kept = _edges(kept)
    out = [chunk for group in kept for chunk in (group.hit, *group.context)]
    return PackResult(chunks=out, tokens=used, duplicates=duplicates, dropped=dropped)


def _groups(chunks: Sequence[RetrievedChunk]) -> list[_Group]:
    groups: list[_Group] = []
    for chunk in chunks:
        if chunk.is_context and groups:
            groups[-1].context.append(chunk)
        else:
            groups.append(_Group(chunk))
    return groups


def _edges(groups: list[Any]) -> list[Any]:
    """Ranks 1, 3, 5, … then …, 6, 4, 2: the best at both ends."""
    return groups[0::2] + groups[1::2][::-1]


def _content_key(text: str) -> str:
    normalized = " ".join(text.split()).casefold()
    return hashlib.sha256(normalized.encode()).hexdigest()


def _shingles(text: str) -> frozenset[tuple[str, ...]]:
    words = _WORD.findall(text.casefold())
    if len(words) < _SHINGLE:
        return frozenset()
    return frozenset(tuple(words[i : i + _SHINGLE]) for i in range(len(words) - _SHINGLE + 1))


def _jaccard(a: frozenset[tuple[str, ...]], b: frozenset[tuple[str, ...]]) -> float:
    return len(a & b) / len(a | b)
