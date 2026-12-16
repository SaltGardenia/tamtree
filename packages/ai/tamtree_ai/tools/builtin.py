"""First-party built-in tools an agent or crew member switches on by id.

A built-in is not a catalog row. Like the synthetic `knowledge_search`
attachment (`agentresolver._knowledge_tool_spec`), its `ToolSpec` is built at
graph-build time from what the version or member has switched on, so turning
one off takes effect on the next run with nothing to clean up. What is stored
is only `{id, allow_autonomous}` per enabled tool (`agent_versions.builtin_tools`,
or a member's `builtin_tools` param).

This module is the registry: the ids, what the model is told, and the policy
flags. The runtimes live server-side (`tamtree_server.builtin_tools`), keyed by
`entrypoint` in `native_runtimes`, because they need the egress-pinned HTTP
client and settings this package does not own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from tamtree_kernel.builtin_tools import (
    BUILTIN_TOOL_IDS,
    DEFAULT_BUILTIN_TOOLS,
    BuiltinToolEntry,
    BuiltinToolId,
)
from tamtree_plugin_sdk.tools import ToolSpec

__all__ = [
    "BUILTIN_TOOLS",
    "DEFAULT_BUILTIN_TOOLS",
    "BuiltinTool",
    "BuiltinToolEntry",
    "BuiltinToolId",
    "builtin_tool_specs",
    "unavailable_note",
    "with_builtin_tools",
]


@dataclass(frozen=True)
class BuiltinTool:
    """One built-in: its id (also the name the model calls it by, so it stays
    in the `[A-Za-z0-9_-]` alphabet every provider accepts), the native
    `entrypoint` its runtime is registered under, and its policy flags."""

    id: str
    entrypoint: str
    description: str
    input_schema: dict[str, Any]
    side_effecting: bool = False
    untrusted_source: bool = False
    # Contracts 2.15.0: its arguments leave the workspace.
    egress: bool = False
    # Contracts 2.13.0: a read-only built-in is safe to call again.
    retry: Literal["idempotent", "side_effect"] = "side_effect"


_URL = {"type": "string", "description": "The absolute http(s) URL."}

BUILTIN_TOOLS: dict[str, BuiltinTool] = {
    tool.id: tool
    for tool in (
        BuiltinTool(
            id="web_fetch",
            entrypoint="builtin.web_fetch",
            description=(
                "Fetch a web page with GET and return its readable text, with the"
                " page title and status. Use it to read a page you have a URL for."
            ),
            input_schema={
                "type": "object",
                "properties": {"url": _URL},
                "required": ["url"],
            },
            untrusted_source=True,
            egress=True,
            retry="idempotent",
        ),
        BuiltinTool(
            id="http_request",
            entrypoint="builtin.http_request",
            description=(
                "Send an HTTP request (any method) and return the status, headers"
                " and body. It can change things outside Tamtree, so it may need"
                " approval. No stored credentials are attached."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "method": {
                        "type": "string",
                        "enum": ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
                    },
                    "url": _URL,
                    "headers": {"type": "object", "additionalProperties": {"type": "string"}},
                    "json": {"description": "A JSON body. Sets Content-Type for you."},
                    "body": {"type": "string", "description": "A raw text body."},
                },
                "required": ["method", "url"],
            },
            side_effecting=True,
            untrusted_source=True,
            egress=True,
        ),
        BuiltinTool(
            id="web_search",
            entrypoint="builtin.web_search",
            description=(
                "Search the web and return the top results, each with a title, URL"
                " and snippet. Follow up with web_fetch to read a result in full."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to search for."},
                    "k": {"type": "integer", "description": "How many results. Defaults to 5."},
                },
                "required": ["query"],
            },
            untrusted_source=True,
            egress=True,
            retry="idempotent",
        ),
        BuiltinTool(
            id="code_run",
            # No native runtime: the harness binds `code_run.code_run_tool`,
            # which parks the segment so the engine runs the code.
            entrypoint="builtin.code_run",
            description=(
                "Run a short Python program in a sandbox and return what it printed"
                " and the value it assigned to `result`. Use it for exact arithmetic,"
                " reshaping data or parsing a file, not for anything you can answer"
                " directly. No network, no package installs, standard-library imports"
                " only. `data` is bound as a variable; the scratch files you name in"
                " `files` are in the working folder, and files written to ./out/ are"
                " saved back to the scratch files."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "The Python program."},
                    "data": {"description": "JSON your code reads as `data`."},
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Scratch file paths to copy into the folder.",
                    },
                },
                "required": ["code"],
            },
            # So the approval gates see it; whether one asks depends on the
            # entry's `approval` mode (`builtin_tool_specs`).
            side_effecting=True,
        ),
        BuiltinTool(
            id="current_datetime",
            entrypoint="builtin.current_datetime",
            description=(
                "Return the current date and time, in UTC or in the IANA timezone"
                " you name (for example Europe/London)."
            ),
            input_schema={
                "type": "object",
                "properties": {"timezone": {"type": "string"}},
            },
            retry="idempotent",
        ),
    )
}

# The stored ids and entry shape live in the kernel (the API needs them at
# boot); this registry must describe exactly those ids.
assert set(BUILTIN_TOOLS) == BUILTIN_TOOL_IDS


def builtin_tool_specs(entries: list[BuiltinToolEntry]) -> list[ToolSpec]:
    """One native `ToolSpec` per switched-on built-in, in the given order; a
    repeated id binds once (binding a tool twice makes call routing ambiguous)."""
    specs: list[ToolSpec] = []
    seen: set[str] = set()
    for entry in entries:
        if entry.id in seen:
            continue
        seen.add(entry.id)
        tool = BUILTIN_TOOLS[entry.id]
        allow_autonomous = entry.allow_autonomous
        if entry.id == "code_run":
            # `never` is the opt-out every gate already honours; the
            # other two modes are gated (`always` by its own gate, see
            # `code_run.always_gate`).
            allow_autonomous = entry.code_run_approval == "never"
        specs.append(
            ToolSpec(
                id=tool.id,
                kind="native",
                entrypoint=tool.entrypoint,
                side_effecting=tool.side_effecting,
                untrusted_source=tool.untrusted_source,
                egress=tool.egress,
                retry=tool.retry,
                allow_autonomous=allow_autonomous,
                description=tool.description,
                input_schema=tool.input_schema,
            )
        )
    return specs


def with_builtin_tools(tools: list[ToolSpec], entries: list[BuiltinToolEntry]) -> list[ToolSpec]:
    """`tools` plus the built-ins' specs: the list the harness binds and gates.
    A built-in whose id a catalog spec already uses is skipped, never doubled."""
    taken = {spec.id for spec in tools}
    return [*tools, *(spec for spec in builtin_tool_specs(entries) if spec.id not in taken)]


# Crew segment resilience: what an agent is told when a built-in it has
# switched on is left out because it cannot run here. Without it, a model
# whose search tool kept failing improvised one by scraping search engines.
_UNAVAILABLE_NOTES = {
    "web_search": (
        "Web search is not set up in this workspace, so you have no web_search"
        " tool. Do not search the web another way, such as fetching search-engine"
        " pages with web_fetch. Work from what you have, and say what you could"
        " not look up."
    ),
    # Crew economy: a default agent where code cannot run (no runtime on
    # this deployment, or the workspace has not allowed it).
    "code_run": (
        "Running code is not available in this workspace, so you have no code_run"
        " tool. Work things out without it, and say where an exact calculation"
        " would have helped."
    ),
}


def unavailable_note(tool_id: str) -> str:
    """The prompt line for a switched-on built-in that was left out."""
    return _UNAVAILABLE_NOTES.get(
        tool_id, f"The {tool_id} tool is not available in this workspace, so you don't have it."
    )
