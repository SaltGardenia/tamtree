"""A flow's test cases, as a template to fill in.

A downloadable `EvalSuite` resource (`schemas/EvalSuite.schema.json`) with one
example case, written for a person: the flow's trigger, its steps, its
variables and a setting to override are all named in comments, so a case can
be written without opening the editor. As it stands the file is valid — it
parses as a package's `EvalSuite`, its case as a `FlowFixture` — so an author
only ever edits a working file.

It carries no data from the workspace: the trigger's items start empty, never
the draft's pinned data (which can be a real payload). `basis` stamps the
draft it was written from, so a case can tell when the flow has moved on.
"""

import json
import re
from collections.abc import Mapping
from typing import Any

from tamtree_kernel import FlowDefinition
from tamtree_plugin_sdk import NodeManifest

from tamtree_server.evals.case_seeding import definition_hash

__all__ = ["case_template", "template_filename"]


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "flow"


def template_filename(flow_name: str) -> str:
    return f"{_slug(flow_name)}-tests.yaml"


def _inline(value: Any) -> str:
    """A value on one line. JSON is YAML's flow style, so it reads back as
    exactly this value."""
    return json.dumps(value, ensure_ascii=False, default=str)


def case_template(
    flow_name: str,
    definition: FlowDefinition,
    manifests: Mapping[str, NodeManifest],
    *,
    flow_version: int | None = None,
) -> str:
    def is_trigger(node_type: str) -> bool:
        manifest = manifests.get(node_type)
        return manifest is not None and manifest.kind == "trigger"

    def side_effecting(node: Any) -> bool:
        manifest = manifests.get(node.type)
        return manifest is not None and manifest.is_side_effecting(node.params)

    nodes = {node.id: node for node in definition.nodes}
    ordered = [nodes[node_id] for node_id in definition.nodes_in_order if node_id in nodes]
    triggers = [node for node in ordered if is_trigger(node.type)]
    steps = [node for node in ordered if not is_trigger(node.type)]
    slug = _slug(flow_name)

    lines = [
        f"# Test cases for {flow_name}.",
        "# Each case runs the whole flow from its trigger, with its own input and",
        "# configuration, and checks the result. Import this file into the flow's tests",
        "# on the Evals page: a case with the same name as an existing one replaces it.",
        "# Schema: schemas/EvalSuite.schema.json",
        "apiVersion: tamtree.dev/v1",
        "kind: EvalSuite",
        "metadata:",
        f"  name: {slug}-tests",
        "spec:",
        "  suite_kind: flow_tests",
        f"  flow: {slug}",
        "  cases:",
        "    - name: Example case",
        "      fixture:",
        "        # The flow this file was written against. Leave it as it is.",
        "        basis: "
        + _inline({"flow_version": flow_version, "definition_hash": definition_hash(definition)}),
        "",
        "        # Input: the items the trigger emits. Each item's `json` is one record.",
        "        trigger:",
    ]
    if len(triggers) > 1:
        lines.append(
            "          # This flow has several triggers: name the one this case starts from."
        )
        lines.append(f"          node: {triggers[0].id}")
    lines += [
        "          items:",
        "            - json: {}",
        "",
        "        # Configuration: flow variables this case sets instead of their defaults.",
    ]
    if definition.variables:
        lines.append("        # variables:")
        lines += [
            f"        #   {spec.name}: {_inline(spec.default)}" for spec in definition.variables
        ]
    else:
        lines.append("        # (This flow declares no variables.)")
    example = next((node for node in steps if node.params), None)
    lines += [
        "",
        "        # Configuration: step settings this case runs with instead of the flow's,",
        "        # as {step id: {setting: value}}.",
    ]
    if example is not None:
        param, value = next(iter(example.params.items()))
        lines += [
            "        # overrides:",
            f"        #   {example.id}: {_inline({param: value})}",
        ]
    else:
        lines.append("        # overrides: {}")
    lines += [
        "",
        "        # Stubs: steps that don't run and return these items instead, for costly or",
        "        # outside calls. Side-effecting steps dry-run unless listed under `live`.",
        "        # A check on a stubbed step only reads the stub back, so leave the steps",
        "        # you are testing unstubbed.",
    ]
    # The example stub is what stubs are for: a step with a side effect.
    stub = next((node for node in steps if side_effecting(node)), steps[0] if steps else None)
    if stub is not None:
        lines += [
            "        # mocks:",
            f"        #   {stub.id}:",
            "        #     port: main",
            "        #     items:",
            "        #       - json: {}",
        ]
    else:
        lines.append("        # mocks: {}")
    lines += [
        "",
        "      # Expected: checks on the flow's final output, or on one step with `step:`.",
        "      # Every check type is in the schema; the common ones:",
        "      #   - {type: equals, path: <field>, value: <expected>}",
        "      #   - {type: contains, path: <field>, value: <text>}",
        "      #   - {type: equals, step: <step id>, path: <field>, value: <expected>}",
        "      #   - {type: judge, rubric: <what a good answer does>}",
    ]
    if steps:
        lines += [
            "      assertions:",
            # The first step after the trigger: every input reaches it, where
            # the last one may sit on a branch this input never takes.
            f"        - {{type: step_status, step: {steps[0].id}, status: succeeded}}",
        ]
    else:
        lines.append("      assertions: []")
    if ordered:
        lines += ["", "# Steps in this flow, in order (id: type):"]
        width = max(len(node.id) for node in ordered)
        lines += [
            f"#   {node.id.ljust(width)}  {node.type}"
            + ("  (trigger)" if is_trigger(node.type) else "")
            for node in ordered
        ]
    return "\n".join(lines) + "\n"
