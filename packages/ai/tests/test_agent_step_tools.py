"""Phase 3: the Agent step's bounded tool loop (D2).

Scripting note. The `fake` provider is LiteLLM `mock_response` with a fixed
string — it cannot emit tool calls — and `ScriptedToolModel` is langchain-side,
off-limits to `nodes.py` (§20.2). So the loop's single model call is a
module-level seam, `nodes._agent_completion`, and these tests script a sequence
of streamed replies through it. One test keeps the real Router in the picture
for the tools-attached-but-unused path.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from tamtree_ai import nodes as ai_nodes
from tamtree_ai.nodes import AgentStepNode
from tamtree_kernel.errors import TamtreeRunError
from tamtree_kernel.events import ActEvent, ObserveEvent
from tamtree_kernel.testing import FakeRunContext
from tamtree_plugin_sdk import Item
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

READ_TOOL = {"id": "tool-read", "kind": "native", "side_effecting": False}
WRITE_TOOL = {"id": "tool-write", "kind": "native", "side_effecting": True}
#: SEC-F3/§6.8: side-effecting, but its attachment carries the per-tool
#: opt-out, so a pipeline step may run it without an approval seam.
AUTONOMOUS_TOOL = {
    "id": "tool-auto",
    "kind": "native",
    "side_effecting": True,
    "allow_autonomous": True,
}
#: An `mcp_external` tool as `mcp_sync` stores it -- the server's own
#: description and `inputSchema`, which is what the model must be shown.
EMAIL_SCHEMA = {
    "type": "object",
    "properties": {"to": {"type": "string"}, "subject": {"type": "string"}},
    "required": ["to", "subject"],
}
DESCRIBED_TOOL = {
    "id": "tool-email",
    "kind": "mcp_external",
    "side_effecting": False,
    "description": "Send an email through Resend.",
    "input_schema": EMAIL_SCHEMA,
}


def _fake_profile(name: str = "fake default") -> dict[str, Any]:
    return {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": name,
        "provider": "fake",
        "model": "fakemodel",
        "params": {},
        "api_key": None,
        "is_default": True,
    }


def _agent(**overrides: Any) -> dict[str, Any]:
    return {
        "instructions": "Answer using your tools.",
        "model_profile": None,
        "model_tier": None,
        "persona": "",
        "policies": [],
        "allow_general_subagents": False,
        "memory_mode": "off",
        "skills": [],
        "tools": [],
    } | overrides


class RecordingToolRuntime:
    """A §17.6 runtime that records what it was asked to run. `results` scripts
    the replies in order; the default is one successful read."""

    def __init__(self, results: list[ToolResult] | None = None) -> None:
        self.calls: list[tuple[ToolSpec, dict[str, Any]]] = []
        self._results = list(results or [])

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        self.calls.append((tool, input))
        if self._results:
            return self._results.pop(0)
        return ToolResult(ok=True, output={"rows": 2}, error=None, duration_ms=1)


def _content(text: str, *, tokens_in: int = 5, tokens_out: int = 1) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=None))],
        usage=SimpleNamespace(prompt_tokens=tokens_in, completion_tokens=tokens_out),
    )


def _call_fragment(*, index: int = 0, call_id: str = "", name: str = "", args: str = "") -> Any:
    """One streamed tool-call fragment — a provider sends id/name once and the
    arguments in pieces, which is exactly what the accumulator must survive."""
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            index=index,
                            id=call_id or None,
                            function=SimpleNamespace(name=name or None, arguments=args or None),
                        )
                    ],
                )
            )
        ],
        usage=SimpleNamespace(prompt_tokens=9, completion_tokens=3),
    )


class Script:
    """Replaces `_agent_completion`, replaying one prepared turn per call and
    recording the `tools` each was offered."""

    def __init__(self, turns: list[list[Any]]) -> None:
        self._turns = list(turns)
        self.offered: list[list[dict[str, Any]]] = []
        self.messages: list[list[Any]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> "Script":
        async def _completion(
            router: Any, *, profile: Any, messages: list[Any], tools: list[dict[str, Any]]
        ) -> Any:
            self.offered.append(tools)
            self.messages.append([dict(message) for message in messages])
            chunks = self._turns.pop(0)

            async def stream() -> Any:
                for chunk in chunks:
                    yield chunk

            return stream()

        monkeypatch.setattr(ai_nodes, "_agent_completion", _completion)
        return self


def _ctx(
    *,
    tools: list[dict[str, Any]] | None = None,
    tool_runtime: Any = None,
    params: dict[str, Any] | None = None,
    model_profile: str | None = None,
) -> FakeRunContext:
    profile = _fake_profile()
    return FakeRunContext(
        params={"agent_id": "a1", "prompt": "What is in the knowledge base?", **(params or {})},
        inputs={"main": [Item()]},
        model_profiles={profile["name"]: profile},
        agents={"a1": _agent(tools=tools or [], model_profile=model_profile)},
        tool_runtime=tool_runtime,
    )


async def test_advertised_function_mirrors_the_crew_shim() -> None:
    """A spec carrying neither description nor schema -- every `native` tool,
    and any plugin built against contracts < 1.33.0 -- is advertised exactly as
    it was before the catalog columns existed: `name=spec.id`, the generic
    description, and one open `input` dict. The crew shim falls back through the
    same two accessors, so the same tool cannot look different under a crew and
    under a step."""
    advertised = ai_nodes._advertise(ToolSpec.model_validate(READ_TOOL))
    assert advertised == {
        "type": "function",
        "function": {
            "name": "tool-read",
            "description": "Execute the tool-read tool.",
            "parameters": {
                "type": "object",
                "properties": {"input": {"type": "object", "additionalProperties": True}},
                "required": ["input"],
            },
        },
    }


async def test_advertised_function_carries_the_catalog_description_and_schema() -> None:
    """Contracts 1.33.0, and the reason for it: the catalog has synced every MCP
    tool's description and JSON Schema since servers shipped, but the step
    offered `input: object` with no fields named. A tool with a required
    argument was uncallable -- the model guessed, the server rejected the call
    on validation. The schema now rides inside the `input` envelope, so the
    field names reach the model without changing what `_tool_arguments` unpacks."""
    advertised = ai_nodes._advertise(ToolSpec.model_validate(DESCRIBED_TOOL))
    assert advertised["function"]["description"] == "Send an email through Resend."
    assert advertised["function"]["parameters"] == {
        "type": "object",
        "properties": {"input": EMAIL_SCHEMA},
        "required": ["input"],
    }


async def test_tool_call_executes_and_its_result_reaches_the_next_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole loop: the model asks, the tool runs through §17.6, the result
    is fed back as the shim serializes it, and the model answers with it."""
    script = Script(
        [
            [
                _call_fragment(call_id="c1", name="tool-read", args='{"input": {"q": '),
                _call_fragment(args='"invoices"}}'),
            ],
            [_content("There are 2 rows.")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    outputs = await AgentStepNode().execute(ctx)

    # The reassembled arguments were unwrapped out of the advertised envelope.
    assert runtime.calls == [(ToolSpec.model_validate(READ_TOOL), {"q": "invoices"})]
    # Turn 2 saw the assistant's tool call and the tool's reply, serialized
    # exactly as `harness.runtime_tool` serializes it.
    assistant, tool_message = script.messages[1][2:]
    assert assistant["tool_calls"][0]["function"] == {
        "name": "tool-read",
        "arguments": '{"input": {"q": "invoices"}}',
    }
    assert tool_message == {
        "role": "tool",
        "tool_call_id": "c1",
        "content": '{"output": {"rows": 2}, "deduplicated": false}',
    }

    [item] = outputs["main"]
    assert item.json_["text"] == "There are 2 rows."
    # Every turn is real spend: both reach the ledger, and the output carries
    # the total rather than the last turn's.
    assert ctx.usage == [
        {
            "tokens_in": 9,
            "tokens_out": 3,
            "provider": "fake",
            "model": "fakemodel",
            "cost_usd": None,
        },
        {
            "tokens_in": 5,
            "tokens_out": 1,
            "provider": "fake",
            "model": "fakemodel",
            "cost_usd": None,
        },
    ]
    assert item.json_["usage"] == {"tokens_in": 14, "tokens_out": 4}


async def test_tool_activity_is_observable_on_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A step's tool activity shows on the run detail like a crew turn does."""
    Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args='{"input": {}}')],
            [_content("done")],
        ]
    ).install(monkeypatch)
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=RecordingToolRuntime())

    await AgentStepNode().execute(ctx)

    [act] = [event for event in ctx.events if isinstance(event, ActEvent)]
    [observe] = [event for event in ctx.events if isinstance(event, ObserveEvent)]
    assert (act.act_type, act.target, act.iteration) == ("tool", "tool-read", 1)
    assert observe.summary == '{"output": {"rows": 2}, "deduplicated": false}'


