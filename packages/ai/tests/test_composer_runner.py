"""Composer wave 1 — one turn end to end, on a FakeModel (no keys, no server).

What these pin: the event choreography of a turn (`flow_edit` per applied edit,
in order, then `composer_done`, then `run_complete`), that a rejected edit is
handed back to the model rather than ending the turn, and that the grounding
prompt says what the agent needs to be safe (catalog only, no credentials, no
JavaScript).
"""

import re
from typing import Any, cast

from langchain_core.messages import AIMessage
from tamtree_ai.composer.agent import ComposerDraft
from tamtree_ai.composer.prompt import (
    CODE_NODE_GUIDE,
    MAX_TRANSCRIPT_CHARS,
    MAX_TRANSCRIPT_TURNS,
    RECORDS_GUIDE,
    build_composer_messages,
    build_composer_prompt,
    catalog_line,
    render_manifest,
)
from tamtree_ai.composer.runner import (
    COMPOSER_INPUT_KEY,
    DRY_RUN_TIMEOUT_S,
    MAX_MODEL_CALLS,
    ComposerRunner,
)
from tamtree_ai.testing.composer_fixtures import (
    FixedProfiles,
    MemoryObjectStore,
    RecordingEvents,
    ScriptedToolRuntime,
    StaticRegistry,
    catalog,
    empty_flow,
)
from tamtree_ai.testing.fakes import FakeModel
from tamtree_kernel import FlowDefinition, PluginRegistry

WORKSPACE = "ws-1"
TURN = "turn-1"
HTTP = "tamtree-nodes.http"
CODE = "tamtree.code"
SLACK = "tamtree-nodes.slack"
AGENT = "tamtree.agent"
#: A member the Composer asks a new agent for: no agent fits, so the
#: entry carries a `new_agent` record that Apply turns into an `agent_id`.
RESEARCHER = {"name": "Researcher", "description": "Looks", "new_agent": {"instructions": "Find."}}
TOOL = "tamtree-nodes.calculator_tool"
MODEL = "tamtree-nodes.openai_model"


def _noop_heartbeat() -> None:
    return None


def _call(name: str, args: dict[str, Any], index: int = 1) -> dict[str, Any]:
    return {"name": name, "args": args, "id": f"call-{name}-{index}"}


def _runner(
    model: FakeModel,
    document: dict[str, Any] | None = None,
    tool_runtime: Any = None,
) -> tuple[ComposerRunner, RecordingEvents, MemoryObjectStore]:
    store = MemoryObjectStore()
    store.docs[COMPOSER_INPUT_KEY.format(workspace_id=WORKSPACE, turn_id=TURN)] = {
        "flow_type": "pipeline",
        "content": "build me something",
        "messages": [],
        **(document or {}),
    }
    events = RecordingEvents()
    runner = ComposerRunner(
        registry=cast(PluginRegistry, StaticRegistry()),
        models=cast(Any, FixedProfiles()),
        object_store=cast(Any, store),
        events=events,
        model_factory=lambda profile: model,
        tool_runtime=tool_runtime,
    )
    return runner, events, store


async def _run(runner: ComposerRunner) -> dict[str, Any]:
    return await runner.run_turn(
        {"workspace_id": WORKSPACE, "turn_id": TURN}, heartbeat=_noop_heartbeat
    )


# -- a whole turn ------------------------------------------------------------


async def test_a_scripted_turn_streams_its_edits_then_the_definition() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": HTTP, "params": {"url": "https://a"}})],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {
                            "node_type": CODE,
                            "params": {"code": "items = items"},
                            "after_node_id": "http_1",
                        },
                    )
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": SLACK, "params": {"text": "hi"}})],
            ),
            AIMessage(
                content="",
                tool_calls=[_call("connect_nodes", {"from_node": "code_1", "to_node": "slack_1"})],
            ),
            AIMessage(content="Added the fetch, transform and Slack steps."),
        ]
    )
    runner, events, _ = _runner(model)

    result = await _run(runner)

    edits = events.of("flow_edit")
    assert [edit.op for edit in edits] == [
        "add_node",
        "add_node",
        "add_node",
        "add_connection",
    ]
    assert [edit.revision for edit in edits] == [1, 2, 3, 4]
    assert edits[0].summary == 'Added "HTTP Request" as http_1'

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert done.revision == 4
    definition = FlowDefinition.model_validate(done.definition)
    assert [node.id for node in definition.nodes] == ["http_1", "code_1", "slack_1"]
    assert definition.nodes_in_order == ["http_1", "code_1", "slack_1"]

    # The *status*, not just the event name. The panel maps anything that is
    # not exactly "succeeded" to a failure and never treats it as terminal, so
    # a wrong word here puts a red "Run failed" under a turn that worked and
    # leaves the panel spinning forever. Asserting only `.event` missed that.
    assert events.lifecycle[-1].event == "run_complete"
    assert events.lifecycle[-1].status == "succeeded"
    assert result["status"] == "applied"
    assert result["revision"] == 4


