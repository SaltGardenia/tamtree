"""The stores and sources a crew runner reads through: the seams the
server and the tests fill in.
"""

from typing import Any, Protocol, runtime_checkable

from tamtree_kernel import FlowDefinition
from tamtree_kernel.guardrails import (
    GuardrailEventRecord,
    GuardrailRule,
)


@runtime_checkable
class ObjectStore(Protocol):
    async def put_json(self, key: str, value: Any) -> None: ...

    async def get_json(self, key: str) -> Any | None: ...

    # Chat attachment bytes (uploads) the harness fetches at segment build.
    async def get_bytes(self, key: str) -> bytes | None: ...

    # A tool that produced binary output writes it here (refs, never
    # bytes, ride back through the segment result).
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
        """The ordered model-profile candidates for one model call
        (cascade). Pin (`profile_name`) → tier route → workspace default;
        empty only when an explicit pin does not resolve."""
        ...

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        """`{"input_per_1k": Decimal, "output_per_1k": Decimal}` from
        the price book — None leaves segment cost at 0."""
        ...


@runtime_checkable
class SkillStore(Protocol):
    """Resolves pinned `skill_version_id`s to their stored versions.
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

    `version_id` is a published flow's pin; the resolver reads that
    version, falling back to the active one when the pin is not this agent's."""

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None: ...

    async def resolve_tools(self, workspace_id: str, tool_ids: list[str]) -> list[dict[str, Any]]:
        """CW-MC 1.2: resolve catalog tool ids to `ToolSpec`-shaped dicts in
        the given order, so a crew member's `tool_ids` are materialized from
        the catalog at build time (not from stale copies frozen in flow JSON).
        This is what keeps the approval gate honest: `side_effecting` is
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

        `mandatory` is every mandatory policy in the workspace, returned
        unconditionally — it is what a member is bound by whether or not it
        attached anything, and it is the reason this is called even for a crew
        whose members reference nothing. Unknown ids are simply absent from the
        maps (the "skip unknown" contract of `resolve_tools`)."""
        ...


@runtime_checkable
class ThreadStore(Protocol):
    """What the runner needs from `TenantCheckpointer`: the saver
    for graph compilation, tenant-derived thread configs, and the per-thread
    erase the GDPR sweep calls."""

    @property
    def saver(self) -> Any: ...

    def config_for(self, workspace_id: str, conversation_id: str) -> dict[str, Any]: ...

    async def erase_conversation(self, workspace_id: str, conversation_id: str) -> None: ...

    async def prune(self, thread_key: str, keep_last: int = 20) -> None: ...


#: Crew step mode H-5b: checkpoints a thread keeps after each
#: step. Only the latest is ever read (resume, and the retry, which resumes
#: the failed turn from it); a one-call step writes about five, so this
#: is the last two steps', kept as a margin.
CHECKPOINTS_KEPT = 10


@runtime_checkable
class GuardrailSource(Protocol):
    """Seam for the crew's inline guardrail tier: the workspace's
    rule overrides, the judge callable (from `guardrail_model_profile`), and
    the append-only `guardrail_events` writer. Structurally the same server
    gateway object the engine's `GuardrailGateway` sees — declared here so
    the ai package never imports the engine (rule 1)."""

    async def rules(
        self, workspace_id: str, *, agent_version_id: str | None = None
    ) -> list[GuardrailRule]: ...

    async def judge(
        self, workspace_id: str, *, run_id: str | None = None, step_id: str | None = None
    ) -> Any | None: ...

    async def record_event(self, record: GuardrailEventRecord) -> None: ...
