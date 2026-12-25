"""Toolbox admission (capability packs B1): what `ctx.run_toolbox` refuses
before any container exists, and what it hands the agent when it does not.

The Target lookup itself is `find_covering_target`, covered against Postgres
by the server's targets store tests; here it is replaced by a dict."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, Literal

import pytest
from pydantic import BaseModel, Field
from tamtree_engine.targets import toolbox as gateway_module
from tamtree_engine.targets.store import TargetRow
from tamtree_engine.targets.toolbox import ToolboxGateway, allowed_host_of
from tamtree_kernel.toolbox import ToolboxRunRequest
from tamtree_plugin_sdk.context import NodeConfigurationError
from tamtree_plugin_sdk.toolbox import AllowedHost, ToolboxLimits, ToolboxResult

NOW = datetime(2026, 12, 24, tzinfo=UTC)


class _Params(BaseModel):
    depth: int = Field(default=1, ge=1, le=3)


class _Image:
    name = "probe"
    image = "acme/probe@sha256:" + "c" * 64
    license = "MIT"
    network: Literal["none", "targets"] = "targets"
    intrusive = False
    limits = ToolboxLimits(timeout_s=120, requests_per_s=10.0, concurrency=5)
    params_model = _Params

    def command(self, *, params: BaseModel, hosts: Sequence[str]) -> list[str]:
        return list(hosts)

    def parse(self, stdout: str) -> list[dict[str, Any]]:
        return []


def _target(
    value: str,
    *,
    kind: Literal["domain", "url"] = "domain",
    include_subdomains: bool = False,
    intrusive: bool = False,
    pacing: str = "standard",
) -> TargetRow:
    return TargetRow(
        id="t-" + value,
        workspace_id="ws",
        kind=kind,
        value=value,
        include_subdomains=include_subdomains,
        method="dns",
        token="tamtree-verify=x",
        state="verified",
        failures=0,
        last_error=None,
        verified_at=NOW,
        last_checked_at=NOW,
        intrusive=intrusive,
        pacing=pacing,
        created_by=None,
        created_at=NOW,
        updated_at=NOW,
    )


class _Agent:
    def __init__(self) -> None:
        self.requests: list[ToolboxRunRequest] = []

    async def run(self, request: ToolboxRunRequest) -> ToolboxResult:
        self.requests.append(request)
        return ToolboxResult(ok=True, items=[{"ok": 1}])


@asynccontextmanager
async def _db() -> AsyncIterator[Any]:
    yield object()


@pytest.fixture
def covering(monkeypatch: pytest.MonkeyPatch) -> dict[str, TargetRow]:
    table: dict[str, TargetRow] = {}

    async def find(conn: Any, address: str) -> TargetRow | None:
        return table.get(address)

    async def scope(conn: Any, workspace_id: str) -> None:
        assert workspace_id == "ws"

    monkeypatch.setattr(gateway_module, "find_covering_target", find)
    monkeypatch.setattr(gateway_module, "_scope", scope)
    return table


def _gateway(agent: _Agent | None, image: Any = None) -> ToolboxGateway:
    image = image or _Image()
    return ToolboxGateway(
        images={image.name: image},
        agent=agent,
        db=_db,
        workspace_id="ws",
        run_id="run-1",
        step_key="tt-abc",
    )


async def test_an_admitted_step_reaches_the_agent(covering: dict[str, TargetRow]) -> None:
    covering["example.com"] = _target("example.com", include_subdomains=True)
    covering["https://app.test.org:8443/a"] = _target(
        "https://app.test.org:8443/", kind="url", pacing="gentle"
    )
    agent = _Agent()
    result = await _gateway(agent).run(
        "probe", {"depth": 2}, ["example.com", "https://app.test.org:8443/a"]
    )
    assert result.ok
    [request] = agent.requests
    assert request.image == "probe"
    assert request.params == {"depth": 2}
    assert request.targets == ["example.com", "https://app.test.org:8443/a"]
    assert set(request.allowed_hosts) == {
        AllowedHost("example.com", include_subdomains=True),
        AllowedHost("app.test.org", ports=(80, 443, 8443)),
    }
    # The gentlest Target paces the whole step.
    assert request.requests_per_s == 2.0
    assert request.timeout_s == 120


async def test_an_uncovered_address_is_refused(covering: dict[str, TargetRow]) -> None:
    covering["example.com"] = _target("example.com")
    agent = _Agent()
    with pytest.raises(NodeConfigurationError, match="not covered by a verified Target"):
        await _gateway(agent).run("probe", {}, ["example.com", "other.net"])
    assert agent.requests == []


async def test_an_intrusive_image_needs_an_intrusive_target(
    covering: dict[str, TargetRow],
) -> None:
    covering["example.com"] = _target("example.com")
    image = _Image()
    image.intrusive = True
    with pytest.raises(NodeConfigurationError, match="not marked intrusive"):
        await _gateway(_Agent(), image).run("probe", {}, ["example.com"])
    covering["example.com"] = _target("example.com", intrusive=True)
    assert (await _gateway(_Agent(), image).run("probe", {}, ["example.com"])).ok


@pytest.mark.parametrize(
    ("image", "params", "targets", "message"),
    [
        ("nmap", {}, ["example.com"], "no Toolbox image called 'nmap'"),
        ("probe", {"depth": 9}, ["example.com"], "settings are not valid"),
        ("probe", {"rm": True}, ["example.com"], None),
        ("probe", {}, [], "needs at least one Target"),
        ("probe", {}, [" "], "needs at least one Target"),
    ],
)
async def test_bad_requests_are_refused(
    covering: dict[str, TargetRow],
    image: str,
    params: dict[str, Any],
    targets: list[str],
    message: str | None,
) -> None:
    covering["example.com"] = _target("example.com")
    if message is None:  # extra keys are the params model's call; this one ignores them
        assert (await _gateway(_Agent()).run(image, params, targets)).ok
        return
    with pytest.raises(NodeConfigurationError, match=message):
        await _gateway(_Agent()).run(image, params, targets)


async def test_too_many_targets_are_refused(covering: dict[str, TargetRow]) -> None:
    with pytest.raises(NodeConfigurationError, match="at most"):
        await _gateway(_Agent()).run("probe", {}, [f"h{i}.example.com" for i in range(51)])


async def test_no_agent_says_so_after_admission(covering: dict[str, TargetRow]) -> None:
    covering["example.com"] = _target("example.com")
    with pytest.raises(NodeConfigurationError, match="not installed"):
        await _gateway(None).run("probe", {}, ["example.com"])


def test_allowed_host_of_a_url_target_keeps_its_port() -> None:
    assert allowed_host_of(_target("https://a.example.com/x/", kind="url")) == AllowedHost(
        "a.example.com"
    )
    assert allowed_host_of(_target("http://a.example.com:8080/", kind="url")) == AllowedHost(
        "a.example.com", ports=(80, 443, 8080)
    )
