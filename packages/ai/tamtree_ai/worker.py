"""ai-worker boot glue: builds the `RuntimeContext.crew` segment runner.

The server resolves this module dynamically (importlib) — a static import
would drag langchain/langgraph into `tamtree_server` and break
rule 3. The runner is also lazy internally: langchain, langgraph and the
Postgres thread store load on the FIRST crew segment, so engine workers
that only ever run pipelines never pay for (or load) the harness stack.
"""

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from tamtree_kernel import PluginRegistry

if TYPE_CHECKING:
    from tamtree_plugin_sdk.tools import ToolRuntime

    from tamtree_ai.composer.runner import ComposerRunner
    from tamtree_ai.crew.harness import CrewSegmentRunner
    from tamtree_ai.crew.seams import (
        AgentSource,
        FlowSource,
        GuardrailSource,
        ObjectStore,
        ProfileSource,
        SkillStore,
    )
    from tamtree_ai.providers.rate_limits import ProviderLimiter
    from tamtree_ai.providers.usage_middleware import Reserve

__all__ = [
    "LazyComposerRunner",
    "LazyCrewSegmentRunner",
    "build_composer_runner",
    "build_crew_runner",
]


class LazyCrewSegmentRunner:
    """Engine `SegmentRunner` implementation that assembles the real
    `CrewSegmentRunner` (thread-store pool + `TenantCheckpointer.setup`)
    on first use."""

    def __init__(
        self,
        *,
        registry: PluginRegistry,
        flows: "FlowSource",
        models: "ProfileSource",
        object_store: "ObjectStore",
        database_url: str,
        events: Any | None = None,
        skills: "SkillStore | None" = None,
        agents: "AgentSource | None" = None,
        tool_runtime: "ToolRuntime | None" = None,
        guardrails: "GuardrailSource | None" = None,
        provider_limiter: "ProviderLimiter | None" = None,
        provider_rpm: int | None = None,
    ) -> None:
        self._registry = registry
        self._provider_limiter = provider_limiter
        self._provider_rpm = provider_rpm
        self._flows = flows
        self._models = models
        self._object_store = object_store
        self._database_url = database_url
        self._events = events
        self._skills = skills
        self._agents = agents
        self._tool_runtime = tool_runtime
        self._guardrails = guardrails
        self._runner: CrewSegmentRunner | None = None
        self._lock = asyncio.Lock()

    async def _build(self) -> "CrewSegmentRunner":
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg import AsyncConnection
        from psycopg.rows import DictRow, dict_row
        from psycopg_pool import AsyncConnectionPool

        from tamtree_ai.crew.checkpointer import TenantCheckpointer
        from tamtree_ai.crew.harness import CrewSegmentRunner

        pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
            self._database_url,
            open=False,
            connection_class=AsyncConnection[DictRow],
            kwargs={
                "autocommit": True,
                "options": "-c search_path=threads",
                "row_factory": dict_row,
            },
        )
        await pool.open()
        # The `threads` schema is created + owned by role `tamtree_threads` in
        # migration 0046; the worker connects as that role and cannot (and
        # need not) CREATE it. `setup()` below creates the checkpointer tables
        # inside it under `search_path=threads`.
        threads = TenantCheckpointer(AsyncPostgresSaver(pool))
        await threads.setup()
        return CrewSegmentRunner(
            registry=self._registry,
            flows=self._flows,
            models=self._models,
            object_store=self._object_store,
            threads=threads,
            events=self._events,
            skills=self._skills,
            agents=self._agents,
            tool_runtime=self._tool_runtime,
            guardrails=self._guardrails,
            provider_limiter=self._provider_limiter,
            provider_rpm=self._provider_rpm,
        )

    async def _get(self) -> "CrewSegmentRunner":
        async with self._lock:
            if self._runner is None:
                self._runner = await self._build()
        return self._runner

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: "Reserve | None" = None,
    ) -> dict[str, Any]:
        # `reserve` is passed only in step mode with a cost cap. Missing it
        # here failed every capped crew in production with a TypeError, because
        # the tests drive `CrewSegmentRunner` directly; see
        # `test_lazy_runner_forwards_the_real_runners_signature`.
        return await (await self._get()).run_segment(segment, heartbeat=heartbeat, reserve=reserve)

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        """Forward the engine's `SegmentRunner.extract_memory`. This
        forwarding was missing until — the real worker wiring raised
        AttributeError (swallowed by the best-effort activity), so per-end-user
        memory extraction silently no-oped outside tests."""
        await (await self._get()).extract_memory(payload)

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        """Forward the engine's `SegmentRunner.erase_threads` (GDPR erase)."""
        await (await self._get()).erase_threads(workspace_id, conversation_ids)