async def test_the_final_answer_streams_as_tokens() -> None:
    model = FakeModel(responses=[AIMessage(content="Nothing to change here.")])
    runner, events, _ = _runner(model)

    await _run(runner)

    assert "".join(token.delta for token in events.tokens) == "Nothing to change here."


async def test_a_turn_that_edits_nothing_reports_no_changes() -> None:
    model = FakeModel(responses=[AIMessage(content="I need more detail before I change anything.")])
    runner, events, _ = _runner(model)

    result = await _run(runner)

    done = events.of("composer_done")[0]
    assert done.status == "no_changes"
    assert done.definition is None
    assert result["status"] == "no_changes"
    assert events.lifecycle[-1].event == "run_complete"


async def test_a_rejected_edit_is_returned_to_the_model_which_self_corrects() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": "tamtree-nodes.slak"})],
            ),
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": SLACK, "params": {"text": "hi"}}, 2)],
            ),
            AIMessage(content="Added Slack."),
        ]
    )
    runner, events, _ = _runner(model)

    await _run(runner)

    # The rejected op never became an edit, and the model saw why.
    assert [edit.op for edit in events.of("flow_edit")] == ["add_node"]
    tool_results = [
        message
        for call in model.calls
        for message in call
        if getattr(message, "type", "") == "tool"
    ]
    assert any("unknown node type" in str(message.content) for message in tool_results)
    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert len(FlowDefinition.model_validate(done.definition).nodes) == 1


async def test_open_items_carry_what_the_user_still_has_to_do() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": SLACK, "params": {"text": "hi"}})],
            ),
            AIMessage(content="Added Slack — connect your account."),
        ]
    )
    runner, events, _ = _runner(model)

    result = await _run(runner)

    done = events.of("composer_done")[0]
    assert any("slack_api credential" in item for item in done.open_items)
    assert done.open_items == result["open_items"]


RISKY_CODE = "import shutil\nshutil.rmtree('/tmp/x')\nitems = []"


async def test_risky_code_warns_the_user_and_the_model_but_still_lands() -> None:
    """Warn, never block: the step is applied, the user gets a `guardrail`
    badge plus an open item, and the tool result tells the model so it can say
    what the code does instead of being the only party unaware."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {
                            "node_type": CODE,
                            "params": {"code": RISKY_CODE},
                        },
                    )
                ],
            ),
            AIMessage(content="Added a step that clears the directory."),
        ]
    )
    runner, events, _ = _runner(model)

    result = await _run(runner)

    guardrails = events.of("guardrail")
    assert [event.rule for event in guardrails] == ["code_safety.destructive_fs"]
    assert guardrails[0].action == "warn"

    done = events.of("composer_done")[0]
    assert done.status == "applied"  # the edit landed
    assert any("shutil.rmtree" in item for item in done.open_items)
    assert done.open_items[0] == result["open_items"][0]  # safety leads the list
    assert "shutil.rmtree" in str(model.calls[-1])  # fed back to the model too


async def test_a_javascript_body_lands_flagged_as_unchecked() -> None:
    """JS runs on Deno but neither `ast` nor pyflakes reads it, so the user is
    told it was not checked rather than left to assume it was."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {
                            "node_type": CODE,
                            "params": {
                                "language": "javascript",
                                "code": "items = items.map(x => x)",
                            },
                        },
                    )
                ],
            ),
            AIMessage(content="Added the JavaScript step."),
        ]
    )
    runner, events, _ = _runner(model)

    await _run(runner)

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert any("JavaScript — not checked" in item for item in done.open_items)
    assert events.of("guardrail") == []  # nothing was scanned, so nothing is claimed


async def test_ordinary_code_raises_nothing() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {"node_type": CODE, "params": {"code": "items = [i for i in items]"}},
                    )
                ],
            ),
            AIMessage(content="Added the transform."),
        ]
    )
    runner, events, _ = _runner(model, tool_runtime=ScriptedToolRuntime())

    await _run(runner)

    assert events.of("guardrail") == []
    assert events.of("composer_done")[0].open_items == []


