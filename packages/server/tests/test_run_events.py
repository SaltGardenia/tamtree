"""The lifecycle trace, persisted (`run_events`).

The point of the feature is that a *finished* run keeps its story. So the
central test here deliberately deletes the Redis stream before reading —
proving `GET /api/runs/{id}/events` answers from Postgres and not from a
still-warm cache, which is exactly the state a run is in a day after it ended.

The rest pins the constraints the table is built around: month partitions with
a `created_at >=` bound on every query, RLS by workspace, `token` events never
stored, and a sink that drops rows rather than ever failing a run.
"""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.events import (
    ActEvent,
    LlmCallEvent,
    ObserveEvent,
    RunCompleteEvent,
    ThinkEvent,
    TokenEvent,
)
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform import telemetry
from tamtree_server.platform.app import create_app
from tamtree_server.runs import run_events as runevents
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.run_events import (
    CAPTURE_SETTING,
    DEFAULT_RETENTION_DAYS,
    RETENTION_SETTING,
    PersistentRunEventSink,
    PgTraceStore,
)
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="run-events-secret-0123456789ab"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Trace Tester",
            "email": f"trace-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    yield client
    await client.aclose()


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"e-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _seed_run(
    admin_engine: AsyncEngine, workspace_id: str, *, flow_type: str = "pipeline"
) -> str:
    """A flow and a completed run to hang trace events off. The name carries
    the flow id's own suffix — flow names are unique per workspace now, and a
    caller seeding two runs in the same workspace (a run and a foreign run to
    contrast it against) needs two flows that don't collide."""
    flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, :type)"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"traced-{flow_id[:8]}", "type": flow_type},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 1, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
    return run_id


async def _ensure_partition(admin_engine: AsyncEngine, when: datetime) -> None:
    """0056 pre-creates the current and next month only (the partition
    workflow rolls the rest at runtime — `partitions.py`), so a test
    seeding outside that span creates its own, as the admin role."""
    start = datetime(when.year, when.month, 1, tzinfo=UTC)
    end = datetime(
        start.year + 1 if start.month == 12 else start.year,
        1 if start.month == 12 else start.month + 1,
        1,
        tzinfo=UTC,
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                f"CREATE TABLE IF NOT EXISTS run_events_{start:%Y%m} PARTITION OF run_events"
                f" FOR VALUES FROM ('{start.isoformat()}') TO ('{end.isoformat()}')"
            )
        )


async def _seed_event(
    admin_engine: AsyncEngine,
    workspace_id: str,
    run_id: str,
    *,
    seq: int,
    event: str = "think",
    member: str | None = None,
    iteration: int | None = 1,
    days_ago: int = 0,
) -> None:
    when = datetime.now(UTC) - timedelta(days=days_ago)
    if days_ago:
        await _ensure_partition(admin_engine, when)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, member,"
                " iteration, step_id, payload, created_at)"
                " VALUES (:ws, :run, :seq, :event, :member, :iteration, NULL,"
                " CAST(:payload AS jsonb), :created_at)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "seq": seq,
                "event": event,
                "member": member,
                "iteration": iteration,
                "payload": f'{{"event": "{event}", "seq": {seq}}}',
                "created_at": when,
            },
        )


# -- the table -----------------------------------------------------------------


async def test_run_events_is_month_partitioned_with_rls(admin_engine: AsyncEngine) -> None:
    """A partitioned table with tenant isolation forced on."""
    async with admin_engine.begin() as conn:
        strategy = (
            await conn.execute(
                text(
                    "SELECT partstrat FROM pg_partitioned_table p"
                    " JOIN pg_class c ON c.oid = p.partrelid WHERE c.relname = 'run_events'"
                )
            )
        ).scalar_one()
        forced = (
            await conn.execute(
                text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'run_events'")
            )
        ).scalar_one()
        partitions = (
            await conn.execute(
                text("SELECT count(*) FROM pg_class WHERE relname LIKE 'run_events_2%'")
            )
        ).scalar_one()
    assert strategy == b"r"  # RANGE ("char" comes back as bytes over asyncpg)
    assert forced is True
    assert partitions >= 2  # current + next month, pre-created by 0056


