"""Per-end-user memory: recall before a segment, extraction after a
conversation, erasure on request.
"""

import json
import logging
import os
import re
import uuid
from typing import Any

from tamtree_plugin_sdk.extensions import MemoryRecord, TextRecallable

from tamtree_ai.crew.base import _RunnerBase
from tamtree_ai.crew.config import crew_config_from_flow
from tamtree_ai.crew.segment import _SegmentRun
from tamtree_ai.providers.embeddings import embed_texts

_log = logging.getLogger(__name__)


# Per-end-user memory. The store is resolved by name through the plugin
# registry (never a concrete import — rule 4); the embedding profile is
# the workspace default model profile (there is no dedicated memory-embed
# profile in v1 — a known gap), and both recall and extraction degrade to a
# no-op on any failure so memory never breaks a run.
_MEMORY_STORE = "pgvector"


def _memory_store_name() -> str:
    """The deployment's memory store: `TAMTREE_MEMORY_STORE`, else pgvector —
    the variable the API's `memorystores.configured_store_name` reads too."""
    return os.environ.get("TAMTREE_MEMORY_STORE", "").strip() or _MEMORY_STORE


# Memory_mode gate: block-⑤ recall and post-conversation extraction run
# only in these modes — "none"/"conversation" turn long-term memory off. The
# mode is resolved in ONE place (here, via `crew_config_from_flow`); the
# engine's `_finish` keeps only its cheap deterministic payload pre-filter.
_LONG_TERM_MEMORY_MODES = frozenset({"summary", "long_term"})


_RECALL_K = 5


_MAX_MEMORY_FACTS = 10


_TRANSCRIPT_CHAR_CAP = 6000


# Deterministic memory ids: `write` upserts on `id`, so a stable id per
# (workspace, end user, fact text) makes extraction idempotent under
# at-least-once activity retries (a worker crash mid-extraction re-runs it) and
# across re-extractions of the same durable fact — no duplicate memories.
_MEMORY_ID_NAMESPACE = uuid.UUID("6f9b2c1e-4d3a-5b6c-8e7f-0a1b2c3d4e5f")


_MEMORY_EXTRACTION_SYSTEM = (
    "You extract durable facts about the user worth remembering across future "
    "conversations — stable preferences, identity, and context (not one-off "
    "task details or your own replies). Output one concise fact per line, no "
    "numbering or bullets. If there is nothing durable to remember, output "
    "nothing at all."
)


# Strip leading list/number markers ("- ", "* ", "• ", "1. ", "2) ") from a
# model-emitted fact line.
_FACT_LIST_PREFIX = re.compile(r"^[\s\-*•]*(?:\d+[.)])?\s*")


# Lines the cheap model emits that are refusals/preamble, not durable facts.
_NON_FACT_LINES = frozenset({"none", "none.", "n/a", "nothing", "nothing.", "no facts", "no."})


_REFUSAL_PREFIXES = (
    "i did not",
    "i couldn't",
    "i could not",
    "i don't",
    "i do not",
    "here are",
    "here is",
    "the user did not",
    "there are no",
    "no durable",
)


def _clean_fact(raw: str) -> str | None:
    """A durable-fact line, or None if it is empty, a heading (ends in ':'),
    or a refusal/preamble sentence the cheap model sometimes emits."""
    fact = _FACT_LIST_PREFIX.sub("", raw.strip()).strip()
    if len(fact) < 3 or fact.endswith(":"):
        return None
    lowered = fact.lower()
    if lowered in _NON_FACT_LINES or lowered.startswith(_REFUSAL_PREFIXES):
        return None
    return fact


