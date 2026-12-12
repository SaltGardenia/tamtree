"""Phase 3 — the two nodes that reach the knowledge and trust layers from a
pipeline.

Both capabilities already shipped and both worked, but only from a **crew**:
`knowledge.search` was a managed native tool an agent had to be holding, and
guardrail detectors ran only inside `run_agent_step`'s inline guard. So a
pipeline that fetched a document and wanted to redact PII before writing it to
Slack had no way to, and one that wanted to answer from a knowledge base had to
instantiate a whole crew to do it. `Search Knowledge` and `Check` close both,
through the §17.3 seams `ctx.knowledge_search` / `ctx.check`.

Two nodes rather than eleven: the retrieval draft's `Chunk`/`Index`/`Rerank`/
`Ground` are knowledge-base *configuration*, not steps in a flow, and its six
`Check *` nodes collapse into one with a `detector` param — the detector set is
open (plugins register through `tamtree.guardrails`), so a fixed palette of six
would be wrong the day a seventh is installed.

`knowledge.py` next door is the ingest side (`KnowledgeSource` + parse/chunk)
and is untouched by this.
"""

import json
from typing import Any, ClassVar, Literal

from tamtree_plugin_sdk import ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.context import NodeConfigurationError

from tamtree_nodes.utility import _item, _manifest

__all__ = ["CheckNode", "RetrieveNode"]

_CHUNKS_ON_ITEM = "chunks_on_item"