@pytest.mark.parametrize("role", ["tamtree_app", "tamtree_engine", "tamtree_ai"])
@pytest.mark.parametrize("verb", ["SELECT", "INSERT", "DELETE"])
async def test_run_events_grants(admin_engine: AsyncEngine, role: str, verb: str) -> None:
    """Workers publish, the API publishes `human_message` and reads, and both
    sides delete: retention on the worker, GDPR erase on the API."""
    async with admin_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege(:role, 'run_events', :verb)"),
                {"role": role, "verb": verb},
            )
        ).scalar_one()
    assert held, f"{role} needs {verb} on run_events"


# -- the sink ------------------------------------------------------------------


def _think(run_id: str, summary: str) -> ThinkEvent:
    return ThinkEvent(run_id=run_id, seq=0, ts=datetime.now(UTC), iteration=1, summary=summary)


async def test_sink_persists_the_trace_and_skips_token_deltas(
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
    api: httpx.AsyncClient,
) -> None:
    """Every lifecycle event lands in `run_events`; token deltas never do
    (they ride best-effort pub/sub and are excluded from replay)."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_think(run_id, "planning"), workspace_id=workspace_id)
    await sink.publish_token(
        TokenEvent(run_id=run_id, seq=0, ts=datetime.now(UTC), step_id="crew", delta="hi")
    )
    await sink.publish(
        ActEvent(
            run_id=run_id, seq=0, ts=datetime.now(UTC), iteration=1, act_type="tool", target="http"
        ),
        workspace_id=workspace_id,
    )
    await sink.flush()

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT event, seq FROM run_events WHERE run_id = :run ORDER BY seq"),
                {"run": run_id},
            )
        ).all()
    assert [row.event for row in rows] == ["think", "act"]
    assert [row.seq for row in rows] == sorted(row.seq for row in rows)


async def test_sink_flushes_on_the_terminal_event_without_an_explicit_flush(
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
    api: httpx.AsyncClient,
) -> None:
    """A run ending is the moment the trace must be durable — nothing may be
    left buffered in a worker that is about to move on to another run."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_think(run_id, "planning"), workspace_id=workspace_id)
    await sink.publish(
        RunCompleteEvent(
            run_id=run_id,
            seq=0,
            ts=datetime.now(UTC),
            status="succeeded",
            output_ref=None,
            duration_ms=12,
            total_cost_usd=0.0,
        ),
        workspace_id=workspace_id,
    )

    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM run_events WHERE run_id = :run"), {"run": run_id}
            )
        ).scalar_one()
    assert count == 2


async def test_sink_never_raises_when_postgres_is_unavailable(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    """Observability degrades silently; it never fails a run. A dead database
    costs the trace rows and nothing else — the live publish still returns."""
    from tamtree_server.db import create_engine

    dead = create_engine("postgresql+asyncpg://nobody:nobody@127.0.0.1:1/nope")
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), dead)
    run_id = str(uuid.uuid4())

    entry_id = await sink.publish(_think(run_id, "planning"), workspace_id=str(uuid.uuid4()))
    await sink.flush()  # the flush itself must swallow the connection failure

    assert entry_id  # the live stream was served regardless
    await dead.dispose()


class _RecordingStore:
    """Object store that remembers whether the sink read anything at all."""

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = objects or {}
        self.reads: list[str] = []

    async def get_bytes(self, key: str) -> bytes | None:
        self.reads.append(key)
        return self.objects.get(key)

    async def put_bytes(self, key: str, data: bytes) -> None:
        self.objects[key] = data

    async def get_json(self, key: str) -> Any | None:
        raw = self.objects.get(key)
        return json.loads(raw) if raw is not None else None

    async def put_json(self, key: str, value: Any) -> None:
        self.objects[key] = json.dumps(value).encode()

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


def _llm_call_event(run_id: str, ref: str) -> LlmCallEvent:
    return LlmCallEvent(
        run_id=run_id,
        seq=0,
        ts=datetime.now(UTC),
        step_id="crew",
        iteration=0,
        model="gpt-test",
        provider="fake",
        tokens_in=3,
        tokens_out=4,
        cost_usd=0.01,
        duration_ms=12,
        payload_ref=ref,
    )


