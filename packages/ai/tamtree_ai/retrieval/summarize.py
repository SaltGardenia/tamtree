"""The summarize half of ingest preparation — one chat call.

Here rather than in `packages/nodes` for the same reason `embed_texts` is: this
is a model call through the LiteLLM router, and `packages/ai` is where model
calls live. `tamtree_nodes.prep` owns the config and the redaction, which need
no provider at all.

**Not conservative on failure, unlike the re-rankers.** A re-ranker that fails
leaves a correct result in a worse order, so swallowing the error is right there.
A summarizer that fails and returns the original text would silently index a
40-page document a user asked to be condensed, and they would find out through
their embedding bill. It raises, the document goes to `error` with the reason,
and re-ingesting after fixing the profile is one click.
"""

import logging
from dataclasses import dataclass
from typing import Any

from tamtree_ai.providers.models import FAKE_PROVIDER, ModelProfile, build_router, translating

__all__ = ["Summary", "summarize_document"]

logger = logging.getLogger(__name__)

#: How much of a document one summarize call sees. A chat model's context is
#: finite and a knowledge base's documents are not, so the alternative to a cap
#: is a provider error on the largest and most-worth-summarizing documents.
#: Truncation is reported to the caller rather than hidden — the abstract of a
#: partially-read document is still useful, and quietly describing it as
#: complete is not.
MAX_SUMMARIZE_CHARS = 60_000


@dataclass(frozen=True)
class Summary:
    text: str
    #: Tokens, for the usage ledger. Absent from a provider that does not report
    #: them, which is why this is 0 rather than None — the ledger sums it.
    prompt_tokens: int = 0
    completion_tokens: int = 0
    truncated: bool = False


async def summarize_document(
    profile: dict[str, Any] | ModelProfile, text: str, *, prompt: str
) -> Summary:
    """Condense `text` with the chat model `profile` names.

    The prompt is the user's, whole, as the system message — a document is theirs
    and what "condense" should preserve is a domain judgement, not one to bury in
    a constant. Ours is only the default (`prep.DEFAULT_SUMMARIZE_PROMPT`).
    """
    resolved = (
        profile if isinstance(profile, ModelProfile) else ModelProfile.model_validate(profile)
    )
    body = text[:MAX_SUMMARIZE_CHARS]
    truncated = len(text) > MAX_SUMMARIZE_CHARS
    if truncated:
        logger.warning(
            "summarize: document truncated to %d characters for the model call",
            MAX_SUMMARIZE_CHARS,
        )
    if resolved.provider == FAKE_PROVIDER:
        # Offline determinism, and observably a summary rather than a
        # passthrough: a test asserting "the summary was indexed" must be able
        # to tell this ran without a network.
        first = body.strip().splitlines()[0] if body.strip() else ""
        return Summary(text=f"Summary: {first}"[:2000], truncated=truncated)

    router = build_router([resolved])
    with translating(resolved.name, resolved.provider):
        response = await router.acompletion(
            model=resolved.name,
            messages=[{"role": "system", "content": prompt}, {"role": "user", "content": body}],
        )
    summary = str(response.choices[0].message.content or "").strip()
    if not summary:
        # An empty summary would replace the document with nothing and index a
        # KB entry that answers no question — worse than the failure it hides.
        raise RuntimeError("the summarize model returned nothing")
    usage = getattr(response, "usage", None)
    return Summary(
        text=summary,
        prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        truncated=truncated,
    )
