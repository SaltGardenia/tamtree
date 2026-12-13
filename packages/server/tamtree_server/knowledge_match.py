"""Whether a search found something that answers the question.

Journey review (2026-12-13), decision #1. The Test tab ranked every result
against the first one ("100% of top"), so the first result always looked
perfect, even for a question nothing in the knowledge base answers. Hybrid
scores can't say otherwise on their own: reciprocal-rank fusion scores ranks,
not closeness, so 0.033 is "ranked first", whatever was ranked.

The verdict uses two signals that do not depend on how a store scores:

- **Closeness in meaning.** The cosine similarity of the closest passage,
  measured by a meaning-only search, against a floor measured for the
  embedding model (`MEANING_FLOORS`). A model with no measured floor gives no
  reading here, rather than a guessed one.
- **Shared words.** The share of the question's content words (stop words
  dropped) that the top passage contains, matching from the start of a word,
  as the playground's highlighting does.

On the staff handbook used in the review, answered questions scored 0.62 to 0.71
in meaning and the unanswered ones 0.46 to 0.50, with no shared words (see
`changes/2026-11-29-knowledge-indexing-and-testing/06-journey-proposals.md`
in the planning repo).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

MatchStrength = Literal["strong", "weak", "unknown"]

#: Why the verdict is what it is. The UI words each one.
MatchReason = Literal[
    "close_in_meaning",  # strong: a passage is close in meaning
    "shares_words",  # strong: the top passage uses most of the question's words
    "not_close",  # weak: nothing close in meaning, few shared words
    "no_shared_words",  # weak: meaning not measurable, no shared words at all
    "unclear",  # unknown: neither signal is decisive
    "no_results",  # unknown: nothing came back
]

#: Cosine similarity a passage has to reach to count as close in meaning, per
#: embedding model (the model name without its provider or tag). Measured, not
#: guessed: a model is added here once answered and unanswered questions have
#: been compared on it. A model that is not here gives no meaning reading.
MEANING_FLOORS: dict[str, float] = {
    "nomic-embed-text": 0.55,
}

#: Share of the question's content words the top passage must contain to count
#: as matching on words alone.
SHARED_WORDS_STRONG = 0.5

_STOP_WORDS = frozenset(
    [
        "a",
        "about",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "get",
        "got",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "many",
        "me",
        "much",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "should",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass(frozen=True)
class MatchVerdict:
    strength: MatchStrength
    reason: MatchReason
    #: The closest passage's cosine similarity, when it was measured.
    meaning: float | None
    #: The floor `meaning` was held against, when the model has one.
    floor: float | None
    #: Share of the question's content words in the top passage, 0 to 1, or
    #: `None` for a question with no content words.
    shared_words: float | None


def meaning_floor(embed_model: str) -> float | None:
    """The measured floor for `provider/model:tag`, or `None`."""
    name = embed_model.rsplit("/", 1)[-1].split(":", 1)[0].strip().lower()
    return MEANING_FLOORS.get(name)


def content_words(question: str) -> list[str]:
    """The question's words worth matching: lower-cased, no stop words, no
    single letters, each once."""
    seen: dict[str, None] = {}
    for word in _WORD.findall(question.lower()):
        if len(word) > 1 and word not in _STOP_WORDS:
            seen.setdefault(word, None)
    return list(seen)


def shared_words(question: str, passage: str) -> float | None:
    """Share of the question's content words that start a word in `passage`.

    From the start of a word, so "holiday" counts in "holidays" but "car"
    does not count inside "scary"."""
    words = content_words(question)
    if not words:
        return None
    present = {word.lower() for word in _WORD.findall(passage)}
    found = sum(1 for word in words if any(token.startswith(word) for token in present))
    return found / len(words)


def judge(
    *,
    question: str,
    top_passage: str | None,
    meaning: float | None,
    floor: float | None,
) -> MatchVerdict:
    """The verdict for one search: its question, the text of its top result,
    and the closest passage's cosine similarity when one was measured."""
    if top_passage is None:
        return MatchVerdict("unknown", "no_results", meaning, floor, None)
    words = shared_words(question, top_passage)
    measured = meaning is not None and floor is not None
    if measured and meaning is not None and floor is not None and meaning >= floor:
        return MatchVerdict("strong", "close_in_meaning", meaning, floor, words)
    if words is not None and words >= SHARED_WORDS_STRONG:
        return MatchVerdict("strong", "shares_words", meaning, floor, words)
    if measured:
        # Not close in meaning, and few of the question's words.
        return MatchVerdict("weak", "not_close", meaning, floor, words)
    if words == 0:
        return MatchVerdict("weak", "no_shared_words", meaning, floor, words)
    return MatchVerdict("unknown", "unclear", meaning, floor, words)
