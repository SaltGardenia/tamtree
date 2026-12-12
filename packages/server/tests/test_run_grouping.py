"""Chat run grouping A1-A2 (planning `2026-11-04-chat-run-grouping`): a chat
run is one turn of its conversation, and the executions list can show the
conversation as one row.

Runs and conversations are written directly: what is under test is how the
list reads them, not how routing came to create them. Ids are uuid7 minted in
insertion order, as routing's are, and `created_at` / `last_active_at` are set
explicitly so the merged order is the test's to choose.
"""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.app import create_app
from tamtree_server.auth import AuthDeps
from tamtree_server.v1 import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "greet"}],
    "nodes_in_order": ["start", "greet"],
}

#: Every seeded timestamp is an offset from here, in minutes.
BASE = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
async def api(
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> AsyncIterator[httpx.AsyncClient]:
    app: FastAPI = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="grouping-test-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Grouping Tester",
                "email": f"grouping-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


class Seed:
    """Direct writes into the caller's workspace, through the admin role."""

    def __init__(self, conn: AsyncConnection, workspace_id: str) -> None:
        self.conn = conn
        self.ws = workspace_id

    async def conversation(self, flow_id: str, *, created: float = 0) -> str:
        conversation_id = str(uuid7())
        at = BASE + timedelta(minutes=created)
        await self.conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, created_at, last_active_at)"
                " VALUES (:id, :ws, :flow, :at, :at)"
            ),
            {"id": conversation_id, "ws": self.ws, "flow": flow_id, "at": at},
        )
        return conversation_id

    async def run(
        self,
        flow_id: str,
        *,
        at: float,
        conversation_id: str | None = None,
        status: str = "succeeded",
        trust_status: str = "clean",
        cost: float = 0.0,
        tokens: tuple[int, int] = (0, 0),
    ) -> str:
        run_id = str(uuid7())
        created = BASE + timedelta(minutes=at)
        await self.conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                " conversation_id, trust_status, total_cost_usd, tokens_in, tokens_out, created_at)"
                " VALUES (:id, :ws, :flow, 1, CAST(:status AS run_status), :trigger, :conv,"
                " :trust, :cost, :tin, :tout, :at)"
            ),
            {
                "id": run_id,
                "ws": self.ws,
                "flow": flow_id,
                "status": status,
                "trigger": "chat" if conversation_id else "webhook",
                "conv": conversation_id,
                "trust": trust_status,
                "cost": cost,
                "tin": tokens[0],
                "tout": tokens[1],
                "at": created,
            },
        )
        if conversation_id is not None:
            # What routing does on every message (`v1.py`): the chat moves up.
            await self.conn.execute(
                text(
                    "UPDATE conversations SET last_active_at = GREATEST(last_active_at, :at)"
                    " WHERE id = :id"
                ),
                {"at": created, "id": conversation_id},
            )
        return run_id

    async def event(self, run_id: str, seq: int, event: str, **payload: Any) -> None:
        """A persisted trace event, as `PersistentRunEventSink` writes one."""
        await self.conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run, :seq, :event, CAST(:payload AS jsonb))"
            ),
            {
                "ws": self.ws,
                "run": run_id,
                "seq": seq,
                "event": event,
                "payload": json.dumps({"event": event, "run_id": run_id, "seq": seq, **payload}),
            },
        )

    async def answer(self, store: InMemoryObjectStore, run_id: str, answer: str) -> None:
        """What `finalize_run` keeps for a succeeded crew turn (A7)."""
        ref = f"ws/{self.ws}/runs/{run_id}/steps/crew/output.json"
        await store.put_json(ref, {"main": [{"json": {"answer": answer}}]})
        await self.conn.execute(
            text("UPDATE runs SET output_ref = :ref WHERE id = :id"), {"ref": ref, "id": run_id}
        )


async def _flow(api: httpx.AsyncClient, name: str) -> dict[str, Any]:
    response = await api.post(
        "/api/flows", json={"name": name, "definition": DEFINITION}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _workspace_of(admin_engine: AsyncEngine, flow_id: str) -> str:
    async with admin_engine.begin() as conn:
        ws = (
            await conn.execute(
                text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow_id}
            )
        ).scalar_one()
    return str(ws)


