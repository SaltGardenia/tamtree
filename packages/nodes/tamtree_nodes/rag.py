"""P2.1 (D-K10) / P9.1 (D-K11) — knowledge as pipeline steps, both directions.

Until these nodes existed, a knowledge base was reachable only by an *agent*
calling the `knowledge.search` tool, and fillable only by the built-in ingest.
That made RAG an agent feature rather than a platform one: a plain pipeline that
wanted to look something up had no way to, and neither did a workflow that wanted
retrieval without a model in the loop at all (route by what the KB says, enrich
an item, check whether a document exists) — nor one that wanted to put the result
of its own scraping and transforming *into* a knowledge base.

Lives in `rag.py` rather than `knowledge.py` because that module is the ingest
side's — `parse_document`, `chunk_text` and the upload/url sources, which are the
machinery of fetching documents. What is here is the *canvas-facing* surface of a
knowledge base: three steps an author drags out of a palette. P2.1 drew the line
as read-versus-write and P9.1 moves it, because the sharper distinction turned
out to be who calls the code, not which direction the bytes flow.

The nodes reach the knowledge stack only through `ctx.knowledge()` and
`ctx.indexing()` (§17.5), so they hold no database handle and cannot widen their
own access: the services scope every call by workspace, which is why a stale or
foreign `kb_id` surfaces as a clean node error rather than another tenant's
chunks (BC3).

**These three are the complete vector surface of the canvas** (D-K17):
`knowledge_search` reads, `knowledge_upsert` writes, `knowledge_chunk` shapes
what gets written. Every one of them binds to a `kb_id`, and the knowledge base
supplies both the embedding model and the store — so a workflow cannot pair one
with the other itself, even deliberately, and what a pipeline indexes can never
disagree with what a search reads about the vector space. A raw tier (an embed
node, `vectorstore_upsert`/`vectorstore_query`) was specced and cut before it was
built; do not re-add it.
"""

import dataclasses
from typing import Any, ClassVar

from tamtree_plugin_sdk import (
    ExecutionContext,
    IndexItem,
    Item,
    NodeConfigurationError,
    NodeManifest,
)

__all__ = ["KnowledgeChunkNode", "KnowledgeSearchNode", "KnowledgeUpsertNode"]

MIN_K = 1
MAX_K = 50

# `0` rather than `null` for "use the KB's setting", because the number control
# renders an empty field as 0 anyway — accepting it as the sentinel means a
# cleared box does the obvious thing instead of failing validation.
KB_DEFAULT_TOP_K = 0
MODE_KB_DEFAULT = "kb_default"
# Same sentinel convention as `mode`, and an `options` field rather than a
# number because the useful values are three and each deserves a name — a
# number box would make "2" look like a tuning dial with a range to explore.
NEIGHBOR_KB_DEFAULT = "kb_default"


