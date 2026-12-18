"""Production `ToolRuntime` wiring: routes by `ToolSpec.kind` — plus
the simulate-mode wrapper."""

import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import BaseModel, Field
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolRuntime, ToolSpec

from tamtree_ai.tools.mcp_client import AuthResolver, McpHttpToolRuntime

__all__ = [
    "CompositeToolRuntime",
    "RecordedToolCall",
    "SimulatedToolRuntime",
    "run_id_from_tool_key",
    "tool_call_key",
]


def tool_call_key(run_id: str, scope: str, turn: int, call_id: str) -> str:
    """The idempotency key of one crew tool call. It starts with the run, so
    a native runtime can tell which run called it (`run_id_from_tool_key`):
    the harness builds it from the run itself, never from the model or the
    flow, so it is not something a caller can choose."""
    return f"{run_id}:{scope}{turn}:{call_id}"


def run_id_from_tool_key(key: str | None) -> str | None:
    """The run a `tool_call_key` names, or None for any other key."""
    if not key:
        return None
    head = key.split(":", 1)[0]
    try:
        return str(uuid.UUID(head))
    except ValueError:
        return None


_IDEMPOTENCY_TTL_S = 24 * 3600
IdempotencyFactory = Callable[[str], Any]


class CompositeToolRuntime:
    """Dispatches tool execution to the v1 runtimes (code + curated + MCP HTTP + native).

    `code_runtime` runs `kind="code"`: the Code node, crew code tools and
    `code_run`. It is always the main app's own sandbox — code execution is
    built in and never depends on the App Runtime. `app_runtime` runs
    `kind="app"`: the App node's hosted application, which has nowhere
    else to run. Left unset, an App falls to `code_runtime`, which refuses it
    by naming the missing App Runtime.
    """

    name = "composite"

    def __init__(
        self,
        *,
        code_runtime: ToolRuntime | None = None,
        app_runtime: ToolRuntime | None = None,
        curated_runtime: ToolRuntime | None = None,
        idempotency_factory: IdempotencyFactory | None = None,
        http_client: Any | None = None,
        native_runtimes: dict[str, ToolRuntime] | None = None,
        mcp_auth_resolver: AuthResolver | None = None,
        mcp_block_private: bool = True,
        availability: dict[str, Callable[[str], Awaitable[str | None]]] | None = None,
    ) -> None:
        self._subprocess = code_runtime
        self._app = app_runtime
        # Crew economy: availability for a built-in with no native runtime
        # (`code_run` runs in the engine, not here), by entrypoint.
        self._availability = dict(availability or {})
        # Injected rather than imported: the curated runtime lives in
        # `tamtree_nodes`, which this package may not depend on. The
        # host resolves it out of the plugin registry and passes it in.
        self._curated = curated_runtime
        self._mcp = McpHttpToolRuntime(
            http_client=http_client,
            auth_resolver=mcp_auth_resolver,
            block_private=mcp_block_private,  # The deployment's egress posture
        )
        self._idempotency_factory = idempotency_factory
        # Managed native tools (e.g. knowledge.search) keyed by entrypoint.
        self._native = dict(native_runtimes or {})

    async def unavailable_natives(self, workspace_id: str) -> dict[str, str]:
        """Native entrypoints that cannot run in this workspace, each with the
        reason (crew segment resilience). Only a runtime that defines
        `unavailable(workspace_id)` is asked; the rest are taken as runnable."""
        missing: dict[str, str] = {}
        for entrypoint, runtime in self._native.items():
            check = getattr(runtime, "unavailable", None)
            if check is None:
                continue
            reason = await check(workspace_id)
            if reason is not None:
                missing[entrypoint] = reason
        for entrypoint, available in self._availability.items():
            reason = await available(workspace_id)
            if reason is not None:
                missing[entrypoint] = reason
        return missing

    def _store(self, workspace_id: str) -> Any | None:
        if self._idempotency_factory is None:
            return None
        return self._idempotency_factory(workspace_id)

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        if tool.side_effecting and idempotency_key is None:
            raise ValueError(f"tool {tool.id!r} is side-effecting: idempotency_key is required")
        store = self._store(workspace_id)
        if idempotency_key is not None and store is not None:
            cached = await store.get(idempotency_key)
            if cached is not None:
                return ToolResult.model_validate({**cached, "deduplicated": True})

        # Code and App are separate products on separate drivers: code runs in
        # this app's sandbox, an App in its hosted runtime. With no App Runtime
        # configured, an App reaches the sandbox, which refuses it by kind.
        if tool.kind in ("code", "app"):
            driver = self._app if tool.kind == "app" and self._app is not None else self._subprocess
            if driver is None:
                result = ToolResult(
                    ok=False,
                    output=None,
                    error="code tool runtime is not configured",
                    duration_ms=0,
                )
            else:
                result = await driver.execute(
                    tool,
                    input,
                    workspace_id=workspace_id,
                    idempotency_key=None,
                    limits=limits,
                    binary_store=binary_store,
                )
        elif tool.kind == "curated":
            # Reachable from a plugin node as well as from `tamtree.media`,
            # which is the whole point of routing it here — a node contributes a
            # backend and calls `ctx.run_tool`, and never touches the sandbox.
            if self._curated is None:
                result = ToolResult(
                    ok=False,
                    output=None,
                    error="curated tool runtime is not configured on this worker",
                    duration_ms=0,
                )
            else:
                result = await self._curated.execute(
                    tool,
                    input,
                    workspace_id=workspace_id,
                    idempotency_key=None,
                    limits=limits,
                    binary_store=binary_store,
                )
        elif tool.kind == "mcp_external":
            result = await self._mcp.execute(
                tool,
                input,
                workspace_id=workspace_id,
                idempotency_key=None,
                limits=limits,
                binary_store=binary_store,
            )
        elif tool.kind == "native" and tool.entrypoint in self._native:
            # Native runtimes are first-party, and some need to know which run
            # called them (`run_id_from_tool_key`); the cache above stays the
            # only place a key dedupes.
            result = await self._native[tool.entrypoint].execute(
                tool,
                input,
                workspace_id=workspace_id,
                idempotency_key=idempotency_key,
                limits=limits,
                binary_store=binary_store,
            )
        else:
            result = ToolResult(
                ok=False,
                output=None,
                error=f"unsupported tool kind {tool.kind!r}",
                duration_ms=0,
            )

        if idempotency_key is not None and store is not None and result.ok:
            await store.put(
                idempotency_key,
                result.model_dump(mode="json"),
                ttl_s=_IDEMPOTENCY_TTL_S,
            )
        return result


