"""The crew runner's state and the reads every part of it shares:
flow, prompts, models, the opening message and the capture writers.
"""

import base64
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.language_models import BaseChatModel
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk.tools import ToolRuntime

from tamtree_ai.crew.config import CrewConfig, MemberConfig
from tamtree_ai.crew.events import (
    CapturedLlmCall,
    CrewEventEmitter,
    EventSink,
    capture_payload,
    result_payload,
)
from tamtree_ai.crew.prompt import PromptAssemblyInput, assemble_system_prompt
from tamtree_ai.crew.seams import (
    CHECKPOINTS_KEPT,
    AgentSource,
    FlowSource,
    GuardrailSource,
    ObjectStore,
    ProfileSource,
    SkillStore,
    ThreadStore,
)
from tamtree_ai.crew.segment import _capture_key, _crew_rates, _SegmentInput, _SegmentRun
from tamtree_ai.providers.chat_model import CascadingChatModel
from tamtree_ai.providers.rate_limits import (
    ProviderLimiter,
)
from tamtree_ai.skills.markdown import skill_bodies
from tamtree_ai.tools.runtime import SimulatedToolRuntime

_log = logging.getLogger(__name__)


# Duplicated object-store key shapes (the engine's stores.py owns the
# originals; rule 1 makes engine and ai siblings, so the *format* is
# the contract, not the function).
_DRAFT_DEFINITION_KEY = "ws/{workspace_id}/runs/{run_id}/definition.json"


_TRIGGER_INPUT_KEY = "ws/{workspace_id}/runs/{run_id}/trigger.json"


# At most this many earlier messages a crew test case replays (the last
# ones). A case saved from turn 30 still opens on a bounded prompt.
_HISTORY_CAP = 40


# Nesting: a nested child shares the parent's run row, so its trigger
# payload cannot use the parent's `trigger.json`. Mirrors
# `tamtree_engine.stores.nested_trigger_input_key` — duplicated rather than
# imported because rule 3 keeps this package and the engine apart.
_NESTED_TRIGGER_INPUT_KEY = "ws/{workspace_id}/runs/{run_id}/nested/{step_prefix}trigger.json"


_NO_MESSAGE = (
    "This crew got no message: its input was empty. Give the step before it a"
    " `message` field (a Set Fields step works), or start the run with one."
)


def _has_content(payload: dict[str, Any]) -> bool:
    """Whether a trigger item carries anything for the crew to work on.
    Blank strings, None and empty containers don't; `0` and `False` do."""
    for value in payload.values():
        if value is None or value == [] or value == {}:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        return True
    return False


# Simulate mode: where the run's recorded tool calls accumulate
# (mirrors `tamtree_engine.stores.tool_calls_key` — the eval gateway reads it).
_TOOL_CALLS_KEY = "ws/{workspace_id}/runs/{run_id}/toolcalls.json"


_IMAGE_CONTENT_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


_TEXT_CONTENT_TYPES = frozenset({"text/plain", "text/markdown", "text/csv"})


# Cap the inline-extracted text so one large upload can't blow the context
# window; the crew still gets a named reference beyond it.
_MAX_INLINE_TEXT_CHARS = 20_000


def _attachment_block(att: dict[str, Any], data: bytes | None) -> dict[str, Any]:
    """One attachment → a model content block (pure; `data` is the fetched
    bytes, None when the object could not be loaded). Images on the allowlist
    become a base64 data-URL image block (multimodal); allowlisted text types
    are decoded inline; everything else (and any load/decode miss) degrades to
    a named reference so the crew still knows a file was attached."""
    name = str(att.get("name", "file"))
    content_type = str(att.get("content_type", ""))
    size = int(att.get("size", 0))
    named_ref = (
        f"[Attached file: {name} ({content_type or 'unknown type'}, {size} bytes) — "
        "the visitor uploaded this; its contents are not available inline]"
    )
    if data is None:
        return {"type": "text", "text": named_ref}
    if content_type in _IMAGE_CONTENT_TYPES:
        b64 = base64.b64encode(data).decode("ascii")
        return {"type": "image_url", "image_url": {"url": f"data:{content_type};base64,{b64}"}}
    if content_type in _TEXT_CONTENT_TYPES:
        text = data.decode("utf-8", errors="replace")
        if len(text) > _MAX_INLINE_TEXT_CHARS:
            text = text[:_MAX_INLINE_TEXT_CHARS] + "\n…[truncated]"
        return {"type": "text", "text": f"[Attached file: {name}]\n{text}"}
    return {"type": "text", "text": named_ref}


