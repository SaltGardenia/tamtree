"""Skills v1.1: write a SKILL.md with a model.

Two endpoints' worth of work — generate one from a sentence, and revise one
through a chat turn — and **neither writes a row**. What comes back is a
draft in the user's editor; it becomes a skill only when they press save, and
then it goes through the same parse + scan funnel as anything typed by hand.
That is the whole safety story for this feature: generated content is not
privileged content.

Generation has two backends. The default is one LiteLLM call through
`tamtree_ai.providers.models` (the judge-gateway shape: lazy import, Router, one
`acompletion`) against the workspace's default model profile. Setting
`TAMTREE_SKILL_GENERATOR_FLOW_ID` swaps it for a published pipeline in the same
workspace: the flow is started with input `{"prompt": ...}` and must produce
`skill_markdown` in its output. That contract is the seam a real "Skill
Generator Council" crew plugs into later, and it is implemented and tested now
so it does not rot before its first user.

A misconfigured flow id is an error, never a silent fallback to the builtin
path. A seam that quietly does something else is a seam nobody can debug.

Refinement is builtin-only: a council for revision is a bigger idea than this
workstream, and one env var meaning two different things is worse than no seam.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, cast

from fastapi import Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_ai.skills.scan import MAX_SKILL_BYTES
from tamtree_kernel.ids import uuid7

from tamtree_server.models.usage_ledger import NS_SKILLGEN, node_id, record_usage
from tamtree_server.platform.deps import workspace_tx as _scoped_tx
from tamtree_server.platform.ratelimit import KeyLimits, RateLimited
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.concurrency import concurrency_exceeded
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from tamtree_server.v1.api import ApiError, V1Deps, check_budget

__all__ = [
    "GENERATOR_FLOW_ENV",
    "SkillGenerateIn",
    "SkillGenerateOut",
    "SkillGenerator",
    "SkillRefineIn",
    "SkillRefineOut",
    "TranscriptTurn",
]

logger = logging.getLogger(__name__)

#: Point this at a published pipeline to replace the builtin generator with it.
GENERATOR_FLOW_ENV = "TAMTREE_SKILL_GENERATOR_FLOW_ID"

#: The output key the generator flow must produce.
FLOW_OUTPUT_KEY = "skill_markdown"

MAX_PROMPT_CHARS = 2000
MAX_TRANSCRIPT_TURNS = 20
MAX_TURN_CHARS = 8000

# The delimiters the refine prompt wraps the revised document in. A model that
# is asked for "a document and then a summary" reliably runs the two together;
# fences are worse than useless here because the document itself contains code
# fences.
_SKILL_OPEN = "<<<SKILL>>>"
_SKILL_CLOSE = "<<<END>>>"
_REFINE_PATTERN = re.compile(
    re.escape(_SKILL_OPEN) + r"\s*\n?(.*?)\n?\s*" + re.escape(_SKILL_CLOSE), re.DOTALL
)

# Models wrap things in fences no matter how firmly they are told not to, and a
# whole extra round trip to fix a wrapper we can see through is a worse trade
# than unwrapping it.
_WRAPPING_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*\n(.*)\n```\s*\Z", re.DOTALL)

_CONTRACT = (
    "A SKILL.md document is exactly this shape:\n"
    "1. A line containing only `---`.\n"
    "2. `name: <a short kebab-case identifier, 1-200 characters>`\n"
    "3. `description: <one or two sentences saying WHEN an agent should reach "
    "for this skill>`\n"
    "4. A line containing only `---`.\n"
    "5. A markdown body of concrete, specific instructions the agent follows.\n"
)

# Note the shape as much as the words: every paragraph and list item is ONE
# line. A generated draft opens straight into the studio's WYSIWYG editor, whose
# serializer reflows soft-wrapped prose — so a hand-wrapped paragraph would come
# back changed the first time the user typed anything, and the editor would open
# in raw mode rather than lie about that. Writing the example unwrapped is
# what makes the formatted view honest for the common case.
_EXAMPLE = """---
name: meeting-notes-style
description: Use when turning a raw meeting transcript into notes someone who \
missed the meeting can act on.
---

# Meeting notes

Open with the decisions. Anything agreed goes in the first three lines, each as a sentence \
someone could repeat out loud.

Then list the actions:

- One line per action, in the form `owner — what — by when`.
- Where a transcript never names an owner, write `owner unassigned` rather than guessing.

