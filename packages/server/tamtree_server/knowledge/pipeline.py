"""A knowledge base's ingest pipeline is data.

`knowledge_bases.pipeline` names the stages a KB's documents go through:

    {"parser":  {"name": "docling", "params": {...}},   # or null: by mime type
     "chunker": {"name": "semantic", "params": {...}},  # or null: chunk_strategy
     "enrichers": [{"name": "contextual", "params": {...}}, ...],
     "on_error": "fallback" | "fail"}

`null` (the whole column, or any stage) means the built-in behaviour, exactly as
before — so every existing KB ingests unchanged. The engine owns the order:
parse → prepare (`prep`, unchanged and still its own step) → chunk → enrich →
embed → write. A plugin fills a stage; it never reorders them.

**: a stage plugin that fails is not a failed document by default.** With
`on_error: "fallback"` (the default) a parser or chunker that raises or times out
is rerun with the built-in, and an enricher that does is skipped; either way the
document's `warning` says what happened ("docling unavailable; parsed with the
built-in parser"). With `on_error: "fail"` the document errors instead — for a
KB where a worse parse is worse than none.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError
from tamtree_plugin_sdk.host import HostServices, UsageEntry

from tamtree_server.knowledge.retrieval_budget import RetrievalBudget

__all__ = [
    "KbPipeline",
    "KbQueryPipeline",
    "ServerPipelineContext",
    "StageRef",
    "parse_pipeline",
    "parse_query_pipeline",
    "run_stage",
    "unknown_stages",
    "unknown_transforms",
]

logger = logging.getLogger(__name__)

#: Ingest stages get more time than a query stage: a layout parser on a long
#: PDF is minutes of work, and the ingest activity heartbeats through it.
INGEST_STAGE_TIMEOUT_S = 600.0


class StageRef(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    params: dict[str, Any] = Field(default_factory=dict)


class KbPipeline(BaseModel):
    parser: StageRef | None = None
    chunker: StageRef | None = None
    enrichers: list[StageRef] = Field(default_factory=list, max_length=10)
    on_error: Literal["fallback", "fail"] = "fallback"

    @property
    def is_default(self) -> bool:
        return self.parser is None and self.chunker is None and not self.enrichers

    def fingerprint_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


class KbQueryPipeline(BaseModel):
    """What a search of this KB does before it retrieves.

    `transforms` run in order (`condense` first if it is used: it rewrites the
    question the others then vary). `profile` is the chat model they call, `""`
    for the workspace default. `weight` is this KB's share in a federated
    search's fusion."""

    transforms: list[StageRef] = Field(default_factory=list, max_length=5)
    profile: str = Field(default="", max_length=200)
    weight: float = Field(default=1.0, gt=0, le=10)


def parse_query_pipeline(raw: object) -> KbQueryPipeline:
    """The stored query pipeline, or the default (no transforms, weight 1). A
    row that no longer validates is the default too, and logged — a search is
    never refused over it."""
    if not raw:
        return KbQueryPipeline()
    try:
        return KbQueryPipeline.model_validate(raw)
    except ValidationError:
        logger.warning("ignoring a knowledge base query pipeline that does not validate: %r", raw)
        return KbQueryPipeline()


def unknown_transforms(registry: Any, names: list[str]) -> list[str]:
    """Transform names this instance has no implementation for."""
    known = registry.query_transforms()
    return [name for name in names if name not in known]


def parse_pipeline(raw: object) -> KbPipeline | None:
    """The stored pipeline, or `None` for the built-in defaults. A row that no
    longer validates (written by an older version) is treated as defaults and
    logged, never a failed ingest."""
    if not raw:
        return None
    try:
        pipeline = KbPipeline.model_validate(raw)
    except ValidationError:
        logger.warning("ignoring a knowledge base pipeline that does not validate: %r", raw)
        return None
    return None if pipeline.is_default else pipeline


def unknown_stages(registry: Any, pipeline: KbPipeline) -> list[str]:
    """Stage names this instance has no implementation for, as `kind name`."""
    missing: list[str] = []
    if pipeline.parser and pipeline.parser.name not in registry.document_parsers():
        missing.append(f"parser {pipeline.parser.name!r}")
    if pipeline.chunker and pipeline.chunker.name not in registry.chunkers():
        missing.append(f"chunker {pipeline.chunker.name!r}")
    enrichers = registry.chunk_enrichers()
    missing += [f"enricher {e.name!r}" for e in pipeline.enrichers if e.name not in enrichers]
    return missing


class ServerPipelineContext:
    """`PipelineContext` for the ingest pipeline: the ingest context's stage
    reporting and warnings, the host's services, and a model call ledgered as
    the document's prep spend."""

    def __init__(
        self,
        *,
        workspace_id: str,
        kb_id: str,
        host: HostServices | None,
        report: Callable[[str], Awaitable[None]],
        warn: Callable[[str], None],
        complete: Callable[[str, str, str], Awaitable[str]],
    ) -> None:
        self.workspace_id = workspace_id
        self.kb_id = kb_id
        self._host = host
        self._report = report
        self._warn = warn
        self._complete = complete

    @property
    def host(self) -> HostServices | None:
        return self._host

    async def report_stage(self, stage: str) -> None:
        await self._report(stage)

    def warn(self, message: str) -> None:
        self._warn(message)

    async def ledger(self, entry: UsageEntry) -> None:
        if self._host is not None:
            await self._host.ledger(entry)

    async def complete(self, prompt: str, *, profile: str = "", system: str = "") -> str:
        return await self._complete(prompt, profile, system)


async def run_stage[T](
    *,
    kind: str,
    name: str,
    call: Callable[[], Awaitable[T]],
    fallback: Callable[[], Awaitable[T]] | None,
    on_error: str,
    warnings: list[str],
    budget: RetrievalBudget | None = None,
    fallback_note: str = "",
) -> T:
    """Run one plugin stage inside its time budget, with the fallback.

    Any failure of the plugin — an exception or a timeout — under `fallback`
    reruns the stage with `fallback()` (the built-in) and records a warning;
    under `fail` it propagates and fails the document. The fallback itself is
    not guarded: a built-in that fails is a real error.
    """
    timeout = budget.timeout_s if budget is not None else INGEST_STAGE_TIMEOUT_S
    try:
        return await asyncio.wait_for(call(), timeout=timeout)
    except Exception as error:
        if on_error == "fail" or fallback is None:
            raise
        reason = "timed out" if isinstance(error, TimeoutError) else type(error).__name__
        logger.warning("%s %r failed (%s); using the built-in", kind, name, reason, exc_info=True)
        note = fallback_note or f"used the built-in {kind}"
        warnings.append(f"{kind} {name!r} unavailable ({reason}); {note}")
        return await fallback()
