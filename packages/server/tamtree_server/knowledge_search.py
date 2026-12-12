"""P6.2 managed `knowledge.search` tool (§17.6 ToolRuntime path).

A native tool agents call as `knowledge.search(kb_id, query, k, mode, threshold,
filters)` — or, D2, with `kb_ids` to search several bases as one fused list.
Since P1.2 this module owns only the *tool* concerns — argument
coercion, and turning outcomes into a `ToolResult` an agent can read — while the
retrieval itself lives in `KnowledgeRetrievalService` (D-K10), shared with the
search endpoint, the RAG flow node and agent wiring.

Retrieved chunk ids travel back in the result so the step record can capture
them for the groundedness guardrail, which is a live consumer: the ids are the
ranked hits after the score floor, in rank order.

Retriever config (P6.7) is a KB default that each call may override, resolved by
the service:

- `k` — clamped to 1..50; falls back to the KB's `retriever_top_k`.
- `mode` — `hybrid | dense | keyword`; falls back to the KB's `retriever_mode`.
- `filters` — metadata equality map; **merged over** the KB's default filters
  (per-call keys win) and passed to the adapter's candidate query.
- `threshold` — a minimum score; falls back to the KB's `retriever_min_score`.
  Applied as a post-filter on the returned score (mode-dependent scale).
- `neighbor_radius` — how many chunks either side of each hit to include as
  context (0-2); falls back to the KB's `retriever_neighbor_radius`.
- `transforms` — query transforms by name (`condense`, `multi_query`,
  `decompose`, `hyde`, or a plugin's); falls back to the KB's `query_pipeline`.
  `[]` runs none.
- `max_rounds` — above 1, a deep search: rounds of retrieval, each judged for
  whether it answers the question (at most 5).
"""

import dataclasses
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.pipeline import ConversationTurn
from tamtree_plugin_sdk.retrieval import Citation
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

from tamtree_server.knowledge_retrieval import (
    KnowledgeBaseNotFoundError,
    KnowledgeRetrievalService,
    UsedConfig,
)
from tamtree_server.retrieval_pipeline import MAX_FEDERATED_KBS

__all__ = ["KnowledgeSearchRuntime"]

ENTRYPOINT = "knowledge.search"