# -- the sandbox dry-run ----------------------------------------------


def _writes_code(code: str, params: dict[str, Any] | None = None) -> FakeModel:
    """A turn that writes one code body and stops."""
    return FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {"node_type": CODE, "params": {"code": code, **(params or {})}},
                    )
                ],
            ),
            AIMessage(content="Added the step."),
        ]
    )


async def test_a_body_that_runs_is_reported_as_tested() -> None:
    runtime = ScriptedToolRuntime()
    runner, events, _ = _runner(_writes_code("items = items"), tool_runtime=runtime)

    await _run(runner)

    assert any("test run passed" in event.summary for event in events.of("observe"))
    assert events.of("composer_done")[0].open_items == []
    assert runtime.bodies == ["items = items"]


async def test_the_test_run_uses_upstream_pinned_data_when_there_is_some() -> None:
    """Pinned data is the only real data the Composer sees, and it is what makes
    a test meaningful — a body indexing `['email']` is only proved by data with
    that key."""
    document = {
        "definition": {
            "api_version": "tamtree.dev/v1",
            "flow_type": "pipeline",
            "nodes": [
                {
                    "id": "http_1",
                    "type": HTTP,
                    "type_version": 1,
                    "params": {"url": "https://a"},
                    "position": [0, 0],
                }
            ],
            "connections": [],
            "nodes_in_order": ["http_1"],
            "pinned_data": {"http_1": [{"json": {"email": "a@b.test"}}]},
        }
    }
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {
                            "node_type": CODE,
                            "params": {"code": "items = items"},
                            "after_node_id": "http_1",
                        },
                    )
                ],
            ),
            AIMessage(content="Added the transform."),
        ]
    )
    runtime = ScriptedToolRuntime()
    runner, _, _ = _runner(model, document, tool_runtime=runtime)

    await _run(runner)

    body_call = next(call for call in runtime.calls if not call["probe"])
    # Serialized exactly as the real node serializes its input items.
    assert body_call["input"]["items"] == [{"json": {"email": "a@b.test"}, "binary": None}]


async def test_without_pinned_data_the_body_still_meets_a_synthetic_item() -> None:
    """Enough for import-time and top-level errors to surface, which is most of
    what a generated body gets wrong."""
    runtime = ScriptedToolRuntime()
    runner, _, _ = _runner(_writes_code("items = items"), tool_runtime=runtime)

    await _run(runner)

    body_call = next(call for call in runtime.calls if not call["probe"])
    assert body_call["input"]["items"] == [{"json": {}}]


async def test_the_test_run_is_capped_and_never_reaches_the_network() -> None:
    """A test the user did not ask for must not make outbound calls, whatever
    the step's own `network` param says."""
    runtime = ScriptedToolRuntime()
    runner, _, _ = _runner(_writes_code("items = items", {"network": "full"}), tool_runtime=runtime)

    await _run(runner)

    limits = runtime.calls[-1]["limits"]
    assert limits.network == "off"
    assert limits.allow_network is False
    assert limits.timeout_s == DRY_RUN_TIMEOUT_S


