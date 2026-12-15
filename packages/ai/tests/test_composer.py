"""Composer wave 1 — `ComposerDraft`, the always-valid working copy.

The property under test throughout: a **blocking** op leaves the working copy
byte-for-byte unchanged and hands the model a reason it can act on, while an
**advisory** op lands and shows up as an open item. Everything the agent loop
later streams as `flow_edit`/`composer_done` is built on that.
"""

from typing import Any

import pytest
from tamtree_ai.composer.agent import ComposerDraft, check_code, scan_code_safety
from tamtree_ai.testing.composer_fixtures import (
    OP_SEQUENCES,
    apply_sequence,
    catalog,
    empty_flow,
)
from tamtree_kernel import FlowDefinition

HTTP = "tamtree-nodes.http"
CODE = "tamtree.code"
SLACK = "tamtree-nodes.slack"
AGENT = "tamtree.agent"
TOOL = "tamtree-nodes.calculator_tool"
MODEL = "tamtree-nodes.openai_model"
SCHEDULE = "tamtree-nodes.schedule"


def draft(flow_type: str = "pipeline") -> ComposerDraft:
    return ComposerDraft(empty_flow(flow_type), catalog())


def snapshot(subject: ComposerDraft) -> dict[str, Any]:
    return subject.definition.model_dump()


# -- add_node ---------------------------------------------------------------


def test_add_node_seeds_manifest_defaults_and_generates_an_id() -> None:
    subject = draft()
    result = subject.add_node(HTTP, {"url": "https://a.test"})

    assert result.ok
    assert result.node_id == "http_1"
    node = subject.node("http_1")
    assert node is not None
    assert node.params == {"url": "https://a.test", "method": "GET"}  # default merged in
    assert node.type_version == 1
    assert subject.definition.nodes_in_order == ["http_1"]


def test_generated_ids_avoid_the_ids_already_in_the_flow() -> None:
    existing = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "http_1", "type": HTTP, "params": {}, "position": [0, 0]},
                {"id": "http_2", "type": HTTP, "params": {}, "position": [0, 0]},
            ],
            "connections": [],
            "nodes_in_order": ["http_1", "http_2"],
        }
    )
    subject = ComposerDraft(existing, catalog())

    assert subject.add_node(HTTP).node_id == "http_3"


def test_construction_does_not_mutate_the_callers_snapshot() -> None:
    original = empty_flow()
    subject = ComposerDraft(original, catalog())

    subject.add_node(HTTP)

    assert original.nodes == []


def test_add_node_after_wires_the_main_ports() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")

    edges = [(edge.from_node, edge.to_node) for edge in subject.definition.connections]
    assert edges == [("http_1", "code_1")]
    assert subject.definition.nodes_in_order == ["http_1", "code_1"]


def test_add_node_after_an_incompatible_node_lands_without_the_edge() -> None:
    """A tool has only an `ai_tool` output, so there is nothing to auto-wire —
    the node is still added, with a note the model can act on."""
    subject = draft("crew")
    subject.add_node(TOOL)
    result = subject.add_node(AGENT, {"instructions": "hi"}, after_node_id="calculator_tool_1")

    assert result.ok
    assert subject.definition.connections == []
    assert any("no compatible main ports" in issue for issue in result.issues)


def test_unknown_node_type_is_blocking() -> None:
    subject = draft()
    before = snapshot(subject)

    result = subject.add_node("tamtree-nodes.does_not_exist")

    assert not result.ok
    assert "unknown node type" in result.issues[0]
    assert snapshot(subject) == before


def test_undeclared_param_is_blocking_and_names_the_declared_ones() -> None:
    subject = draft()
    before = snapshot(subject)

    result = subject.add_node(HTTP, {"urls": "https://a.test"})

    assert not result.ok
    assert "'urls' is not declared" in result.issues[0]
    assert "'url'" in result.issues[0]  # the model can self-correct from this
    assert snapshot(subject) == before


def test_explicit_duplicate_node_id_is_blocking() -> None:
    subject = draft()
    subject.add_node(HTTP, node_id="fetch")

    result = subject.add_node(CODE, {"code": "items = items"}, node_id="fetch")

    assert not result.ok
    assert "already taken" in result.issues[0]
    assert len(subject.definition.nodes) == 1