async def test_prompt_text_reaches_the_exported_span_under_the_second_opt_in(
    app_engine: AsyncEngine, redis_client: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The content export is wired end to end.

    The bodies live in the object store, not on the event, so the span emitter
    has to read them back — without that the `TAMTREE_OTEL_CONTENT` branch is
    unreachable and the operator's second opt-in silently does nothing.
    """
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    run_id, ref = str(uuid.uuid4()), "ws/w/runs/r/llm/0-0.json"
    store = _RecordingStore(
        {
            ref: json.dumps(
                {
                    "messages": [{"role": "user", "content": "what is the weather"}],
                    "completion": {"role": "assistant", "content": "sunny"},
                }
            ).encode()
        }
    )
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(runevents, "record_llm_call", lambda **kwargs: recorded.append(kwargs))
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine, object_store=store)

    await sink.publish(_llm_call_event(run_id, ref), workspace_id=str(uuid.uuid4()))
    await sink.flush()

    assert store.reads == [ref]
    assert len(recorded) == 1
    assert recorded[0]["messages"] == [{"role": "user", "content": "what is the weather"}]
    assert recorded[0]["completion"] == {"role": "assistant", "content": "sunny"}


async def test_the_bodies_are_never_read_back_without_the_content_opt_in(
    app_engine: AsyncEngine, redis_client: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Storing a prompt is not consent to export it. With the content flag
    off the sink must not even fetch the body — no read, no attributes."""
    monkeypatch.delenv("TAMTREE_OTEL_CONTENT", raising=False)
    run_id, ref = str(uuid.uuid4()), "ws/w/runs/r/llm/0-0.json"
    store = _RecordingStore({ref: b'{"messages": [], "completion": null}'})
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(runevents, "record_llm_call", lambda **kwargs: recorded.append(kwargs))
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine, object_store=store)

    await sink.publish(_llm_call_event(run_id, ref), workspace_id=str(uuid.uuid4()))
    await sink.flush()

    assert store.reads == []
    assert recorded and recorded[0]["messages"] is None
    assert recorded[0]["completion"] is None


