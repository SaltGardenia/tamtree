"""MCP client runtime tests."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from tamtree_ai.tools.mcp_client import (
    McpHttpToolRuntime,
    assert_https_mcp_url,
    list_remote_tools,
)
from tamtree_ai.tools.runtime import CompositeToolRuntime
from tamtree_plugin_sdk.tools import ToolLimits, ToolSpec

pytestmark = pytest.mark.asyncio


async def test_assert_https_mcp_url_rejects_plain_http() -> None:
    with pytest.raises(ValueError, match="https"):
        assert_https_mcp_url("http://evil.test/mcp")


async def test_list_remote_tools_uses_mcp_session() -> None:
    with patch("tamtree_ai.tools.mcp_client._open_session") as open_session:
        session = AsyncMock()
        session.list_tools.return_value = type(
            "Listed",
            (),
            {
                "tools": [
                    type(
                        "Tool",
                        (),
                        {"name": "echo", "description": "Echo", "inputSchema": {}},
                    )()
                ]
            },
        )()
        open_session.return_value.__aenter__.return_value = session
        tools = await list_remote_tools("https://fixture.test/mcp")
        assert tools[0]["name"] == "echo"


async def test_mcp_runtime_calls_remote_tool() -> None:
    with patch("tamtree_ai.tools.mcp_client._open_session") as open_session:
        session = AsyncMock()
        response = type(
            "Response",
            (),
            {"content": [type("Block", (), {"text": "echo:hi"})()], "isError": False},
        )()
        session.call_tool.return_value = response
        open_session.return_value.__aenter__.return_value = session
        runtime = McpHttpToolRuntime()
        result = await runtime.execute(
            ToolSpec(
                id="echo",
                kind="mcp_external",
                endpoint="https://fixture.test/mcp",
                entrypoint="echo",
            ),
            {"message": "hi"},
            workspace_id="ws_test",
            idempotency_key=None,
            limits=ToolLimits(),
        )
        assert result.ok is True
        assert "echo:hi" in json.dumps(result.output)


async def test_mcp_runtime_refuses_an_oversized_result() -> None:
    """A user-registered server chooses the payload, so its joined result is
    held to the same cap as every HTTP read (lowered here to keep the test small)."""
    blocks = [type("Block", (), {"text": "x" * 10})() for _ in range(3)]
    response = type("Response", (), {"content": blocks, "isError": False})()
    with (
        patch("tamtree_ai.tools.mcp_client._open_session") as open_session,
        patch("tamtree_ai.tools.mcp_client.DEFAULT_MAX_RESPONSE_BYTES", 25),
    ):
        session = AsyncMock()
        session.call_tool.return_value = response
        open_session.return_value.__aenter__.return_value = session
        result = await McpHttpToolRuntime().execute(
            ToolSpec(
                id="flood",
                kind="mcp_external",
                endpoint="https://fixture.test/mcp",
                entrypoint="flood",
            ),
            {},
            workspace_id="ws_test",
            idempotency_key=None,
            limits=ToolLimits(),
        )
    assert result.ok is False
    assert result.output is None
    assert result.error is not None and "exceeds" in result.error


async def test_mcp_runtime_injects_resolved_auth_headers() -> None:
    captured: dict[str, Any] = {}

    def _fake_open(
        url: str, *, http_client: Any = None, headers: Any = None, block_private: bool = True
    ) -> Any:
        captured["headers"] = headers
        captured["block_private"] = block_private
        cm = AsyncMock()
        session = AsyncMock()
        session.call_tool.return_value = type(
            "Response",
            (),
            {"content": [type("Block", (), {"text": "ok"})()], "isError": False},
        )()
        cm.__aenter__.return_value = session
        return cm

    async def resolver(tool: ToolSpec, workspace_id: str) -> dict[str, str]:
        assert tool.mcp_server_id == "srv-1"
        assert workspace_id == "ws_test"
        return {"Authorization": "Bearer secret-token"}

    with patch("tamtree_ai.tools.mcp_client._open_session", side_effect=_fake_open):
        runtime = McpHttpToolRuntime(auth_resolver=resolver)
        result = await runtime.execute(
            ToolSpec(
                id="t",
                kind="mcp_external",
                endpoint="https://fixture.test/mcp",
                entrypoint="echo",
                mcp_server_id="srv-1",
            ),
            {},
            workspace_id="ws_test",
            idempotency_key=None,
            limits=ToolLimits(),
        )
    assert result.ok is True
    assert captured["headers"] == {"Authorization": "Bearer secret-token"}
    assert captured["block_private"] is True  # The runtime dials through the policy


async def test_composite_runtime_deduplicates_side_effects() -> None:
    calls = 0

    class _Store:
        def __init__(self) -> None:
            self._data: dict[str, dict[str, Any]] = {}

        async def get(self, key: str) -> dict[str, Any] | None:
            return self._data.get(key)

        async def put(self, key: str, result: dict[str, Any], ttl_s: int) -> None:
            del ttl_s
            self._data[key] = result

    class _Mcp:
        async def execute(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            from tamtree_plugin_sdk.tools import ToolResult

            return ToolResult(ok=True, output={"n": calls}, error=None, duration_ms=1)

    store = _Store()
    runtime = CompositeToolRuntime(idempotency_factory=lambda _ws: store)
    object.__setattr__(runtime, "_mcp", _Mcp())
    tool = ToolSpec(id="t1", kind="mcp_external", side_effecting=True, endpoint="https://x/mcp")
    first = await runtime.execute(
        tool, {}, workspace_id="ws_a", idempotency_key="k1", limits=ToolLimits()
    )
    second = await runtime.execute(
        tool, {}, workspace_id="ws_a", idempotency_key="k1", limits=ToolLimits()
    )
    assert first.deduplicated is False
    assert second.deduplicated is True
    assert calls == 1


async def test_a_curated_tool_reaches_the_curated_runtime() -> None:
    """`kind="curated"` is dispatched like any other kind, so a plugin node
    runs a curated backend through `ctx.run_tool` instead of constructing a
    runtime — which it could not do anyway without importing the sandbox."""
    from tamtree_plugin_sdk.tools import ToolResult

    seen: list[ToolSpec] = []

    class _Curated:
        name = "curated"

        async def execute(
            self, tool: ToolSpec, input: dict[str, object], **kwargs: object
        ) -> ToolResult:
            seen.append(tool)
            return ToolResult(ok=True, output={"rendered": True}, error=None, duration_ms=1)

    runtime = CompositeToolRuntime(curated_runtime=_Curated())
    result = await runtime.execute(
        ToolSpec(id="t", kind="curated", entrypoint="remotion"),
        {"preset": "compose"},
        workspace_id="ws",
        idempotency_key=None,
        limits=ToolLimits(),
    )

    assert result.ok and result.output == {"rendered": True}
    assert [tool.entrypoint for tool in seen] == ["remotion"]


async def test_a_curated_tool_on_a_worker_with_no_curated_runtime_says_so() -> None:
    """Better than "unsupported tool kind": the kind *is* supported, this
    deployment just has no runtime wired, and the two are different problems."""
    runtime = CompositeToolRuntime()

    result = await runtime.execute(
        ToolSpec(id="t", kind="curated", entrypoint="remotion"),
        {},
        workspace_id="ws",
        idempotency_key=None,
        limits=ToolLimits(),
    )

    assert not result.ok
    assert result.error == "curated tool runtime is not configured on this worker"