class KnowledgeSearchRuntime:
    """`ToolRuntime` for the managed knowledge.search native tool."""

    name = ENTRYPOINT

    def __init__(
        self, *, engine: AsyncEngine, registry: PluginRegistry, models: ModelResolver
    ) -> None:
        self._retrieval = KnowledgeRetrievalService(engine=engine, registry=registry, models=models)

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        kb_ids = _as_kb_ids(input.get("kb_ids"))
        kb_id = str(input.get("kb_id") or input.get("kb") or "")
        if not kb_ids and kb_id:
            kb_ids = [kb_id]
        if not kb_ids:
            # E1: an agent's tool leaves the bases out to search all it has
            # attached — up to the federation cap, in attachment order.
            kb_ids = _as_kb_ids(tool.config.get("kb_ids"))[:MAX_FEDERATED_KBS]
        query = str(input.get("query") or "")
        if not kb_ids or not query:
            return self._fail("kb_ids (or kb_id) and query are required", start)

        for candidate in kb_ids:
            refusal = _allowlist_refusal(tool, candidate)
            if refusal is not None:
                # Before retrieval, not after filtering results: an out-of-list
                # base must not be read at all, and a refusal that arrived after
                # the search would already have cost the embedding call it was
                # meant to prevent.
                return self._fail(refusal, start)

        try:
            result = await self._retrieval.search(
                workspace_id,
                kb_ids[0],
                query,
                kb_ids=kb_ids if len(kb_ids) > 1 else None,
                k=_maybe_number(input.get("k")),
                mode=str(input.get("mode") or "") or None,
                filters=input.get("filters") if isinstance(input.get("filters"), dict) else None,
                threshold=_maybe_float(input.get("threshold")),
                neighbor_radius=_maybe_number(input.get("neighbor_radius")),
                # D3: the agent may choose its own transforms (`[]` for none);
                # absent, the knowledge base's own run.
                transforms=_as_names(input.get("transforms")),
                # D5: a deep search when the agent asks for more than one round.
                max_rounds=_maybe_number(input.get("max_rounds")),
                # E1: the recent conversation, which the harness adds for a
                # tool that asks for it (never the model), for `condense`.
                history=_as_history(input.get("history")),
                # G2: the end user the run acts for — the harness's, for a tool
                # whose spec asks for it, never a value the model supplied.
                principal=(
                    str(input.get("principal") or "") or None
                    if tool.config.get("pass_principal")
                    else None
                ),
                # 5.8: pack for the agent's own model, as the harness says.
                budget_profile=(
                    str(input.get("budget_profile") or "") or None
                    if tool.config.get("pass_budget_profile")
                    else None
                ),
            )
        except KnowledgeBaseNotFoundError as error:
            return self._fail(str(error), start)
        except Exception as error:  # surface as a tool error, not a crash
            return self._fail(str(error), start)

        chunks = [
            {
                "id": chunk.id,
                "text": chunk.text,
                "score": chunk.score,
                "document_id": chunk.document_id,
                "ord": chunk.ord,
                # P4.3: what the chunk is *about* — the section it sits under,
                # its page, its tags, whatever a field map kept. A model asked
                # to cite its source has, until now, had only an opaque id to
                # cite; this is the citation. Structured tool output, so it is
                # wrapped at prompt entry exactly as the text is (SEC-F2) —
                # nothing here bypasses the untrusted-source envelope, and the
                # ingest-side detectors have already run over these values.
                # Omitted when empty, matching how it is written (P3.1).
                **({"metadata": chunk.metadata} if chunk.metadata else {}),
                # D-K4: surrounding text the agent should read but must not
                # mistake for a match. Only emitted when it is true, so an
                # unexpanded search returns exactly the shape it always has.
                **({"is_context": True} if chunk.is_context else {}),
                # D2: which base, when the search covered more than one.
                **({"kb_id": chunk.kb_id} if len(kb_ids) > 1 else {}),
                # E2: where it came from — the page, the box, the source's own
                # id — for the answer's citations. Empty fields left out.
                **({"citation": _citation_json(chunk.citation)} if chunk.citation else {}),
            }
            for chunk in result.chunks
        ]
        output: dict[str, Any] = {
            "chunks": chunks,
            "chunk_ids": list(result.chunk_ids),  # per-step capture (groundedness)
        }
        # B3: never silent. When part of the search could not run (the embedder,
        # the re-ranker, surrounding context), the model is told, so it can say
        # the results may be incomplete instead of presenting them as the whole.
        if result.used.degradations:
            output["degraded"] = list(result.used.degradations)
            output["note"] = _degraded_note(result.used.degradations)
        # 5.6: what the trace's retrieval card shows. The harness takes this
        # out before the model reads the result and carries it on the
        # `observe` event instead, so it costs the model nothing.
        output["retrieval"] = _retrieval_digest(tool, query, kb_ids, result.used)
        return ToolResult(ok=True, output=output, error=None, duration_ms=_elapsed_ms(start))

    def _fail(self, message: str, start: float) -> ToolResult:
        return ToolResult(ok=False, output=None, error=message, duration_ms=_elapsed_ms(start))


#: 5.6: a rewritten question kept in the trace digest, at most this long, and
#: at most this many of them. A HyDE draft is a paragraph; the card needs a line.
_DIGEST_QUERY_CHARS = 200
_DIGEST_QUERIES = 5


