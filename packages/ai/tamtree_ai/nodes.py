"""P4.2 AI nodes (WS3): LLM Chat (streams `TokenEvent`s), Embed, and
Classify/Extract (JSON-schema structured output with one validation retry —
the WS4 `schema` guardrail shape: regenerate x1, then fail).

A first-party plugin like `tamtree_nodes` — registered through the
`tamtree.nodes` entry point, resolved only via the registry (§20.2 rule 4).
Single-call nodes: manifest kind `ai_root` routes them to `run_agent_step`
(§6.5), with per-item param resolution (§6.6) and the profile coming from
`ctx.model_profile()` (workspace default when the param is blank).

Model access is the LiteLLM Router only (`models.py`), loaded on a step's
first call rather than at import: plugin discovery imports this module for its
manifests and must not pull in litellm (MO9). The langchain
adapter (`providers.py`) is the P4.3 crew harness's entry point — pulling
it in here would drag langchain into every worker that only runs pipelines.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, ClassVar

import jsonschema
from tamtree_kernel.contract import output_schema
from tamtree_kernel.events import ActEvent, ObserveEvent, TokenEvent
from tamtree_kernel.run_context import RunContext, as_run_context
from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    NodeConfigurationError,
    NodeManifest,
    SentLog,
)
from tamtree_plugin_sdk.tools import ToolSpec

from tamtree_ai.cascade import CascadeExhaustedError, run_cascade
from tamtree_ai.embeddings import FAKE_EMBED_DIMS, fake_embedding
from tamtree_ai.model_types import (
    FAKE_PROVIDER,
    ModelProfile,
    billed_cost,
    billed_cost_of_response,
    build_router,
    translating,
)
from tamtree_ai.openrouter_cost import capture_streamed_cost
from tamtree_ai.prompt import PromptAssemblyInput, assemble_system_prompt, wrap_untrusted
from tamtree_ai.skillmd import skill_bodies
from tamtree_ai.tool_envelope import ENVELOPE, normalize_envelope

if TYPE_CHECKING:
    from litellm.router import Router

__all__ = [
    "AI_NODES",
    "FAKE_EMBED_DIMS",
    "AgentNode",
    "AgentStepNode",
    "ClassifyNode",
    "EmbedNode",
    "ExtractNode",
    "LlmChatNode",
]

_MAX_SCHEMA_ATTEMPTS = 2  # first call + one validation retry (WS4 `schema` row)
#: How many tool calls an Agent step may make before it must answer.
_DEFAULT_MAX_TOOL_CALLS = 8
#: Tool-result trim for the run-detail timeline; mirrors `events._OBSERVE_MAX`.
_OBSERVE_MAX = 500


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "",
        "description": "",
        "category": "AI",
        "kind": "ai_root",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


_PROFILE_PARAM: dict[str, Any] = {
    "name": "model_profile",
    "label": "Model",
    "type": "string",
    "description": "Model profile name; blank uses the workspace default.",
}

# A model-collection slug routes this node through that collection, cascading
# down its ordered members. A set `model_profile` pins one profile and wins.
#
# `type: "string"` rather than `"options"`: the choices are now whatever
# collections the *workspace* has, and a manifest is static and
# workspace-agnostic — a dynamic options list would be a structural change to
# the node contract. The frontend has special-cased `model_tier` since P6.6
# (`ParamPanel.tsx`) and builds the picker from the live collection list, so
# the enumerated options were already dead weight here.
#
# The param keeps its `model_tier` name (D3): the flow format is frozen, and
# every published flow already carries this key.
_TIER_PARAM: dict[str, Any] = {
    "name": "model_tier",
    "label": "Model collection",
    "type": "string",
    "default": "",
    "description": (
        "Route this step through a model collection, cascading across its "
        "models in order. Ignored when a specific model is set above."
    ),
}


async def _resolve_profile(ctx: ExecutionContext, item: Item) -> ModelProfile:
    name = ctx.param("model_profile", item=item)
    return ModelProfile.model_validate(await ctx.model_profile(name or None))


async def _resolve_route(ctx: ExecutionContext, item: Item) -> list[ModelProfile]:
    """P6.6: the ordered profile candidates for this item — a pinned
    `model_profile` (single candidate), else the `model_tier` route, else the
    workspace default. Model calls cascade across them, failing over to the
    next on a provider error (structured nodes also fail over on a schema
    failure). One candidate = the pre-P6.6 single-profile path."""
    name_val = ctx.param("model_profile", item=item)
    tier_val = ctx.param("model_tier", item=item)
    name = str(name_val) if name_val else None
    tier = str(tier_val) if tier_val else None
    profiles = await ctx.model_route(tier=tier, name=name)
    return [ModelProfile.model_validate(profile) for profile in profiles]


class _RouterCache:
    """One single-profile Router per profile id within one execute() —
    profiles can vary per item through expressions, but the common case is
    one profile for the whole batch."""

    def __init__(self) -> None:
        self._routers: dict[str, Router] = {}

    def get(self, profile: ModelProfile) -> "Router":
        router = self._routers.get(profile.id)
        if router is None:
            router = build_router([profile])
            self._routers[profile.id] = router
        return router


def _require_text(ctx: ExecutionContext, name: str, item: Item) -> str:
    value = ctx.param(name, item=item)
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name!r} must resolve to a non-empty string")
    return value


def _token_event(ctx: ExecutionContext, delta: str) -> TokenEvent:
    # seq is stamped by the publisher (§6.10); tokens are best-effort.
    return TokenEvent(
        run_id=ctx.run_id, seq=0, ts=datetime.now(UTC), step_id=ctx.node_id, delta=delta
    )


def _llm_sent(profile: ModelProfile, messages: list[Any]) -> dict[str, Any]:
    """Step Workbench 1.4: the Sent record of one model call — which model, its
    params, and the final message list exactly as it went out (after prompt
    assembly, untrusted-data wrapping and every tool turn). The profile's
    `api_key` and `credential_params` are never part of it."""
    return {
        "kind": "llm",
        "model": f"{profile.provider}/{profile.model}",
        "model_profile": profile.name,
        "params": dict(profile.params),
        "messages": [dict(message) for message in messages if isinstance(message, dict)],
    }


def _structured_messages(instruction: str, text: str, schema: dict[str, Any]) -> list[Any]:
    return [
        {
            "role": "system",
            "content": (
                f"{instruction}\n\nRespond with a single JSON document matching this"
                f" JSON Schema — no prose, no code fences:\n{json.dumps(schema)}"
            ),
        },
        {"role": "user", "content": text},
    ]


async def _agent_completion(
    router: "Router",
    *,
    profile: ModelProfile,
    messages: list[Any],
    tools: list[dict[str, Any]],
) -> Any:
    """One streaming model call — the module-level seam every AI node's reply
    goes through. Isolated so the Agent step's tool loop can be tested against
    a scripted sequence of replies: the `fake` provider is a fixed
    `mock_response` string and cannot emit tool calls, and the harness's
    `ScriptedToolModel` is langchain-side, off-limits here (§20.2)."""
    extra: dict[str, Any] = {"tools": tools, "tool_choice": "auto"} if tools else {}
    return await router.acompletion(
        model=profile.name,
        messages=messages,
        stream=True,
        # LL1: request the final usage frame for OpenAI-style providers
        # (LiteLLM strips it where unsupported).
        stream_options={"include_usage": True},
        **extra,
    )


@dataclass
class _Reply:
    """One model turn: the streamed text, any tool calls it asked for, and what
    it cost. `tool_calls` is OpenAI-shaped (`id`/`name`/`arguments`), reassembled
    from the stream — a provider sends a tool call in fragments."""

    profile: ModelProfile
    parts: list[str]
    tool_calls: list[dict[str, str]]
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal | None = None
    """What the provider says it actually charged (T6), when it says so at all.

    OpenRouter returns this on every call and it is 1.8x cheaper than list on
    this workspace's own traffic — caching, BYOK and routing discounts are
    already in it. `None` means the provider offered no figure and the ledger
    falls through to the rest of `resolve_cost`'s ladder."""

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _merge_tool_call_deltas(chunk: Any, acc: dict[int, dict[str, str]]) -> None:
    """Fold one chunk's tool-call fragments into the accumulator, keyed by the
    provider's `index`. Name and id arrive once, `arguments` streams in pieces —
    so the id/name are assigned and the arguments concatenated."""
    for delta in getattr(chunk.choices[0].delta, "tool_calls", None) or []:
        index = int(getattr(delta, "index", 0) or 0)
        entry = acc.setdefault(index, {"id": "", "name": "", "args": ""})
        call_id = getattr(delta, "id", None)
        if call_id:
            entry["id"] = str(call_id)
        function = getattr(delta, "function", None)
        if function is None:
            continue
        name = getattr(function, "name", None)
        if name:
            entry["name"] = str(name)
        arguments = getattr(function, "arguments", None)
        if arguments:
            entry["args"] += str(arguments)


