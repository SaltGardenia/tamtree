"""The built-in code executor, over the wire.

A real gRPC server on a loopback port, dialled through the real
`GrpcWorkspaceRuntime`, running real code through `SubprocessToolRuntime`.
The point is the round trip: what the app's driver puts on the wire must come
back out of the executor as the same `input` the in-process driver gets, and
the result must come back as the same `ToolResult`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from tamtree_exec.sandbox import netns_isolation_available
from tamtree_kernel.workspace_runtime import (
    GrpcWorkspaceRuntime,
    StaticEndpointResolver,
)
from tamtree_nodes.code import SubprocessToolRuntime
from tamtree_plugin_sdk import ToolLimits, ToolSpec
from tamtree_plugin_sdk.testing import ToolRuntimeContract

grpc = pytest.importorskip("grpc", reason="needs tamtree-kernel[runtime-client]")
rt = pytest.importorskip("tamtree_runtime_proto", reason="needs tamtree-kernel[runtime-client]")

from tamtree_server.code.executor import CodeExecutorService, _input_from_spec  # noqa: E402

pytestmark = pytest.mark.code_security

_CODE = ToolSpec(id="tool_code", kind="code", entrypoint="code")
_CODE_RUN = ToolSpec(id="code_run", kind="code", entrypoint="code_run")
_LIMITS = ToolLimits(network="off", timeout_s=15, memory_mb=256)


async def _serve(*, strict: bool = False) -> tuple[Any, str]:
    server = grpc.aio.server()
    port = server.add_insecure_port("127.0.0.1:0")
    rt.add_RuntimeServiceServicer_to_server(
        CodeExecutorService(concurrency=4, strict=strict), server
    )
    await server.start()
    return server, f"127.0.0.1:{port}"


@pytest.fixture
async def executor() -> AsyncIterator[GrpcWorkspaceRuntime]:
    server, address = await _serve()
    try:
        yield GrpcWorkspaceRuntime(StaticEndpointResolver(address))
    finally:
        await server.stop(None)


async def _both(tool: ToolSpec, tool_input: dict[str, Any], runtime: GrpcWorkspaceRuntime) -> Any:
    """Run the same call in-process and through the executor."""
    kwargs: dict[str, Any] = {"workspace_id": "ws", "idempotency_key": None, "limits": _LIMITS}
    local = await SubprocessToolRuntime().execute(tool, dict(tool_input), **kwargs)
    remote = await runtime.execute(tool, dict(tool_input), **kwargs)
    return local, remote


async def test_a_code_step_matches_the_in_process_driver(
    executor: GrpcWorkspaceRuntime,
) -> None:
    local, remote = await _both(
        _CODE,
        {
            "code": (
                "print('hello')\n"
                "items = [{'json': {'n': i['json']['n'] * 2, 'v': variables['k']}} for i in items]"
            ),
            "language": "python",
            "items": [{"json": {"n": 2}}, {"json": {"n": 5}}],
            "variables": {"k": 1},
        },
        executor,
    )
    assert remote.ok, remote.error
    assert remote.output == local.output
    # Integers stay integers across the wire (JSON, not a protobuf Struct).
    assert remote.output["items"][0]["json"] == {"n": 4, "v": 1}


async def test_code_run_files_data_and_result_cross_the_wire(
    executor: GrpcWorkspaceRuntime,
) -> None:
    """`code_run`'s options are not contract fields; they ride `input_json`."""
    local, remote = await _both(
        _CODE_RUN,
        {
            "code": (
                "import csv, json\n"
                "rows = list(csv.DictReader(open('notes/orders.csv')))\n"
                "result = sum(int(r['qty']) for r in rows) + sum(data)\n"
                "open('out/total.txt', 'w').write(str(result))"
            ),
            "language": "python",
            "data": [10],
            "code_run": {"files": {"notes/orders.csv": "id,qty\n1,3\n2,4\n"}},
        },
        executor,
    )
    assert remote.ok, remote.error
    assert remote.output == local.output
    assert remote.output["result"] == 17
    assert remote.output["files_written"] == {"total.txt": "17"}


async def test_code_run_import_allowlist_applies_through_the_executor(
    executor: GrpcWorkspaceRuntime,
) -> None:
    _, remote = await _both(
        _CODE_RUN,
        {"code": "import socket", "language": "python", "code_run": {"files": {}}},
        executor,
    )
    assert not remote.ok


async def test_require_netns_reaches_the_executor(executor: GrpcWorkspaceRuntime) -> None:
    _, remote = await _both(
        _CODE_RUN,
        {
            "code": "result = 1",
            "language": "python",
            "code_run": {"files": {}},
            "require_netns": True,
        },
        executor,
    )
    if netns_isolation_available():
        assert remote.ok, remote.error
    else:
        assert remote.error == "code_run needs network isolation, which this worker doesn't have"