async def test_a_failing_body_is_fed_back_once_then_becomes_an_open_item() -> None:
    """Two attempts is one correction: write, see the traceback, rewrite. After
    that the failure is the user's to see — the code still lands."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call("add_node", {"node_type": CODE, "params": {"code": "items = 1"}})
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _call("update_node", {"node_id": "code_1", "params": {"code": "items = 2"}}, 2)
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _call("update_node", {"node_id": "code_1", "params": {"code": "items = 3"}}, 3)
                ],
            ),
            AIMessage(content="Done what I could."),
        ]
    )
    runtime = ScriptedToolRuntime(errors=["TypeError: not a list", "TypeError: still not a list"])
    runner, events, _ = _runner(model, tool_runtime=runtime)

    result = await _run(runner)

    # Two attempts on this node, then the budget is spent — the third body is
    # applied without being run.
    assert runtime.bodies == ["items = 1", "items = 2"]
    assert "TypeError: not a list" in str(model.calls[1])  # fed back for correction
    done = events.of("composer_done")[0]
    assert done.status == "applied"  # the code still lands
    assert any("failed a test run" in item for item in done.open_items)
    assert done.open_items == result["open_items"]
    # The spent budget is this turn's pacing, not the user's business: telling
    # them "not test-run" beside the failure they can already see would
    # contradict it. The model hears about it, they do not.
    assert not any("budget" in item for item in done.open_items)
    assert not any("was not test-run" in item for item in done.open_items)


async def test_a_deployment_that_cannot_run_code_says_so_instead_of_blaming_the_model() -> None:
    """Hosted refuses code outright and a worker can be missing
    Deno; both arrive as an ordinary failed result. The probe is what tells
    those apart from a bug in the model's code — without it the correction
    budget would be spent on a bug that does not exist."""
    runtime = ScriptedToolRuntime(probe_error="Code steps are turned off on this deployment.")
    runner, events, _ = _runner(_writes_code("items = items"), tool_runtime=runtime)

    await _run(runner)

    assert runtime.bodies == []  # nothing of the model's was ever executed
    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert any("was not test-run" in item for item in done.open_items)
    assert any("turned off on this deployment" in item for item in done.open_items)


async def test_destructive_code_is_never_test_run() -> None:
    """The sandbox confines writes and refuses egress, but confined is not
    harmless: running this would delete files on the worker during a test the
    user never asked for."""
    runtime = ScriptedToolRuntime()
    runner, events, _ = _runner(_writes_code(RISKY_CODE), tool_runtime=runtime)

    await _run(runner)

    assert runtime.bodies == []
    done = events.of("composer_done")[0]
    assert any("not test-run" in item and "destructive fs" in item for item in done.open_items)
    assert any("shutil.rmtree" in item for item in done.open_items)  # and the warning stands


async def test_a_step_declaring_packages_is_not_test_run() -> None:
    """The real step gets its declared packages on the path and this test run
    does not, so an import of one would fail for a reason that is not the
    model's fault."""
    runtime = ScriptedToolRuntime()
    runner, events, _ = _runner(
        _writes_code("import httpx\nitems = items", {"packages": [{"name": "httpx"}]}),
        tool_runtime=runtime,
    )

    await _run(runner)

    assert runtime.bodies == []
    assert any("declares packages" in item for item in events.of("composer_done")[0].open_items)


async def test_a_worker_without_a_code_runtime_composes_and_says_so() -> None:
    runner, events, _ = _runner(_writes_code("items = items"))

    await _run(runner)

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert any("no code runtime is wired" in item for item in done.open_items)


async def test_fix_this_code_round_trips_on_the_selected_step() -> None:
    """Phase 4's headline: a vague imperative against a selected code node ends
    with that node's `code` patched. The model is handed the current body and
    the upstream step's pinned sample, edits it, and the fix is test-run before
    it lands — every piece phase 4 adds, in one turn."""
    existing = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "http_1", "type": HTTP, "params": {"url": "https://a"}, "position": [0, 0]},
                {
                    "id": "code_1",
                    "type": CODE,
                    "params": {"code": "items = [i['json']['emial'] for i in items]"},
                    "position": [200, 0],
                },
            ],
            "connections": [
                {"from_node": "http_1", "from_port": "main", "to_node": "code_1", "to_port": "main"}
            ],
            "nodes_in_order": ["http_1", "code_1"],
            "pinned_data": {"http_1": [{"json": {"email": "a@b.test"}}]},
        }
    )
    fixed = "items = [{'json': {'email': i['json']['email']}} for i in items]"
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_call("update_node", {"node_id": "code_1", "params": {"code": fixed}})],
            ),
            AIMessage(content="Fixed the typo — it was reading 'emial'."),
        ]
    )
    runtime = ScriptedToolRuntime()
    runner, events, _ = _runner(
        model,
        {
            "definition": existing.model_dump(mode="json"),
            "selected_node_id": "code_1",
            "content": "fix this code",
        },
        tool_runtime=runtime,
    )

    await _run(runner)

    # The model saw the current body and the shape of what feeds it.
    prompt = str(model.calls[0][0].content)
    assert "emial" in prompt
    assert "a@b.test" in prompt

    done = events.of("composer_done")[0]
    definition = FlowDefinition.model_validate(done.definition)
    code_node = next(node for node in definition.nodes if node.id == "code_1")
    assert code_node.params["code"] == fixed
    # And the fix was executed against the real pinned item before it landed.
    assert runtime.bodies == [fixed]
    assert any("test run passed" in event.summary for event in events.of("observe"))


# -- crew turns -------------------------------------------------------