async def test_budget_exhaustion_forces_a_tool_less_final_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The budget is a floor on tool calls, not a ceiling on turns: once spent,
    the next call goes out with no tools, so the model must answer instead of
    asking again (WS4's degrade-to-an-answer, never hang)."""
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args='{"input": {}}')],
            [_content("answering without another lookup")],
        ]
    ).install(monkeypatch)
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=RecordingToolRuntime(), params={"max_tool_calls": 1})

    outputs = await AgentStepNode().execute(ctx)

    assert [len(offer) for offer in script.offered] == [1, 0]
    assert outputs["main"][0].json_["text"] == "answering without another lookup"


async def test_a_gated_side_effecting_tool_fails_the_step_before_any_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2. A side-effecting tool *without* `allow_autonomous` still needs the
    §6.8 approval gate, and a step has no seam to park on. Refused, not silently
    dropped: the author attached a capability, and running without it would
    misrepresent the agent. Before the first call, so the failure costs no
    tokens — and the message names the switch that would fix it."""
    script = Script([[_content("never reached")]]).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL, WRITE_TOOL], tool_runtime=runtime)

    with pytest.raises(ValueError) as caught:
        await AgentStepNode().execute(ctx)

    assert "tool tool-write changes things outside this run and needs approval" in str(caught.value)
    assert "Runs without asking" in str(caught.value)
    assert script.offered == []  # no model call
    assert runtime.calls == []
    assert ctx.usage == []


async def test_an_autonomous_side_effecting_tool_is_offered_and_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The point of the change: `allow_autonomous` is the author's explicit,
    per-tool, audit-logged statement that this tool may act unattended, and the
    crew harness already honors it (`_approval_gate`). A step honors the same
    flag, so the switch means one thing wherever the agent runs."""
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-auto", args='{"input": {"to": "a@b.c"}}')],
            [_content("Sent.")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[AUTONOMOUS_TOOL], tool_runtime=runtime)

    outputs = await AgentStepNode().execute(ctx)

    assert [call["function"]["name"] for call in script.offered[0]] == ["tool-auto"]
    ((spec, sent),) = runtime.calls
    assert spec.id == "tool-auto"
    assert sent == {"to": "a@b.c"}
    assert outputs["main"][0].json_["text"] == "Sent."