def _manifest() -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": "tamtree.knowledge_search",
            "display_name": "Knowledge search",
            "description": (
                "Look up your knowledge base and pass the best matches to the next step."
            ),
            # P9.3: the palette's **Knowledge** section, which `CATEGORY_ORDER`
            # already ranked but nothing in this module was in. "Core" is not a
            # listed category at all, so all three of these sorted after every
            # named one — below Connectors, below Files & media — which is not
            # where somebody looking for RAG looks.
            "category": "Knowledge",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [
                {
                    "name": "kb_id",
                    "label": "Knowledge base",
                    "type": "options",
                    "required": True,
                    # First-party lookup against Tamtree's own API, so this is the
                    # frontend registry (G9's `LOAD_OPTIONS_METHODS`), not H5's
                    # declarative `load_options` — that one is for a vendor's API.
                    "load_options_method": "listKnowledgeBases",
                    "description": "Which knowledge base to search.",
                },
                {
                    "name": "kb_ids",
                    "label": "Also search",
                    "type": "multi_options",
                    "default": [],
                    "load_options_method": "listKnowledgeBases",
                    "description": (
                        "More knowledge bases to search with this one. Their matches are"
                        " merged into one ranked list, each marked with where it came from."
                    ),
                },
                {
                    "name": "query",
                    "label": "Question",
                    "type": "string",
                    "required": True,
                    "default": "{{ $json['query'] }}",
                    "description": "What to look up. Usually an expression over the input item.",
                },
                {
                    "name": "mode",
                    "label": "Search mode",
                    "type": "options",
                    "default": MODE_KB_DEFAULT,
                    "options": [
                        {"value": MODE_KB_DEFAULT, "label": "Use the knowledge base's setting"},
                        {"value": "hybrid", "label": "Hybrid (meaning + keywords)"},
                        {"value": "dense", "label": "Meaning (semantic)"},
                        {"value": "keyword", "label": "Keywords only"},
                    ],
                },
                {
                    "name": "top_k",
                    "label": "Results",
                    "type": "number",
                    "default": KB_DEFAULT_TOP_K,
                    "description": (
                        "How many matches to return. 0 uses the knowledge base's setting."
                    ),
                },
                {
                    "name": "alpha",
                    "label": "Keywords ↔ Meaning",
                    "type": "number",
                    "default": None,
                    # Only hybrid fuses two ranked lists, so the balance has
                    # nowhere to apply in the other modes and is hidden there.
                    "display_options": {"show": {"mode": ["hybrid"]}},
                    "description": (
                        "0 leans on keywords, 1 on meaning. Leave empty to use the"
                        " knowledge base's own balance."
                    ),
                },
                {
                    "name": "min_score",
                    "label": "Relevance floor",
                    "type": "number",
                    "default": None,
                    "description": (
                        "Drop matches scoring below this. Leave empty to use the"
                        " knowledge base's own floor."
                    ),
                },
                {
                    "name": "neighbor_radius",
                    "label": "Include surrounding text",
                    "type": "options",
                    "default": NEIGHBOR_KB_DEFAULT,
                    "options": [
                        {"value": NEIGHBOR_KB_DEFAULT, "label": "Use the knowledge base's setting"},
                        {"value": "0", "label": "Off"},
                        {"value": "1", "label": "One piece either side"},
                        {"value": "2", "label": "Two pieces either side"},
                    ],
                    "description": (
                        "Adds the pieces next to each match, so an answer split across a"
                        " boundary still reads whole."
                    ),
                },
                {
                    "name": "rerank",
                    "label": "Re-rank results",
                    "type": "options",
                    "default": NEIGHBOR_KB_DEFAULT,
                    "options": [
                        {"value": NEIGHBOR_KB_DEFAULT, "label": "Use the knowledge base's setting"},
                        {"value": "on", "label": "On"},
                        {"value": "off", "label": "Off"},
                    ],
                    "description": (
                        "Reads each result against the question and reorders them."
                        " More accurate, and one extra model call per search."
                    ),
                },
                {
                    "name": "max_rounds",
                    "label": "Search rounds",
                    "type": "number",
                    "default": 1,
                    "description": (
                        "1 searches once. 2 to 5 is a deep search: after each round a model"
                        " judges whether the matches answer the question and, if not, searches"
                        " again for what is missing. Each extra round is another search and"
                        " model call."
                    ),
                },
                {
                    "name": "filters",
                    "label": "Metadata filters",
                    "type": "json",
                    "default": None,
                    "description": (
                        "Only match chunks with this metadata. Merged over the"
                        " knowledge base's own filters."
                    ),
                },
                {
                    "name": "output",
                    "label": "Output shape",
                    "type": "options",
                    "default": "items",
                    "options": [
                        {"value": "items", "label": "One item per match"},
                        {"value": "single", "label": "One item with all matches"},
                    ],
                    "description": (
                        "Per-match items fan out to the next step; a single item keeps"
                        " the matches together for one prompt."
                    ),
                },
            ],
        }
    )


