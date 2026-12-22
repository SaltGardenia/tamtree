"""`GrpcWorkspaceRuntime` through the contract, against a real agent.

The agent is a fake — it echoes rather than executing anything — but the
transport is not: these tests start an actual gRPC server on a loopback port
and dial it through the driver, because the half of this driver worth testing
is the wire (deadlines, status codes, the version handshake), and an in-process
stub double would test none of it.

Skipped where the optional extra is absent. The root project requests it, so a
workspace install (and CI) has `grpcio` and the `packages/runtime-proto` stubs.
"""

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from tamtree_kernel.workspace_runtime import GrpcWorkspaceRuntime, RuntimeEndpoint
from tamtree_plugin_sdk import ToolLimits, ToolSpec
from tamtree_plugin_sdk.testing import ToolRuntimeContract

grpc = pytest.importorskip("grpc", reason="needs tamtree-kernel[runtime-client]")
rt = pytest.importorskip("tamtree_runtime_proto", reason="needs tamtree-kernel[runtime-client]")


class FakeAgent:
    """Echoes the execution back as its output, and records what it was sent —
    so a test can assert what crossed the wire, not merely what came back.

    Deliberately not a subclass of the generated servicer: `add_..._to_server`
    reads handlers off the object, so duck typing is enough, and inheriting from
    a stub module with no type information would make every attribute on this
    class unchecked.
    """

    def __init__(self, *, contract_version: int = 1, serving: bool = True) -> None:
        self.seen: list[Any] = []
        self.address = ""
        self._contract_version = contract_version
        self._serving = serving
        self.stall_s = 0.0
        #: What deadline each call arrived with. The agent spends the wake
        #: budget for an App step, so what the driver grants is only observable
        #: from this side of the wire.
        self.deadlines: list[float | None] = []

    async def Execute(self, request: Any, context: Any) -> Any:
        self.seen.append(request.spec)
        self.deadlines.append(context.time_remaining())
        if self.stall_s:
            import asyncio

            await asyncio.sleep(self.stall_s)
        return rt.ExecuteResponse(
            result=rt.ExecutionResult(ok=True, duration_ms=7, output_json=request.spec.input_json)
        )

    async def Submit(self, request: Any, context: Any) -> Any:
        return await self._not_yet(context)

    async def Watch(self, request: Any, context: Any) -> Any:
        return await self._not_yet(context)

    async def Cancel(self, request: Any, context: Any) -> Any:
        return await self._not_yet(context)

    async def _not_yet(self, context: Any) -> Any:
        """The async trio is declared in v1 and implemented in batch 7. All five
        handlers must exist regardless: the generated registration reads every
        method off the servicer, so a partial fake fails at registration rather
        than at the call — which is how this one first failed."""
        await context.abort(grpc.StatusCode.UNIMPLEMENTED, "async execution lands in batch 7")

    async def Health(self, request: Any, context: Any) -> Any:
        return rt.HealthResponse(
            status=(
                rt.ServingStatus.SERVING_STATUS_SERVING
                if self._serving
                else rt.ServingStatus.SERVING_STATUS_STARTING
            ),
            contract_version=self._contract_version,
            agent_version="fake",
        )


class StaticResolver:
    def __init__(self, endpoint: RuntimeEndpoint | None) -> None:
        self._endpoint = endpoint
        #: Every kind this resolver was asked about, in order — the driver has
        #: to pass the tool's kind through, because the control plane's answer
        #: depends on it (the floor gates `code`, not `app`).
        self.kinds: list[str] = []

    async def resolve(self, workspace_id: str, *, kind: str = "code") -> RuntimeEndpoint | None:
        self.kinds.append(kind)
        return self._endpoint


async def _serve(agent: FakeAgent) -> tuple[Any, str]:
    server = grpc.aio.server()
    port = server.add_insecure_port("127.0.0.1:0")
    rt.add_RuntimeServiceServicer_to_server(agent, server)
    await server.start()
    return server, f"127.0.0.1:{port}"


@pytest.fixture
async def agent() -> AsyncIterator[FakeAgent]:
    fake = FakeAgent()
    server, address = await _serve(fake)
    fake.address = address
    try:
        yield fake
    finally:
        await server.stop(None)


def _runtime(address: str, **kwargs: Any) -> GrpcWorkspaceRuntime:
    return GrpcWorkspaceRuntime(StaticResolver(RuntimeEndpoint(target=address)), **kwargs)


def _code_tool(*, side_effecting: bool = False) -> ToolSpec:
    return ToolSpec(id="tool_code", kind="code", side_effecting=side_effecting, entrypoint="code")


