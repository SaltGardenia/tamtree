"""`tamtree.toolbox_images`: the registry checks the Protocol and the digest pin."""

from collections.abc import Sequence
from typing import Any, Literal

import pytest
from pydantic import BaseModel
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_kernel.toolbox import ToolboxRunRequest, result_from_dict, result_to_dict
from tamtree_plugin_sdk.groups import GROUP_TOOLBOX_IMAGES
from tamtree_plugin_sdk.toolbox import AllowedHost, EgressRecord, ToolboxLimits, ToolboxResult

DIGEST = "sha256:" + "b" * 64


class _Params(BaseModel):
    pass


class _Image:
    name = "probe"
    image = f"acme/probe@{DIGEST}"
    license = "MIT"
    network: Literal["none", "targets"] = "targets"
    intrusive = False
    limits = ToolboxLimits()
    params_model = _Params

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        return list(hosts)

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        return []


def test_a_pinned_image_registers() -> None:
    registry = PluginRegistry()
    registry.register(GROUP_TOOLBOX_IMAGES, "probe", _Image(), plugin="acme")
    assert set(registry.toolbox_images()) == {"probe"}


def test_an_unpinned_image_is_refused() -> None:
    image = _Image()
    image.image = "acme/probe:latest"
    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match="not pinned by digest"):
        registry.register(GROUP_TOOLBOX_IMAGES, "probe", image, plugin="acme")


def test_something_that_is_not_an_image_is_refused() -> None:
    registry = PluginRegistry()
    with pytest.raises(PluginRefusedError, match="ToolboxImage"):
        registry.register(GROUP_TOOLBOX_IMAGES, "probe", object(), plugin="acme")


def test_request_and_result_survive_the_wire() -> None:
    request = ToolboxRunRequest(
        workspace_id="ws",
        run_id="run",
        step_key="tt-0123456789abcdef",
        image="probe",
        params={"x": 1},
        targets=["https://a.example.com/x"],
        allowed_hosts=[AllowedHost("a.example.com", ports=(80, 443, 8443))],
        timeout_s=30,
        requests_per_s=2.0,
        concurrency=3,
    )
    assert ToolboxRunRequest.from_dict(request.to_dict()) == request
    result = ToolboxResult(
        ok=True,
        items=[{"url": "x"}],
        exit_code=0,
        duration_ms=5,
        egress=[EgressRecord("a.example.com", 443, True)],
    )
    assert result_from_dict(result_to_dict(result)) == result