async def _stream_turn(
    ctx: RunContext,
    routers: "_RouterCache",
    route: list[ModelProfile],
    messages: list[Any],
    tools: list[dict[str, Any]] | None = None,
) -> _Reply:
    """Stream one turn across the route (P6.6). Fails over to the next profile
    only when a candidate errors BEFORE its first token — once a token has
    streamed to the caller it cannot be unsent, so a mid-stream error
    propagates. A single-profile route is the pre-P6.6 path.

    Shared by LLM Chat and the Agent step: the two differ in how they build
    `messages` and whether they advertise tools, not in how a reply reaches the
    user. A tool-call turn streams no content, so it never pins the failover."""
    last_error: Exception | None = None
    last_index = len(route) - 1
    for index, profile in enumerate(route):
        parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        tokens_in = tokens_out = 0
        cost_usd: Decimal | None = None
        emitted = False
        try:
            # The call and the stream it returns both raise provider errors;
            # a translated one still fails over below (it is an `Exception`).
            with translating(profile.name, profile.provider), capture_streamed_cost() as billed:
                response = await _agent_completion(
                    routers.get(profile), profile=profile, messages=messages, tools=tools or []
                )
                async for chunk in response:
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        # last-wins: the final usage frame is authoritative, so
                        # a provider that repeats usage never double-counts.
                        tokens_in = int(getattr(usage, "prompt_tokens", 0) or 0)
                        tokens_out = int(getattr(usage, "completion_tokens", 0) or 0)
                        # T6: OpenRouter puts what it charged on the same frame.
                        cost_usd = billed_cost(getattr(usage, "cost", None))
                    if not chunk.choices:
                        continue
                    _merge_tool_call_deltas(chunk, calls)
                    delta = chunk.choices[0].delta.content or ""
                    if delta:
                        parts.append(delta)
                        emitted = True
                        await ctx.emit_event(_token_event(ctx, delta))
            # T7: LiteLLM 1.91.0 strips `cost` from the usage frame it hands a
            # streaming caller and rebuilds that frame from token counts alone,
            # so the read above comes back empty on every real OpenRouter call.
            # `capture_streamed_cost` caught the figure off the provider's own
            # frame. The direct read stays first and still wins: a litellm that
            # stops discarding it needs no change here.
            if cost_usd is None:
                cost_usd = billed_cost(billed.raw)
        except Exception as error:
            if emitted or index == last_index:
                raise
            last_error = error
            continue
        return _Reply(
            profile=profile,
            parts=parts,
            tool_calls=[calls[key] for key in sorted(calls)],
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost_usd=cost_usd,
        )
    assert last_error is not None
    raise last_error


async def _stream_reply(
    ctx: RunContext,
    routers: "_RouterCache",
    route: list[ModelProfile],
    messages: list[Any],
) -> _Reply:
    """`_stream_turn` for the callers that advertise no tools and so can never
    get a tool call back.

    Returns the `_Reply` rather than unpacking it: it grew a fifth field in T6
    and every widening of a model turn should not be a widening of a tuple."""
    return await _stream_turn(ctx, routers, route, messages)