def test_add_after_an_unknown_node_is_blocking() -> None:
    subject = draft()

    result = subject.add_node(HTTP, after_node_id="ghost_1")

    assert not result.ok
    assert subject.definition.nodes == []


# -- layout ------------------------------------------------------------------


def test_auto_layout_is_deterministic() -> None:
    subject = draft()
    subject.add_node(HTTP)  # empty canvas -> the origin
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")  # second fan-out
    subject.add_node(SLACK, {"text": "hi"})  # unattached -> past the rightmost node

    positions = {node.id: node.position for node in subject.definition.nodes}
    assert positions == {
        "http_1": (120.0, 200.0),
        "code_1": (340.0, 200.0),
        "code_2": (340.0, 290.0),
        "slack_1": (560.0, 200.0),
    }


def test_auto_layout_repeats_exactly_on_a_second_run() -> None:
    first, second = draft(), draft()
    for subject in (first, second):
        subject.add_node(HTTP)
        subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")

    assert snapshot(first) == snapshot(second)


# -- connections -------------------------------------------------------------


def test_unknown_port_is_blocking_and_lists_the_real_ports() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"})
    before = snapshot(subject)

    result = subject.connect("http_1", "code_1", from_port="output")

    assert not result.ok
    assert "'output' is not declared" in result.issues[0]
    assert "'main'" in result.issues[0]
    assert snapshot(subject) == before


def test_incompatible_port_types_are_blocking() -> None:
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "hi"})
    subject.add_node(TOOL)

    result = subject.connect("calculator_tool_1", "agent_1", from_port="ai_tool", to_port="main")

    assert not result.ok
    assert "port type mismatch" in result.issues[0]
    assert subject.definition.connections == []


def test_like_ai_ports_connect() -> None:
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "hi"})
    subject.add_node(TOOL)

    assert subject.connect("calculator_tool_1", "agent_1", "ai_tool", "ai_tool").ok


def test_error_port_feeds_a_main_input() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(SLACK, {"text": "it failed"})

    assert subject.connect("http_1", "slack_1", from_port="error").ok


def test_max_connections_is_blocking() -> None:
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "hi"})
    subject.add_node(AGENT, {"instructions": "also hi"})
    subject.add_node(TOOL)
    assert subject.connect("calculator_tool_1", "agent_1", "ai_tool", "ai_tool").ok

    result = subject.connect("calculator_tool_1", "agent_2", "ai_tool", "ai_tool")

    assert not result.ok
    assert "maximum of 1" in result.issues[0]


def test_duplicate_connection_is_blocking() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")

    result = subject.connect("http_1", "code_1")

    assert not result.ok
    assert "already connected" in result.issues[0]
    assert len(subject.definition.connections) == 1


def test_a_cycle_through_main_is_blocking() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")
    before = snapshot(subject)

    result = subject.connect("code_1", "http_1")

    assert not result.ok
    assert "cycle through main ports" in result.issues[0]
    assert snapshot(subject) == before


def test_disconnect_removes_only_that_edge() -> None:
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"}, after_node_id="http_1")
    subject.add_node(SLACK, {"text": "hi"}, after_node_id="http_1")

    assert subject.disconnect("http_1", "main", "code_1", "main").ok
    assert [(edge.from_node, edge.to_node) for edge in subject.definition.connections] == [
        ("http_1", "slack_1")
    ]
    assert not subject.disconnect("http_1", "main", "code_1", "main").ok  # already gone


# -- update / remove ---------------------------------------------------------


def test_update_node_merge_patches_params_and_settings() -> None:
    subject = draft()
    subject.add_node(HTTP, {"url": "https://a.test"})

    result = subject.update_node(
        "http_1", params={"method": "POST"}, settings={"retry_on_fail": True, "max_retries": 5}
    )

    node = subject.node("http_1")
    assert result.ok and node is not None
    assert node.params == {"url": "https://a.test", "method": "POST"}
    assert node.settings.retry_on_fail is True
    assert node.settings.max_retries == 5