class KnowledgeSearchNode:
    """Searches a knowledge base once per input item.

    Per *item*, not once per node: the query is normally an expression over the
    item (`{{ $json['query'] }}`), so a batch of ten questions is ten searches.
    That matches how every other item-wise node behaves, and a node that
    searched only for the first item would silently drop the rest.
    """

    name: ClassVar[str] = "tamtree.knowledge_search"
    manifest: ClassVar[NodeManifest] = _manifest()

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        retriever = ctx.knowledge()
        items = ctx.input_items()
        # An editor test-run of a lone node has no upstream item. One empty item
        # keeps the node runnable there — the same accommodation the trigger
        # nodes make — so a literal query can be tried without wiring a flow.
        if not items:
            items = [Item.model_validate({"json": {}})]

        results: list[Item] = []
        for item in items:
            kb_id = str(ctx.param("kb_id", item) or "").strip()
            query = str(ctx.param("query", item) or "").strip()
            if not kb_id:
                # Configuration, not data: no number of retries fixes a step
                # nobody pointed at a knowledge base, and a retryable failure
                # would bury the message under a max-attempts error.
                raise NodeConfigurationError("Choose a knowledge base to search.")
            if not query:
                # Distinguished from a missing KB because the fix differs: this
                # one is almost always an expression that resolved to nothing.
                # Deliberately *not* a configuration error — an expression can
                # resolve empty for one item and fine for the next, so this is
                # data-dependent and the retry is worth having.
                raise ValueError(
                    "The question is empty — check the expression resolves on this item."
                )

            # D2: the bases ticked under "Also search" join this one. A retriever
            # is asked for several only when there are several.
            bases = _kb_ids(kb_id, ctx.param("kb_ids", item))
            try:
                payload = await retriever.search(
                    ctx.workspace_id,
                    kb_id,
                    query,
                    kb_ids=bases if len(bases) > 1 else None,
                    k=_as_k(ctx.param("top_k", item)),
                    mode=_as_mode(ctx.param("mode", item)),
                    alpha=_as_float(ctx.param("alpha", item)),
                    filters=_as_filters(ctx.param("filters", item)),
                    threshold=_as_float(ctx.param("min_score", item)),
                    neighbor_radius=_as_radius(ctx.param("neighbor_radius", item)),
                    rerank=_as_switch(ctx.param("rerank", item)),
                    max_rounds=_as_rounds(ctx.param("max_rounds", item)),
                )
            except LookupError as error:
                # The service raises this for a KB outside the workspace as well
                # as one that does not exist, and deliberately does not
                # distinguish them (BC3) — so neither does this message.
                # Configuration: a deleted knowledge base is not coming back
                # mid-run, so retrying only delays the failure.
                raise NodeConfigurationError(
                    f"Knowledge base {kb_id!r} was not found in this workspace."
                    " It may have been deleted."
                ) from error

            # D5: a deep search's rounds, one line each, in the step's log.
            rounds = [st for st in getattr(payload.used, "stages", []) if st.name == "round"]
            if rounds:
                ctx.report_logs([_round_line(stage.detail) for stage in rounds])
            results.extend(_shape(payload, item=item, kb_id=kb_id, query=query, ctx=ctx))
        return {"main": results}


#: 5.2: a search's `degraded` codes, in words for the step's warning.
_DEGRADED_WORDS = {
    "embed_unavailable:keyword": (
        "the embedding model was unreachable, so it searched by keyword only"
    ),
    "rerank_unavailable": "re-ranking was unavailable, so results keep their search order",
    "context_unavailable": "surrounding text could not be fetched",
    "dense-only": "this store has no keyword search, so it searched by meaning only",
    "attached:dense-only": "an attached collection is searched by meaning only",
}


def citation_json(citation: Any, document_title: str = "") -> dict[str, Any]:
    """5.7: where a passage came from, as a node's output carries it: the
    store's citation (title, uri, page, …) with empty fields left out, and the
    document's title when the store recorded nothing better."""
    data: dict[str, Any] = {}
    if citation is not None:
        fields = (
            dataclasses.asdict(citation)
            if dataclasses.is_dataclass(citation) and not isinstance(citation, type)
            else vars(citation)
        )
        data = {
            key: list(value) if isinstance(value, tuple) else value
            for key, value in fields.items()
            if value not in ("", None)
        }
    if not data.get("title") and document_title:
        data["title"] = document_title
    return data


def _degraded_words(codes: list[str]) -> str:
    return "; ".join(_DEGRADED_WORDS.get(code, code) for code in codes)


def _kb_ids(kb_id: str, extra: object) -> list[str]:
    """The node's own base first, then any others it should search, once each."""
    others = [str(entry).strip() for entry in extra] if isinstance(extra, list) else []
    return list(dict.fromkeys([kb_id, *(entry for entry in others if entry)]))