async def test_a_missing_body_still_exports_the_calls_timings(
    app_engine: AsyncEngine, redis_client: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The capture write is fail-soft, so a body may be absent. Tokens, cost and
    duration are the point of the span — they must survive a lost transcript."""
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    run_id, ref = str(uuid.uuid4()), "ws/w/runs/r/llm/0-0.json"
    store = _RecordingStore()  # the object was never written
    recorded: list[dict[str, Any]] = []
    monkeypatch.setattr(runevents, "record_llm_call", lambda **kwargs: recorded.append(kwargs))
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine, object_store=store)

    await sink.publish(_llm_call_event(run_id, ref), workspace_id=str(uuid.uuid4()))
    await sink.flush()

    assert recorded[0]["messages"] is None
    assert recorded[0]["tokens_in"] == 3 and recorded[0]["duration_ms"] == 12


# -- the read API --------------------------------------------------------------


# -- Tool calls on the exported trace ----------------------------------


def _act(run_id: str, target: str, *, at: datetime, iteration: int = 1) -> ActEvent:
    return ActEvent(
        run_id=run_id, seq=0, ts=at, iteration=iteration, act_type="tool", target=target
    )


def _observe(
    run_id: str, summary: str, *, at: datetime, iteration: int = 1, member: str | None = None
) -> ObserveEvent:
    return ObserveEvent(
        run_id=run_id, seq=0, ts=at, iteration=iteration, summary=summary, member=member
    )


async def test_a_tool_call_becomes_one_execute_tool_span(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """Tool calls were in the persisted trace but nowhere on the wire, so an
    exported agent loop showed its model calls and nothing about what the agent
    actually did — usually the slow part."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "http_get", at=started), workspace_id="ws-1")
    await sink.publish(
        _observe(run_id, "200 OK", at=started + timedelta(milliseconds=1500)),
        workspace_id="ws-1",
    )
    await sink.flush()

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert span.name == "execute_tool http_get"
    assert span.attributes["gen_ai.operation.name"] == "execute_tool"
    assert span.attributes["gen_ai.tool.name"] == "http_get"
    # Timed by the events themselves, not by when the sink flushed them.
    assert (span.end_time - span.start_time) == 1_500_000_000
    # A crew segment records no StepRecord, so the run span is the real parent.
    assert span.parent.span_id == telemetry._run_trace_ids(run_id)[1]


async def test_an_act_and_its_observe_pair_across_two_flush_batches(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """The buffer flushes every 32 rows or 2 s, and a tool call takes as long as
    it takes — so the two halves of a pair routinely land in different batches.
    Pairing within one flush would report almost every call as unobserved."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "search", at=started), workspace_id="ws-1")
    await sink.flush()
    assert [s for s in spans.finished() if s.name.startswith("execute_tool")] == []

    await sink.publish(
        _observe(run_id, "3 hits", at=started + timedelta(seconds=2)), workspace_id="ws-1"
    )
    await sink.flush()

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert span.name == "execute_tool search"
    assert "tamtree.tool.observed" not in span.attributes  # it *was* observed


async def test_parallel_tool_calls_in_one_iteration_pair_in_order(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """One AI message can request several tools at once. The events carry no
    call id, so the k-th result belongs to the k-th request — the only
    correlation the frozen vocabulary offers."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "first_tool", at=started), workspace_id="ws-1")
    await sink.publish(_act(run_id, "second_tool", at=started), workspace_id="ws-1")
    await sink.publish(
        _observe(run_id, "a", at=started + timedelta(seconds=1)), workspace_id="ws-1"
    )
    await sink.publish(
        _observe(run_id, "b", at=started + timedelta(seconds=2)), workspace_id="ws-1"
    )
    await sink.flush()

    emitted = [s for s in spans.finished() if s.name.startswith("execute_tool")]
    assert [s.name for s in emitted] == ["execute_tool first_tool", "execute_tool second_tool"]
    assert len({s.context.span_id for s in emitted}) == 2


async def test_a_run_that_died_mid_tool_still_exports_the_call_it_never_finished(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """ "The last thing this run did was call X and never come back" is the whole
    diagnosis. A dropped span looks instead like a tool that was never called."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "slow_tool", at=started), workspace_id="ws-1")
    await sink.close_run(run_id)

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert span.name == "execute_tool slow_tool"
    assert span.attributes["tamtree.tool.observed"] is False
    assert span.end_time == span.start_time


async def test_closing_a_run_does_not_strand_another_runs_pending_calls(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """One sink serves every run on a worker, so the pending map is per-run —
    otherwise one run ending would mark a live run's tool calls unobserved."""
    first, second, started = str(uuid.uuid4()), str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(first, "tool_a", at=started), workspace_id="ws-1")
    await sink.publish(_act(second, "tool_b", at=started), workspace_id="ws-1")
    await sink.close_run(first)

    emitted = [s for s in spans.finished() if s.name.startswith("execute_tool")]
    assert [s.name for s in emitted] == ["execute_tool tool_a"]

    await sink.publish(
        _observe(second, "done", at=started + timedelta(seconds=1)), workspace_id="ws-1"
    )
    await sink.flush()
    assert "execute_tool tool_b" in {
        s.name for s in spans.finished() if s.name.startswith("execute_tool")
    }


async def test_an_observe_with_no_act_is_dropped_rather_than_guessed_at(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """Orphan observes are normal, not an error: `write_todos` reports as a
    `think` event yet still produces a tool message. The observe carries no tool
    name, so there is nothing honest to build a span from."""
    run_id = str(uuid.uuid4())
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_observe(run_id, "updated todos", at=datetime.now(UTC)), workspace_id="ws-1")
    await sink.flush()

    assert [s for s in spans.finished() if s.name.startswith("execute_tool")] == []


async def test_the_tool_result_summary_is_content_and_needs_the_second_opt_in(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tool that reads a record returns that record. The tool's *name* is
    metadata and always exports; what it gave back is content."""
    monkeypatch.delenv("TAMTREE_OTEL_CONTENT", raising=False)
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "lookup", at=started), workspace_id="ws-1")
    await sink.publish(
        _observe(run_id, "ssn 123-45-6789", at=started + timedelta(seconds=1)),
        workspace_id="ws-1",
    )
    await sink.flush()

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert "tamtree.tool.result_summary" not in span.attributes
    assert "123-45-6789" not in repr(dict(span.attributes))
    assert span.attributes["gen_ai.tool.name"] == "lookup"  # the name still exports


async def test_the_tool_result_summary_exports_when_the_operator_asks_twice(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(_act(run_id, "lookup", at=started), workspace_id="ws-1")
    await sink.publish(
        _observe(run_id, "sunny", at=started + timedelta(seconds=1)), workspace_id="ws-1"
    )
    await sink.flush()

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert span.attributes["tamtree.tool.result_summary"] == "sunny"


async def test_a_delegated_members_result_is_attributed_to_the_member(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """Attribution reaches the wire: a crew delegation names the member that
    did the work, which is what makes a multi-agent trace readable."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    await sink.publish(
        ActEvent(
            run_id=run_id, seq=0, ts=started, iteration=1, act_type="delegate", target="researcher"
        ),
        workspace_id="ws-1",
    )
    await sink.publish(
        _observe(run_id, "found it", at=started + timedelta(seconds=1), member="researcher"),
        workspace_id="ws-1",
    )
    await sink.flush()

    span = next(s for s in spans.finished() if s.name.startswith("execute_tool"))
    assert span.attributes["gen_ai.tool.type"] == "delegate"
    assert span.attributes["tamtree.crew.member"] == "researcher"


async def test_a_members_own_tool_call_does_not_close_the_lead_s_delegation(
    app_engine: AsyncEngine, redis_client: Redis, spans: Any
) -> None:
    """A member's steps stream inside the delegation, on the lead's
    iteration. Paired by position, the member's observe would end the lead's
    `task` span and the member's own tool call would never close. `call_id`
    pairs each observe with its own act."""
    run_id, started = str(uuid.uuid4()), datetime.now(UTC)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)

    def at(seconds: int) -> datetime:
        return started + timedelta(seconds=seconds)

    events: list[ActEvent | ObserveEvent] = [
        ActEvent(
            run_id=run_id,
            seq=0,
            ts=at(0),
            iteration=1,
            act_type="delegate",
            target="researcher",
            call_id="call-task",
        ),
        ActEvent(
            run_id=run_id,
            seq=0,
            ts=at(1),
            iteration=1,
            act_type="tool",
            target="web_fetch",
            call_id="call-fetch",
            member="researcher",
            delegation_id="call-task",
        ),
        ObserveEvent(
            run_id=run_id,
            seq=0,
            ts=at(3),
            iteration=1,
            summary="<html>",
            call_id="call-fetch",
            member="researcher",
            delegation_id="call-task",
        ),
        ObserveEvent(
            run_id=run_id,
            seq=0,
            ts=at(5),
            iteration=1,
            summary="found it",
            member="researcher",
            call_id="call-task",
        ),
    ]
    for event in events:
        await sink.publish(event, workspace_id="ws-1")
    await sink.flush()

    emitted = {
        s.attributes["gen_ai.tool.name"]: s
        for s in spans.finished()
        if s.name.startswith("execute_tool")
    }
    assert set(emitted) == {"researcher", "web_fetch"}
    fetch, delegation = emitted["web_fetch"], emitted["researcher"]
    assert (fetch.end_time - fetch.start_time) == 2_000_000_000
    assert (delegation.end_time - delegation.start_time) == 5_000_000_000
    assert fetch.attributes["tamtree.crew.member"] == "researcher"


async def test_events_api_returns_the_trace_after_the_redis_stream_is_gone(
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
    api: httpx.AsyncClient,
) -> None:
    """The whole point: delete the live stream (what the 24 h TTL does
    for real) and the run's story is still there."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), app_engine)
    for summary in ("read the brief", "call the tool", "write it up"):
        await sink.publish(_think(run_id, summary), workspace_id=workspace_id)
    await sink.flush()

    await redis_client.delete(f"run:{run_id}:events")

    resp = await api.get(f"/api/runs/{run_id}/events")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["payload"]["summary"] for item in body["items"]] == [
        "read the brief",
        "call the tool",
        "write it up",
    ]
    assert body["next_after_seq"] is None


async def test_events_api_filters_by_type_and_pages_by_seq(
    admin_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    for seq, event in enumerate(["think", "act", "observe", "think", "act"], start=1):
        await _seed_event(admin_engine, workspace_id, run_id, seq=seq, event=event)

    filtered = (await api.get(f"/api/runs/{run_id}/events?types=think")).json()
    assert [item["seq"] for item in filtered["items"]] == [1, 4]

    first = (await api.get(f"/api/runs/{run_id}/events?limit=2")).json()
    assert [item["seq"] for item in first["items"]] == [1, 2]
    assert first["next_after_seq"] == 2

    rest = (await api.get(f"/api/runs/{run_id}/events?after_seq=2")).json()
    assert [item["seq"] for item in rest["items"]] == [3, 4, 5]
    assert rest["next_after_seq"] is None


async def test_events_api_hides_another_workspaces_run(
    admin_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """RLS makes a foreign run a 404, not an empty trace."""
    workspace_id = await _workspace_id(api, admin_engine)
    other_ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": other_ws, "slug": f"ws-{other_ws[:8]}"},
        )
    foreign_run = await _seed_run(admin_engine, other_ws)
    await _seed_event(admin_engine, other_ws, foreign_run, seq=1)

    assert workspace_id != other_ws
    resp = await api.get(f"/api/runs/{foreign_run}/events")
    assert resp.status_code == 404, resp.text


async def test_events_api_clamps_an_oversized_limit(
    admin_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """A caller cannot pull an unbounded page out of a chatty crew run."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    await _seed_event(admin_engine, workspace_id, run_id, seq=1)

    resp = await api.get(f"/api/runs/{run_id}/events?limit=100000")
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["items"]) == 1