def test_update_node_removes_named_params() -> None:
    subject = draft()
    subject.add_node(HTTP, {"url": "https://a.test"})

    subject.update_node("http_1", remove_params=["method"])

    node = subject.node("http_1")
    assert node is not None and "method" not in node.params


def test_update_node_rejects_the_whole_op_on_an_undeclared_param() -> None:
    """Half-applied edits are not something the user can undo in one step."""
    subject = draft()
    subject.add_node(HTTP, {"url": "https://a.test"})
    before = snapshot(subject)

    result = subject.update_node("http_1", params={"method": "POST", "retries": 3})

    assert not result.ok
    assert snapshot(subject) == before


def test_update_node_rejects_out_of_range_settings() -> None:
    subject = draft()
    subject.add_node(HTTP, {"url": "https://a.test"})

    result = subject.update_node("http_1", settings={"max_retries": 99})  # hard cap is 5

    assert not result.ok
    node = subject.node("http_1")
    assert node is not None and node.settings.max_retries == 3


def test_remove_node_drops_its_connections_and_pins() -> None:
    definition = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "http_1", "type": HTTP, "params": {}, "position": [0, 0]},
                {"id": "code_1", "type": CODE, "params": {}, "position": [200, 0]},
            ],
            "connections": [{"from_node": "http_1", "to_node": "code_1"}],
            "nodes_in_order": ["http_1", "code_1"],
            "pinned_data": {"http_1": [{"json": {"a": 1}}]},
        }
    )
    subject = ComposerDraft(definition, catalog())

    assert subject.remove_node("http_1").ok
    assert subject.definition.connections == []
    assert subject.definition.pinned_data == {}
    assert subject.definition.nodes_in_order == ["code_1"]


def test_removing_an_unknown_node_is_blocking() -> None:
    subject = draft()
    assert not subject.remove_node("ghost_1").ok


def test_set_flow_settings_sets_the_error_flow() -> None:
    subject = draft()
    assert subject.set_flow_settings("11111111-1111-1111-1111-111111111111").ok
    assert subject.definition.settings.error_flow_id == "11111111-1111-1111-1111-111111111111"


# -- ordering ----------------------------------------------------------------


def test_nodes_in_order_is_topological_on_a_diamond() -> None:
    """Kahn with the editor's tie-break (previous order, then id), so a
    definition the Composer produced re-serializes identically on save."""
    subject = draft()
    subject.add_node(HTTP)
    subject.add_node(CODE, {"code": "items = items"})  # code_1: left branch
    subject.add_node(CODE, {"code": "items = items"})  # code_2: right branch
    subject.add_node(CODE, {"code": "items = items"})  # code_3: the join
    subject.connect("http_1", "code_1")
    subject.connect("http_1", "code_2")
    subject.connect("code_1", "code_3")
    subject.connect("code_2", "code_3")

    assert subject.definition.nodes_in_order == ["http_1", "code_1", "code_2", "code_3"]


def test_ordering_puts_a_new_upstream_node_first() -> None:
    subject = draft()
    subject.add_node(CODE, {"code": "items = items"})
    subject.add_node(HTTP)
    subject.connect("http_1", "code_1")

    assert subject.definition.nodes_in_order == ["http_1", "code_1"]


# -- advisories --------------------------------------------------------------


def test_a_node_missing_its_credential_still_lands_and_is_an_open_item() -> None:
    subject = draft()
    result = subject.add_node(SLACK, {"text": "hello"})

    assert result.ok
    assert subject.node("slack_1") is not None
    assert "slack_1 needs a slack_api credential" in subject.advisory_issues()


def test_a_blank_dropdown_and_a_missing_required_param_are_open_items() -> None:
    subject = draft()
    subject.add_node(SLACK)

    items = subject.advisory_issues()
    assert any("needs a value for 'text'" in item for item in items)
    assert any("pick 'channel' in the editor" in item for item in items)


def test_a_crew_without_a_lead_is_an_open_item_not_a_rejection() -> None:
    subject = draft("crew")
    result = subject.add_node(TOOL)

    assert result.ok
    assert "this crew has no lead agent yet — add an Agent" in subject.advisory_issues()