async def test_a_failure_carries_its_logs_and_line(executor: GrpcWorkspaceRuntime) -> None:
    local, remote = await _both(
        _CODE,
        {"code": "print('before')\nraise ValueError('boom')", "language": "python"},
        executor,
    )
    assert not remote.ok
    assert remote.error == local.error
    assert remote.output == local.output
    assert remote.output["logs"] == ["before"]


async def test_packages_without_a_cache_key_are_refused(
    executor: GrpcWorkspaceRuntime,
) -> None:
    """A bare client sends no cache key (only `CodeExecutorRuntime` builds
    one). The step fails; it never runs without the packages it declared."""
    _, remote = await _both(
        _CODE,
        {"code": "items = []", "language": "python", "package_set_hash": "sha256:abc"},
        executor,
    )
    assert not remote.ok
    assert remote.error == "this step's packages did not arrive with the request"


async def test_an_app_step_is_refused() -> None:
    server, address = await _serve()
    try:
        runtime = GrpcWorkspaceRuntime(StaticEndpointResolver(address))
        result = await runtime.execute(
            ToolSpec(id="app", kind="app", entrypoint="app"),
            {"app_id": "a1", "app_version": "1"},
            workspace_id="ws",
            idempotency_key=None,
            limits=_LIMITS,
        )
    finally:
        await server.stop(None)
    assert not result.ok
    assert result.error == "the code executor runs code steps, not Apps"


async def test_health_speaks_the_contract_major() -> None:
    server, address = await _serve()
    channel = grpc.aio.insecure_channel(address)
    try:
        health = await rt.RuntimeServiceStub(channel).Health(rt.HealthRequest())
    finally:
        await channel.close()
        await server.stop(None)
    assert health.status == rt.ServingStatus.SERVING_STATUS_SERVING
    assert health.contract_version == rt.CONTRACT_VERSION
    assert health.isolation.runtime_class == "tamtree-sandbox"


def test_input_is_rebuilt_from_inline_code_and_payload() -> None:
    spec = rt.ExecutionSpec(
        inline=rt.InlineCode(
            language=rt.Language.LANGUAGE_NODE, source="return 1", package_set_hash="sha256:x"
        ),
        input_json=b'{"items": [], "code_run": {"files": {}}}',
    )
    assert _input_from_spec(rt, spec) == {
        "items": [],
        "code_run": {"files": {}},
        "code": "return 1",
        "language": "javascript",
        "package_set_hash": "sha256:x",
    }


class TestCodeExecutorContract(ToolRuntimeContract):
    """The conformance suite both drivers pass, run against the executor."""

    address: str

    @pytest.fixture(autouse=True)
    async def _executor(self) -> AsyncIterator[None]:
        server, self.address = await _serve()
        try:
            yield
        finally:
            await server.stop(None)

    def make_runtime(self) -> GrpcWorkspaceRuntime:
        return GrpcWorkspaceRuntime(StaticEndpointResolver(self.address))

    def make_tool(self, *, side_effecting: bool = False) -> ToolSpec:
        return ToolSpec(
            id="tool_code", kind="code", side_effecting=side_effecting, entrypoint="code"
        )


# --- The app's driver, end to end --------------------------------------


@pytest.fixture
async def executor_url() -> AsyncIterator[str]:
    server, address = await _serve()
    try:
        yield address
    finally:
        await server.stop(None)


async def test_the_code_node_runs_through_the_executor_with_binaries(executor_url: str) -> None:
    """The real Code node, on a `SubprocessToolRuntime` wired to the executor:
    an input file goes over as bytes, the written file comes back as bytes,
    and the item ends up with a real ref in the run's own store."""
    from tamtree_nodes import CodeNode
    from tamtree_nodes.testing import NodeTestContext
    from tamtree_plugin_sdk import Item
    from tamtree_server.code.executor import CodeExecutorRuntime

    local = SubprocessToolRuntime()
    local.set_code_executor(CodeExecutorRuntime(executor_url))
    code = (
        "import os\n"
        "data = open(items[0]['binary']['in']['path'], 'rb').read()\n"
        "open('out.bin', 'wb').write(data + str(os.getpid()).encode())\n"
        "output_files = [{'path': 'out.bin', 'item': 0, 'name': 'result',"
        " 'mime_type': 'application/octet-stream'}]\n"
        "items = [{'json': {'ok': True}}]\n"
    )
    ctx = NodeTestContext(
        inputs={"main": []},
        params={"language": "python", "code": code, "materialize_binaries": True},
    )
    ref = await ctx.put_binary(b"hello-", "text/plain", "in.txt")
    ctx._inputs = {"main": [Item(binary={"in": ref})]}
    outputs = await CodeNode(local).execute(ctx)
    item = outputs["main"][0]
    assert item.json_ == {"ok": True}
    assert item.binary is not None
    out = item.binary["result"]
    assert out.storage_key.startswith("ws/"), "the placeholder ref was not swapped"
    assert (await ctx.get_binary(out)).startswith(b"hello-")