class LazyComposerRunner:
    """The Composer's turn runner, assembled on the first message.

    Same reason as `LazyCrewSegmentRunner`: the server resolves this module by
    importlib, and a worker that never gets a composer message should never
    load langchain/langgraph. Unlike the crew runner there is no thread-store
    pool to build (a composer turn is stateless), so "assembling" is
    just the deferred import.
    """

    def __init__(
        self,
        *,
        registry: PluginRegistry,
        models: "ProfileSource",
        object_store: "ObjectStore",
        events: Any | None = None,
        tool_runtime: "ToolRuntime | None" = None,
        ledger: Any | None = None,
    ) -> None:
        self._registry = registry
        self._models = models
        self._object_store = object_store
        self._events = events
        self._tool_runtime = tool_runtime
        self._ledger = ledger
        self._runner: ComposerRunner | None = None
        self._lock = asyncio.Lock()

    async def _get(self) -> "ComposerRunner":
        async with self._lock:
            if self._runner is None:
                from tamtree_ai.composer.runner import ComposerRunner

                self._runner = ComposerRunner(
                    registry=self._registry,
                    models=self._models,
                    object_store=self._object_store,
                    events=self._events,
                    tool_runtime=self._tool_runtime,
                    ledger=self._ledger,
                )
        return self._runner

    async def run_turn(
        self, turn: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        return await (await self._get()).run_turn(turn, heartbeat=heartbeat)


def build_composer_runner(
    *,
    registry: PluginRegistry,
    models: "ProfileSource",
    object_store: "ObjectStore",
    events: Any | None = None,
    tool_runtime: "ToolRuntime | None" = None,
    ledger: Any | None = None,
) -> LazyComposerRunner:
    """The composer half of worker boot (phase 2 wires it into
    `RuntimeContext`). No `database_url`: a composer turn keeps no state.

    `tool_runtime` is the same seam the crew runner gets, and is what lets a
    turn test-run the code it writes. Optional: a worker without one
    still composes, and says the code was not test-run rather than implying it
    was."""
    return LazyComposerRunner(
        registry=registry,
        models=models,
        object_store=object_store,
        events=events,
        tool_runtime=tool_runtime,
        ledger=ledger,
    )


def build_crew_runner(
    *,
    registry: PluginRegistry,
    flows: "FlowSource",
    models: "ProfileSource",
    object_store: "ObjectStore",
    database_url: str,
    events: Any | None = None,
    skills: "SkillStore | None" = None,
    agents: "AgentSource | None" = None,
    tool_runtime: "ToolRuntime | None" = None,
    guardrails: "GuardrailSource | None" = None,
    provider_limiter: "ProviderLimiter | None" = None,
    provider_rpm: int | None = None,
) -> LazyCrewSegmentRunner:
    """The worker-boot entry point (`tamtree_server.cli` resolves it via
    importlib). `database_url` is a plain psycopg conninfo/DSN — the caller
    strips any SQLAlchemy driver suffix."""
    return LazyCrewSegmentRunner(
        registry=registry,
        flows=flows,
        models=models,
        object_store=object_store,
        database_url=database_url,
        events=events,
        skills=skills,
        agents=agents,
        tool_runtime=tool_runtime,
        guardrails=guardrails,
        provider_limiter=provider_limiter,
        provider_rpm=provider_rpm,
    )