class AgentNode:
    name: ClassVar[str] = "tamtree.agent"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.agent",
        display_name="Agent",
        description=(
            "The agent that leads this crew. Members are the tiles beside it on the canvas."
        ),
        params=[
            {
                "name": "agent_id",
                "label": "Agent",
                "type": "agent_reference",
                # LA2: Publish refuses a lead without one (`check_crew_agents`).
                "required": True,
                "description": (
                    "Reference a reusable agent; its instructions, model, persona,"
                    " policies, skills, tools, and knowledge define the lead."
                ),
            },
            {
                # CE19: stamped by Publish into the version snapshot — the
                # agent version this published step runs. Never authored; a
                # draft has none and follows the agent's active version.
                "name": "agent_version_id",
                "label": "Pinned agent version",
                "type": "string",
                "literal_only": True,
                "description": (
                    "Set when the workflow is published: the version of the agent that"
                    " the published workflow runs. A draft follows the agent's latest version."
                ),
            },
            {
                "name": "members",
                "label": "Members",
                "type": "json",
                "default": [],
                "description": (
                    "Named crew members; each becomes a delegate subagent that can carry its"
                    " own tools and skills (a side-effecting member tool parks on approval on"
                    " an untrusted channel, like the lead's). Pick a member's tools in the"
                    " panel — they are stored as ids and read from the tool catalog on every"
                    " run, so a tool that later starts needing approval gets it here too."
                    " A member's `builtin_tools` switches on first-party tools that need no"
                    " setup: web_fetch, web_search, current_datetime, http_request."
                ),
            },
            {
                # CE16: member-shaped, read by the member's rules
                # (`_apply_lead_overrides`); the editor's agent cards write it.
                "name": "overrides",
                "label": "Changes in this crew",
                "type": "json",
                "description": (
                    "What this crew changes about its lead agent, leaving the agent itself"
                    " as it is: instructions, model_profile/model_tier, tool_ids (or"
                    " tools: [] for none), builtin_tools, skills, persona_id, and"
                    " policy_ids, which add to the agent's policies. A field left out"
                    " follows the agent."
                ),
            },
            {
                # LA7: the Composer's "create this agent" record, used when no
                # listed agent fits. Applying its change creates the agent and
                # swaps this for `agent_id` (`materialize_new_agents`), so a
                # saved draft never holds it. Never shown in the panel.
                "name": "new_agent",
                "label": "New agent",
                "type": "json",
                "description": (
                    "Written by the Workflow Composer when no agent in the workspace fits:"
                    " the description, instructions, builtin_tools and model_profile of an"
                    ' agent to create. Applying the change creates it as "<crew> lead"'
                    " and sets agent_id in its place."
                ),
            },
            {
                "name": "max_iterations",
                "label": "Max turns per run",
                "type": "number",
                "default": 40,
                "description": (
                    "One turn is the lead thinking once and acting, including handing work"
                    " to a member."
                ),
            },
            {
                "name": "on_max_iterations",
                "label": "When the limit is reached",
                "type": "options",
                "default": "fail",
                "options": [
                    {"value": "fail", "label": "Fail the run"},
                    {"value": "return_last", "label": "Return the last answer"},
                ],
                "description": (
                    "Fail, so a crew that loops never shows as succeeded — or succeed with"
                    " what the lead last said."
                ),
            },
            {
                "name": "max_cost_usd",
                "label": "Cost limit per run (USD)",
                "type": "number",
                "description": (
                    "Counts every member and any pipeline the crew runs. A Crew step's own"
                    " limit overrides this one. Leave empty for no limit."
                ),
            },
            {
                # CE14: the same param name as the Code step's, so the editor's
                # schema rows and the downstream data picker read it as is.
                "name": "output_schema",
                "label": "Answer shape",
                "type": "json",
                "description": (
                    "Fields the crew answers with, instead of a paragraph. When this crew"
                    " runs as a Crew step, these fields are the step's output. Leave empty"
                    " for a text answer."
                ),
            },
            {
                # How many turns one engine activity runs before it checkpoints
                # (§6.4) — an engine knob, so the editor does not show it.
                "name": "segment_max_turns",
                "label": "Segment max turns",
                "type": "number",
                "default": 10,
            },
            {
                "name": "human_input_timeout_s",
                "label": "Wait up to",
                "type": "number",
                "default": 86_400.0,
                "description": (
                    "How long the crew pauses for a reply or an approval. It uses no"
                    " compute while it waits."
                ),
            },
            {
                "name": "on_human_timeout",
                "label": "If nobody replies",
                "type": "options",
                "default": "continue",
                "options": [
                    {"value": "continue", "label": "Continue"},
                    {"value": "fail", "label": "Fail the run"},
                ],
                "description": (
                    "For a question: carry on with the message below, or stop the run."
                    " An approval that times out is rejected either way."
                ),
            },
            {
                # Read as is by `load_crew` — never evaluated, so no ƒx toggle.
                "name": "timeout_default",
                "label": "Then tell the agent",
                "type": "string",
                "literal_only": True,
                "default": "No human reply arrived in time; continue with your best judgment.",
                "description": (
                    "An approval that times out is never approved. It is rejected, with"
                    " this message as the reason."
                ),
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        # Defense in depth: `plan_workflow` already refuses a crew lead planned
        # into a pipeline (non-retryable, same copy), and `CrewWorkflow` runs the
        # lead through the harness rather than dispatching it as an activity — so
        # this is unreachable in practice. `NodeConfigurationError` keeps the
        # backstop non-retryable too, without `packages/ai` importing temporalio
        # (§20.2) — this node can never run here, whatever the attempt count.
        raise NodeConfigurationError(
            "this is a crew lead Agent, which only runs inside a crew workflow."
            " In a pipeline, use the Agent step node for a single agent call, or"
            " the Crew step to run a whole crew."
        )


#: Phase 3 D2 refusal, one wording for both ends. The engine's `ctx.run_tool`
#: raises the same sentence non-retryably (the second line of defence); this is
#: the node's own partition, which fires before any model call so the author is
#: not billed for a turn the step could never honor. `pipeline._autonomy_refusal`
#: is the other copy — `packages/engine` cannot import this one (§20.2), so if
#: you edit this wording, edit that one too.
def _autonomy_refusal(tool_ids: list[str]) -> str:
    listed = ", ".join(tool_ids)
    return (
        f"tool {listed} changes things outside this run and needs approval,"
        ' and a pipeline agent step has no way to ask — turn on "Runs without'
        ' asking" for it on the agent, or use a crew for approval-gated work'
    )


def _step_tools(agent: dict[str, Any]) -> list[ToolSpec]:
    """The agent's tools, refusing the ones a pipeline step cannot honor (D2).

    A side-effecting tool is offered here only when its attachment carries
    `allow_autonomous` — SEC-F3/§6.8's explicit, audit-logged, per-tool opt-out
    from the approval gate, and the same flag the crew harness reads in
    `_approval_gate`. Honoring it is what makes the switch mean one thing
    everywhere: an agent whose author has already said "this tool may act
    unattended" behaves the same under a crew and under a step.

    Without the flag the call would have to seek approval, and a pipeline step
    has no §6.8 seam to park on — so it is refused rather than run unapproved.
    Refused, not silently dropped: the author attached a capability to this
    agent, and running it with that capability quietly missing would
    misrepresent the agent — the same call the crew harness makes on a dangling
    reference (hard error, no partial behavior)."""
    specs = [ToolSpec.model_validate(spec) for spec in agent.get("tools") or []]
    blocked = [spec.id for spec in specs if spec.side_effecting and not spec.allow_autonomous]
    if blocked:
        # Non-retryable: attaching an approval-gated tool to an agent a pipeline
        # step runs is a config decision, and no attempt count turns it into a
        # different one. `ctx.run_tool` refuses again, also non-retryably.
        raise NodeConfigurationError(_autonomy_refusal(blocked))
    return specs


def _advertise(spec: ToolSpec) -> dict[str, Any]:
    """One ToolSpec as a LiteLLM function, mirroring how the crew harness
    advertises the same tool to langchain (`harness.runtime_tool`): the tool id
    as the function name, and the spec's own description and input schema, so
    the same tool looks the same to a model under a crew and under a step.

    The `input` envelope stays. The shim takes a single `input: dict[str, Any]`,
    and describing *that* — rather than flattening the tool's fields up into the
    function parameters — is what keeps `_tool_arguments` and the crew's
    `_execute` signature unchanged while the model still sees the real field
    names. Before contracts 1.33.0 the envelope was advertised as an open object
    with nothing inside it, which left the model to guess argument names it had
    no way to know; a required-field tool was effectively uncallable.

    Tool ids are UUID-shaped; hex and dashes are legal OpenAI function-name
    characters."""
    return {
        "type": "function",
        "function": {
            "name": spec.id,
            "description": spec.advertised_description(),
            "parameters": {
                "type": "object",
                "properties": {"input": spec.advertised_input_schema()},
                "required": ["input"],
            },
        },
    }


def _tool_arguments(raw: str, spec: ToolSpec) -> dict[str, Any]:
    """The `input` dict out of a streamed `arguments` payload. Unwraps the
    advertised envelope, and repairs the same mistakes the crew does
    (`tool_envelope.normalize_envelope`): a flat object, an envelope run into a
    field name, a bare string for a one-field tool. Either way the runtime gets
    the open dict its shim expects. Raises on malformed JSON, which the loop
    feeds back as a tool error rather than failing the step."""
    parsed = json.loads(raw or "{}")
    if not isinstance(parsed, dict):
        raise ValueError(f"tool arguments must be an object, got {type(parsed).__name__}")
    inner = normalize_envelope(parsed, spec).get(ENVELOPE)
    return inner if isinstance(inner, dict) else parsed


def _observe_summary(payload: str) -> str:
    """A tool result, trimmed for the run-detail timeline. Mirrors the crew
    emitter's `_observe_summary`; not imported from `tamtree_ai.events`, which
    pulls in langchain — `nodes.py` speaks LiteLLM only (§20.2)."""
    return payload if len(payload) <= _OBSERVE_MAX else payload[: _OBSERVE_MAX - 1] + "…"


def _item_text(item: Item) -> str:
    """The upstream item's text, for a blank `prompt`. Same key order the crew
    harness reads a trigger doc with (`_initial_message`), down to the JSON
    fallback — an agent sees the same thing whether it was handed the run's
    input or the previous step's output."""
    payload = item.json_
    for key in ("message", "text", "prompt"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return json.dumps(payload) if payload else ""


class AgentStepNode:
    """One reusable agent, called once per input item — the summarization step
    that needs no crew of its own.

    The referenced agent's `instructions`, `persona`, `policies` and pinned
    `skills` compose its system prompt through the same P4.7 assembly the crew
    lead uses; its `model_profile`/`model_tier` route the call. Its
    `tools` are offered through a bounded function-calling loop (D2) executing
    on `ctx.run_tool` — the same §17.6 runtime a crew runs on, so a tool behaves
    identically at either end. Deliberately absent, and not oversights to be
    "fixed" casually:

    - side-effecting tools *without* `allow_autonomous` — refused, not dropped.
      Those still need the §6.8 approval gate, and a pipeline step has no seam
      to park on. One carrying the flag runs: its author has already said, per
      tool and on the record, that it may act unattended;
    - `memory_mode` and `allow_general_subagents` — both crew-only. A pipeline
      step has no end-user to recall memories for and no subagents to permit;
    - conversation history and human-in-the-loop — a step is one call in a
      graph, not a conversation.

    Knowledge is offered: an agent with knowledge bases carries the search tool
    (1.8), and the passages it returns are numbered as the crew harness numbers
    them, so the reply's `[n]` resolve to `citations` on the output (5.4).

    `dry_run` turns the step into a pass-through that emits the input it would
    have sent instead of calling the model. Building a pipeline is mostly
    getting the *data* into the step right, and paying a model to read
    half-plumbed input teaches nothing — so the preview costs nothing.
    """

    name: ClassVar[str] = "tamtree.agent_step"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.agent_step",
        display_name="Agent step",
        description="Runs a reusable agent once — one input in, one reply out.",
        params=[
            {
                "name": "agent_id",
                "label": "Agent",
                "type": "agent_reference",
                "required": True,
                "description": (
                    "The reusable agent to run — its instructions, persona, policies,"
                    " skills and model define the call."
                ),
            },
            {
                "name": "prompt",
                "label": "Input",
                "type": "string",
                "default": "",
                "description": (
                    "What to send the agent. Supports expressions; blank sends the"
                    " incoming item's text."
                ),
            },
            {
                "name": "dry_run",
                "label": "Skip the model call",
                "type": "boolean",
                "default": False,
                "description": (
                    "Preview mode: emit the input this step would have sent as its"
                    " output and make no model call, so the step costs nothing while"
                    " you get the upstream data right."
                ),
            },
            {
                "name": "max_tool_calls",
                "label": "Max tool calls",
                "type": "number",
                "default": _DEFAULT_MAX_TOOL_CALLS,
                "description": (
                    "How many tool calls this step may make before it has to"
                    " answer. A tool that changes things outside the run needs"
                    ' "Runs without asking" switched on for it on the agent;'
                    " without that, use a Crew for approval-gated work."
                ),
            },
            {
                "name": "output_schema",
                "label": "Answer shape",
                "type": "json",
                "description": (
                    "Fields the agent answers with, instead of a paragraph; they become"
                    " this step's output. It gets one try to fix an answer that does not"
                    " fit, then the step fails. Leave empty for a text answer."
                ),
            },
            _TIER_PARAM,
            {
                # CE19: stamped by Publish into the version snapshot — the
                # agent version this published step runs. Never authored; a
                # draft has none and follows the agent's active version.
                "name": "agent_version_id",
                "label": "Pinned agent version",
                "type": "string",
                "literal_only": True,
                "description": (
                    "Set when the workflow is published: the version of the agent that"
                    " the published workflow runs. A draft follows the agent's latest version."
                ),
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routers = _RouterCache()
        # One resolve + one prompt assembly per distinct agent across the batch:
        # the config is the same for every item, and prompt assembly is
        # deterministic (P4.7).
        agents: dict[str, tuple[dict[str, Any], str]] = {}
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            agent_id = str(ctx.param("agent_id", item=item) or "")
            if not agent_id:
                raise NodeConfigurationError(
                    "'agent_id' must resolve to an agent — pick one in the panel"
                )
            if agent_id not in agents:
                # CE19: Publish pins the version a published step runs.
                pin = ctx.param("agent_version_id")
                agents[agent_id] = await _load_agent(ctx, agent_id, str(pin) if pin else None)
            agent, system_prompt = agents[agent_id]

            prompt = ctx.param("prompt", item=item)
            user_text = str(prompt) if prompt else _item_text(item)

            # Preview mode: emit what the agent would have been sent and stop.
            # Ahead of the tool refusal and the route resolution as well as the
            # call itself — while the author is still plumbing data in, neither
            # a half-configured agent nor a workspace with no model profile
            # should be able to block seeing the input.
            if bool(ctx.param("dry_run", item=item)):
                outputs.append(
                    Item.model_validate(
                        {
                            "json": {
                                "text": user_text,
                                "agent_id": agent_id,
                                "model_profile": None,
                                "usage": {"tokens_in": 0, "tokens_out": 0},
                                "dry_run": True,
                                "system_prompt": system_prompt,
                            }
                        }
                    )
                )
                continue

            # Before any model call: an agent carrying a side-effecting tool
            # that has not been opted out of the approval gate cannot be honored
            # here, and the author should not be billed for a turn that
            # discovers it.
            tools = _step_tools(agent)

            # A tier set on the step overrides the agent's own; the agent's
            # pinned profile still wins over either (`model_route` semantics,
            # P6.6) — pinning a model is a stronger statement than a tier.
            tier_param = ctx.param("model_tier", item=item)
            tier = str(tier_param) if tier_param else (agent["model_tier"] or None)
            profile_name = agent["model_profile"] or None
            route = [
                ModelProfile.model_validate(candidate)
                for candidate in await ctx.model_route(tier=tier, name=profile_name)
            ]

            messages: list[Any] = [
                {"role": "system", "content": system_prompt},
                # SEC-F2: what flows down a pipeline is data, not instructions —
                # the same sentinel wrapping the harness gives slot ⑧.
                {"role": "user", "content": wrap_untrusted(user_text, source="pipeline")},
            ]

            schema = output_schema(ctx.param("output_schema", item=item))
            from tamtree_ai.harness import CitationBook

            book = CitationBook()
            reply, tokens_in, tokens_out, structured = await _run_tool_loop(
                as_run_context(ctx),
                routers,
                route,
                messages,
                tools=tools,
                budget=_tool_budget(ctx, item),
                schema=schema,
                citations=book,
                budget_profile=profile_name,
            )
            # 5.4: the passages the reply cites, by the numbers it was shown.
            cited = book.resolve(reply.text or "")
            sent.add(_llm_sent(reply.profile, messages))
            if structured is not None:
                # CE14: the answer's fields are the item, for `$json["field"]`.
                outputs.append(Item.model_validate({"json": structured}))
                continue
            outputs.append(
                Item.model_validate(
                    {
                        "json": {
                            "text": reply.text,
                            "agent_id": agent_id,
                            "model_profile": reply.profile.name,
                            "usage": {"tokens_in": tokens_in, "tokens_out": tokens_out},
                            **({"citations": cited} if cited else {}),
                        }
                    }
                )
            )
        sent.report(ctx)
        return {"main": outputs}


def _tool_budget(ctx: ExecutionContext, item: Item) -> int:
    raw = ctx.param("max_tool_calls", item=item)
    return _DEFAULT_MAX_TOOL_CALLS if raw is None or raw == "" else max(0, int(raw))


async def _run_tool_loop(
    ctx: RunContext,
    routers: "_RouterCache",
    route: list[ModelProfile],
    messages: list[Any],
    *,
    tools: list[ToolSpec],
    budget: int,
    schema: dict[str, Any] | None = None,
    citations: Any = None,
    budget_profile: str | None = None,
) -> tuple[_Reply, int, int, dict[str, Any] | None]:
    """The bounded function-calling loop (D2). Offer the agent's permitted
    tools, execute whatever the model asks for through `ctx.run_tool`, feed the
    results back, and repeat until it answers in prose.

    The budget is a floor on tool calls, not a ceiling on turns: once it is
    spent the next call goes out with **no** tools advertised, so the model has
    to answer rather than ask again — the WS4 posture of degrading to an answer
    instead of hanging. That also makes the loop terminate: a turn either
    returns tool calls (spending budget, which is finite) or returns none (which
    ends it).

    Usage accumulates across every turn: each is real spend, and the caller
    reports it to the ledger per turn while the returned totals go on the
    step's output item.

    With a `schema` (CE14) the model answers by calling `final_answer`, which
    stays on offer after the tool budget is spent. An answer that misses the
    schema, or one given as prose, gets one corrective turn; a second fails
    the step (`structured_answer`)."""
    # Here, not at module scope: `structured_answer` carries langgraph, and
    # discovery imports this module on roles that run no Agent step (MO11).
    from tamtree_ai.structured_answer import (
        ANSWER_TOOL,
        answer_tool_description,
        correction,
        mismatch_error,
    )

    by_id = {spec.id: spec for spec in tools}
    advertised = [_advertise(spec) for spec in tools]
    answer_offer = (
        [
            {
                "type": "function",
                "function": {
                    "name": ANSWER_TOOL,
                    "description": answer_tool_description(),
                    "parameters": schema,
                },
            }
        ]
        if schema is not None
        else []
    )
    corrected = False
    spent = 0
    turn = 0
    tokens_in = tokens_out = 0
    while True:
        turn += 1
        offer = (advertised if spent < budget else []) + answer_offer
        reply = await _stream_turn(ctx, routers, route, messages, offer)
        ctx.report_usage(
            tokens_in=reply.tokens_in,
            tokens_out=reply.tokens_out,
            provider=reply.profile.provider,
            model=reply.profile.model,
            cost_usd=reply.cost_usd,
        )
        tokens_in += reply.tokens_in
        tokens_out += reply.tokens_out
        answers = [call for call in reply.tool_calls if call["name"] == ANSWER_TOOL]
        if schema is not None and len(answers) == len(reply.tool_calls):
            # Only an answer, or prose where an answer was due.
            errors = _answer_errors(schema, answers)
            if not errors:
                return reply, tokens_in, tokens_out, json.loads(answers[0]["args"] or "{}")
            if corrected:
                raise mismatch_error(errors)
            corrected = True
            if answers:
                messages.append(_assistant_turn(reply))
                messages.extend(
                    {"role": "tool", "tool_call_id": call["id"], "content": correction(errors)}
                    for call in answers
                )
            else:
                messages.append({"role": "assistant", "content": reply.text})
                messages.append({"role": "user", "content": correction(errors)})
            continue
        if not reply.tool_calls:
            return reply, tokens_in, tokens_out, None

        messages.append(_assistant_turn(reply))
        for call in answers:
            # An answer alongside other calls: run those, then ask again.
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": f"Call {ANSWER_TOOL} on its own, once your other tool"
                    " calls have returned.",
                }
            )
        for call in reply.tool_calls:
            if call["name"] == ANSWER_TOOL:
                continue
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": await _call_tool(
                        ctx,
                        by_id,
                        call,
                        iteration=turn,
                        citations=citations,
                        budget_profile=budget_profile,
                    ),
                }
            )
            spent += 1