def test_a_second_crew_lead_and_a_dead_step_are_open_items() -> None:
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "one"})
    subject.add_node(AGENT, {"instructions": "two"})
    subject.add_node(HTTP)
    subject.add_node(SCHEDULE)

    items = subject.advisory_issues()
    assert any("agent_2: a crew has one lead" in item for item in items)
    assert any("http_1 will never run" in item for item in items)
    assert any("schedule_1: crews start from conversations" in item for item in items)


# -- crew structure ---------------------------------------------------


def test_a_crew_cluster_hangs_model_and_tool_off_the_one_lead() -> None:
    """The shape a Build turn is supposed to produce: one `ai_root`, with each
    sub-node on the port of its own type."""
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "Answer questions."})
    subject.add_node(MODEL)
    subject.add_node(TOOL)

    assert subject.connect("openai_model_1", "agent_1", "ai_model", "ai_model").ok
    assert subject.connect("calculator_tool_1", "agent_1", "ai_tool", "ai_tool").ok

    definition = FlowDefinition.model_validate(subject.definition.model_dump())
    manifests = catalog()
    roots = [node.id for node in definition.nodes if manifests[node.type].kind == "ai_root"]
    assert roots == ["agent_1"]
    assert subject.advisory_issues() == []


def test_an_ai_model_output_into_an_ai_tool_port_is_blocking() -> None:
    """`ai_*` ports connect like-to-like only — the rule the crew prompt
    states, held here against the message the model reads back."""
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "Answer questions."})
    subject.add_node(MODEL)

    result = subject.connect("openai_model_1", "agent_1", "ai_model", "ai_tool")

    assert not result.ok
    assert result.issues == [
        "port type mismatch: openai_model_1.ai_model (ai_model) "
        "cannot connect to agent_1.ai_tool (ai_tool)"
    ]
    assert subject.definition.connections == []


def test_the_lead_references_a_workspace_agent_through_agent_id() -> None:
    """A standalone agent is reused by id on the lead, not by a second node —
    the ids come from the workspace listing the prompt carries."""
    subject = draft("crew")

    assert subject.add_node(AGENT, {"instructions": "Answer tickets.", "agent_id": "ag_1"}).ok

    lead = subject.node("agent_1")
    assert lead is not None
    assert lead.params["agent_id"] == "ag_1"
    assert subject.advisory_issues() == []


def test_members_land_on_the_lead_rather_than_as_a_second_agent() -> None:
    subject = draft("crew")
    subject.add_node(AGENT, {"instructions": "Answer tickets."})

    member = {
        "name": "Researcher",
        "description": "Looks things up.",
        "new_agent": {"instructions": "Find sources."},
    }
    result = subject.update_node("agent_1", params={"members": [member]})

    assert result.ok
    lead = subject.node("agent_1")
    assert lead is not None
    assert lead.params["members"] == [member]
    # Still one lead — the second-lead open item is what a second node would
    # have cost.
    assert len(subject.definition.nodes) == 1
    assert subject.advisory_issues() == []


def test_the_real_lead_accepts_a_new_agent_record() -> None:
    """When no listed agent fits, the lead carries `new_agent` until Apply
    creates the agent. The fixture catalog is not the real manifest, and an
    undeclared param is refused, so this pins the declaration."""
    from tamtree_ai.nodes import AgentNode

    subject = ComposerDraft(empty_flow("crew"), {AgentNode.manifest.name: AgentNode.manifest})

    result = subject.add_node(AGENT, {"new_agent": {"instructions": "Lead the crew."}})

    assert result.ok
    lead = subject.node("agent_1")
    assert lead is not None
    assert lead.params["new_agent"] == {"instructions": "Lead the crew."}
    # Makes the lead's `agent_id` required; a `new_agent` record answers it.
    assert subject.advisory_issues() == []