# -- retention -----------------------------------------------------------------


async def test_retention_deletes_only_what_fell_out_of_the_window(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """The sweep honours each workspace's `trace_retention_days` and leaves
    everything inside the window alone."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    await _seed_event(admin_engine, workspace_id, run_id, seq=1, days_ago=0)
    await _seed_event(admin_engine, workspace_id, run_id, seq=2, days_ago=40)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                " to_jsonb(CAST(:value AS int)), true) WHERE id = :id"
            ),
            {"path": [RETENTION_SETTING], "value": 7, "id": workspace_id},
        )

    store = PgTraceStore(engine_role_engine)
    deleted = await store.purge_expired_events(
        now=datetime.now(UTC), max_deletes_per_workspace=1000
    )

    async with admin_engine.begin() as conn:
        remaining = [
            row.seq
            for row in (
                await conn.execute(
                    text("SELECT seq FROM run_events WHERE run_id = :run"), {"run": run_id}
                )
            ).all()
        ]
    assert deleted >= 1
    assert remaining == [1]


async def test_retention_defaults_to_thirty_days_when_unset(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """A workspace that never touched the setting still gets a bounded trace."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    await _seed_event(
        admin_engine, workspace_id, run_id, seq=1, days_ago=DEFAULT_RETENTION_DAYS + 5
    )

    store = PgTraceStore(engine_role_engine)
    await store.purge_expired_events(now=datetime.now(UTC), max_deletes_per_workspace=1000)

    async with admin_engine.begin() as conn:
        remaining = (
            await conn.execute(
                text("SELECT count(*) FROM run_events WHERE run_id = :run"), {"run": run_id}
            )
        ).scalar_one()
    assert remaining == 0


