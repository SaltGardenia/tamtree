"""Composer grounding: the system prompt and the manifest renderings behind
`get_node_details`.

Its own module for the same reason `prompt.py` and `guardrail_summary_prompt.py`
are: the text is the behaviour, it changes on its own cadence, and it is the
part a reviewer reads end to end.

The size rule the layout follows: the **catalog is summarized, one line per
node type**, and the model pulls full schemas on demand with
`get_node_details`. Types already on the canvas are inlined in full — and
exactly once, which is why the context section does not repeat them —
because those are the ones an edit turn almost always touches — paying for
them up front beats a round trip. Everything user-supplied
that could be unbounded (params, code, pinned samples, transcript) is capped
here, not trusted to be small.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from tamtree_kernel import NodeInstance
from tamtree_plugin_sdk import NodeManifest, ParamField

from tamtree_ai.composer.agent import CODE_NODE_TYPE, ComposerDraft

__all__ = [
    "CODE_NODE_GUIDE",
    "MAX_TRANSCRIPT_CHARS",
    "MAX_TRANSCRIPT_TURNS",
    "RECORDS_GUIDE",
    "build_composer_messages",
    "build_composer_prompt",
    "catalog_line",
    "render_manifest",
]

#: Transcript caps (the transcript is client-side and arrives with every
#: message, so the server-side guard against an ever-growing one is here).
MAX_TRANSCRIPT_TURNS = 20
MAX_TRANSCRIPT_CHARS = 32_000

_MAX_SELECTED_CODE = 6_000
_MAX_PINNED_SAMPLE = 2_000
#: How many context steps get the full treatment before the rest are just
#: named. See `_context_section`.
_MAX_CONTEXT_DETAIL = 4
_MAX_FLOWS = 50
_MAX_AGENT_INSTRUCTIONS = 200
_MAX_SUMMARY_PARAM = 200

_RULES = """\
You are Tamtree's workflow composer. You edit the workflow the user has open,
by calling the editing tools — you never answer with JSON or YAML for the user
to paste, and you never claim an edit you did not make with a tool.

Work in small steps: add the nodes, wire them, then set the params. After every
tool call, read the result: it tells you whether the edit landed, what is still
open, and the current shape of the flow. If an edit is rejected, fix it from the
reason given and try again — do not repeat the same call.

Hard rules:
- Only use node types from the catalog below, spelled exactly. If nothing fits,
  say so instead of inventing a type. Call `get_node_details` before setting
  params on a type whose full schema you have not been shown.
- Never fill in credentials. A node that needs an account is added without one;
  name it in your reply so the user can connect it in the editor.
- Leave a param blank when its value comes from a dropdown that loads from the
  user's account (marked "loads from the connected account"), unless the user
  gave you the concrete value to use.
- Values may reference earlier steps with expressions like `{{ $json['field'] }}`.
  `$json` and `$vars` are indexed with brackets only, never with a dot — a dotted
  reference fails at run time. Write them as plain strings — they are stored
  verbatim and evaluated at run time. Do not try to compute them yourself.
