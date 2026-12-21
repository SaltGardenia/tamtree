"""`PostgresFlowProvider` id handling.

No database here on purpose: the behavior under test is that a malformed
`flow_id` is rejected *before* any SQL is issued, so the fixture is an engine
that fails the test if it is touched at all.
"""

from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.flows.provider import PostgresFlowProvider, _as_flow_uuid

FLOW_ID = "6f1b2c3d-4e5f-4a6b-8c9d-0e1f2a3b4c5d"


class _ExplodingEngine:
    """Stands in for `AsyncEngine`; any use of it is the failure."""

    def begin(self) -> Any:
        raise AssertionError("flow_id should have been rejected before any SQL")


def _provider() -> PostgresFlowProvider:
    return PostgresFlowProvider(cast(AsyncEngine, _ExplodingEngine()))


@pytest.mark.parametrize(
    "raw",
    [
        FLOW_ID,
        FLOW_ID.upper(),
        f"  {FLOW_ID}  ",
        FLOW_ID.replace("-", ""),
    ],
)
def test_as_flow_uuid_canonicalizes_every_accepted_spelling(raw: str) -> None:
    assert _as_flow_uuid(raw) == FLOW_ID


@pytest.mark.parametrize(
    "raw",
    [
        "SHP-006",  # the motivating hallucination: a shipment id, not a flow
        "the delivery exception pipeline",
        "",
        "   ",
        FLOW_ID[:-1],
    ],
)
def test_as_flow_uuid_rejects_non_uuids(raw: str) -> None:
    assert _as_flow_uuid(raw) is None


async def test_resolve_published_soft_fails_on_a_non_uuid() -> None:
    """None, not a raised `DataError`.

    `prepare_pipeline_call` turns None into a `PipelineCallPlan(error=...)`
    the crew hands back to the agent — an unresolvable flow must never be
    what fails the run (activity contract).
    """
    assert await _provider().resolve_published("ws-1", "SHP-006") is None


async def test_load_raises_lookup_error_on_a_non_uuid() -> None:
    """`load`'s existing contract for "no such flow" is `LookupError`; a
    malformed id resolves to the same miss rather than a driver error."""
    with pytest.raises(LookupError, match="SHP-006"):
        await _provider().load("ws-1", "SHP-006", 1)


async def test_a_well_formed_id_still_reaches_the_database() -> None:
    """The guard must not swallow real ids — a canonical UUID goes through to
    SQL, which is what the exploding engine reports."""
    with pytest.raises(AssertionError, match="before any SQL"):
        await _provider().resolve_published("ws-1", FLOW_ID)


class _OneRowEngine:
    """An engine that answers the definition query once, then fails if used
    again: what a second load of the same published version must not do."""

    def __init__(self, definition: dict[str, Any]) -> None:
        self.definition = definition
        self.calls = 0

    def begin(self) -> Any:
        self.calls += 1
        if self.calls > 1:
            raise AssertionError("a published version was read from the database twice")
        engine = self

        class _Conn:
            async def __aenter__(self) -> "_Conn":
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def execute(self, statement: Any, params: Any = None) -> Any:
                class _Result:
                    def first(self) -> Any:
                        return type("Row", (), {"definition": engine.definition})()

                return _Result()

        return _Conn()


async def test_a_published_version_is_read_once_and_each_load_is_its_own_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A published `(flow, version)` never changes, so every step after the
    first loads it from the provider's cache. Each load is a fresh object:
    a caller changing its definition cannot change the next caller's."""
    import tamtree_server.flows.provider as module

    async def no_tenant(conn: Any, workspace_id: str) -> None:
        return None

    monkeypatch.setattr(module, "set_tenant", no_tenant)
    definition = {
        "flow_type": "pipeline",
        "nodes": [{"id": "a", "type": "test.a", "position": [0, 0], "params": {"x": {"y": 1}}}],
        "connections": [],
        "nodes_in_order": ["a"],
    }
    engine = _OneRowEngine(definition)
    provider = PostgresFlowProvider(cast(AsyncEngine, engine))

    first = await provider.load("ws-1", FLOW_ID, 3)
    first.nodes[0].params["x"]["y"] = 2
    second = await provider.load("ws-1", FLOW_ID, 3)

    assert engine.calls == 1
    assert second is not first
    assert second.nodes[0].params == {"x": {"y": 1}}
