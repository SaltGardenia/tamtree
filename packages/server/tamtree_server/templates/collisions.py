"""Name collisions between a template package and the workspace it is
about to be installed into.

Six install-created tables carry `UNIQUE (workspace_id, name)`: `personas`,
`policies`, `skills`, `knowledge_bases`, `agents` and — since `0092` — `flows`.
Before this module the install path let all six collide and caught the
resulting `IntegrityError`, regexed the constraint name out of the driver's
message, and told the user to *"rename or remove the existing one, then
retry"* — a rename the UI gave them no way to reach. Installing two templates
that shared a single resource name was simply impossible.

`detect_collisions` runs at **inspect** time, so the wizard can show what
overlaps and offer a choice before anything is written;
`resolve_dispositions` turns those choices (or their absence) into the names
and bindings the install path uses.

**Flows are deliberately absent** ("flows do not collide"). They
already auto-suffix through `_unique_display_name`, and a flow is the thing
the install exists to produce — offering to reuse one would mean not
installing the template.

**Promote mode** is the one exception. Re-deploying a
tested workflow into the workspace it was deployed to before should give the
flow there a new draft, not install "Support triage (2)" beside it. With
`mode="promote"` a Flow *does* collide, matched first by provenance (the flow
the latest earlier install of a package exported from the same source flow
created) and then by exact or normalized name, and the collision offers
`update`. Dependent resources that came from that same earlier install match
by provenance too and offer `update`; a resource that only shares a *name*
keeps the ordinary reuse-or-rename choice. Gallery and catalog installs never
pass the mode, so for them flows still do not collide.

`mcp_tool` appears in the design's reuse table but not here, for the opposite
reason: `mcp_tools` has the unique constraint, but the install path never
creates one (tools are environment-bound and the importer reconnects them),
so there is nothing to collide with yet.

Matching is **exact or normalized and nothing fuzzier**.
Semantic similarity is out of scope on the one screen whose whole job is
telling the user the truth about what is about to happen.
"""

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_kernel import ResourceEnvelope

from tamtree_server.templates.package_io import TemplateError, TemplatePackage

# kind -> the table whose `(workspace_id, name)` unique it would violate.
# Ordered as the install path creates them, so a collision list reads in
# install order rather than alphabetically.
# Put into SQL as identifiers, so only these names type-check.
CollidingTable = Literal[
    "personas", "policies", "skills", "knowledge_bases", "agents", "eval_suites", "flows"
]

COLLIDING_KINDS: dict[str, CollidingTable] = {
    "Persona": "personas",
    "Policy": "policies",
    "Skill": "skills",
    "KnowledgeBase": "knowledge_bases",
    "Agent": "agents",
    # `eval_suites` carries the same unique, and a
    # package that brings its gate suites can meet a same-named one.
    "EvalSuite": "eval_suites",
}

# Promote mode adds flows. Kept out of `COLLIDING_KINDS` because outside
# promote mode a flow must not collide at all.
PROMOTE_KINDS: dict[str, CollidingTable] = {**COLLIDING_KINDS, "Flow": "flows"}

# The value is what the *server* is willing to allow, before the
# per-collision delta gate narrows `agent` further; the UI's recommendation
# ("preferred") rides along because the policy and the reason for it belong
# in one place rather than being restated in the frontend.
#
#   preferred   — reuse is the better answer; offer it as the recommendation
#   offered     — reuse is coherent; offer it as a plain choice
#   gated       — reuse only after the delta gate says so
#   unavailable — never offer reuse for this kind
REUSE_POLICY: dict[str, str] = {
    "KnowledgeBase": "preferred",  # your documents beat an empty copy
    "Policy": "preferred",  # governance should be shared, not duplicated
    "Persona": "offered",  # coherent — it is voice — but it does change output
    "Agent": "gated",
    "Skill": "unavailable",  # versioned content; same name != same behaviour
    "EvalSuite": "offered",  # gate on the suite you already keep
    "Flow": "unavailable",  # promote mode only: a flow is updated or copied
}

_FLOW_REUSE_REASON = (
    "a workflow is updated with a new draft or installed as a copy, never left as it is"
)

_SKILL_REUSE_REASON = (
    "skills are versioned content — reusing a same-named skill with different "
    "content would silently change what every agent already attached to it does"
)


def normalize_name(name: str) -> str:
    """Lowercase, then collapse runs of `-`, `_` and whitespace to a
    single `-`. `Support Agent` = `support-agent` = `support_agent`."""
    return re.sub(r"[-_\s]+", "-", name.strip().lower()).strip("-")