- Code steps run in a sandbox where `items` (the incoming items) and `inputs`
  (the step's Input Data) are already bound, and setting `items` is what the
  next step receives. Write Python unless the user asks for JavaScript.
- An Agent step or Crew step answers in prose unless you set its
  `output_schema`, a JSON Schema object like `{"type": "object", "properties":
  {"status": {"type": "string"}}, "required": ["status"]}`. Set one whenever a
  later step reads fields from that answer; the fields then arrive as
  `{{ $json['status'] }}`, with no parsing step in between.
- You do not run, save or publish anything. Your edits land on the user's canvas
  as a draft they review and save.

When you are done, reply in one or two sentences: what you changed, and what the
user still has to do (credentials, dropdowns, values you could not know)."""

#: Injected only when the turn is plausibly about code (phase 4): the
#: flow already has a code step, one is selected, or the user's message asks for
#: one. It is ~450 tokens, which is worth paying when the model is about to write
#: a body and pure waste on "add a Slack step".
#:
#: Every claim here is checked against `tamtree_nodes.code` — the runtime is the
#: contract, and a guide that describes a sandbox the worker does not have
#: produces code that fails at run time with no diagnostic the user can act on.
CODE_NODE_GUIDE = """\
Writing a code step (tamtree.code):
- The body runs in a sandboxed subprocess with `items` and `inputs` already
  bound. `items` is a list of `{"json": {...}}` dicts from the previous step;
  whatever `items` holds when the body ends is what the next step receives.
  Assign to `items` — there is nothing to return.
- `print` goes to the step's log, not into the data.
- `language` is "python" (the default) or "javascript". Write Python unless the
  user asks for JavaScript. JavaScript is genuinely supported, but it needs the
  Deno runtime installed on the worker, and this Composer does not lint or
  test-run JS the way it does Python — say so when you write it.
- The standard library is always importable. Anything else must be declared in
  the `packages` param (PyPI names for Python, npm for JavaScript) or the import
  fails at run time. Prefer the standard library when it does the job.
- The sandbox blocks outbound network access unless the step's `network` param
  allows it: "off" (the default), "allowlist" together with `network_hosts`, or
  "full". Only widen it when the user asked for outbound calls, and prefer
  listing the hosts over full access.
- File writes are confined to the step's own scratch directory and do not
  survive the run. Use relative paths; never write to an absolute path.
- Params you may set: `code`, `language`, `packages`, `timeout_s` (default 30),
  `network` / `network_hosts`, `input_data`.
- Do not write code that deletes files, runs shell commands, or reads
  environment variables unless the user explicitly asked for it. If they did,
  write it and say plainly what it does — the user is warned either way."""

#: Injected when the turn is about a list of records — a
#: spreadsheet used as a to-do list is the case it exists for, and the one the
#: model gets wrong without it (it reaches for Find records plus a hand-mapped
#: row number, which is exactly the n8n/Zapier shape the nodes replace).
RECORDS_GUIDE = """\
Working through a sheet or table (the Records nodes):
- "Take the next row / one at a time / each night do the next one" is
  tamtree.records_claim (Take next record), never Find records: it marks the
  record as taken so two runs cannot both get it, and a failed run gives it
  back. Set `filters` (e.g. [{"column": "Status", "op": "eq", "value":
  "TODO"}]), `sort`, and `claim_column` (usually the status column) so the
  sheet shows "In progress".
- Writing back is tamtree.records_update with `target` "taken" (the default):
  no row number or id to map, it knows the record this run took. Put the
  values in `fields`, e.g. {"Status": "DONE", "Video": "{{ $json['url'] }}"}.
- "Whenever a row becomes TODO / a new row appears" is the trigger
  tamtree.records_trigger, not a schedule plus a claim. It takes each record
  for the run it starts, so the same Update record step finishes it.
- Find records is for reading only (lookups, reports); Add record appends.
- `location` is {"spreadsheet": "<link or id>", "sheet": "<tab>"}. Leave the
  spreadsheet blank unless the user gave you the link, and say they must pick
  it. The connection is a Google service account or Google account the user
  connects themselves.
- Offer the sheet owner's columns when it helps: `error_column` and
  `run_link_column` on the claim, `processed_at_column` on the update."""

#: What makes a turn plausibly about records (`RECORDS_GUIDE`). Whole words, so
#: "throw" is not a row and "recording" is not a record.
_RECORDS_INTENT = re.compile(
    r"\b(spread)?sheets?\b|\brows?\b|\brecords?\b|\bqueue\b|\bto-?dos?\b|"
    r"\bbacklog\b|\bairtable\b|\btables?\b",
    re.IGNORECASE,
)
_RECORDS_NODE_TYPES = frozenset(
    {
        "tamtree.records_find",
        "tamtree.records_claim",
        "tamtree.records_update",
        "tamtree.records_add",
        "tamtree.records_trigger",
    }
)

_CREW_RULES = """\
This is a crew, not a pipeline. A crew has exactly one lead Agent, and it starts
from a conversation — never from a trigger. Other capabilities attach to the
lead through `ai_*` ports (tools, memory, knowledge); those ports only connect
to a port of the same type. A plain action step in a crew never runs.
- Delegate agents are not nodes. They live in the lead Agent's `members` param,
  one entry each — add a member by updating that param, never by adding a
  second Agent node.
- Every agent in a crew, the lead and each member, is an agent from the
  workspace. Where one in the "agents in this workspace" list fits, use it:
  set the lead's `agent_id`, or give the member entry an `agent_id`, to its id.
  Those are the only ids that exist; never invent one.
- Where none fits, ask for a new agent instead: give the lead a `new_agent`
  param, or the member entry a `new_agent` key, holding the agent's
  `instructions` and, if it needs them, `builtin_tools` and `model_profile`
  (the lead's also takes a `description`). For example, a member:
  `{"name": "Researcher", "description": "Finds sources.", "new_agent":
  {"instructions": "Find three sources and quote them.", "builtin_tools":
  [{"id": "web_search"}]}}`. The agent is created, named for the crew and the
  role, when the user applies your change. Say in your reply which agents will
  be new. Put the agent's own fields inside `new_agent`: a field written on the
  member entry itself changes the agent for this crew only.
- Built-in tools need no MCP server and nothing to connect. Switch one on in a
  `new_agent`'s `builtin_tools`, a list like
  `[{"id": "web_fetch"}, {"id": "current_datetime"}]`; left out, a new agent
  gets `web_fetch`, `current_datetime` and `code_run`. The ids: `web_fetch`
  (read a web page by URL), `web_search` (search the web; only works once the
  workspace has a search key), `current_datetime` (today's date and time),
  `code_run` (run a short Python snippet in a sandbox with no network, to
  compute or reshape data; after the agent has read a web page it asks for
  approval first), and `http_request` (call any HTTP API; it asks for approval
  before each call unless the entry says `"allow_autonomous": true`). For a job like "check our
  status page" or "look up today's exchange rate", use these rather than asking
  the user to connect an MCP server.
- The lead's `output_schema` makes the crew answer with those fields instead of
  a paragraph, every turn. Set it only when the crew will run as a Crew step and
  a later step needs the fields; a chat crew should answer in prose."""


def _first_sentence(text: str) -> str:
    head = text.strip().split("\n")[0]
    stop = head.find(". ")
    return (head[: stop + 1] if stop != -1 else head).strip()


def _param_summary(param: ParamField) -> str:
    return param.name


def catalog_line(manifest: NodeManifest) -> str:
    """One line per node type — the catalog the model scans before asking for
    a full schema."""
    inputs = ", ".join(f"{port.name}({port.type})" for port in manifest.inputs) or "-"
    outputs = ", ".join(f"{port.name}({port.type})" for port in manifest.outputs) or "-"
    params = ", ".join(_param_summary(param) for param in manifest.params) or "-"
    return (
        f"{manifest.name} — {manifest.display_name} "
        f"({manifest.kind}/{manifest.category}): {_first_sentence(manifest.description)} "
        f"| in: {inputs} | out: {outputs} | params: {params}"
    )


def _render_param(param: ParamField) -> str:
    bits: list[str] = [param.type]
    if param.required:
        bits.append("required")
    if param.default is not None:
        bits.append(f"default={param.default!r}")
    line = f"  - {param.name} ({', '.join(bits)}): {param.label}"
    if param.description:
        line += f" — {_truncate(param.description, _MAX_SUMMARY_PARAM)}"
    if param.options:
        values = ", ".join(option.value for option in param.options)
        line += f"\n      one of: {values}"
    if param.load_options_method or param.load_options:
        line += "\n      loads from the connected account — leave blank unless told a value"
    if param.display_options:
        for verb, conditions in param.display_options.items():
            for other, allowed in conditions.items():
                line += f"\n      {verb} only when {other} is one of {allowed}"
    return line


def render_manifest(manifest: NodeManifest) -> str:
    """The full schema of one node type — what `get_node_details` returns."""
    lines = [
        f"{manifest.name} — {manifest.display_name} ({manifest.kind}/{manifest.category})",
        manifest.description.strip(),
        "inputs: " + (", ".join(f"{p.name} ({p.type})" for p in manifest.inputs) or "none"),
        "outputs: " + (", ".join(f"{p.name} ({p.type})" for p in manifest.outputs) or "none"),
    ]
    if manifest.credentials:
        needed = ", ".join(
            f"{req.type}{'' if req.required else ' (optional)'}" for req in manifest.credentials
        )
        lines.append(f"credentials: {needed} — the user connects these, you never fill them")
    if manifest.params:
        lines.append("params:")
        lines.extend(_render_param(param) for param in manifest.params)
    else:
        lines.append("params: none")
    return "\n".join(lines)


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _node_context(draft: ComposerDraft, node: NodeInstance) -> list[str]:
    """One context step in full: its params, its neighbours, and whatever real
    data sits upstream of it.

    Its *schema* is deliberately not here. Every type on the canvas is already
    inlined in full by `build_composer_prompt`, and a context step is by
    construction on the canvas — so rendering the manifest again printed the
    same schema twice for a single selected step, and would print it three
    times for three context steps of one type."""
    params: list[str] = []
    for key, value in node.params.items():
        rendered = value if isinstance(value, str) else repr(value)
        limit = _MAX_SELECTED_CODE if key == "code" else _MAX_SUMMARY_PARAM * 4
        params.append(f"  {key}: {_truncate(rendered, limit)}")
    upstream, downstream = draft.neighbors(node.id)
    lines = [
        f"{node.id} ({node.type})",
        "current params:",
        *(params or ["  (none)"]),
        f"upstream: {', '.join(upstream) or 'nothing'}",
        f"downstream: {', '.join(downstream) or 'nothing'}",
    ]
    samples = _upstream_samples(draft, upstream)
    if samples:
        lines += ["", "sample data from upstream steps (shape hints, not values to hard-code):"]
        lines += samples
    return lines


def _context_section(draft: ComposerDraft, nodes: Sequence[NodeInstance]) -> str:
    """The steps the turn is about, as the panel's context chips name them.

    This is the old single-selection section generalized, and the generalization
    is the point: the panel used to send whichever step happened to be selected,
    which meant clicking a tile to *look* at it silently re-aimed the next turn.
    Chips make the aim explicit, and explicit means there can be more than one.

    A context step is not free — it costs its params, its neighbours and a
    pinned sample each — so only the first `_MAX_CONTEXT_DETAIL` get the full
    treatment and the rest are named as `id (type)`. A turn aimed at eight
    steps is a turn about a *region* of the flow, and the region's shape is
    already in `draft.compact()` above.
    """
    if not nodes:
        return ""
    if len(nodes) == 1:
        head = (
            f"The user has {nodes[0].id} selected. Unless they say otherwise, "
            "your edit is about this step."
        )
    else:
        head = (
            f"The user has {len(nodes)} steps in context. Unless they say otherwise, "
            "your edit is about these steps."
        )
    lines = [head, ""]
    for index, node in enumerate(nodes):
        if index >= _MAX_CONTEXT_DETAIL:
            lines.append(f"{node.id} ({node.type})")
            continue
        if index:
            lines.append("")
        lines += _node_context(draft, node)
    return "\n".join(lines)


def _upstream_samples(draft: ComposerDraft, upstream: Sequence[str]) -> list[str]:
    """The first pinned item of each upstream step, capped. Pins are the only
    real data the Composer ever sees; they are shape hints, and the prompt says
    so, because they are also untrusted content."""
    lines: list[str] = []
    for node_id in upstream:
        items = draft.definition.pinned_data.get(node_id) or []
        if not items:
            continue
        first = items[0]
        body = first if isinstance(first, str) else repr(first)
        lines.append(f"  {node_id}: {_truncate(body, _MAX_PINNED_SAMPLE)}")
    return lines


def _workspace_section(
    agents: Sequence[Mapping[str, Any]],
    model_profiles: Sequence[Mapping[str, Any]],
    flows: Sequence[Mapping[str, Any]],
) -> str:
    lines: list[str] = []
    if agents:
        lines.append("agents in this workspace (reference by id):")
        for agent in agents:
            gist = _first_sentence(str(agent.get("instructions") or ""))
            lines.append(
                f"  {agent.get('id')} — {agent.get('name')}: "
                f"{_truncate(gist, _MAX_AGENT_INSTRUCTIONS)}"
            )
    if model_profiles:
        names = ", ".join(
            f"{profile.get('name')} ({profile.get('provider')}/{profile.get('model')})"
            for profile in model_profiles
        )
        lines.append(f"model profiles: {names}")
    if flows:
        lines.append("other flows (for error workflows and flow references):")
        lines += [
            f"  {flow.get('id')} — {flow.get('name')} ({flow.get('flow_type')})"
            for flow in flows[:_MAX_FLOWS]
        ]
    return "\n".join(lines)


#: Words that mean "this turn is about code" when the flow has no code step yet.
#: Deliberately broad — a missed guide costs a body written against a sandbox
#: the model guessed at, while a spurious one costs ~450 tokens.
_CODE_INTENT_WORDS = (
    "code",
    "script",
    "python",
    "javascript",
    "js ",
    "regex",
    "parse",
    "transform",
    "compute",
    "calculate",
)


def _wants_code(user_message: str | None) -> bool:
    if not user_message:
        return False
    lowered = user_message.lower()
    return any(word in lowered for word in _CODE_INTENT_WORDS)


def build_composer_prompt(
    *,
    draft: ComposerDraft,
    manifests: Mapping[str, NodeManifest],
    context_node_ids: Sequence[str] = (),
    agents: Sequence[Mapping[str, Any]] = (),
    model_profiles: Sequence[Mapping[str, Any]] = (),
    flows: Sequence[Mapping[str, Any]] = (),
    user_message: str | None = None,
) -> str:
    """The system prompt for one composer turn.

    `context_node_ids` is the context set — the steps the panel's chips say
    this turn is about. An id the draft has never heard of is dropped rather
    than named: the client's chips and the definition it sent can disagree for
    one render after a delete, and a prompt naming a step that is not in the
    flow it just printed is worse than one naming nothing."""
    sections = [_RULES]
    if draft.flow_type == "crew":
        sections.append(_CREW_RULES)

    in_flow = {node.type for node in draft.definition.nodes}
    context = [node for node in (draft.node(node_id) for node_id in context_node_ids) if node]
    for node in context:
        in_flow.add(node.type)

    if CODE_NODE_TYPE in in_flow or _wants_code(user_message):
        sections.append(CODE_NODE_GUIDE)
    if in_flow & _RECORDS_NODE_TYPES or _RECORDS_INTENT.search(user_message or ""):
        sections.append(RECORDS_GUIDE)

    catalog = [
        catalog_line(manifest)
        for manifest in sorted(manifests.values(), key=lambda item: item.name)
        if not manifest.abstract
    ]
    sections.append(
        "Available node types (one line each — call get_node_details for the full "
        "schema of any of them):\n" + "\n".join(catalog)
    )

    detailed = [
        render_manifest(manifests[node_type])
        for node_type in sorted(in_flow)
        if node_type in manifests
    ]
    if detailed:
        sections.append(
            "Full schemas for the types already in this flow:\n\n" + "\n\n".join(detailed)
        )

    sections.append(f"The workflow as it stands ({draft.flow_type}):\n{draft.compact()}")

    open_items = draft.advisory_issues()
    if open_items:
        sections.append(
            "Already open (mention these, do not try to fix them):\n"
            + "\n".join(f"- {item}" for item in open_items)
        )

    if context:
        sections.append(_context_section(draft, context))

    workspace = _workspace_section(agents, model_profiles, flows)
    if workspace:
        sections.append(workspace)

    return "\n\n".join(sections)


def build_composer_messages(
    transcript: Sequence[Mapping[str, Any]], content: str
) -> list[dict[str, str]]:
    """The turn's chat messages: the capped client-side transcript, then this
    turn's user message. Oldest turns are dropped first — a long session keeps
    its recent context rather than its opening."""
    kept: list[dict[str, str]] = []
    budget = MAX_TRANSCRIPT_CHARS
    for message in reversed(list(transcript)[-MAX_TRANSCRIPT_TURNS:]):
        role = "assistant" if str(message.get("role")) == "assistant" else "user"
        text = str(message.get("content") or "")
        if not text:
            continue
        budget -= len(text)
        if budget < 0:
            break
        kept.append({"role": role, "content": text})
    kept.reverse()
    return [*kept, {"role": "user", "content": content}]