# -- Captured prompts ----------------------------------------------------


async def _seed_llm_call(
    admin_engine: AsyncEngine,
    workspace_id: str,
    run_id: str,
    *,
    seq: int,
    payload_ref: str | None,
    days_ago: int = 0,
) -> None:
    when = datetime.now(UTC) - timedelta(days=days_ago)
    if days_ago:
        await _ensure_partition(admin_engine, when)
    event = {
        "event": "llm_call",
        "run_id": run_id,
        "seq": seq,
        "step_id": "crew",
        "iteration": 1,
        "model": "gpt-test",
        "provider": "fake",
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": 0.02,
        "duration_ms": 42,
        "payload_ref": payload_ref,
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, iteration,"
                " step_id, payload, created_at)"
                " VALUES (:ws, :run, :seq, 'llm_call', 1, 'crew',"
                " CAST(:payload AS jsonb), :created_at)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "seq": seq,
                "payload": json.dumps(event),
                "created_at": when,
            },
        )


async def test_capture_setting_is_off_until_a_workspace_opts_in(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """Prompts are never stored unless the workspace asked for it."""
    workspace_id = await _workspace_id(api, admin_engine)
    store = PgTraceStore(engine_role_engine)

    assert await store.capture_prompts_enabled(workspace_id) is False

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                " to_jsonb(true), true) WHERE id = :id"
            ),
            {"path": [CAPTURE_SETTING], "id": workspace_id},
        )

    # Read per call, not cached at boot — a toggle needs no worker restart.
    assert await store.capture_prompts_enabled(workspace_id) is True


