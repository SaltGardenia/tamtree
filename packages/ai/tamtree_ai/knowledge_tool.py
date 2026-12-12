"""The synthetic `knowledge_search` attachment an agent with knowledge bases
gets, and the line its instructions gain (D-K10).

Built here, in the AI layer, rather than in the server's agent resolver, so the
harness can build it too. The resolver still bakes both into a resolved
agent's `tools` and `instructions`, and also returns the bases themselves as
`knowledge_bases`. A crew's overrides can then replace `tools` (`tools: []`, a
`tool_ids` list) or `instructions` without taking the knowledge away: the
harness re-applies both with `with_knowledge` after every override, and
`with_knowledge` is idempotent, so the baked copy and the re-applied one are
the same single tool and the same single line (knowledge indexing 1.8).
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "KNOWLEDGE_ENTRYPOINT",
    "KNOWLEDGE_HISTORY_TURNS",
    "KNOWLEDGE_TOOL_ID",
    "knowledge_addendum",
    "knowledge_tool_spec",
    "with_knowledge",
]


# The synthetic attachment's `ToolSpec.id`, which is also the name the model
# calls it by (`runtime_tool` binds `name=spec.id`). A stable slug rather than a
# uuid because there is no catalog row behind it — and it must stay in the
# `[A-Za-z0-9_-]` alphabet every provider accepts, which is why it is not simply
# the entrypoint `knowledge.search`.
KNOWLEDGE_TOOL_ID = "knowledge_search"
KNOWLEDGE_ENTRYPOINT = "knowledge.search"
#: E1: turns of the conversation the knowledge tool reads, for `condense`.
KNOWLEDGE_HISTORY_TURNS = 6


def knowledge_tool_spec(bases: list[dict[str, str]]) -> dict[str, Any]:
    """The synthetic `knowledge.search` attachment for an agent with knowledge
    bases (D-K10).

    Synthetic because there is nothing to attach: `agent_knowledge` names bases,
    not tools, and the runtime it dispatches to is managed rather than
    catalogued. Rather than seed a `tools` row per workspace and hope it stays,
    the resolver builds the spec at graph-build time from what the version
    actually has attached — so detaching a base takes effect on the next run
    with no cleanup anywhere.

    `config.kb_ids` is the allowlist the runtime enforces; `config.kbs` carries
    the names, which is what makes the refusal message and the instructions
    addendum readable. Neither is per-call `input`, deliberately: the model
    supplies that, so an allowlist there would be one the model can rewrite.

    knowledge-plugins E1: `kb_ids` (an array of the attached ids, all of them
    when left out) replaced the single `kb_id` enum, so one call can search
    several bases as one ranked list; the runtime still accepts `kb_id`.

    Contracts 1.33.0: the spec now also declares what it takes. `kb_id` and
    `query` are what `KnowledgeSearchRuntime` requires and refuses without, and
    until this existed the only place a model could learn either name was the
    instructions addendum — a sentence it had to reverse-engineer an argument
    shape from. The `kb_id` enum is the same allowlist restated where the model
    can see it, so it picks a legal base instead of being refused for guessing
    one; the runtime still enforces it, because a schema is a hint and the gate
    has to hold against a model that ignores it. `mode`, `threshold` and the
    other retrieval knobs are deliberately left off: each falls back to the
    base's own configuration, which is a better default than a model's guess,
    and naming them would invite it to guess."""
    kb_ids = [base["id"] for base in bases]
    return {
        "id": KNOWLEDGE_TOOL_ID,
        "kind": "native",
        "side_effecting": False,
        "endpoint": None,
        "entrypoint": KNOWLEDGE_ENTRYPOINT,
        "mcp_server_id": None,
        # E1: `history_turns` asks the harness for the last turns of the
        # conversation, so a follow-up ("and the second one?") can be condensed
        # into a question that searches well.
        # E2: `cites` asks the harness to number the passages this tool returns
        # and resolve the answer's `[n]` markers against them.
        "config": {
            "kb_ids": kb_ids,
            "kbs": bases,
            "history_turns": KNOWLEDGE_HISTORY_TURNS,
            "cites": True,
            # G2: the run's end user, for restricted bases.
            "pass_principal": True,
            # 5.8: the agent's own model profile, so results are packed to
            # the window of the model that will read them.
            "pass_budget_profile": True,
        },
        "description": (
            "Search the attached knowledge bases and return the matching passages,"
            " each with its document id, metadata and citation so you can cite it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to search for, in natural language.",
                },
                "kb_ids": {
                    "type": "array",
                    "items": {"type": "string", "enum": kb_ids},
                    "description": (
                        "Which attached knowledge bases to search. Leave it out to search"
                        " all of them."
                    ),
                },
                "k": {
                    "type": "integer",
                    "description": "How many passages to return. Defaults to the base's setting.",
                },
            },
            "required": ["query"],
        },
    }


def knowledge_addendum(bases: list[dict[str, str]]) -> str:
    """One line appended to the agent's instructions naming what it can search.

    A line, not the chunks: the point of retrieval is that the agent fetches
    what it needs when it needs it, and stuffing every attached base into the
    prompt would be the thing RAG exists to avoid. What the model cannot infer
    on its own is which base to *pick*: since contracts 1.33.0 the tool's schema
    enumerates the legal ids, but an id is not a subject, and choosing between
    two bases needs their names. So that is exactly what this says and all it
    says — the pairing of id to name, and nothing about the shape of the call,
    which the schema now carries."""
    # 5.8: a base's description says what is in it, which is what choosing
    # between two of them needs; a name alone often does not.
    listed = ", ".join(
        f"{base['name']} ({base['id']})"
        + (
            f" — {base['description'].strip()}"
            if str(base.get("description") or "").strip()
            else ""
        )
        for base in bases
    )
    return (
        f"You can search these knowledge bases with the {KNOWLEDGE_TOOL_ID} tool: {listed}."
        " Leave kb_ids out to search all of them at once. Each passage it returns has a"
        " number n; when you use a passage, cite it as [n] right after what it supports."
    )


def with_knowledge(
    tools: list[dict[str, Any]], instructions: str, bases: list[dict[str, str]]
) -> tuple[list[dict[str, Any]], str]:
    """`tools` and `instructions` with the knowledge tool and its line applied
    for `bases`, exactly once. No bases: both unchanged.

    The tool is keyed on `KNOWLEDGE_TOOL_ID`: any copy already there is replaced
    by a fresh one, so its allowlist is always the agent's bases and never
    whatever an override carried. The line is keyed on its own text, so applying
    twice leaves one."""
    if not bases:
        return tools, instructions
    spec = knowledge_tool_spec(bases)
    kept = [tool for tool in tools if tool.get("id") != KNOWLEDGE_TOOL_ID]
    line = knowledge_addendum(bases)
    if line not in instructions:
        # Appended rather than prepended: the author's own instructions stay the
        # first thing the model reads, and this is a capability note.
        instructions = f"{instructions.rstrip()}\n\n{line}".lstrip()
    return [*kept, spec], instructions
