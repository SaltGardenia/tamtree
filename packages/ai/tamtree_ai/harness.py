"""§5.1 harness composition — the ONE seam that builds the deepagents
middleware stack from crew config, and the `run_crew_segment` body behind
the engine's `SegmentRunner` dict seam (§6.4).

Adopted (§5.1): todo-list middleware, filesystem middleware over
`ObjectStoreBackend`, summarization middleware, subagent middleware with
crew members as **named** subagents (`delegate_to_agent` = the harness
`task` tool constrained to that list; ad-hoc general-purpose subagents are
off unless the crew opts in), HiL middleware (side-effecting tool
approval) plus a `request_human_input` interrupt tool. Built here: model
access through the `providers.py` adapter only, tool execution through
`ToolRuntime` shims (idempotency key `"{run_id}:{turn}:{tool_call_id}"`),
durability through `TenantCheckpointer` (§10.3 — checkpoint per superstep,
so a retried segment resumes instead of re-spending, §6.4.1).

Crew members are full configured subagents (CW3): each carries its own
`tools` and `skills`, materialized through the same `ToolRuntime`/`SkillStore`
seams as the lead, and a member's side-effecting tool parks on the same §6.8
approval gate on an untrusted channel. Members are **depth-1**: they receive
no `SubAgentMiddleware`, so a member cannot itself delegate (deeper
composition goes through crew-as-node / pipeline-as-tool, `MAX_NESTING_DEPTH`).

Fan-out (CW4, verified P10.14): when the lead emits several `task` calls in
one turn, LangGraph's ToolNode runs them **concurrently** (overlapping
wall-clock). A member or tool that raises is answered with an error result
for the lead (`tool_failures.ToolFailureMiddleware`, answer delivery R2), so
its siblings finish instead of being cancelled with the segment. A cancel or
a worker going away still ends the segment, which then retries under the
§6.4.1 exactly-once contract, and a member that was mid-run resumes from its
own checkpoints (S0).

Member attribution + spend (CW5/LL5): the segment streams with
`stream_mode="updates"` (interrupt-safe), under which a subagent runs entirely
inside the `tools` node and its **internal** messages never surface to the
parent stream. What the stream itself attributes: the delegation (`act` with
`act_type="delegate"`, `target=member`) and the member's **returned result**
(the `task` ToolMessage → an `observe` stamped with `member`, CW5).

A member's own steps stream as of CE1, without `subgraphs=True` (which would
rewrite this interrupt/budget/exactly-once loop): `MemberEventMiddleware`
(`member_events.py`) sits outermost in each member's stack and reports its
think / act / observe, stamped with `member` and the `delegation_id` of the
lead's `task` call, which `DelegationScopeMiddleware` in the lead's stack
scopes. They never count as turns. A member's token deltas are dropped rather
than streamed unattributed as the lead's (D3).

Member **spend**, however, is metered as of T4, and not through the stream:
`MemberUsageMiddleware` (`usage_middleware.py`) sits innermost in each
member's own middleware stack, so it wraps the member's model call from inside
the subagent where the stream cannot reach. Each member that ran returns its
own `crew.usage` step, keyed `crew-usage:{segment_seq}:{member}` and priced at
that member's own profile; the lead's `crew-usage:{segment_seq}` row carries
the lead's spend alone. The two sets are disjoint and may be summed. Before
T4 a crew's member tokens were not mis-attributed — they were lost.

Nothing outside `packages/ai` imports deepagents/langchain (§20.2 rule 3);
the engine reaches this through `RuntimeContext.crew`. The LangGraph
stream -> §17.4 `RunEvent` adapter lands at P4.6.
"""

import base64
import json
import logging
import os
import re
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Protocol, runtime_checkable

from deepagents.middleware import (
    FilesystemMiddleware,
    SubAgentMiddleware,
    SummarizationMiddleware,
)
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT, SubAgent
from deepagents.middleware.summarization import compute_summarization_defaults
from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    InterruptOnConfig,
    TodoListMiddleware,
)
from langchain.agents.middleware.types import AgentMiddleware
from langchain.tools import InjectedState
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field, create_model
from pydantic.json_schema import WithJsonSchema
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.contract import answer_text
from tamtree_kernel.errors import TamtreeRunError, unresolvable_agent
from tamtree_kernel.guardrails import (
    GuardrailDecision,
    GuardrailEventRecord,
    GuardrailRule,
    GuardrailRunner,
)
from tamtree_kernel.ids import uuid7
from tamtree_kernel.pricing import catalog_rates, resolve_cost
from tamtree_kernel.tools import accepts_binary_store
from tamtree_plugin_sdk.extensions import MemoryRecord, TextRecallable
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import ToolLimits, ToolRuntime, ToolSpec

from tamtree_ai.builtin_tools import (
    BUILTIN_TOOLS,
    BuiltinToolEntry,
    unavailable_note,
    with_builtin_tools,
)
from tamtree_ai.call_ids import UniqueToolCallIdsMiddleware
from tamtree_ai.code_run import (
    CODE_RUN,
    CODE_RUN_ENTRYPOINT,
    always_gate,
    code_run_tool,
    code_run_view,
)
from tamtree_ai.delegate import delegate_call_view, parking_task_tool
from tamtree_ai.embeddings import embed_texts
from tamtree_ai.events import (
    CapturedLlmCall,
    CrewEventEmitter,
    Delegation,
    EventSink,
    capture_payload,
    fresh_updates,
    map_stream_chunk,
    reset_activity_hook,
    reset_capture_sink,
    reset_delegation,
    reset_provider_retries,
    reset_result_writer,
    reset_token_sink,
    result_payload,
    set_activity_hook,
    set_capture_sink,
    set_delegation,
    set_provider_retries,
    set_result_writer,
    set_token_sink,
)
from tamtree_ai.fsbackend import ObjectStoreBackend, crew_fs_key, crew_member_fs_key
from tamtree_ai.guardrail_middleware import GuardrailMiddleware
from tamtree_ai.interrupted_calls import InterruptedCallsMiddleware
from tamtree_ai.knowledge_tool import KNOWLEDGE_TOOL_ID, with_knowledge
from tamtree_ai.last_step import LastStepMiddleware, forbids_tools_by_choice
from tamtree_ai.member_events import DelegationScopeMiddleware, MemberEventMiddleware
from tamtree_ai.models import ModelProfile
from tamtree_ai.progress import ProgressMiddleware, heartbeating
from tamtree_ai.prompt import ContextBudgeter, PromptAssemblyInput, assemble_system_prompt
from tamtree_ai.providers import CascadingChatModel, get_chat_model
from tamtree_ai.rate_limits import (
    ProviderLimiter,
    reset_provider_limiter,
    set_provider_limiter,
)
from tamtree_ai.reflection import ReflectionCadenceMiddleware, think_tool
from tamtree_ai.skillmd import skill_bodies
from tamtree_ai.structured_answer import (
    StructuredAnswerMiddleware,
    output_schema,
    structured_answer,
)
from tamtree_ai.tool_arguments import ToolArgumentsMiddleware
from tamtree_ai.tool_failures import ToolFailureMiddleware
from tamtree_ai.tool_runtime import SimulatedToolRuntime
from tamtree_ai.untrusted import (
    UntrustedContentMiddleware,
    UntrustedLedger,
    egress_gate,
    untrusted_gate,
)
from tamtree_ai.usage_middleware import (
    CostReservationMiddleware,
    MemberUsageMiddleware,
    Reserve,
    SummaryMeter,
    output_allowance,
)

__all__ = [
    "CrewConfig",
    "CrewSegmentRunner",
    "GuardrailSource",
    "MemberConfig",
    "crew_config_from_flow",
    "request_human_input",
    "run_pipeline",
    "runtime_tool",
]

_AI_ROOT_KIND = "ai_root"

# Duplicated object-store key shapes (the engine's stores.py owns the
# originals; §20.2 rule 1 makes engine and ai siblings, so the *format* is
# the contract, not the function).
_DRAFT_DEFINITION_KEY = "ws/{workspace_id}/runs/{run_id}/definition.json"
_TRIGGER_INPUT_KEY = "ws/{workspace_id}/runs/{run_id}/trigger.json"
# H1: at most this many earlier messages a crew test case replays (the last
# ones). A case saved from turn 30 still opens on a bounded prompt.
_HISTORY_CAP = 40
# P4.10 nesting: a nested child shares the parent's run row, so its trigger
# payload cannot use the parent's `trigger.json`. Mirrors
# `tamtree_engine.stores.nested_trigger_input_key` — duplicated rather than
# imported because §20.2 rule 3 keeps this package and the engine apart.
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


# P7.4 simulate mode: where the run's recorded tool calls accumulate
# (mirrors `tamtree_engine.stores.tool_calls_key` — the eval gateway reads it).
_TOOL_CALLS_KEY = "ws/{workspace_id}/runs/{run_id}/toolcalls.json"

_log = logging.getLogger(__name__)

# P6.4 per-end-user memory. The store is resolved by name through the plugin
# registry (never a concrete import — §20.2 rule 4); the embedding profile is
# the workspace default model profile (there is no dedicated memory-embed
# profile in v1 — a known gap), and both recall and extraction degrade to a
# no-op on any failure so memory never breaks a run.
_MEMORY_STORE = "pgvector"


def _memory_store_name() -> str:
    """The deployment's memory store: `TAMTREE_MEMORY_STORE`, else pgvector —
    the variable the API's `memorystores.configured_store_name` reads too."""
    return os.environ.get("TAMTREE_MEMORY_STORE", "").strip() or _MEMORY_STORE


# P6.5 memory_mode gate: block-⑤ recall and post-conversation extraction run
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


# -- seams (structural twins of the engine protocols) -----------------------


@runtime_checkable
class ObjectStore(Protocol):
    async def put_json(self, key: str, value: Any) -> None: ...

    async def get_json(self, key: str) -> Any | None: ...

    # P8.7: chat attachment bytes (uploads) the harness fetches at segment build.
    async def get_bytes(self, key: str) -> bytes | None: ...

    # P14 T6: a tool that produced binary output writes it here (refs, never
    # bytes, ride back through the segment result — §6.2).
    async def put_bytes(self, key: str, data: bytes) -> None: ...


@runtime_checkable
class FlowSource(Protocol):
    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition: ...


@runtime_checkable
class ProfileSource(Protocol):
    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None: ...

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """P6.6: the ordered model-profile candidates for one model call
        (cascade). Pin (`profile_name`) → tier route → workspace default;
        empty only when an explicit pin does not resolve."""
        ...

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        """P4.9: `{"input_per_1k": Decimal, "output_per_1k": Decimal}` from
        the price book — None leaves segment cost at 0."""
        ...


@runtime_checkable
class SkillStore(Protocol):
    """Resolves pinned `skill_version_id`s to their stored versions (P4.8).
    Each dict carries `id`, `name`, `content_md`, `scan_status`."""

    async def resolve_skills(
        self, workspace_id: str, skill_version_ids: list[str]
    ) -> list[dict[str, Any]]: ...


@runtime_checkable
class AgentSource(Protocol):
    """Resolves a standalone agent's active version into a `CrewConfig`-shaped
    dict (P-AGENTS): `instructions`, `model_profile` (name), `persona`
    (content_md), `policies` (list[content_md]), `allow_general_subagents`,
    `tools` (ToolSpec-shaped dicts), `skills` (skill_version_ids in attach
    order). `members` is not included — crew composition stays per-flow.
    Returns None if the agent or its active version is gone.

    CE19: `version_id` is a published flow's pin; the resolver reads that
    version, falling back to the active one when the pin is not this agent's."""

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None: ...

    async def resolve_tools(self, workspace_id: str, tool_ids: list[str]) -> list[dict[str, Any]]:
        """CW-MC 1.2: resolve catalog tool ids to `ToolSpec`-shaped dicts in
        the given order, so a crew member's `tool_ids` are materialized from
        the catalog at build time (not from stale copies frozen in flow JSON).
        This is what keeps the §6.8 approval gate honest: `side_effecting` is
        read from the live `tools` row on every build. Ids with no catalog row
        in this workspace are skipped, never raised — the editor lint is the
        authoring-time guard."""
        ...

    async def resolve_prompt_parts(
        self, workspace_id: str, persona_ids: list[str], policy_ids: list[str]
    ) -> dict[str, Any]:
        """CW-MC 2.3: resolve persona/policy ids to their active versions'
        markdown, for crew members' prompt slots ①②. Returns
        `{"personas": {id: content}, "policies": {id: content},
        "mandatory": [content, ...]}`.

        `mandatory` is every P7.2 mandatory policy in the workspace, returned
        unconditionally — it is what a member is bound by whether or not it
        attached anything, and it is the reason this is called even for a crew
        whose members reference nothing. Unknown ids are simply absent from the
        maps (the "skip unknown" contract of `resolve_tools`)."""
        ...


@runtime_checkable
class ThreadStore(Protocol):
    """What the runner needs from `TenantCheckpointer` (§10.3): the saver
    for graph compilation, tenant-derived thread configs, and the per-thread
    erase the GDPR sweep calls (P6.8)."""

    @property
    def saver(self) -> Any: ...

    def config_for(self, workspace_id: str, conversation_id: str) -> dict[str, Any]: ...

    async def erase_conversation(self, workspace_id: str, conversation_id: str) -> None: ...

    async def prune(self, thread_key: str, keep_last: int = 20) -> None: ...


#: Crew step mode H-5b (ADR L10): checkpoints a thread keeps after each
#: step. Only the latest is ever read (resume, and R1's retry, which resumes
#: the failed turn from it); a one-call step writes about five (S0), so this
#: is the last two steps', kept as a margin.
CHECKPOINTS_KEPT = 10


@runtime_checkable
class GuardrailSource(Protocol):
    """P7.1 WS4 seam for the crew's inline guardrail tier: the workspace's
    rule overrides, the judge callable (from `guardrail_model_profile`), and
    the append-only `guardrail_events` writer. Structurally the same server
    gateway object the engine's `GuardrailGateway` sees — declared here so
    the ai package never imports the engine (§20.2 rule 1)."""

    async def rules(
        self, workspace_id: str, *, agent_version_id: str | None = None
    ) -> list[GuardrailRule]: ...

    async def judge(
        self, workspace_id: str, *, run_id: str | None = None, step_id: str | None = None
    ) -> Any | None: ...

    async def record_event(self, record: GuardrailEventRecord) -> None: ...


# -- crew config -------------------------------------------------------------


class MemberConfig(BaseModel):
    """One named crew member -> one named subagent (§5.1)."""

    name: str
    description: str = ""
    instructions: str = ""
    model_profile: str | None = None
    model_tier: str | None = None  # P6.6: route this member's model (cascade)
    # CW3 slice 1: a member is a full configured subagent, not a model-only
    # persona — same `tools`/`skills` types the lead's `CrewConfig` carries.
    # Materialized through the identical `ToolRuntime`/`SkillStore` seams; a
    # member's side-effecting tool parks on approval on an untrusted channel
    # exactly like the lead's (§6.8). Members stay depth-1 (no subagent
    # middleware) so they cannot re-delegate.
    #
    # CW-MC 1.2: `tool_ids` is the catalog-authoritative path (what the UI
    # authors). When present it WINS — the ids are resolved to `ToolSpec`s from
    # the live catalog at build (`crew_config_from_flow`), and any legacy
    # `tools` dicts on the same member are ignored. Members with only `tools`
    # dicts (pre-CW-MC flows) keep working unchanged. `skills` already matches
    # the agent shape (skill_version_id list) — no id/spec split needed.
    tool_ids: list[str] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    # CE4: switched-on first-party built-ins (`web_fetch`, …), bound as native
    # specs at graph build beside `tools` (`with_builtin_tools`).
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    # CW-MC 2.2: a member may *reference* a published workspace agent instead of
    # spelling itself out — build "Billing Specialist" once, drop it into any
    # crew. The agent's active version supplies every field below that this
    # member does not set itself; `name`/`description` always come from the
    # member entry, because the lead addresses members by member name.
    # Members stay depth-1 (CW10): a referenced agent's
    # `allow_general_subagents` and `memory_mode` are deliberately IGNORED — a
    # member cannot re-delegate or own a memory identity.
    agent_id: str | None = None
    # CE19: set by Publish — the version of `agent_id` this published flow runs.
    # A draft has none and follows the agent's active version.
    agent_version_id: str | None = None
    # CW-MC 2.3: prompt-assembly slots ①② for members, authored as ids and
    # resolved to content at build (the `tool_ids` pattern). `persona`/`policies`
    # hold the resolved content and may also be set directly (inline/test path).
    persona_id: str | None = None
    policy_ids: list[str] = Field(default_factory=list)
    persona: str = ""
    policies: list[str] = Field(default_factory=list)
    # Knowledge indexing 1.8: the referenced agent's attached knowledge bases
    # (`{id, name, description}`), always taken from the agent — a member cannot
    # set or blank them. The knowledge tool and its line are rebuilt from these
    # after every override (`_apply_knowledge`).
    knowledge_bases: list[dict[str, str]] = Field(default_factory=list)