class RecordedToolCall(BaseModel):
    """One tool invocation observed in simulate mode. `key` is the
    idempotency key (`"{run_id}:{turn}:{tool_call_id}"`) — deterministic
    under activity retries, so persisted recordings dedupe on it."""

    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    key: str | None = None
    mocked: bool = False
    #: The passages a retrieval tool returned, in rank
    #: order (`{id, text, document_id, kb_id}`), so a retrieval assertion can
    #: judge what the run was shown. Empty for every other tool.
    retrieved: list[dict[str, Any]] = Field(default_factory=list)


class SimulatedToolRuntime:
    """Simulate mode: the `ToolRuntime` eval case runs and editor
    preview runs execute through. **Side-effecting tools never reach the real
    runtime** — they return a deterministic mock document (`{"simulated":
    true, "tool", "input"}`; recorded fixtures are a v1.1 slot). Read-only
    tools still execute for real (a knowledge lookup is what the eval is
    judging). Every call — mocked or delegated — is recorded so the
    `tool_called`/`tool_not_called` assertions can see it."""

    name = "simulated"

    def __init__(self, inner: ToolRuntime | None = None) -> None:
        self._inner = inner
        self.calls: list[RecordedToolCall] = []

    def record_delegation(self, *, member: str, brief: str, key: str) -> None:
        """A lead's hand-off to a member, recorded as the `task` call it is
        (`{member, brief}`), so `tool_called {tool: "task", args: {member}}`
        can check who the work went to. Never a tool execution: the member
        runs as usual, and its own tool calls are recorded as they happen."""
        self.calls.append(
            RecordedToolCall(name="task", args={"member": member, "brief": brief}, key=key)
        )

    async def unavailable_natives(self, workspace_id: str) -> dict[str, str]:
        """The wrapped runtime's answer: simulate mode binds the same tools."""
        check = getattr(self._inner, "unavailable_natives", None)
        return {} if check is None else dict(await check(workspace_id))

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        record = RecordedToolCall(
            name=tool.id, args=dict(input), key=idempotency_key, mocked=tool.side_effecting
        )
        self.calls.append(record)
        if tool.side_effecting:
            return ToolResult(
                ok=True,
                output={"simulated": True, "tool": tool.id, "input": dict(input)},
                error=None,
                duration_ms=0,
            )
        if self._inner is None:
            return ToolResult(
                ok=False,
                output=None,
                error="tool runtime is not configured",
                duration_ms=0,
            )
        result = await self._inner.execute(
            tool,
            input,
            workspace_id=workspace_id,
            idempotency_key=idempotency_key,
            limits=limits,
            binary_store=binary_store,
        )
        if result.ok and isinstance(result.output, dict):
            record.retrieved = _passages(result.output.get("chunks"))
        return result


#: A recorded passage keeps enough text to judge it, not the whole chunk.
_PASSAGE_CHARS = 2000


def _passages(chunks: object) -> list[dict[str, Any]]:
    """The `{id, text, document_id, kb_id}` of each retrieved chunk, in order."""
    if not isinstance(chunks, list):
        return []
    out: list[dict[str, Any]] = []
    for chunk in chunks:
        if isinstance(chunk, dict) and chunk.get("id") is not None:
            out.append(
                {
                    "id": str(chunk["id"]),
                    "text": str(chunk.get("text") or "")[:_PASSAGE_CHARS],
                    "document_id": str(chunk.get("document_id") or ""),
                    "kb_id": str(chunk.get("kb_id") or ""),
                }
            )
    return out