class RetrieveNode:
    """Registered as `tamtree.retrieve` — one knowledge-base search per input
    item (§6.6 per-item param resolution, like the declarative connectors).

    Always emits `chunk_ids`, and that is not decoration: the async guardrail
    tier harvests `chunk_ids` from anywhere in a step's output document
    (`_collect_chunk_ids`) to feed the `groundedness` judge. Emitting them is
    what makes a `Retrieve -> Chat -> Check` pipeline actually gradeable end to
    end.
    """

    name: ClassVar[str] = "tamtree.retrieve"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.retrieve",
        display_name="Search Knowledge",
        description="Finds the most relevant passages in a knowledge base.",
        category="Knowledge",
        params=[
            {
                "name": "kb_id",
                "label": "Knowledge base",
                "type": "options",
                "required": True,
                "load_options_method": "knowledge_bases",
                "description": "Which knowledge base to search.",
            },
            {
                "name": "kb_ids",
                "label": "Also search",
                "type": "multi_options",
                "default": [],
                "load_options_method": "knowledge_bases",
                "description": (
                    "More knowledge bases to search with this one. Their passages are"
                    " merged into one ranked list, each marked with where it came from."
                ),
            },
            {
                "name": "query",
                "label": "Query",
                "type": "string",
                "required": True,
                "description": (
                    "What to search for. Expressions resolve per item, so "
                    "{{ $json['question'] }} searches once for each item."
                ),
            },
            {
                "name": "top_k",
                "label": "Number of passages",
                "type": "number",
                "default": 0,
                "description": (
                    "How many passages to return. 0 uses the knowledge base's own setting."
                ),
            },
            {
                "name": "mode",
                "label": "Search mode",
                "type": "options",
                "default": "",
                "options": [
                    {"value": "", "label": "Knowledge base default"},
                    {"value": "hybrid", "label": "Hybrid (keyword + meaning)"},
                    {"value": "dense", "label": "Meaning only"},
                    {"value": "keyword", "label": "Keyword only"},
                ],
                "description": "How to match. Leave on the default unless you have a reason.",
            },
            {
                "name": "min_score",
                "label": "Minimum score",
                "type": "number",
                "default": 0,
                "description": (
                    "Drop passages scoring below this. 0 uses the knowledge base's setting. "
                    "The scale depends on the search mode, so tune it by trying it."
                ),
            },
            {
                "name": "output",
                "label": "Output shape",
                "type": "options",
                "default": "one_item_per_chunk",
                "options": [
                    {"value": "one_item_per_chunk", "label": "One item per passage"},
                    {"value": _CHUNKS_ON_ITEM, "label": "Passages on the input item"},
                ],
                "description": (
                    "One item per passage fans the hits out for a step that acts on each. "
                    "Passages on the input item keeps one item per input with the hits "
                    "under `chunks` — the shape a RAG prompt wants. They differ when a "
                    "search finds nothing: fanning out emits nothing for that item, "
                    "while the other emits the item with an empty `chunks` list."
                ),
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items()
        shape = str(ctx.param("output") or "one_item_per_chunk")
        out: list[Item] = []
        for item in items:
            kb_id = str(ctx.param("kb_id", item) or "")
            if not kb_id:
                # 5.2: configuration, not data — no retry points a step at a base.
                raise NodeConfigurationError("Choose a knowledge base for this step to search.")
            query = str(ctx.param("query", item) or "")
            extra = ctx.param("kb_ids", item)
            others = (
                [str(e).strip() for e in extra if str(e).strip()] if isinstance(extra, list) else []
            )
            bases = list(dict.fromkeys([kb_id, *others]))
            try:
                hits = await ctx.knowledge_search(
                    kb_id,
                    query,
                    # D2: only when there is more than one, so a single-base search
                    # is the call it always was.
                    kb_ids=bases if len(bases) > 1 else None,
                    # 0 and "" are the editor's way of saying "leave it to the
                    # knowledge base"; the seam spells that None.
                    k=_positive_int(ctx.param("top_k", item)),
                    mode=str(ctx.param("mode", item) or "") or None,
                    min_score=_positive_float(ctx.param("min_score", item)),
                )
            except LookupError as error:
                # Deleted, or in another workspace — told apart by nobody (BC3).
                raise NodeConfigurationError(
                    f"Knowledge base {kb_id!r} was not found in this workspace."
                    " It may have been deleted; choose another."
                ) from error
            chunk_ids = [str(hit["id"]) for hit in hits]
            # 5.7: each passage's number and source, for a prompt to label and
            # an answer to cite.
            hits = [
                {
                    **hit,
                    "n": n,
                    "citation": {
                        **(hit.get("citation") or {}),
                        **(
                            {"title": hit["document_title"]}
                            if hit.get("document_title")
                            and not (hit.get("citation") or {}).get("title")
                            else {}
                        ),
                    },
                }
                for n, hit in enumerate(hits, start=1)
            ]
            if shape == _CHUNKS_ON_ITEM:
                out.append(_item({**item.json_, "chunks": hits, "chunk_ids": chunk_ids}, item))
                continue
            for hit in hits:
                out.append(
                    _item(
                        {
                            "n": hit["n"],
                            "citation": hit["citation"],
                            "chunk_id": hit["id"],
                            "text": hit["text"],
                            "score": hit["score"],
                            "document_id": hit["document_id"],
                            "metadata": hit.get("metadata") or {},
                            # Singular list on purpose: the groundedness judge
                            # walks for `chunk_ids` arrays, and one-per-item
                            # output must still be harvestable.
                            "chunk_ids": [hit["id"]],
                        },
                        item,
                    )
                )
        return {"main": out}


class CheckNode:
    """Registered as `tamtree.check` — one safety or quality check, with the
    items that fail routed to their own port.

    `failed` is a normal port, not the `error` port, for the reason `Approval`
    splits `approved`/`rejected`: an item carrying PII is a business outcome
    someone wants to *handle* (redact it, route it to review), not a node
    failure, and putting it on `error` would entangle it with `on_error` and
    `retry_on_fail` — retrying a detector that correctly found PII just finds
    it again.
    """

    name: ClassVar[str] = "tamtree.check"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.check",
        display_name="Check",
        description="Runs a safety or quality check and routes items that fail.",
        category="Human",
        outputs=[{"name": "main"}, {"name": "failed"}],
        params=[
            {
                "name": "detector",
                "label": "Check",
                "type": "options",
                "required": True,
                "load_options_method": "guardrail_detectors",
                "description": (
                    "Which check to run. The list is whatever is installed for this "
                    "workspace, so a plugin's own check appears here too."
                ),
            },
            {
                "name": "field",
                "label": "Text to check",
                "type": "string",
                "default": "",
                "description": (
                    "Dot path to the text, e.g. `answer` or `data.body`. Leave empty to "
                    "check the whole item."
                ),
            },
            {
                "name": "direction",
                "label": "Direction",
                "type": "options",
                "default": "out",
                "options": [
                    {"value": "out", "label": "Outgoing (something we produced)"},
                    {"value": "in", "label": "Incoming (something we received)"},
                ],
                "description": (
                    "Which way the text is travelling. Checks like prompt injection only "
                    "run on incoming text; redaction usually runs on outgoing."
                ),
            },
            {
                "name": "on_fail",
                "label": "When the check fails",
                "type": "options",
                "default": "route",
                "options": [
                    {"value": "route", "label": "Send the item to the failed output"},
                    {"value": "redact", "label": "Redact and carry on"},
                    {"value": "fail", "label": "Fail the step"},
                ],
                "description": (
                    "Redact applies the check's own cleaned text and continues on the main "
                    "output; a check that offers no cleaned text falls back to routing. "
                    "Fail the step hands over to this node's error settings."
                ),
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        main: list[Item] = []
        failed: list[Item] = []
        for item in ctx.input_items():
            detector = str(ctx.param("detector", item) or "")
            if not detector:
                raise ValueError("Check needs a check to run")
            field = str(ctx.param("field", item) or "")
            # Narrowed rather than passed through: the stored param is a
            # string, and anything that is not "in" is the safer "out".
            direction: Literal["in", "out"] = (
                "in" if str(ctx.param("direction", item) or "out") == "in" else "out"
            )
            on_fail = str(ctx.param("on_fail", item) or "route")

            text = _text_at(item.json_, field)
            verdict = await ctx.check(detector, text, direction=direction)
            action = str(verdict["action"])

            if verdict["detector_error"]:
                # Fail-open, and say so — the same policy the inline tier
                # applies, so one detector failure does not treat a pipeline
                # and a crew differently. Silence here would be a check that
                # looked like it ran.
                ctx.logger.warning(
                    "check %r could not run on this item and was treated as a pass: %s",
                    detector,
                    verdict["detail"],
                )

            stamped = {**item.json_, "_check": _verdict_stamp(detector, verdict)}
            if action == "allow":
                main.append(_item(stamped, item))
                continue
            if on_fail == "fail":
                raise ValueError(
                    f"the {detector!r} check failed on this item "
                    f"({action}): {verdict['detail'] or 'no detail given'}"
                )
            redacted = verdict["redacted_text"]
            if on_fail == "redact" and action == "redact" and redacted is not None:
                main.append(_item(_with_text_at(stamped, field, str(redacted)), item))
                continue
            # Everything else routes: block / regenerate / escalate_to_human,
            # and a redact the author chose not to apply or the detector could
            # not supply. `escalate_to_human` does **not** park the run here —
            # wiring it to the Approval gate is a follow-up, and routing it is
            # the honest v1 rather than a silent half-implementation.
            failed.append(_item(stamped, item))
        return {"main": main, "failed": failed}


def _verdict_stamp(detector: str, verdict: dict[str, Any]) -> dict[str, Any]:
    """What the branch can read and branch on downstream. A leading underscore
    so it cannot collide with a user field by accident."""
    return {
        "detector": detector,
        "action": verdict["action"],
        "detail": verdict["detail"],
        "confidence": verdict["confidence"],
    }


def _text_at(json_: dict[str, Any], field: str) -> str:
    """The text a check runs over: the value at a dot path, or the whole item
    serialized as one document when no path is given — the same convention the
    inline tier uses for an item with no obvious text field."""
    if not field:
        return json.dumps(json_, sort_keys=True, default=str)
    current: Any = json_
    for segment in field.split("."):
        if not isinstance(current, dict) or segment not in current:
            return ""
        current = current[segment]
    if isinstance(current, str):
        return current
    return json.dumps(current, sort_keys=True, default=str)


def _with_text_at(json_: dict[str, Any], field: str, text: str) -> dict[str, Any]:
    """`json_` with the checked text replaced by its redacted form.

    With no `field`, the whole item was the document — the redacted form is a
    string, so it lands under `_redacted` rather than overwriting the payload
    with something no downstream node could read as an item."""
    if not field:
        return {**json_, "_redacted": text}
    segments = field.split(".")
    root = dict(json_)
    current: dict[str, Any] = root
    for segment in segments[:-1]:
        nested = current.get(segment)
        if not isinstance(nested, dict):
            return root
        copied = dict(nested)
        current[segment] = copied
        current = copied
    current[segments[-1]] = text
    return root


def _positive_int(value: Any) -> int | None:
    """A per-call override, or None to mean "use the knowledge base's setting".
    0 (the param default) and anything unparseable are that None."""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _positive_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None