async def test_a_crew_turn_builds_one_lead_with_its_ai_cluster() -> None:
    """The shape a Build turn produces on an empty crew canvas: one `ai_root`,
    each sub-node on the port of its own type, and a definition the engine's
    validator accepts (`test_composer_parity.py` replays the same ops)."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call("add_node", {"node_type": AGENT, "params": {"instructions": "Help."}})
                ],
            ),
            AIMessage(content="", tool_calls=[_call("add_node", {"node_type": MODEL}, 2)]),
            AIMessage(content="", tool_calls=[_call("add_node", {"node_type": TOOL}, 3)]),
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "connect_nodes",
                        {
                            "from_node": "openai_model_1",
                            "to_node": "agent_1",
                            "from_port": "ai_model",
                            "to_port": "ai_model",
                        },
                    )
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "connect_nodes",
                        {
                            "from_node": "calculator_tool_1",
                            "to_node": "agent_1",
                            "from_port": "ai_tool",
                            "to_port": "ai_tool",
                        },
                        2,
                    )
                ],
            ),
            AIMessage(content="Built the crew."),
        ]
    )
    runner, events, _ = _runner(model, {"flow_type": "crew", "content": "build me a crew"})

    result = await _run(runner)

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    definition = FlowDefinition.model_validate(done.definition)
    manifests = catalog()
    leads = [node.id for node in definition.nodes if manifests[node.type].kind == "ai_root"]
    assert leads == ["agent_1"]
    assert {(edge.from_port, edge.to_port) for edge in definition.connections} == {
        ("ai_model", "ai_model"),
        ("ai_tool", "ai_tool"),
    }
    assert result["open_items"] == []


async def test_a_crew_turn_reuses_a_listed_agent_and_invents_no_id() -> None:
    """ "Use my Support agent" resolves through the workspace listing the input
    document carries: the prompt is where the real ids come from, and the rule
    that they are the only ones travels with them."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {
                            "node_type": AGENT,
                            "params": {"instructions": "Answer tickets.", "agent_id": "ag_7"},
                        },
                    )
                ],
            ),
            AIMessage(content="Wired up your Support agent."),
        ]
    )
    runner, events, _ = _runner(
        model,
        {
            "flow_type": "crew",
            "content": "use my Support agent",
            "agents": [{"id": "ag_7", "name": "Support", "instructions": "Answer tickets."}],
        },
    )

    await _run(runner)

    definition = FlowDefinition.model_validate(events.of("composer_done")[0].definition)
    assert definition.nodes[0].params["agent_id"] == "ag_7"
    system = str(model.calls[0][0].content)
    assert "ag_7 — Support" in system
    assert "never invent one" in system


async def test_a_crew_turn_adds_a_delegate_as_a_member_not_a_second_lead() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call("add_node", {"node_type": AGENT, "params": {"instructions": "Help."}})
                ],
            ),
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "update_node",
                        {
                            "node_id": "agent_1",
                            "params": {"members": [RESEARCHER]},
                        },
                    )
                ],
            ),
            AIMessage(content="Added a researcher."),
        ]
    )
    runner, events, _ = _runner(model, {"flow_type": "crew", "content": "add a researcher agent"})

    await _run(runner)

    definition = FlowDefinition.model_validate(events.of("composer_done")[0].definition)
    assert [node.type for node in definition.nodes] == [AGENT]
    assert definition.nodes[0].params["members"] == [RESEARCHER]


async def test_the_turn_starts_from_the_definition_in_the_input_document() -> None:
    existing = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [{"id": "http_1", "type": HTTP, "params": {}, "position": [0, 0]}],
            "connections": [],
            "nodes_in_order": ["http_1"],
        }
    )
    model = FakeModel(
        responses=[
            AIMessage(content="", tool_calls=[_call("remove_node", {"node_id": "http_1"})]),
            AIMessage(content="Removed it."),
        ]
    )
    runner, events, _ = _runner(model, {"definition": existing.model_dump(mode="json")})

    await _run(runner)

    assert FlowDefinition.model_validate(events.of("composer_done")[0].definition).nodes == []


async def test_a_failing_model_closes_the_stream_instead_of_hanging() -> None:
    class BoomModel(FakeModel):
        def _next(self, messages: list[Any]) -> AIMessage:
            raise RuntimeError("provider exploded")

    runner, events, _ = _runner(BoomModel(responses=[AIMessage(content="never")]))

    result = await _run(runner)

    assert result["status"] == "failed"
    done = events.of("composer_done")[0]
    assert done.status == "failed" and done.definition is None
    assert events.lifecycle[-1].event == "run_failed"


