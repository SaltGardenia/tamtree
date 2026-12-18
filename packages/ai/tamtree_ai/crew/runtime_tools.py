"""The tools a crew is given besides its own: the human-input and
pipeline shims, the member filesystem, and runtime tools behind the
`input` envelope.
"""

import json
import logging
from typing import Annotated, Any

from deepagents.middleware import (
    FilesystemMiddleware,
)
from langchain.tools import InjectedState
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.types import interrupt
from pydantic import BaseModel, create_model
from pydantic.json_schema import WithJsonSchema
from tamtree_kernel.ids import uuid7
from tamtree_kernel.tools import accepts_binary_store
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import ToolLimits, ToolRuntime, ToolSpec

from tamtree_ai.crew.citations import _TurnClock
from tamtree_ai.crew.config import CrewConfig
from tamtree_ai.crew.fsbackend import ObjectStoreBackend
from tamtree_ai.crew.interrupts import _parked_tool_reply, tool_interrupt
from tamtree_ai.crew.seams import ObjectStore
from tamtree_ai.tools.builtin import (
    BUILTIN_TOOLS,
    BuiltinToolEntry,
    unavailable_note,
)
from tamtree_ai.tools.code_run import (
    CODE_RUN_ENTRYPOINT,
)
from tamtree_ai.tools.runtime import tool_call_key

_log = logging.getLogger(__name__)


def request_human_input(question: str, choices: list[str] | None = None) -> str:
    """Ask the human operator a question and wait for their reply. Use this
    when you are missing information only a human can provide. `choices`
    optionally offers a short list of options for the human to pick from
    (e.g. a yes/no or multi-choice question) — the reply is still free
    text: the human may answer with anything, not only a listed choice."""
    if choices is not None:
        # A model can send `[""]` (seen from minimax on OpenRouter): a question
        # that says "which of these" with nothing to pick. Asking it would park
        # the run on a question nobody can answer, so send it back instead.
        choices = [str(choice).strip() for choice in choices if str(choice).strip()]
        if not choices:
            return (
                "Not asked: `choices` held no options. Call request_human_input again"
                " with each option written out in `choices`, or leave `choices` out"
                " and ask an open question."
            )
    value: dict[str, Any] = {"kind": "input", "prompt": question}
    if choices is not None:
        value["choices"] = choices
    reply = interrupt(value)
    return str(reply)


def _human_input_tool() -> BaseTool:
    return StructuredTool.from_function(
        func=request_human_input,
        name="request_human_input",
        description=request_human_input.__doc__ or "",
    )


def run_pipeline(flow_id: str, input: dict[str, Any] | None = None) -> str:
    """Run a saved pipeline flow as a tool and return its result
    (pipeline-as-tool). Hand a deterministic sub-procedure — an ETL, a lookup,
    a fixed transform — to a pipeline instead of doing it step by step
    yourself. `flow_id` MUST be the UUID of a published pipeline flow in this
    workspace (never a business id like a shipment/order/ticket number).
    `input` is passed to its trigger. The engine runs the pipeline as a child
    of this run and resumes you with its output."""
    result = interrupt({"kind": "pipeline_call", "flow_id": flow_id, "input": input})
    return json.dumps(result)


def _run_pipeline_tool() -> BaseTool:
    return StructuredTool.from_function(
        func=run_pipeline,
        name="run_pipeline",
        description=run_pipeline.__doc__ or "",
    )


# -- Chat attachments ----------------------------------------------
# The server validates every upload's content type against this same allowlist
# before it mints a ref, so the harness trusts `content_type` to pick the
# model-input shape (refs-not-payloads: only the ref rode history; the
# harness fetches the bytes here, at segment build).
#: Crew economy: a tool result over this many tokens is moved to a file and
#: the agent is shown a reference. The library default, passed explicitly to
#: the lead and every member from here, so the two follow one rule and a
#: library upgrade cannot move it unseen.
TOOL_RESULT_EVICT_TOKENS = 20_000


