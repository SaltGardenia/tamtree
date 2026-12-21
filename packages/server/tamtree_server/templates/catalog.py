"""Catalog metadata spec (derivation) and (shape descriptor).

Three pure functions — no workspace or network dependency, no database
access. `derive_catalog` fills in whatever `metadata.catalog` left blank;
`extract_steps`/`extract_shape` are one traversal over a flow definition,
the source of truth for both the public-site step narrative (labelled,
server-internal) and the catalog index's compact shape (unlabelled, on the
wire). Node-manifest lookups (kind/category/display name) are the one
external input, and they are the *global* node registry — the same for
every workspace — never workspace state.
"""

from dataclasses import dataclass, field
from typing import Literal

from tamtree_kernel import (
    ResourceEnvelope,
    TemplateIntegration,
    TemplateManifest,
    TemplatePrimitive,
)
from tamtree_kernel.flowdef import FlowDefinition
from tamtree_plugin_sdk import NodeManifest

StepKind = Literal["trigger", "action", "agent", "logic", "human", "sub"]

# Truncation rule: keep the first 12 and last 8 (topological order), insert
# one ellipsis node between them.
MAX_SHAPE_NODES = 24
_HEAD = 12
_TAIL = 8


@dataclass(frozen=True)
class Step:
    """One node, labelled — server-internal only (the `[A#1]` warning: never
    let `label`/`source_ref` reach a catalog index entry or API response)."""

    kind: StepKind
    glyph: str | None
    label: str
    source_ref: str  # the flow-local node id


@dataclass(frozen=True)
class ShapeNode:
    i: int
    k: StepKind
    g: str | None


@dataclass(frozen=True)
class Shape:
    kind: Literal["pipeline", "crew"]
    nodes: list[ShapeNode]
    edges: list[tuple[int, int]]  # directed, main ports only
    truncated: bool


@dataclass(frozen=True)
class DerivedCatalog:
    """The derivation table, computed once and merged under whatever
    `metadata.catalog` supplied — an author-supplied value always wins."""

    title: str
    category: str
    integrations: list[TemplateIntegration] = field(default_factory=list)
    primitives: list[TemplatePrimitive] = field(default_factory=list)
    summary: str = ""
    author_name: str = "Unknown author"
    setup_minutes: int = 3


# -- Integration mapping --------------------------------------------------

# credential_type -> integration slug. A credential type absent here (the
# generic auth kinds api_key/basic_auth/bearer/oauth2/aws_sigv4, shared by
# many vendors and unable to name one) contributes nothing — not an error.
CREDENTIAL_TYPE_INTEGRATION: dict[str, TemplateIntegration] = {
    "slack_api": "slack",
    "github_api": "github",
    "telegram_bot": "telegram",
    "notion_api": "notion",
    "aws_s3": "s3",
    "postgres": "postgres",
}

# node type -> integration slug, restating the frontend's `BRAND_ICON_TYPE`
# (`node-icons.tsx`) against the catalog's closed vocabulary —
# 'postgresql'/'aws' there become 'postgres'/'s3' here. Also `Step.glyph` and
# the shape's `g`.
NODE_TYPE_INTEGRATION: dict[str, TemplateIntegration] = {
    "tamtree.slack_post_message": "slack",
    "tamtree.gmail_send": "gmail",
    "tamtree.github_create_issue": "github",
    "tamtree.telegram_send_message": "telegram",
    "tamtree.notion_create_page": "notion",
    "tamtree.google_sheets_append": "google-sheets",
    "tamtree.postgres_query": "postgres",
    "tamtree.s3_put_object": "s3",
    "tamtree.s3_get_object": "s3",
    "tamtree.s3_list_objects": "s3",
    "tamtree.s3_create_signed_url": "s3",
    "tamtree.http_request": "http",
    "tamtree.respond_to_webhook": "webhook",
    "tamtree.webhook_trigger": "webhook",
}

# NodeManifest.category (the frontend's 9-value palette grouping) -> this
# spec's 6-value step kind. No backend equivalent exists to lean on
# (`NodeManifest.kind` is only trigger/action/ai_root/ai_sub — see
# `manifest.py`), so this reduction is this module's own.
_CATEGORY_KIND: dict[str, StepKind] = {
    "Triggers": "trigger",
    "AI": "agent",
    "Human": "human",
    "Logic": "logic",
    "Knowledge": "action",
    "Data": "action",
    "Connectors": "action",
    "Files & media": "action",
}

# "Flow" category mixes subworkflow/loop/crew/return/webhook-response — not a
# 1:1 reduction, so it is a per-type override instead of a category default.
_FLOW_CATEGORY_KIND: dict[str, StepKind] = {
    "tamtree.crew": "agent",
    "tamtree.subworkflow": "sub",
    "tamtree.subworkflow_trigger": "sub",
    "tamtree.loop": "logic",
    "tamtree.return": "logic",
    "tamtree.respond_to_webhook": "action",
}


def _classify(node_type: str, manifest: NodeManifest | None) -> StepKind:
    if manifest is None:
        return "action"  # honest default for a plugin/unregistered type
    if manifest.category == "Flow":
        return _FLOW_CATEGORY_KIND.get(node_type, "action")
    return _CATEGORY_KIND.get(manifest.category, "action")


