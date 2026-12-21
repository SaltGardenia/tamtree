"""Answer delivery: "Retry from where it failed" on a conversation's
failed latest turn (`retry_conversation_turn`, behind both the studio and the
`/v1` route)."""

import json
from typing import Any

import pytest
from sqlalchemy import text
from tamtree_engine import draft_definition_key
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.v1.api import retry_conversation_turn
from tests import test_conversation_queue as queue_tests
from tests.test_conversation_queue import Chat

chat = queue_tests.chat  # the same conversation fixture


async def _fail(chat: Chat, run_id: str, error: dict[str, Any]) -> None:
    """The turn failed: the run ends, the pointer clears, the message was
    delivered to it."""
    async with chat.engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'failed', error = CAST(:e AS jsonb) WHERE id = :id"),
            {"e": json.dumps(error), "id": run_id},
        )
        await conn.execute(
            text("UPDATE conversations SET current_workflow_id = NULL WHERE id = :id"),
            {"id": chat.id},
        )
        await conn.execute(
            text("UPDATE conversation_messages SET status = 'delivered' WHERE run_id = :r"),
            {"r": run_id},
        )


async def _retry(chat: Chat, run_id: str) -> tuple[str, Any, str]:
    async with chat.engine.begin() as conn:
        await chat._scoped(conn)
        return await retry_conversation_turn(
            conn, chat.deps, chat.id, run_id, chat.audit, surface="studio"
        )


RETRYABLE = {"code": "transient.llm_provider", "retryable": True, "node_id": "crew"}


async def test_a_failed_turn_retries_as_a_new_run_that_resumes_it(chat: Chat) -> None:
    routed = await chat.send("Plan the launch")
    store = chat.deps.object_store
    assert store is not None
    await store.put_json(draft_definition_key(chat.workspace_id, routed.run_id), {"nodes": []})
    await _fail(chat, routed.run_id, RETRYABLE)

    workflow_id, turn, queue = await _retry(chat, routed.run_id)

    assert turn.run_id != routed.run_id
    assert workflow_id == f"conv-{chat.id}-{turn.run_id}"
    assert queue == "tq-crew"
    # It re-runs the failed turn's message, and never claims it.
    assert turn.retry_message_id == routed.message_id
    assert turn.input_message_id is None
    assert turn.resume_value == "Plan the launch"
    assert turn.flow_version == 0
    assert await store.get_json(draft_definition_key(chat.workspace_id, turn.run_id)) == {
        "nodes": []
    }
    assert await chat.pointer() == workflow_id
    async with chat.engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, trigger_type, conversation_id, replay_of_run_id,"
                    " replay_scope, replay_step FROM runs WHERE id = :id"
                ),
                {"id": turn.run_id},
            )
        ).one()
    assert row.status == "queued"
    assert row.trigger_type == "chat"
    assert str(row.conversation_id) == chat.id
    assert str(row.replay_of_run_id) == routed.run_id
    assert (row.replay_scope, row.replay_step) == ("from", "crew")


async def test_a_platform_fault_may_be_retried(chat: Chat) -> None:
    routed = await chat.send("Hi")
    store = chat.deps.object_store
    assert store is not None
    await store.put_json(draft_definition_key(chat.workspace_id, routed.run_id), {"nodes": []})
    await _fail(chat, routed.run_id, {"code": "platform.unexpected", "retryable": False})
    _, turn, _ = await _retry(chat, routed.run_id)
    assert turn.retry_message_id == routed.message_id


async def test_a_config_fault_is_refused(chat: Chat) -> None:
    routed = await chat.send("Hi")
    await _fail(chat, routed.run_id, {"code": "resource.model_access_denied", "retryable": False})
    with pytest.raises(ApiError) as refused:
        await _retry(chat, routed.run_id)
    assert refused.value.status == 409
    assert "fix the cause" in str(refused.value)
    assert chat.temporal.started[1:] == []


async def test_only_the_latest_turn_can_be_retried(chat: Chat) -> None:
    first = await chat.send("One")
    await _fail(chat, first.run_id, RETRYABLE)
    await chat.send("Two")
    with pytest.raises(ApiError) as refused:
        await _retry(chat, first.run_id)
    assert refused.value.status == 409
    assert "latest turn" in str(refused.value)


async def test_a_turn_that_did_not_fail_is_refused(chat: Chat) -> None:
    routed = await chat.send("Hi")
    with pytest.raises(ApiError) as refused:
        await _retry(chat, routed.run_id)
    assert refused.value.status == 409


async def test_a_conversation_with_a_turn_in_progress_is_refused(chat: Chat) -> None:
    routed = await chat.send("Hi")
    await _fail(chat, routed.run_id, RETRYABLE)
    async with chat.engine.begin() as conn:
        await conn.execute(
            text("UPDATE conversations SET current_workflow_id = 'conv-x' WHERE id = :id"),
            {"id": chat.id},
        )
    with pytest.raises(ApiError) as refused:
        await _retry(chat, routed.run_id)
    assert refused.value.status == 409
    assert "in progress" in str(refused.value)


async def test_a_run_of_another_conversation_is_not_found(chat: Chat) -> None:
    with pytest.raises(ApiError) as refused:
        await _retry(chat, "00000000-0000-0000-0000-000000000000")
    assert refused.value.status == 404