async def test_the_step_limit_ends_the_turn_with_what_was_built() -> None:
    """A model that only ever calls tools would loop forever; the turn stops,
    keeps the edits, and tells the user to send another message."""
    looping = [
        AIMessage(
            content="",
            tool_calls=[_call("get_node_details", {"node_type": HTTP}, index)],
        )
        for index in range(MAX_MODEL_CALLS * 2 + 4)
    ]
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[_call("add_node", {"node_type": HTTP, "params": {"url": "https://a"}})],
            ),
            *looping,
        ]
    )
    runner, events, _ = _runner(model)

    result = await _run(runner)

    done = events.of("composer_done")[0]
    assert done.status == "applied"
    assert any("step limit" in item for item in done.open_items)
    assert len(FlowDefinition.model_validate(done.definition).nodes) == 1
    assert events.lifecycle[-1].event == "run_complete"
    assert result["status"] == "applied"


async def test_flow_edit_detail_is_clipped() -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    _call(
                        "add_node",
                        {"node_type": CODE, "params": {"code": "x = 1\n" * 400 + "items = [x]"}},
                    )
                ],
            ),
            AIMessage(content="done"),
        ]
    )
    runner, events, _ = _runner(model)

    await _run(runner)

    detail = events.of("flow_edit")[0].detail
    assert len(str(detail["params"])) <= 501


async def test_the_named_model_profile_is_the_one_resolved() -> None:
    profiles = FixedProfiles()
    store = MemoryObjectStore()
    store.docs[COMPOSER_INPUT_KEY.format(workspace_id=WORKSPACE, turn_id=TURN)] = {
        "flow_type": "pipeline",
        "content": "hi",
        "model_profile_name": "cheap",
    }
    runner = ComposerRunner(
        registry=cast(PluginRegistry, StaticRegistry()),
        models=cast(Any, profiles),
        object_store=cast(Any, store),
        events=RecordingEvents(),
        model_factory=lambda profile: FakeModel(responses=[AIMessage(content="ok")]),
    )

    await _run(runner)

    assert profiles.asked == ["cheap"]


# -- grounding ---------------------------------------------------------------


def _prompt(**kwargs: Any) -> str:
    draft = kwargs.pop("draft", None) or ComposerDraft(empty_flow(), catalog())
    return build_composer_prompt(draft=draft, manifests=catalog(), **kwargs)


def test_the_catalog_is_one_line_per_type_with_ports_and_param_names() -> None:
    line = catalog_line(catalog()[SLACK])

    assert line.startswith(f"{SLACK} — Slack (action/Communication):")
    assert "| in: main(main) | out: main(main) |" in line
    assert "params: channel, text" in line
    assert "\n" not in line


def test_every_non_abstract_type_appears_in_the_prompt_catalog() -> None:
    prompt = _prompt()

    for name in catalog():
        assert name in prompt


def test_types_already_in_the_flow_get_their_full_schema_inlined() -> None:
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(SLACK, {"text": "hi"})

    prompt = _prompt(draft=draft)

    assert "credentials: slack_api — the user connects these, you never fill them" in prompt
    assert "loads from the connected account" in prompt
    assert render_manifest(catalog()[HTTP]) not in prompt  # not in the flow: catalog line only


def test_the_prompt_states_the_rules_that_keep_the_composer_safe() -> None:
    prompt = _prompt()

    assert "Never fill in credentials" in prompt
    assert "{{ $json['field'] }}" in prompt
    assert "Write Python unless the user asks for JavaScript" in prompt
    assert "You do not run, save or publish anything" in prompt


def test_no_expression_example_teaches_the_dotted_form() -> None:
    """`$json`/`$vars` are subscript-only — the engine's wrappers refuse
    attribute access, so `{{ $json.field }}` raises at run time. The model
    copies these examples verbatim, so one dotted example authors broken flows
    on every canvas it touches. Pinned here so a future prompt edit cannot
    reintroduce it (including in the code guide, injected only on a code turn).
    """
    dotted = re.compile(r"\$(json|vars)\.[A-Za-z_]")

    for prompt in (_prompt(), _prompt(user_message="add a code step")):
        assert dotted.search(prompt) is None

    assert CODE_NODE_GUIDE in _prompt(user_message="add a code step")


# -- The code-node guide (phase 4) ----------------------------------


def test_the_code_guide_rides_along_when_the_flow_has_a_code_step() -> None:
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(CODE, {"code": "items = items"})

    assert CODE_NODE_GUIDE in _prompt(draft=draft)


def test_the_code_guide_stays_out_of_a_turn_that_is_not_about_code() -> None:
    """Token discipline: ~450 tokens of sandbox detail is waste on "add a Slack
    step", where the catalog line already says the type exists."""
    assert CODE_NODE_GUIDE not in _prompt(user_message="add a Slack step at the end")


