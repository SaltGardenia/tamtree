"""Step Workbench Phase 9: the agent on the bench.

Two model calls the workbench makes about one step, built the way code
generation is (`code_gen.py`): sample data is redacted before it leaves the
deployment, nothing here executes anything, and the caller ledgers the spend.

- **Propose** (9.1, "make the output look like this"): given the step's
  params, its input and its current output, and the output the author wants,
  return new params. The editor then *runs* the proposal against the flow's
  cases before showing it (a proposal nobody tested is a guess), and accepting
  it is one undo entry.
- **Explain** (9.3): what this step did, or why it failed, grounded in the
  attempt's input, what it sent, and what came back.
"""

import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, Field
from tamtree_plugin_sdk import NodeManifest

__all__ = [
    "ExplainIn",
    "ExplainOut",
    "ProposeIn",
    "ProposeOut",
    "explain_messages",
    "parse_proposal",
    "propose_messages",
]

#: Characters of any one JSON blob put in a prompt.
_BLOB_CAP = 6_000


class ProposeIn(BaseModel):
    #: The output the author wants, as items or one item's json.
    target_output: Any
    instruction: str = ""
    #: The step's params as edited now (unsaved changes included).
    params: dict[str, Any] = Field(default_factory=dict)
    input_sample: list[dict[str, Any]] | None = None
    current_output: Any = None
    model_profile: str | None = None


class ProposeOut(BaseModel):
    params: dict[str, Any]
    summary: str = ""
    usage: dict[str, int] = Field(default_factory=dict)


class ExplainIn(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    input_sample: list[dict[str, Any]] | None = None
    sent: dict[str, Any] | None = None
    output: Any = None
    error: str | None = None
    model_profile: str | None = None


class ExplainOut(BaseModel):
    explanation: str
    usage: dict[str, int] = Field(default_factory=dict)


def _blob(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str, indent=1)
    return text if len(text) <= _BLOB_CAP else text[:_BLOB_CAP] + "\n…(truncated)"


def _describe_params(manifest: NodeManifest | None) -> str:
    if manifest is None:
        return "(unknown step type)"
    lines = []
    for param in manifest.params:
        description = f" — {param.description}" if param.description else ""
        lines.append(f"- {param.name} ({param.type}){description}")
    return "\n".join(lines) or "(no params)"


_EXPRESSIONS = (
    "Param values may use Tamtree expressions in {{ }}: $json['field'] is the current "
    "input item, $node('step').json['field'] another step's output, $vars['name'] a "
    "workflow variable. Subscript access only."
)


def propose_messages(
    *,
    node_type: str,
    manifest: NodeManifest | None,
    body: ProposeIn,
    sample: str,
) -> list[dict[str, str]]:
    system = (
        "You change one step of a workflow so its output matches what the author wants. "
        "Change only what is needed. Reply with one JSON object and nothing else: "
        '{"params": {<the step\'s full params>}, "summary": "<one sentence on what you changed>"}. '
        "Use only the param names listed. " + _EXPRESSIONS
    )
    user = "\n\n".join(
        part
        for part in [
            f"Step type: {node_type} ({manifest.display_name if manifest else node_type})",
            f"Its params:\n{_describe_params(manifest)}",
            f"Current params:\n{_blob(body.params)}",
            f"Input items (sample, sensitive values redacted):\n{sample}" if sample else "",
            f"Current output:\n{_blob(body.current_output)}"
            if body.current_output is not None
            else "",
            f"Wanted output:\n{_blob(body.target_output)}",
            f"The author says: {body.instruction}" if body.instruction.strip() else "",
        ]
        if part
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def explain_messages(
    *,
    node_type: str,
    manifest: NodeManifest | None,
    body: ExplainIn,
    sample: str,
) -> list[dict[str, str]]:
    system = (
        "You explain what one workflow step did, for the person building the workflow. "
        "Be concrete and short: what came in, what the step sent, what came back, and — if "
        "it failed or looks wrong — the most likely cause and the one change to try. Refer "
        "to fields by name. Plain prose, at most six sentences. " + _EXPRESSIONS
    )
    user = "\n\n".join(
        part
        for part in [
            f"Step type: {node_type} ({manifest.display_name if manifest else node_type})",
            f"Params:\n{_blob(body.params)}",
            f"Input items (sample, sensitive values redacted):\n{sample}" if sample else "",
            f"What it sent:\n{_blob(body.sent)}" if body.sent else "",
            f"Output:\n{_blob(body.output)}" if body.output is not None else "",
            f"It failed with: {body.error}" if body.error else "",
        ]
        if part
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_proposal(reply: str, manifest: NodeManifest | None) -> tuple[dict[str, Any], str]:
    """The proposal's params and summary. Raises ValueError on a reply that is
    not the asked-for JSON, or that names params the step does not have."""
    text = reply.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("the model did not return a proposal")
    data = json.loads(text[start : end + 1])
    params = data.get("params")
    if not isinstance(params, Mapping):
        raise ValueError("the proposal has no params")
    if manifest is not None:
        known = {param.name for param in manifest.params}
        unknown = sorted(set(params) - known)
        if unknown:
            raise ValueError(f"the proposal names params this step does not have: {unknown}")
    return dict(params), str(data.get("summary") or "")