async def test_payload_route_returns_the_captured_prompt_and_response(
    admin_engine: AsyncEngine, api: httpx.AsyncClient, ws_app: FastAPI
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    ref = f"ws/{workspace_id}/runs/{run_id}/llm/0-0.json"
    store = ws_app.state.v1.object_store
    await store.put_bytes(
        ref,
        json.dumps(
            {
                "messages": [{"role": "user", "content": "what is the weather"}],
                "completion": {"role": "assistant", "content": "sunny"},
                "model": "gpt-test",
                "provider": "fake",
            }
        ).encode(),
    )
    await _seed_llm_call(admin_engine, workspace_id, run_id, seq=1, payload_ref=ref)

    resp = await api.get(f"/api/runs/{run_id}/events/1/payload")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["messages"][0]["content"] == "what is the weather"
    assert body["completion"]["content"] == "sunny"
    assert body["model"] == "gpt-test"
    assert body["truncated"] is False


async def test_payload_route_refuses_a_ref_from_another_run(
    admin_engine: AsyncEngine, api: httpx.AsyncClient, ws_app: FastAPI
) -> None:
    """The route resolves the object key from the stored row, never from the
    caller — so there is no ref to forge. Asking run B for run A's event is a
    404 even though the object exists and is in the same workspace."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_a = await _seed_run(admin_engine, workspace_id)
    run_b = await _seed_run(admin_engine, workspace_id)
    ref = f"ws/{workspace_id}/runs/{run_a}/llm/0-0.json"
    await ws_app.state.v1.object_store.put_bytes(ref, b'{"messages": [], "completion": {}}')
    await _seed_llm_call(admin_engine, workspace_id, run_a, seq=1, payload_ref=ref)

    assert (await api.get(f"/api/runs/{run_a}/events/1/payload")).status_code == 200
    assert (await api.get(f"/api/runs/{run_b}/events/1/payload")).status_code == 404


async def test_payload_route_is_404_when_the_call_captured_nothing(
    admin_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """Capture on but the body write failed: the call is still in the trace
    (model, tokens, cost), it just has no transcript to show."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    await _seed_llm_call(admin_engine, workspace_id, run_id, seq=1, payload_ref=None)

    resp = await api.get(f"/api/runs/{run_id}/events/1/payload")
    assert resp.status_code == 404, resp.text


async def test_retention_reclaims_the_captured_bodies_it_deletes(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    api: httpx.AsyncClient,
) -> None:
    """An expired `llm_call` row must not leave its transcript behind — the
    retention promise in the user guide covers the prompts, not just the rows."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    store = InMemoryObjectStore()
    expired = f"ws/{workspace_id}/runs/{run_id}/llm/0-0.json"
    kept = f"ws/{workspace_id}/runs/{run_id}/llm/0-1.json"
    await store.put_bytes(expired, b'{"messages": []}')
    await store.put_bytes(kept, b'{"messages": []}')
    await _seed_llm_call(
        admin_engine, workspace_id, run_id, seq=1, payload_ref=expired, days_ago=40
    )
    await _seed_llm_call(admin_engine, workspace_id, run_id, seq=2, payload_ref=kept)

    await PgTraceStore(engine_role_engine, store).purge_expired_events(
        now=datetime.now(UTC), max_deletes_per_workspace=1000
    )

    assert await store.get_bytes(expired) is None
    assert await store.get_bytes(kept) is not None


# -- A tool result kept whole --------------------


async def _seed_observe(
    admin_engine: AsyncEngine,
    workspace_id: str,
    run_id: str,
    *,
    seq: int,
    result_ref: str | None,
    days_ago: int = 0,
) -> None:
    when = datetime.now(UTC) - timedelta(days=days_ago)
    if days_ago:
        await _ensure_partition(admin_engine, when)
    event = {
        "event": "observe",
        "run_id": run_id,
        "seq": seq,
        "iteration": 1,
        "summary": "x" * 499 + "…",
        "call_id": "call-1",
        "result_ref": result_ref,
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, iteration,"
                " payload, created_at)"
                " VALUES (:ws, :run, :seq, 'observe', 1, CAST(:payload AS jsonb), :created_at)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "seq": seq,
                "payload": json.dumps(event),
                "created_at": when,
            },
        )


async def test_payload_route_serves_a_whole_tool_result_as_one_tool_message(
    admin_engine: AsyncEngine, api: httpx.AsyncClient, ws_app: FastAPI
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    ref = f"ws/{workspace_id}/runs/{run_id}/tools/0-call-1.json"
    whole = "x" * 2000
    await ws_app.state.v1.object_store.put_bytes(
        ref, json.dumps({"content": whole, "truncated": False}).encode()
    )
    await _seed_observe(admin_engine, workspace_id, run_id, seq=1, result_ref=ref)

    resp = await api.get(f"/api/runs/{run_id}/events/1/payload")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["messages"] == [{"role": "tool", "tool_call_id": "call-1", "content": whole}]
    assert body["completion"] == {}
    assert body["truncated"] is False


async def test_payload_route_is_404_for_a_result_that_was_not_kept(
    admin_engine: AsyncEngine, api: httpx.AsyncClient
) -> None:
    """Capture off, or the write failed: the summary is all there is."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    await _seed_observe(admin_engine, workspace_id, run_id, seq=1, result_ref=None)

    resp = await api.get(f"/api/runs/{run_id}/events/1/payload")
    assert resp.status_code == 404, resp.text


async def test_retention_reclaims_the_whole_tool_results_it_deletes(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    api: httpx.AsyncClient,
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    store = InMemoryObjectStore()
    expired = f"ws/{workspace_id}/runs/{run_id}/tools/0-a.json"
    kept = f"ws/{workspace_id}/runs/{run_id}/tools/0-b.json"
    expired_call = f"ws/{workspace_id}/runs/{run_id}/llm/0-0.json"
    for key in (expired, kept, expired_call):
        await store.put_bytes(key, b'{"content": ""}')
    await _seed_observe(admin_engine, workspace_id, run_id, seq=1, result_ref=expired, days_ago=40)
    await _seed_llm_call(
        admin_engine, workspace_id, run_id, seq=2, payload_ref=expired_call, days_ago=40
    )
    await _seed_observe(admin_engine, workspace_id, run_id, seq=3, result_ref=kept)

    await PgTraceStore(engine_role_engine, store).purge_expired_events(
        now=datetime.now(UTC), max_deletes_per_workspace=1000
    )

    assert await store.get_bytes(expired) is None
    assert await store.get_bytes(expired_call) is None
    assert await store.get_bytes(kept) is not None


def _complete(run_id: str) -> RunCompleteEvent:
    return RunCompleteEvent(
        run_id=run_id,
        seq=0,
        ts=datetime.now(UTC),
        status="succeeded",
        output_ref=None,
        duration_ms=12,
        total_cost_usd=0.0,
    )


async def _crew_step_count(admin_engine: AsyncEngine, run_id: str) -> int | None:
    async with admin_engine.begin() as conn:
        value = (
            await conn.execute(
                text("SELECT crew_step_count FROM runs WHERE id = :run"), {"run": run_id}
            )
        ).scalar_one()
    return None if value is None else int(value)


async def test_a_finished_crew_run_stores_its_step_trees_count(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    api: httpx.AsyncClient,
) -> None:
    """(decision 3): a crew's steps are its step
    tree's work rows, each model call and each act (a delegation or a tool),
    not its thoughts or what came back. Stored as the run ends, because the
    trace they are counted from is pruned by retention. As the worker's sink,
    whose `tamtree_engine` login is the one that writes a run's row."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id, flow_type="crew")
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), engine_role_engine)
    now = datetime.now(UTC)

    await sink.publish(_llm_call_event(run_id, "llm/0-0"), workspace_id=workspace_id)
    await sink.publish(_think(run_id, "asking the researcher"), workspace_id=workspace_id)
    await sink.publish(
        ActEvent(
            run_id=run_id, seq=0, ts=now, iteration=1, act_type="delegate", target="Researcher"
        ),
        workspace_id=workspace_id,
    )
    await sink.publish(_act(run_id, "web_fetch", at=now), workspace_id=workspace_id)
    await sink.publish(_observe(run_id, "html", at=now), workspace_id=workspace_id)
    await sink.publish(_llm_call_event(run_id, "llm/0-1"), workspace_id=workspace_id)
    assert await _crew_step_count(admin_engine, run_id) is None  # not until it ends
    await sink.publish(_complete(run_id), workspace_id=workspace_id)

    assert await _crew_step_count(admin_engine, run_id) == 4


async def test_a_workflow_run_keeps_no_crew_step_count(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    api: httpx.AsyncClient,
) -> None:
    """A workflow's steps are its `run_steps` rows; its agent steps' model
    calls are not steps of the run."""
    workspace_id = await _workspace_id(api, admin_engine)
    run_id = await _seed_run(admin_engine, workspace_id)
    sink = PersistentRunEventSink(RedisRunEventStream(redis_client), engine_role_engine)

    await sink.publish(_llm_call_event(run_id, "llm/0-0"), workspace_id=workspace_id)
    await sink.publish(_complete(run_id), workspace_id=workspace_id)

    assert await _crew_step_count(admin_engine, run_id) is None
