"""Guardrail decision-log reads: `GET /api/guardrail-events` (the feed) and
`GET /api/guardrails/stats` (windowed aggregates).

The table is append-only and month-partitioned, so every assertion here also
pins the two constraints those reads are built around: a `created_at >=`
window bound on every query, and a keyset cursor over `(created_at, id)`
rather than an OFFSET.

What the stats endpoint may claim is bounded by what the runtime records:
`GuardrailRunner.check` drops a clean pass without writing a row, so there is
no "checks run" denominator and `by_action["allow"]` counts only *noted*
allows (a verdict that carried a detail, or a fail-open detector error).
"""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    """Shared with the app so a test can seed the payloads a run would have
    left behind (builds its case out of them)."""
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="events-test-secret-0123456789ab"),
    )


async def _register(ws_app: FastAPI) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Events Tester",
            "email": f"events-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app)
    yield client
    await client.aclose()


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    """The caller's workspace — the id every seeded event is filed under."""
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


async def _ensure_partition(admin_engine: AsyncEngine, when: datetime) -> None:
    """0022 pre-creates only the current and next month; the tamtree-system
    partition workflow rolls the rest at runtime. A test that seeds
    outside that span creates its own partition, as the admin role."""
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
                f"CREATE TABLE IF NOT EXISTS guardrail_events_{start:%Y%m}"
                " PARTITION OF guardrail_events"
                f" FOR VALUES FROM ('{start.isoformat()}') TO ('{end.isoformat()}')"
            )
        )


async def _seed_event(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    detector: str,
    action: str,
    minutes_ago: int = 5,
    days_ago: int = 0,
    direction: str = "out",
    tier: str = "inline",
    detail: str | None = None,
    confidence: float = 1.0,
    detector_error: bool = False,
    at: datetime | None = None,
    flow_id: str | None = None,
    flow_version: int | None = None,
) -> str:
    when = at or datetime.now(UTC) - timedelta(days=days_ago, minutes=minutes_ago)
    if days_ago:
        await _ensure_partition(admin_engine, when)
    event_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO guardrail_events (id, workspace_id, detector, direction,"
                " tier, action, detail, confidence, detector_error, created_at,"
                " flow_id, flow_version)"
                " VALUES (:id, :workspace_id, :detector, :direction, :tier, :action,"
                " :detail, :confidence, :detector_error, :created_at,"
                " CAST(:flow_id AS uuid), :flow_version)"
            ),
            {
                "id": event_id,
                "workspace_id": workspace_id,
                "detector": detector,
                "direction": direction,
                "tier": tier,
                "action": action,
                "detail": detail,
                "confidence": confidence,
                "detector_error": detector_error,
                "created_at": when,
                "flow_id": flow_id,
                "flow_version": flow_version,
            },
        )
    return event_id


async def _seed_mixed(admin_engine: AsyncEngine, workspace_id: str) -> dict[str, str]:
    """One of each shape the feed has to tell apart."""
    return {
        "redact": await _seed_event(
            admin_engine,
            workspace_id,
            detector="pii",
            action="redact",
            minutes_ago=5,
            detail="redacted 1 email address",
        ),
        "block": await _seed_event(
            admin_engine,
            workspace_id,
            detector="injection_heuristics",
            action="block",
            minutes_ago=10,
            direction="in",
        ),
        # Fail-open detector error: the action stays "allow", but something
        # went wrong — the feed must surface it.
        "error": await _seed_event(
            admin_engine,
            workspace_id,
            detector="moderation",
            action="allow",
            minutes_ago=15,
            tier="async",
            detail="detector error (TimeoutError): timed out",
            confidence=0.0,
            detector_error=True,
        ),
        # A noted allow: recorded because it carried a detail, but nothing
        # was done about it — noise for the default feed.
        "noted": await _seed_event(
            admin_engine,
            workspace_id,
            detector="groundedness",
            action="allow",
            minutes_ago=20,
            tier="async",
            detail="weak support for one claim",
            confidence=0.4,
        ),
    }