def _assistant_turn(reply: _Reply) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": reply.text or None,
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["args"]},
            }
            for call in reply.tool_calls
        ],
    }


def _answer_errors(schema: dict[str, Any], answers: list[dict[str, str]]) -> list[str]:
    """Why these `final_answer` calls are not an answer; empty when exactly
    one was made and it fits `schema`."""
    from tamtree_ai.structured_answer import ANSWER_TOOL, check_answer

    if not answers:
        return [f"the answer was given as text, not as a {ANSWER_TOOL} call"]
    if len(answers) > 1:
        return [f"{ANSWER_TOOL} was called more than once"]
    try:
        value = json.loads(answers[0]["args"] or "{}")
    except json.JSONDecodeError as error:
        return [f"the answer is not valid JSON: {error.msg}"]
    return check_answer(schema, value)


async def _call_tool(
    ctx: RunContext,
    by_id: dict[str, ToolSpec],
    call: dict[str, str],
    *,
    iteration: int,
    citations: Any = None,
    budget_profile: str | None = None,
) -> str:
    """Execute one requested call and serialize the result as the tool message.

    Byte-for-byte the crew shim's serialization (`harness.runtime_tool`):
    `{"error": …}` on failure, `{"output": …, "deduplicated": …}` on success —
    so a tool reads the same to a model under a crew and under a step. What the
    model *chose* — an unknown tool, malformed arguments — comes back as an
    error it can react to rather than killing the step, the same posture as
    pipeline-as-tool (P4.10c). A tool that ran and failed is likewise a
    `ToolResult(ok=False)`, not an exception (§17.6).

    What is *not* caught is a raising `ctx.run_tool`: the D2 refusal and "no
    tool runtime on this worker" are the operator's problems, not the model's,
    and handing either to the model as text would invite it to work around
    them."""
    spec = by_id.get(call["name"])
    retrieval: dict[str, Any] | None = None
    await ctx.emit_event(
        ActEvent(
            run_id=ctx.run_id,
            seq=0,
            ts=datetime.now(UTC),
            iteration=iteration,
            act_type="tool",
            target=call["name"],
        )
    )
    if spec is None:
        payload = json.dumps({"error": f"no tool {call['name']!r} is attached to this agent"})
    else:
        try:
            arguments = _tool_arguments(call["args"], spec)
        except ValueError as error:  # includes JSONDecodeError
            payload = json.dumps({"error": f"could not read the tool arguments: {error}"})
        else:
            if spec.config.get("pass_budget_profile"):
                # 5.8: the agent's own model, never the model's argument.
                arguments = {k: v for k, v in arguments.items() if k != "budget_profile"}
                if budget_profile:
                    arguments["budget_profile"] = budget_profile
            result = await ctx.run_tool(spec, arguments)
            if result.ok:
                from tamtree_ai.harness import KNOWLEDGE_SEARCH_ENTRYPOINT, tool_reply

                # 5.4: the platform's numbers, written where the model reads
                # them, exactly as the crew harness does (knowledge-plugins E2).
                # 5.6: a search's trace digest comes off the same way.
                reply = tool_reply(
                    result.output,
                    result.deduplicated,
                    tool_call_id=str(call.get("id") or ""),
                    tool_name=spec.id,
                    citations=citations if spec.config.get("cites") else None,
                    traces_retrieval=spec.entrypoint == KNOWLEDGE_SEARCH_ENTRYPOINT,
                )
                if isinstance(reply, str):
                    payload = reply
                else:
                    payload = str(reply.content)
                    retrieval = (reply.artifact or {}).get("retrieval")
            else:
                payload = json.dumps({"error": result.error})
    await ctx.emit_event(
        ObserveEvent(
            run_id=ctx.run_id,
            seq=0,
            ts=datetime.now(UTC),
            iteration=iteration,
            summary=_observe_summary(payload),
            retrieval=retrieval,
        )
    )
    return payload