class CrewConfig(BaseModel):
    """Harness-shaped crew config from the Agent root node's params (the
    loop-control knobs stay engine-side in `CrewSpec`)."""

    instructions: str = "You are the lead agent of this crew."
    model_profile: str | None = None  # None = workspace default
    # P6.6: `fast|balanced|deep` routes the lead through the workspace routing
    # rule (cascade); None = no routing. An explicit `model_profile` wins.
    model_tier: str | None = None
    members: list[MemberConfig] = Field(default_factory=list)
    # §5.1: ad-hoc general-purpose subagents are off by default.
    allow_general_subagents: bool = False
    tools: list[ToolSpec] = Field(default_factory=list)
    # CE4: the lead's switched-on built-ins; see `MemberConfig.builtin_tools`.
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    # P4.7 prompt assembly slots ①② (full DB attach lands with agents tables).
    persona: str = ""
    policies: list[str] = Field(default_factory=list)
    # P4.8 slot ④: pinned `skill_version_id`s in attachment order, resolved
    # through the `SkillStore` seam at graph build (D6).
    skills: list[str] = Field(default_factory=list)
    # P6.5: gates slot-⑤ recall and post-conversation extraction (slot ⑤/⑦
    # gate) — long-term memory is on for "summary"/"long_term" only.
    memory_mode: str = "long_term"
    context_budgeter: ContextBudgeter | None = None
    # CE14: the Agent root's `output_schema` — the lead answers with an object
    # of this shape (`structured_answer`). A Crew step's own schema wins.
    output_schema: dict[str, Any] | str | None = None
    # Knowledge indexing 1.8: the lead agent's attached knowledge bases, from
    # the resolver. Only the agent-reference path sets them; see `MemberConfig`.
    knowledge_bases: list[dict[str, str]] = Field(default_factory=list)


async def crew_config_from_flow(
    definition: FlowDefinition,
    registry: PluginRegistry,
    *,
    agents: "AgentSource | None" = None,
    workspace_id: str | None = None,
) -> CrewConfig:
    """The crew's Agent root node (manifest kind `ai_root`) supplies the harness
    config — same discovery rule as the engine's `load_crew`. When the node sets
    `agent_id`, the config is loaded from that standalone agent through the
    `AgentSource` seam (P-AGENTS); `members` still comes from the node, because
    crew composition is per-flow (decision 1). Otherwise the node's own params
    carry the config (legacy inline path)."""
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    for node in definition.nodes:
        manifest = manifests.get(node.type)
        if manifest is None or manifest.kind != _AI_ROOT_KIND:
            continue
        agent_id = node.params.get("agent_id")
        if agent_id:
            if agents is None or workspace_id is None:
                raise ValueError("crew references an agent but no AgentSource is wired")
            resolved = await agents.resolve_agent(
                workspace_id, str(agent_id), version_id=_pin(node.params)
            )
            if resolved is None:
                raise unresolvable_agent(str(agent_id), node_id=node.id)
            data = dict(resolved)
            data["members"] = node.params.get("members", [])  # per-flow (decision 1)
            # CE14: the answer's shape is the flow's, like its members.
            data["output_schema"] = node.params.get("output_schema")
            config = _crew_config(data)
        else:
            # Knowledge comes from an agent's attachments, never from a node's
            # own params: an inline crew has no agent to have attached any.
            config = _crew_config({k: v for k, v in node.params.items() if k != "knowledge_bases"})
        # CE16: the lead's own changes go first, because every member's
        # policies are merged with the lead's below.
        await _apply_lead_overrides(
            config, node.params.get("overrides"), agents=agents, workspace_id=workspace_id
        )
        # Order matters: a referenced agent supplies a member's baseline first,
        # then the member's own `tool_ids` are resolved over it, then prompt
        # slots are composed from whatever survived.
        await _resolve_member_agents(config, agents=agents, workspace_id=workspace_id)
        await _resolve_member_tool_ids(config, agents=agents, workspace_id=workspace_id)
        await _resolve_member_prompt_parts(config, agents=agents, workspace_id=workspace_id)
        # Last, so no override above can take the knowledge away (1.8).
        _apply_knowledge(config)
        return config
    raise ValueError("crew flow has no Agent root node")


def _apply_knowledge(config: CrewConfig) -> None:
    """Knowledge indexing 1.8: give the lead and every member whose agent has
    knowledge bases the `knowledge_search` tool and its citation line, after all
    overrides. The resolver bakes both into the agent's `tools` and
    `instructions`, so an override of either (`tools: []`, a `tool_ids` list, a
    new `instructions`) used to drop the knowledge silently. Idempotent: the
    baked copy is replaced, never doubled. Mutates in place."""
    targets: list[CrewConfig | MemberConfig] = [config, *config.members]
    for target in targets:
        if not target.knowledge_bases:
            continue
        if isinstance(target, MemberConfig) and not target.agent_id:
            # Only an agent attaches knowledge; a member spelled out inline in
            # the flow JSON gets none, whatever that JSON says.
            continue
        tools, target.instructions = with_knowledge([], target.instructions, target.knowledge_bases)
        target.tools = [
            *(spec for spec in target.tools if spec.id != KNOWLEDGE_TOOL_ID),
            *(ToolSpec.model_validate(spec) for spec in tools),
        ]


# Fields a referenced agent supplies to a member that did not set them itself.
# `name`/`description` are excluded on purpose (the lead addresses members by
# member name), as are `allow_general_subagents`/`memory_mode` — members are
# depth-1 and own no memory identity (CW10).
_AGENT_INHERITED_FIELDS = (
    "instructions",
    "model_profile",
    "model_tier",
    "persona",
    "policies",
    "skills",
    "tools",
    "builtin_tools",
)


def _pin(params: dict[str, Any]) -> str | None:
    """The `agent_version_id` Publish stamped beside an `agent_id` (CE19)."""
    value = params.get("agent_version_id")
    return value if isinstance(value, str) and value else None


def _member_ref(member: MemberConfig) -> tuple[str, str | None]:
    return str(member.agent_id), member.agent_version_id or None


def _inherit_from(target: BaseModel, base: dict[str, Any], explicit: set[str]) -> None:
    """Copy each `_AGENT_INHERITED_FIELDS` value from `base` onto `target`
    unless `explicit` names it. Shared by members and the lead (CE16)."""
    for field in _AGENT_INHERITED_FIELDS:
        if field in explicit or field not in base:
            continue
        value = base[field]
        if field == "tools":
            value = [ToolSpec.model_validate(spec) for spec in value]
        elif field == "builtin_tools":
            value = [BuiltinToolEntry.model_validate(entry) for entry in value]
        setattr(target, field, value)


async def _apply_lead_overrides(
    config: CrewConfig,
    raw: object,
    *,
    agents: "AgentSource | None",
    workspace_id: str | None,
) -> None:
    """CE16: the lead's `overrides` param — what this crew changes about its
    lead agent. Mutates in place.

    It is a member-shaped record read by the member's rules exactly, so one
    editor writes both:
    - each `_AGENT_INHERITED_FIELDS` key that is present wins, a blank included;
    - a non-empty `tool_ids` replaces the tools from the catalog
      (`tools: []` is "none");
    - a non-empty `persona_id` replaces the voice;
    - `policy_ids` only ever add to the agent's policies, never replace them
      (`POLICIES_ARE_ADDITIVE` in the editor).

    `policies` itself is never taken from here. `allow_general_subagents`,
    `memory_mode` and knowledge stay the agent's: knowledge is not a field here
    at all, and `_apply_knowledge` puts the agent's knowledge tool and citation
    line back after these overrides replace `tools` or `instructions`. One param
    rather than flat keys, because a flow from before the agent reference can
    still carry inline `instructions`/`tools` keys on this node that were never
    meant to apply beside an `agent_id`."""
    if not isinstance(raw, dict) or not raw:
        return
    own = MemberConfig.model_validate({**raw, "name": "lead"})
    explicit = own.model_fields_set - {"policies"}
    for field in _AGENT_INHERITED_FIELDS:
        if field in explicit:
            setattr(config, field, getattr(own, field))

    if not (own.tool_ids or own.persona_id or own.policy_ids):
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew lead overrides reference ids but no AgentSource is wired")

    if own.tool_ids:
        resolved = await agents.resolve_tools(workspace_id, list(dict.fromkeys(own.tool_ids)))
        config.tools = _specs_in_order(own.tool_ids, resolved, who="crew lead")

    if own.persona_id or own.policy_ids:
        parts = await agents.resolve_prompt_parts(
            workspace_id,
            [str(own.persona_id)] if own.persona_id else [],
            list(dict.fromkeys(own.policy_ids)),
        )
        if own.persona_id:
            content = (parts.get("personas") or {}).get(str(own.persona_id))
            if content:
                config.persona = content
            else:
                _log.warning(
                    "crew lead references a persona that no longer exists (skipped): %s",
                    own.persona_id,
                )
        found = parts.get("policies") or {}
        added = [found[str(pid)] for pid in own.policy_ids if found.get(str(pid))]
        config.policies = _merge_policies(config.policies, added)


def _specs_in_order(
    tool_ids: list[str], resolved: list[dict[str, Any]], *, who: str
) -> list[ToolSpec]:
    """`tool_ids` as `ToolSpec`s in authoring order from a `resolve_tools`
    answer: case-insensitive match, one spec per tool, missing ids dropped
    with a warning naming `who`."""
    by_id = {spec["id"].casefold(): ToolSpec.model_validate(spec) for spec in resolved}
    specs: list[ToolSpec] = []
    missing: list[str] = []
    for tid in tool_ids:
        spec = by_id.get(str(tid).casefold())
        if spec is None:
            missing.append(tid)
        elif spec not in specs:  # a duplicated id binds the tool once
            specs.append(spec)
    if missing:
        _log.warning(
            "%s references tools not in the catalog (skipped): %s", who, ", ".join(missing)
        )
    return specs