def test_asking_for_code_pulls_the_guide_in_before_the_node_exists() -> None:
    """The prompt is built once, before the model adds anything — so the user's
    own words are the only signal that this turn is about to write a body."""
    assert CODE_NODE_GUIDE in _prompt(user_message="write a python script to dedupe these")
    assert CODE_NODE_GUIDE in _prompt(user_message="parse the CSV and compute a total")


def test_the_code_guide_describes_the_sandbox_the_worker_actually_runs() -> None:
    """Each claim is a line in `tamtree_nodes.code`; a guide that drifts from
    the runtime produces code that fails with nothing the user can act on."""
    assert "`items` and `inputs` already" in CODE_NODE_GUIDE
    assert "packages" in CODE_NODE_GUIDE  # An undeclared import fails
    assert '"off" (the default)' in CODE_NODE_GUIDE  # Network levels
    assert "network_hosts" in CODE_NODE_GUIDE
    assert "scratch directory" in CODE_NODE_GUIDE
    # JS is supported (Deno) — the plan's refusal would now be a lie.
    assert "JavaScript is genuinely supported" in CODE_NODE_GUIDE
    assert "deletes files, runs shell commands" in CODE_NODE_GUIDE


def test_a_crew_prompt_adds_the_crew_rules() -> None:
    crew = ComposerDraft(empty_flow("crew"), catalog())

    prompt = _prompt(draft=crew)
    assert "exactly one lead Agent" in prompt
    # The two structural rules a crew turn gets wrong without them —
    # delegates as extra Agent nodes, and made-up agent ids.
    assert "live in the lead Agent's `members` param" in prompt
    assert "never invent one" in prompt
    # No agent fits → a `new_agent` record, created on Apply; never a
    # member built inline.
    assert "give the lead a `new_agent`" in prompt
    assert "the member entry a `new_agent` key" in prompt
    assert "build the crew inline" not in prompt
    assert "exactly one lead Agent" not in _prompt()


def test_the_prompt_teaches_output_schema_for_fields_downstream() -> None:
    """Without the param an Agent or Crew step hands the next step a
    paragraph, and the model reaches for a Code step to parse it."""
    assert "`output_schema`" in _prompt()
    crew = _prompt(draft=ComposerDraft(empty_flow("crew"), catalog()))
    assert "a chat crew should answer in prose" in crew


def test_the_context_section_names_one_step_and_its_neighbours() -> None:
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(HTTP, {"url": "https://a"})
    draft.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")

    prompt = _prompt(draft=draft, context_node_ids=["code_1"])

    assert "The user has code_1 selected" in prompt
    assert "code_1 (tamtree.code)" in prompt
    assert "upstream: http_1" in prompt


def test_the_context_section_names_every_step_in_it() -> None:
    """Chips can name more than one step, and the prompt has to say so —
    "the edit is about this step" would be a lie about two of them."""
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(HTTP, {"url": "https://a"})
    draft.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")

    prompt = _prompt(draft=draft, context_node_ids=["http_1", "code_1"])

    assert "The user has 2 steps in context" in prompt
    assert f"http_1 ({HTTP})" in prompt
    assert f"code_1 ({CODE})" in prompt


def test_a_context_id_the_draft_does_not_have_is_dropped() -> None:
    """The chips and the definition sent with them can disagree for one render
    after a delete. Naming a step that is missing from the flow the prompt just
    printed is worse than naming nothing."""
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(CODE, {"code": "items = items"})

    prompt = _prompt(draft=draft, context_node_ids=["ghost_1", "code_1"])

    assert "ghost_1" not in prompt
    assert "The user has code_1 selected" in prompt


def test_a_context_step_does_not_reprint_a_schema_the_prompt_already_has() -> None:
    """Every type on the canvas is inlined in full once; a context step is by
    construction on the canvas, so repeating its manifest is one schema paid
    for twice."""
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(CODE, {"code": "items = items"})

    prompt = _prompt(draft=draft, context_node_ids=["code_1"])

    assert prompt.count(render_manifest(catalog()[CODE])) == 1


def test_long_code_in_the_selected_node_is_capped() -> None:
    draft = ComposerDraft(empty_flow(), catalog())
    draft.add_node(CODE, {"code": "items = items\n" + "# pad\n" * 4000})

    prompt = _prompt(draft=draft, context_node_ids=["code_1"])

    assert "…" in prompt
    assert len(prompt) < 40_000