async def _seeded(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> dict[str, Any]:
    """A webhook flow with two standalone runs, and a crew with two chats and
    one conversation nobody wrote to:

    - t=1 webhook run ``hook_old`` (succeeded)
    - chat A: turns at t=2 (succeeded), t=3 (failed), t=6 (succeeded) — the
      failure is in the middle, so `latest` is Done but a turn failed
    - t=4 webhook run ``hook_new`` (failed)
    - chat B: one turn at t=5, flagged by the guardrails
    - chat E: created at t=7, no messages — never listed
    """
    hooks = await _flow(api, "webhook flow")
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, hooks["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat_a = await seed.conversation(crew["id"], created=1.5)
        chat_b = await seed.conversation(crew["id"], created=4.5)
        hook_old = await seed.run(hooks["id"], at=1)
        a1 = await seed.run(crew["id"], at=2, conversation_id=chat_a, cost=0.25, tokens=(10, 5))
        a2 = await seed.run(
            crew["id"], at=3, conversation_id=chat_a, status="failed", cost=0.5, tokens=(20, 0)
        )
        hook_new = await seed.run(hooks["id"], at=4, status="failed")
        b1 = await seed.run(crew["id"], at=5, conversation_id=chat_b, trust_status="flagged")
        a3 = await seed.run(crew["id"], at=6, conversation_id=chat_a, cost=0.25, tokens=(1, 2))
        chat_e = await seed.conversation(crew["id"], created=7)
    return {
        "ws": ws,
        "hooks": hooks["id"],
        "crew": crew["id"],
        "chat_a": chat_a,
        "chat_b": chat_b,
        "chat_e": chat_e,
        "hook_old": hook_old,
        "hook_new": hook_new,
        "a": [a1, a2, a3],
        "b1": b1,
    }


def _keys(page: dict[str, Any]) -> list[str]:
    return [
        item["run"]["id"] if item["kind"] == "run" else item["conversation"]["conversation_id"]
        for item in page["items"]
    ]


# -- A1: a run knows its conversation and its turn ---------------------------


async def test_a_conversations_turns_are_numbered_over_the_whole_chat(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    s = await _seeded(api, admin_engine)

    turns = (await api.get(f"/api/runs?conversation_id={s['chat_a']}")).json()

    assert [item["id"] for item in turns["items"]] == list(reversed(s["a"]))  # newest first
    assert [item["turn"] for item in turns["items"]] == [3, 2, 1]
    assert {item["conversation_id"] for item in turns["items"]} == {s["chat_a"]}

    # Filtered to its one failed turn, it is still Turn 2 — never "1 of 1".
    failed = (await api.get(f"/api/runs?conversation_id={s['chat_a']}&status=failed")).json()
    assert [(item["id"], item["turn"]) for item in failed["items"]] == [(s["a"][1], 2)]

    # The same in the flat list and the run detail; a pipeline run has neither.
    detail = (await api.get(f"/api/runs/{s['a'][2]}")).json()
    assert (detail["conversation_id"], detail["turn"]) == (s["chat_a"], 3)
    hook = (await api.get(f"/api/runs/{s['hook_old']}")).json()
    assert (hook["conversation_id"], hook["turn"]) == (None, None)


async def test_conversation_filter_rejects_a_malformed_id(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/runs?conversation_id=not-a-uuid")
    assert response.status_code == 422


async def test_the_turn_lookup_uses_the_conversation_index(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """With seq scans priced out, the planner reaches for the A1 index — the
    seeded tables are too small for it to prefer one on its own."""
    s = await _seeded(api, admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(text("SET LOCAL enable_seqscan = off"))
        plan = (
            await conn.execute(
                text(
                    "EXPLAIN SELECT count(*) FROM runs t WHERE t.workspace_id = :ws"
                    " AND t.conversation_id = :conv AND t.id <= :id"
                ),
                {"ws": s["ws"], "conv": s["chat_a"], "id": s["a"][1]},
            )
        ).scalars()
        assert "runs_workspace_conversation_idx" in "\n".join(plan)


# -- A2: the grouped list ------------------------------------------------------


async def test_grouped_list_folds_each_chat_into_one_row(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    s = await _seeded(api, admin_engine)

    page = (await api.get("/api/runs/grouped")).json()

    # chat A (last active t=6), chat B (t=5), hook_new (t=4), hook_old (t=1);
    # chat E has no run and is not there at all.
    assert _keys(page) == [s["chat_a"], s["chat_b"], s["hook_new"], s["hook_old"]]
    assert page["next_cursor"] is None
    assert [item["kind"] for item in page["items"]] == [
        "conversation",
        "conversation",
        "run",
        "run",
    ]
    chat_a = page["items"][0]["conversation"]
    assert chat_a["flow_id"] == s["crew"]
    assert chat_a["flow_name"] == "support crew"
    assert (chat_a["turns"], chat_a["matching_turns"], chat_a["failed_turns"]) == (3, 3, 1)
    assert chat_a["latest"]["id"] == s["a"][2]
    assert chat_a["latest"]["turn"] == 3
    assert chat_a["end_user_id"] is None  # an editor chat, not a widget visitor's
    assert chat_a["total_cost_usd"] == pytest.approx(1.0)
    assert (chat_a["tokens_in"], chat_a["tokens_out"]) == (31, 7)
    assert datetime.fromisoformat(chat_a["first_at"]) == BASE + timedelta(minutes=2)
    assert datetime.fromisoformat(chat_a["last_active_at"]) == BASE + timedelta(minutes=6)
    assert page["items"][2]["run"]["conversation_id"] is None


async def test_a_chat_is_named_by_its_first_message(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The editor's history picker names a chat by the first thing said in it:
    an approval verdict is not a message, and a long opener is cut short. A chat
    with no message kept as text has no name."""
    s = await _seeded(api, admin_engine)
    opener = "Plan the launch of our AI consulting arm " * 6
    async with admin_engine.begin() as conn:
        for seq, kind, payload in (
            (1, "decision", {"decision": "approve", "content": "ok"}),
            (2, "message", {"content": opener}),
            (3, "message", {"content": "Shorter please"}),
        ):
            await conn.execute(
                text(
                    "INSERT INTO conversation_messages"
                    " (id, workspace_id, conversation_id, seq, kind, payload)"
                    " VALUES (:id, :ws, :c, :seq, :kind, CAST(:payload AS jsonb))"
                ),
                {
                    "id": str(uuid7()),
                    "ws": s["ws"],
                    "c": s["chat_a"],
                    "seq": seq,
                    "kind": kind,
                    "payload": json.dumps(payload),
                },
            )

    page = (await api.get("/api/runs/grouped")).json()
    names = {
        item["conversation"]["conversation_id"]: item["conversation"]["title"]
        for item in page["items"]
        if item["kind"] == "conversation"
    }
    assert names[s["chat_a"]] == opener[:120]
    assert names[s["chat_b"]] is None


async def test_grouped_list_pages_across_a_boundary(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    s = await _seeded(api, admin_engine)

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        query = "/api/runs/grouped?limit=1" + (f"&cursor={cursor}" if cursor else "")
        page = (await api.get(query)).json()
        seen += _keys(page)
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == [s["chat_a"], s["chat_b"], s["hook_new"], s["hook_old"]]


async def test_a_run_and_a_chat_at_the_same_instant_both_survive_the_cursor(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The cursor carries `kind` because a run's `created_at` can equal a
    conversation's `last_active_at`; on `(ts, id)` alone one of them would be
    skipped or repeated at the page boundary."""
    hooks = await _flow(api, "webhook flow")
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, hooks["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        await seed.run(crew["id"], at=3, conversation_id=chat)
        hook = await seed.run(hooks["id"], at=3)

    first = (await api.get("/api/runs/grouped?limit=1")).json()
    second = (await api.get(f"/api/runs/grouped?limit=1&cursor={first['next_cursor']}")).json()

    assert _keys(first) + _keys(second) == [hook, chat]  # a run sorts above at a tie


async def test_a_chat_written_to_mid_paging_is_never_shown_twice(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Accepted behaviour: the chat jumps above the reader's cursor, so it is
    out of their view until they refresh — but the next page does not repeat
    it, and nothing else is lost."""
    s = await _seeded(api, admin_engine)
    first = (await api.get("/api/runs/grouped?limit=2")).json()
    assert _keys(first) == [s["chat_a"], s["chat_b"]]

    async with admin_engine.begin() as conn:
        await Seed(conn, s["ws"]).run(s["crew"], at=60, conversation_id=s["chat_b"])

    rest = (await api.get(f"/api/runs/grouped?limit=2&cursor={first['next_cursor']}")).json()
    assert _keys(rest) == [s["hook_new"], s["hook_old"]]

    fresh = (await api.get("/api/runs/grouped?limit=2")).json()
    assert _keys(fresh) == [s["chat_b"], s["chat_a"]]
    assert fresh["items"][0]["conversation"]["turns"] == 2


async def test_grouped_filters_match_any_turn_and_count_the_matches(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """O1: a chat is listed when any turn matches, `matching_turns` says how
    many did, and `latest` stays the latest turn overall — chat A's is Done
    even when listed for the failure before it."""
    s = await _seeded(api, admin_engine)

    failed = (await api.get("/api/runs/grouped?status=failed")).json()
    assert _keys(failed) == [s["chat_a"], s["hook_new"]]
    chat_a = failed["items"][0]["conversation"]
    assert (chat_a["matching_turns"], chat_a["turns"]) == (1, 3)
    assert chat_a["latest"]["status"] == "succeeded"

    flagged = (await api.get("/api/runs/grouped?trust_status=flagged")).json()
    assert _keys(flagged) == [s["chat_b"]]
    assert flagged["items"][0]["conversation"]["matching_turns"] == 1

    only_crew = (await api.get(f"/api/runs/grouped?flow_id={s['crew']}")).json()
    assert _keys(only_crew) == [s["chat_a"], s["chat_b"]]

    only_hooks = (await api.get(f"/api/runs/grouped?flow_id={s['hooks']}")).json()
    assert _keys(only_hooks) == [s["hook_new"], s["hook_old"]]

    # `since` bounds the turns too: none of the seeded rows is from this week.
    recent = (await api.get("/api/runs/grouped?since=1")).json()
    assert recent["items"] == []


async def test_grouped_list_rejects_a_bad_cursor(api: httpx.AsyncClient) -> None:
    assert (await api.get("/api/runs/grouped?cursor=nonsense")).status_code == 422
    forged = "MjAyNi0xMS0wMVQxMjowMDowMCswMDowMHxib2d1c3x4"  # a kind that isn't one
    assert (await api.get(f"/api/runs/grouped?cursor={forged}")).status_code == 422


# -- A7: the conversation view -------------------------------------------------


async def _said(
    conn: AsyncConnection, ws: str, run_id: str, seq: int, text_: str, member: str | None = None
) -> None:
    """B1's `said` think: what an agent said, as the trace stores it."""
    await conn.execute(
        text(
            "INSERT INTO run_events (workspace_id, run_id, seq, event, member, payload)"
            " VALUES (:ws, :run, :seq, 'think', :member, CAST(:payload AS jsonb))"
        ),
        {
            "ws": ws,
            "run": run_id,
            "seq": seq,
            "member": member,
            "payload": json.dumps(
                {"event": "think", "run_id": run_id, "seq": seq, "said": True, "summary": text_}
            ),
        },
    )


async def test_a_chat_row_carries_its_last_reply_and_its_flagged_turns(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """F5: the reply is the lead's last `said` in the latest turn — not a
    member's, not a plain thought, not an earlier turn's — cut to 120
    characters. A turn the guardrails acted on counts as flagged."""
    s = await _seeded(api, admin_engine)
    a1, _, a3 = s["a"]
    reply = "Order 42 shipped yesterday, and the refund went through as well. " * 3
    async with admin_engine.begin() as conn:
        await _said(conn, s["ws"], a1, 1, "An earlier turn's reply.")
        await _said(conn, s["ws"], a3, 1, "Thinking it over.")
        await _said(conn, s["ws"], a3, 2, reply)
        await _said(conn, s["ws"], a3, 3, "A member's narration.", member="Fact Checker")
        await Seed(conn, s["ws"]).event(a3, 4, "think", summary="A thought, not said.")

    page = (await api.get("/api/runs/grouped")).json()
    rows = {
        item["conversation"]["conversation_id"]: item["conversation"]
        for item in page["items"]
        if item["kind"] == "conversation"
    }
    assert rows[s["chat_a"]]["last_reply"] == reply[:120]
    assert rows[s["chat_b"]]["last_reply"] is None  # nothing said
    assert (rows[s["chat_a"]]["flagged_turns"], rows[s["chat_b"]]["flagged_turns"]) == (0, 1)


async def test_a_chat_row_counts_each_turns_newest_thumb(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """L3: per turn, its newest rating from either source; 4-5 is up, 1-2 down,
    3 neither. A turn rated down then up counts up."""
    s = await _seeded(api, admin_engine)
    a1, a2, a3 = s["a"]
    async with admin_engine.begin() as conn:
        for run_id, rating, source, minutes in [
            (a1, 1, "studio", 1),
            (a1, 5, "studio", 2),
            (a2, 2, "end_user", 1),
            (a3, 3, "end_user", 1),
        ]:
            await conn.execute(
                text(
                    "INSERT INTO feedback (workspace_id, run_id, rating, source, created_at)"
                    " VALUES (:ws, :run, :rating, :source,"
                    " now() - make_interval(mins => 10 - :minutes))"
                ),
                {
                    "ws": s["ws"],
                    "run": run_id,
                    "rating": rating,
                    "source": source,
                    "minutes": minutes,
                },
            )

    page = (await api.get("/api/runs/grouped")).json()
    rows = {
        item["conversation"]["conversation_id"]: item["conversation"]
        for item in page["items"]
        if item["kind"] == "conversation"
    }
    assert (rows[s["chat_a"]]["rated_up"], rows[s["chat_a"]]["rated_down"]) == (1, 1)
    assert (rows[s["chat_b"]]["rated_up"], rows[s["chat_b"]]["rated_down"]) == (0, 0)


async def test_q_searches_what_was_said_in_a_chat(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """F5: `q` finds a chat by a person's message or by any turn's reply, in
    any case. `%` is a character, not a wildcard. Runs outside a chat have
    nothing said in them, so a search leaves them out."""
    s = await _seeded(api, admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO conversation_messages"
                " (id, workspace_id, conversation_id, seq, kind, payload)"
                " VALUES (:id, :ws, :c, 1, 'message', CAST(:payload AS jsonb))"
            ),
            {
                "id": str(uuid7()),
                "ws": s["ws"],
                "c": s["chat_b"],
                "payload": json.dumps({"content": "Where is the Kraken invoice?"}),
            },
        )
        await _said(conn, s["ws"], s["a"][0], 1, "Refunds take 5% longer on Fridays.")

    async def found(q: str) -> list[str]:
        return _keys((await api.get("/api/runs/grouped", params={"q": q})).json())

    assert await found("kraken") == [s["chat_b"]]  # the person's message
    assert await found("FRIDAYS") == [s["chat_a"]]  # an earlier turn's reply
    assert await found("5%") == [s["chat_a"]]
    assert await found("5% longer on Fri%") == []  # the second % is literal too
    assert await found("nothing like this") == []
    assert len(await found("  ")) == len(_keys((await api.get("/api/runs/grouped")).json()))


async def _chat(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, store: InMemoryObjectStore
) -> dict[str, Any]:
    """Three turns: an answered question, a turn that parked on an approval
    and then failed, and an answered follow-up."""
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        t1 = await seed.run(crew["id"], at=1, conversation_id=chat, cost=0.1, tokens=(5, 1))
        await seed.event(t1, 1, "human_message", content="What is my order status?")
        await seed.answer(store, t1, "Order 42 shipped yesterday.")
        t2 = await seed.run(crew["id"], at=2, conversation_id=chat, status="failed", cost=0.2)
        await conn.execute(
            text("UPDATE runs SET error = CAST(:e AS jsonb) WHERE id = :id"),
            {
                "e": json.dumps({"code": "tool.failed", "message": "The refund tool failed."}),
                "id": t2,
            },
        )
        await seed.event(t2, 1, "human_message", content="Refund it.")
        await seed.event(
            t2, 2, "awaiting_human", kind="approval", prompt="Refund $20?", payload=None
        )
        await seed.event(
            t2,
            3,
            "human_message",
            content=json.dumps({"decision": "approve", "message": "", "edited_args": None}),
        )
        t3 = await seed.run(crew["id"], at=3, conversation_id=chat, cost=0.3, tokens=(7, 2))
        await seed.event(t3, 1, "human_message", content="Try again?")
        await seed.answer(store, t3, "Refund issued.")
    return {"ws": ws, "crew": crew["id"], "chat": chat, "turns": [t1, t2, t3]}


async def test_a_conversation_reads_as_one_transcript(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    c = await _chat(api, admin_engine, object_store)

    body = (await api.get(f"/api/conversations/{c['chat']}")).json()

    assert body["flow_name"] == "support crew"
    assert body["end_user_id"] is None  # a manual test, no end user
    assert (body["turn_count"], body["failed_turns"]) == (3, 1)
    assert body["total_cost_usd"] == pytest.approx(0.6)  # the three runs, summed
    assert (body["tokens_in"], body["tokens_out"]) == (12, 3)
    assert [(t["id"], t["turn"]) for t in body["turns"]] == list(
        zip(c["turns"], [1, 2, 3], strict=True)
    )
    assert body["trimmed_run_ids"] == []
    assert body["next_before_turn"] is None
    assert [(e["turn"], e["kind"], e["text"]) for e in body["transcript"]] == [
        (1, "user", "What is my order status?"),
        (1, "answer", "Order 42 shipped yesterday."),
        (2, "user", "Refund it."),
        (2, "question", "Refund $20?"),
        (2, "user", ""),
        (2, "error", "The refund tool failed."),  # where the chat broke
        (3, "user", "Try again?"),
        (3, "answer", "Refund issued."),
    ]
    question = body["transcript"][3]
    assert question["question_kind"] == "approval"
    assert body["transcript"][4]["decision"] == "approve"
    assert {e["run_id"] for e in body["transcript"] if e["turn"] == 2} == {c["turns"][1]}


async def test_a_structured_turn_reads_as_its_brief(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Answer delivery A3: a CE14 answer shows the prose the live chat
    streamed — the field the schema calls markdown, else the longest long
    string — not the object as JSON."""
    crew = await _flow(api, "research crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    schema = {
        "type": "object",
        "properties": {
            "brief": {"type": "string", "description": "The brief, in Markdown."},
            "notes": {"type": "string"},
        },
    }
    notes = "Raw notes. " * 30
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions (workspace_id, flow_id, version, definition)"
                " VALUES (:ws, :flow, 1, CAST(:definition AS jsonb))"
            ),
            {
                "ws": ws,
                "flow": crew["id"],
                "definition": json.dumps(
                    {"nodes": [{"id": "crew", "type": "crew", "params": {"output_schema": schema}}]}
                ),
            },
        )
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        turn = await seed.run(crew["id"], at=1, conversation_id=chat)
        await seed.event(turn, 1, "human_message", content="Brief me.")
        ref = f"ws/{ws}/runs/{turn}/steps/crew/output.json"
        await object_store.put_json(
            ref, {"main": [{"json": {"brief": "## Brief", "notes": notes, "count": 2}}]}
        )
        await conn.execute(
            text("UPDATE runs SET output_ref = :ref WHERE id = :id"), {"ref": ref, "id": turn}
        )

    body = (await api.get(f"/api/conversations/{chat}")).json()
    assert body["transcript"][-1]["text"] == "## Brief"

    # A version that is gone leaves no schema: the longest long string wins.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM flow_versions WHERE flow_id = :flow"), {"flow": crew["id"]}
        )
    body = (await api.get(f"/api/conversations/{chat}")).json()
    assert body["transcript"][-1]["text"] == notes


async def test_a_long_conversation_pages_by_turn(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        for minute in range(25):
            turn = await seed.run(crew["id"], at=minute, conversation_id=chat)
            await seed.event(turn, 1, "human_message", content=f"message {minute + 1}")

    newest = (await api.get(f"/api/conversations/{chat}")).json()
    assert [t["turn"] for t in newest["turns"]] == list(range(6, 26))
    assert newest["turn_count"] == 25  # totals are over every turn, not the page
    assert newest["next_before_turn"] == 6

    earlier = (await api.get(f"/api/conversations/{chat}?before_turn=6")).json()
    assert [t["turn"] for t in earlier["turns"]] == [1, 2, 3, 4, 5]
    assert earlier["transcript"][0]["text"] == "message 1"
    assert earlier["next_before_turn"] is None


async def test_a_turn_whose_events_expired_is_marked_trimmed(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """Past trace retention (or an erasure) the messages are gone, but the
    answer is the run's output and outlives them."""
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        old = await seed.run(crew["id"], at=1, conversation_id=chat)
        await seed.answer(object_store, old, "Kept.")

    body = (await api.get(f"/api/conversations/{chat}")).json()

    assert body["trimmed_run_ids"] == [old]
    assert [(e["kind"], e["text"]) for e in body["transcript"]] == [("answer", "Kept.")]


async def test_a_conversation_says_which_channel_it_runs_on(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """The editor's history picker reopens a chat with "Chat as a customer"
    set as the chat was created: the channel is fixed for its life (§6.8)."""
    c = await _chat(api, admin_engine, object_store)
    assert (await api.get(f"/api/conversations/{c['chat']}")).json()["preview_untrusted"] is False

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE conversations SET preview_untrusted = true WHERE id = :id"),
            {"id": c["chat"]},
        )
    assert (await api.get(f"/api/conversations/{c['chat']}")).json()["preview_untrusted"] is True


async def test_an_unknown_conversation_is_a_404(api: httpx.AsyncClient) -> None:
    assert (await api.get(f"/api/conversations/{uuid.uuid4()}")).status_code == 404
    assert (await api.get("/api/conversations/not-a-uuid")).status_code == 422


async def test_a_chat_says_why_its_total_is_what_it_is(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """run-detail-usefulness C3: the group row and the conversation carry the
    step counts behind their total, summed over every turn, so a zero can be
    worded "No spend" or "—" instead of `free`."""
    crew = await _flow(api, "pricing crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        t1 = await seed.run(crew["id"], at=1, conversation_id=chat)
        t2 = await seed.run(crew["id"], at=2, conversation_id=chat)
        steps = [
            (t1, "lead", 0, "listed", "executed"),
            (t1, "ask", 1, "unpriced", "executed"),
            (t2, "lead", 0, "unpriced", "executed"),
            (t2, "fetch", 1, None, "pinned"),
            (t2, "set", 2, None, "executed"),
        ]
        for run_id, node_id, index, cost_source, origin in steps:
            await conn.execute(
                text(
                    "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                    " node_type, status, cost_source, origin)"
                    " VALUES (:run, :ws, :i, :node, 'crew.lead', 'succeeded', :src, :origin)"
                ),
                {
                    "run": run_id,
                    "ws": ws,
                    "i": index,
                    "node": node_id,
                    "src": cost_source,
                    "origin": origin,
                },
            )
        bare = await seed.conversation(crew["id"])
        await seed.run(crew["id"], at=3, conversation_id=bare)

    expected = {"pinned_steps": 1, "metered_steps": 3, "unpriced_steps": 2, "step_count": 5}
    body = (await api.get(f"/api/conversations/{chat}")).json()
    assert {key: body[key] for key in expected} == expected

    page = (await api.get("/api/runs/grouped")).json()
    groups = {
        item["conversation"]["conversation_id"]: item["conversation"]
        for item in page["items"]
        if item["kind"] == "conversation"
    }
    assert {key: groups[chat][key] for key in expected} == expected
    # A chat whose turns recorded no steps is a measured nothing, not missing.
    assert {key: groups[bare][key] for key in expected} == dict.fromkeys(expected, 0)


async def test_a_chat_row_totals_its_finished_turns_time(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """run-detail-usefulness N4: the group row's duration is its turns' wall
    clock summed, and a turn still going adds nothing until it ends."""
    crew = await _flow(api, "timing crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        done = [await seed.run(crew["id"], at=at, conversation_id=chat) for at in (1, 2)]
        live = await seed.run(crew["id"], at=3, conversation_id=chat, status="running")
        for run_id, seconds in zip(done, (2.5, 4), strict=True):
            await conn.execute(
                text(
                    "UPDATE runs SET started_at = created_at,"
                    " completed_at = created_at + make_interval(secs => :s) WHERE id = :id"
                ),
                {"s": seconds, "id": run_id},
            )
        await conn.execute(
            text("UPDATE runs SET started_at = created_at WHERE id = :id"), {"id": live}
        )

    page = (await api.get("/api/runs/grouped")).json()
    group = next(
        item["conversation"]
        for item in page["items"]
        if item["kind"] == "conversation" and item["conversation"]["conversation_id"] == chat
    )
    assert group["duration_ms"] == 6500
    body = (await api.get(f"/api/conversations/{chat}")).json()
    assert body["duration_ms"] == 6500


async def test_a_crew_turn_counts_its_stored_tree_steps(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """run-detail-usefulness C4 (decision 3): a crew run's steps are its step
    tree's rows, stored on the run as `crew_step_count` when it ends. The run's
    row, the chat's total and the conversation say that count; a turn without
    one (its trace pruned, or from before the count) falls back to its rows."""
    crew = await _flow(api, "counting crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        counted = await seed.run(crew["id"], at=1, conversation_id=chat)
        older = await seed.run(crew["id"], at=2, conversation_id=chat)
        for run_id, index in ((counted, 0), (counted, 1), (older, 0)):
            await conn.execute(
                text(
                    "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                    " node_type, status) VALUES (:run, :ws, :i, :node, 'crew.lead', 'succeeded')"
                ),
                {"run": run_id, "ws": ws, "i": index, "node": f"n{index}"},
            )
        await conn.execute(
            text("UPDATE runs SET crew_step_count = 8 WHERE id = :id"), {"id": counted}
        )

    runs = (await api.get("/api/runs", params={"conversation_id": chat})).json()["items"]
    assert {run["id"]: run["step_count"] for run in runs} == {counted: 8, older: 1}
    body = (await api.get(f"/api/conversations/{chat}")).json()
    assert body["step_count"] == 9
    page = (await api.get("/api/runs/grouped")).json()
    group = next(
        item["conversation"]
        for item in page["items"]
        if item["kind"] == "conversation" and item["conversation"]["conversation_id"] == chat
    )
    assert group["step_count"] == 9


async def test_an_answer_keeps_its_citations_in_the_transcript(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """5.7: the sources an answer cited are kept with it, so a chat reopened
    after its events expired still opens its `[n]` markers."""
    crew = await _flow(api, "support crew")
    ws = await _workspace_of(admin_engine, crew["id"])
    async with admin_engine.begin() as conn:
        seed = Seed(conn, ws)
        chat = await seed.conversation(crew["id"])
        turn = await seed.run(crew["id"], at=1, conversation_id=chat)
        ref = f"ws/{ws}/runs/{turn}/steps/crew/output.json"
        cited = [{"n": 1, "title": "Refund policy", "snippet": "Five days."}]
        await object_store.put_json(
            ref, {"main": [{"json": {"answer": "Five days [1].", "citations": cited}}]}
        )
        await conn.execute(
            text("UPDATE runs SET output_ref = :ref WHERE id = :id"), {"ref": ref, "id": turn}
        )

    body = (await api.get(f"/api/conversations/{chat}")).json()

    (entry,) = body["transcript"]
    assert entry["kind"] == "answer" and entry["citations"] == cited
