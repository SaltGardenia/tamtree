"""MP4: an application extension's MCP tools, served on `/v1/mcp`.

The extension describes tools as data (`ExtensionMcpTool`) over its own
`/v1/x/{name}` routes; the core checks each against those routes when the app
is created and serves it like a core tool, as one request through the full
`/v1` stack with the caller's key.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.application import ApplicationExtensionError, ExtensionMcpTool
from tamtree_server.platform.app import create_app
from tamtree_testkit.application import FakeApplicationExtension, installed_application_extension

from .test_extension_api_routes import AUTHORIZATION, ThingList, _api_router, _app, _mint, _owner
from .test_mcp_api import PUBLIC_URL, _mcp_op


class ThingIdIn(BaseModel):
    thing_id: str


class NoArgs(BaseModel):
    pass


GET_THING = ExtensionMcpTool(
    name="fake_thing_get",
    description="One thing.",
    method="GET",
    path="/things/{thing_id}",
    scope="read:things",
    input=ThingIdIn,
    read_only=True,
)
LIST_THINGS = ExtensionMcpTool(
    name="fake_things_list",
    description="Every thing.",
    method="GET",
    path="/things",
    scope="read:things",
    input=NoArgs,
    output=ThingList,
    read_only=True,
)


def _fake(*tools: ExtensionMcpTool, name: str = "fake") -> Any:
    return FakeApplicationExtension(
        name=name,
        api_routers=[_api_router()],
        mcp_tools=list(tools),
        authorization=AUTHORIZATION,
    )


@pytest.fixture(autouse=True)
def _public_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)


@pytest.fixture
def fake() -> Iterator[Any]:
    with installed_application_extension(_fake(GET_THING, LIST_THINGS)):
        yield


async def _token(app_engine: AsyncEngine, scopes: list[str]) -> tuple[Any, str, str]:
    app = _app(app_engine)
    async with _owner(app) as (client, workspace_id):
        minted = await _mint(client, scopes)
    assert minted.status_code == 201, minted.text
    return app, str(minted.json()["key"]), workspace_id


def _listed(result: dict[str, Any]) -> set[str]:
    return {tool["name"] for tool in result["tools"]}


def _error(result: dict[str, Any]) -> dict[str, Any]:
    import json

    assert result["isError"] is True, result
    return dict(json.loads(result["content"][0]["text"])["error"])


async def test_a_key_with_the_scope_lists_and_calls_the_extension_tools(
    fake: Any, app_engine: AsyncEngine
) -> None:
    app, token, workspace_id = await _token(app_engine, ["read:things"])
    listed = await _mcp_op(app, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert {"fake_thing_get", "fake_things_list"} <= _listed(listed)
    called = await _mcp_op(
        app,
        token,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "fake_thing_get", "arguments": {"thing_id": "7"}},
        },
    )
    # Through `/v1/x/fake/things/{thing_id}` with the key: its workspace, not a guess.
    assert called["structuredContent"] == {"id": "7", "workspace_id": workspace_id}
    listing = await _mcp_op(
        app,
        token,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "fake_things_list", "arguments": {}},
        },
    )
    assert listing["structuredContent"] == {"items": [{"id": "1"}]}


async def test_a_key_without_the_scope_neither_sees_nor_calls_them(
    fake: Any, app_engine: AsyncEngine
) -> None:
    app, token, _ = await _token(app_engine, ["read:runs"])
    listed = await _mcp_op(app, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert not {"fake_thing_get", "fake_things_list"} & _listed(listed)
    called = await _mcp_op(
        app,
        token,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "fake_thing_get", "arguments": {"thing_id": "7"}},
        },
    )
    assert _error(called)["code"] == "forbidden"  # the route's own refusal


async def test_without_the_extension_its_tools_are_gone(app_engine: AsyncEngine) -> None:
    with installed_application_extension(None):
        app, token, _ = await _token(app_engine, ["read:runs"])
        listed = await _mcp_op(app, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        called = await _mcp_op(
            app,
            token,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "fake_thing_get", "arguments": {"thing_id": "7"}},
            },
        )
    assert not any(name.startswith("fake_") for name in _listed(listed))
    assert _error(called)["code"] == "not_found"


def _bad(**changes: Any) -> ExtensionMcpTool:
    from dataclasses import replace

    return replace(GET_THING, **changes)


@pytest.mark.parametrize(
    ("tool", "message"),
    [
        (_bad(name="thing_get"), "must start with 'fake_'"),
        (_bad(path="/nothing"), "not one of its API routes"),
        (_bad(method="POST"), "not one of its API routes"),
        (_bad(scope="read:workspace"), "its route declares 'read:things'"),
        (_bad(input=dict), "input must be a pydantic model"),
    ],
)
def test_a_tool_that_does_not_match_its_route_stops_the_app(
    tool: ExtensionMcpTool, message: str
) -> None:
    with (
        installed_application_extension(_fake(tool)),
        pytest.raises(ApplicationExtensionError, match=message),
    ):
        create_app()


def test_a_tool_may_not_take_a_core_tools_name() -> None:
    clash = _bad(name="flows_list")
    with (
        installed_application_extension(_fake(clash, name="flows")),
        pytest.raises(ApplicationExtensionError, match="repeats another tool's name"),
    ):
        create_app()


def test_two_tools_may_not_share_a_name() -> None:
    with (
        installed_application_extension(_fake(GET_THING, GET_THING)),
        pytest.raises(ApplicationExtensionError, match="repeats another tool's name"),
    ):
        create_app()
