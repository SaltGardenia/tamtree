"""Crew member delegations: the run a member's child sees, the thread it
runs on, and the gate that keeps a member with one ongoing thread to one task
at a time. Pure helpers for `CrewWorkflow`, kept out of `workflows/crew.py`."""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import AbstractAsyncContextManager
from typing import Any

from tamtree_engine.models import CrewRunInput, CrewSpec


def member_run(inp: CrewRunInput) -> CrewRunInput:
    """The lead's run as a member's child sees it. Nothing to claim or
    retry, no resume of the lead's, and the turn count is the member's own."""
    return inp.model_copy(
        update={
            "input_message_id": None,
            "retry_message_id": None,
            "resume_value": None,
            "start_turns": 0,
            "carried_binary": {},
        }
    )


def member_thread_id(
    inp: CrewRunInput, crew: CrewSpec, member: str, turns: int, call_id: str
) -> str:
    """The thread one delegation's member runs on. The only place a member
    thread id is built (`test_member_thread_id_has_one_builder`).

    `per_call`: a fresh thread per delegation, under the conversation's, where
    a privacy erase of the conversation finds it. `persistent`: one thread per
    member of this crew flow, shared by every turn and every conversation on
    it, so the member picks up its own earlier work. It sits under the flow,
    not a conversation: deleting the flow's owner clears it."""
    if crew.member_threads == "persistent":
        if inp.member_thread_scope:
            # An eval case keeps its own: a case run never reads or writes a
            # person's member threads, nor another case's.
            return f"{inp.flow_id}/eval/{inp.member_thread_scope}/agent/{member}"
        return f"{inp.flow_id}/agent/{member}"
    return f"{inp.conversation_id}/m/{inp.run_id}/{turns}/{call_id}"


def member_task_gate(
    locks: dict[str, asyncio.Lock], crew: CrewSpec, member: str
) -> AbstractAsyncContextManager[Any]:
    """Held around one delegation. A member with one ongoing thread
    (`persistent`) takes one task at a time: two children writing the same
    thread at once would fork its history. `locks` is the workflow's own
    state, so replay takes them in the same order; `per_call` never waits."""
    if crew.member_threads == "persistent":
        return locks.setdefault(member, asyncio.Lock())
    return contextlib.nullcontext()