#: Crew economy: a member's file tools, read-only. It reads back what was
#: offloaded (and what its `code_run` wrote); it does not keep files of its own.
_MEMBER_FILE_TOOLS = frozenset({"ls", "read_file", "glob", "grep"})


_MEMBER_FILESYSTEM_PROMPT = """## Files `ls`, `read_file`, `glob`, `grep`

You can read files with these tools. All file paths start with /.

- ls: list files in a directory
- read_file: read a file; use offset and limit to read a large one in parts
- glob: find files matching a pattern (e.g. "**/*.csv")
- grep: search for text within files

When a tool result is too large it is saved to a file under
`/large_tool_results/` and you are shown its path instead. Read the parts you
need with `read_file`, or search it with `grep`. Files written by `code_run`
are under `/out/`."""


def _member_filesystem(backend: ObjectStoreBackend) -> FilesystemMiddleware:
    """Crew economy: a member's large tool results move to its own scratch
    doc, with read-only tools to read them back. Same offload rule as the
    lead's (`TOOL_RESULT_EVICT_TOKENS`)."""
    middleware = FilesystemMiddleware(
        backend=backend,
        system_prompt=_MEMBER_FILESYSTEM_PROMPT,
        tool_token_limit_before_evict=TOOL_RESULT_EVICT_TOKENS,
    )
    # Eviction writes through the backend, not through a tool, so the write
    # tools can go without disabling it.
    middleware.tools = [tool for tool in middleware.tools if tool.name in _MEMBER_FILE_TOOLS]
    return middleware


class _CrewBinaryPutter:
    """`BinaryPutter`: the workspace-bound binary-write handle a
    `ToolRuntime` gets during a crew segment. Mints keys under this run's
    `ws/{workspace_id}/runs/{run_id}/binary/…` folder (writes are
    inherently tenant-scoped) — the same body as the engine's
    `_NodeExecutionContext.put_binary`. Cross-tenant *reads* of a forged
    ref are still rejected at dereference by the `WorkspaceObjectStore`."""

    def __init__(self, store: "ObjectStore", workspace_id: str, run_id: str) -> None:
        self._store = store
        self._workspace_id = workspace_id
        self._run_id = run_id

    async def put_binary(
        self, data: bytes, mime_type: str, file_name: str | None = None
    ) -> BinaryRef:
        binary_id = str(uuid7())
        # mirrors `tamtree_engine.stores.run_scratch_key`
        key = f"ws/{self._workspace_id}/runs/{self._run_id}/binary/{binary_id}"
        await self._store.put_bytes(key, data)
        return BinaryRef(
            id=binary_id,
            file_name=file_name,
            mime_type=mime_type,
            size_bytes=len(data),
            storage_key=key,
        )


