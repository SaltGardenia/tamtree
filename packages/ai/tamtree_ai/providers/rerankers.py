"""Re-rankers — the optional second pass over retrieved chunks.

Retrieval fuses two cheap signals (lexical rank and vector distance) and neither
reads the *question*. A re-ranker does: given the query and a handful of
candidates, it scores each on how well it actually answers, which is why
over-fetching twenty and re-ranking down to five beats fetching five.

Two implementations, both here in `packages/ai`, and that is consistent with
 rather than an exception to it: **a gateway is not a vendor.** LiteLLM spans
every rerank provider the same way it spans every chat provider, so naming it
here is the same posture `embed_texts` and the chat path already take. What
would need the code tier is a local cross-encoder — an in-process ONNX model
with no endpoint — and that is deferred and belongs under `plugins/` when
it lands.

- **`litellm`** — a real rerank endpoint through `litellm.arerank`, with a
  `modality='rerank'` profile. Which model a workspace uses is *their*
  configuration; no model name appears here.
- **`llm`** — one chat call scoring the candidates as strict JSON. The fallback
  for a workspace with no rerank profile, which is most of them: a chat model
  they already pay for is a worse re-ranker than a purpose-built one and a much
  better one than nothing.

Both are conservative on failure. A re-ranker that raises turns a working search
into a failed one, and the thing it was asked to improve was already correct —
so a provider error, a malformed score, or a hallucinated candidate id all end
with the original order, capped at `top_n`.
"""

import json
import logging
import re
from typing import Any, ClassVar

from tamtree_plugin_sdk import Reranker
from tamtree_plugin_sdk.extension_manifest import ExtensionManifest
from tamtree_plugin_sdk.vectorstore import ScoredChunk

from tamtree_ai.providers.aws_role_credentials import apply_aws_role_keys
from tamtree_ai.providers.model_types import (
    FAKE_PROVIDER,
    MissingCredentialError,
    ModelProfile,
    bedrock_call_params,
    build_router,
    missing_credential,
)

__all__ = ["RERANKERS", "LiteLlmReranker", "LlmReranker"]

logger = logging.getLogger(__name__)

#: How much of a candidate the scorer sees. Enough to judge relevance, bounded
#: so twenty candidates cannot overflow the prompt of the model doing the
#: judging — which would turn a ranking improvement into a failed call.
_SNIPPET_CHARS = 600

_SCORE_PROMPT = (
    "Score how well each numbered passage answers the question, from 0 (irrelevant)"
    " to 10 (fully answers it). Reply with JSON only, as an object mapping the"
    ' passage number to its score, e.g. {"1": 8, "2": 3}. Score every passage.'
)


def _snippet(chunk: ScoredChunk) -> str:
    return chunk.chunk.text[:_SNIPPET_CHARS].replace("\n", " ").strip()


def _capped(candidates: list[ScoredChunk], top_n: int) -> list[ScoredChunk]:
    """The original order, capped. The contract's floor: never more than
    `top_n`, never a candidate the caller did not supply."""
    return candidates[: max(0, top_n)]