async def test_an_autonomous_tool_does_not_excuse_a_gated_one_beside_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The partition is per tool, not per agent: one opted-out tool must not
    smuggle its gated neighbour into the step."""
    script = Script([[_content("never reached")]]).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[AUTONOMOUS_TOOL, WRITE_TOOL], tool_runtime=runtime)

    with pytest.raises(ValueError) as caught:
        await AgentStepNode().execute(ctx)

    assert "tool tool-write" in str(caught.value)
    assert "tool-auto" not in str(caught.value)
    assert script.offered == []


async def test_dry_run_previews_even_when_a_gated_tool_would_refuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preview sits ahead of the D2 refusal deliberately. An author wiring
    data into a step should not have to finish configuring the agent's tools to
    see what the step is being handed — nothing runs, so nothing needs gating.
    The refusal still lands the moment the toggle goes off (test above)."""
    script = Script([[_content("never reached")]]).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL, WRITE_TOOL], tool_runtime=runtime, params={"dry_run": True})

    outputs = await AgentStepNode().execute(ctx)

    assert outputs["main"][0].json_["text"] == "What is in the knowledge base?"
    assert outputs["main"][0].json_["dry_run"] is True
    assert script.offered == []  # no model call
    assert runtime.calls == []
    assert ctx.usage == []