async def _resolve_member_agents(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """CW-MC 2.2: for each member carrying `agent_id`, load that agent's active
    version and use it as the member's baseline; fields the member set itself
    win, field by field. Mutates in place.

    Precedence is by *explicitly set* keys (`model_fields_set`), not truthiness:
    a member that deliberately blanks a field must not silently inherit the
    agent's value back. `name`/`description` always stay the member's.

    Versioning (P9.1): this reads the **active** version, so a member's behavior
    changes when the referenced agent is published — never on a draft edit.

    Same failure style as the lead's `agent_id` path: an agent that is gone (or
    has no published version) is a hard error, because the author asked for
    specific behavior and silently running without it would be worse than
    stopping. Unlike a dangling tool id, there is no partial behavior to fall
    back to. It raises `resource.agent_unresolvable` (T4.2) rather than a bare
    `ValueError` — the boundary classified the latter `platform.unexpected` and
    handed the author "an internal error occurred, not caused by your workflow
    configuration" for a reference only they can fix."""
    needs = [member for member in config.members if member.agent_id]
    if not needs:
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew member references an agent but no AgentSource is wired")

    # One resolve per distinct agent version, not per member: the same agent
    # dropped in twice is one lookup.
    wanted = list(dict.fromkeys(_member_ref(member) for member in needs))
    resolved: dict[tuple[str, str | None], dict[str, Any]] = {}
    for agent_id, version_id in wanted:
        found = await agents.resolve_agent(workspace_id, agent_id, version_id=version_id)
        if found is None:
            raise unresolvable_agent(agent_id)
        resolved[(agent_id, version_id)] = found

    for member in needs:
        base = resolved[_member_ref(member)]
        _inherit_from(member, base, member.model_fields_set)
        # Never the member's to override: what it can search is what its agent
        # has attached (1.8).
        member.knowledge_bases = list(base.get("knowledge_bases") or [])


async def _resolve_member_prompt_parts(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """CW-MC 2.3: compose each member's prompt slots ①② — persona and policies.

    Two things happen here, and the second is a governance fix rather than a
    feature. Members author persona/policies by id, resolved to content through
    the seam. And **every member is bound by the crew's policies plus the
    workspace's P7.2 mandatory policies**, which previously reached the lead
    only: a member's system prompt was its instructions and skills, nothing
    else. Since a member holds tools and can take side-effecting actions,
    delegating to one was a way around policy text that binds the lead — a
    bypass, not a gap in nicety. Confirmed empirically before the fix (a
    member's whole prompt was `"You look things up."` while the lead carried
    5.4kB of policy).

    Resulting policy order, de-duplicated by content: the crew's own policies,
    then the member's own additions, then any mandatory policy not already
    present. Persona is NOT inherited from the lead — a member having its own
    voice is the point of the facet; only its own `persona_id` applies.

    One batched seam call per crew, never per member (the 1.2 N+1 lesson)."""
    if not config.members:
        return
    persona_ids = [m.persona_id for m in config.members if m.persona_id]
    policy_ids = [pid for m in config.members for pid in m.policy_ids]
    if agents is None or workspace_id is None:
        # No seam wired (inline/test path): ids cannot be resolved, but the
        # crew's own policies must still bind every member — that part needs no
        # database. Mandatory policies are server-side and simply do not apply
        # in a context with no server.
        if config.policies:
            for member in config.members:
                member.policies = _merge_policies(config.policies, member.policies)
        return

    parts = await agents.resolve_prompt_parts(
        workspace_id, list(dict.fromkeys(persona_ids)), list(dict.fromkeys(policy_ids))
    )
    personas = parts.get("personas") or {}
    policies = parts.get("policies") or {}
    mandatory = [content for content in (parts.get("mandatory") or []) if content]

    for member in config.members:
        if member.persona_id:
            content = personas.get(str(member.persona_id))
            if content:
                member.persona = content
            else:
                _log.warning(
                    "crew member %r references a persona that no longer exists (skipped): %s",
                    member.name,
                    member.persona_id,
                )
        own: list[str] = []
        missing: list[str] = []
        for pid in member.policy_ids:
            content = policies.get(str(pid))
            if content:
                own.append(content)
            else:
                missing.append(str(pid))
        if missing:
            _log.warning(
                "crew member %r references policies not in the workspace (skipped): %s",
                member.name,
                ", ".join(missing),
            )
        member.policies = _merge_policies(config.policies, member.policies, own, mandatory)


def _merge_policies(*groups: list[str]) -> list[str]:
    """Concatenate policy bodies in the given group order, dropping blanks and
    repeats. De-duplication is by content: the same policy reached through the
    crew, the member and the mandatory set must appear once, or it is just
    prompt budget spent saying the same thing three times."""
    merged: list[str] = []
    for group in groups:
        for content in group:
            if content and content not in merged:
                merged.append(content)
    return merged


async def _resolve_member_tool_ids(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """CW-MC 1.2 §6.8-drift fix: for each member carrying `tool_ids`, resolve
    them to `ToolSpec`s from the live catalog and REPLACE the member's `tools`.
    A member with only legacy `tools` dicts is left untouched. Ids with no
    catalog row are dropped with a recorded warning — a deleted tool must not
    crash a run (the editor lint is the authoring-time guard). Mutates in place.

    If any member needs id-resolution but no source is wired, fail with the
    same clear error the lead's `agent_id` path uses (a member with `tool_ids`
    can only reach here from the worker, where the resolver is wired).

    Every member's ids resolve in ONE seam call: this runs on every segment's
    graph build, so a per-member call would be an N+1 against the catalog."""
    needs = [member for member in config.members if member.tool_ids]
    if not needs:
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew member references tools by id but no AgentSource is wired")

    wanted = list(dict.fromkeys(tid for member in needs for tid in member.tool_ids))
    resolved = await agents.resolve_tools(workspace_id, wanted)
    # Matched case-insensitively (`_specs_in_order`): the resolver canonicalizes
    # ids, so a member whose JSON stores the same id upper-cased must still
    # match its spec and must not be reported missing.
    for member in needs:
        member.tools = _specs_in_order(
            member.tool_ids, resolved, who=f"crew member {member.name!r}"
        )


def _without_always_gated(specs: list[ToolSpec], gate: object | None) -> list[ToolSpec]:
    """`specs` minus `code_run` when its own `always` gate is installed."""
    return specs if gate is None else [spec for spec in specs if spec.id != CODE_RUN]


def _crew_config(source: dict[str, Any]) -> CrewConfig:
    """Build a `CrewConfig` from a field source, dropping blanks so model
    defaults apply (shared by the agent-reference and inline paths)."""
    return CrewConfig.model_validate(
        {k: v for k, v in source.items() if k in CrewConfig.model_fields and v not in (None, "")}
    )


# -- HiL + tool shims ---------------------------------------------------------


def request_human_input(question: str, choices: list[str] | None = None) -> str:
    """Ask the human operator a question and wait for their reply. Use this
    when you are missing information only a human can provide. `choices`
    optionally offers a short list of options for the human to pick from
    (e.g. a yes/no or multi-choice question) — the reply is still free
    text: the human may answer with anything, not only a listed choice."""
    if choices is not None:
        # A model can send `[""]` (seen from minimax on OpenRouter): a question
        # that says "which of these" with nothing to pick. Asking it would park
        # the run on a question nobody can answer, so send it back instead.
        choices = [str(choice).strip() for choice in choices if str(choice).strip()]
        if not choices:
            return (
                "Not asked: `choices` held no options. Call request_human_input again"
                " with each option written out in `choices`, or leave `choices` out"
                " and ask an open question."
            )
    value: dict[str, Any] = {"kind": "input", "prompt": question}
    if choices is not None:
        value["choices"] = choices
    reply = interrupt(value)
    return str(reply)


def _human_input_tool() -> BaseTool:
    return StructuredTool.from_function(
        func=request_human_input,
        name="request_human_input",
        description=request_human_input.__doc__ or "",
    )


def run_pipeline(flow_id: str, input: dict[str, Any] | None = None) -> str:
    """Run a saved pipeline flow as a tool and return its result (P4.10c
    pipeline-as-tool). Hand a deterministic sub-procedure — an ETL, a lookup,
    a fixed transform — to a pipeline instead of doing it step by step
    yourself. `flow_id` MUST be the UUID of a published pipeline flow in this
    workspace (never a business id like a shipment/order/ticket number).
    `input` is passed to its trigger. The engine runs the pipeline as a child
    of this run and resumes you with its output."""
    result = interrupt({"kind": "pipeline_call", "flow_id": flow_id, "input": input})
    return json.dumps(result)


def _run_pipeline_tool() -> BaseTool:
    return StructuredTool.from_function(
        func=run_pipeline,
        name="run_pipeline",
        description=run_pipeline.__doc__ or "",
    )


# -- P8.7 (WS6) chat attachments ----------------------------------------------
# The server validates every upload's content type against this same allowlist
# before it mints a ref, so the harness trusts `content_type` to pick the
# model-input shape (§6.2 refs-not-payloads: only the ref rode history; the
# harness fetches the bytes here, at segment build).
#: Crew economy O7: a tool result over this many tokens is moved to a file and
#: the agent is shown a reference. The library default, passed explicitly to
#: the lead and every member from here, so the two follow one rule and a
#: library upgrade cannot move it unseen.
TOOL_RESULT_EVICT_TOKENS = 20_000

#: Crew economy B1: a member's file tools, read-only. It reads back what was
#: offloaded (and what its `code_run` wrote); it does not keep files of its own.
_MEMBER_FILE_TOOLS = frozenset({"ls", "read_file", "glob", "grep"})

_MEMBER_FILESYSTEM_PROMPT = """## Files `ls`, `read_file`, `glob`, `grep`

You can read files with these tools. All file paths start with /.

- ls: list files in a directory
- read_file: read a file; use offset and limit to read a large one in parts
- glob: find files matching a pattern (e.g. "**/*.csv")
- grep: search for text within files

When a tool result is too large it is saved to a file under
`/large_tool_results/` and you are shown its path instead. Read the parts you
need with `read_file`, or search it with `grep`. Files written by `code_run`
are under `/out/`."""


def _member_filesystem(backend: ObjectStoreBackend) -> FilesystemMiddleware:
    """Crew economy B1: a member's large tool results move to its own scratch
    doc, with read-only tools to read them back. Same offload rule as the
    lead's (`TOOL_RESULT_EVICT_TOKENS`)."""
    middleware = FilesystemMiddleware(
        backend=backend,
        system_prompt=_MEMBER_FILESYSTEM_PROMPT,
        tool_token_limit_before_evict=TOOL_RESULT_EVICT_TOKENS,
    )
    # Eviction writes through the backend, not through a tool, so the write
    # tools can go without disabling it.
    middleware.tools = [tool for tool in middleware.tools if tool.name in _MEMBER_FILE_TOOLS]
    return middleware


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


def _delegation_step_ids(delegations: list[tuple[int, str]]) -> list[tuple[str, int]]:
    """`delegate:{turn}:{member}` per hand-off, keyed by the run's turn so a
    later segment never reuses an earlier one's id (`run_steps` keeps one row
    per id, so a reused id overwrote the earlier trace row). The same member
    handed two tasks in one turn gets `-2`, `-3`… on the later ones."""
    seen: dict[str, int] = {}
    ids: list[tuple[str, int]] = []
    for turn, member in delegations:
        base = f"delegate:{turn}:{member}"
        seen[base] = seen.get(base, 0) + 1
        ids.append((base if seen[base] == 1 else f"{base}-{seen[base]}", turn))
    return ids


class _TurnClock:
    """Segment state every tool shim shares: the turn counter (the segment
    loop advances it, shims read it for the §17.6 idempotency key) and, E2,
    the citation book the knowledge tool's passages are numbered in."""

    def __init__(self, start: int = 0) -> None:
        self.turn = start
        self.citations = CitationBook()


#: `[3]`, the citation marker the agent is told to use.
_CITATION_MARKER = re.compile(r"\[(\d{1,3})\]")
#: How much of a cited passage travels with the citation, for a popover.
_SNIPPET_CHARS = 300
#: How much travels for the groundedness check of the claims that cite it.
_CITED_TEXT_CHARS = 2000


class CitationBook:
    """knowledge-plugins E2: every passage a citing tool returned in this
    thread, numbered in the order first seen.

    The numbers are the platform's, written into the tool output the model
    reads (`"n": 3`), so a `[3]` in the answer can be resolved to the passage
    it names — and a number the agent was never shown resolves to nothing,
    rather than to an invented source. The same passage returned twice keeps
    its first number.

    Every crew run steps (O16), and a step is one model call: the search runs
    in one step and the answer citing it comes in a later one. So the book is
    `seed`ed at the start of each step from the thread's own tool messages,
    which carry the numbers the model was shown, rather than kept in memory."""

    def __init__(self) -> None:
        self._numbers: dict[str, int] = {}
        self._entries: dict[int, dict[str, Any]] = {}

    @staticmethod
    def _key(chunk: dict[str, Any]) -> str:
        return f"{chunk.get('kb_id') or ''}\x1f{chunk['id']}"

    def seed(self, messages: list[Any]) -> None:
        """Take back the numbers earlier steps wrote into tool results."""
        for message in messages:
            if str(getattr(message, "type", "")) != "tool":
                continue
            content = getattr(message, "content", None)
            if not isinstance(content, str) or '"n"' not in content:
                continue
            try:
                output = json.loads(content).get("output")
            except (ValueError, AttributeError):
                continue
            chunks = output.get("chunks") if isinstance(output, dict) else None
            for chunk in chunks if isinstance(chunks, list) else []:
                n = chunk.get("n") if isinstance(chunk, dict) else None
                if not isinstance(n, int) or isinstance(n, bool) or n < 1 or not chunk.get("id"):
                    continue
                if n not in self._entries:
                    self._numbers.setdefault(self._key(chunk), n)
                    self._entries[n] = _citation_entry(n, chunk)

    def number(self, output: dict[str, Any]) -> dict[str, Any]:
        chunks = output.get("chunks")
        if not isinstance(chunks, list):
            return output
        numbered: list[Any] = []
        for chunk in chunks:
            if not isinstance(chunk, dict) or not chunk.get("id"):
                numbered.append(chunk)
                continue
            key = self._key(chunk)
            n = self._numbers.get(key)
            if n is None:
                n = max(self._entries, default=0) + 1
                self._numbers[key] = n
                self._entries[n] = _citation_entry(n, chunk)
            numbered.append({**chunk, "n": n})
        return {**output, "chunks": numbered}

    def resolve(self, answer: str) -> list[dict[str, Any]]:
        """The passages `answer` cites, in the order first cited."""
        cited: list[int] = []
        for match in _CITATION_MARKER.finditer(answer):
            n = int(match.group(1))
            if n in self._entries and n not in cited:
                cited.append(n)
        return [self._entries[n] for n in cited]


def _citation_entry(n: int, chunk: dict[str, Any]) -> dict[str, Any]:
    raw = chunk.get("citation")
    citation: dict[str, Any] = raw if isinstance(raw, dict) else {}
    entry = {
        "n": n,
        "chunk_id": chunk.get("id"),
        "kb_id": chunk.get("kb_id"),
        "document_id": chunk.get("document_id"),
        "title": citation.get("title"),
        "uri": citation.get("uri"),
        "page": citation.get("page"),
        "bbox": citation.get("bbox"),
        "image_ref": citation.get("image_ref"),
        "provider_doc_id": citation.get("provider_doc_id"),
        "snippet": " ".join(str(chunk.get("text") or "").split())[:_SNIPPET_CHARS],
        # G3: enough of the passage for groundedness to check what cites it.
        "text": str(chunk.get("text") or "")[:_CITED_TEXT_CHARS],
    }
    return {key: value for key, value in entry.items() if value not in (None, "", [])}


class _CrewBinaryPutter:
    """P14 T6 `BinaryPutter`: the workspace-bound binary-write handle a
    `ToolRuntime` gets during a crew segment. Mints keys under this run's
    `ws/{workspace_id}/runs/{run_id}/binary/…` folder (AD2.1; writes are
    inherently tenant-scoped) — the same body as the engine's
    `_NodeExecutionContext.put_binary`. Cross-tenant *reads* of a forged
    ref are still rejected at dereference by the T1 `WorkspaceObjectStore`."""

    def __init__(self, store: "ObjectStore", workspace_id: str, run_id: str) -> None:
        self._store = store
        self._workspace_id = workspace_id
        self._run_id = run_id

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = str(uuid7())
        # mirrors `tamtree_engine.stores.run_scratch_key`
        key = f"ws/{self._workspace_id}/runs/{self._run_id}/binary/{binary_id}"
        await self._store.put_bytes(key, data)
        return BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=key,
        )


def runtime_tool(
    spec: ToolSpec,
    runtime: ToolRuntime,
    *,
    run_id: str,
    workspace_id: str,
    clock: _TurnClock,
    description: str = "",
    limits: ToolLimits | None = None,
    object_store: "ObjectStore | None" = None,
    binary_sink: dict[str, BinaryRef] | None = None,
    park: bool = False,
    key_scope: str = "",
    principal: str | None = None,
    budget_profile: str | None = None,
) -> BaseTool:
    """A langchain tool that executes through the `ToolRuntime` (§17.6) —
    never directly. The idempotency key `"{run_id}:{turn}:{tool_call_id}"`
    makes replays after activity retries collapse to one execution (C5).
    When `object_store`/`binary_sink` are wired (P14 T6), a tool may write
    binary output through the passed handle; the resulting refs are
    collected into `binary_sink` (namespaced by tool-call) so the segment
    can attach them to the crew's output item — refs only, never bytes.

    `park` (crew step mode S3): the call is not run here. It interrupts with
    a `tool` request (`tool_interrupt`), the workflow runs it as a `run_tool`
    activity on `tq-tool`, and the resume value is that activity's result.
    The idempotency key is minted here, at the call's own turn, and travels
    with the request.

    `key_scope` (S4b): a member stepping in its own child workflow counts its
    own turns, so its keys carry its delegation (`m:<lead turn>:<call id>:`)
    and never meet the lead's at the same turn number."""

    cites = bool(spec.config.get("cites"))
    traces_retrieval = spec.entrypoint == KNOWLEDGE_SEARCH_ENTRYPOINT

    async def _run(
        input: dict[str, Any], tool_call_id: str, history: list[dict[str, str]] | None = None
    ) -> str | ToolMessage:
        if history is not None:
            # The conversation, from the agent's own state — never from the
            # model, which could otherwise put words in the user's mouth.
            input = {**input, "history": history}
        if spec.config.get("pass_principal"):
            # G2: who the run acts for, from the run — whatever the model put
            # there is dropped, or it could search as somebody else.
            input = {key: value for key, value in input.items() if key != "principal"}
            if principal:
                input["principal"] = principal
        if spec.config.get("pass_budget_profile"):
            # 5.8: the model that will read the results, from the run's own
            # configuration — never from the model's arguments.
            input = {key: value for key, value in input.items() if key != "budget_profile"}
            if budget_profile:
                input["budget_profile"] = budget_profile
        if park:
            answer = interrupt(
                tool_interrupt(
                    spec,
                    input,
                    call_id=tool_call_id,
                    idempotency_key=f"{run_id}:{key_scope}{clock.turn}:{tool_call_id}",
                    limits=limits or ToolLimits(),
                )
            )
            return await _parked_tool_reply(
                answer,
                tool_call_id,
                spec.id,
                object_store=object_store,
                binary_sink=binary_sink,
                citations=clock.citations if cites else None,
                traces_retrieval=traces_retrieval,
            )
        binary_store = (
            _CrewBinaryPutter(object_store, workspace_id, run_id)
            if object_store is not None
            else None
        )
        # P14 F2: the `binary_store` kwarg (contracts 1.2.0) is additive at
        # load time but not at call time — a third-party ToolRuntime still on
        # the 1.0 signature would TypeError on it. Pass it only when the
        # implementer actually accepts it (its bytes just go uncollected).
        extra = {"binary_store": binary_store} if accepts_binary_store(type(runtime)) else {}
        result = await runtime.execute(
            spec,
            input,
            workspace_id=workspace_id,
            idempotency_key=f"{run_id}:{key_scope}{clock.turn}:{tool_call_id}",
            limits=limits or ToolLimits(),
            **extra,
        )
        if not result.ok:
            return json.dumps({"error": result.error})
        if binary_sink is not None and result.binary:
            for name, ref in result.binary.items():
                binary_sink[f"{tool_call_id}:{name}"] = ref
        return tool_reply(
            result.output,
            result.deduplicated,
            tool_call_id=tool_call_id,
            tool_name=spec.id,
            # E2: number the passages so the answer can cite them as `[n]`.
            citations=clock.citations if cites else None,
            traces_retrieval=traces_retrieval,
        )

    async def _execute(
        input: dict[str, Any],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> str | ToolMessage:
        return await _run(input, tool_call_id)

    # knowledge-plugins E1: a tool that asks for the conversation (its spec's
    # `config.history_turns`, set by the resolver for `knowledge.search` so a
    # follow-up can be condensed) gets the agent state injected and the last
    # turns added to its input as `history`.
    history_turns = _history_turns(spec)

    async def _execute_with_history(
        input: dict[str, Any],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[Any, InjectedState],
    ) -> str | ToolMessage:
        return await _run(input, tool_call_id, recent_turns(state, history_turns))

    return StructuredTool.from_function(
        coroutine=_execute_with_history if history_turns else _execute,
        name=spec.id,
        description=description or spec.advertised_description(),
        args_schema=_args_schema(spec, with_state=bool(history_turns)),
    )


#: The most turns a tool may ask for; a condense prompt needs a few, not a log.
MAX_HISTORY_TURNS = 20


def _history_turns(spec: ToolSpec) -> int:
    value = spec.config.get("history_turns") if isinstance(spec.config, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return 0
    return min(value, MAX_HISTORY_TURNS)


def recent_turns(state: Any, limit: int) -> list[dict[str, str]]:
    """The last `limit` user and assistant turns with text, oldest first.

    Tool calls and tool results are not turns: an assistant message that calls
    a tool — including the one making this call, whatever it says alongside —
    is an action rather than an answer, and a tool's output is the tool's, not
    the conversation's."""
    messages = (
        state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
    )
    turns: list[dict[str, str]] = []
    for message in messages or []:
        role = {"human": "user", "ai": "assistant"}.get(str(getattr(message, "type", "")))
        if role is None or getattr(message, "tool_calls", None):
            continue
        text = _message_text(getattr(message, "content", ""))
        if text:
            turns.append({"role": role, "text": text})
    return turns[-limit:] if limit > 0 else []


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return " ".join(p.strip() for p in parts if p.strip())
    return ""


#: Crew step mode S3: the interrupt kind of a parked tool call.
TOOL_CALL = "tool"
#: Crew step mode S4: the lead's model node in the `create_agent` graph. A step
#: ends at a breakpoint before it.
_MODEL_NODE = "model"


def tool_interrupt(
    spec: ToolSpec,
    input: dict[str, Any],
    *,
    call_id: str,
    idempotency_key: str,
    limits: ToolLimits,
) -> dict[str, Any]:
    """The `tool` interrupt payload: everything `run_tool` needs to run the
    call through the `ToolRuntime`, as JSON (it rides workflow history)."""
    return {
        "kind": TOOL_CALL,
        "call_id": call_id,
        "spec": spec.model_dump(mode="json"),
        "input": input,
        "idempotency_key": idempotency_key,
        "limits": limits.model_dump(mode="json"),
    }


def tool_call_view(pending: Any) -> dict[str, Any] | None:
    """The `tool` interrupt payload when the pending interrupt is a parked
    tool call (S3), else None."""
    value = getattr(pending, "value", None)
    if isinstance(value, dict) and value.get("kind") == TOOL_CALL:
        return {key: value[key] for key in value if key != "kind"}
    return None


async def _parked_tool_reply(
    answer: Any,
    tool_call_id: str,
    tool_name: str,
    *,
    object_store: "ObjectStore | None",
    binary_sink: dict[str, BinaryRef] | None,
    citations: CitationBook | None = None,
    traces_retrieval: bool = False,
) -> str | ToolMessage:
    """What the model reads for a call `run_tool` ran: the same JSON the
    in-process path returns. A result too big for workflow history comes back
    as `output_ref`, an object-store key, and is read here. A call that raised
    and was given up on (`failed`, R2) is an error result carrying its code and
    ref, as `ToolFailureMiddleware` gives one that raised in process."""
    if isinstance(answer, dict) and answer.get("failed"):
        return ToolMessage(
            content=json.dumps(
                {"error": answer.get("error"), "code": answer.get("code"), "ref": answer.get("ref")}
            ),
            tool_call_id=tool_call_id,
            name=tool_name,
            status="error",
        )
    result: dict[str, Any] = (
        dict(answer) if isinstance(answer, dict) else {"ok": False, "error": str(answer)}
    )
    if result.get("output_ref") and object_store is not None:
        stored = await object_store.get_json(str(result["output_ref"]))
        if isinstance(stored, dict):
            result.update(stored)
    if not result.get("ok"):
        return json.dumps({"error": result.get("error")})
    binary: dict[str, Any] = result.get("binary") or {}
    if binary_sink is not None:
        for name, ref in binary.items():
            binary_sink[f"{tool_call_id}:{name}"] = BinaryRef.model_validate(ref)
    # E2: a parked call's passages are numbered like an in-process one's.
    return tool_reply(
        result.get("output"),
        bool(result.get("deduplicated")),
        tool_call_id=tool_call_id,
        tool_name=tool_name,
        citations=citations,
        traces_retrieval=traces_retrieval,
    )


#: The entrypoint whose results carry a retrieval digest for the trace (5.6).
KNOWLEDGE_SEARCH_ENTRYPOINT = "knowledge.search"
#: 5.6: the most hits one retrieval card lists. A search returns far fewer.
_TRACE_HITS_MAX = 50


def tool_reply(
    output: Any,
    deduplicated: bool,
    *,
    tool_call_id: str,
    tool_name: str,
    citations: CitationBook | None = None,
    traces_retrieval: bool = False,
) -> str | ToolMessage:
    """The tool result the model reads, as JSON text.

    5.6: a knowledge search also returns a `retrieval` digest for the run
    trace. It is taken out here, so the model never pays for it, and rides on
    the `ToolMessage`'s `artifact` with the numbered hits added, where the
    event recorder puts it on the `observe` event. No passage text is in it."""
    retrieval: dict[str, Any] | None = None
    if traces_retrieval and isinstance(output, dict) and isinstance(output.get("retrieval"), dict):
        output = dict(output)
        retrieval = output.pop("retrieval")
    if citations is not None and isinstance(output, dict):
        output = citations.number(output)
    content = json.dumps({"output": output, "deduplicated": deduplicated})
    if retrieval is None:
        return content
    hits = retrieval_hits(output) if isinstance(output, dict) else []
    return ToolMessage(
        content=content,
        tool_call_id=tool_call_id,
        name=tool_name,
        artifact={"retrieval": {**retrieval, "hits": hits}},
    )


def retrieval_hits(output: dict[str, Any]) -> list[dict[str, Any]]:
    """5.6: each passage a search returned, as the trace lists it: its number,
    where it came from and its score. Never its text."""
    hits: list[dict[str, Any]] = []
    for chunk in output.get("chunks") or []:
        if not isinstance(chunk, dict):
            continue
        raw_citation = chunk.get("citation")
        citation: dict[str, Any] = raw_citation if isinstance(raw_citation, dict) else {}
        raw_meta = chunk.get("metadata")
        meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
        hit = {
            "n": chunk.get("n"),
            "chunk_id": chunk.get("id"),
            "document_id": chunk.get("document_id"),
            "kb_id": chunk.get("kb_id"),
            "title": citation.get("title") or meta.get("title") or meta.get("filename"),
            "page": citation.get("page"),
            "score": chunk.get("score"),
            "is_context": bool(chunk.get("is_context")),
        }
        hits.append({key: value for key, value in hit.items() if value not in (None, "", False)})
        if len(hits) == _TRACE_HITS_MAX:
            break
    return hits


async def _interrupt_only(chunk: Any, on_interrupt: Callable[[], Awaitable[None]]) -> bool:
    """`map_stream_chunk` for a member's step (S4b): it only notices the
    stop. Returns True when interrupted."""
    if isinstance(chunk, dict) and "__interrupt__" in chunk:
        await on_interrupt()
        return True
    return False


def _is_chat_turn(value: Any) -> bool:
    """Whether a segment's `resume_value` is a person's message: a string, or
    a dict carrying its `message` or `attachments` (P8.7). The workflow's own
    resumes are dicts without either."""
    return isinstance(value, str) or (
        isinstance(value, dict) and ("message" in value or "attachments" in value)
    )


def _has_message(state: Any, message_id: str) -> bool:
    """Whether the checkpointed thread already holds the message `message_id`."""
    values = getattr(state, "values", None) or {}
    return any(getattr(m, "id", None) == message_id for m in values.get("messages", []))


def _envelope_specs(specs: list[ToolSpec]) -> dict[str, ToolSpec]:
    """The specs `runtime_tool` advertises behind the `input` envelope, by
    name — every one but `code_run`, which binds its own flat schema."""
    return {spec.id: spec for spec in specs if spec.entrypoint != CODE_RUN_ENTRYPOINT}


def _args_schema(spec: ToolSpec, *, with_state: bool = False) -> type[BaseModel]:
    """The `_execute` signature restated as a model, so the tool's real input
    schema (contracts 1.33.0) reaches the provider.

    Inferring the schema from the signature — what `from_function` does without
    this — can only ever produce `input: object`, because that is the shim's
    static type. The tool's actual fields live on the spec.

    `WithJsonSchema` on the *annotation* rather than `Field(json_schema_extra=)`
    is load-bearing. langchain does not send `args_schema` to the provider; it
    sends `tool_call_schema`, which it rebuilds via `_create_subset_model` to
    drop injected arguments. That rebuild copies annotations and discards field
    metadata, so a schema attached to the field is silently lost between here
    and the wire while a schema attached to the type survives.

    `tool_call_id` stays annotated as injected: it is how the idempotency key is
    built, and langchain both strips it from what the model sees and fills it in
    at call time — but only when it can find it, which is why the model is
    declared rather than passed as a plain dict (a dict `args_schema` defeats
    the injection lookup and `_execute` is then called without it)."""
    fields: dict[str, Any] = {
        "input": (Annotated[dict[str, Any], WithJsonSchema(spec.advertised_input_schema())], ...),
        "tool_call_id": (Annotated[str, InjectedToolCallId], ...),
    }
    if with_state:
        # Injected like the call id, so equally invisible to the model.
        fields["state"] = (Annotated[Any, InjectedState], ...)
    return create_model(f"ToolArgs_{spec.id.replace('-', '_')}", **fields)


# -- segment payloads (dict twins of the engine models) -----------------------


class _SegmentRun(BaseModel):
    run_id: str
    flow_id: str
    flow_version: int
    workspace_id: str
    conversation_id: str
    # P4.10b: dot-terminated prefix for a crew running as a pipeline node, so
    # `_initial_message` reads the trigger doc the crew node staged for it
    # rather than the parent pipeline's own. Empty for a top-level run.
    step_prefix: str = ""
    untrusted_channel: bool = False  # SEC-F3 (§6.8)
    end_user_id: str | None = None  # P6.4 per-end-user memory
    simulate: bool = False  # P7.4: mock side-effecting tools, record calls
    start_turns: int = 0
    resume_value: str | dict[str, Any] | None = None
    # Chat midturn message B3: the message this turn answers, first segment
    # only. Crew segment resilience A2 reuses it as the user message's id.
    input_message_id: str | None = None
    # Answer delivery R1: a retry run re-runs this message's failed turn. It
    # is the user message's id, so a message the failed turn already added is
    # not added again, and the graph resumes what that turn left unfinished.
    # Never claimed: the message was delivered to the failed run.
    retry_message_id: str | None = None
    # CE14: a Crew step's own `output_schema`, which wins over the crew's.
    output_schema: dict[str, Any] | None = None


class _UsageBase(BaseModel):
    """The engine's `UsageTotals`, as the segment input carries it."""

    tokens_in: int = 0
    tokens_out: int = 0
    total_cost_usd: Decimal = Decimal(0)


class _MemberStep(BaseModel):
    """Crew step mode S4b: this segment is one step of a member, run by its
    `CrewMemberWorkflow` child on its own thread, named by the workflow under
    the conversation's (`<conversation>/m/<run>/<lead turn>/<call id>`), so a
    privacy erase of the conversation finds it."""

    name: str
    call_id: str  # the lead's `task` call: the delegation's id
    brief: str
    # The lead's turn that delegated. The member's events carry it as their
    # `iteration`, as they do in process.
    lead_turn: int = 0
    # CE2: the delegation's event cap, carried from step to step (the
    # emitter is new each step). Shown, then held back.
    events_shown: int = 0
    events_hidden: int = 0
    # Crew economy C3: the delegation's last allowed step (answer now).
    last_step: bool = False

    @property
    def scope(self) -> str:
        """What keys this delegation's tools and usage rows. Some providers
        number call ids per reply, so a call id alone repeats from turn to
        turn; the lead's turn with it does not, within a run."""
        return f"m:{self.lead_turn}:{self.call_id}:"


class _SegmentInput(BaseModel):
    run: _SegmentRun
    thread_id: str
    # A plain reply for `input` interrupts; a decision dict
    # ({"decision", "message"?, "args"?}) for `approval` gates (§6.8).
    resume_value: str | dict[str, Any] | None = None
    turn_budget: int
    segment_seq: int = 0  # deterministic usage-step key (P4.9)
    capture_prompts: bool = False  # OB-T2: opt-in prompt/response capture
    # CE13: what this segment may spend before the run's cost cap; None = no cap.
    cost_budget_usd: float | None = None
    # Answer delivery C1: the run's recorded spend before this attempt.
    usage_base: _UsageBase | None = None
    # Crew economy C1: set by the activity when the step reserves.
    output_allowance: int | None = None
    # Crew step mode S4b: set when the segment is a member's step.
    member: _MemberStep | None = None


async def _crew_rates(models: ProfileSource, provider: str, model: str) -> dict[str, Any] | None:
    """Answer delivery C2: the rates a crew call prices at, on the ladder a
    pipeline step's cost walks (`resolve_cost`): the price book, then exactly
    zero for a provider that never bills, then LiteLLM's catalog. None is
    **unpriced** — the evidence run's model priced at `$0`, read as free, and
    its cost cap could never trip. `source` labels the usage rows."""
    listed = await models.resolve_pricing(provider, model)
    if listed is not None:
        return {**listed, "source": listed.get("source") or "listed"}
    _, source = resolve_cost(tokens_in=1, tokens_out=1, provider=provider, model=model)
    if source == "free":
        return {"input_per_1k": Decimal(0), "output_per_1k": Decimal(0), "source": "free"}
    catalog = catalog_rates(provider, model)
    if catalog is not None:
        per_token_in, per_token_out = catalog
        return {
            "input_per_1k": per_token_in * 1000,
            "output_per_1k": per_token_out * 1000,
            "source": "catalog",
        }
    return None


async def _warn_unenforced_cap(
    emitter: CrewEventEmitter, lead_profile: dict[str, Any] | None, rates: dict[str, Any] | None
) -> None:
    """C2: a cost cap over a model with no price spends without limit, so
    say so once per run — beside the moderation line, and without failing
    the run: the author may want the crew whatever it costs."""
    unpriced: list[str] = []
    if lead_profile is not None and rates is None:
        unpriced.append(f"{lead_profile['provider']}/{lead_profile['model']}")
    for usage in emitter.member_usage:
        name = f"{usage.provider}/{usage.model}"
        if usage.rates is None and usage.provider and name not in unpriced:
            unpriced.append(name)
    if unpriced:
        await emitter.on_guardrail(
            rule="cost limit", action="not enforced", detail=f"no price for {', '.join(unpriced)}"
        )


def _priced(rates: dict[str, Any] | None, cost: Decimal) -> dict[str, Any]:
    """A usage row's cost columns: unpriced is a NULL cost, never a zero."""
    if rates is None:
        return {"cost_usd": None, "cost_source": "unpriced"}
    return {"cost_usd": str(cost), "cost_source": str(rates.get("source") or "listed")}


def _capture_key(seg: "_SegmentInput", kind: str, name: str) -> str:
    """Where a captured model call (`llm`) or a cut tool result (`tools`)
    lives, under the run's prefix. A member's step (S4b) shares its
    `segment_seq` with the lead's segment and counts its calls from 0, so
    without the delegation's scope its bodies landed on the lead's keys and
    overwrote them (conversation debugging F-T6-1). Deterministic, so an
    activity retry still overwrites rather than orphans."""
    scope = re.sub(r"[^A-Za-z0-9_-]", "_", _usage_scope(seg))
    run = seg.run
    return f"ws/{run.workspace_id}/runs/{run.run_id}/{kind}/{scope}{seg.segment_seq}-{name}.json"


def _usage_scope(seg: "_SegmentInput") -> str:
    """S4b: a member's step counts its own steps, so its usage keys carry its
    delegation (`m:<lead turn>:<call id>:`) and never meet the lead's or
    another's."""
    return seg.member.scope if seg.member is not None else ""


def _usage_steps(
    run: _SegmentRun,
    seg: _SegmentInput,
    emitter: CrewEventEmitter,
    lead_profile: dict[str, Any] | None,
    *,
    warn: bool,
) -> list[dict[str, Any]]:
    """The segment's usage rows so far: the lead's, then one per member that
    ran. Built on return (`warn=True`), and on every heartbeat as its details
    (crew segment resilience A3), so an attempt that dies still has its spend
    recorded — by the next attempt, or by the workflow."""
    steps: list[dict[str, Any]] = []
    if emitter.model_calls:
        # P4.9: the segment's spend as one usage step — keyed by the
        # workflow's deterministic `segment_seq` so at-least-once retries
        # upsert (and ledger) exactly once per segment.
        #
        # Gated on *calls made*, not tokens counted. The old gate was
        # `if emitter.tokens_in or emitter.tokens_out`, which made a usage
        # bug indistinguishable from a segment that did no work: when
        # `usage_from_message` was reading a TypedDict with `getattr` and
        # returning `(0, 0)` for everything, this branch simply never ran
        # and two months of crew spend left no trace anywhere to notice.
        # A segment that called a model and counted nothing is now recorded
        # with zero tokens and shouted about, so the next occurrence shows
        # up in a day rather than a quarter.
        if warn and not (emitter.tokens_in or emitter.tokens_out):
            _log.warning(
                "crew segment %s made %d model call(s) but reported no tokens "
                "(provider=%s model=%s) — usage capture is broken for this provider; "
                "the run's cost will read as zero",
                seg.segment_seq,
                emitter.model_calls,
                lead_profile["provider"] if lead_profile else "?",
                lead_profile["model"] if lead_profile else "?",
            )
        steps.append(
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": f"crew-usage:{_usage_scope(seg)}{seg.segment_seq}",
                "node_type": "crew.usage",
                "step_index": seg.segment_seq,
                "status": "succeeded",
                "tokens_in": emitter.tokens_in,
                "tokens_out": emitter.tokens_out,
                **_priced(emitter.rates, emitter.cost_usd),
                "provider": str(lead_profile["provider"]) if lead_profile else "",
                "model": str(lead_profile["model"]) if lead_profile else "",
            }
        )
    # T4: one more usage row per member that actually ran, keyed
    # `crew-usage:{segment_seq}:{member}` — deterministic per segment, so
    # an at-least-once activity retry upserts (and ledgers) each member
    # exactly once, and distinct from the lead's key, so the two never
    # collide. The rows do not overlap: `emitter.tokens_*` above is the
    # lead's own spend, and a member's messages never reach the stream it
    # is built from, so a rollup may sum lead and members freely.
    #
    # Per member, not per delegation, on purpose. A replayed segment may
    # delegate a different number of times — per-call keys would either
    # duplicate spend or lose it, and the ledger has no way to tell which.
    for usage in emitter.member_usage:
        if not usage.model_calls:
            continue  # a member the lead never called costs nothing
        if warn and not (usage.tokens_in or usage.tokens_out):
            _log.warning(
                "crew member %r in segment %s made %d model call(s) but reported no "
                "tokens (provider=%s model=%s) — usage capture is broken for this "
                "provider; the member's spend will read as zero",
                usage.member,
                seg.segment_seq,
                usage.model_calls,
                usage.provider or "?",
                usage.model or "?",
            )
        steps.append(
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": f"crew-usage:{_usage_scope(seg)}{seg.segment_seq}:{usage.member}",
                "node_type": "crew.usage",
                "step_index": seg.segment_seq,
                "status": "succeeded",
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                **_priced(usage.rates, usage.cost_usd),
                "provider": usage.provider,
                "model": usage.model,
            }
        )
    return steps


async def _drop_unavailable_builtins(
    config: CrewConfig, runtime: ToolRuntime | None, workspace_id: str
) -> None:
    """Crew segment resilience B1: leave out every switched-on built-in that
    cannot run in this workspace (today: `web_search` with no search key), and
    tell the agent that had it why it is gone. The lead is told whenever any
    member lost one, so it doesn't brief a member to do what it can't.

    Fails open: if the check itself fails, the tools stay bound and answer
    with their own setup hint, as they did before."""
    check = getattr(runtime, "unavailable_natives", None)
    if check is None:
        return
    try:
        missing_entrypoints: dict[str, str] = await check(workspace_id)
    except Exception:  # an availability probe never fails the segment
        _log.warning("built-in availability check failed", exc_info=True)
        return
    missing = {tool.id for tool in BUILTIN_TOOLS.values() if tool.entrypoint in missing_entrypoints}
    if not missing:
        return

    def drop(entries: list[BuiltinToolEntry]) -> tuple[list[BuiltinToolEntry], list[str]]:
        kept = [entry for entry in entries if entry.id not in missing]
        lost: list[str] = list(dict.fromkeys(entry.id for entry in entries if entry.id in missing))
        return kept, lost

    def notes(lost: list[str]) -> str:
        return "\n\n".join(unavailable_note(tool_id) for tool_id in lost)

    crew_lost: list[str] = []
    for member in config.members:
        member.builtin_tools, lost = drop(member.builtin_tools)
        if lost:
            member.instructions = (
                f"{member.instructions or f'You are {member.name}.'}\n\n{notes(lost)}"
            )
            crew_lost.extend(lost)
    config.builtin_tools, lead_lost = drop(config.builtin_tools)
    lead_lost = list(dict.fromkeys([*lead_lost, *crew_lost]))
    if lead_lost:
        config.instructions = f"{config.instructions}\n\n{notes(lead_lost)}"


# -- the runner ---------------------------------------------------------------


@dataclass(frozen=True)
class _MemberKit:
    """What every member's stack shares with the lead's in one segment (CW3):
    the lead's model (a member with no profile of its own uses it), the
    heartbeat ticker, the R2 failure wrap, the guardrail, and the CE5 ledger."""

    lead_model: BaseChatModel
    lead_profile: dict[str, Any]
    progress: ProgressMiddleware
    failures: ToolFailureMiddleware
    guard: GuardrailMiddleware | None
    untrusted_ids: set[str]
    ledger: UntrustedLedger
    # T4: each member profile's rates, looked up once per segment.
    rates_by_profile: dict[tuple[str, str], dict[str, Any] | None]
    # Crew economy B3: the crew's context policy; members follow the lead's.
    budgeter: ContextBudgeter | None = None


def _untrusted_ids(config: CrewConfig) -> set[str]:
    """CE5: the ids of every `untrusted_source` tool in the crew, the lead's
    and each member's."""
    specs = [
        *with_builtin_tools(config.tools, config.builtin_tools),
        *(
            spec
            for member in config.members
            for spec in with_builtin_tools(member.tools, member.builtin_tools)
        ),
    ]
    return {spec.id for spec in specs if spec.untrusted_source}


class CrewSegmentRunner:
    """`RuntimeContext.crew` implementation: one call = one §6.4 segment on
    the deepagents harness, checkpointed per superstep under the
    tenant-derived thread key."""

    def __init__(
        self,
        *,
        registry: PluginRegistry,
        flows: FlowSource,
        models: ProfileSource,
        object_store: ObjectStore,
        threads: ThreadStore,
        tool_runtime: ToolRuntime | None = None,
        model_factory: Callable[[dict[str, Any]], BaseChatModel] | None = None,
        events: EventSink | None = None,
        skills: SkillStore | None = None,
        agents: AgentSource | None = None,
        guardrails: GuardrailSource | None = None,
        provider_limiter: ProviderLimiter | None = None,
        provider_rpm: int | None = None,
    ) -> None:
        self._registry = registry
        # H-5b: the shared per-provider-key limit, for step-mode calls only.
        self._provider_limiter = provider_limiter
        self._provider_rpm = provider_rpm
        self._flows = flows
        self._models = models
        self._store = object_store
        self._threads = threads
        self._tool_runtime = tool_runtime
        self._events = events
        self._skills = skills
        self._agents = agents
        self._guardrails = guardrails
        self._model_factory = model_factory or (
            lambda profile: get_chat_model(ModelProfile.model_validate(profile))
        )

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
        and every member (CW3), and with the pipeline Agent step through
        `skill_bodies`, so a skill composes identically wherever it is
        attached."""
        if not skills:
            return []
        if self._skills is None:
            raise ValueError("crew has skills attached but no SkillStore is wired")
        return skill_bodies(list(skills), await self._skills.resolve_skills(workspace_id, skills))

    async def _member_prompt(self, workspace_id: str, member: MemberConfig) -> str:
        """A member's system prompt: policies and persona (slots ①②, CW-MC 2.3),
        its instructions, and any pinned skills in slot-④ order (CW3) —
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
        to** (P6.6). Both come out of one `resolve_route` call because T4
        needs the pair: a member's usage row carries its own provider/model,
        and resolving the route twice to learn them would double the lookup on
        every segment build. The profile is the primary (first) candidate — a
        cascade that fails over mid-segment is the same flat approximation the
        lead's own row already makes.

        Resolves the ordered route candidates (pin `profile_name` → `tier`
        route → workspace default);
        a single candidate is used directly, an ordered list becomes a
        `CascadingChatModel` that fails over (and, once the P7 judge is wired,
        escalates) across them. The injected `model_factory` builds one model
        per profile — cascade just wraps them.

        LL4: the default factory (`get_chat_model` without a shared Router)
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

    # -- P6.4 per-end-user memory ----------------------------------------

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
        """The P8.7 attachment refs carried on a chat turn's `resume_value`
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
        fetching each object's bytes here (refs-not-payloads, §6.2)."""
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
                # E3: a memory service recalls from the question itself.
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
        the crew's `memory_mode` from the payload's flow coordinates (P6.5 —
        skip unless long-term memory is on), then read the transcript from the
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
            # P6.5 memory_mode gate — the authoritative check, resolved here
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
                # E3: a memory service decides what is worth remembering and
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
        """P6.8 GDPR erase: drop the LangGraph checkpoint rows for each of the
        subject's conversations (worker-only `threads` schema, §10.3). Idempotent;
        not best-effort — a failure surfaces so the PrivacyEraseWorkflow retries."""
        for conversation_id in conversation_ids:
            await self._threads.erase_conversation(workspace_id, conversation_id)

    async def _conversation_transcript(self, workspace_id: str, conversation_id: str) -> str:
        """Plain-text human/assistant turns from the latest checkpoint of the
        tenant-derived thread (the only path to the thread store, §10.3)."""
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
        inspectable via /api/memories in P6.5, just not vector-recalled)."""
        try:
            vectors = (await embed_texts(profile, facts)).vectors
        except Exception:
            _log.warning("fact embedding failed; storing text-only memories", exc_info=True)
            return [None] * len(facts)
        if len(vectors) != len(facts):
            return [None] * len(facts)
        return [list(vector) for vector in vectors]

    def _runtime_tools(
        self,
        specs: list[ToolSpec],
        run: _SegmentRun,
        clock: _TurnClock,
        runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
        *,
        park: bool = False,
        key_scope: str = "",
        budget_profile: str | None = None,
    ) -> list[BaseTool]:
        """Materialize a list of `ToolSpec`s into langchain tools through the
        `ToolRuntime` seam (§17.6) — shared by the lead and every member (CW3),
        so a member's tool executes and idempotency-dedups identically. The
        `binary_sink` (P14 T6) collects any binary refs the tools emit, shared
        across the whole segment like `clock`."""
        tools: list[BaseTool] = []
        for spec in specs:
            if spec.entrypoint == CODE_RUN_ENTRYPOINT:
                # CE15: parks the segment; the engine runs the code (never here).
                tools.append(code_run_tool())
                continue
            if runtime is None:
                raise ValueError("crew has tools attached but no ToolRuntime is wired")
            tools.append(
                runtime_tool(
                    spec,
                    runtime,
                    run_id=run.run_id,
                    workspace_id=run.workspace_id,
                    clock=clock,
                    object_store=self._store,
                    binary_sink=binary_sink,
                    # S3: a simulate run keeps its tools in process, where the
                    # recorder mocks them (P7.4).
                    park=park and not run.simulate,
                    key_scope=key_scope,
                    principal=run.end_user_id,
                    budget_profile=budget_profile,
                )
            )
        return tools

    def _tools(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        clock: _TurnClock,
        runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
    ) -> list[BaseTool]:
        # Every crew can ask a human (§6.8) and delegate a deterministic
        # sub-procedure to a pipeline (P4.10c); both park the segment via an
        # interrupt the workflow drives. Only the lead gets these built-ins —
        # members are depth-1 (§5.1) and never re-delegate.
        return [
            _human_input_tool(),
            _run_pipeline_tool(),
            think_tool(),  # crew segment resilience C1
            *self._runtime_tools(
                with_builtin_tools(config.tools, config.builtin_tools),
                run,
                clock,
                runtime,
                binary_sink,
                park=True,  # S3: the workflow runs them as `run_tool` activities
                budget_profile=config.model_profile or None,
            ),
        ]

    @staticmethod
    def _approval_gate(specs: list[ToolSpec]) -> "HumanInTheLoopMiddleware | None":
        """SEC-F3/§6.8: an untrusted-channel approval gate over the
        side-effecting tools in `specs` (the per-attachment `allow_autonomous`
        flag opts a single tool out). None when nothing needs gating — shared
        by the lead and each member (CW3), so a member's side-effecting tool
        parks on `awaiting_human: approval` exactly like the lead's."""
        side_effecting: dict[str, bool | InterruptOnConfig] = {
            spec.id: True for spec in specs if spec.side_effecting and not spec.allow_autonomous
        }
        return HumanInTheLoopMiddleware(interrupt_on=side_effecting) if side_effecting else None

    async def _guardrail_middleware(
        self, run: _SegmentRun, emitter: CrewEventEmitter
    ) -> "GuardrailMiddleware | None":
        """The WS4 inline tier for this segment (P7.1): one middleware
        instance shared by the lead and every member, so every crew LLM call
        gets guardrail-in/out (§5.1). None when no source is wired or no
        detectors are installed — the pre-P7.1 stack, unchanged."""
        source = self._guardrails
        if source is None:
            return None
        detectors = self._registry.guardrails()
        if not detectors:
            return None
        rules = await source.rules(run.workspace_id)
        judge = await source.judge(run.workspace_id, run_id=run.run_id)

        async def _emit(decision: GuardrailDecision) -> None:
            await source.record_event(
                GuardrailEventRecord.from_decision(
                    decision,
                    workspace_id=run.workspace_id,
                    run_id=run.run_id,
                    step_id="crew",
                    # OB2-T7: a crew segment records no step, but it is still a
                    # version of a flow — the one dimension a crew's verdicts
                    # could otherwise never be grouped by.
                    flow_id=run.flow_id,
                    flow_version=run.flow_version,
                )
            )
            await emitter.on_guardrail(
                rule=decision.detector,
                action=decision.action,
                detail=decision.detail,
                direction=decision.direction,
            )

        return GuardrailMiddleware(
            runner=GuardrailRunner(detectors, rules),
            workspace_id=run.workspace_id,
            run_id=run.run_id,
            emit=_emit,
            judge=judge,
        )

    async def _build_graph(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        backend: ObjectStoreBackend,
        clock: _TurnClock,
        recall_query: str,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
    ) -> Any:
        lead_model, lead_profile = await self._routed_model(
            run.workspace_id, config.model_profile, config.model_tier
        )
        guard = await self._guardrail_middleware(run, emitter)
        middleware: list[AgentMiddleware[Any, Any, Any]] = [
            TodoListMiddleware(),
            FilesystemMiddleware(
                backend=backend, tool_token_limit_before_evict=TOOL_RESULT_EVICT_TOKENS
            ),
        ]
        if config.members or config.allow_general_subagents:
            # CE1: scopes each `task` call so the member's events know which
            # delegation they belong to.
            middleware.append(DelegationScopeMiddleware())
        if guard is not None:
            # First = outermost (§5.1): the guardrail wrap sees the final
            # request and the final response of every lead model call.
            middleware.insert(0, guard)
        # Crew segment resilience A1: outermost of all, so every call — even
        # one the guardrail regenerates — keeps the heartbeat ticker live.
        progress = ProgressMiddleware(emitter.progress)
        middleware.insert(0, progress)
        # Answer delivery R2: just inside the ticker, so a delegation or tool
        # that raised, through any gate, becomes an error result for the lead
        # instead of cancelling its siblings and failing the segment.
        failures = ToolFailureMiddleware()
        middleware.insert(1, failures)
        # CE5: once an agent reads output from an `untrusted_source` tool, its
        # later side-effecting calls park on approval even on a trusted
        # channel. The ledger carries a member's reading back to the lead.
        lead_specs = with_builtin_tools(config.tools, config.builtin_tools)
        # Before any gate, so a gate reads the arguments the tool will get.
        middleware.append(ToolArgumentsMiddleware(_envelope_specs(lead_specs)))
        untrusted_ids = _untrusted_ids(config)
        ledger = UntrustedLedger()
        kit = _MemberKit(
            lead_model=lead_model,
            lead_profile=lead_profile,
            progress=progress,
            failures=failures,
            guard=guard,
            untrusted_ids=untrusted_ids,
            ledger=ledger,
            rates_by_profile={},
            budgeter=config.context_budgeter,
        )
        subagents: list[SubAgent] = [
            await self._member_subagent(member, run, clock, emitter, tool_runtime, binary_sink, kit)
            for member in config.members
        ]
        if config.allow_general_subagents:  # per-crew opt-in (§5.1)
            subagents.append(await self._general_subagent(emitter, kit))
        if subagents:
            delegation = SubAgentMiddleware(backend=backend, subagents=subagents)
            # S4b: the same `task` tool, parking as a `delegate` request. The
            # workflow runs the member as its own child workflow; the
            # subagents here only describe the members to the lead.
            delegation.tools = [
                parking_task_tool(
                    delegation.tools[0],
                    delegation.subagent_names,
                    object_store=self._store,
                    tracks_untrusted=bool(untrusted_ids),
                )
            ]
            middleware.append(delegation)
        if untrusted_ids:
            # Ahead of summarization, so the evidence is seen before compaction.
            middleware.append(
                UntrustedContentMiddleware(untrusted_tools=untrusted_ids, ledger=ledger)
            )
        middleware.extend(
            [
                await self._summarization(
                    run,
                    backend,
                    emitter,
                    kit,
                    agent="lead",
                    model=lead_model,
                    profile=lead_profile,
                    reservation=reservation,
                ),
                # Dangling tool-call repair (§5.1), saying why (answer delivery B2).
                InterruptedCallsMiddleware(),
            ]
        )
        # SEC-F3 (§6.8): the approval gate applies to untrusted-channel runs
        # only — editor test-runs and API-key runs execute directly; the
        # per-attachment `allow_autonomous` flag opts a single tool out.
        if run.untrusted_channel:
            lead_gate = self._approval_gate(lead_specs)
            if lead_gate is not None:
                middleware.append(lead_gate)
            # SEC6: someone else's text from the first message, so an egress
            # call to an address the model chose parks too.
            lead_egress = egress_gate(lead_specs)
            if lead_egress is not None:
                middleware.append(lead_egress)
        else:
            # CE15: `code_run` set to `always` asks every time, so the taint
            # gate below leaves it out rather than asking twice.
            lead_always = always_gate(config.builtin_tools, lead_specs)
            if lead_always is not None:
                middleware.append(lead_always)
            if untrusted_ids:
                # CE5: on a trusted channel, gated only after an untrusted read
                # (on an untrusted one the §6.8 gate above already parks them).
                taint_gate = untrusted_gate(_without_always_gated(lead_specs, lead_always))
                if taint_gate is not None:
                    middleware.append(taint_gate)
        # CE14: last, so its `after_model` runs first and an accepted answer
        # ends the turn before any other hook sees it.
        # C2: after summarization, so it counts the history the model gets,
        # and inside the guardrail, so the nudge is never checked as input.
        middleware.append(ReflectionCadenceMiddleware())
        schema = output_schema(run.output_schema or config.output_schema)
        if schema is not None:
            middleware.append(StructuredAnswerMiddleware(schema))
        # O10: inside every hook that keys on a call id, so they all see the
        # renamed ones.
        middleware.append(UniqueToolCallIdsMiddleware())
        if reservation is not None:
            # S4d: innermost, beside the model, so every call reserves first.
            middleware.append(reservation)
        system_prompt = assemble_system_prompt(
            PromptAssemblyInput(
                policies=config.policies,
                persona=config.persona,
                instructions=config.instructions,
                skills=await self._skill_bodies(run.workspace_id, config),
                memory_recall=(
                    await self._recall_memory(run, recall_query)
                    if config.memory_mode in _LONG_TERM_MEMORY_MODES
                    else ""
                ),
            )
        )
        return create_agent(
            model=lead_model,
            tools=self._tools(config, run, clock, tool_runtime, binary_sink),
            system_prompt=system_prompt,
            middleware=middleware,
            checkpointer=self._threads.saver,
        )

    async def _member_subagent(
        self,
        member: MemberConfig,
        run: _SegmentRun,
        clock: _TurnClock,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None,
        kit: _MemberKit,
        *,
        key_scope: str = "",
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
        backend: ObjectStoreBackend | None = None,
        last_step: bool = False,
    ) -> SubAgent:
        """One named member's whole stack (CW3), as a deepagents `SubAgent`:
        run in process by the lead's `task` tool, or compiled on its own by a
        member's step (S4b, `_member_graph`). In a member's own step its tools
        park like the lead's (S3); in process they never do, because in step
        mode the lead's `task` parks and no member runs in process.

        `backend` (crew economy B1): the member's own scratch doc, given only
        for a member's step. With it the member offloads large tool results
        and summarises its thread, as the lead does. The lead describing its
        members passes none: nothing runs there."""
        if member.model_profile or member.model_tier:
            member_model, member_profile = await self._routed_model(
                run.workspace_id, member.model_profile, member.model_tier
            )
        else:
            member_model, member_profile = kit.lead_model, kit.lead_profile
        # CW3: a member is a full subagent — its own tools (materialized
        # through the same ToolRuntime seam as the lead) and skills (slot ④
        # in its system prompt). The approval gate wraps a member's
        # side-effecting tools on an untrusted channel too (§6.8), so a
        # member tool never fires unapproved.
        member_specs = with_builtin_tools(member.tools, member.builtin_tools)
        member_tools = [
            *self._runtime_tools(
                member_specs,
                run,
                clock,
                tool_runtime,
                binary_sink,
                park=True,
                key_scope=key_scope,
                # The model this member actually routes to reads the results.
                budget_profile=str((member_profile or {}).get("name") or "") or None,
            ),
            think_tool(),  # crew segment resilience C1
        ]
        # CE1: first = outermost, so it reports what the guardrail let
        # through, not a draft a `regenerate` replaced.
        member_middleware: list[AgentMiddleware[Any, Any, Any]] = [
            kit.progress,
            kit.failures,
            MemberEventMiddleware(member=member.name, sink=emitter),
            ToolArgumentsMiddleware(_envelope_specs(member_specs)),
            *([kit.guard] if kit.guard is not None else []),
        ]
        if backend is not None:
            member_middleware.append(_member_filesystem(backend))
        member_always = (
            None if run.untrusted_channel else always_gate(member.builtin_tools, member_specs)
        )
        if run.untrusted_channel:
            member_gate = self._approval_gate(member_specs)
            if member_gate is not None:
                member_middleware.append(member_gate)
            member_egress = egress_gate(member_specs)  # SEC6, as the lead's
            if member_egress is not None:
                member_middleware.append(member_egress)
        elif member_always is not None:
            member_middleware.append(member_always)
        if any(spec.untrusted_source for spec in member_specs):
            member_middleware.append(
                UntrustedContentMiddleware(untrusted_tools=kit.untrusted_ids, ledger=kit.ledger)
            )
            if not run.untrusted_channel:
                member_taint_gate = untrusted_gate(
                    _without_always_gated(member_specs, member_always)
                )
                if member_taint_gate is not None:
                    member_middleware.append(member_taint_gate)
        if backend is not None:
            # After untrusted-content detection, as in the lead's stack, so the
            # evidence is seen before compaction. Crew economy O9: the summary
            # is written from the whole dropped part, not a trimmed tail that
            # must start on a human message (a member's thread has one).
            member_middleware.append(
                await self._summarization(
                    run,
                    backend,
                    emitter,
                    kit,
                    agent=member.name,
                    model=member_model,
                    profile=member_profile,
                    reservation=reservation,
                )
            )
        # C2: inside the guardrail, so the nudge is never checked as input.
        # After summarization, so it counts the history the model gets.
        member_middleware.append(ReflectionCadenceMiddleware())
        if last_step:
            # Crew economy C3: answer now; inside the guardrail like the nudge.
            member_middleware.append(
                LastStepMiddleware(
                    tool_choice_none=forbids_tools_by_choice(
                        str(member_profile.get("provider", ""))
                    )
                )
            )
        # T4: last = innermost, so it wraps the model call itself and
        # counts a guardrail `regenerate`'s second call too. This is the
        # only place a member's spend is visible — its messages never
        # reach the lead's `updates` stream (see `usage_middleware`).
        await self._register_member_usage(
            emitter, member.name, member_profile, kit.rates_by_profile
        )
        member_middleware.append(
            MemberUsageMiddleware(
                member=member.name,
                report=emitter.on_member_usage,
                over_budget=lambda: emitter.over_cost_budget,
            )
        )
        member_middleware.append(UniqueToolCallIdsMiddleware())  # O10, as the lead's
        if reservation is not None:
            # S4d: innermost of all, beside the model; only in a member's own step.
            member_middleware.append(reservation)
        return SubAgent(
            name=member.name,
            description=member.description or f"Crew member {member.name}.",
            system_prompt=await self._member_prompt(run.workspace_id, member),
            model=member_model,
            tools=member_tools,
            middleware=member_middleware,
        )

    async def _general_subagent(self, emitter: CrewEventEmitter, kit: _MemberKit) -> SubAgent:
        """The ad-hoc general-purpose member (§5.1, per-crew opt-in).

        T4: it spends the lead's model on the lead's rate but is no more
        visible on the stream than a named member, so it is metered under its
        own name rather than left as the one remaining hole in the segment's
        accounting."""
        general = str(GENERAL_PURPOSE_SUBAGENT["name"])
        await self._register_member_usage(emitter, general, kit.lead_profile, kit.rates_by_profile)
        return SubAgent(
            {
                **GENERAL_PURPOSE_SUBAGENT,
                "model": kit.lead_model,
                "tools": [],
                "middleware": [
                    kit.progress,
                    kit.failures,
                    MemberEventMiddleware(member=general, sink=emitter),
                    ToolArgumentsMiddleware({}),
                    *([kit.guard] if kit.guard is not None else []),
                    MemberUsageMiddleware(
                        member=general,
                        report=emitter.on_member_usage,
                        over_budget=lambda: emitter.over_cost_budget,
                    ),
                ],
            }
        )

    async def _member_graph(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        step: _MemberStep,
        clock: _TurnClock,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef],
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
        backend: ObjectStoreBackend | None = None,
    ) -> tuple[Any, UntrustedLedger]:
        """Crew step mode S4b: one member's agent as its own checkpointed
        graph, for a step its `CrewMemberWorkflow` child runs. The stack is the
        one the lead's `task` tool runs in process (`_member_subagent`), so the
        two paths cannot drift. Returns the ledger too: whether the member read
        outside content goes back to the lead with its reply (CE5)."""
        lead_model, lead_profile = await self._routed_model(
            run.workspace_id, config.model_profile, config.model_tier
        )
        kit = _MemberKit(
            lead_model=lead_model,
            lead_profile=lead_profile,
            progress=ProgressMiddleware(emitter.progress),
            failures=ToolFailureMiddleware(),
            guard=await self._guardrail_middleware(run, emitter),
            untrusted_ids=_untrusted_ids(config),
            ledger=UntrustedLedger(),
            rates_by_profile={},
            budgeter=config.context_budgeter,
        )
        member = next((m for m in config.members if m.name == step.name), None)
        if member is not None:
            spec = await self._member_subagent(
                member,
                run,
                clock,
                emitter,
                tool_runtime,
                binary_sink,
                kit,
                key_scope=step.scope,
                reservation=reservation,
                backend=backend,
                last_step=step.last_step,
            )
        elif config.allow_general_subagents and step.name == GENERAL_PURPOSE_SUBAGENT["name"]:
            spec = await self._general_subagent(emitter, kit)
            if reservation is not None:
                spec["middleware"] = [*spec.get("middleware", []), reservation]
        else:
            # The lead's parking `task` refuses an unknown member, so only a
            # crew edited mid-run gets here.
            raise TamtreeRunError.of(
                "workflow.invalid_definition", f"the crew has no member named {step.name!r}"
            )
        graph = create_agent(
            model=spec["model"],
            tools=spec["tools"],
            system_prompt=spec["system_prompt"],
            middleware=spec.get("middleware", []),
            name=spec["name"],
            checkpointer=self._threads.saver,
        )
        return graph, kit.ledger

    async def _agent_profile(
        self,
        workspace_id: str,
        config: CrewConfig,
        member_step: _MemberStep | None,
        lead_profile: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Crew economy C1: the profile a step's agent calls on — a member's
        own when it names one, else the lead's — for its output limit."""
        member = (
            next((m for m in config.members if m.name == member_step.name), None)
            if member_step is not None
            else None
        )
        if member is not None and (member.model_profile or member.model_tier):
            route = await self._models.resolve_route(
                workspace_id, tier=member.model_tier, profile_name=member.model_profile
            )
            return dict(route[0]) if route else {}
        return dict(lead_profile or {})

    async def _summarization(
        self,
        run: _SegmentRun,
        backend: ObjectStoreBackend,
        emitter: CrewEventEmitter,
        kit: _MemberKit,
        *,
        agent: str,
        model: BaseChatModel,
        profile: dict[str, Any],
        reservation: AgentMiddleware[Any, Any, Any] | None,
    ) -> SummarizationMiddleware:
        """Crew economy B3: one agent's summarisation, the lead's or a
        member's, from the crew's `ContextBudgeter` (its defaults when it has
        none). Built from the library's public constructor so the trigger and
        keep are explicit; argument truncation keeps the factory's defaults.

        The summary model is `summarization_profile`'s when set, else the
        agent's own. Its calls are metered under `<agent>-summary` at that
        model's rates and held on the agent's reservation (`SummaryMeter`):
        made inside the middleware's own wrap, they reach neither."""
        budgeter = kit.budgeter or ContextBudgeter()
        summary_model, summary_profile = model, profile
        if budgeter.summarization_profile:
            summary_model, summary_profile = await self._routed_model(
                run.workspace_id, budgeter.summarization_profile
            )
        name = f"{agent}-summary"
        await self._register_member_usage(emitter, name, summary_profile, kit.rates_by_profile)
        meter = SummaryMeter(
            name=name,
            report=emitter.on_member_usage,
            rates=lambda: emitter.rates_for(name),
            over_budget=lambda: emitter.over_cost_budget,
            reservation=reservation if isinstance(reservation, CostReservationMiddleware) else None,
        )
        # A copy: the agent's own calls must not carry the meter.
        metered = summary_model.model_copy(
            update={"callbacks": [*(summary_model.callbacks or []), meter]}  # type: ignore[misc]
        )
        return SummarizationMiddleware(
            metered,
            backend=backend,
            trigger=("tokens", budgeter.summarize_at_tokens),
            keep=("messages", budgeter.keep_recent_turns * 2),
            # O9: written from everything dropped, not a tail that must start
            # on a human message (a member's thread has one, at the start).
            trim_tokens_to_summarize=None,
            truncate_args_settings=compute_summarization_defaults(model)["truncate_args_settings"],
        )

    async def _register_member_usage(
        self,
        emitter: CrewEventEmitter,
        member: str,
        profile: dict[str, Any],
        cache: dict[tuple[str, str], dict[str, Any] | None],
    ) -> None:
        """T4: declare a member's provider/model/rates on the emitter, so its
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
        """OB-T2: store each model call's prompt and response, and announce it
        on the §17.4 stream.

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
        """Conversation debugging T6b: write a tool result whose trace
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
        """P7.4: merge this segment's recorded tool calls into the run's
        `toolcalls.json`. Deduped by the deterministic §17.6 idempotency key,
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
                # G1: only retrieval tools carry passages; every other call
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
            # CE10: every ingress writes this doc, and a Crew step stages its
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
        """H1 (conversation-debugging L2): the earlier turns a crew test case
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

    @staticmethod
    def _pending_interrupts(state: Any) -> list[Any]:
        """Every interrupt still waiting on the thread (Phase H S1). The lead
        can pause on several calls in one turn — two `run_pipeline` calls,
        say — and each is its own task with its own interrupt. A task that
        already has a result was resumed by an earlier, partial resume:
        LangGraph still lists its interrupt, but it is not waiting."""
        waiting: list[Any] = []
        for task in getattr(state, "tasks", ()) or ():
            if getattr(task, "result", None) is not None:
                continue
            waiting.extend(getattr(task, "interrupts", ()) or ())
        return waiting

    @classmethod
    def _is_tool_call(cls, pending: Any) -> bool:
        """A pause the workflow resolves itself (`run_pipeline`, `code_run`,
        a parked tool in step mode), as opposed to a wait for a person."""
        return (
            cls._pipeline_call_view(pending) is not None
            or code_run_view(pending) is not None
            or tool_call_view(pending) is not None
            or delegate_call_view(pending) is not None
        )

    @classmethod
    def _parked(cls, waiting: list[Any]) -> Any | None:
        """The one interrupt a segment reports when it parks: the first wait
        for a person if there is one, else the first call. A person's answer
        resumes only their wait; the calls beside it pause again on the next
        segment and go to the workflow then (S1)."""
        for pending in waiting:
            if not cls._is_tool_call(pending):
                return pending
        return waiting[0] if waiting else None

    @classmethod
    def _abandoned(cls, waiting: list[Any], value: Any) -> bool:
        """Whether the thread's waiting calls were left by a turn that stopped
        (a Stop, a cancel, a failed turn) and this segment brings a chat
        message rather than their answers. In step mode every tool and
        delegation parks, so a turn that never resumed leaves its calls as
        interrupts; resuming them with the next message would hand it to the
        lead as a tool's result. The workflow answers its calls with dicts
        (`{output}`, `{error}`, `{ok, …}`, or keyed by interrupt id); a chat
        turn is a string, or a dict carrying its `message`. A wait for a
        person is never abandoned: a message is how it gets answered."""
        if not waiting or not all(cls._is_tool_call(pending) for pending in waiting):
            return False
        if isinstance(value, str):
            return True
        return (
            isinstance(value, dict)
            and "message" in value
            and not set(value) <= {pending.id for pending in waiting}
        )

    @classmethod
    def _pending_interrupt(cls, state: Any) -> Any | None:
        return cls._parked(cls._pending_interrupts(state))

    @classmethod
    def _tool_call_view(cls, pending: Any) -> dict[str, Any]:
        """One parked call of a `tool_calls` segment (S1): the interrupt id
        the workflow keys its resume value by, and the call's payload."""
        pipeline_call = cls._pipeline_call_view(pending)
        if pipeline_call is not None:
            return {"id": pending.id, "kind": "pipeline_call", "pipeline_call": pipeline_call}
        tool = tool_call_view(pending)
        if tool is not None:
            return {"id": pending.id, "kind": "tool", "tool": tool}
        delegate = delegate_call_view(pending)
        if delegate is not None:
            return {"id": pending.id, "kind": "delegate", "delegate": delegate}
        return {"id": pending.id, "kind": "code_run", "code_run": code_run_view(pending)}

    @staticmethod
    def _pipeline_call_view(pending: Any) -> dict[str, Any] | None:
        """The `run_pipeline` interrupt payload ({"flow_id", "input"}) when
        the pending interrupt is a pipeline-as-tool call (P4.10c) — None for
        every other interrupt kind."""
        value = getattr(pending, "value", None)
        if isinstance(value, dict) and value.get("kind") == "pipeline_call":
            return {"flow_id": value.get("flow_id"), "input": value.get("input")}
        return None

    @staticmethod
    def _interrupt_view(pending: Any) -> tuple[str, str, dict[str, Any] | None]:
        """(human_kind, prompt, pending_tool) for a pending interrupt
        (§6.8): the HiL middleware's HITLRequest is an `approval`; the
        `request_human_input` tool (and anything else) is an `input`."""
        value = getattr(pending, "value", None)
        if isinstance(value, dict) and value.get("action_requests"):
            request = value["action_requests"][0]
            name = str(request.get("name", "tool"))
            args = dict(request.get("args", {}))
            prompt = str(request.get("description") or f"Approve running {name}?")
            return "approval", prompt, {"name": name, "args": args}
        question = value.get("prompt") if isinstance(value, dict) else None
        # T2.1: `choices` rides the `input` interrupt only when the flow
        # author supplied it (`request_human_input`'s optional arg) — an
        # absent/empty list keeps `pending_tool` exactly `None`, byte-
        # identical to a pre-T2.1 payload.
        choices = value.get("choices") if isinstance(value, dict) else None
        pending_tool = {"choices": choices} if choices else None
        return "input", str(question or "Waiting for you."), pending_tool

    @classmethod
    def _resume_command(cls, pending: Any, value: str | dict[str, Any] | None) -> Command[Any]:
        """Map the seam's resume value onto what the interrupt expects
        (§6.8). A pipeline-as-tool call resumes with the child's result dict
        verbatim (P4.10c). `input` interrupts take the reply text. `approval`
        gates take a HITLResponse decision list — one decision applied to
        every gated call of the turn; anything that is not an explicit
        decision (plain text, a timeout default) REJECTS: the gate never
        auto-approves (SEC-F3)."""
        if cls._is_tool_call(pending):
            return Command(resume=value if value is not None else {})
        kind, _, tool = cls._interrupt_view(pending)
        if kind != "approval":
            if isinstance(value, dict):
                value = str(value.get("message", ""))
            return Command(resume=value if value is not None else "")
        requests = getattr(pending, "value", {}).get("action_requests", [])
        decision_value = value.get("decision") if isinstance(value, dict) else None
        message = value.get("message", "") if isinstance(value, dict) else str(value or "")
        decision: dict[str, Any]
        if decision_value == "approve":
            decision = {"type": "approve"}
        elif decision_value == "edit":
            args = value.get("args") if isinstance(value, dict) else None
            edited = dict(args) if isinstance(args, dict) else (tool or {}).get("args", {})
            decision = {
                "type": "edit",
                "edited_action": {"name": (tool or {}).get("name", ""), "args": edited},
            }
        elif decision_value == "respond":
            decision = {"type": "respond", "message": message}
        else:  # reject — explicit, or any non-decision input
            decision = {"type": "reject"}
            if message:
                decision["message"] = message
        return Command(resume={"decisions": [dict(decision) for _ in requests]})

    @staticmethod
    async def _stream_steps(
        graph: Any,
        input_: Any,
        thread_cfg: Any,
        interrupt_before: list[str] | None,
        go_on: Callable[[], bool],
    ) -> AsyncGenerator[Any, None]:
        """The segment's `updates` stream. In step mode (S4) a segment that
        reached the breakpoint before making any model call (it delivered a
        new message, or resumed parked calls) streams once more from it, so
        every step makes its one call. Each stream is closed however the
        caller stops reading: breaking at the budget must not leave the run
        loop (and its pending checkpoint write) dangling on the saver
        connection."""
        for attempt in range(2):
            stream = graph.astream(
                input_ if attempt == 0 else None,
                config=thread_cfg,
                stream_mode="updates",
                interrupt_before=interrupt_before,
            )
            try:
                async for chunk in stream:
                    yield chunk
            finally:
                await stream.aclose()
            if not go_on():
                return

    @classmethod
    def _resume_for(
        cls, waiting: list[Any], parked: Any, value: str | dict[str, Any] | None
    ) -> Command[Any]:
        """The resume for a thread with `waiting` interrupts (S1). A value
        keyed by interrupt id (`{interrupt_id: value}`, a `tool_calls`
        segment's answers) resumes each of those interrupts, each mapped as
        `_resume_command` maps a single one. Any other value answers the
        `parked` interrupt: as a bare value when it is the only one waiting
        (unchanged from before S1), else keyed to it — LangGraph refuses a
        bare resume while several interrupts wait."""
        by_id = {pending.id: pending for pending in waiting}
        if isinstance(value, dict) and value and set(value) <= set(by_id):
            return Command(
                resume={
                    interrupt_id: cls._resume_command(by_id[interrupt_id], answer).resume
                    for interrupt_id, answer in value.items()
                }
            )
        command = cls._resume_command(parked, value)
        if len(waiting) <= 1:
            return command
        return Command(resume={parked.id: command.resume})

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Reserve | None = None,
    ) -> dict[str, Any]:
        """One crew segment. `reserve` (crew step mode S4d): the activity's
        atomic hold on the run's cost cap, asked before every model call with
        that step's estimate so far; given only in step mode with a cap."""
        seg = _SegmentInput.model_validate(segment)
        run = seg.run
        definition = await self._definition(run)
        config = await crew_config_from_flow(
            definition, self._registry, agents=self._agents, workspace_id=run.workspace_id
        )

        member_step = seg.member  # S4b: a member's step in its own child workflow
        # Crew economy B1: a member's step reads and writes only its own doc.
        # Members run at once and a doc is written back whole, so a shared one
        # would keep only the last writer's files.
        fs_key = (
            crew_member_fs_key(
                run.workspace_id, run.run_id, member_step.lead_turn, member_step.call_id
            )
            if member_step is not None
            else crew_fs_key(run.workspace_id, run.run_id)
        )
        backend = ObjectStoreBackend(await self._store.get_json(fs_key) or {})
        # Phase H S2: the run's turn count at this segment, not at this
        # workflow generation. `start_turns` moves only on Continue-As-New, so
        # every segment between restarted the clock: the §17.6 idempotency key
        # and the delegation step ids repeated across segments.
        first_turn = max(seg.segment_seq, run.start_turns)
        clock = _TurnClock(first_turn)
        # P14 T6: refs for any binary a tool wrote this segment, shared across
        # the lead and every member (like `clock`); attached to the crew's
        # final-answer output so a downstream Save Asset can persist them.
        binary_sink: dict[str, BinaryRef] = {}
        # P4.9: everything in the segment prices at the lead profile's rate —
        # the primary (first) candidate of the lead's route (P6.6). A cascade
        # that fails over to a cheaper/pricier profile mid-segment is a flat
        # approximation in v1, same class as the existing single-rate estimate.
        lead_route = await self._models.resolve_route(
            run.workspace_id, tier=config.model_tier, profile_name=config.model_profile
        )
        lead_profile = lead_route[0] if lead_route else None
        rates = None
        if lead_profile is not None:
            rates = await _crew_rates(
                self._models, str(lead_profile["provider"]), str(lead_profile["model"])
            )
        # The emitter exists before the graph: the P7.1 guardrail middleware
        # publishes its decisions through it.
        emitter = CrewEventEmitter(
            run_id=run.run_id,
            workspace_id=run.workspace_id,
            sink=self._events,
            rates=rates,
            cost_budget_usd=(
                Decimal(str(seg.cost_budget_usd)) if seg.cost_budget_usd is not None else None
            ),
            usage_base=(
                (seg.usage_base.tokens_in, seg.usage_base.tokens_out, seg.usage_base.total_cost_usd)
                if seg.usage_base is not None
                else None
            ),
            iteration_base=member_step.lead_turn if member_step is not None else first_turn,
        )
        if member_step is not None:
            emitter.carry_member_events(
                member_step.call_id, member_step.events_shown, member_step.events_hidden
            )
        # P7.4 simulate mode: wrap the runtime so side-effecting tools return
        # mocks (never real effects) and every call is recorded for the
        # eval assertions.
        recorder: SimulatedToolRuntime | None = None
        tool_runtime = self._tool_runtime
        if run.simulate:
            recorder = SimulatedToolRuntime(inner=tool_runtime)
            tool_runtime = recorder
        await _drop_unavailable_builtins(config, tool_runtime, run.workspace_id)
        ledger: UntrustedLedger | None = None
        reservation = (
            CostReservationMiddleware(
                reserve=reserve,
                rates=lambda: emitter.rates_for(member_step.name if member_step else None),
                refuse=emitter.refuse_cost,
                output_tokens=output_allowance(
                    (await self._agent_profile(run.workspace_id, config, member_step, lead_profile))
                    .get("params", {})
                    .get("max_tokens"),
                    seg.output_allowance,
                ),
            )
            if reserve is not None
            else None
        )
        if member_step is not None:
            graph, ledger = await self._member_graph(
                config,
                run,
                member_step,
                clock,
                emitter,
                tool_runtime,
                binary_sink,
                reservation,
                backend,
            )
        else:
            recall_query = await self._current_user_message(seg, run)
            graph = await self._build_graph(
                config,
                run,
                backend,
                clock,
                recall_query,
                emitter,
                tool_runtime,
                binary_sink,
                reservation,
            )
        if seg.cost_budget_usd is not None and seg.segment_seq == 0 and member_step is None:
            await _warn_unenforced_cap(emitter, lead_profile, rates)
        thread_cfg = self._threads.config_for(run.workspace_id, seg.thread_id)

        state = await graph.aget_state(thread_cfg)
        waiting = self._pending_interrupts(state)
        pending = self._parked(waiting)
        if pending is not None and self._abandoned(waiting, seg.resume_value):
            # The message goes in as a new one (or, on a retry, is found
            # already there) and the calls are answered as interrupted.
            pending = None
        has_checkpoint = bool(getattr(state, "values", None))
        # E2: the passages earlier steps numbered, so this step's answer can
        # cite them and its own searches number on from them.
        clock.citations.seed((getattr(state, "values", None) or {}).get("messages", []))
        if member_step is None:
            # S4b: the delegations this step may close were made in an earlier one.
            emitter.remember_delegations((getattr(state, "values", None) or {}).get("messages", []))
        # Crew segment resilience A2: the segment's user message carries an id
        # that is the same on every attempt, so a retry can tell that its
        # message already went in and resume from the checkpoint instead.
        # Appending it again made `PatchToolCallsMiddleware` cancel every
        # delegation the dead attempt had in flight — finished ones included.
        message_id = (
            run.input_message_id or run.retry_message_id or f"{run.run_id}:{seg.segment_seq}"
        )
        input_: Any
        if pending is not None:
            # Resume = `Command(resume=value)` against the same thread (§6.4);
            # timeout defaults arrive here exactly like a human reply.
            input_ = self._resume_for(waiting, pending, seg.resume_value)
        elif member_step is not None:
            # S4b: a member's thread opens on its brief, once. Its id is the
            # delegation's, so a retried first step finds it already there.
            # After that a step only goes on from the checkpoint.
            input_ = (
                None
                if has_checkpoint
                else {
                    "messages": [
                        {
                            "role": "user",
                            "content": member_step.brief,
                            "id": f"{member_step.call_id}:brief",
                        }
                    ]
                }
            )
        elif not has_checkpoint:
            attachments = self._resume_attachments(seg.resume_value)
            if isinstance(seg.resume_value, str):
                opener = seg.resume_value
            elif isinstance(seg.resume_value, dict):
                opener = str(seg.resume_value.get("message") or "")
            else:
                opener = ""
            # An image-only turn keeps an empty opener (just the image blocks);
            # a truly empty non-chat opener still falls back to the trigger doc.
            from_trigger = not opener and not attachments
            text_ = opener or ("" if attachments else await self._initial_message(run))
            # H1 (conversation-debugging L2): a case saved from a later turn
            # replays the turns before it, from the trigger doc, ahead of
            # its message.
            history = await self._trigger_history(run) if from_trigger else []
            input_ = {
                "messages": [
                    *(
                        {
                            "role": turn["role"],
                            "content": turn["content"],
                            "id": f"{message_id}:h{i}",
                        }
                        for i, turn in enumerate(history)
                    ),
                    {
                        "role": "user",
                        "content": await self._user_content(text_, attachments),
                        "id": message_id,
                    },
                ]
            }
        elif seg.resume_value is not None and not _is_chat_turn(seg.resume_value):
            # A retried step whose resume already went in: what it answered is
            # checkpointed and nothing waits. Its value is the workflow's (the
            # parked calls' answers, a pipeline's or `code_run`'s outcome, a
            # decision), never a message, so it goes on from the checkpoint.
            input_ = None
        elif seg.resume_value is not None and _has_message(state, message_id):
            # A retry: an earlier attempt already added this segment's message.
            # `None` re-runs only what the checkpoint left pending — the `task`
            # calls that had not returned; those that had are pending writes.
            input_ = None
        elif seg.resume_value is not None:
            attachments = self._resume_attachments(seg.resume_value)
            content_text = (
                seg.resume_value
                if isinstance(seg.resume_value, str)
                else str(seg.resume_value.get("message", ""))
            )
            input_ = {
                "messages": [
                    {
                        "role": "user",
                        "content": await self._user_content(content_text, attachments),
                        "id": message_id,
                    }
                ]
            }
        else:
            input_ = None  # continue from the last checkpoint (turn-budget rollover)

        turns_used = 0
        delegations: list[tuple[int, str]] = []  # (the run's turn, member)
        interrupted = False
        cost_capped = False
        pending_interrupt: tuple[str, str, dict[str, Any] | None] | None = None
        # Crew step mode S4: the segment stopped at the breakpoint before the
        # lead's next model call. A step boundary, not a wait.
        at_step_boundary = False

        async def _emit_interrupt() -> None:
            nonlocal pending_interrupt, at_step_boundary
            if pending_interrupt is not None:
                return  # several calls interrupted in one step: asked once
            state_now = await graph.aget_state(thread_cfg)
            pending = self._pending_interrupt(state_now)
            if pending is None:
                at_step_boundary = True
                return
            if pending is None or self._is_tool_call(pending):
                # A pipeline-as-tool or `code_run` call is not a human wait —
                # no awaiting_human event; the workflow drives it (P4.10c, CE15).
                return
            pending_interrupt = self._interrupt_view(pending)
            human_kind, prompt, pending_tool = pending_interrupt
            await emitter.on_awaiting_human(kind=human_kind, prompt=prompt, payload=pending_tool)

        # A5: what the thread already held, so a node that re-emits the history
        # cannot count it again (`fresh_updates`).
        seen: set[str] = {
            message.id
            for message in (getattr(state, "values", None) or {}).get("messages", [])
            if getattr(message, "id", None)
        }
        # Crew step mode S4: one model call per step. The graph stops at a
        # breakpoint before the lead's model node, so a step is one call plus
        # the tools it made (parked ones park, S3). Resuming from the
        # breakpoint passes it; a segment that starts on a new message or a
        # resume reaches it before any call, and goes on once (below).
        interrupt_before = [_MODEL_NODE]
        if _MODEL_NODE not in graph.nodes:
            raise TamtreeRunError.of(
                "platform.unexpected", f"step mode needs the lead's {_MODEL_NODE!r} node"
            )
        token_token = set_token_sink(emitter.on_token_delta)
        # S4b: a member's step runs inside its delegation, as it does inside
        # the lead's `task` call in process: its tokens are not the lead's
        # answer, and its events and guardrail decisions name the delegation.
        delegation = (
            Delegation(member_step.call_id, member_step.name) if member_step is not None else None
        )
        delegation_token = set_delegation(delegation) if delegation is not None else None
        # Answer delivery B1: every frame a lead or member call streams stamps
        # progress, so a long silent-looking call is not taken for a hang.
        activity_token = set_activity_hook(emitter.progress.touch)
        # A step makes one try: its retry is the activity's, so the provider
        # limiter (H-5b) sees every call.
        retries_token = set_provider_retries(0)
        limiter_token = set_provider_limiter(self._provider_limiter, rpm=self._provider_rpm)
        capture_token = (
            set_capture_sink(self._capture_sink(seg, emitter)) if seg.capture_prompts else None
        )
        result_token = set_result_writer(self._result_writer(seg)) if seg.capture_prompts else None

        def beat() -> None:
            # A3: every beat carries the usage so far. Temporal keeps the last
            # details across attempts, so an attempt that dies without
            # returning still has its spend recorded (`run_crew_segment`).
            heartbeat({"usage_steps": _usage_steps(run, seg, emitter, lead_profile, warn=False)})

        # Crew segment resilience A1: the per-superstep beat below is not
        # enough on its own — a parallel delegation is one superstep, as long
        # as its slowest member — so a ticker beats while anything moves, and
        # fails the segment itself when nothing does (`progress.py`).
        steps = self._stream_steps(
            graph,
            input_,
            thread_cfg,
            interrupt_before,
            lambda: at_step_boundary and turns_used == 0,
        )
        async with heartbeating(beat, emitter.progress):
            try:
                async for chunk in steps:
                    update = fresh_updates(chunk, seen)
                    at_step_boundary = False
                    if member_step is None:
                        stopped = await map_stream_chunk(
                            emitter, update, on_interrupt=_emit_interrupt
                        )
                    else:
                        # S4b: a member's steps, spend and result are reported
                        # by its own middleware (CE1, T4), as in process. The
                        # lead's mapping would count them as the lead's.
                        stopped = await _interrupt_only(update, _emit_interrupt)
                    # Per superstep (§6.5), once the chunk is counted: the SDK
                    # sends the first beat at once and throttles the rest (to
                    # 60 s here), so the first must already carry the spend.
                    beat()
                    if stopped and at_step_boundary:
                        continue  # `_stream_steps` decides whether to go on
                    if stopped:
                        # Read on to the end of the superstep. LangGraph
                        # reports each task's interrupt as it happens, so
                        # breaking at the first one closed the stream and
                        # cancelled a parallel call still on its way to its
                        # own interrupt; it re-ran a step later, after its
                        # siblings, instead of beside them.
                        interrupted = True
                        continue
                    for payload in update.values():
                        messages = payload.get("messages") if isinstance(payload, dict) else None
                        for message in messages or []:
                            if isinstance(message, AIMessage):
                                turns_used += 1  # one lead model call = one turn
                                clock.turn += 1
                                for call in message.tool_calls:
                                    if call.get("name") == "task":
                                        member = str(
                                            call.get("args", {}).get("subagent_type", "unknown")
                                        )
                                        delegations.append((clock.turn, member))
                    if backend.dirty:
                        await self._store.put_json(fs_key, backend.files)
                        backend.dirty = False
                    if emitter.over_cost_budget:
                        # CE13: stop at this superstep. Members stopped calling
                        # their models the moment the cap was crossed; this ends
                        # the lead's loop too. The usage rows below still record
                        # everything that was spent.
                        cost_capped = True
                        break
            finally:
                # The freshest totals: an attempt that fails records these.
                beat()
                reset_token_sink(token_token)
                if delegation_token is not None:
                    reset_delegation(delegation_token)
                reset_activity_hook(activity_token)
                reset_provider_retries(retries_token)
                reset_provider_limiter(limiter_token)
                if capture_token is not None:
                    reset_capture_sink(capture_token)
                if result_token is not None:
                    reset_result_writer(result_token)
                # Closes the graph stream now, not when the generator is
                # collected (see `_stream_steps`).
                await steps.aclose()

        if backend.dirty:
            await self._store.put_json(fs_key, backend.files)
            backend.dirty = False
        if recorder is not None and recorder.calls:
            await self._persist_tool_calls(run, recorder)

        state = await graph.aget_state(thread_cfg)
        waiting = self._pending_interrupts(state)
        pending = self._parked(waiting)
        result: dict[str, Any] = {"turns_used": turns_used}
        pipeline_call = self._pipeline_call_view(pending) if pending is not None else None
        code_call = code_run_view(pending) if pending is not None else None
        # S1: several calls parked at once. `_parked` puts a wait for a person
        # first, so this holds only when every waiting interrupt is a call.
        # A parked tool (S3) always goes this way, even alone: `tool_calls` is
        # the one kind that carries it.
        tool_calls = (
            [self._tool_call_view(item) for item in waiting]
            if pending is not None
            and self._is_tool_call(pending)
            and (
                len(waiting) > 1
                or tool_call_view(pending) is not None
                or delegate_call_view(pending) is not None
            )
            else []
        )
        # What the lead last said, for a segment that stops short of an
        # answer — the run may end on it (a cost cap, or a turn limit whose
        # author chose "Return the last answer").
        last_said = next(
            (
                str(message.content)
                for message in reversed(state.values.get("messages", []))
                if isinstance(message, AIMessage) and message.content
            ),
            "",
        )
        if cost_capped:
            result |= {"kind": "cost_cap", "answer": last_said}
        elif tool_calls:
            # S1: the workflow runs each call and resumes this thread with
            # `{interrupt_id: result}` for all of them in one step.
            result |= {"kind": "tool_calls", "tool_calls": tool_calls}
        elif pipeline_call is not None:
            # P4.10c: parked on a `run_pipeline` call — the workflow runs the
            # child pipeline and resumes this segment with its result.
            result |= {"kind": "pipeline_call", "pipeline_call": pipeline_call}
        elif code_call is not None:
            # CE15: parked on a `code_run` call — the workflow runs it on
            # engine-workers and resumes this segment with the result.
            result |= {"kind": "code_run", "code_run": code_call}
        elif pending is not None or interrupted:
            if pending_interrupt is not None:
                human_kind, prompt, pending_tool = pending_interrupt
            elif pending is not None:
                human_kind, prompt, pending_tool = self._interrupt_view(pending)
                await emitter.on_awaiting_human(
                    kind=human_kind, prompt=prompt, payload=pending_tool
                )
            else:
                human_kind, prompt, pending_tool = "input", "Waiting for you.", None
            result |= {
                "kind": "awaiting_human",
                "prompt": prompt,
                "human_kind": human_kind,
                "pending_tool": pending_tool,
            }
        elif getattr(state, "next", ()):
            result |= {"kind": "turn_budget", "answer": last_said}
        else:
            messages = state.values.get("messages", [])
            structured = structured_answer(messages)
            if structured is not None:
                # CE14: the object is the step's output; the chat still gets
                # text — what the lead said with it, or its prose field.
                said = messages[-2].text.strip()
                answer = said or answer_text(
                    structured, output_schema(run.output_schema or config.output_schema)
                )
                if not said:
                    # Answer delivery A2: nothing streamed with the call, so
                    # the chat would close an empty bubble. Publish the text
                    # through the emitter: the segment's token sink is reset.
                    await emitter.on_token_delta(answer)
                result |= {"kind": "final_answer", "answer": answer, "structured": structured}
            else:
                answer = next(
                    (
                        str(message.content)
                        for message in reversed(messages)
                        if isinstance(message, AIMessage) and message.content
                    ),
                    "",
                )
                result |= {"kind": "final_answer", "answer": answer}
            # E2: the passages the answer's `[n]` markers point to, published
            # after its tokens and carried on the result.
            cited = clock.citations.resolve(answer)
            if cited:
                result["citations"] = cited
                await emitter.on_citations(cited)
        if delegation is not None:
            # S4b: the cap's counts go on to the member's next step.
            shown, hidden = emitter.member_events(delegation.delegation_id)
            result["member_events"] = {"shown": shown, "hidden": hidden}
            if result.get("kind") == "final_answer":
                # CE5: whether the member read outside content travels back
                # to the lead with its reply.
                # The ledger is filled by the detector's `before_model`, which
                # runs in the step that reaches the breakpoint, not always the
                # one that answers: after an in-process tool call (`think`,
                # `read_file`) the answering step starts at the model node. The
                # thread's checkpointed flag holds across steps.
                result["read_untrusted"] = bool(state.values.get("untrusted_read")) or (
                    ledger is not None and delegation.delegation_id in ledger.delegations
                )
                await emitter.close_member_delegation(delegation)
        if binary_sink:
            # P14 T6/F1: refs only (§6.2). Attach on EVERY segment kind — a
            # segment that produced binary then parked (awaiting_human,
            # pipeline_call) or hit the turn budget must still surface its
            # refs. The workflow accumulates them across segments so the crew
            # node's output item carries the full set (a downstream Save Asset
            # then persists the bytes).
            result["binary"] = {
                name: ref.model_dump(mode="json") for name, ref in binary_sink.items()
            }
        result["steps"] = [
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": node_id,
                "node_type": "crew.delegate",
                "step_index": turn,
                "status": "succeeded",
            }
            for node_id, turn in _delegation_step_ids(delegations)
        ]
        result["steps"].extend(_usage_steps(run, seg, emitter, lead_profile, warn=True))
        await self._prune_thread(thread_cfg)
        return result

    async def _prune_thread(self, thread_cfg: dict[str, Any]) -> None:
        """H-5b (ADR L10): a step's thread keeps its last `CHECKPOINTS_KEPT`
        checkpoints, so the store grows with the thread, not with every step
        it ever took. Best-effort: a missed prune is caught up by the next."""
        try:
            await self._threads.prune(
                thread_cfg["configurable"]["thread_id"], keep_last=CHECKPOINTS_KEPT
            )
        except Exception:
            _log.warning("crew thread prune failed", exc_info=True)