def _shape(
    payload: Any, *, item: Item, kb_id: str, query: str, ctx: ExecutionContext
) -> list[Item]:
    """Turn one search into output items in the shape the author chose.

    `items` fans out — one item per match, so a Filter or Code step downstream
    works per chunk. `single` keeps them together, which is what a prompt wants:
    one item carrying every chunk beats ten items each carrying one.

    Both shapes carry `used`, so a pipeline records *how* it searched and not
    only what it found. That is the difference between a debuggable run and a
    mysterious one, and it costs one key.
    """
    used = {
        "mode": payload.used.mode,
        "k": payload.used.k,
        "alpha": payload.used.alpha,
        "distance_metric": payload.used.distance_metric,
        "embed_profile": payload.used.embed_profile,
        "vector_store": payload.used.vector_store,
        "neighbor_radius": payload.used.neighbor_radius,
        # 5.2: how the search ran short, if it did, and whether it re-ranked —
        # so a thin answer can be told from a degraded search.
        "reranked": bool(getattr(payload.used, "reranked", False)),
        "degraded": list(getattr(payload.used, "degraded", []) or []),
    }
    if used["degraded"]:
        ctx.report_findings(
            [
                {
                    "level": "warning",
                    "message": (
                        f"The knowledge search ran short: {_degraded_words(used['degraded'])}."
                    ),
                    "check": "knowledge.degraded",
                }
            ]
        )
    # D2: a federated search's matches each name their own base; a one-base
    # search's items keep exactly the shape they always had.
    federated = len(getattr(payload.used, "kb_ids", [])) > 1
    if federated:
        used["kb_ids"] = list(payload.used.kb_ids)
    if str(ctx.param("output", item) or "items") == "single":
        return [
            Item.model_validate(
                {
                    "json": {
                        "query": query,
                        "kb_id": kb_id,
                        "chunks": [
                            _chunk_json(chunk, federated, n)
                            for n, chunk in enumerate(payload.chunks, start=1)
                        ],
                        "chunk_ids": list(payload.chunk_ids),
                        "used": used,
                    },
                    "binary": item.binary,
                }
            )
        ]
    return [
        Item.model_validate(
            {
                "json": {
                    "kb_id": kb_id,
                    **_chunk_json(chunk, federated, n),
                    "query": query,
                    "used": used,
                },
                "binary": item.binary,
            }
        )
        for n, chunk in enumerate(payload.chunks, start=1)
    ]


def _chunk_json(chunk: Any, federated: bool = False, n: int | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        # 5.7: the passage's number in this search, so a prompt can label it
        # `[n]` and the answer's `[n]` can be traced back, and where it came
        # from, for showing that source.
        **({"n": n} if n is not None else {}),
        "citation": citation_json(getattr(chunk, "citation", None), chunk.document_title),
        "text": chunk.text,
        "score": chunk.score,
        "metadata": dict(chunk.metadata),
        "document_id": chunk.document_id,
        "document_title": chunk.document_title,
        "chunk_id": chunk.id,
        "ord": chunk.ord,
    }
    # Surrounding text rather than a match (D-K4). Emitted only when true so
    # an unexpanded search produces exactly the item shape it always has, and
    # a downstream Filter can select on it when it is there.
    if chunk.is_context:
        payload["is_context"] = True
    source = str(getattr(chunk, "kb_id", None) or "")
    if federated and source:
        payload["kb_id"] = source
    # Only present when a hybrid search was asked to explain itself, so omitted
    # rather than emitted as nulls that every downstream item would carry.
    if chunk.dense_rank is not None or chunk.keyword_rank is not None:
        payload["dense_rank"] = chunk.dense_rank
        payload["keyword_rank"] = chunk.keyword_rank
    return payload