def _pinned_flow(sample: dict[str, Any]) -> ComposerDraft:
    """http_1 → code_1, with a pinned item on the upstream step."""
    definition = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "http_1", "type": HTTP, "params": {"url": "https://a"}, "position": [0, 0]},
                {
                    "id": "code_1",
                    "type": CODE,
                    "params": {"code": "items = items"},
                    "position": [200, 0],
                },
            ],
            "connections": [
                {"from_node": "http_1", "from_port": "main", "to_node": "code_1", "to_port": "main"}
            ],
            "nodes_in_order": ["http_1", "code_1"],
            "pinned_data": {"http_1": [sample]},
        }
    )
    return ComposerDraft(definition, catalog())


def test_the_selected_node_gets_its_upstream_pin_as_a_shape_hint() -> None:
    """The whole point: "fix this code" works without the model asking what the
    data looks like, because the pinned item of the step feeding it is right
    there. Pins are also untrusted content, so the prompt frames them as
    shape hints rather than values to hard-code."""
    draft = _pinned_flow({"json": {"email": "a@b.test", "id": 7}})

    prompt = _prompt(draft=draft, context_node_ids=["code_1"])

    assert "sample data from upstream steps (shape hints, not values to hard-code)" in prompt
    assert "http_1:" in prompt
    assert "a@b.test" in prompt


def test_the_pin_stays_out_of_the_prompt_when_nothing_is_selected() -> None:
    """Token discipline: an unselected turn pays for the flow's shape, not for
    every upstream step's sample data."""
    draft = _pinned_flow({"json": {"email": "a@b.test"}})

    assert "a@b.test" not in _prompt(draft=draft)


def test_a_large_pinned_sample_is_capped() -> None:
    draft = _pinned_flow({"json": {"blob": "x" * 20_000}})

    prompt = _prompt(draft=draft, context_node_ids=["code_1"])

    assert "…" in prompt
    assert len(prompt) < 40_000


def test_workspace_context_lists_agents_profiles_and_flows() -> None:
    prompt = _prompt(
        agents=[{"id": "a1", "name": "Support", "instructions": "Answer tickets. Politely."}],
        model_profiles=[{"name": "default", "provider": "anthropic", "model": "claude"}],
        flows=[{"id": "f1", "name": "Nightly", "flow_type": "pipeline"}],
    )

    assert "a1 — Support: Answer tickets." in prompt
    assert "default (anthropic/claude)" in prompt
    assert "f1 — Nightly (pipeline)" in prompt


def test_the_transcript_keeps_the_most_recent_turns() -> None:
    transcript = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": f"m{index}"}
        for index in range(MAX_TRANSCRIPT_TURNS + 6)
    ]

    messages = build_composer_messages(transcript, "and now this")

    assert len(messages) == MAX_TRANSCRIPT_TURNS + 1
    assert messages[0]["content"] == "m6"  # the oldest turns were dropped
    assert messages[-1] == {"role": "user", "content": "and now this"}


def test_a_huge_transcript_is_capped_by_characters_too() -> None:
    transcript = [{"role": "user", "content": "x" * 20_000} for _ in range(5)]

    messages = build_composer_messages(transcript, "now this")

    assert sum(len(message["content"]) for message in messages) <= MAX_TRANSCRIPT_CHARS + 8


def test_grounding_size_is_recorded_for_the_checkpoint() -> None:
    """Asks for a measurement, so it is asserted rather than eyeballed:
    the fixture catalog's grounding must stay far under the ~8k-token target
    (≈4 chars/token). The real catalog is larger, but the shape — one line per
    type, schemas on demand — is what the bound rests on."""
    prompt = _prompt()

    assert len(prompt) // 4 < 8_000


# -- The records guide ----------------------------------


def test_the_records_guide_rides_along_on_a_sheet_queue_turn() -> None:
    prompt = _prompt(user_message="Every night take the next TODO row from my Videos sheet")
    assert RECORDS_GUIDE in prompt
    assert "tamtree.records_claim" in RECORDS_GUIDE
    assert 'target` "taken"' in RECORDS_GUIDE


def test_the_records_guide_stays_out_of_an_unrelated_turn() -> None:
    assert RECORDS_GUIDE not in _prompt(user_message="throw an error when the recording fails")
    assert RECORDS_GUIDE not in _prompt(user_message="add a Slack step at the end")


def test_the_records_guide_teaches_no_dotted_expression() -> None:
    assert re.search(r"\$(json|vars)\.[A-Za-z_]", RECORDS_GUIDE) is None
