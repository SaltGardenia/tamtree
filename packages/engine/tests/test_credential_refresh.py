"""`ctx.refresh_credential` (2.5.0): the engine passes a node's refused token to
the provider's optional `refresh`, and answers `None` for a provider without one."""

from __future__ import annotations

from typing import Any

from tamtree_engine import InMemoryObjectStore, RunInput
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_kernel import NodeInstance

RUN = RunInput(run_id="run-r-1", flow_id="flow-r", flow_version=1, workspace_id="ws-1")
NODE = NodeInstance(
    id="up",
    type="youtube.upload_video",
    params={},
    position=(0.0, 0.0),
    credentials={"youtube_oauth": "cred-1"},
)


class _Provider:
    """Hands out one token, and a newer one when asked to refresh."""

    def __init__(self) -> None:
        self.refreshes: list[dict[str, Any]] = []

    async def get(
        self, workspace_id: str, credential_id: str, *, run_id: str | None = None
    ) -> dict[str, str]:
        return {"access_token": "old"}

    async def put(self, workspace_id: str, credential_id: str, data: dict[str, str]) -> None:
        raise AssertionError("unused")

    async def delete(self, workspace_id: str, credential_id: str) -> None:
        raise AssertionError("unused")


class _RefreshingProvider(_Provider):
    async def refresh(
        self,
        workspace_id: str,
        credential_id: str,
        *,
        rejected: dict[str, str],
        run_id: str | None = None,
    ) -> dict[str, str] | None:
        self.refreshes.append(
            {"ws": workspace_id, "id": credential_id, "rejected": rejected, "run": run_id}
        )
        return {"access_token": "new"}


def _ctx(provider: _Provider) -> _NodeExecutionContext:
    return _NodeExecutionContext(
        run=RUN,
        node=NODE,
        inputs={},
        node_items={},
        store=InMemoryObjectStore(),
        credential_provider=provider,
    )


async def test_a_refusal_reaches_the_provider_with_the_bound_credential() -> None:
    provider = _RefreshingProvider()
    ctx = _ctx(provider)
    rejected = await ctx.credential("youtube_oauth")

    assert await ctx.refresh_credential("youtube_oauth", rejected) == {"access_token": "new"}
    assert provider.refreshes == [
        {"ws": "ws-1", "id": "cred-1", "rejected": {"access_token": "old"}, "run": "run-r-1"}
    ]


async def test_a_provider_that_cannot_refresh_answers_none() -> None:
    ctx = _ctx(_Provider())
    assert await ctx.refresh_credential("youtube_oauth", {"access_token": "old"}) is None