async def test_packages_resolve_from_the_shared_cache(
    executor_url: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app builds and sends the key; the executor reads the entry from
    the same cache and re-checks its sentinel."""
    from tamtree_server.code.executor import CodeExecutorRuntime

    key = "abc123"
    site = tmp_path / "python" / key / "site-packages"
    site.mkdir(parents=True)
    (site / "tamtree_fixture_pkg.py").write_text("VALUE = 41\n")
    (tmp_path / "python" / key / ".complete").write_text(key)
    monkeypatch.setenv("TAMTREE_PKG_CACHE", str(tmp_path))

    class Packages:
        async def ensure_entry(self, *, workspace_id: str, language: str, set_hash: str) -> str:
            assert set_hash == "sha256:set"
            return key

    runtime = CodeExecutorRuntime(executor_url, packages=Packages())
    result = await runtime.execute(
        _CODE,
        {
            "code": (
                "import tamtree_fixture_pkg\n"
                "items = [{'json': {'v': tamtree_fixture_pkg.VALUE + 1}}]"
            ),
            "language": "python",
            "package_set_hash": "sha256:set",
        },
        workspace_id="ws",
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert result.output["items"][0]["json"] == {"v": 42}


async def test_a_tampered_cache_entry_is_not_used(
    executor_url: str, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tamtree_server.code.executor import CodeExecutorRuntime

    (tmp_path / "python" / "abc123" / "site-packages").mkdir(parents=True)
    (tmp_path / "python" / "abc123" / ".complete").write_text("someotherkey")
    monkeypatch.setenv("TAMTREE_PKG_CACHE", str(tmp_path))

    class Packages:
        async def ensure_entry(self, **_: str) -> str:
            return "abc123"

    result = await CodeExecutorRuntime(executor_url, packages=Packages()).execute(
        _CODE,
        {"code": "items = []", "language": "python", "package_set_hash": "sha256:set"},
        workspace_id="ws",
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not result.ok
    assert "not in the shared package cache" in (result.error or "")


async def test_an_unreachable_executor_fails_the_step_and_names_itself() -> None:
    from tamtree_server.code.executor import CodeExecutorRuntime

    local = SubprocessToolRuntime()
    local.set_code_executor(CodeExecutorRuntime("127.0.0.1:1"))
    result = await local.execute(
        _CODE,
        {"code": "items = []", "language": "python"},
        workspace_id="ws",
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not result.ok
    assert result.error == "the code executor could not be reached"


async def test_the_executor_url_scheme_is_optional(executor_url: str) -> None:
    from tamtree_server.code.executor import CodeExecutorRuntime

    result = await CodeExecutorRuntime(f"grpc://{executor_url}").execute(
        _CODE,
        {"code": "items = [{'json': {'n': 1}}]", "language": "python"},
        workspace_id="ws",
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error


# --- One isolation rule ------------------------------------------------


async def test_a_strict_executor_without_a_netns_refuses_network_off_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tamtree_nodes.code as code_module
    from tamtree_kernel.workspace_runtime import CODE_ISOLATION_UNAVAILABLE

    monkeypatch.setattr(code_module, "netns_isolation_available", lambda: False)
    server, address = await _serve(strict=True)
    try:
        result = await GrpcWorkspaceRuntime(StaticEndpointResolver(address)).execute(
            _CODE,
            {"code": "items = []", "language": "python"},
            workspace_id="ws",
            idempotency_key=None,
            limits=_LIMITS,
        )
    finally:
        await server.stop(None)
    assert result.error == CODE_ISOLATION_UNAVAILABLE


def test_strict_isolation_gaps_name_every_missing_control() -> None:
    from tamtree_server.code.executor import isolation_gaps

    gaps = isolation_gaps(
        {
            "uid_pool_size": 0,
            "uid_pool_error": None,
            "network_namespace": False,
            "pid_namespace": False,
        }
    )
    assert len(gaps) == 3
    assert (
        isolation_gaps(
            {
                "uid_pool_size": 64,
                "uid_pool_error": None,
                "network_namespace": True,
                "pid_namespace": True,
            }
        )
        == []
    )


def test_wiring_sets_the_rule_and_the_executor(monkeypatch: pytest.MonkeyPatch) -> None:
    from tamtree_server.code.executor import CodeExecutorRuntime
    from tamtree_server.platform.settings import Settings
    from tamtree_server.tools.runtime_wiring import configure_code_execution

    runtime = SubprocessToolRuntime()
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    monkeypatch.setenv("TAMTREE_CODE_EXECUTOR_URL", "code-exec:50061")
    configure_code_execution(runtime, Settings(), packages=None)
    assert runtime._isolation_required is True
    assert isinstance(runtime._executor, CodeExecutorRuntime)

    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.delenv("TAMTREE_CODE_EXECUTOR_URL")
    configure_code_execution(runtime, Settings(), packages=None)
    assert runtime._isolation_required is False
    assert runtime._executor is None