class LiteLlmReranker:
    """A real rerank endpoint, reached through the gateway.

    Falls back to the original order when the workspace configured no rerank
    profile: this is registered as an option, and an option that raises because
    it was not configured is a worse experience than one that does nothing.
    """

    name: ClassVar[str] = "litellm"
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="litellm",
        display_name="Re-ranking model",
        description=(
            "Reorders results with a dedicated re-ranking model. Needs a model"
            " profile set up for re-ranking."
        ),
        tier="code",
        group_label="Built-in",
    )

    async def rerank(
        self,
        workspace_id: str,
        query: str,
        candidates: list[ScoredChunk],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> list[ScoredChunk]:
        if not candidates or top_n <= 0:
            return []
        if profile is None:
            return _capped(candidates, top_n)
        try:
            import litellm

            # `models` too: its import installs the hooks and drops the
            # host's provider environment, and this call bypasses the Router.
            import tamtree_ai.providers.models  # noqa: F401

            resolved = ModelProfile.model_validate(profile)
            # The one LiteLLM call that skips the Router, so it repeats the
            # Router's no-host-credential rule (`missing_credential`) itself.
            if (reason := missing_credential(resolved)) is not None:
                raise MissingCredentialError(reason)
            call: dict[str, Any] = {
                "model": f"{resolved.provider}/{resolved.model}",
                "query": query,
                "documents": [_snippet(candidate) for candidate in candidates],
                "top_n": top_n,
                **({"api_key": resolved.api_key} if resolved.api_key else {}),
                **resolved.credential_params,
                **(bedrock_call_params(resolved) if resolved.provider == "bedrock" else {}),
            }
            # No Router, so no deployment hook: swap a role reference for keys
            # here, or a role-backed reranker is signed with nothing.
            await apply_aws_role_keys(call)
            response = await litellm.arerank(**call)
            results = _rerank_results(response)
        except Exception:
            logger.warning("rerank through the model gateway failed; keeping the original order")
            return _capped(candidates, top_n)
        if not results:
            return _capped(candidates, top_n)

        ordered: list[ScoredChunk] = []
        for entry in results:
            index = entry.get("index")
            # An index outside the candidate list is a malformed response, not a
            # new candidate — a reranker may never invent one (the Protocol's
            # words), so it is dropped rather than reinterpreted.
            if not isinstance(index, int) or not 0 <= index < len(candidates):
                continue
            ordered.append(
                ScoredChunk(
                    chunk=candidates[index].chunk,
                    score=float(entry.get("relevance_score", 0.0) or 0.0),
                )
            )
        return _capped(ordered, top_n) if ordered else _capped(candidates, top_n)


def _rerank_results(response: Any) -> list[dict[str, Any]]:
    """`arerank` answers with an object or a dict depending on the provider."""
    results = getattr(response, "results", None)
    if results is None and isinstance(response, dict):
        results = response.get("results")
    if not isinstance(results, list):
        return []
    return [entry if isinstance(entry, dict) else dict(entry) for entry in results]


class LlmReranker:
    """One chat call scoring the candidates 0-10 as strict JSON.

    The fallback tier, and the one most workspaces will use: they already have a
    chat model configured, and a chat model reading the question beats a fusion
    of two signals that never saw it. It costs one extra call per search, which
    is why re-ranking is off by default.
    """

    name: ClassVar[str] = "llm"
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="llm",
        display_name="Re-rank with a chat model",
        description=(
            "Asks a chat model to score each result against the question. Works"
            " with any model you already have."
        ),
        tier="code",
        group_label="Built-in",
    )

    async def rerank(
        self,
        workspace_id: str,
        query: str,
        candidates: list[ScoredChunk],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> list[ScoredChunk]:
        if not candidates or top_n <= 0:
            return []
        if profile is None:
            return _capped(candidates, top_n)
        resolved = ModelProfile.model_validate(profile)
        if resolved.provider == FAKE_PROVIDER:
            # Offline determinism: score by position so the ordering is
            # stable and *observably* a rerank — reversed, so a test can tell
            # this ran from the result alone.
            scored = [
                ScoredChunk(chunk=candidate.chunk, score=float(index))
                for index, candidate in enumerate(candidates)
            ]
            return _capped(sorted(scored, key=lambda c: -c.score), top_n)

        passages = "\n\n".join(
            f"{index + 1}. {_snippet(candidate)}" for index, candidate in enumerate(candidates)
        )
        try:
            router = build_router([resolved])
            response = await router.acompletion(
                model=resolved.name,
                messages=[
                    {"role": "system", "content": _SCORE_PROMPT},
                    {"role": "user", "content": f"Question: {query}\n\nPassages:\n{passages}"},
                ],
            )
            scores = _parse_scores(str(response.choices[0].message.content or ""))
        except Exception:
            logger.warning("rerank through a chat model failed; keeping the original order")
            return _capped(candidates, top_n)
        if not scores:
            return _capped(candidates, top_n)

        # Unscored candidates keep a place, below every scored one: a model that
        # skipped a passage has said nothing about it, and dropping it would let
        # a lazy answer silently shrink the result set.
        ranked = [
            ScoredChunk(chunk=candidate.chunk, score=scores.get(index + 1, -1.0))
            for index, candidate in enumerate(candidates)
        ]
        ranked.sort(key=lambda c: -c.score)
        return _capped(ranked, top_n)


def _parse_scores(content: str) -> dict[int, float]:
    """`{"1": 8, "2": 3}` → `{1: 8.0, 2: 3.0}`, tolerating a fenced block.

    Anything unparseable returns empty, which the caller reads as "keep the
    original order" — a scoring pass that produced nothing usable must not
    reorder anything, least of all randomly.
    """
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    scores: dict[int, float] = {}
    for key, value in parsed.items():
        try:
            scores[int(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return scores


RERANKERS: list[type[Reranker]] = [LiteLlmReranker, LlmReranker]