class _RunnerBase:
    """The runner's state (`CrewSegmentRunner.__init__` sets it) and the
    reads the memory, graph and segment parts share."""

    _registry: PluginRegistry
    _provider_limiter: ProviderLimiter | None
    _provider_rpm: int | None
    _flows: FlowSource
    _models: ProfileSource
    _store: ObjectStore
    _threads: ThreadStore
    _tool_runtime: ToolRuntime | None
    _events: EventSink | None
    _skills: SkillStore | None
    _agents: AgentSource | None
    _guardrails: GuardrailSource | None
    _model_factory: Callable[[dict[str, Any]], BaseChatModel]

    async def _definition(self, run: _SegmentRun) -> FlowDefinition:
        if run.flow_version == 0:
            data = await self._store.get_json(
                _DRAFT_DEFINITION_KEY.format(workspace_id=run.workspace_id, run_id=run.run_id)
            )
            if data is None:
                raise ValueError(f"draft run {run.run_id} has no definition snapshot")
            return FlowDefinition.model_validate(data)
        return await self._flows.load(run.workspace_id, run.flow_id, run.flow_version)

    async def _skill_bodies(self, workspace_id: str, config: CrewConfig) -> list[str]:
        return await self._resolve_skill_bodies(workspace_id, config.skills)

    async def _resolve_skill_bodies(self, workspace_id: str, skills: list[str]) -> list[str]:
        """Resolve pinned skill versions to slot-④ bodies — shared by the lead
        and every member, and with the pipeline Agent step through
        `skill_bodies`, so a skill composes identically wherever it is
        attached."""
        if not skills:
            return []
        if self._skills is None:
            raise ValueError("crew has skills attached but no SkillStore is wired")
        return skill_bodies(list(skills), await self._skills.resolve_skills(workspace_id, skills))

    async def _member_prompt(self, workspace_id: str, member: MemberConfig) -> str:
        """A member's system prompt: policies and persona (slots ①②, CW-MC 2.3),
        its instructions, and any pinned skills in slot-④ order —
        assembled with the same builder as the lead but without the harness
        todo/filesystem sections, since a member runs no such middleware.

        Policies are the governance-critical part: `_resolve_member_prompt_parts`
        has already merged the crew's policies and the workspace's mandatory
        ones into `member.policies`, so a member cannot be a way around text
        that binds the lead. A bare member (no policies, persona or skills)
        still gets its plain instructions, byte for byte as before."""
        base = member.instructions or f"You are {member.name}."
        bodies = await self._resolve_skill_bodies(workspace_id, member.skills)
        if not bodies and not member.policies and not member.persona:
            return base
        return assemble_system_prompt(
            PromptAssemblyInput(
                policies=member.policies,
                persona=member.persona,
                instructions=base,
                skills=bodies,
                include_harness_sections=False,
            )
        )

    async def _model_for(
        self, workspace_id: str, profile_name: str | None, tier: str | None = None
    ) -> BaseChatModel:
        """The lead/member chat model — `_routed_model` without its profile."""
        model, _ = await self._routed_model(workspace_id, profile_name, tier)
        return model

    async def _routed_model(
        self, workspace_id: str, profile_name: str | None, tier: str | None = None
    ) -> tuple[BaseChatModel, dict[str, Any]]:
        """The lead/member chat model **and the profile it primarily routes
        to**. Both come out of one `resolve_route` call because
        needs the pair: a member's usage row carries its own provider/model,
        and resolving the route twice to learn them would double the lookup on
        every segment build. The profile is the primary (first) candidate — a
        cascade that fails over mid-segment is the same flat approximation the
        lead's own row already makes.

        Resolves the ordered route candidates (pin `profile_name` → `tier`
        route → workspace default);
        a single candidate is used directly, an ordered list becomes a
        `CascadingChatModel` that fails over (and, once the judge is wired,
        escalates) across them. The injected `model_factory` builds one model
        per profile — cascade just wraps them.

        The default factory (`get_chat_model` without a shared Router)
        builds a **fresh single-profile Router per call**, so the lead and each
        member get their own Router each segment (no cross-segment
        connection-pool reuse). Sharing a Router per profile is a deferred perf
        optimization only — the cache key would have to include the profile's
        key material (two profiles on the same provider model with different
        keys must not collide), so it is not worth the footgun pre-v1."""
        profiles = await self._models.resolve_route(
            workspace_id, tier=tier, profile_name=profile_name
        )
        if not profiles:
            raise ValueError(f"no model profile {profile_name!r} (or workspace default)")
        models = [self._model_factory(profile) for profile in profiles]
        model = models[0] if len(models) == 1 else CascadingChatModel(models=models)
        return model, profiles[0]

    async def _current_user_message(self, seg: "_SegmentInput", run: _SegmentRun) -> str:
        """This turn's user text for memory recall. Chat runs carry the message
        in `resume_value` (a plain reply or a `{message}` decision) — the only
        runs that have an `end_user_id`; other triggers put it in the
        trigger-input doc, so `_initial_message` is the fallback."""
        value = seg.resume_value
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, dict):
            message = value.get("message")
            if isinstance(message, str) and message.strip():
                return message
        return await self._initial_message(run)

    @staticmethod
    def _resume_attachments(value: Any) -> list[dict[str, Any]]:
        """The attachment refs carried on a chat turn's `resume_value`
        dict (empty for a bare reply or a non-chat trigger)."""
        if isinstance(value, dict):
            atts = value.get("attachments")
            if isinstance(atts, list):
                return [a for a in atts if isinstance(a, dict)]
        return []

    async def _user_content(self, text: str, attachments: list[dict[str, Any]]) -> Any:
        """Build the graph's opening user message content for a chat turn.
        With no attachments this is just the text string (the existing path,
        unchanged). With attachments it becomes a content-block list — the
        text plus one block per upload (image / inline text / named ref),
        fetching each object's bytes here (refs-not-payloads)."""
        if not attachments:
            return text
        blocks: list[dict[str, Any]] = []
        if text:
            blocks.append({"type": "text", "text": text})
        for att in attachments:
            key = str(att.get("key", ""))
            data = await self._store.get_bytes(key) if key else None
            blocks.append(_attachment_block(att, data))
        return blocks or text

    async def _register_member_usage(
        self,
        emitter: CrewEventEmitter,
        member: str,
        profile: dict[str, Any],
        cache: dict[tuple[str, str], dict[str, Any] | None],
    ) -> None:
        """Declare a member's provider/model/rates on the emitter, so its
        usage row prices at its own profile rather than the lead's.

        `cache` is per segment build: members commonly share a profile (they
        all inherit the lead's unless they set one), and pricing is a store
        lookup per distinct `(provider, model)`, not per member."""
        provider = str(profile["provider"])
        model = str(profile["model"])
        key = (provider, model)
        if key not in cache:
            cache[key] = await _crew_rates(self._models, provider, model)
        emitter.register_member(member, provider=provider, model=model, rates=cache[key])

    def _capture_sink(
        self, seg: _SegmentInput, emitter: CrewEventEmitter
    ) -> Callable[[CapturedLlmCall], Awaitable[None]]:
        """Store each model call's prompt and response, and announce it
        on the stream.

        The body goes to the object store under the run's own prefix
        (`ws/{ws}/runs/{run}/llm/…`, `_capture_key`), so the GDPR erase sweep and trace
        retention already cover it with no extra fan-out; only a slim
        `llm_call` event references it. The key is `{scope}{segment_seq}-{n}` rather
        than a random id, so an at-least-once activity retry — which replays
        the segment's calls in the same order — overwrites the same objects
        instead of orphaning a second copy.

        Capture is observability, so a storage failure drops the body and still
        emits the event: the call's model, tokens, cost and duration stay
        visible even when the transcript could not be written.
        """
        call_index = 0

        async def sink(call: CapturedLlmCall) -> None:
            nonlocal call_index
            body, truncated = capture_payload(call)
            key = _capture_key(seg, "llm", str(call_index))
            call_index += 1
            ref: str | None = key
            try:
                await self._store.put_bytes(key, body.encode())
            except Exception:
                _log.warning("llm capture write failed; emitting the call without a body")
                ref = None
            if truncated:
                _log.debug("llm capture truncated to %d bytes", len(body))
            await emitter.on_llm_call(call, payload_ref=ref)

        return sink

    def _result_writer(
        self, seg: _SegmentInput
    ) -> Callable[[str | None, str], Awaitable[str | None]]:
        """Conversation debugging: write a tool result whose trace
        summary was cut, whole, beside the captured model calls — under the
        run's prefix, so the GDPR erase sweep covers it, and keyed on the tool
        call id, so an activity retry overwrites rather than orphans. A write
        failure returns `None` and the `observe` event still goes out."""
        unnamed = 0

        async def write(call_id: str | None, text: str) -> str | None:
            nonlocal unnamed
            name = re.sub(r"[^A-Za-z0-9_-]", "_", call_id or "")
            if not name:
                name = f"n{unnamed}"
                unnamed += 1
            key = _capture_key(seg, "tools", name)
            try:
                await self._store.put_bytes(key, result_payload(text))
            except Exception:
                _log.warning("tool result write failed; emitting the result without it")
                return None
            return key

        return write

    async def _persist_tool_calls(self, run: _SegmentRun, recorder: SimulatedToolRuntime) -> None:
        """Merge this segment's recorded tool calls into the run's
        `toolcalls.json`. Deduped by the deterministic idempotency key,
        so an activity retry that replays the segment never double-records;
        segments run sequentially within a run, so read-modify-write is safe."""
        key = _TOOL_CALLS_KEY.format(workspace_id=run.workspace_id, run_id=run.run_id)
        existing = await self._store.get_json(key)
        calls: list[dict[str, Any]] = list(existing) if isinstance(existing, list) else []
        seen = {call.get("key") for call in calls if isinstance(call, dict) and call.get("key")}
        for record in recorder.calls:
            if record.key is not None and record.key in seen:
                continue
            data = record.model_dump(mode="json")
            if not data.get("retrieved"):
                # Only retrieval tools carry passages; every other call
                # keeps the shape it was recorded in before.
                data.pop("retrieved", None)
            calls.append(data)
        await self._store.put_json(key, calls)

    async def _initial_message(self, run: _SegmentRun) -> str:
        """The opening user message for a run with no chat turn to open on.

        A crew-as-node reads the doc its own node staged under the step prefix,
        never the parent pipeline's `trigger.json` — those are different
        payloads, and the parent's is almost never what the crew was wired to.
        """
        trigger_key = (
            _NESTED_TRIGGER_INPUT_KEY.format(
                workspace_id=run.workspace_id, run_id=run.run_id, step_prefix=run.step_prefix
            )
            if run.step_prefix
            else _TRIGGER_INPUT_KEY.format(workspace_id=run.workspace_id, run_id=run.run_id)
        )
        doc = await self._store.get_json(trigger_key)
        if isinstance(doc, dict):
            payloads: list[dict[str, Any]] = []
            for items in doc.values():
                for item in items if isinstance(items, list) else []:
                    payload = item.get("json") if isinstance(item, dict) else None
                    if isinstance(payload, dict):
                        payloads.append(payload)
            # Every ingress writes this doc, and a Crew step stages its
            # upstream items here, so an all-blank doc is a crew wired to
            # nothing — a bare Manual trigger's `{}`. Answering that with a
            # model's guess spent money on a reply nobody could use; fail
            # before the first call instead. (No doc at all keeps the
            # fallback below: nothing in production starts a crew that way.)
            if not any(_has_content(payload) for payload in payloads):
                raise TamtreeRunError.of("workflow.crew_no_message", _NO_MESSAGE)
            # A crew node is fed a whole port, and dropping every item but the
            # first would lose data silently. Only the nested path fans out:
            # the top-level trigger keeps its long-standing first-item rule.
            if run.step_prefix and len(payloads) > 1:
                return json.dumps(payloads)
            for payload in payloads:
                for field in ("message", "text", "prompt"):
                    if isinstance(payload.get(field), str) and payload[field]:
                        return str(payload[field])
                return json.dumps(payload)
        return "Begin the task."

    async def _trigger_history(self, run: _SegmentRun) -> list[dict[str, str]]:
        """The earlier turns a crew test case
        replays, as `[{role, content}]` under the trigger payload's `history`.

        Read only on a run-scoped synthetic thread (`conversation_id ==
        run_id`: an eval case's child run), never on a real chat or a webhook
        whose payload happens to carry a `history` key — those already have a
        thread, or never asked for one. Roles other than `user`/`assistant`,
        and empty contents, are dropped; only the last `_HISTORY_CAP` turns
        are kept."""
        if run.step_prefix or run.conversation_id != run.run_id:
            return []
        doc = await self._store.get_json(
            _TRIGGER_INPUT_KEY.format(workspace_id=run.workspace_id, run_id=run.run_id)
        )
        main = doc.get("main") if isinstance(doc, dict) else None
        first = main[0] if isinstance(main, list) and main else None
        payload = first.get("json") if isinstance(first, dict) else None
        raw = payload.get("history") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            return []
        turns = [
            {"role": str(turn["role"]), "content": turn["content"]}
            for turn in raw
            if isinstance(turn, dict)
            and turn.get("role") in ("user", "assistant")
            and isinstance(turn.get("content"), str)
            and turn["content"]
        ]
        return turns[-_HISTORY_CAP:]

    async def _prune_thread(self, thread_cfg: dict[str, Any]) -> None:
        """H-5b: a step's thread keeps its last `CHECKPOINTS_KEPT`
        checkpoints, so the store grows with the thread, not with every step
        it ever took. Best-effort: a missed prune is caught up by the next."""
        try:
            await self._threads.prune(
                thread_cfg["configurable"]["thread_id"], keep_last=CHECKPOINTS_KEPT
            )
        except Exception:
            _log.warning("crew thread prune failed", exc_info=True)
