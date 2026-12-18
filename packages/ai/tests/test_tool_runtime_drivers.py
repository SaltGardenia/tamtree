"""`CompositeToolRuntime` routes code and App tools to separate drivers.

Code execution (the Code node, crew code tools, `code_run`) is built into the
app and runs in its own sandbox; only an App goes to the App Runtime.
"""

from typing import Any, Literal

from tamtree_ai.tools.runtime import CompositeToolRuntime, run_id_from_tool_key, tool_call_key
from tamtree_plugin_sdk.tools import ToolLimits, ToolResult, ToolSpec


class _Driver:
    def __init__(self, name: str) -> None:
        self.name = name
        self.kinds: list[str] = []
        self.keys: list[str | None] = []

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: Any | None = None,
    ) -> ToolResult:
        self.kinds.append(tool.kind)
        self.keys.append(idempotency_key)
        return ToolResult(ok=True, output={"by": self.name}, error=None, duration_ms=0)


async def _run(runtime: CompositeToolRuntime, kind: Literal["code", "app"]) -> ToolResult:
    return await runtime.execute(
        ToolSpec(id=f"t:{kind}", kind=kind),
        {"code": "result = 1"},
        workspace_id="ws",
        idempotency_key=None,
        limits=ToolLimits(),
    )


async def test_code_goes_to_the_sandbox_and_app_to_the_app_runtime() -> None:
    sandbox, app = _Driver("sandbox"), _Driver("app")
    runtime = CompositeToolRuntime(code_runtime=sandbox, app_runtime=app)
    assert (await _run(runtime, "code")).output == {"by": "sandbox"}
    assert (await _run(runtime, "app")).output == {"by": "app"}
    assert sandbox.kinds == ["code"]
    assert app.kinds == ["app"]


async def test_without_an_app_runtime_an_app_reaches_the_sandbox() -> None:
    # The sandbox then refuses it by naming the missing App Runtime.
    sandbox = _Driver("sandbox")
    runtime = CompositeToolRuntime(code_runtime=sandbox)
    assert (await _run(runtime, "app")).output == {"by": "sandbox"}
    assert sandbox.kinds == ["app"]


async def test_a_native_runtime_hears_which_run_called_it_and_code_does_not() -> None:
    native, sandbox = _Driver("native"), _Driver("sandbox")
    runtime = CompositeToolRuntime(code_runtime=sandbox, native_runtimes={"x.read": native})
    run = "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b"
    key = tool_call_key(run, "", 2, "call-1")
    for spec in (
        ToolSpec(id="read", kind="native", entrypoint="x.read"),
        ToolSpec(id="c", kind="code"),
    ):
        await runtime.execute(spec, {}, workspace_id="ws", idempotency_key=key, limits=ToolLimits())
    assert native.keys == [key] and run_id_from_tool_key(native.keys[0]) == run
    assert sandbox.keys == [None]