async def test_feed_is_newest_first_and_hides_quiet_allows(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    seeded = await _seed_mixed(admin_engine, ws)

    resp = await api.get("/api/guardrail-events")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ids = [item["id"] for item in body["items"]]

    # Newest first, and the noted allow (no action, no error) is filtered out.
    assert ids == [seeded["redact"], seeded["block"], seeded["error"]]
    assert body["next_cursor"] is None
    first = body["items"][0]
    assert first["detector"] == "pii"
    assert first["action"] == "redact"
    assert first["detail"] == "redacted 1 email address"
    assert first["detector_error"] is False
    assert first["run_id"] is None


async def test_feed_significant_false_includes_noted_allows(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    seeded = await _seed_mixed(admin_engine, ws)

    resp = await api.get("/api/guardrail-events", params={"significant": "false"})
    assert resp.status_code == 200, resp.text
    assert [item["id"] for item in resp.json()["items"]] == [
        seeded["redact"],
        seeded["block"],
        seeded["error"],
        seeded["noted"],
    ]


async def test_feed_filters_by_detector_and_action(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    seeded = await _seed_mixed(admin_engine, ws)

    by_detector = await api.get("/api/guardrail-events", params={"detector": "pii"})
    assert [item["id"] for item in by_detector.json()["items"]] == [seeded["redact"]]

    by_action = await api.get("/api/guardrail-events", params={"action": "block"})
    assert [item["id"] for item in by_action.json()["items"]] == [seeded["block"]]

    # Filters compose, and an action nobody took returns an empty page.
    none = await api.get("/api/guardrail-events", params={"detector": "pii", "action": "block"})
    assert none.json()["items"] == []


async def test_feed_window_excludes_events_older_than_days(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    recent = await _seed_event(admin_engine, ws, detector="pii", action="redact")
    old = await _seed_event(admin_engine, ws, detector="pii", action="redact", days_ago=45)

    default_window = await api.get("/api/guardrail-events")
    assert [item["id"] for item in default_window.json()["items"]] == [recent]

    wide = await api.get("/api/guardrail-events", params={"days": 90})
    assert [item["id"] for item in wide.json()["items"]] == [recent, old]

    assert (await api.get("/api/guardrail-events", params={"days": 0})).status_code == 422
    assert (await api.get("/api/guardrail-events", params={"days": 91})).status_code == 422


async def test_feed_cursor_pages_without_overlap_or_gap(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    # Two events share a timestamp to the microsecond — one step's decisions
    # land together. The cursor has to break that tie by id, or a page
    # boundary silently drops or repeats one of them.
    now = datetime.now(UTC)
    tied = now - timedelta(minutes=2)
    stamps = [now - timedelta(minutes=1), tied, tied, now - timedelta(minutes=3)]
    seeded = [
        (
            stamp,
            await _seed_event(admin_engine, ws, detector="pii", action="redact", at=stamp),
        )
        for stamp in stamps
    ]
    # The endpoint's declared order: created_at DESC, then id DESC.
    expected = [event_id for _, event_id in sorted(seeded, key=lambda row: row, reverse=True)]

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(3):
        params = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (await api.get("/api/guardrail-events", params=params)).json()
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == expected
    assert len(seen) == len(set(seen))
    assert cursor is None


async def test_feed_rejects_a_malformed_cursor(api: httpx.AsyncClient) -> None:
    resp = await api.get("/api/guardrail-events", params={"cursor": "not-a-cursor"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


async def test_feed_and_stats_are_workspace_isolated(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    mine = await _register(ws_app)
    theirs = await _register(ws_app)
    try:
        my_ws = await _workspace_id(mine, admin_engine)
        their_ws = await _workspace_id(theirs, admin_engine)
        assert my_ws != their_ws

        my_event = await _seed_event(admin_engine, my_ws, detector="pii", action="redact")
        await _seed_event(admin_engine, their_ws, detector="schema", action="block")

        my_feed = (await mine.get("/api/guardrail-events")).json()
        assert [item["id"] for item in my_feed["items"]] == [my_event]

        their_feed = (await theirs.get("/api/guardrail-events")).json()
        assert [item["detector"] for item in their_feed["items"]] == ["schema"]

        assert (await mine.get("/api/guardrails/stats")).json()["by_detector"] == {"pii": 1}
        assert (await theirs.get("/api/guardrails/stats")).json()["by_detector"] == {"schema": 1}
    finally:
        await mine.aclose()
        await theirs.aclose()


async def test_stats_count_exactly_what_was_recorded(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _seed_mixed(admin_engine, ws)
    await _seed_event(admin_engine, ws, detector="pii", action="redact", minutes_ago=30)

    stats = (await api.get("/api/guardrails/stats")).json()

    assert stats["days"] == 14
    # Two redactions and one block acted; the two allows did not.
    assert stats["actions_taken"] == 3
    assert stats["by_action"] == {"redact": 2, "block": 1, "allow": 2}
    assert stats["by_detector"] == {"pii": 2, "injection_heuristics": 1}
    # The fail-open error, counted even though its action was "allow".
    assert stats["detector_errors"] == 1
    assert stats["by_detector_errors"] == {"moderation": 1}
    # No denominator is offered, because none is recorded.
    assert "checks_run" not in stats


async def test_stats_are_zero_not_absent_before_any_activity(
    api: httpx.AsyncClient,
) -> None:
    resp = await api.get("/api/guardrails/stats")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "days": 14,
        "actions_taken": 0,
        "by_action": {},
        "by_detector": {},
        "detector_errors": 0,
        "by_detector_errors": {},
        "by_bucket": [],
    }


async def test_stats_window_excludes_events_older_than_days(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _seed_event(admin_engine, ws, detector="pii", action="redact")
    await _seed_event(admin_engine, ws, detector="moderation", action="block", days_ago=45)

    default_window = (await api.get("/api/guardrails/stats")).json()
    assert default_window["actions_taken"] == 1
    assert default_window["by_detector"] == {"pii": 1}

    wide = (await api.get("/api/guardrails/stats", params={"days": 90})).json()
    assert wide["days"] == 90
    assert wide["actions_taken"] == 2
    assert wide["by_detector"] == {"pii": 1, "moderation": 1}


# -- Bucketed series (timeline) ---------------------------------


async def test_stats_bucket_omitted_leaves_the_response_unchanged(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _seed_event(admin_engine, ws, detector="pii", action="redact")

    stats = (await api.get("/api/guardrails/stats")).json()
    assert stats["by_bucket"] == []


async def test_stats_bucket_gap_fills_a_quiet_window_to_zero(
    api: httpx.AsyncClient,
) -> None:
    """A quiet workspace still plots a real zero line, not a blank box."""
    stats = (await api.get("/api/guardrails/stats", params={"days": 1, "bucket": "hour"})).json()
    assert len(stats["by_bucket"]) >= 24
    assert all(
        point["stepped_in"] == 0
        and point["redacted"] == 0
        and point["blocked"] == 0
        and point["to_human"] == 0
        and point["errored"] == 0
        for point in stats["by_bucket"]
    )
    starts = [point["start"] for point in stats["by_bucket"]]
    assert starts == sorted(starts)


async def test_stats_bucket_totals_agree_with_the_hero_tiles(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The tiles and the line share one predicate (`action <> 'allow'`)
    so they can never disagree — summing the series must equal the tile."""
    ws = await _workspace_id(api, admin_engine)
    await _seed_event(admin_engine, ws, detector="pii", action="redact", minutes_ago=5)
    await _seed_event(admin_engine, ws, detector="injection", action="block", minutes_ago=10)
    await _seed_event(
        admin_engine, ws, detector="moderation", action="escalate_to_human", minutes_ago=15
    )
    await _seed_event(
        admin_engine,
        ws,
        detector="groundedness",
        action="allow",
        minutes_ago=20,
        detector_error=True,
    )

    stats = (await api.get("/api/guardrails/stats", params={"days": 1, "bucket": "hour"})).json()
    assert sum(p["stepped_in"] for p in stats["by_bucket"]) == stats["actions_taken"] == 3
    assert sum(p["redacted"] for p in stats["by_bucket"]) == 1
    assert sum(p["blocked"] for p in stats["by_bucket"]) == 1  # redact isn't block/retract
    assert sum(p["to_human"] for p in stats["by_bucket"]) == 1
    assert sum(p["errored"] for p in stats["by_bucket"]) == stats["detector_errors"] == 1


async def test_stats_bucket_day_covers_a_wider_window(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _seed_event(admin_engine, ws, detector="pii", action="redact", days_ago=6)

    stats = (await api.get("/api/guardrails/stats", params={"days": 7, "bucket": "day"})).json()
    assert len(stats["by_bucket"]) >= 7
    assert sum(p["stepped_in"] for p in stats["by_bucket"]) == 1


async def test_stats_bucket_hour_is_capped_at_two_days(api: httpx.AsyncClient) -> None:
    ok = await api.get("/api/guardrails/stats", params={"days": 2, "bucket": "hour"})
    assert ok.status_code == 200, ok.text

    too_wide = await api.get("/api/guardrails/stats", params={"days": 3, "bucket": "hour"})
    assert too_wide.status_code == 422
    assert too_wide.json()["error"]["code"] == "validation_error"


async def test_stats_bucket_rejects_an_unknown_value(api: httpx.AsyncClient) -> None:
    resp = await api.get("/api/guardrails/stats", params={"bucket": "week"})
    assert resp.status_code == 422


# -- From/to on the feed (clickable timeline spots) ------------


async def test_feed_from_and_to_narrow_to_a_bucket(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    now = datetime.now(UTC)
    inside = await _seed_event(admin_engine, ws, detector="pii", action="redact", at=now)
    before = await _seed_event(
        admin_engine, ws, detector="pii", action="redact", at=now - timedelta(hours=3)
    )
    after = await _seed_event(
        admin_engine, ws, detector="pii", action="redact", at=now + timedelta(hours=3)
    )

    resp = await api.get(
        "/api/guardrail-events",
        params={
            "from": (now - timedelta(minutes=30)).isoformat(),
            "to": (now + timedelta(minutes=30)).isoformat(),
        },
    )
    assert resp.status_code == 200, resp.text
    ids = [item["id"] for item in resp.json()["items"]]
    assert ids == [inside]
    assert before not in ids
    assert after not in ids


async def test_feed_from_and_to_compose_with_other_filters(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    now = datetime.now(UTC)
    await _seed_event(admin_engine, ws, detector="pii", action="redact", at=now)
    await _seed_event(admin_engine, ws, detector="injection", action="block", at=now)

    resp = await api.get(
        "/api/guardrail-events",
        params={
            "from": (now - timedelta(minutes=5)).isoformat(),
            "to": (now + timedelta(minutes=5)).isoformat(),
            "detector": "pii",
        },
    )
    assert [item["detector"] for item in resp.json()["items"]] == ["pii"]


async def test_feed_filters_by_flow_and_by_version(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The question the trust layer is actually asked — "did the new
    version of this flow start tripping this check?" — needs both halves of the
    attribution, so each is a filter and they compose."""
    ws = await _workspace_id(api, admin_engine)
    flow = str(uuid.uuid4())
    other_flow = str(uuid.uuid4())
    v1 = await _seed_event(
        admin_engine, ws, detector="pii", action="redact", flow_id=flow, flow_version=1
    )
    v2 = await _seed_event(
        admin_engine, ws, detector="pii", action="redact", flow_id=flow, flow_version=2
    )
    elsewhere = await _seed_event(
        admin_engine, ws, detector="pii", action="redact", flow_id=other_flow, flow_version=1
    )
    unattributed = await _seed_event(admin_engine, ws, detector="pii", action="block")

    by_flow = await api.get("/api/guardrail-events", params={"flow_id": flow})
    assert set(item["id"] for item in by_flow.json()["items"]) == {v1, v2}

    by_version = await api.get("/api/guardrail-events", params={"flow_id": flow, "flow_version": 2})
    assert [item["id"] for item in by_version.json()["items"]] == [v2]

    # Unfiltered, the feed still carries everything — including the rows that
    # have no flow to speak of.
    everything = await api.get("/api/guardrail-events")
    assert {elsewhere, unattributed} <= {item["id"] for item in everything.json()["items"]}


async def test_feed_reports_attribution_and_leaves_unattributed_rows_null(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Null means "unattributed" — the rows written before attribution, and any
    verdict that fired outside a flow. A reader must not see a flow there."""
    ws = await _workspace_id(api, admin_engine)
    flow = str(uuid.uuid4())
    await _seed_event(
        admin_engine, ws, detector="pii", action="redact", flow_id=flow, flow_version=0
    )
    await _seed_event(admin_engine, ws, detector="injection", action="block", minutes_ago=10)

    items = {
        item["detector"]: item for item in (await api.get("/api/guardrail-events")).json()["items"]
    }
    assert items["pii"]["flow_id"] == flow
    # Version 0 is a real version, and must survive the round trip as 0.
    assert items["pii"]["flow_version"] == 0
    assert items["injection"]["flow_id"] is None
    assert items["injection"]["flow_version"] is None


# -- Drift thresholds and the alert feed -------------------------------


async def test_drift_config_round_trips_through_the_workspace_settings(
    api: httpx.AsyncClient,
) -> None:
    """The thresholds are settings, not code — an owner tunes them without a
    deploy, and the tick reads whatever is current when it lists targets."""
    defaults = (await api.get("/api/guardrails/drift-config")).json()
    assert defaults == {"window_days": 7, "factor": 2.0, "min_events": 10}

    saved = await api.put(
        "/api/guardrails/drift-config",
        json={"window_days": 14, "factor": 3.0, "min_events": 25},
        headers=CSRF,
    )
    assert saved.status_code == 200, saved.text

    assert (await api.get("/api/guardrails/drift-config")).json() == {
        "window_days": 14,
        "factor": 3.0,
        "min_events": 25,
    }


async def test_drift_config_rejects_a_factor_that_cannot_mean_anything(
    api: httpx.AsyncClient,
) -> None:
    """A factor of 1.0 alerts on any rate at all — that is not a threshold, it
    is an off switch wearing a threshold's name."""
    response = await api.put(
        "/api/guardrails/drift-config",
        json={"window_days": 7, "factor": 1.0, "min_events": 10},
        headers=CSRF,
    )
    assert response.status_code == 422, response.text


async def test_the_alert_feed_shows_only_what_is_alerting_now(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Active alerts only: a resolved row is history, and this surface answers
    "what should I look at now?"."""
    ws = await _workspace_id(api, admin_engine)
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'Drifter')"),
            {"id": flow_id, "ws": ws},
        )
        for detector, active in (("pii", True), ("groundedness", False)):
            await conn.execute(
                text(
                    "INSERT INTO guardrail_drift_alerts (workspace_id, detector, flow_id,"
                    " flow_version, active, rate, baseline_rate, events, runs)"
                    " VALUES (:ws, :detector, :flow, 1, :active, 0.4, 0.1, 40, 100)"
                ),
                {"ws": ws, "detector": detector, "flow": flow_id, "active": active},
            )

    items = (await api.get("/api/guardrails/drift-alerts")).json()["items"]

    assert [item["detector"] for item in items] == ["pii"]
    # The flow's name is joined in: an alert that names a uuid asks its reader
    # to go and look the uuid up.
    assert items[0]["flow_name"] == "Drifter"
    assert (items[0]["rate"], items[0]["baseline_rate"]) == (0.4, 0.1)


# -- A catch becomes an eval case -------------------------------------


async def _seed_run_with_payloads(
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    workspace_id: str,
    *,
    answer: str = "here is the leaked secret",
) -> str:
    """A finished run with the two payloads a case is built from: the trigger
    input it started with, and the answer the check caught."""
    run_id, flow_id = str(uuid.uuid4()), str(uuid.uuid4())
    input_ref = f"ws/{workspace_id}/runs/{run_id}/trigger.json"
    output_ref = f"ws/{workspace_id}/runs/{run_id}/output.json"
    await object_store.put_json(input_ref, {"main": [{"json": {"question": "what is the key?"}}]})
    await object_store.put_json(output_ref, {"main": [{"json": {"text": answer}}]})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'Caught')"),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, input_ref, output_ref)"
                " VALUES (:id, :ws, :flow, 1, 'succeeded', 'api', :input_ref, :output_ref)"
            ),
            {
                "id": run_id,
                "ws": workspace_id,
                "flow": flow_id,
                "input_ref": input_ref,
                "output_ref": output_ref,
            },
        )
    return run_id


async def _seed_event_for_run(
    admin_engine: AsyncEngine, workspace_id: str, run_id: str, *, detector: str = "pii"
) -> str:
    event_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO guardrail_events (id, workspace_id, run_id, step_id, detector,"
                " direction, tier, action, detail)"
                " VALUES (:id, :ws, :run, 'agent', :detector, 'out', 'inline', 'redact',"
                " 'matched ssn 123-45-6789')"
            ),
            {"id": event_id, "ws": workspace_id, "run": run_id, "detector": detector},
        )
    return event_id


async def test_a_feed_row_can_become_an_eval_case(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """The manual half: a person picks a catch, and it becomes a
    case in a suite that is created on first use."""
    ws = await _workspace_id(api, admin_engine)
    run_id = await _seed_run_with_payloads(admin_engine, object_store, ws)
    event_id = await _seed_event_for_run(admin_engine, ws, run_id)

    response = await api.post(f"/api/guardrail-events/{event_id}/eval-case", headers=CSRF)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["suite_name"] == "Guardrail catches"
    async with admin_engine.begin() as conn:
        case = (
            await conn.execute(
                text(
                    "SELECT source, source_run_id, suite_id, input, assertions FROM eval_cases"
                    " WHERE id = :id"
                ),
                {"id": body["case_id"]},
            )
        ).first()
    assert case is not None
    assert case.source == "guardrail"
    assert str(case.source_run_id) == run_id
    assert str(case.suite_id) == body["suite_id"]
    # The case input is the run's trigger payload, so the case replays the
    # request that produced the catch.
    assert "what is the key?" in json.dumps(case.input)


async def test_the_seeded_rubric_never_carries_the_matched_text(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """The reasoning, one step further: a rubric is sent to a judge model
    on every eval run, so a `detail` in one would leave the box the first time
    the suite ran — carrying the very string the detector fired on."""
    ws = await _workspace_id(api, admin_engine)
    run_id = await _seed_run_with_payloads(admin_engine, object_store, ws)
    event_id = await _seed_event_for_run(admin_engine, ws, run_id)

    body = (await api.post(f"/api/guardrail-events/{event_id}/eval-case", headers=CSRF)).json()

    async with admin_engine.begin() as conn:
        assertions = (
            await conn.execute(
                text("SELECT assertions FROM eval_cases WHERE id = :id"), {"id": body["case_id"]}
            )
        ).scalar_one()
    rendered = json.dumps(assertions)
    assert "123-45-6789" not in rendered
    assert "pii" in rendered  # ...but the check's name is what the case tests


async def test_seeding_the_same_run_twice_is_a_conflict_not_a_duplicate(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Deduped per run: a detector that fires on every step of a run must not
    produce a case per step. The second attempt says so rather than silently
    doing nothing."""
    ws = await _workspace_id(api, admin_engine)
    run_id = await _seed_run_with_payloads(admin_engine, object_store, ws)
    first = await _seed_event_for_run(admin_engine, ws, run_id)
    second = await _seed_event_for_run(admin_engine, ws, run_id, detector="injection")

    assert (
        await api.post(f"/api/guardrail-events/{first}/eval-case", headers=CSRF)
    ).status_code == 201
    again = await api.post(f"/api/guardrail-events/{second}/eval-case", headers=CSRF)

    assert again.status_code == 409, again.text
    assert again.json()["error"]["code"] == "already_seeded"


async def test_seeding_a_verdict_that_fired_outside_a_run_explains_itself(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`run_id` is optional on the record (a real case). There is no
    input to replay, so the button must say why rather than fail obscurely."""
    ws = await _workspace_id(api, admin_engine)
    event_id = await _seed_event(admin_engine, ws, detector="pii", action="redact")

    response = await api.post(f"/api/guardrail-events/{event_id}/eval-case", headers=CSRF)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "no_run"


async def test_seeding_a_run_whose_payloads_are_gone_explains_itself(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Retention eventually reclaims a run's payloads; the catch stays
    in the log long after. The action reports that honestly."""
    ws = await _workspace_id(api, admin_engine)
    run_id = await _seed_run_with_payloads(admin_engine, object_store, ws)
    event_id = await _seed_event_for_run(admin_engine, ws, run_id)
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE runs SET input_ref = NULL WHERE id = :id"), {"id": run_id})

    response = await api.post(f"/api/guardrail-events/{event_id}/eval-case", headers=CSRF)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "run_has_no_payloads"


async def test_auto_seed_is_off_by_default_and_round_trips_on_the_rule(
    api: httpx.AsyncClient,
) -> None:
    """The automatic half is opt-in per detector: every catch becoming a case
    would fill the suite with the same catch a hundred times over."""
    listed = (await api.get("/api/guardrails")).json()["items"]
    assert all(item["auto_seed"] is False for item in listed)

    saved = await api.put(
        "/api/guardrails/pii",
        json={"enabled": True, "auto_seed": True},
        headers=CSRF,
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["auto_seed"] is True

    read_back = {
        item["detector"]: item for item in (await api.get("/api/guardrails")).json()["items"]
    }
    assert read_back["pii"]["auto_seed"] is True