# -- Step / shape extraction ------------------------------------------------


def extract_steps(
    flow_definition: FlowDefinition, manifests: dict[str, NodeManifest]
) -> list[Step]:
    """One traversal, in the flow's own stored execution order
    (`nodes_in_order` — computed at save time, never re-derived here)."""
    by_id = {node.id: node for node in flow_definition.nodes}
    steps: list[Step] = []
    for node_id in flow_definition.nodes_in_order:
        node = by_id.get(node_id)
        if node is None:
            continue  # nodes_in_order/nodes disagree; skip rather than crash
        manifest = manifests.get(node.type)
        steps.append(
            Step(
                kind=_classify(node.type, manifest),
                glyph=NODE_TYPE_INTEGRATION.get(node.type),
                label=manifest.display_name if manifest else node.type,
                source_ref=node.id,
            )
        )
    return steps


def extract_shape(flow_definition: FlowDefinition, manifests: dict[str, NodeManifest]) -> Shape:
    """The shape descriptor — a lossy projection of `extract_steps`: same
    traversal, `label`/`source_ref` dropped, the 24-node truncation applied.
    Deterministic: same `flow_definition` in, same `Shape` out, always."""
    steps = extract_steps(flow_definition, manifests)
    truncated = len(steps) > MAX_SHAPE_NODES

    if truncated:
        head = steps[:_HEAD]
        tail = steps[len(steps) - _TAIL :]
        position = {s.source_ref: i for i, s in enumerate(head)}
        position.update({s.source_ref: _HEAD + 1 + i for i, s in enumerate(tail)})
        shape_nodes = [ShapeNode(i=i, k=s.kind, g=s.glyph) for i, s in enumerate(head)]
        shape_nodes.append(ShapeNode(i=_HEAD, k="logic", g="ellipsis"))
        shape_nodes += [ShapeNode(i=_HEAD + 1 + i, k=s.kind, g=s.glyph) for i, s in enumerate(tail)]
    else:
        position = {s.source_ref: i for i, s in enumerate(steps)}
        shape_nodes = [ShapeNode(i=i, k=s.kind, g=s.glyph) for i, s in enumerate(steps)]

    edges = [
        (position[conn.from_node], position[conn.to_node])
        for conn in flow_definition.connections
        if conn.from_node in position and conn.to_node in position
    ]
    return Shape(
        kind=flow_definition.flow_type, nodes=shape_nodes, edges=edges, truncated=truncated
    )


# -- Catalog derivation ------------------------------------------------------


def _title_from_name(name: str) -> str:
    """`support-crew` -> "Support crew": hyphens to spaces, first letter
    capitalised — the rest of the string is left exactly as authored."""
    text = name.replace("-", " ").replace("_", " ")
    return text[:1].upper() + text[1:]


def derive_catalog(
    manifest: TemplateManifest, resources: list[tuple[str, ResourceEnvelope]]
) -> DerivedCatalog:
    """The derivation table. Called whether or not `metadata.catalog` is
    present — the caller merges an author-supplied field over the result,
    field by field, so a manifest with no block still renders a good card."""
    meta = manifest.metadata
    requires = manifest.spec.requires

    integrations: set[TemplateIntegration] = set()
    for slot in requires.credentials:
        mapped = CREDENTIAL_TYPE_INTEGRATION.get(slot.type)
        if mapped is not None:
            integrations.add(mapped)
    flow_kinds: set[str] = set()
    knowledge_base_count = 0
    code_node_count = 0
    for _, resource in resources:
        if resource.kind == "Flow":
            flow_type = resource.spec.get("flow_type")
            if flow_type in ("crew", "pipeline"):
                flow_kinds.add(flow_type)
            for node in resource.spec.get("nodes", []):
                node_type = str(node.get("type", ""))
                mapped = NODE_TYPE_INTEGRATION.get(node_type)
                if mapped is not None:
                    integrations.add(mapped)
                if node_type == "tamtree.code":
                    code_node_count += 1
        elif resource.kind == "Agent":
            flow_kinds.add("agent")
        elif resource.kind == "Skill":
            flow_kinds.add("skill")
        elif resource.kind == "KnowledgeBase":
            flow_kinds.add("knowledge")
            knowledge_base_count += 1
        elif resource.kind == "Persona":
            flow_kinds.add("persona")
        elif resource.kind == "Policy":
            flow_kinds.add("policy")

    setup_minutes = 3
    setup_minutes += 2 * len(requires.credentials)
    setup_minutes += 1 * len(requires.models)
    setup_minutes += 5 * knowledge_base_count
    setup_minutes += 3 * code_node_count
    setup_minutes = max(3, min(120, setup_minutes))

    primitives_order: list[TemplatePrimitive] = [
        "pipeline",
        "crew",
        "agent",
        "skill",
        "knowledge",
        "widget",
        "persona",
        "policy",
    ]

    return DerivedCatalog(
        title=_title_from_name(meta.name),
        category="uncategorised",  # the only value that may be derived
        integrations=sorted(integrations),
        primitives=[p for p in primitives_order if p in flow_kinds],
        summary=meta.description,
        author_name="Unknown author",  # trust record not yet wired — Wave C
        setup_minutes=setup_minutes,
    )