def _as_k(value: object) -> int | None:
    """`None` (use the KB's setting) for 0, empty or unparseable; otherwise the
    value clamped to the supported range. Clamping rather than rejecting: an
    author who typed 500 wants "as many as possible", and failing the run would
    teach them nothing the clamp does not."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if parsed == KB_DEFAULT_TOP_K:
        return None
    return min(max(parsed, MIN_K), MAX_K)


def _as_radius(value: object) -> int | None:
    """`None` (use the KB's setting) for the sentinel or anything unparseable.

    The manifest offers strings because it is an `options` field, so "0" has
    to survive the round trip as a real 0 — an author who explicitly turned
    context off must not silently get the KB's setting instead."""
    text = str(value if value is not None else "").strip()
    if not text or text == NEIGHBOR_KB_DEFAULT:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _as_rounds(value: object) -> int | None:
    """`None` (one ordinary search) for 1, empty or unparseable; else 2..5."""
    try:
        rounds = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None
    return min(rounds, 5) if rounds > 1 else None


def _round_line(detail: dict[str, Any]) -> str:
    """`Round 2: searched "x", "y" — 3 new; searching again for "z"`."""
    queries = ", ".join(f'"{q}"' for q in detail.get("queries", []))
    line = f"Round {detail.get('round')}: searched {queries} — {detail.get('new', 0)} new"
    follow_up = detail.get("follow_up")
    if follow_up:
        return line + "; searching again for " + ", ".join(f'"{q}"' for q in follow_up)
    reason = {
        "sufficient": "the matches answer the question",
        "nothing_new": "nothing new was found",
        "max_rounds": "that was the last round",
        "budget": "the time budget ran out",
        "judge": "the judge could not be reached",
    }.get(str(detail.get("stop") or ""), "")
    return f"{line}; stopped: {reason}" if reason else line


def _as_switch(value: object) -> bool | None:
    """`None` (use the KB's setting) for the sentinel, else on/off.

    Three-valued like `neighbor_radius` and for the same reason: an author who
    explicitly turned a feature *off* on a KB that has it on must get their
    answer, not the KB's. Anything unrecognised reads as the sentinel — the same
    posture the rest of this node takes toward a value it cannot parse.

    """
    text = str(value if value is not None else "").strip().lower()
    if text == "on":
        return True
    if text == "off":
        return False
    return None


def _as_mode(value: object) -> str | None:
    mode = str(value or "").strip()
    return None if mode in ("", MODE_KB_DEFAULT) else mode


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_filters(value: object) -> dict[str, Any] | None:
    """A `json` param arrives already parsed, or as a string when the author
    typed one. An unparseable filter is dropped rather than failing the run: the
    KB's own filters still apply, so the search stays correctly scoped."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        import json

        try:
            value = json.loads(text)
        except ValueError:
            return None
    if isinstance(value, dict) and value:
        return {str(key): item for key, item in value.items()}
    return None


# ---------------------------------------------------------------------------
# P9.1 (D-K11) — the write half.


#: `replace_document` is the only mode that ships. `append` was specced and is
#: deliberately absent rather than hidden: a mode that adds chunks to a document
#: instead of replacing them makes a re-run non-idempotent, which is the one
#: property `doc_key` exists to give. It can be added when something needs it.
UPSERT_MODE_REPLACE = "replace_document"


def _upsert_manifest() -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": "tamtree.knowledge_upsert",
            "display_name": "Index into knowledge",
            "description": (
                "Add or update documents in your knowledge base, so agents and"
                " searches can find them."
            ),
            "category": "Knowledge",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [
                {
                    "name": "kb_id",
                    "label": "Knowledge base",
                    "type": "options",
                    "required": True,
                    # The same first-party lookup the search node uses (G9's
                    # `LOAD_OPTIONS_METHODS`), so the two nodes offer one list.
                    "load_options_method": "listKnowledgeBases",
                    "description": (
                        "Where to index. The knowledge base decides how the text is"
                        " split and which embedding model is used."
                    ),
                },
                {
                    "name": "text",
                    "label": "Text",
                    "type": "string",
                    "required": True,
                    "default": "{{ $json['text'] }}",
                    "description": "What to index. Usually an expression over the input item.",
                },
                {
                    "name": "doc_key",
                    "label": "Document key",
                    "type": "string",
                    "default": "",
                    "description": (
                        "A stable id for this document — re-running with the same key"
                        " replaces it instead of adding a copy. Leave empty and the text"
                        " itself is the key."
                    ),
                },
                {
                    "name": "metadata",
                    "label": "Metadata",
                    "type": "json",
                    "default": None,
                    "description": (
                        "Extra attributes stored with every piece, so searches can filter"
                        " on them. A `title` here names the document."
                    ),
                },
                {
                    "name": "mode",
                    "label": "When the document already exists",
                    "type": "options",
                    "default": UPSERT_MODE_REPLACE,
                    "options": [
                        {"value": UPSERT_MODE_REPLACE, "label": "Replace it"},
                    ],
                    "description": "Re-indexing a key replaces what was stored under it.",
                },
            ],
        }
    )


class KnowledgeUpsertNode:
    """Indexes its input items into one knowledge base.

    All the items in one step, in a single call, rather than one call per item
    the way the search node works — because indexing *is* a batch operation: ten
    items sharing a `doc_key` are one document, and ten separate calls would make
    each of them replace the last. Grouping is the service's, so the node stays
    the same shape whether an author feeds it one item or a thousand.
    """

    name: ClassVar[str] = "tamtree.knowledge_upsert"
    manifest: ClassVar[NodeManifest] = _upsert_manifest()

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        indexer = ctx.indexing()
        items = ctx.input_items()
        if not items:
            # Nothing to index is not an error — an upstream filter that matched
            # nothing on this run is a normal Tuesday, and failing here would
            # turn an empty result into a red run every time.
            return {"main": []}

        kb_id = ""
        payload: list[IndexItem] = []
        # The items that produced them, so the outcome can be attached back to
        # the item it came from without re-resolving every expression a second
        # time — an expression is not guaranteed to be cheap or pure.
        sources: list[Item] = []
        for item in items:
            item_kb = str(ctx.param("kb_id", item) or "").strip()
            if not item_kb:
                raise NodeConfigurationError("Choose a knowledge base to index into.")
            if kb_id and item_kb != kb_id:
                # One step, one knowledge base. An expression that resolves to a
                # different KB per item would need per-KB batching, per-KB config
                # and a per-KB drift guard — and an author who wants that has two
                # steps available. Refusing beats indexing the first KB silently.
                raise NodeConfigurationError(
                    "This step indexes into one knowledge base, but the expression"
                    f" resolved to more than one ({kb_id!r} and {item_kb!r})."
                    " Split it into one step per knowledge base."
                )
            kb_id = item_kb
            text = str(ctx.param("text", item) or "")
            if not text.strip():
                # Data-dependent, not configuration: an expression can resolve
                # empty for one item and fine for the next, which is exactly the
                # line `NodeConfigurationError` draws. Skipped rather than fatal
                # — a blank row in a spreadsheet must not fail the run.
                continue
            payload.append(
                IndexItem(
                    text=text,
                    metadata=_as_metadata(ctx.param("metadata", item)),
                    doc_key=str(ctx.param("doc_key", item) or "").strip(),
                    # Set by `knowledge_chunk` upstream, on the item itself
                    # rather than as a node param: whether text is pre-split is
                    # a property of the item, and an author who mixes chunked and
                    # unchunked items in one stream should get both handled.
                    is_chunk=bool(item.json_.get("is_chunk")),
                )
            )
            sources.append(item)

        if not payload:
            return {"main": []}

        try:
            result = await indexer.upsert(
                ctx.workspace_id,
                kb_id,
                payload,
                run_id=ctx.run_id,
                # Provenance the KB reads back as "fed by workflow" (P9.3). The
                # engine's `node_id` is this step, which is what makes a
                # document traceable to the step that wrote it and not merely to
                # the run.
                node_id=ctx.node_id,
            )
        except LookupError as error:
            raise NodeConfigurationError(
                f"Knowledge base {kb_id!r} was not found in this workspace."
                " It may have been deleted."
            ) from error

        # One output item per indexed item, carrying the input through: a step
        # that swallowed its input would break every downstream expression an
        # author had already written against it.
        return {
            "main": [
                Item.model_validate(
                    {
                        "json": {
                            **item.json_,
                            "kb_id": kb_id,
                            "document_id": outcome.document_id,
                            "doc_key": outcome.doc_key,
                            "chunk_count": outcome.chunk_count,
                            # Emitted only when true, so an ordinary run produces
                            # exactly the item shape it always has and a Filter
                            # can select on it when it is there.
                            **({"skipped": True} if outcome.skipped else {}),
                        },
                        "binary": item.binary,
                    }
                )
                for item, outcome in zip(sources, result.items, strict=True)
            ]
        }


def _chunk_manifest() -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": "tamtree.knowledge_chunk",
            "display_name": "Split text",
            "description": (
                "Break text into pieces the size a knowledge base indexes, one item each."
            ),
            "category": "Knowledge",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [
                {
                    "name": "text",
                    "label": "Text",
                    "type": "string",
                    "required": True,
                    "default": "{{ $json['text'] }}",
                    "description": "What to split. Usually an expression over the input item.",
                },
                {
                    "name": "strategy",
                    "label": "How to split",
                    "type": "options",
                    # Explicit rather than inherited: this node has no `kb_id`,
                    # so there is no knowledge base to take a default from, and
                    # an author who reaches for it has already decided they want
                    # to control the split themselves.
                    "default": "fixed",
                    "options": [
                        {"value": "fixed", "label": "Even pieces (by sentence)"},
                        {"value": "heading", "label": "By heading"},
                        {"value": "whole", "label": "Keep as one piece"},
                    ],
                },
                {
                    "name": "target_tokens",
                    "label": "Piece size",
                    "type": "number",
                    "default": 800,
                    "description": "Roughly how much text each piece should hold.",
                },
                {
                    "name": "overlap_pct",
                    "label": "Overlap",
                    "type": "number",
                    "default": 15,
                    "description": (
                        "How much of each piece repeats the end of the one before, so an"
                        " answer split across a boundary still reads whole."
                    ),
                },
            ],
        }
    )


class KnowledgeChunkNode:
    """Splits text into one item per piece, ready for `knowledge_upsert`.

    A pure function of P3.1's `chunk_document` — no `ctx.indexing()`, no KB, no
    database — which is why it is worth having as its own step: an author who
    wants to inspect, filter or enrich the pieces before they are indexed can put
    a step between the two, and one who does not can skip this node entirely and
    let the upsert split the text with the knowledge base's own settings.

    Output items carry `is_chunk: true`, which is what tells the upsert not to
    split them again. That flag rides on the item rather than on a node setting
    so a stream of already-split and not-yet-split items still does the right
    thing for each.
    """

    name: ClassVar[str] = "tamtree.knowledge_chunk"
    manifest: ClassVar[NodeManifest] = _chunk_manifest()

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        from tamtree_nodes.chunking import Block, chunk_document

        results: list[Item] = []
        for item in ctx.input_items():
            text = str(ctx.param("text", item) or "")
            if not text.strip():
                continue
            pieces = chunk_document(
                [Block(text=text)],
                strategy=str(ctx.param("strategy", item) or "fixed"),
                target_tokens=_as_positive(ctx.param("target_tokens", item), 800),
                overlap_pct=_as_positive(ctx.param("overlap_pct", item), 15),
            )
            for ordinal, piece in enumerate(pieces):
                results.append(
                    Item.model_validate(
                        {
                            "json": {
                                **item.json_,
                                "text": piece.text,
                                # The chunker's own metadata (`headings_path`)
                                # merged over the item's, so a heading split
                                # carries where each piece came from.
                                "metadata": {
                                    **_as_metadata(item.json_.get("metadata")),
                                    **piece.metadata,
                                },
                                "ord": ordinal,
                                "is_chunk": True,
                            },
                            "binary": item.binary,
                        }
                    )
                )
        return {"main": results}


def _as_metadata(value: object) -> dict[str, Any]:
    """A `json` param or item field as a metadata mapping.

    Empty rather than fatal for anything unparseable, matching how the search
    node treats a broken filter: metadata is what a chunk is *described* by, so
    losing it costs filterability on one document, while failing the run costs
    the document itself.
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return {}
        import json

        try:
            value = json.loads(text)
        except ValueError:
            return {}
    return {str(key): item for key, item in value.items()} if isinstance(value, dict) else {}


def _as_positive(value: object, fallback: int) -> int:
    """A number param as a positive int, falling back rather than failing — the
    same posture the search node's `_as_k` takes, and for the same reason: a
    cleared number box reads as 0, and refusing to run teaches nobody anything."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback
