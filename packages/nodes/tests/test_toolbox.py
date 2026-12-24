"""The httpx Toolbox image and the Run tool node."""

import json

import pytest
from pydantic import ValidationError
from tamtree_nodes import RunToolNode
from tamtree_nodes.toolbox.images import TOOLBOX_IMAGES, HttpxImage, HttpxParams
from tamtree_nodes.toolbox.node import parse_targets
from tamtree_plugin_sdk.context import NodeConfigurationError, StepExecutionError
from tamtree_plugin_sdk.testing import NodeContract, ToolboxImageContract
from tamtree_plugin_sdk.testing.fakes import FakeExecutionContext
from tamtree_plugin_sdk.toolbox import (
    EgressRecord,
    ToolboxImage,
    ToolboxResult,
    pinned_image_problem,
)


def test_httpx_satisfies_the_contract_and_is_pinned() -> None:
    [image] = TOOLBOX_IMAGES
    assert isinstance(image, ToolboxImage)
    assert pinned_image_problem(image.image) is None
    assert image.network == "targets"
    assert image.intrusive is False


def test_httpx_command_is_a_fixed_argv() -> None:
    image = HttpxImage()
    argv = image.command(
        params=HttpxParams(follow_redirects=True, timeout_s=5),
        hosts=["a.example.com", "https://b.example.com/x"],
    )
    assert argv[:2] == ["-u", "a.example.com,https://b.example.com/x"]
    assert "-json" in argv and "-silent" in argv and "-duc" in argv
    assert argv[argv.index("-timeout") + 1] == "5"
    assert "-fr" in argv and "-td" not in argv
    assert all(isinstance(arg, str) for arg in argv)


@pytest.mark.parametrize(
    "bad", [{"timeout_s": 0}, {"timeout_s": 999}, {"retries": 9}, {"cmd": "id"}]
)
def test_httpx_params_are_bounded(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        HttpxParams.model_validate(bad)


def test_httpx_parse_keeps_the_useful_fields_and_skips_noise() -> None:
    line = {
        "url": "https://example.com",
        "status_code": 200,
        "title": "Example Domain",
        "webserver": "ECS",
        "a": ["93.184.216.34"],
        "resolvers": ["1.1.1.1:53"],
        "words": 30,
    }
    stdout = "\n".join(
        [
            json.dumps(line),
            "[INF] Current httpx version",
            "{not json",
            "{" + '"x": "' + "y" * 300_000 + '"}',
            json.dumps(["not", "a", "dict"]),
        ]
    )
    assert HttpxImage().parse(stdout) == [
        {
            "url": "https://example.com",
            "status_code": 200,
            "title": "Example Domain",
            "webserver": "ECS",
        }
    ]


class TestRunToolNodeContract(NodeContract):
    def make_node(self) -> RunToolNode:
        return RunToolNode()

    def make_context(self) -> FakeExecutionContext:
        return FakeExecutionContext(
            params={"image": "httpx", "targets": "a.example.com"},
            toolbox_results={"httpx": ToolboxResult(ok=True, items=[{"url": "x"}])},
        )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "a.example.com, b.example.com\nc.example.com",
            ["a.example.com", "b.example.com", "c.example.com"],
        ),
        (["a.example.com", "a.example.com", " "], ["a.example.com"]),
        (None, []),
        ("", []),
    ],
)
def test_parse_targets(raw: object, expected: list[str]) -> None:
    assert parse_targets(raw) == expected


async def test_run_tool_turns_results_into_items() -> None:
    result = ToolboxResult(
        ok=True,
        items=[{"url": "https://a.example.com"}, {"url": "https://b.example.com"}],
        egress=[EgressRecord("a.example.com", 443, True)],
    )
    ctx = FakeExecutionContext(
        params={
            "image": "httpx",
            "targets": "a.example.com, b.example.com",
            "settings": '{"follow_redirects": true}',
        },
        toolbox_results={"httpx": result},
    )
    out = await RunToolNode().execute(ctx)
    assert [item.json_["url"] for item in out["main"]] == [
        "https://a.example.com",
        "https://b.example.com",
    ]
    assert ctx.toolbox_calls == [
        ("httpx", {"follow_redirects": True}, ["a.example.com", "b.example.com"])
    ]


async def test_a_failed_tool_is_a_step_error_with_its_reason() -> None:
    ctx = FakeExecutionContext(
        params={"image": "httpx", "targets": "a.example.com"},
        toolbox_results={
            "httpx": ToolboxResult(
                ok=False, error="httpx exited with status 1.", stderr_tail="bad flag"
            )
        },
    )
    with pytest.raises(StepExecutionError, match=r"status 1\. bad flag"):
        await RunToolNode().execute(ctx)


@pytest.mark.parametrize("settings", ["[1, 2]", "{not json"])
async def test_settings_must_be_a_json_object(settings: str) -> None:
    ctx = FakeExecutionContext(
        params={"image": "httpx", "targets": "a.example.com", "settings": settings},
        toolbox_results={"httpx": ToolboxResult(ok=True)},
    )
    with pytest.raises(NodeConfigurationError, match="JSON object"):
        await RunToolNode().execute(ctx)


class TestHttpxImageContract(ToolboxImageContract):
    def make_image(self) -> ToolboxImage:
        return HttpxImage()

    def sample_output(self) -> str:
        return (
            '{"url": "https://example.com", "input": "example.com", "status_code": 200,'
            ' "title": "Example Domain", "webserver": "ECS", "a": ["93.184.215.14"]}\n'
        )