def _retrieval_digest(
    tool: ToolSpec, query: str, kb_ids: list[str], used: UsedConfig
) -> dict[str, Any]:
    """5.6: the small, structured account of one search for the run trace:
    the question, the bases by name, how it ran and what ran short. Passage
    text is never in it; the hits are added by the harness once numbered."""
    names = {
        str(kb.get("id")): str(kb.get("name") or "")
        for kb in (tool.config.get("kbs") or [])
        if isinstance(kb, dict)
    }
    stages: list[dict[str, Any]] = []
    for stage in used.stages:
        entry: dict[str, Any] = {
            "name": stage.name,
            "duration_ms": stage.duration_ms,
            "input_count": stage.input_count,
            "output_count": stage.output_count,
            "detail": {},
        }
        queries = stage.detail.get("queries") if stage.name == "transform" else None
        if isinstance(queries, list):
            entry["detail"] = {
                "queries": [str(q)[:_DIGEST_QUERY_CHARS] for q in queries[:_DIGEST_QUERIES]]
            }
        stages.append(entry)
    return {
        "query": query[:_DIGEST_QUERY_CHARS],
        "kbs": [{"id": kb_id, "name": names.get(kb_id, "")} for kb_id in kb_ids],
        "used": {
            "mode": used.mode,
            "k": used.k,
            "alpha": used.alpha,
            "distance_metric": used.distance_metric,
            "embed_profile": used.embed_profile,
            "vector_store": used.vector_store,
            "neighbor_radius": used.neighbor_radius,
            "reranked": used.reranked,
            "degraded": ",".join(used.degradations) or used.degraded,
            "stages": stages,
        },
    }


def _degraded_note(degradations: list[str]) -> str:
    """What the model is told when a search ran short (B3), or found nothing
    because the base itself is not ready (5.3), in words it can pass on."""
    if "kb_empty" in degradations:
        return "This knowledge base has no documents yet, so there was nothing to search."
    if "kb_indexing" in degradations:
        return (
            "This knowledge base is still indexing its documents; nothing is searchable yet."
            " Say so, and suggest trying again shortly."
        )
    return "Some of the knowledge search could not run; these results may be incomplete."


def _allowlist_refusal(tool: ToolSpec, kb_id: str) -> str | None:
    """`None` when this attachment may search `kb_id` (P2.3, D-K10).

    The allowlist arrives in `ToolSpec.config["kb_ids"]`, which the agent
    resolver fills from the bases attached to the agent. **Absence means no
    restriction** — a tool attached directly from the catalog has always been
    able to search any base in its workspace, and P2.3 is not the place to
    silently take that away. So this narrows the new path and leaves the old one
    exactly as it was.

    Note what this is *not*: it is not tenant isolation. The service scopes every
    query by workspace regardless (BC3), so the worst an empty allowlist permits
    is searching another base the same workspace owns. This is the author's
    intent — these bases, not those — enforced where the model cannot argue with
    it."""
    allowed = tool.config.get("kb_ids")
    if not isinstance(allowed, list) or not allowed:
        return None
    if kb_id in {str(entry) for entry in allowed}:
        return None
    # Names, not ids: the model chose an id, so repeating ids back tells it
    # nothing, while the names are what it can match against the question.
    names = [
        str(base.get("name"))
        for base in tool.config.get("kbs", [])
        if isinstance(base, dict) and base.get("name")
    ]
    known = f" You can search: {', '.join(names)}." if names else ""
    return f"This agent doesn't have access to that knowledge base.{known}"


def _as_kb_ids(value: object) -> list[str]:
    """`kb_ids` as the model sent it: a list of ids, deduplicated in order.
    Anything else is treated as absent, so `kb_id` still works."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(entry) for entry in value if entry))


def _citation_json(citation: Citation) -> dict[str, Any]:
    data = dataclasses.asdict(citation)
    return {key: value for key, value in data.items() if value not in ("", None)}


def _as_history(value: object) -> list[ConversationTurn]:
    if not isinstance(value, list):
        return []
    return [
        ConversationTurn(role=turn["role"], text=str(turn.get("text") or ""))
        for turn in value
        if isinstance(turn, dict) and turn.get("role") in ("user", "assistant")
    ]


def _as_names(value: object) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [str(entry) for entry in value if isinstance(entry, str) and entry]


def _maybe_number(value: object) -> int | None:
    """A tool argument that should be an int. Anything unparseable becomes None
    so the service falls back to the KB default — a bad `k` from a model is not
    worth failing an otherwise valid search over."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _maybe_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
