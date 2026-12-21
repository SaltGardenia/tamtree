"""A crew chat turn as a replayable input.

A turn is replayed on a fresh synthetic thread (`conversation_id == run_id`),
where the harness puts the earlier turns ahead of the message. Shared by
"Save as test case" (`evals_api`) and "Try on the draft" (`turn_try_api`), so
both replay the same thing.
"""

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine.stores import ObjectStore

__all__ = ["answer_of", "crew_turn_input"]

#: At most this many earlier turns a crew case carries (the last ones).
_CASE_HISTORY_TURNS = 20


def answer_of(doc: Any) -> str | None:
    """A crew run's final answer from its output doc (`main[0].json.answer`)."""
    main = doc.get("main") if isinstance(doc, dict) else None
    first = main[0] if isinstance(main, list) and main else None
    payload = first.get("json") if isinstance(first, dict) else None
    answer = payload.get("answer") if isinstance(payload, dict) else None
    return answer if isinstance(answer, str) and answer else None


async def crew_turn_input(
    conn: AsyncConnection, store: ObjectStore | None, run_id: str, conversation_id: str
) -> dict[str, Any] | None:
    """A crew chat turn as a test case's input —
    `{"message": what the person said, "history": [{role, content}, ...]}`,
    the history being each earlier turn's message and the lead's reply. The
    case (or an try) runs on a fresh synthetic thread, where the harness replays the
    history ahead of the message.

    A turn's message is its first `human_message` event (a message sent
    mid-turn is not replayed); its reply is the run's answer, else the lead's
    last `said`. None when the turn's own message wasn't recorded, so the
    caller falls back to the run's trigger doc."""
    newest_first = (
        await conn.execute(
            text(
                "SELECT id, output_ref FROM runs WHERE conversation_id = :c"
                " AND (created_at, id) <= (SELECT created_at, id FROM runs WHERE id = :run)"
                " ORDER BY created_at DESC, id DESC LIMIT :n"
            ),
            {"c": conversation_id, "run": run_id, "n": _CASE_HISTORY_TURNS + 1},
        )
    ).all()
    turns = list(reversed(newest_first))
    ids = [str(turn.id) for turn in turns]
    events = (
        await conn.execute(
            text(
                "SELECT run_id, event, payload FROM run_events"
                " WHERE run_id = ANY(CAST(:ids AS uuid[]))"
                " AND (event = 'human_message' OR (event = 'think' AND member IS NULL"
                " AND payload->>'said' = 'true'))"
                " ORDER BY run_id, seq"
            ),
            {"ids": ids},
        )
    ).all()
    asked: dict[str, str] = {}
    said: dict[str, str] = {}
    for row in events:
        payload = row.payload if isinstance(row.payload, dict) else json.loads(row.payload or "{}")
        key = str(row.run_id)
        if row.event == "human_message":
            content = payload.get("content")
            if key not in asked and isinstance(content, str) and content:
                asked[key] = content
        else:
            summary = payload.get("summary")
            if isinstance(summary, str) and summary:
                said[key] = summary
    if run_id not in asked:
        return None
    history: list[dict[str, str]] = []
    for turn, key in zip(turns[:-1], ids[:-1], strict=True):
        reply = None
        if turn.output_ref and store is not None:
            reply = answer_of(await store.get_json(turn.output_ref))
        reply = reply or said.get(key)
        if key in asked:
            history.append({"role": "user", "content": asked[key]})
        if reply:
            history.append({"role": "assistant", "content": reply})
    case_input: dict[str, Any] = {"message": asked[run_id]}
    if history:
        case_input["history"] = history
    return case_input