def runtime_tool(
    spec: ToolSpec,
    runtime: ToolRuntime,
    *,
    run_id: str,
    workspace_id: str,
    clock: _TurnClock,
    description: str = "",
    limits: ToolLimits | None = None,
    object_store: "ObjectStore | None" = None,
    binary_sink: dict[str, BinaryRef] | None = None,
    park: bool = False,
    key_scope: str = "",
    principal: str | None = None,
) -> BaseTool:
    """A langchain tool that executes through the `ToolRuntime` —
    never directly. The idempotency key `"{run_id}:{turn}:{tool_call_id}"`
    makes replays after activity retries collapse to one execution.
    When `object_store`/`binary_sink` are wired, a tool may write
    binary output through the passed handle; the resulting refs are
    collected into `binary_sink` (namespaced by tool-call) so the segment
    can attach them to the crew's output item — refs only, never bytes.

    `park` (crew step mode S3): the call is not run here. It interrupts with
    a `tool` request (`tool_interrupt`), the workflow runs it as a `run_tool`
    activity on `tq-tool`, and the resume value is that activity's result.
    The idempotency key is minted here, at the call's own turn, and travels
    with the request.

    `key_scope`: a member stepping in its own child workflow counts its
    own turns, so its keys carry its delegation (`m:<lead turn>:<call id>:`)
    and never meet the lead's at the same turn number."""

    cites = bool(spec.config.get("cites"))

    async def _run(
        input: dict[str, Any], tool_call_id: str, history: list[dict[str, str]] | None = None
    ) -> str | ToolMessage:
        if history is not None:
            # The conversation, from the agent's own state — never from the
            # model, which could otherwise put words in the user's mouth.
            input = {**input, "history": history}
        if spec.config.get("pass_principal"):
            # Who the run acts for, from the run — whatever the model put
            # there is dropped, or it could search as somebody else.
            input = {key: value for key, value in input.items() if key != "principal"}
            if principal:
                input["principal"] = principal
        if park:
            answer = interrupt(
                tool_interrupt(
                    spec,
                    input,
                    call_id=tool_call_id,
                    idempotency_key=tool_call_key(run_id, key_scope, clock.turn, tool_call_id),
                    limits=limits or ToolLimits(),
                )
            )
            return await _parked_tool_reply(
                answer,
                tool_call_id,
                spec.id,
                object_store=object_store,
                binary_sink=binary_sink,
                citations=clock.citations if cites else None,
            )
        binary_store = (
            _CrewBinaryPutter(object_store, workspace_id, run_id)
            if object_store is not None
            else None
        )
        # The `binary_store` kwarg (contracts 1.2.0) is additive at
        # load time but not at call time — a third-party ToolRuntime still on
        # the 1.0 signature would TypeError on it. Pass it only when the
        # implementer actually accepts it (its bytes just go uncollected).
        extra = {"binary_store": binary_store} if accepts_binary_store(type(runtime)) else {}
        result = await runtime.execute(
            spec,
            input,
            workspace_id=workspace_id,
            idempotency_key=tool_call_key(run_id, key_scope, clock.turn, tool_call_id),
            limits=limits or ToolLimits(),
            **extra,
        )
        if not result.ok:
            return json.dumps({"error": result.error})
        output = result.output
        if cites and isinstance(output, dict):
            # Number the passages so the answer can cite them as `[n]`.
            output = clock.citations.number(output)
        if binary_sink is not None and result.binary:
            for name, ref in result.binary.items():
                binary_sink[f"{tool_call_id}:{name}"] = ref
        return json.dumps({"output": output, "deduplicated": result.deduplicated})

    async def _execute(
        input: dict[str, Any],
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> str | ToolMessage:
        return await _run(input, tool_call_id)

    # A tool that asks for the conversation (its spec's
    # `config.history_turns`, set by the resolver for `knowledge.search` so a
    # follow-up can be condensed) gets the agent state injected and the last
    # turns added to its input as `history`.
    history_turns = _history_turns(spec)

    async def _execute_with_history(
        input: dict[str, Any],
        tool_call_id: Annotated[str, InjectedToolCallId],
        state: Annotated[Any, InjectedState],
    ) -> str | ToolMessage:
        return await _run(input, tool_call_id, recent_turns(state, history_turns))

    return StructuredTool.from_function(
        coroutine=_execute_with_history if history_turns else _execute,
        name=spec.id,
        description=description or spec.advertised_description(),
        args_schema=_args_schema(spec, with_state=bool(history_turns)),
    )


def _envelope_specs(specs: list[ToolSpec]) -> dict[str, ToolSpec]:
    """The specs `runtime_tool` advertises behind the `input` envelope, by
    name — every one but `code_run`, which binds its own flat schema."""
    return {spec.id: spec for spec in specs if spec.entrypoint != CODE_RUN_ENTRYPOINT}


def _args_schema(spec: ToolSpec, *, with_state: bool = False) -> type[BaseModel]:
    """The `_execute` signature restated as a model, so the tool's real input
    schema (contracts 1.33.0) reaches the provider.

    Inferring the schema from the signature — what `from_function` does without
    this — can only ever produce `input: object`, because that is the shim's
    static type. The tool's actual fields live on the spec.

    `WithJsonSchema` on the *annotation* rather than `Field(json_schema_extra=)`
    is load-bearing. langchain does not send `args_schema` to the provider; it
    sends `tool_call_schema`, which it rebuilds via `_create_subset_model` to
    drop injected arguments. That rebuild copies annotations and discards field
    metadata, so a schema attached to the field is silently lost between here
    and the wire while a schema attached to the type survives.

    `tool_call_id` stays annotated as injected: it is how the idempotency key is
    built, and langchain both strips it from what the model sees and fills it in
    at call time — but only when it can find it, which is why the model is
    declared rather than passed as a plain dict (a dict `args_schema` defeats
    the injection lookup and `_execute` is then called without it)."""
    fields: dict[str, Any] = {
        "input": (Annotated[dict[str, Any], WithJsonSchema(spec.advertised_input_schema())], ...),
        "tool_call_id": (Annotated[str, InjectedToolCallId], ...),
    }
    if with_state:
        # Injected like the call id, so equally invisible to the model.
        fields["state"] = (Annotated[Any, InjectedState], ...)
    return create_model(f"ToolArgs_{spec.id.replace('-', '_')}", **fields)


async def _drop_unavailable_builtins(
    config: CrewConfig, runtime: ToolRuntime | None, workspace_id: str
) -> None:
    """Crew segment resilience: leave out every switched-on built-in that
    cannot run in this workspace (today: `web_search` with no search key), and
    tell the agent that had it why it is gone. The lead is told whenever any
    member lost one, so it doesn't brief a member to do what it can't.

    Fails open: if the check itself fails, the tools stay bound and answer
    with their own setup hint, as they did before."""
    check = getattr(runtime, "unavailable_natives", None)
    if check is None:
        return
    try:
        missing_entrypoints: dict[str, str] = await check(workspace_id)
    except Exception:  # an availability probe never fails the segment
        _log.warning("built-in availability check failed", exc_info=True)
        return
    missing = {tool.id for tool in BUILTIN_TOOLS.values() if tool.entrypoint in missing_entrypoints}
    if not missing:
        return

    def drop(entries: list[BuiltinToolEntry]) -> tuple[list[BuiltinToolEntry], list[str]]:
        kept = [entry for entry in entries if entry.id not in missing]
        lost: list[str] = list(dict.fromkeys(entry.id for entry in entries if entry.id in missing))
        return kept, lost

    def notes(lost: list[str]) -> str:
        return "\n\n".join(unavailable_note(tool_id) for tool_id in lost)

    crew_lost: list[str] = []
    for member in config.members:
        member.builtin_tools, lost = drop(member.builtin_tools)
        if lost:
            member.instructions = (
                f"{member.instructions or f'You are {member.name}.'}\n\n{notes(lost)}"
            )
            crew_lost.extend(lost)
    config.builtin_tools, lead_lost = drop(config.builtin_tools)
    lead_lost = list(dict.fromkeys([*lead_lost, *crew_lost]))
    if lead_lost:
        config.instructions = f"{config.instructions}\n\n{notes(lead_lost)}"


#: The most turns a tool may ask for; a condense prompt needs a few, not a log.
MAX_HISTORY_TURNS = 20


def _history_turns(spec: ToolSpec) -> int:
    value = spec.config.get("history_turns") if isinstance(spec.config, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return 0
    return min(value, MAX_HISTORY_TURNS)


def recent_turns(state: Any, limit: int) -> list[dict[str, str]]:
    """The last `limit` user and assistant turns with text, oldest first.

    Tool calls and tool results are not turns: an assistant message that calls
    a tool — including the one making this call, whatever it says alongside —
    is an action rather than an answer, and a tool's output is the tool's, not
    the conversation's."""
    messages = (
        state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
    )
    turns: list[dict[str, str]] = []
    for message in messages or []:
        role = {"human": "user", "ai": "assistant"}.get(str(getattr(message, "type", "")))
        if role is None or getattr(message, "tool_calls", None):
            continue
        text = _message_text(getattr(message, "content", ""))
        if text:
            turns.append({"role": role, "text": text})
    return turns[-limit:] if limit > 0 else []


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return " ".join(p.strip() for p in parts if p.strip())
    return ""
