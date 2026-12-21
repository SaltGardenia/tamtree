"""In-editor Run Code helpers.

The shared, side-effect-free plumbing behind the studio `test-code` endpoint:
request/response shapes, log and error sanitization, and Inputs
resolution. Credential material is **structurally** out of reach here (/
ST-3): the Code node has no `credential` param, and the `{{ }}` scope built
below exposes only `$json` / `$node` — there is no credentials accessor to
resolve, so an Inputs expression can never surface a secret.

Keeping this out of `studio.py` lets the security tests exercise the sanitizers
and the resolver directly, not only through the HTTP endpoint.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve
from tamtree_kernel import FlowDefinition
from tamtree_plugin_sdk import Item

__all__ = [
    "CodeTestIn",
    "CodeTestOut",
    "build_editor_scope",
    "resolve_inputs",
    "sanitize_error",
    "strip_control",
    "variable_defaults",
]

# ANSI escape sequences plus control characters. Logs are already split
# into lines, so nothing printable needs a control char — dropping them keeps a
# log line from moving the cursor, recolouring the terminal, or (with the UI
# rendering logs as text) smuggling anything active into the editor.
_CONTROL_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")

_MAX_ERROR_CHARS = 600


def strip_control(text: str) -> str:
    """Render captured output inert (drop ANSI escapes + control chars)."""
    return _CONTROL_RE.sub("", text)


def sanitize_error(message: str) -> str:
    """A plain, inert one-line error for the editor — control-stripped and
    length-capped. The runtime already returns a controlled message (no paths,
    no secrets); this is the last-mile guard before it reaches the browser."""
    cleaned = strip_control(message).strip()
    if len(cleaned) > _MAX_ERROR_CHARS:
        cleaned = cleaned[:_MAX_ERROR_CHARS] + "…"
    return cleaned or "code failed"


class CodeTestIn(BaseModel):
    code: str
    language: str = "python"
    input_data: list[dict[str, Any]] = []
    # When omitted the endpoint falls back to the node's pinned upstream output,
    # else a single empty item.
    sample_items: list[dict[str, Any]] | None = None
    # The run the editor has open, when it has one. Its stored step outputs
    # become the `$node()` scope, so a test resolves against the run on screen
    # rather than against pinned data the author may not have refreshed since.
    # Optional and additive: omitted, the scope is built from pins exactly as
    # before, which is what an editor tab left open across a deploy still sends.
    run_id: str | None = None
    # Egress. `allow_network` is the earlier boolean, still accepted so an
    # editor tab left open across a deploy keeps working; `true` meant "reach
    # anything", which is `full`.
    network: str | None = None
    network_hosts: list[Any] = []
    allow_network: bool = False
    timeout_s: int = 30


class CodeTestOut(BaseModel):
    ok: bool
    items: list[dict[str, Any]] | None = None
    logs: list[str] | None = None
    error: str | None = None
    detail: str | None = None
    # On a failure, the line of the code it broke on — 1-based, the editor's
    # own gutter number, since the code runs verbatim. An int bounded by the
    # code's own length (`tamtree_exec.code_execution.code_error_line`), so it
    # needs none of `sanitize_error`'s treatment: there is no text in it to
    # carry a path or a control character. `None` whenever the line is not
    # known for certain, which the pane reads as "say nothing".
    error_line: int | None = None
    duration_ms: int = 0
    # The `$vars` this test resolved against, name -> starting value. The
    # result pane prints it so "this ran against the flow's starting values,
    # not a live run" is stated rather than left to be assumed. Empty when the
    # flow declares none, which the pane reads as "say nothing".
    variables: dict[str, Any] = {}
    # The Inputs rows as this test resolved them, name -> value — exactly
    # the `inputs` dict handed to the sandbox.
    #
    # **Why the server reports it rather than the editor working it out.** An
    # Inputs row has two ends: a `{{ }}` expression the engine resolves *before*
    # the sandbox exists, and the `inputs['name']` the code then reads. The card
    # showed both spellings and never the value between them, which is the whole
    # reported confusion — and the one thing the editor must not do about it is
    # grow a second `{{ }}` evaluator, which would disagree with this one on
    # nested paths, `$vars` and any row the engine rejects. `resolve_inputs`
    # already computed this; it was simply never reported. Same argument, same
    # shape and the same "absent means say nothing" contract as `variables`
    # directly above.
    #
    # No new reachability: it is a subset of what the response already returns
    # through `items`, and there is still no credentials accessor for an Inputs
    # expression to resolve (module docstring, ST-3).
    inputs: dict[str, Any] = {}


def variable_defaults(definition: FlowDefinition | None) -> dict[str, Any]:
    """A flow's declared variables as `name -> starting value`.

    The same comprehension `load_execution_plan` uses to seed a real run's
    state (`activities/pipeline/plan.py`, `variable_defaults=`), so the editor and
    the run agree on where a variable starts by construction rather than by
    two similar lines staying similar. Takes the draft `FlowDefinition` or
    `None` — the editor routinely has no parseable draft, and a scope with no
    variables is the correct answer there, not an error.

    A default of `None` is kept, not dropped: a variable declared without one
    starts as `None` in a real run too, and omitting the key would make
    `$vars['x']` read as *undeclared* when it is merely *unset*."""
    if definition is None:
        return {}
    return {spec.name: spec.default for spec in definition.variables}


def build_editor_scope(
    *,
    sample_items: list[dict[str, Any]],
    node_items: dict[str, dict[str, list[Item]]],
    variables: dict[str, Any] | None = None,
) -> ExpressionScope:
    """**The editor's one approximation of a real run's scope.**

    A run resolves a param against `ExpressionScope` assembled in `ctx.param`
    (`activities/pipeline/node_context.py`) with the item, the upstream items, the run's
    ids, the node's params and `$vars`. The editor has no run, so it
    approximates: pinned data stands in for the items and the flow's declared
    defaults stand in for `$vars` — what the **first** step of a real run would
    see, which is the closest a test can get.

    It exists because the approximation was silently wrong and the *class* of
    bug outlives the fix. `resolve_inputs` built its scope inline and left
    `variables` at its empty default, so a row reading `{{ $vars['x'] }}`
    resolved to `None` in Run Code and to the real value in a real run —
    the same expression, two answers, no error either way. `VariableSpec`'s own
    docstring says variables are declared "so a typo fails in the editor
    instead of resolving to `None` at 3am"; the editor was the one surface
    doing exactly that. Every editor-side resolution builds its scope here, so
    the next field added to `ExpressionScope` is forgotten in one place instead
    of once per endpoint (architect analysis).

    **Where the approximation is thinner: ports.** `node_items` is keyed node →
    port → items, and a real run seeds every port a node's manifest declares
    and fills each from what that step actually routed there. The editor builds
    it from pinned data, which is stored per *node* and cannot say which branch
    its items came out of, so the caller (`_code_run_scope`, `studio.py`) seeds
    a pinned step's items under **every** port its manifest declares. A
    reference to any branch therefore resolves here exactly as it does in a
    run; what is missing is only the split between branches, which is the one
    thing a pin does not record. Seeding the branches empty instead would be
    worse, not more honest: it would resolve a live reference to nothing in
    silence, which is the failure `VariableSpec`'s docstring and both
    exist to end.

    What is deliberately still absent, because the editor cannot know it:
    `workflow_id` / `execution_id` (no run) and `params` (the node's own params
    are what is being edited). `env` stays empty — `$env()` is gated by an
    allowlist the API host's environment would answer differently from a
    worker's, and a test that reads the wrong environment is worse than one
    that reads none.

    **No new reachability.** Everything here is flow-declared data: pinned
    samples, upstream items, and variables an author typed into Flow settings.
    There is still no credentials accessor to resolve (ST-3), which is
    the structural argument the module docstring makes and this does not weaken.
    """
    first = sample_items[0] if sample_items else {"json": {}}
    return ExpressionScope(
        item=Item.model_validate(first),
        node_items=node_items,
        variables=variables or {},
    )


def resolve_inputs(
    input_data: list[dict[str, Any]],
    *,
    sample_items: list[dict[str, Any]],
    node_items: dict[str, dict[str, list[Item]]],
    variables: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve Inputs `{{ }}` values against the editor's sample scope and
    flatten them to the `inputs` dict the code sees — the same resolution and
    the same `build_inputs` validation a real run applies (`ctx.param`). Raises
    ValueError with a plain-language message on a bad expression or row.

    `variables` is the `$vars` (the flow's declared defaults); omitted, it
    is empty, which is what every caller predating got implicitly."""
    scope = build_editor_scope(
        sample_items=sample_items, node_items=node_items, variables=variables
    )
    try:
        resolved = resolve(input_data, scope)
    except ExpressionError as error:
        raise ValueError(f"couldn't read your Inputs: {error}") from error
    # Call-time import (server → nodes is allowed by the layer contract; the
    # runtime image always ships tamtree-nodes — knowledge_ingest precedent).
    from tamtree_nodes.code import build_inputs

    return build_inputs(resolved)