async def test_a_published_step_reads_the_agent_version_it_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CE19: Publish stamps `agent_version_id`; the step asks for that version."""
    Script([[_content("never reached")]]).install(monkeypatch)
    pinned = _ctx(params={"dry_run": True, "agent_version_id": "v3"})
    await AgentStepNode().execute(pinned)
    assert pinned.agent_calls == [("a1", "v3")]

    draft = _ctx(params={"dry_run": True})
    await AgentStepNode().execute(draft)
    assert draft.agent_calls == [("a1", None)]


async def test_a_failing_tool_is_fed_back_as_an_error_the_model_can_react_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """§17.6 reports a tool that ran and failed as `ok=False`, not an exception.
    The model is better placed than the engine to recover, so the step lives."""
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args='{"input": {}}')],
            [_content("I could not look that up.")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime(
        [ToolResult(ok=False, output=None, error="upstream timed out", duration_ms=3)]
    )
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    outputs = await AgentStepNode().execute(ctx)

    assert script.messages[1][3]["content"] == '{"error": "upstream timed out"}'
    assert outputs["main"][0].json_["text"] == "I could not look that up."


async def test_a_tool_the_model_invented_is_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-imaginary", args='{"input": {}}')],
            [_content("sorry")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    await AgentStepNode().execute(ctx)

    assert "no tool 'tool-imaginary' is attached" in script.messages[1][3]["content"]
    assert runtime.calls == []


async def test_malformed_tool_arguments_are_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args="{not json")],
            [_content("sorry")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    await AgentStepNode().execute(ctx)

    assert "could not read the tool arguments" in script.messages[1][3]["content"]
    assert runtime.calls == []


async def test_flat_arguments_are_accepted_when_a_provider_ignores_the_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The advertised schema wraps the payload in `input`, but a provider that
    sends it flat still gets through to the runtime's open dict."""
    Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args='{"q": "invoices"}')],
            [_content("ok")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    await AgentStepNode().execute(ctx)

    assert runtime.calls[0][1] == {"q": "invoices"}


async def test_a_bare_string_for_a_one_field_tool_is_repaired_like_the_crew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool-call arguments O1: the step path shares the crew's repair
    (`tool_envelope.normalize_envelope`). A bare string for a one-field tool is
    wrapped into that field, a leaked `url>` prefix stripped, rather than
    reaching the runtime as `{"input": "…"}`."""
    fetch = {
        "id": "tool-fetch",
        "kind": "native",
        "side_effecting": False,
        "input_schema": {
            "type": "object",
            "properties": {"url": {"type": "string"}},
            "required": ["url"],
        },
    }
    Script(
        [
            [
                _call_fragment(
                    call_id="c1", name="tool-fetch", args='{"input": "url> https://example.com"}'
                )
            ],
            [_content("ok")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[fetch], tool_runtime=runtime)

    await AgentStepNode().execute(ctx)

    assert runtime.calls[0][1] == {"url": "https://example.com"}


async def test_tools_attached_but_unused_exits_on_the_first_turn() -> None:
    """The real Router with the fake provider's `mock_response` — no seam
    scripting. The model answers directly, so the loop never runs a tool."""
    runtime = RecordingToolRuntime()
    ctx = _ctx(tools=[READ_TOOL], tool_runtime=runtime)

    outputs = await AgentStepNode().execute(ctx)

    assert outputs["main"][0].json_["text"] == "FakeModel reply"
    assert runtime.calls == []


async def test_an_agent_with_no_tools_advertises_none() -> None:
    """The Phase 2 path is unchanged: no tools attached, no `tools` on the
    call, and a worker with no tool runtime wired still runs the step."""
    ctx = _ctx(tools=[], tool_runtime=None)

    outputs = await AgentStepNode().execute(ctx)

    assert outputs["main"][0].json_["text"] == "FakeModel reply"


# -- CE14: structured output -----------------------------------------------------

ORDER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"order": {"type": "integer"}, "status": {"type": "string"}},
    "required": ["order", "status"],
}


def _answer_turn(args: str, *, call_id: str = "a1") -> list[Any]:
    return [_call_fragment(call_id=call_id, name="final_answer", args=args)]


async def test_structured_answer_is_the_output_item(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script([_answer_turn('{"order": 4021, "status": "shipped"}')]).install(monkeypatch)
    ctx = _ctx(params={"output_schema": ORDER_SCHEMA})

    outputs = await AgentStepNode().execute(ctx)

    assert [item.json_ for item in outputs["main"]] == [{"order": 4021, "status": "shipped"}]
    offered = [tool["function"]["name"] for tool in script.offered[0]]
    assert offered == ["final_answer"]
    assert script.offered[0][0]["function"]["parameters"] == ORDER_SCHEMA


async def test_structured_answer_stays_on_offer_after_the_tool_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = Script(
        [
            [_call_fragment(call_id="c1", name="tool-read", args='{"input": {}}')],
            _answer_turn('{"order": 1, "status": "ok"}'),
        ]
    ).install(monkeypatch)
    ctx = _ctx(
        tools=[READ_TOOL],
        tool_runtime=RecordingToolRuntime(),
        params={"output_schema": ORDER_SCHEMA, "max_tool_calls": 1},
    )

    outputs = await AgentStepNode().execute(ctx)

    assert outputs["main"][0].json_ == {"order": 1, "status": "ok"}
    assert [tool["function"]["name"] for tool in script.offered[1]] == ["final_answer"]


async def test_structured_mismatch_is_corrected_once(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script(
        [
            _answer_turn('{"order": "4021"}', call_id="a1"),
            _answer_turn('{"order": 4021, "status": "shipped"}', call_id="a2"),
        ]
    ).install(monkeypatch)
    ctx = _ctx(params={"output_schema": ORDER_SCHEMA})

    outputs = await AgentStepNode().execute(ctx)

    assert outputs["main"][0].json_ == {"order": 4021, "status": "shipped"}
    told = script.messages[1][-1]
    assert told["role"] == "tool" and told["tool_call_id"] == "a1"
    assert "order: '4021' is not of type 'integer'" in told["content"]


async def test_structured_second_mismatch_fails_the_step(monkeypatch: pytest.MonkeyPatch) -> None:
    Script(
        [
            [_content("It shipped.")],
            _answer_turn('{"status": "shipped"}'),
        ]
    ).install(monkeypatch)
    ctx = _ctx(params={"output_schema": ORDER_SCHEMA})

    with pytest.raises(TamtreeRunError) as raised:
        await AgentStepNode().execute(ctx)
    assert raised.value.error.code == "workflow.output_schema_mismatch"
    assert "'order' is a required property" in raised.value.error.message


async def test_no_schema_keeps_the_text_item(monkeypatch: pytest.MonkeyPatch) -> None:
    script = Script([[_content("There are 2 rows.")]]).install(monkeypatch)

    outputs = await AgentStepNode().execute(_ctx())

    assert outputs["main"][0].json_["text"] == "There are 2 rows."
    assert script.offered[0] == []


KNOWLEDGE_TOOL = {
    "id": "knowledge_search",
    "kind": "native",
    "side_effecting": False,
    "config": {"cites": True},
}


async def test_knowledge_passages_are_numbered_and_the_reply_cites_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.4: the step numbers a citing tool's passages as the crew harness
    does, and the reply's [n] come back as `citations` on the output; a
    number the model was never shown resolves to nothing."""
    script = Script(
        [
            [
                _call_fragment(
                    call_id="c1", name="knowledge_search", args='{"input": {"query": "leave"}}'
                )
            ],
            [_content("Leave is 25 days [1]. Also [7].")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime(
        [
            ToolResult(
                ok=True,
                output={
                    "chunks": [
                        {"id": "c-leave", "document_id": "d1", "text": "Leave is 25 days."},
                        {"id": "c-other", "document_id": "d2", "text": "Expenses in 30 days."},
                    ]
                },
                error=None,
                duration_ms=1,
            )
        ]
    )
    ctx = _ctx(tools=[KNOWLEDGE_TOOL], tool_runtime=runtime)

    [item] = (await AgentStepNode().execute(ctx))["main"]

    tool_message = script.messages[1][-1]
    assert '"n": 1' in tool_message["content"] and '"n": 2' in tool_message["content"]
    [citation] = item.json_["citations"]
    assert (citation["n"], citation["chunk_id"], citation["document_id"]) == (1, "c-leave", "d1")


async def test_a_reply_that_cites_nothing_carries_no_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Script([[_content("No tools needed.")]]).install(monkeypatch)
    ctx = _ctx(tools=[KNOWLEDGE_TOOL], tool_runtime=RecordingToolRuntime())
    [item] = (await AgentStepNode().execute(ctx))["main"]
    assert "citations" not in item.json_


async def test_the_knowledge_tool_packs_for_the_agents_own_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.8: the step passes its agent's model profile as `budget_profile`,
    and a value the model put in the arguments is not the one that goes."""
    Script(
        [
            [
                _call_fragment(
                    call_id="c1",
                    name="knowledge_search",
                    args='{"input": {"query": "leave", "budget_profile": "huge-window"}}',
                )
            ],
            [_content("Done.")],
        ]
    ).install(monkeypatch)
    runtime = RecordingToolRuntime()
    tool = {**KNOWLEDGE_TOOL, "config": {"cites": True, "pass_budget_profile": True}}
    ctx = _ctx(tools=[tool], tool_runtime=runtime, model_profile="fake default")

    await AgentStepNode().execute(ctx)

    [(_spec, arguments)] = runtime.calls
    assert arguments == {"query": "leave", "budget_profile": "fake default"}
