"""The Toolbox agent: what it builds from a request, what it refuses, and how
a step's outcome becomes a result."""

import json
from collections.abc import Sequence
from typing import Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field
from starlette.testclient import TestClient
from tamtree_kernel.toolbox import ToolboxRunRequest
from tamtree_plugin_sdk.toolbox import AllowedHost, ToolboxLimits
from tamtree_runner.toolbox.agent import (
    RequestRefused,
    ToolboxAgentService,
    plan_step,
    result_of,
)
from tamtree_runner.toolbox.proxy import ProxyConfig
from tamtree_runner.toolbox.substrate import StepOutcome, StepSpec, SubstrateError

DIGEST = "sha256:" + "d" * 64


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")
    depth: int = Field(default=1, ge=1, le=3)


class _Image:
    name = "probe"
    image = f"acme/probe@{DIGEST}"
    license = "MIT"
    network: Literal["none", "targets"] = "targets"
    intrusive = False
    limits = ToolboxLimits(timeout_s=60, memory_mb=256, cpus=0.5, pids=100, requests_per_s=5.0)
    params_model: type[BaseModel] = _Params

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        assert isinstance(params, _Params)
        return ["-depth", str(params.depth), "-u", ",".join(hosts)]

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in stdout.splitlines() if line.strip()]


def _request(**overrides: Any) -> ToolboxRunRequest:
    base: dict[str, Any] = {
        "workspace_id": "ws",
        "run_id": "run",
        "step_key": "tt-0011223344556677",
        "image": "probe",
        "params": {"depth": 2},
        "targets": ["example.com"],
        "allowed_hosts": [AllowedHost("example.com")],
        "timeout_s": 600,
        "requests_per_s": 50.0,
        "concurrency": 99,
    }
    return ToolboxRunRequest(**(base | overrides))


def test_plan_builds_the_argv_and_caps_the_limits() -> None:
    spec = plan_step(_Image(), _request())
    assert spec.image == f"acme/probe@{DIGEST}"
    assert spec.argv == ["-depth", "2", "-u", "example.com"]
    # The request asked for more than the image allows; the image wins.
    assert spec.timeout_s == 60
    assert (spec.memory_mb, spec.cpus, spec.pids) == (256, 0.5, 100)
    proxy = ProxyConfig.from_env(spec.proxy_config)
    assert proxy.allowed == [AllowedHost("example.com")]
    assert proxy.requests_per_s == 5.0
    assert proxy.concurrency == 10
    assert proxy.block_private is True
    assert proxy.deadline_s > spec.timeout_s
    assert spec.labels["io.tamtree.workspace"] == "ws"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"params": {"depth": 7}}, "settings are not valid"),
        ({"params": {"image": "evil/thing"}}, "settings are not valid"),
        ({"allowed_hosts": []}, "allows no hosts"),
    ],
)
def test_plan_refuses(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(RequestRefused, match=message):
        plan_step(_Image(), _request(**overrides))


def _outcome(**overrides: Any) -> StepOutcome:
    base: dict[str, Any] = {
        "exit_code": 0,
        "stdout": '{"url": "https://example.com"}\n',
        "stderr_tail": "",
        "proxy_log": 'EGRESS {"host": "example.com", "port": 443, "allowed": true}\n',
    }
    return StepOutcome(**(base | overrides))


def test_a_clean_exit_is_parsed_into_items_with_the_egress_record() -> None:
    result = result_of(_Image(), _outcome(), 12)
    assert result.ok
    assert result.items == [{"url": "https://example.com"}]
    assert [(e.host, e.allowed) for e in result.egress] == [("example.com", True)]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"timed_out": True, "exit_code": None}, "time limit"),
        ({"oom_killed": True, "exit_code": 137}, "out of memory"),
        ({"output_exceeded": True}, "more output"),
        ({"exit_code": 2}, "status 2"),
        ({"stdout": "{not json"}, "could not be read"),
    ],
)
def test_failures_are_sentences(overrides: dict[str, Any], message: str) -> None:
    result = result_of(_Image(), _outcome(**overrides), 1)
    assert not result.ok
    assert result.items == []
    assert message in (result.error or "")


class _Substrate:
    name = "fake"

    reaped = 0

    def __init__(self, fail: bool = False) -> None:
        self.specs: list[StepSpec] = []
        self.fail = fail

    async def run_step(self, spec: StepSpec) -> StepOutcome:
        if self.fail:
            raise SubstrateError("the Docker daemon is not reachable")
        self.specs.append(spec)
        return _outcome()

    async def reap(self) -> int:
        self.reaped += 1
        return 0

    async def health(self) -> dict[str, object]:
        return {"substrate": self.name}


def _client(substrate: _Substrate, token: str | None = "s3cret") -> TestClient:
    service = ToolboxAgentService(substrate=substrate, images={"probe": _Image()}, token=token)
    return TestClient(service.app())


def test_the_api_runs_an_authorized_request() -> None:
    substrate = _Substrate()
    response = _client(substrate).post(
        "/v1/runs", json=_request().to_dict(), headers={"Authorization": "Bearer s3cret"}
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert substrate.specs[0].argv == ["-depth", "2", "-u", "example.com"]


def test_the_api_refuses_a_missing_or_wrong_token() -> None:
    substrate = _Substrate()
    client = _client(substrate)
    assert client.post("/v1/runs", json=_request().to_dict()).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert client.post("/v1/runs", json=_request().to_dict(), headers=wrong).status_code == 401
    assert substrate.specs == []


def test_the_api_refuses_an_image_it_does_not_have() -> None:
    substrate = _Substrate()
    response = _client(substrate, token=None).post(
        "/v1/runs", json=_request(image="nmap").to_dict()
    )
    assert response.status_code == 422
    assert "no Toolbox image called 'nmap'" in response.json()["error"]
    assert substrate.specs == []


def test_unknown_request_fields_cannot_reach_the_container() -> None:
    substrate = _Substrate()
    body = _request().to_dict() | {
        "image_ref": "alpine@sha256:" + "e" * 64,
        "binds": ["/:/host"],
        "privileged": True,
        "argv": ["sh", "-c", "id"],
    }
    response = _client(substrate, token=None).post("/v1/runs", json=body)
    assert response.status_code == 200
    [spec] = substrate.specs
    assert spec.image == f"acme/probe@{DIGEST}"
    assert spec.argv == ["-depth", "2", "-u", "example.com"]


def test_a_substrate_failure_is_a_503() -> None:
    response = _client(_Substrate(fail=True), token=None).post(
        "/v1/runs", json=_request().to_dict()
    )
    assert response.status_code == 503


def test_the_agent_reaps_once_on_its_own_event_loop_at_start() -> None:
    """Reaping before the server's loop exists leaves the substrate's client
    holding a connection from a closed loop, and the first request fails."""
    substrate = _Substrate()
    service = ToolboxAgentService(substrate=substrate, images={"probe": _Image()}, token="t")
    with TestClient(service.app(reap_on_start=True)) as client:
        assert client.get("/healthz").status_code == 200
    assert substrate.reaped == 1
    with TestClient(service.app()) as client:
        client.get("/healthz")
    assert substrate.reaped == 1