def test_a_lead_or_member_with_no_agent_is_an_open_item() -> None:
    """Publish refuses both, so the Composer is told before it finishes."""
    from tamtree_ai.nodes import AgentNode

    subject = ComposerDraft(empty_flow("crew"), {AgentNode.manifest.name: AgentNode.manifest})
    members = [
        {"name": "Researcher", "agent_id": "ag_2"},
        {"name": "Writer", "instructions": "Write."},
        {"name": "Editor", "new_agent": {"instructions": "Edit."}},
    ]
    subject.add_node(AGENT, {"members": members})

    items = subject.advisory_issues()
    assert "agent_1 needs a value for 'agent_id'" in items
    assert [item for item in items if "member" in item] == [
        "agent_1: member 'Writer' needs an agent"
        " — set agent_id to a listed agent, or write new_agent"
    ]


def test_state_line_reports_shape_and_open_items() -> None:
    subject = draft()
    subject.add_node(HTTP, {"url": "https://a.test"})
    subject.add_node(SLACK, {"text": "hi"}, after_node_id="http_1")

    line = subject.state_line()
    assert line.startswith("flow: 2 nodes, 1 connections")
    assert "slack_1 needs a slack_api credential" in line


def test_changed_flips_only_on_an_applied_op() -> None:
    subject = draft()
    assert not subject.changed
    assert not subject.add_node("tamtree-nodes.nope").ok
    assert not subject.changed
    subject.add_node(HTTP)
    assert subject.changed


# -- the static code gate ----------------------------------------------------


def test_clean_code_using_the_sandbox_bindings_is_accepted() -> None:
    """`items`/`inputs` are bound by the sandbox, so using them is not an
    undefined name — the gate would be unusable otherwise."""
    blocking, advisory = check_code("items = [{'n': len(items), 'k': inputs['k']}]")

    assert blocking == []
    assert advisory == []


def test_syntax_error_is_blocking_with_its_line() -> None:
    subject = draft()
    result = subject.add_node(CODE, {"code": "items = [\nfor"})

    assert not result.ok
    assert "syntax error" in result.issues[0]
    assert subject.definition.nodes == []


def test_undefined_name_is_blocking_and_fed_back_verbatim() -> None:
    subject = draft()
    result = subject.add_node(CODE, {"code": "items = totals"})

    assert not result.ok
    assert "undefined name 'totals'" in result.issues[0]
    assert "line 1" in result.issues[0]
    assert subject.definition.nodes == []


def test_the_model_can_self_correct_after_a_blocking_diagnostic() -> None:
    subject = draft()
    assert not subject.add_node(CODE, {"code": "items = totals"}).ok

    result = subject.add_node(CODE, {"code": "totals = 1\nitems = [{'t': totals}]"})

    assert result.ok
    assert result.node_id == "code_1"  # the rejected op consumed no id


def test_unused_import_is_advisory_and_the_op_lands() -> None:
    subject = draft()
    result = subject.add_node(CODE, {"code": "import json\nitems = items"})

    assert result.ok
    assert any("imported but unused" in issue for issue in result.issues)
    assert subject.node("code_1") is not None


def test_updating_code_reruns_the_gate() -> None:
    subject = draft()
    subject.add_node(CODE, {"code": "items = items"})
    before = snapshot(subject)

    assert not subject.update_node("code_1", params={"code": "items = nope"}).ok
    assert snapshot(subject) == before


def test_javascript_bodies_skip_the_python_gate() -> None:
    """JS is a supported language on the runtime (Deno); the Python linter must
    not fire on it and produce a nonsense diagnostic."""
    subject = draft()
    result = subject.add_node(CODE, {"language": "javascript", "code": "items = items.map(x => x)"})

    assert result.ok


# -- the destructive-code guardrail ------------------------------------------


def categories(code: str) -> set[str]:
    return {finding.category for finding in scan_code_safety(code)}


def test_a_plain_items_transform_is_clean() -> None:
    """The common case must be silent — a scan that cries wolf gets ignored,
    and every finding here costs the user an open item to read."""
    code = "items = [{'json': {'n': len(item['json'])}} for item in items]"

    assert scan_code_safety(code) == []


def test_deleting_files_is_flagged_with_the_call_that_does_it() -> None:
    findings = scan_code_safety("import shutil\nshutil.rmtree('/data')\nitems = items")

    destructive = [f for f in findings if f.category == "destructive_fs"]
    assert [f.symbol for f in destructive] == ["shutil.rmtree"]
    assert destructive[0].line == 2
    assert "deletes" in destructive[0].message