class TestGrpcWorkspaceRuntimeContract(ToolRuntimeContract):
    """The conformance suite, driver-agnostic by construction — the same
    class `SubprocessToolRuntime` passes in `packages/nodes/tests/test_code.py`.
    Parity is asserted by both passing it, not by a document claiming they do."""

    address: str

    @pytest.fixture(autouse=True)
    async def _agent(self) -> AsyncIterator[None]:
        fake = FakeAgent()
        server, self.address = await _serve(fake)
        try:
            yield
        finally:
            await server.stop(None)

    def make_runtime(self) -> GrpcWorkspaceRuntime:
        return _runtime(self.address)

    def make_tool(self, *, side_effecting: bool = False) -> ToolSpec:
        # The base's default tool is `kind="native"`, which this driver refuses
        # by design. Overriding it is what makes the suite meaningful here
        # rather than passing on refusals.
        return _code_tool(side_effecting=side_effecting)


# --- what actually crosses the wire ----------------------------------------


async def test_code_and_payload_are_separated(agent: FakeAgent) -> None:
    """The program goes into `InlineCode`; what it runs against goes into
    `input`. Same split the subprocess driver makes when it builds its stdin
    payload — a driver that blurred it would hand the agent a program to
    interpret as data."""
    runtime = _runtime(agent.address)
    result = await runtime.execute(
        _code_tool(),
        {
            "code": "items = items",
            "language": "python",
            "package_set_hash": "sha256:abc",
            "items": [{"json": {"n": 1}}],
            "variables": {"greeting": "hi"},
        },
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    assert result.ok is True
    spec = agent.seen[0]
    assert spec.workspace_id == "ws_a"
    assert spec.inline.source == "items = items"
    assert spec.inline.language == rt.Language.LANGUAGE_PYTHON
    assert spec.inline.package_set_hash == "sha256:abc"
    payload = json.loads(spec.input_json)
    assert set(payload) == {"items", "variables"}
    assert "code" not in payload


async def test_network_level_survives_the_wire(agent: FakeAgent) -> None:
    """`allow_network` alone cannot say whether the allowlist binds. Both fields
    are sent, and the level is the one that means something."""
    runtime = _runtime(agent.address)
    await runtime.execute(
        _code_tool(),
        {"code": "pass"},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(network="allowlist", egress_allowlist=["api.slack.com"]),
    )
    spec = agent.seen[0]
    assert spec.limits.network == rt.NetworkLevel.NETWORK_LEVEL_ALLOWLIST
    assert spec.limits.allow_network is True
    assert list(spec.limits.egress_allowlist) == ["api.slack.com"]


async def test_an_app_reference_dispatches_as_an_app(agent: FakeAgent) -> None:
    runtime = _runtime(agent.address)
    await runtime.execute(
        ToolSpec(id="tool_app", kind="app", entrypoint="app"),
        {"app_id": "app_1", "app_version": "3", "entrypoint": "main:handler", "items": []},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    spec = agent.seen[0]
    assert spec.WhichOneof("target") == "app"
    assert (spec.app.app_id, spec.app.version, spec.app.entrypoint) == (
        "app_1",
        "3",
        "main:handler",
    )


async def test_the_resolver_is_told_what_is_being_dispatched(agent: FakeAgent) -> None:
    """The control plane's answer to "where does this workspace execute" depends
    on what is executing: the isolation floor gates `code_node`, and a
    deployment declared single-tenant may run a published App on a runtime that
    may not run a pasted snippet. The policy is the resolver's; this driver's
    only job is to pass the kind through rather than decide on its behalf."""
    resolver = StaticResolver(RuntimeEndpoint(target=agent.address))
    runtime = GrpcWorkspaceRuntime(resolver)

    await runtime.execute(
        _code_tool(),
        {"language": "python", "code": "pass", "items": []},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    await runtime.execute(
        ToolSpec(id="tool_app", kind="app", entrypoint="app"),
        {"app_id": "app_1", "app_version": "3", "entrypoint": "main:handler", "items": []},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )

    assert resolver.kinds == ["code", "app"]


# --- the refusals (the reason this driver exists) ---------------------------


async def test_an_unprovisioned_workspace_is_refused_not_downgraded() -> None:
    """Lifts because a runtime exists. Its absence is therefore a
    refusal — never a quiet fall back to the subprocess driver, which is the
    exact outcome the control forbids."""
    runtime = GrpcWorkspaceRuntime(StaticResolver(None))
    result = await runtime.execute(
        _code_tool(),
        {"code": "pass"},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    assert result.ok is False
    assert result.error is not None
    assert "no App Runtime is provisioned" in result.error


async def test_an_unknown_contract_major_is_refused_before_dispatch() -> None:
    """The client refuses to dispatch to an agent whose major it does not
    know. The assertion that matters is the second one — the agent was never
    asked to run anything."""
    fake = FakeAgent(contract_version=2)
    server, address = await _serve(fake)
    try:
        result = await _runtime(address).execute(
            _code_tool(),
            {"code": "pass"},
            workspace_id="ws_a",
            idempotency_key=None,
            limits=ToolLimits(),
        )
    finally:
        await server.stop(None)
    assert result.ok is False
    assert result.error is not None and "refusing to dispatch" in result.error
    assert fake.seen == []


async def test_a_starting_runtime_is_not_dispatched_to() -> None:
    fake = FakeAgent(serving=False)
    server, address = await _serve(fake)
    try:
        result = await _runtime(address).execute(
            _code_tool(),
            {"code": "pass"},
            workspace_id="ws_a",
            idempotency_key=None,
            limits=ToolLimits(),
        )
    finally:
        await server.stop(None)
    assert result.ok is False
    assert result.error is not None and "not ready yet" in result.error
    assert fake.seen == []


async def test_a_deadline_is_reported_as_the_step_s_own_timeout(agent: FakeAgent) -> None:
    agent.stall_s = 1.0
    runtime = _runtime(agent.address, deadline_grace_s=0.05)
    result = await runtime.execute(
        _code_tool(),
        {"code": "pass"},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(timeout_s=0),
    )
    assert result.ok is False
    assert result.error is not None and "timeout" in result.error


async def test_an_app_step_is_granted_a_wake_budget_and_a_code_step_is_not(
    agent: FakeAgent,
) -> None:
    """Puts a published App in a pod of its own, so the first call
    after a publish arrives while that pod is still rolling out. The wait is
    spent by the agent — the only process with a route to that pod — and this
    side's whole part in it is widening the deadline, so the waiting comes out
    of slack rather than out of the step's own `timeout_s`.

    A Code step gets nothing extra: it runs in the workspace pod the resolver
    just woke and probed, so there is nothing left to wait for, and a wider
    deadline would only delay the report of a runtime that is genuinely gone.
    """
    runtime = _runtime(agent.address, wake_budget_s=30.0, deadline_grace_s=2.0)
    for tool, payload in (
        (_code_tool(), {"code": "pass"}),
        (
            ToolSpec(id="tool_app", kind="app", entrypoint="app"),
            {"app_id": "a", "app_version": "3", "entrypoint": "price_order"},
        ),
    ):
        await runtime.execute(
            tool,
            payload,
            workspace_id="ws_a",
            idempotency_key=None,
            limits=ToolLimits(timeout_s=10),
        )

    code_deadline, app_deadline = agent.deadlines
    assert code_deadline is not None and app_deadline is not None
    # 10 + 2, and 10 + 2 + 30. Windows rather than equalities: the deadline is
    # already ticking by the time the agent reads it, and gRPC's own view of it
    # can sit a fraction above the nominal value.
    assert 11.0 < code_deadline < 13.0
    assert 41.0 < app_deadline < 43.0
    # The grant itself, independent of either clock.
    assert 29.0 < app_deadline - code_deadline < 31.0


async def test_an_unreachable_runtime_says_so() -> None:
    # Nothing is listening: a closed loopback port, which is what a pod being
    # rolled looks like from here.
    result = await _runtime("127.0.0.1:1").execute(
        _code_tool(),
        {"code": "pass"},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    assert result.ok is False
    assert result.error is not None and "could not be reached" in result.error


async def test_an_oversized_payload_is_refused_before_dialing(agent: FakeAgent) -> None:
    """The payload rule, applied to the wire — and applied here rather
    than at the agent, so the refusal costs a serialization instead of a pod."""
    runtime = _runtime(agent.address)
    result = await runtime.execute(
        _code_tool(),
        {"code": "pass", "items": [{"json": {"blob": "x" * 1024 * 1024}} for _ in range(11)]},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    assert result.ok is False
    assert result.error is not None and "10 MB" in result.error
    assert agent.seen == []


async def test_a_non_code_tool_is_not_this_driver_s_business(agent: FakeAgent) -> None:
    runtime = _runtime(agent.address)
    result = await runtime.execute(
        ToolSpec(id="t", kind="mcp_external", endpoint="https://example.test"),
        {},
        workspace_id="ws_a",
        idempotency_key=None,
        limits=ToolLimits(),
    )
    assert result.ok is False
    assert result.error is not None and "mcp_external" in result.error
    assert agent.seen == []
