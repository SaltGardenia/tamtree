"""Build a workflow test case from a run.

`from-run` with a `scope` produces a `FlowFixture` rather than a conversation
`input`. The scope is always the whole flow
(a case saved from a bench attempt is gone):

- **trigger** items come from the run's input (a whole-flow case);
- **mocks** come from each named step's recorded output, on the port it
  actually emitted on. Steps before the scope always become mocks (they are
  the case's data); inside the scope, every step that succeeded is pinned by
  default (`mock: "all"`), or only side-effecting steps, or a
  named list, or none. Each pin carries the settings that made its output
  (`recorded`), shown beside it and never run;
- **variables** come from the snapshot of the last step before the scope;
- **basis** is the run's flow version and `definition_hash`, what the
  case reads "changed since" against, and the kind of each step it names;
- **overrides** keep the step settings the run ran with:
  every setting (`keep_config="all"`), only
  those that differ from the workflow's now (`"differences"`), none (`"none"`,
  the default since: the pins' records say what ran), or a
  per-step choice. A setting the case doesn't keep is the workflow's, whatever
  it is when the case runs.

Step inputs are not stored (`run_steps` keeps outputs), so a step's input is
rebuilt from its upstream outputs: that is exactly what the mocks are.
`suggest_flow_checks` proposes checks on the flow's final output, which the
editor confirms before saving — or, when the step that produced it is stubbed
in the case, on the nearest step before it that really runs (`checked_step`):
a check on a stub only compares the stub with itself.
"""

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import draft_definition_key, partial_run_nodes, step_output_key
from tamtree_engine import trigger_input_key as _trigger_input_key
from tamtree_evals import (
    FixtureBasis,
    FixtureMock,
    FixtureRecord,
    FixtureScope,
    FixtureTrigger,
    FlowFixture,
    replayed_mocks,
)
from tamtree_kernel import FlowDefinition
from tamtree_plugin_sdk import NodeManifest

__all__ = [
    "KeepConfig",
    "KeptConfig",
    "MockChoice",
    "SeedError",
    "checked_step",
    "definition_hash",
    "emitted_port",
    "fixture_from_run",
    "kept_config",
    "merge_assertions",
    "replayed_in_evals",
    "suggest_flow_checks",
]

#: Which steps inside the scope a saved case pins: every step that succeeded,
#: side-effecting steps only, none, or a named list.
MockChoice = Literal["all", "side_effecting", "none"] | list[str]
#: Which of the run's step settings a saved case keeps: all, those that differ
#: from the workflow's, none, or per step (`{step: "all" | [setting, ...]}`).
KeepConfig = Literal["all", "differences", "none"] | dict[str, Literal["all"] | list[str]]


@dataclass(frozen=True)
class KeptConfig:
    """What `kept_config` kept, and what the save dialog shows beside it."""

    #: `FlowFixture.overrides`: `{step: {setting: the run's value}}`.
    overrides: dict[str, dict[str, Any]]
    #: Every setting where the run differs from the workflow, kept or not.
    differences: dict[str, list[str]]
    #: Steps the run had that the workflow no longer has, or that are another
    #: kind of step now: nothing kept.
    not_kept: list[str]


class SeedError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.detail = detail


