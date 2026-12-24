"""The wire between a worker and the Toolbox agent (capability packs B1).

The engine admits a Toolbox step (image registered, params valid, every Target
verified) and hands the agent a `ToolboxRunRequest`; the agent runs it on its
container substrate behind a per-step egress proxy and answers with the SDK's
`ToolboxResult`. Both sides live above the kernel (`tamtree_engine`,
`tamtree_runner`) and may not import each other, so the request and the
`ToolboxAgent` protocol live here.

The request names an image by **name**, never by reference, and carries params
rather than an argv: the agent resolves the name among the images installed on
*its own* side and builds the argv itself, so a worker cannot hand it an image
or a command line.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, runtime_checkable

from tamtree_plugin_sdk.toolbox import AllowedHost, EgressRecord, ToolboxResult

__all__ = ["ToolboxAgent", "ToolboxRunRequest", "result_from_dict", "result_to_dict"]


@dataclass(frozen=True)
class ToolboxRunRequest:
    workspace_id: str
    run_id: str
    #: Unique per step attempt; names the step's network and containers.
    step_key: str
    image: str
    params: dict[str, Any]
    #: The admitted Target addresses the tool is pointed at.
    targets: list[str]
    #: What the step's proxy lets through.
    allowed_hosts: list[AllowedHost] = field(default_factory=list)
    timeout_s: int = 300
    requests_per_s: float = 10.0
    concurrency: int = 10

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolboxRunRequest:
        hosts = [
            AllowedHost(
                host=str(h["host"]),
                include_subdomains=bool(h.get("include_subdomains", False)),
                ports=tuple(int(p) for p in h.get("ports") or (80, 443)),
            )
            for h in data.get("allowed_hosts") or []
        ]
        return cls(
            workspace_id=str(data["workspace_id"]),
            run_id=str(data["run_id"]),
            step_key=str(data["step_key"]),
            image=str(data["image"]),
            params=dict(data.get("params") or {}),
            targets=[str(t) for t in data.get("targets") or []],
            allowed_hosts=hosts,
            timeout_s=int(data.get("timeout_s", 300)),
            requests_per_s=float(data.get("requests_per_s", 10.0)),
            concurrency=int(data.get("concurrency", 10)),
        )


def result_to_dict(result: ToolboxResult) -> dict[str, Any]:
    return asdict(result)


def result_from_dict(data: dict[str, Any]) -> ToolboxResult:
    return ToolboxResult(
        ok=bool(data.get("ok")),
        items=list(data.get("items") or []),
        exit_code=data.get("exit_code"),
        error=data.get("error"),
        duration_ms=int(data.get("duration_ms") or 0),
        egress=[EgressRecord(**e) for e in data.get("egress") or []],
        stderr_tail=str(data.get("stderr_tail") or ""),
    )


@runtime_checkable
class ToolboxAgent(Protocol):
    """How a worker reaches the Toolbox agent. The HTTP client in
    `tamtree_runner.toolbox.client` is the implementation; tests pass a fake."""

    async def run(self, request: ToolboxRunRequest) -> ToolboxResult: ...
