"""Ask's main agent as a crew: the pure parts.

Both the Ask routes (`assistant_api`) and eval runs against an assistant
(`evalgateway`) build the crew and the message the main agent reads from
here, so an eval sees exactly what a person's message would.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from pydantic import BaseModel, Field

from tamtree_server.ask_tools import ASK_TOOL_IDS

__all__ = [
    "BASE_INSTRUCTIONS",
    "CONTEXT_CLOSE",
    "CONTEXT_OPEN",
    "FOLLOW_UPS_CLOSE",
    "FOLLOW_UPS_OPEN",
    "FOLLOW_UPS_RULE",
    "LEAD_NODE_TYPE",
    "PageHint",
    "RosterAgent",
    "RosterFlow",
    "build_definition",
    "case_definition_ref",
    "handle_for",
    "member_handles",
    "mentioned",
    "with_context",
]

#: The node type of a crew's lead (the Agent root).
LEAD_NODE_TYPE = "tamtree.agent"

#: What the main agent is told before the person's own instructions.
BASE_INSTRUCTIONS = (
    "You are Ask, the assistant for this Tamtree workspace. You talk with one"
    " person, who may be on any page of Studio. Answer short and plainly.\n"
    "When a member below fits the request, hand the work to it with the task"
    " tool and pass on its answer; do not redo its work. When a flow tool fits,"
    " run it. When nothing fits, say so and suggest what could be built.\n"
    "Members remember their own earlier work with this person, so a request"
    " like 'continue' goes to the member that did the work.\n"
    "Lines inside <ask-context> come from Studio, not the person: a routing"
    " line names the member to use, and a page line says what they are looking at.\n"
    "You can read this workspace yourself, so never say you have no access:"
    " ask_needs_attention for what needs a person now (approvals waiting, recent"
    " failures), ask_workspace_overview for a snapshot, ask_recent_runs for the"
    " latest runs, and ask_run_details for one run (on a /runs/<id> page, the id is"
    " in the page line). Name runs by workflow. For a failed run, give its error code"
    " and message. Link a run as [Open run](<link>) with its `link` URL exactly as the"
    " tool gives it; never write a link of your own."
)

#: Last in the instructions, after the roster, where a small model keeps to it.
FOLLOW_UPS_RULE = (
    "Follow-ups: every answer, lists and how-tos included, ends with one last line,"
    " even after an answer that ends with an offer or a question, exactly"
    ' <follow-ups>["…", "…"]</follow-ups>, holding two or three short messages the'
    " person might send you next, in their own voice, that you can answer here, such"
    ' as "Show me today\'s failed runs" or "Which approvals are waiting on me?". A'
    " follow-up is sent word for word as the person's own message, so it never asks"
    ' them for anything ("What do you want to set up?", "Provide more details about'
    ' your platform"): ask for missing details in the answer itself.'
    " Only a one-line reply (thanks, a greeting, a yes or no) has no follow-ups."
)

#: The tail that carries suggested next questions; the drawer turns it into chips.
FOLLOW_UPS_OPEN, FOLLOW_UPS_CLOSE = "<follow-ups>", "</follow-ups>"

#: The block the server appends and the drawer strips (`stripAskContext`).
CONTEXT_OPEN, CONTEXT_CLOSE = "<ask-context>", "</ask-context>"

_MENTION = re.compile(r"(?<![\w@])@([a-z0-9][a-z0-9-]{0,39})\b")


class RosterAgent(BaseModel):
    id: str
    name: str
    handle: str
    description: str = ""


class RosterFlow(BaseModel):
    tool_id: str
    flow_id: str
    name: str
    description: str = ""


class PageHint(BaseModel):
    """Where the person is in Studio when they ask."""

    path: str = Field(max_length=500)
    title: str | None = Field(default=None, max_length=200)


class Page(Protocol):
    """A page hint: `PageHint` here, or an eval case's `ask.page`."""

    @property
    def path(self) -> str: ...
    @property
    def title(self) -> str | None: ...


def handle_for(name: str, taken: set[str]) -> str:
    """`name` as an `@handle`: lowercase letters, digits and `-`, at most 40
    characters, unique within `taken` (which it joins)."""
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "agent"
    handle, n = base, 2
    while handle in taken:
        suffix = f"-{n}"
        handle = f"{base[: 40 - len(suffix)]}{suffix}"
        n += 1
    taken.add(handle)
    return handle


def mentioned(content: str, handles: set[str]) -> list[str]:
    """The roster handles `content` names with `@`, in order, once each."""
    found: list[str] = []
    for match in _MENTION.finditer(content.lower()):
        handle = match.group(1)
        if handle in handles and handle not in found:
            found.append(handle)
    return found


def with_context(content: str, *, handles: list[str], page: Page | None) -> str:
    """`content` with the lines code adds for the main agent, or unchanged
    when there are none. A decision's message (approve/reject) is never
    given one: it answers a gate, not the assistant."""
    lines = [f"Routing: hand this to member `{handle}`." for handle in handles]
    if page is not None:
        where = f"{page.title} ({page.path})" if page.title else page.path
        lines.append(f"Page: the person is looking at {where}.")
    if not lines:
        return content
    return f"{content}\n\n{CONTEXT_OPEN}\n" + "\n".join(lines) + f"\n{CONTEXT_CLOSE}"


def build_definition(
    assistant: Any, agents: list[RosterAgent], flows: list[RosterFlow]
) -> dict[str, Any]:
    """The assistant's crew flow, from its row and its resolved roster."""
    catalog: list[str] = []
    if agents:
        catalog.append("Members:")
        catalog += [f"- {a.handle}: {a.description or a.name}" for a in agents]
    if flows:
        catalog.append("Flow tools:")
        catalog += [f"- {f.name}: {f.description or 'runs this flow'}" for f in flows]
    if not catalog:
        catalog.append("No members or flow tools yet: answer with your own tools.")
    instructions = "\n\n".join(
        part
        for part in (
            BASE_INSTRUCTIONS,
            (assistant.instructions or "").strip(),
            "\n".join(catalog),
            FOLLOW_UPS_RULE,
        )
        if part
    )
    params: dict[str, Any] = {
        "instructions": instructions,
        "members": [
            {"name": a.handle, "description": a.description or a.name, "agent_id": a.id}
            for a in agents
        ],
        "member_threads": "persistent",
        "memory_mode": "long_term",
    }
    if assistant.model_profile:
        params["model_profile"] = assistant.model_profile
    if assistant.model_tier:
        params["model_tier"] = assistant.model_tier
    # Ask's own read-only tools ride beside the flow tools (`ask_tools`).
    params["overrides"] = {"tool_ids": [*(f.tool_id for f in flows), *ASK_TOOL_IDS]}
    return {
        "flow_type": "crew",
        "nodes": [{"id": "lead", "type": LEAD_NODE_TYPE, "position": [0.0, 0.0], "params": params}],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


def member_handles(definition: Any) -> set[str]:
    """The member handles of a generated crew definition (see
    `build_definition`), or none when it is not one."""
    try:
        members = definition["nodes"][0]["params"].get("members") or []
        return {str(m["name"]) for m in members}
    except (KeyError, IndexError, TypeError, AttributeError):
        return set()


def case_definition_ref(definition_ref: str, case_id: str) -> str:
    """Where an eval run against an assistant keeps the crew of a case that
    fixes its own roster (`ask.agents`), beside the run's own snapshot."""
    base = definition_ref.rsplit("/", 1)[0]
    return f"{base}/cases/{case_id}/definition.json"