@dataclass
class AgentDelta:
    """What reusing this agent would *not* bring with it.

    The `missing_*` lists are workspace **names**, because they are what the
    consent line itemises ("Also add 2 skills"). The `*_refs` lists are the
    same items as package-local slugs, which is what `apply_delta` needs to
    find the installed ids — and they are the *only* thing it may attach.
    Attaching more than the delta named would mean applying a change the user
    never saw.
    """

    missing_skills: list[str] = field(default_factory=list)
    missing_policies: list[str] = field(default_factory=list)
    missing_skill_refs: list[str] = field(default_factory=list)
    missing_policy_refs: list[str] = field(default_factory=list)
    persona_conflict: bool = False

    @property
    def verdict(self) -> str:
        """`empty` | `additive` | `conflicting`."""
        if self.persona_conflict:
            return "conflicting"
        if self.missing_skills or self.missing_policies:
            return "additive"
        return "empty"


@dataclass
class Collision:
    kind: str
    package_name: str  # the package-local slug, the `dispositions` key half
    install_name: str  # the workspace name the package would have written
    existing_id: str
    existing_name: str
    match: str  # "exact" | "normalized"
    reuse: str  # preferred | offered | gated | blocked | unavailable
    reuse_blocked_reason: str | None
    delta: AgentDelta | None
    suggested_name: str
    # Promote mode offers to write the package's version onto the
    # existing resource (a new draft for a flow, a new version for the rest).
    update: bool = False

    @property
    def key(self) -> str:
        """The `dispositions` map key — `"{kind}:{package_name}"` with the kind
        lowercased to the wire spelling."""
        return f"{_wire_kind(self.kind)}:{self.package_name}"