def emitted_port(doc: Mapping[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """The port a recorded output actually emitted on: `main` when it has
    items, else the first port that does, else `main` with nothing. A mock
    names one port, which is how a case keeps an If's
    branch or a Switch's case."""
    main = doc.get("main")
    if isinstance(main, list) and main:
        return "main", main
    for port, items in doc.items():
        if isinstance(items, list) and items:
            return str(port), items
    return "main", []


def definition_hash(definition: FlowDefinition) -> str:
    """A flow definition's fingerprint, for "changed since". Only what
    changes what the flow does: a step's canvas position, its note and the
    editor's pinned data move nothing a test case would notice."""
    doc = definition.model_dump(mode="json", exclude={"pinned_data"})
    for node in doc.get("nodes", []):
        node.pop("position", None)
        node.pop("note", None)
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def checked_step(
    definition: FlowDefinition,
    manifests: Mapping[str, NodeManifest],
    output_step: str,
    stubbed: Collection[str],
) -> str | None:
    """Where a check on the flow's output should read. `output_step`
    when it really runs in the case; else the nearest step upstream of it
    that does — breadth-first, so "nearest" is fewest connections away — or
    `None` when every step before it is stubbed or a trigger, and the case
    has nothing under test."""
    if output_step not in stubbed:
        return output_step
    nodes = {node.id: node for node in definition.nodes}
    upstream: dict[str, list[str]] = {}
    for connection in definition.connections:
        upstream.setdefault(connection.to_node, []).append(connection.from_node)
    seen = {output_step}
    frontier = [output_step]
    while frontier:
        following: list[str] = []
        for node_id in frontier:
            for parent in upstream.get(node_id, []):
                if parent in seen:
                    continue
                seen.add(parent)
                node = nodes.get(parent)
                manifest = manifests.get(node.type) if node is not None else None
                if manifest is not None and manifest.kind == "trigger":
                    continue
                if parent not in stubbed:
                    return parent
                following.append(parent)
        frontier = following
    return None


async def load_run_definition(
    conn: AsyncConnection, store: Any, workspace_id: str, run_id: str
) -> tuple[Any, FlowDefinition]:
    """The run row and the definition it executed (published version or the
    draft snapshot), for this workspace."""
    run = (
        await conn.execute(
            text("SELECT id, flow_id, flow_version FROM runs WHERE id = :id"), {"id": run_id}
        )
    ).first()
    if run is None:
        raise SeedError(404, "not_found", f"run {run_id} not found")
    if int(run.flow_version) == 0:
        doc = await store.get_json(draft_definition_key(workspace_id, run_id))
        if doc is None:
            raise SeedError(409, "conflict", f"run {run_id} has no definition snapshot")
        return run, FlowDefinition.model_validate(doc)
    row = (
        await conn.execute(
            text("SELECT definition FROM flow_versions WHERE flow_id = :f AND version = :v"),
            {"f": str(run.flow_id), "v": int(run.flow_version)},
        )
    ).first()
    if row is None:
        raise SeedError(409, "conflict", f"run {run_id}'s flow version is no longer stored")
    return run, FlowDefinition.model_validate(row.definition)


def _effective_params(node: Any, manifest: NodeManifest | None) -> dict[str, Any]:
    """A step's settings as it runs: its stored params over the manifest's
    non-null defaults (a setting left unset is its default)."""
    defaults = (
        {p.name: p.default for p in manifest.params if p.default is not None}
        if manifest is not None
        else {}
    )
    return {**defaults, **dict(node.params)}


def kept_config(
    ran: FlowDefinition,
    current: FlowDefinition | None,
    manifests: Mapping[str, NodeManifest],
    keep: KeepConfig,
) -> KeptConfig:
    """The step settings a case saved from a run keeps. `ran` is the
    definition the run executed, `current` the workflow the case will run
    against (the draft; None while it doesn't validate, when nothing reads as
    different and only `all` or a per-step choice keeps anything)."""
    # Every setting is compared as it runs, so "unset" and "set to its
    # default" are the same setting.
    now = {node.id: node for node in current.nodes} if current is not None else None
    overrides: dict[str, dict[str, Any]] = {}
    differences: dict[str, list[str]] = {}
    not_kept: list[str] = []
    for node in ran.nodes:
        if now is not None and (node.id not in now or now[node.id].type != node.type):
            # Gone, or the id is another kind of step now: its settings
            # wouldn't fit, so none are kept.
            not_kept.append(node.id)
            continue
        manifest = manifests.get(node.type)
        then = _effective_params(node, manifest)
        changed: list[str] = []
        if now is not None:
            present = _effective_params(now[node.id], manifest)
            changed = sorted(
                name for name in set(then) | set(present) if then.get(name) != present.get(name)
            )
        if changed:
            differences[node.id] = changed
        if keep == "all":
            chosen: Collection[str] = then
        elif keep == "differences":
            chosen = changed
        elif keep == "none":
            chosen = ()
        else:
            choice = keep.get(node.id, [])
            chosen = then if choice == "all" else choice
        # A setting the run left unset and has no default can't be kept as
        # "unset" (an override replaces); the workflow's value applies.
        kept = {name: then[name] for name in chosen if name in then}
        if kept:
            overrides[node.id] = kept
    return KeptConfig(overrides=overrides, differences=differences, not_kept=sorted(not_kept))


def _in_scope(
    definition: FlowDefinition, manifests: Mapping[str, NodeManifest], scope: FixtureScope
) -> set[str]:
    if scope.kind == "flow" or scope.node is None:
        return {node.id for node in definition.nodes}
    if scope.kind == "step":
        return {scope.node}
    included, _ = partial_run_nodes(definition, manifests, scope.node)
    return set(included)


async def fixture_from_run(  # noqa: C901, PLR0912
    conn: AsyncConnection,
    store: Any,
    *,
    workspace_id: str,
    run_id: str,
    definition: FlowDefinition,
    manifests: Mapping[str, NodeManifest],
    scope: FixtureScope,
    mock: MockChoice,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> FlowFixture:
    scoped = _in_scope(definition, manifests, scope)
    nodes = {node.id: node for node in definition.nodes}
    if isinstance(mock, list):
        unknown = sorted(set(mock) - set(nodes))
        if unknown:
            raise SeedError(422, "validation_error", f"unknown steps to mock: {unknown}")
    wanted: list[str] = []
    for node_id in definition.nodes_in_order:
        if node_id not in scoped:
            wanted.append(node_id)  # before the scope: the case's data
            continue
        if node_id == scope.node:
            continue
        manifest = manifests.get(nodes[node_id].type)
        if mock == "all":
            # The trigger's items are the case's `trigger`, not a pin.
            if manifest is None or manifest.kind != "trigger":
                wanted.append(node_id)
        elif mock == "side_effecting":
            if manifest is not None and manifest.is_side_effecting(nodes[node_id].params):
                wanted.append(node_id)
        elif isinstance(mock, list) and node_id in mock:
            wanted.append(node_id)
    mocks: dict[str, FixtureMock] = {}
    missing: list[str] = []
    # Only a step that succeeded left an output to mock. One that failed (a
    # failed run is a fair case to save), was skipped, or was still running
    # has none, and the case runs it as it is.
    #
    # A step a resumed run reused (`source = 'recorded'`) did
    # not make its output in this run. Its pin is recorded as made by the run
    # that did, with that run's settings, so a reuse of a step that had changed
    # since doesn't read as fresh in the case.
    recorded = {
        str(row.node_id): str(row.source_run_id)
        if row.source == "recorded" and row.source_run_id
        else None
        for row in (
            await conn.execute(
                text(
                    "SELECT node_id, source, source_run_id FROM run_steps"
                    " WHERE run_id = :id AND status = 'succeeded'"
                ),
                {"id": run_id},
            )
        ).all()
    }
    ran_hash = definition_hash(definition)
    made_by: dict[str, FlowDefinition | None] = {}
    for node_id in wanted:
        if node_id not in recorded:
            continue  # the step didn't succeed in this run (a branch not taken, a failure)
        doc = await store.get_json(step_output_key(workspace_id, run_id, node_id))
        if not isinstance(doc, dict):
            missing.append(node_id)
            continue
        port, items = emitted_port(doc)
        made_in, made_with, made_hash = run_id, nodes[node_id], ran_hash
        source_run = recorded[node_id]
        if source_run is not None:
            if source_run not in made_by:
                try:
                    _, made_by[source_run] = await load_run_definition(
                        conn, store, workspace_id, source_run
                    )
                except SeedError:
                    made_by[source_run] = None  # its definition is gone: keep this run's
            source_definition = made_by[source_run]
            made_in = source_run
            if source_definition is not None:
                source_node = next(
                    (each for each in source_definition.nodes if each.id == node_id), None
                )
                if source_node is not None:
                    made_with = source_node
                    made_hash = definition_hash(source_definition)
        mocks[node_id] = FixtureMock(
            port=port,
            items=items,
            recorded=FixtureRecord(
                params=_effective_params(made_with, manifests.get(made_with.type)),
                at_run=made_in,
                definition_hash=made_hash,
            ),
        )
    if missing:
        raise SeedError(
            422,
            "outputs_expired",
            "some steps' recorded outputs are no longer stored, so the case can't be built",
            detail=[
                f"step {node_id!r} has no stored output in run {run_id}" for node_id in missing
            ],
        )
    trigger: FixtureTrigger | None = None
    if scope.kind == "flow":
        doc = await store.get_json(_trigger_input_key(workspace_id, run_id))
        items = doc.get("main", []) if isinstance(doc, dict) else []
        trigger = FixtureTrigger(items=[i for i in items if isinstance(i, dict)])
    variables: dict[str, Any] = {}
    if scope.kind != "flow":
        from tamtree_server.runs.plan import _variables_before

        variables = await _variables_before(conn, run_id, definition, set(mocks))
    run = (
        await conn.execute(text("SELECT flow_version FROM runs WHERE id = :id"), {"id": run_id})
    ).first()
    version = int(run.flow_version) if run is not None else 0
    kept = {step: dict(params) for step, params in (overrides or {}).items()}
    named = set(mocks) | set(kept)
    basis = FixtureBasis(
        flow_version=version or None,
        definition_hash=ran_hash,
        steps={node_id: nodes[node_id].type for node_id in sorted(named) if node_id in nodes},
    )
    return FlowFixture(
        scope=scope, trigger=trigger, mocks=mocks, variables=variables, overrides=kept, basis=basis
    )


def replayed_in_evals(
    fixture: FlowFixture, definition: FlowDefinition, manifests: Mapping[str, NodeManifest]
) -> set[str]:
    """The pins an Evals run replays. A case saved from a run
    pins every step; replaying them all would pass its checks on the output
    by reading the pins back, testing nothing. So a recorded pin replays only
    on a step that sends something, or when marked Keep in Evals
    (`in_evals`). A stub with no record — hand-written, or moved from the
    draft — was chosen deliberately (a branch to take, a call to skip) and
    always replays. The editor replays every pin."""
    nodes = {node.id: node for node in definition.nodes}
    replayed: set[str] = set()
    for node_id, mock in replayed_mocks(fixture).items():
        node = nodes.get(node_id)
        manifest = manifests.get(node.type) if node is not None else None
        # A step the flow no longer has, or doesn't know, stays a stub: its
        # case is stale and says so.
        if (
            mock.recorded is None
            or mock.in_evals
            or node is None
            or manifest is None
            or manifest.is_side_effecting(node.params)
        ):
            replayed.add(node_id)
    return replayed


#: The most fields of the final output a suggestion checks one by one.
FLOW_CHECK_FIELDS = 8


def suggest_flow_checks(output: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Unsaved checks on the flow's final output:
    the first output item's `json`, checked field by field, so a harmless
    change to one field fails one check, not the whole case. Anything that
    isn't an object gets no suggestion: an `equals` with no path compares the
    output *text*, which is not the value the run produced."""
    main = output.get("main") if isinstance(output, Mapping) else None
    if not isinstance(main, list) or not main or not isinstance(main[0], Mapping):
        return []
    value = main[0].get("json")
    if not isinstance(value, Mapping):
        return []
    return [
        {"type": "equals", "path": key, "value": field}
        # A key with a dot in it can't be reached by a dot-path.
        for key, field in [(k, v) for k, v in value.items() if "." not in str(k)][
            :FLOW_CHECK_FIELDS
        ]
    ]


def merge_assertions(
    existing: Sequence[dict[str, Any]], node_id: str | None, new: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Update "<case>": the case's expectations for the scoped step are
    replaced; every other check stays. With no step, the checks replaced are
    the ones on the flow's final output."""
    kept = [a for a in existing if a.get("step") != node_id]
    return [*kept, *new]