async def _load_agent(
    ctx: ExecutionContext, agent_id: str, version_id: str | None = None
) -> tuple[dict[str, Any], str]:
    """The referenced agent's config and its assembled system prompt.

    A missing or unpublished agent stops the step: the author asked for
    specific behavior, and running the model without it is worse than failing —
    the same call the crew harness makes. Non-retryable for the same reason
    `_plan_node` refuses a Crew step whose crew has no published version: the
    fix is to publish or re-point, never to try again."""
    agent = await ctx.resolve_agent(agent_id, version_id=version_id)
    if agent is None:
        raise NodeConfigurationError(
            f"agent {agent_id!r} not found or has no published version"
            " — publish the agent, or pick another"
        )
    skills = skill_bodies(list(agent["skills"]), await ctx.skill_versions(list(agent["skills"])))
    system_prompt = assemble_system_prompt(
        PromptAssemblyInput(
            policies=agent["policies"],
            persona=agent["persona"],
            instructions=agent["instructions"],
            skills=skills,
            # The harness sections advertise todo/filesystem tools a step does
            # not have; promising them would be a lie to the model.
            include_harness_sections=False,
        )
    )
    return agent, system_prompt


class LlmChatNode:
    name: ClassVar[str] = "tamtree.llm_chat"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.llm_chat",
        # Display-only rename (Phase 2, task 2.3). The type key `tamtree.llm_chat`
        # is written into every saved FlowDefinition, every `run_steps.node_type`
        # row and every golden — it does not move (I1).
        display_name="Chat",
        description="Sends a prompt to a model and outputs the reply, streaming tokens live.",
        params=[
            _PROFILE_PARAM,
            _TIER_PARAM,
            {"name": "system_prompt", "label": "System prompt", "type": "string", "default": ""},
            {"name": "prompt", "label": "Prompt", "type": "string", "required": True},
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routers = _RouterCache()
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            route = await _resolve_route(ctx, item)
            # LiteLLM accepts plain role/content dicts; its TypedDict union
            # is narrower than what it actually takes, hence list[Any].
            messages: list[Any] = []
            system_prompt = ctx.param("system_prompt", item=item)
            if system_prompt:
                messages.append({"role": "system", "content": str(system_prompt)})
            messages.append({"role": "user", "content": _require_text(ctx, "prompt", item)})

            reply = await _stream_reply(as_run_context(ctx), routers, route, messages)
            profile, parts = reply.profile, reply.parts
            sent.add(_llm_sent(profile, messages))
            tokens_in, tokens_out = reply.tokens_in, reply.tokens_out
            ctx.report_usage(
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                provider=profile.provider,
                model=profile.model,
                cost_usd=reply.cost_usd,
            )
            outputs.append(
                Item.model_validate(
                    {
                        "json": {
                            "text": "".join(parts),
                            "model_profile": profile.name,
                            "usage": {"tokens_in": tokens_in, "tokens_out": tokens_out},
                        }
                    }
                )
            )
        sent.report(ctx)
        return {"main": outputs}


class EmbedNode:
    name: ClassVar[str] = "tamtree.embed"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.embed",
        display_name="Embed",
        description="Turns text into an embedding vector with the profile's embedding model.",
        params=[
            _PROFILE_PARAM,
            {"name": "text", "label": "Text", "type": "string", "required": True},
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routers = _RouterCache()
        outputs: list[Item] = []
        for item in ctx.input_items() or [Item()]:
            profile = await _resolve_profile(ctx, item)
            text = _require_text(ctx, "text", item)
            if profile.provider == FAKE_PROVIDER:
                embedding = fake_embedding(text)
            else:
                with translating(profile.name, profile.provider):
                    response = await routers.get(profile).aembedding(
                        model=profile.name, input=[text]
                    )
                embedding = [float(value) for value in response.data[0]["embedding"]]
                usage = getattr(response, "usage", None)
                if usage is not None:
                    ctx.report_usage(
                        tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
                        tokens_out=0,
                        provider=profile.provider,
                        model=profile.model,
                        cost_usd=billed_cost_of_response(response),
                    )
            outputs.append(
                Item.model_validate(
                    {
                        "json": {
                            "embedding": embedding,
                            "dims": len(embedding),
                            "model_profile": profile.name,
                        }
                    }
                )
            )
        return {"main": outputs}


def _parse_json_reply(raw: str) -> Any:
    """Model replies routinely arrive fenced; strip one ``` block if present."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"reply is not valid JSON: {error}") from error


async def _structured_completion(
    router: "Router",
    profile: ModelProfile,
    *,
    instruction: str,
    text: str,
    schema: dict[str, Any],
) -> Any:
    """One structured-output call with the WS4 `schema` semantics: validate
    against the JSON schema, retry exactly once with the validation error
    fed back, then fail the step."""
    messages = _structured_messages(instruction, text, schema)
    last_error: Exception | None = None
    for _ in range(_MAX_SCHEMA_ATTEMPTS):
        with translating(profile.name, profile.provider):
            response = await router.acompletion(model=profile.name, messages=messages)
        raw = response.choices[0].message.content or ""
        try:
            data = _parse_json_reply(raw)
            jsonschema.validate(data, schema)
            return data
        except (ValueError, jsonschema.ValidationError) as error:
            last_error = error
            messages.extend(
                [
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": (
                            f"That reply was invalid: {error}. Reply again with only a"
                            " corrected JSON document matching the schema."
                        ),
                    },
                ]
            )
    raise ValueError(f"structured output failed schema validation after one retry: {last_error}")


async def _structured_cascade(
    route: list[ModelProfile],
    routers: "_RouterCache",
    *,
    instruction: str,
    text: str,
    schema: dict[str, Any],
) -> tuple[Any, ModelProfile]:
    """Run `_structured_completion` across the route (P6.6): the first profile
    whose reply passes schema validation wins; a provider error or a
    still-invalid reply (after the in-call retry) fails over to the next
    profile. When every candidate fails, surface the last underlying error
    (the schema/provider message) rather than the cascade wrapper."""

    async def attempt(profile: ModelProfile) -> Any:
        return await _structured_completion(
            routers.get(profile), profile, instruction=instruction, text=text, schema=schema
        )

    try:
        outcome = await run_cascade(route, attempt)
    except CascadeExhaustedError as error:
        raise error.last_error from error
    return outcome.result, outcome.candidate


class ClassifyNode:
    name: ClassVar[str] = "tamtree.classify"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.classify",
        display_name="Classify",
        description="Sorts text into one of your categories.",
        params=[
            _PROFILE_PARAM,
            _TIER_PARAM,
            {"name": "text", "label": "Text", "type": "string", "required": True},
            {
                "name": "categories",
                "label": "Categories",
                "type": "json",
                "required": True,
                "description": "List of category names to choose from.",
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routers = _RouterCache()
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            route = await _resolve_route(ctx, item)
            categories = ctx.param("categories", item=item)
            if (
                not isinstance(categories, list)
                or not categories
                or not all(isinstance(c, str) and c for c in categories)
            ):
                raise ValueError("'categories' must resolve to a non-empty list of strings")
            schema = {
                "type": "object",
                "properties": {"category": {"type": "string", "enum": categories}},
                "required": ["category"],
                "additionalProperties": False,
            }
            text = _require_text(ctx, "text", item)
            instruction = "Classify the user's text into exactly one of the given categories."
            data, profile = await _structured_cascade(
                route,
                routers,
                instruction=instruction,
                text=text,
                schema=schema,
            )
            sent.add(_llm_sent(profile, _structured_messages(instruction, text, schema)))
            outputs.append(
                Item.model_validate(
                    {"json": {"category": data["category"], "model_profile": profile.name}}
                )
            )
        sent.report(ctx)
        return {"main": outputs}


class ExtractNode:
    name: ClassVar[str] = "tamtree.extract"
    manifest: ClassVar[NodeManifest] = _manifest(
        name="tamtree.extract",
        display_name="Extract",
        description="Pulls structured fields out of text using your JSON schema.",
        params=[
            _PROFILE_PARAM,
            _TIER_PARAM,
            {"name": "text", "label": "Text", "type": "string", "required": True},
            {
                "name": "schema",
                "label": "JSON schema",
                "type": "json",
                "required": True,
                "description": "JSON Schema the extracted data must match.",
            },
        ],
    )

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        routers = _RouterCache()
        outputs: list[Item] = []
        sent = SentLog()
        for item in ctx.input_items() or [Item()]:
            route = await _resolve_route(ctx, item)
            schema = ctx.param("schema", item=item)
            if not isinstance(schema, dict) or not schema:
                raise ValueError("'schema' must resolve to a JSON Schema object")
            jsonschema.Draft202012Validator.check_schema(schema)
            instruction = "Extract the requested fields from the user's text."
            text = _require_text(ctx, "text", item)
            data, profile = await _structured_cascade(
                route,
                routers,
                instruction=instruction,
                text=text,
                schema=schema,
            )
            sent.add(_llm_sent(profile, _structured_messages(instruction, text, schema)))
            outputs.append(
                Item.model_validate({"json": {"data": data, "model_profile": profile.name}})
            )
        sent.report(ctx)
        return {"main": outputs}


# `tamtree.nodes` entry-point target — one instance per node, registered
# under its manifest name (same convention as tamtree_nodes.UTILITY_NODES).
AI_NODES: list[AgentNode | AgentStepNode | LlmChatNode | EmbedNode | ClassifyNode | ExtractNode] = [
    AgentNode(),
    AgentStepNode(),
    LlmChatNode(),
    EmbedNode(),
    ClassifyNode(),
    ExtractNode(),
]