def _wire_kind(kind: str) -> str:
    """`KnowledgeBase` -> `knowledge_base`. The contract speaks snake_case; the
    package envelopes and `InstallResult` speak PascalCase."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", kind).lower()


def install_name_of(resource: ResourceEnvelope) -> str:
    """The workspace-visible name this resource would be written under.

    Every kind but `Skill` uses `display_name or name`. A skill's name comes
    from its **markdown front matter**, not its envelope — `install_template_package`
    inserts `parse_skill_markdown(content_md).name` — so matching on the
    envelope name would miss exactly the collisions that matter.
    """
    if resource.kind == "Skill":
        content_md = resource.spec.get("content_md")
        if isinstance(content_md, str):
            try:
                return parse_skill_markdown(content_md).name
            except SkillMarkdownError:
                # A malformed skill fails the install with a precise error a
                # moment later; inspect must not 500 on it first.
                pass
    return resource.metadata.display_name or resource.metadata.name


def duplicate_name(original: str, taken: set[str]) -> str:
    """`"<name> (copy)"`, then `"(copy 2)"`… — `studio.py`'s house convention
    for the same problem, imported rather than re-invented.

    Imported as a function rather than called through `studio` to keep
    `templates` off a module that pulls in the whole flow API; the docstring
    is the contract, and `test_template_collisions` pins the two against each
    other so a change to one is caught here.
    """
    candidate = f"{original} (copy)"
    if candidate not in taken:
        return candidate
    n = 2
    while f"{original} (copy {n})" in taken:
        n += 1
    return f"{original} (copy {n})"


# -- detection ----------------------------------------------------------------


# A flow's own `flow_tests` suite is found by its flow, and
# the `eval_suites` name unique covers shared suites only, so neither side of a
# name collision includes one.
_SHARED_ONLY: dict[str, str] = {"eval_suites": " AND flow_id IS NULL"}


def _name_collides(resource: ResourceEnvelope) -> bool:
    return not (resource.kind == "EvalSuite" and resource.spec.get("suite_kind") == "flow_tests")


async def _existing_names(
    conn: AsyncConnection, workspace_id: str, table: CollidingTable
) -> list[Any]:
    shared_only = _SHARED_ONLY.get(table, "")
    return list(
        await conn.execute(
            text(f"SELECT id, name FROM {table} WHERE workspace_id = :ws{shared_only}"),
            {"ws": workspace_id},  # table is from COLLIDING_KINDS, never user input
        )
    )


@dataclass
class _ExistingAgent:
    """The active-version composition the delta is computed against, by
    **name** — the package refers to its own resources by package-local slug,
    so ids are not comparable across the boundary."""

    skills: set[str]
    policies: set[str]
    persona: str | None


async def _load_existing_agent(
    conn: AsyncConnection, workspace_id: str, agent_id: str
) -> _ExistingAgent:
    """An agent with no active version (mid-creation, or every version
    archived) reads as carrying nothing, which makes every template
    attachment `missing` — the additive gate then states exactly that, rather
    than the reuse silently arriving empty."""
    row = (
        await conn.execute(
            text(
                "SELECT av.persona_id, av.policy_ids FROM agents a"
                " JOIN agent_versions av ON av.id = a.active_version_id"
                " WHERE a.id = :id AND a.workspace_id = :ws"
            ),
            {"id": agent_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        return _ExistingAgent(skills=set(), policies=set(), persona=None)

    persona = None
    if row.persona_id is not None:
        persona_row = (
            await conn.execute(
                text("SELECT name FROM personas WHERE id = :id AND workspace_id = :ws"),
                {"id": str(row.persona_id), "ws": workspace_id},
            )
        ).first()
        persona = str(persona_row.name) if persona_row is not None else None

    policy_ids = [str(pid) for pid in (row.policy_ids or [])]
    policies: set[str] = set()
    if policy_ids:
        policies = {
            normalize_name(str(r.name))
            for r in await conn.execute(
                text("SELECT name FROM policies WHERE workspace_id = :ws AND id = ANY(:ids)"),
                {"ws": workspace_id, "ids": policy_ids},
            )
        }

    skills = {
        normalize_name(str(r.name))
        for r in await conn.execute(
            text(
                "SELECT s.name FROM agents a"
                " JOIN agent_skills ask ON ask.agent_version_id = a.active_version_id"
                " JOIN skill_versions sv ON sv.id = ask.skill_version_id"
                " JOIN skills s ON s.id = sv.skill_id"
                " WHERE a.id = :id AND a.workspace_id = :ws"
            ),
            {"id": agent_id, "ws": workspace_id},
        )
    }
    return _ExistingAgent(
        skills=skills,
        policies=policies,
        persona=normalize_name(persona) if persona else None,
    )


def _package_refs(resource: ResourceEnvelope, key: str) -> list[str]:
    value = resource.spec.get(key) or []
    return [str(item) for item in value] if isinstance(value, list) else []


def _agent_delta(
    agent: ResourceEnvelope,
    existing: _ExistingAgent,
    package_names: dict[str, dict[str, str]],
) -> AgentDelta:
    """The template's agent names its skills/policies/persona by
    package-local slug; the existing agent carries workspace names. Both sides
    are compared as the **install name** of the package resource, normalized —
    which is the same string the collision matcher used, so an agent whose
    attachments themselves collided compares against the resources the user is
    being offered, not against slugs that exist nowhere."""
    delta = AgentDelta()
    for ref in _package_refs(agent, "skills"):
        name = package_names["Skill"].get(ref, ref)
        if normalize_name(name) not in existing.skills:
            delta.missing_skills.append(name)
            delta.missing_skill_refs.append(ref)
    for ref in _package_refs(agent, "policies"):
        name = package_names["Policy"].get(ref, ref)
        if normalize_name(name) not in existing.policies:
            delta.missing_policies.append(name)
            delta.missing_policy_refs.append(ref)

    persona_ref = agent.spec.get("persona")
    if persona_ref:
        wanted = normalize_name(package_names["Persona"].get(str(persona_ref), str(persona_ref)))
        # A conflict is a persona that *differs*, not one that is absent: an
        # agent with no persona at all takes the template's without changing
        # any voice the user had already chosen, so that is merely additive.
        delta.persona_conflict = existing.persona is not None and existing.persona != wanted
    return delta


async def prior_install_resources(
    conn: AsyncConnection, workspace_id: str, package: TemplatePackage
) -> dict[tuple[str, str], str]:
    """`(kind, package slug) -> resource id` for what the latest earlier install
    of a package exported from the same source flow created or updated here
    (the provenance match). Empty for a package without `metadata.source`.
    `reused` rows are left out: the workspace owned those first, and an update
    must never be offered on something an install merely bound to.

    A package with no `metadata.source` (the gallery's own) matches the latest
    gallery install of the same package instead, so taking a managed
    template's update (`templates/updates.py`) updates its agents and skills
    in place rather than installing copies."""
    source = package.manifest.metadata.source
    match = (
        "source_flow_id = :key"
        if source is not None
        else "source_kind = 'gallery' AND package_name = :key"
    )
    rows = await conn.execute(
        text(
            "SELECT r.kind, r.slug, r.resource_id FROM template_install_resources r"
            " WHERE r.install_id = ("
            "   SELECT id FROM template_installs"
            f"   WHERE workspace_id = :ws AND {match}"
            "   ORDER BY created_at DESC LIMIT 1)"
            " AND r.disposition IN ('created', 'updated')"
        ),
        {
            "ws": workspace_id,
            "key": source.flow_id if source is not None else package.manifest.metadata.name,
        },
    )
    return {(str(row.kind), str(row.slug)): str(row.resource_id) for row in rows}


async def detect_collisions(
    conn: AsyncConnection, workspace_id: str, package: TemplatePackage, *, mode: str = "install"
) -> list[Collision]:
    """Every package resource whose install name is already taken in this
    workspace, in install order. Read-only — safe to call from `inspect`.

    `mode="promote"` adds flows and the provenance match — see the
    module docstring."""
    promote = mode == "promote"
    kinds = PROMOTE_KINDS if promote else COLLIDING_KINDS
    prior = await prior_install_resources(conn, workspace_id, package) if promote else {}
    package_names = {
        kind: {
            r.metadata.name: install_name_of(r) for r in package.by_kind(kind) if _name_collides(r)
        }
        for kind in kinds
    }
    collisions: list[Collision] = []

    for kind, table in kinds.items():
        resources = [r for r in package.by_kind(kind) if _name_collides(r)]
        if not resources:
            continue
        rows = await _existing_names(conn, workspace_id, table)
        by_id = {str(row.id): row for row in rows}
        by_exact = {str(row.name): row for row in rows}
        # An exact match wins over a normalized one, and among several
        # normalized matches the first by name is chosen so the answer is
        # stable across calls rather than dependent on row order.
        by_normalized: dict[str, Any] = {}
        for row in sorted(rows, key=lambda r: str(r.name)):
            by_normalized.setdefault(normalize_name(str(row.name)), row)
        taken = set(by_exact)

        for resource in resources:
            install_name = package_names[kind][resource.metadata.name]
            # Provenance first — the resource the last promotion of this
            # source flow produced, even if someone has renamed it since.
            prior_id = prior.get((kind, resource.metadata.name))
            row = by_id.get(prior_id) if prior_id else None
            match = "provenance"
            update = row is not None
            if row is None:
                row = by_exact.get(install_name)
                match = "exact"
                if row is None:
                    row = by_normalized.get(normalize_name(install_name))
                    match = "normalized"
                if row is None:
                    continue
                # A flow that merely shares the name is still the one to
                # update (the fallback); anything else only sharing a name
                # was not made by this workflow, so it keeps reuse-or-rename.
                update = promote and kind == "Flow"

            reuse = REUSE_POLICY[kind]
            blocked_reason = {
                "Skill": _SKILL_REUSE_REASON,
                "Flow": _FLOW_REUSE_REASON,
            }.get(kind)
            delta: AgentDelta | None = None
            if kind == "Agent":
                delta = _agent_delta(
                    resource,
                    await _load_existing_agent(conn, workspace_id, str(row.id)),
                    package_names,
                )
                if delta.verdict == "conflicting":
                    reuse = "blocked"
                    blocked_reason = (
                        "your agent uses a different persona, so reusing it would not "
                        "behave the way this template describes"
                    )
                elif delta.verdict == "empty":
                    # Nothing to consent to — the existing agent already carries
                    # everything the template's does, so the gate has nothing to gate.
                    reuse = "offered"

            collisions.append(
                Collision(
                    kind=kind,
                    package_name=resource.metadata.name,
                    install_name=install_name,
                    existing_id=str(row.id),
                    existing_name=str(row.name),
                    match=match,
                    reuse=reuse,
                    reuse_blocked_reason=blocked_reason,
                    delta=delta,
                    suggested_name=duplicate_name(install_name, taken),
                    update=update,
                )
            )
            # Two package resources of one kind colliding with the same
            # workspace name must not both be suggested `"(copy)"` — the
            # second install would 409 on the first's rename.
            taken.add(collisions[-1].suggested_name)

    return collisions


# -- resolution ---------------------------------------------------------------


@dataclass
class ResourcePlan:
    """What the install path should do with one package resource."""

    action: str  # "create" | "reuse" | "update"
    name: str  # the workspace name to create under (unchanged unless renamed)
    target_id: str | None = None  # the resource to bind to or update
    apply_delta: bool = False  # agents only — mutate the reused agent
    delta: AgentDelta | None = None


InstallPlan = dict[tuple[str, str], ResourcePlan]  # (kind, package slug) -> plan


async def resolve_dispositions(
    conn: AsyncConnection,
    workspace_id: str,
    package: TemplatePackage,
    dispositions: dict[str, dict[str, Any]],
    *,
    mode: str = "install",
) -> InstallPlan:
    """Turn the caller's `dispositions` map into a per-resource plan, filling
    in the ones they did not answer.

    **An unanswered collision renames**. That is a deliberate
    behaviour change: the same install used to fail with `resource_exists`.
    It is strictly more permissive — nothing that installed before stops
    installing — but it is a change to the import pipeline, called out in the
    commit.

    Every disposition is re-validated here rather than trusted from the
    wizard: `inspect` and `import` are two separate requests, and the
    workspace can change between them.
    """
    collisions = await detect_collisions(conn, workspace_id, package, mode=mode)
    kinds = PROMOTE_KINDS if mode == "promote" else COLLIDING_KINDS
    by_key = {c.key: c for c in collisions}

    for key in dispositions:
        if key not in by_key:
            # Not an error to be safe about quietly: a disposition for a
            # resource that does not collide means the client is working from
            # a stale inspect, and silently ignoring it would install
            # something other than what the user was shown.
            raise TemplateError(
                "disposition_invalid",
                f"{key!r} is not a collision in this package — re-inspect and try again",
            )

    plan: InstallPlan = {}
    # Renames draw from the same pool the suggestions were computed against,
    # so a rename and an auto-rename in one install cannot land on one name.
    taken_by_kind: dict[str, set[str]] = {}

    for collision in collisions:
        chosen = dispositions.get(collision.key) or {}
        # In promote mode an unanswered update-able collision updates —
        # that is what promoting means. Everywhere else it still renames.
        action = str(chosen.get("action") or ("update" if collision.update else "rename"))
        if action not in ("rename", "reuse", "update"):
            raise TemplateError(
                "disposition_invalid",
                f"{collision.key!r}: action must be 'rename', 'reuse' or 'update', got {action!r}",
            )

        if action == "update":
            if not collision.update:
                raise TemplateError(
                    "disposition_invalid",
                    f"{collision.key!r}: update is offered only when promoting, and only"
                    " for what an earlier promotion of this workflow created",
                )
            target_id = str(chosen.get("target_id") or collision.existing_id)
            if target_id != collision.existing_id:
                raise TemplateError(
                    "disposition_invalid",
                    f"{collision.key!r}: target_id must be the matched "
                    f"{_wire_kind(collision.kind)} {collision.existing_id}",
                )
            plan[(collision.kind, collision.package_name)] = ResourcePlan(
                action="update", name=collision.existing_name, target_id=collision.existing_id
            )
            continue

        if action == "rename":
            taken = taken_by_kind.setdefault(
                collision.kind,
                {
                    str(row.name)
                    for row in await _existing_names(conn, workspace_id, kinds[collision.kind])
                },
            )
            name = str(chosen.get("name") or "").strip() or collision.suggested_name
            if name in taken:
                # Includes the case where the client echoed back a suggestion
                # that has since been taken by another install.
                name = duplicate_name(collision.install_name, taken)
            taken.add(name)
            plan[(collision.kind, collision.package_name)] = ResourcePlan(
                action="create", name=name
            )
            continue

        if collision.reuse in ("unavailable", "blocked"):
            raise TemplateError(
                "disposition_invalid",
                f"{collision.key!r}: this resource cannot be reused — "
                f"{collision.reuse_blocked_reason}",
            )
        target_id = str(chosen.get("target_id") or "")
        if target_id != collision.existing_id:
            # The only reusable target is the one that actually collided; a
            # different id would be an unrelated resource the user never saw
            # named on the screen they consented on.
            raise TemplateError(
                "disposition_invalid",
                f"{collision.key!r}: target_id must be the colliding "
                f"{_wire_kind(collision.kind)} {collision.existing_id}",
            )
        apply_delta = bool(chosen.get("apply_delta"))
        if apply_delta and collision.kind != "Agent":
            raise TemplateError(
                "disposition_invalid",
                f"{collision.key!r}: apply_delta applies to agents only",
            )
        plan[(collision.kind, collision.package_name)] = ResourcePlan(
            action="reuse",
            name=collision.existing_name,
            target_id=collision.existing_id,
            apply_delta=apply_delta,
            delta=collision.delta,
        )

    return plan