class _MemoryRunner(_RunnerBase):
    """Per-end-user memory on the runner."""

    async def _recall_memory(self, run: _SegmentRun, query: str) -> str:
        """Block ⑤: the end user's durable facts, recalled by embedding
        similarity to `query` (this turn's user message). Best-effort — no
        store, no embedding profile, a blank query, or any embed/store error
        yields an empty block so memory can never fail a run."""
        if run.end_user_id is None or not query.strip():
            return ""
        try:
            store = self._registry.memory_stores().get(_memory_store_name())
            if store is None:
                return ""
            if isinstance(store, TextRecallable):
                # A memory service recalls from the question itself.
                records = await store.recall_text(
                    run.workspace_id, "user", run.end_user_id, query, _RECALL_K
                )
                return "\n".join(f"- {r.text.strip()}" for r in records if r.text.strip())
            profile = await self._models.resolve_profile(run.workspace_id, None)
            if profile is None:
                return ""
            vectors = (await embed_texts(profile, [query])).vectors
            if not vectors:
                return ""
            records = await store.recall(
                run.workspace_id, "user", run.end_user_id, vectors[0], _RECALL_K
            )
            return "\n".join(f"- {r.text.strip()}" for r in records if r.text.strip())
        except Exception:  # best-effort: memory must never break a run
            _log.warning("memory recall failed for run %s", run.run_id, exc_info=True)
            return ""

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        """Post-conversation extraction (`RuntimeContext.crew` seam): resolve
        the crew's `memory_mode` from the payload's flow coordinates
        (skip unless long-term memory is on), then read the transcript from the
        thread store, summarize durable facts with the workspace model, embed
        them, and write scope=user memories. Runs after the run is already
        terminal, so it swallows every error and never raises."""
        try:
            workspace_id = str(payload["workspace_id"])
            conversation_id = str(payload["conversation_id"])
            end_user_id = str(payload["end_user_id"])
        except (KeyError, TypeError):
            _log.warning("extract_memory got a malformed payload: %r", payload)
            return
        try:
            # Memory_mode gate — the authoritative check, resolved here
            # (the harness owns crew-config resolution) from the payload's
            # flow coordinates. A resolution failure aborts the best-effort
            # extraction via the enclosing except, never raises.
            seg_run = _SegmentRun(
                run_id=str(payload.get("run_id") or ""),
                flow_id=str(payload.get("flow_id") or ""),
                flow_version=int(payload.get("flow_version") or 0),
                workspace_id=workspace_id,
                conversation_id=conversation_id,
            )
            definition = await self._definition(seg_run)
            config = await crew_config_from_flow(
                definition, self._registry, agents=self._agents, workspace_id=workspace_id
            )
            if config.memory_mode not in _LONG_TERM_MEMORY_MODES:
                return
            store = self._registry.memory_stores().get(_memory_store_name())
            if store is None:
                return
            transcript = await self._conversation_transcript(workspace_id, conversation_id)
            if not transcript:
                return
            if isinstance(store, TextRecallable):
                # A memory service decides what is worth remembering and
                # embeds it itself; it is handed the conversation, not facts.
                await store.write_text(
                    workspace_id,
                    scope="user",
                    scope_key=end_user_id,
                    text=transcript,
                    metadata={"conversation_id": conversation_id},
                )
                return
            profile = await self._models.resolve_profile(workspace_id, None)
            if profile is None:
                return
            facts = await self._extract_facts(profile, transcript)
            if not facts:
                return
            embeddings = await self._embed_facts(profile, facts)
            profile_name = str(profile.get("name") or "")
            for fact, embedding in zip(facts, embeddings, strict=True):
                record_id = str(
                    uuid.uuid5(_MEMORY_ID_NAMESPACE, f"{workspace_id}:user:{end_user_id}:{fact}")
                )
                await store.write(
                    workspace_id,
                    MemoryRecord(
                        id=record_id,
                        scope="user",
                        scope_key=end_user_id,
                        text=fact,
                        embedding=embedding,
                        metadata={"embed_profile": profile_name},
                    ),
                )
        except Exception:  # best-effort: extraction runs after finalize
            _log.warning(
                "memory extraction failed for conversation %s", conversation_id, exc_info=True
            )

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        """GDPR erase: drop the LangGraph checkpoint rows for each of the
        subject's conversations (worker-only `threads` schema). Idempotent;
        not best-effort — a failure surfaces so the PrivacyEraseWorkflow retries."""
        for conversation_id in conversation_ids:
            await self._threads.erase_conversation(workspace_id, conversation_id)

    async def _conversation_transcript(self, workspace_id: str, conversation_id: str) -> str:
        """Plain-text human/assistant turns from the latest checkpoint of the
        tenant-derived thread (the only path to the thread store)."""
        config = self._threads.config_for(workspace_id, conversation_id)
        tuple_ = await self._threads.saver.aget_tuple(config)
        if tuple_ is None:
            return ""
        messages = tuple_.checkpoint.get("channel_values", {}).get("messages") or []
        lines: list[str] = []
        for message in messages:
            role = getattr(message, "type", "")
            if role not in ("human", "ai"):
                continue
            content = getattr(message, "content", "")
            text = (content if isinstance(content, str) else json.dumps(content)).strip()
            if not text:
                continue
            lines.append(f"{'User' if role == 'human' else 'Assistant'}: {text}")
        return "\n".join(lines)[-_TRANSCRIPT_CHAR_CAP:]

    async def _extract_facts(self, profile: dict[str, Any], transcript: str) -> list[str]:
        model = self._model_factory(profile)
        reply = await model.ainvoke(
            [
                {"role": "system", "content": _MEMORY_EXTRACTION_SYSTEM},
                {"role": "user", "content": transcript},
            ]
        )
        content = getattr(reply, "content", "")
        text = content if isinstance(content, str) else json.dumps(content)
        facts: list[str] = []
        for raw in text.splitlines():
            fact = _clean_fact(raw)
            if fact is None:
                continue
            facts.append(fact)
            if len(facts) >= _MAX_MEMORY_FACTS:
                break
        return facts

    async def _embed_facts(
        self, profile: dict[str, Any], facts: list[str]
    ) -> list[list[float] | None]:
        """Embed each fact for recall; on failure store them text-only (still
        inspectable via /api/memories, just not vector-recalled)."""
        try:
            vectors = (await embed_texts(profile, facts)).vectors
        except Exception:
            _log.warning("fact embedding failed; storing text-only memories", exc_info=True)
            return [None] * len(facts)
        if len(vectors) != len(facts):
            return [None] * len(facts)
        return [list(vector) for vector in vectors]