Leave out the discussion unless a decision depends on it, and when it does, give the one \
sentence that explains the choice.
"""

GENERATE_SYSTEM_PROMPT = (
    "You write skills for AI agents. A skill is a small prompt module that "
    "teaches an agent how to do one thing well.\n\n"
    + _CONTRACT
    + "\nHere is a complete example:\n\n"
    + _EXAMPLE
    + "\nWrite concrete instructions, not advice about writing instructions. "
    "Keep the body focused — under about 4000 characters — and cut anything a "
    "capable assistant already knows.\n\n"
    "Write each paragraph and each list item on a single line — never wrap text "
    "at a column. Headings, lists, bold, block quotes and fenced code are all "
    "welcome; hand-inserted line breaks inside a paragraph are not.\n\n"
    "Output ONLY the SKILL.md document. No code fence around it, no preamble, "
    "no commentary afterwards."
)

REFINE_SYSTEM_PROMPT = (
    "You are revising an existing SKILL.md document for an AI agent.\n\n"
    + _CONTRACT
    + "\nReturn the COMPLETE revised document — not a diff, not an excerpt — "
    f"between the exact delimiters {_SKILL_OPEN} and {_SKILL_CLOSE}. "
    "After the closing delimiter, write one to three plain sentences saying "
    "what you changed and why.\n\n"
    "Change only what the instruction asks for. Keep the author's wording and "
    "structure everywhere else."
)


class SkillGenerateIn(BaseModel):
    prompt: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)
    #: A profile the workspace owns; the workspace default when omitted.
    model_profile: str | None = None


class SkillGenerateOut(BaseModel):
    skill_markdown: str
    model_used: str
    #: `builtin` (one model call) or `flow` (the configured generator pipeline).
    source: str


class TranscriptTurn(BaseModel):
    role: str
    content: str = Field(max_length=MAX_TURN_CHARS)


class SkillRefineIn(BaseModel):
    current_markdown: str = Field(max_length=MAX_SKILL_BYTES)
    instruction: str = Field(min_length=1, max_length=MAX_PROMPT_CHARS)
    transcript: list[TranscriptTurn] = Field(default_factory=list, max_length=MAX_TRANSCRIPT_TURNS)


class SkillRefineOut(BaseModel):
    skill_markdown: str
    reply: str


@dataclass(frozen=True)
class _Generated:
    skill_markdown: str
    model_used: str
    source: str


def _unwrap(reply: str) -> str:
    """The document a model meant to send: leading/trailing noise gone, an
    enclosing code fence peeled off, and exactly one trailing newline — this is
    headed for something file-shaped, and the editor's round-trip law
    starts from whatever we hand it."""
    text_ = reply.strip()
    match = _WRAPPING_FENCE.match(text_)
    if match:
        text_ = match.group(1).strip()
    return f"{text_}\n" if text_ else ""


def _validate(candidate: str) -> str | None:
    """None when the candidate is a usable SKILL.md, else why it is not."""
    if len(candidate.encode("utf-8")) > MAX_SKILL_BYTES:
        return f"the document is longer than the {MAX_SKILL_BYTES}-byte limit for a skill"
    try:
        parse_skill_markdown(candidate)
    except SkillMarkdownError as error:
        return str(error)
    return None


class SkillGenerator:
    """The model-facing half of `/api/skills/generate` and `/api/skills/refine`.

    Poll interval and cap are constructor arguments so the flow branch's timeout
    path is testable in under a second rather than two minutes."""

    def __init__(
        self,
        deps: V1Deps,
        *,
        request: Request | None = None,
        flow_id: str | None = None,
        poll_interval_s: float = 2.0,
        poll_timeout_s: float = 120.0,
    ) -> None:
        self._deps = deps
        # The rate limiter hangs off `app.state`, so the gate needs the request
        # the way `studio._check_code_gen_rate` does. Optional so a unit test can
        # drive the generator without an app.
        self._request = request
        # Read once per instance (one per request), so a test can override the
        # env without the value being captured at import time.
        self._flow_id = flow_id if flow_id is not None else os.environ.get(GENERATOR_FLOW_ENV, "")
        self._poll_interval_s = poll_interval_s
        self._poll_timeout_s = poll_timeout_s

    # -- spend gates -----------------------------------------------------------

    async def _check_budget(self, workspace_id: str) -> None:
        """A spent budget rejects new spending with 402, before a
        single provider token is bought."""
        async with self._tx(workspace_id) as conn:
            await check_budget(cast(AsyncConnection, conn), workspace_id)

    async def _check_rate(self, workspace_id: str) -> None:
        """the skills arm: a per-workspace cap on the two endpoints that
        spend provider money. Same limiter, same cap default and same fail-open
        posture as `studio._check_code_gen_rate`."""
        request = self._request
        limiter = getattr(request.app.state, "rate_limiter", None) if request is not None else None
        rpm = Settings().skill_gen_rate_per_min
        if limiter is None or rpm <= 0:
            return
        limits = KeyLimits(key_ref=f"skillgen:{workspace_id}", rate_limit_rpm=rpm)
        try:
            await limiter.acquire(limits)
        except RateLimited as error:
            detail = (
                {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
            )
            raise ApiError(429, error.code, error.message, detail=detail) from error

    async def _check_spend_gates(self, workspace_id: str) -> None:
        """Budget first (402), then the rate cap (429) — the `generate_code`
        order, so a workspace that is out of money is told that rather than
        being told to slow down."""
        await self._check_budget(workspace_id)
        await self._check_rate(workspace_id)

    # -- shared model plumbing -------------------------------------------------

    async def _profile(self, workspace_id: str, name: str | None) -> dict[str, Any]:
        if self._deps.crypto is None:
            raise ApiError(503, "unavailable", "AI generation isn't configured on this deployment.")
        from tamtree_server.models.resolver import PostgresModelResolver

        resolver = PostgresModelResolver(self._deps.db, self._deps.crypto)
        candidates = await resolver.resolve_route(workspace_id, profile_name=name)
        if not candidates:
            raise ApiError(
                422,
                "validation_error",
                "No model profile is configured — add one under Models first.",
            )
        return candidates[0]

    async def _complete(
        self,
        raw_profile: dict[str, Any],
        messages: list[dict[str, str]],
        *,
        workspace_id: str,
        scope: str,
    ) -> str:
        # Lazy, and only ever `tamtree_ai.providers.models`: litellm lives behind that
        # module and langchain is banned outside `packages/ai`.
        from tamtree_ai.providers.models import ModelProfile, billed_cost_of_response, build_router

        profile = ModelProfile.model_validate(raw_profile)
        try:
            response = await build_router([profile]).acompletion(
                model=profile.name, messages=cast(Any, messages)
            )
        except Exception as error:  # a provider error must not carry its payload
            logger.warning("skill generation provider call failed", exc_info=True)
            raise ApiError(
                502, "upstream_error", "The model couldn't be reached. Try again in a moment."
            ) from error
        # Authoring spend, so a NULL `run_id` like the studio's assists.
        # The node id ends in a fresh uuid rather than something derived from
        # the request, because unlike an activity this path has no
        # at-least-once retry to deduplicate — two attempts of the same
        # generation are two real model calls and must ledger as two rows.
        # A "stable" key here would silently drop the retry's cost.
        usage = getattr(response, "usage", None)
        await record_usage(
            self._deps.db,
            workspace_id=workspace_id,
            node_id=node_id(NS_SKILLGEN, scope, str(uuid7())),
            provider=profile.provider,
            model=profile.model,
            tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
            tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
            # What the provider says it charged, off the same response.
            # `None` when it offers no figure, which drops the row back onto
            # `record_usage`'s ladder exactly as before.
            cost_usd=billed_cost_of_response(response),
        )
        return str(response.choices[0].message.content or "")

    # -- generate --------------------------------------------------------------

    async def generate(self, workspace_id: str, body: SkillGenerateIn) -> SkillGenerateOut:
        if self._flow_id:
            # The flow branch spends through a *run*, so it is admitted by the
            # ordinary run-admission gates inside `_start_generator_run`
            # (budget + the concurrent-run quota) rather than by the model-call
            # rate cap — one throughput gate per branch, not two.
            generated = await self._generate_via_flow(workspace_id, body.prompt)
        else:
            await self._check_spend_gates(workspace_id)
            generated = await self._generate_builtin(workspace_id, body)
        return SkillGenerateOut(
            skill_markdown=generated.skill_markdown,
            model_used=generated.model_used,
            source=generated.source,
        )

    async def _generate_builtin(self, workspace_id: str, body: SkillGenerateIn) -> _Generated:
        raw_profile = await self._profile(workspace_id, body.model_profile)
        messages = [
            {"role": "system", "content": GENERATE_SYSTEM_PROMPT},
            {"role": "user", "content": body.prompt},
        ]
        for attempt in range(2):
            candidate = _unwrap(
                await self._complete(
                    raw_profile, messages, workspace_id=workspace_id, scope="generate"
                )
            )
            problem = _validate(candidate)
            if problem is None:
                return _Generated(
                    skill_markdown=candidate,
                    model_used=str(raw_profile.get("name") or ""),
                    source="builtin",
                )
            if attempt == 0:
                # One retry, with the parse error in the conversation. A second
                # failure is a model that cannot follow the format, and asking
                # again just spends the user's money.
                messages = [
                    *messages,
                    {"role": "assistant", "content": candidate},
                    {
                        "role": "user",
                        "content": (
                            f"That is not a valid SKILL.md: {problem}. "
                            "Send the document again, correctly formatted, with nothing else."
                        ),
                    },
                ]
        raise ApiError(
            502,
            "generation_failed",
            "The model didn't return a usable skill. Try rewording your prompt, "
            "or write the skill yourself and refine it.",
        )

    # -- generate: the flow seam -----------------------------------------------

    async def _generate_via_flow(self, workspace_id: str, prompt: str) -> _Generated:
        flow_id = self._flow_id
        if self._deps.object_store is None or self._deps.temporal is None:
            raise ApiError(
                502,
                "generator_flow_unavailable",
                "The configured skill-generator flow can't be run on this deployment.",
            )
        async with self._tx(workspace_id) as conn:
            flow = (
                await conn.execute(
                    text(
                        "SELECT f.id, f.flow_type, f.task_queue, v.version"
                        " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :id"
                    ),
                    {"id": flow_id},
                )
            ).first()
        if flow is None or flow.version is None or str(flow.flow_type) != "pipeline":
            raise ApiError(
                502,
                "generator_flow_unavailable",
                "The configured skill-generator flow isn't available — it must be a"
                " published pipeline in this workspace.",
            )

        run_id = await self._start_generator_run(workspace_id, flow, prompt)
        output = await self._await_run_output(workspace_id, run_id)
        raw = output.get(FLOW_OUTPUT_KEY) if isinstance(output, dict) else None
        candidate = _unwrap(str(raw)) if isinstance(raw, str) else ""
        if not candidate or _validate(candidate) is not None:
            raise ApiError(
                502,
                "generator_flow_contract",
                f"The generator flow must output {FLOW_OUTPUT_KEY!r} containing a valid"
                " SKILL.md document.",
            )
        return _Generated(skill_markdown=candidate, model_used=f"flow:{flow_id}", source="flow")

    def _tx(self, workspace_id: str) -> Any:
        return _scoped_tx(self._deps, workspace_id)

    async def _start_generator_run(self, workspace_id: str, flow: Any, prompt: str) -> str:
        """Admit one run of the generator flow through the same path every other
        API-triggered run takes: input staged in the object store first (so the
        row never points at something that is not there), quota checked in the
        INSERT's own transaction, then the workflow started."""
        from tamtree_engine import RunInput, trigger_input_key
        from tamtree_engine.workflows.pipeline import PipelineWorkflow

        run_id = str(uuid7())
        input_ref = trigger_input_key(workspace_id, run_id)
        store = self._deps.object_store
        assert store is not None  # checked by the caller
        await store.put_json(input_ref, {"main": [{"json": {"prompt": prompt}}]})

        async with self._tx(workspace_id) as conn:
            # Same admission pair every other API-triggered run takes: 402 when
            # the month's budget is spent, then the concurrent-run quota.
            await check_budget(cast(AsyncConnection, conn), workspace_id)
            if await concurrency_exceeded(cast(AsyncConnection, conn), workspace_id):
                raise ApiError(
                    429,
                    "rate_limited",
                    "This workspace is at its concurrent-run limit. Try again in a moment.",
                )
            # Audited like every other admission (it was not
            # before). No person is in hand here, so it is a system row.
            await admit_run(
                cast(AsyncConnection, conn),
                NewRun(
                    id=run_id,
                    workspace_id=workspace_id,
                    flow_id=str(flow.id),
                    flow_version=int(flow.version),
                    trigger_type="api",
                    input_ref=input_ref,
                ),
                audit=RunAudit(metadata={"surface": "skillgen"}),
            )
        temporal = self._deps.temporal
        assert temporal is not None  # checked by the caller
        await start_run(
            temporal,
            PipelineWorkflow.run,
            RunInput(
                run_id=run_id,
                flow_id=str(flow.id),
                flow_version=int(flow.version),
                workspace_id=workspace_id,
            ),
            run_id=run_id,
            task_queue=str(flow.task_queue),
        )
        return run_id

    async def _await_run_output(self, workspace_id: str, run_id: str) -> dict[str, Any]:
        elapsed = 0.0
        while True:
            async with self._tx(workspace_id) as conn:
                row = (
                    await conn.execute(
                        text("SELECT status::text AS status, output_ref FROM runs WHERE id = :id"),
                        {"id": run_id},
                    )
                ).first()
            status = str(row.status) if row is not None else "queued"
            if status == "succeeded":
                return await self._read_output(workspace_id, run_id, row.output_ref)
            if status in ("failed", "cancelled"):
                raise ApiError(
                    502,
                    "generator_flow_failed",
                    f"The skill-generator flow {status}. Check its last run under Runs.",
                )
            if elapsed >= self._poll_timeout_s:
                raise ApiError(
                    502,
                    "generator_flow_timeout",
                    "The skill-generator flow didn't finish in time"
                    f" ({self._poll_timeout_s:.0f}s). Check its last run under Runs.",
                )
            await asyncio.sleep(self._poll_interval_s)
            elapsed += self._poll_interval_s

    async def _read_output(self, workspace_id: str, run_id: str, output_ref: Any) -> dict[str, Any]:
        store = self._deps.object_store
        assert store is not None
        if output_ref is None:
            async with self._tx(workspace_id) as conn:
                step = (
                    await conn.execute(
                        text(
                            "SELECT output_ref FROM run_steps"
                            " WHERE run_id = :id AND output_ref IS NOT NULL"
                            " ORDER BY step_index DESC LIMIT 1"
                        ),
                        {"id": run_id},
                    )
                ).first()
            output_ref = step.output_ref if step is not None else None
        if not output_ref:
            return {}
        doc = await store.get_json(str(output_ref))
        main = doc.get("main") if isinstance(doc, dict) else None
        if isinstance(main, list) and main and isinstance(main[0], dict):
            payload = main[0].get("json")
            if isinstance(payload, dict):
                return dict(payload)
        return {}

    # -- refine ----------------------------------------------------------------

    async def refine(self, workspace_id: str, body: SkillRefineIn) -> SkillRefineOut:
        for turn in body.transcript:
            if turn.role not in ("user", "assistant"):
                raise ApiError(
                    422, "validation_error", "transcript roles must be 'user' or 'assistant'"
                )
        await self._check_spend_gates(workspace_id)
        raw_profile = await self._profile(workspace_id, None)
        messages: list[dict[str, str]] = [{"role": "system", "content": REFINE_SYSTEM_PROMPT}]
        messages += [{"role": turn.role, "content": turn.content} for turn in body.transcript]
        messages.append(
            {
                "role": "user",
                "content": (
                    "Here is the current skill:\n\n"
                    f"{body.current_markdown}\n\n"
                    f"What to change:\n{body.instruction}"
                ),
            }
        )

        for attempt in range(2):
            reply = await self._complete(
                raw_profile, messages, workspace_id=workspace_id, scope="refine"
            )
            match = _REFINE_PATTERN.search(reply)
            problem: str | None
            if match is None:
                problem = f"the revised document was not between {_SKILL_OPEN} and {_SKILL_CLOSE}"
                candidate = ""
            else:
                candidate = _unwrap(match.group(1))
                problem = _validate(candidate)
            if problem is None:
                tail = reply[match.end() :].strip() if match is not None else ""
                return SkillRefineOut(
                    skill_markdown=candidate,
                    reply=tail or "Here's the revised skill.",
                )
            if attempt == 0:
                messages = [
                    *messages,
                    {"role": "assistant", "content": reply[:MAX_TURN_CHARS]},
                    {
                        "role": "user",
                        "content": (
                            f"That reply could not be used: {problem}. Send the complete "
                            f"revised document between {_SKILL_OPEN} and {_SKILL_CLOSE}, "
                            "then your summary."
                        ),
                    },
                ]
        raise ApiError(
            502,
            "refine_failed",
            "The model didn't return a usable revision. Try rephrasing what you want changed.",
        )