def test_an_imported_alias_resolves_to_the_dotted_call() -> None:
    """`from shutil import rmtree as nuke` is exactly the shape a scan that
    only understood `module.attr` would miss."""
    assert "destructive_fs" in categories("from shutil import rmtree as nuke\nnuke('/data')")


def test_shell_execution_is_flagged_across_the_family() -> None:
    assert "shell_exec" in categories("import subprocess\nsubprocess.run(['ls'])")
    assert "shell_exec" in categories("import os\nos.system('ls')")
    assert "shell_exec" in categories("import os\nos.execv('/bin/ls', [])")


def test_dynamic_execution_and_env_reads_are_flagged() -> None:
    assert "dynamic_exec" in categories("items = eval('1 + 1')")
    assert "env_access" in categories("import os\nkey = os.environ['OPENAI_KEY']\nitems = items")
    assert "env_access" in categories("import os\nkey = os.getenv('X')\nitems = items")


def test_network_use_is_flagged_from_the_import_alone() -> None:
    """The sandbox refuses egress unless the node's `network` param allows it,
    so this warns about a step that would otherwise fail closed."""
    findings = scan_code_safety("import requests\nitems = requests.get('https://x.test').json()")

    assert [f.category for f in findings if f.category == "network"] == ["network"]
    assert "internet access" in findings[0].message


def test_network_detection_knows_which_submodule_actually_reaches_out() -> None:
    """`urllib.parse` is pure string work and one of the most common imports
    generated code has; `http` alone is usually `HTTPStatus`. Warning on those
    would tell the user to enable internet access for code that never touches
    it — which is how a warning system teaches people to ignore it."""
    assert scan_code_safety("from urllib.parse import quote\nitems = [quote('a')]") == []
    assert scan_code_safety("from http import HTTPStatus\nitems = items") == []

    # The submodules that do reach out are caught however they are spelled.
    assert "network" in categories("import urllib.request")
    assert "network" in categories("from urllib import request")
    assert "network" in categories("from urllib.request import urlopen")
    assert "network" in categories("from http.client import HTTPSConnection")


def test_a_relative_write_is_not_flagged_but_an_absolute_one_is() -> None:
    """Writes land in the step's own scratch directory, which is where the
    sandbox confines them anyway — only escaping that is worth a warning."""
    assert scan_code_safety("open('out.csv', 'w').write('x')") == []
    assert "destructive_fs" in categories("open('/etc/hosts', 'w').write('x')")
    assert scan_code_safety("open('/etc/hosts').read()") == []


def test_a_computed_path_is_left_alone() -> None:
    """Warn-not-block means precision beats recall: guessing at a path built at
    run time would warn on ordinary code and train the user to skim past."""
    assert scan_code_safety("import os\npath = os.path.join('a', 'b')\nopen(path, 'w')") == []


def test_a_repeated_call_is_one_finding() -> None:
    code = "import os\nfor p in ('a', 'b'):\n    os.remove(p)\nos.remove('c')"

    assert len([f for f in scan_code_safety(code) if f.symbol == "os.remove"]) == 1


def test_unparseable_code_yields_nothing() -> None:
    """`check_code` has already blocked the op with the syntax error; there is
    no body to warn about yet."""
    assert scan_code_safety("items = [\nfor") == []


def test_a_non_code_node_never_runs_the_gate() -> None:
    subject = draft()
    assert subject.add_node(HTTP, {"url": "not python at all ((("}).ok


# -- op sequences ------------------------------------------------------------


@pytest.mark.parametrize("name,flow_type,ops", OP_SEQUENCES, ids=lambda value: str(value))
def test_shared_sequences_apply_and_stay_parseable(
    name: str, flow_type: str, ops: list[tuple[str, dict[str, Any]]]
) -> None:
    """The same sequences the engine-side parity test replays (which is what
    makes that test meaningful): every op lands, and every intermediate
    definition round-trips through `FlowDefinition`."""
    subject = ComposerDraft(empty_flow(flow_type), catalog())

    for result in apply_sequence(subject, ops):
        assert result.ok, result.issues
        FlowDefinition.model_validate(subject.definition.model_dump())
