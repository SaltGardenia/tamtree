"""Template install — everything a package becomes in the importer's workspace.

Split from `template_io` (which parses, verifies and exports packages): the
install runs one step per resource kind, in dependency order, inside the
caller's transaction. See `template_io` for the normative rules both halves
enforce.
"""

import json
import re
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_ai.skills.scan import scan_skill_markdown
from tamtree_evals import FlowFixture
from tamtree_kernel import (
    FlowDefinition,
    PluginRegistry,
    ResourceEnvelope,
    uuid7,
)
from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES

from tamtree_server.agents.crew_member_agents import materialize_blank_members
from tamtree_server.agents.pins import PIN_PARAM
from tamtree_server.flows.draft_history import record_draft_revision
from tamtree_server.flows.versioning import VERSIONED, lock_parent
from tamtree_server.flows.versioning import next_version as allocate_version
from tamtree_server.plugins.declarative import (
    DeclarativeExtensionClash,
    SpecVersionError,
    declarative_node_manifests_on,
    upsert_declarative_extension,
)
from tamtree_server.skills.provenance import upsert_source_ref
from tamtree_server.templates.package_io import (
    _KB_FIELDS,
    InstallResult,
    TemplateError,
    TemplatePackage,
    _node_manifests,
    _spec_str,
    _unique_display_name,
    check_plugin_requirements,
    declares_kb_param,
    referenced_model_slots,
    scan_package_for_secrets,
)

if TYPE_CHECKING:  # `template_collisions` imports this module, so the
    # runtime dependency stays one-way and the plan type is a type only.
    from tamtree_server.agents.api import _VersionFields
    from tamtree_server.templates.collisions import InstallPlan


def _display_name(resource: ResourceEnvelope) -> str:
    return resource.metadata.display_name or resource.metadata.name


async def _apply_agent_delta(
    conn: AsyncConnection,
    workspace_id: str,
    agent_id: str,
    *,
    skill_version_ids: list[str],
    policy_ids: list[str],
) -> None:
    """Attach this package's skills and policies to an agent the
    workspace already owns, as a **new version** of that agent.

    Reached only when the installer ticked `apply_delta` on a reuse — never a
    default and never implicit, because it mutates a resource the template did
    not create. Everything else about the agent copies forward untouched
    (`_SELECT` LEFT-JOINs its active version, so an agent with no version yet
    reads as the column defaults rather than failing here); attachments are
    appended in the template's order and de-duplicated, so applying the same
    delta twice is a no-op rather than a doubled skill list.
    """
    from tamtree_server.agents.api import _SELECT, _ids, _insert_version, _tool_flag_map
    from tamtree_server.agents.api import _VersionFields as _AgentVersionFields

    # Locked before the base is read, as the agent editor's save does.
    await lock_parent(conn, "agents", agent_id)

    base = (
        await conn.execute(
            text(f"{_SELECT} WHERE a.id = :id AND a.workspace_id = :ws"),
            {"id": agent_id, "ws": workspace_id},
        )
    ).first()
    if base is None:
        # Re-validated at `resolve_dispositions`; a disappearance between then
        # and here is the same race the IntegrityError guard covers.
        raise TemplateError(
            "disposition_invalid",
            f"agent {agent_id} is no longer available to reuse — re-inspect and retry",
        )

    def merged(current: object, additions: list[str]) -> list[str]:
        existing = _ids(current)
        return existing + [item for item in additions if item not in existing]

    tool_ids = _ids(base.tool_ids)
    tool_flags = _tool_flag_map(base.tool_ids, base.tool_allow_autonomous)
    fields = _AgentVersionFields(
        instructions=str(base.instructions or ""),
        model_profile_id=str(base.model_profile_id) if base.model_profile_id else None,
        persona_id=str(base.persona_id) if base.persona_id else None,
        policy_ids=merged(base.policy_ids, policy_ids),
        allow_general_subagents=bool(base.allow_general_subagents),
        memory_mode=str(base.memory_mode or "long_term"),
        model_tier=str(base.model_tier) if base.model_tier else None,
        skill_version_ids=merged(base.skill_version_ids, skill_version_ids),
        tool_ids=tool_ids,
        # Copied forward exactly, never re-derived: an install must not be able
        # to grant a tool autonomy the user did not already give it.
        tool_allow_autonomous={tid: True for tid in tool_ids if tool_flags.get(tid)},
        knowledge_base_ids=_ids(base.knowledge_base_ids),
    )
    new_version = await allocate_version(conn, "agents", agent_id)
    version_id = await _insert_version(
        conn,
        workspace_id=workspace_id,
        agent_id=agent_id,
        version=new_version,
        fields=fields,
    )
    await conn.execute(
        text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
        {"vid": version_id, "id": agent_id},
    )


async def install_template_package(
    conn: AsyncConnection,
    workspace_id: str,
    registry: PluginRegistry,
    package: TemplatePackage,
    *,
    credential_map: dict[str, str],
    model_map: dict[str, str],
    plan: "InstallPlan | None" = None,
    store: Any = None,
) -> InstallResult:
    """Install every resource as a draft inside the caller's workspace-scoped
    transaction. Fail-closed: any invalid resource (or a skill whose inline
    scan quarantines it) aborts the whole install. Returns the created ids —
    the API layer dispatches the async skill scans post-commit.

    `plan` is `resolve_dispositions`' answer for every name that
    collides with something already in the workspace: rename to a free name,
    or bind to the existing resource. Absent, nothing collides — or the caller
    is an earlier one, and the `IntegrityError` guard below still catches it.
    In promote mode the plan can also say `update`: write the package's
    version onto the existing resource as a new draft or version.

    `store` is the workspace object store a package's carried assets are
    written to; only a package that carries files needs one.
    """
    try:
        return await _install_template_package(
            conn,
            workspace_id,
            registry,
            package,
            credential_map=credential_map,
            model_map=model_map,
            plan=plan or {},
            store=store,
        )
    except IntegrityError as error:
        # Resolves collisions before the insert, so reaching here now means
        # a genuine race: something took the name between `resolve_dispositions`
        # reading it and this transaction committing. Kept — and kept phrased
        # as a user action — because a race must not surface as a 500, but it
        # is no longer the ordinary path it was.
        match = re.search(r'unique constraint "(\w+)_workspace_id_name_key"', str(error.orig))
        raise TemplateError(
            "resource_exists",
            "a resource in this template was created by someone else while this "
            "install was running — inspect the package again and retry",
            detail=[match.group(1)] if match else None,
        ) from error


async def _install_template_package(
    conn: AsyncConnection,
    workspace_id: str,
    registry: PluginRegistry,
    package: TemplatePackage,
    *,
    credential_map: dict[str, str],
    model_map: dict[str, str],
    plan: "InstallPlan",
    store: Any = None,
) -> InstallResult:
    check_plugin_requirements(package, registry)
    scan_package_for_secrets(package)  # Import re-verifies
    profile_names = await _check_bindings(conn, package, credential_map, model_map)

    install = _Installer(conn, workspace_id, plan)
    # The order is load-bearing: each step resolves references to what the
    # steps before it installed — an agent to its persona, policies and skills,
    # a flow to its agents, knowledge bases, assets and `Node` resources.
    await _install_personas(install, package)
    await _install_policies(install, package)
    await _install_skills(install, package)
    await _install_knowledge_bases(install, package)
    await _install_declarative_extensions(install, package, registry)
    await _install_agents(install, package, model_map)
    app_ids = await _required_app_ids(conn, package)
    asset_ids_by_name = await _install_assets(install, package, store)
    await _install_flows(
        install,
        package,
        registry,
        _FlowBindings(
            credential_map=credential_map,
            profile_names=profile_names,
            app_ids=app_ids,
            asset_ids_by_name=asset_ids_by_name,
        ),
    )
    await _install_eval_suites(conn, workspace_id, package, plan, install.result, profile_names)
    return install.result


async def _check_bindings(
    conn: AsyncConnection,
    package: TemplatePackage,
    credential_map: dict[str, str],
    model_map: dict[str, str],
) -> dict[str, str]:
    """Refuse an install whose credential or model slots are unbound or bound
    to the wrong thing. Returns slot -> the importer's model profile name."""
    requires = package.manifest.spec.requires
    for slot in requires.credentials:
        credential_id = credential_map.get(slot.slot)
        if credential_id is None:
            raise TemplateError("mapping_incomplete", f"credential slot {slot.slot!r} is not bound")
        row = (
            await conn.execute(
                text("SELECT type FROM credentials WHERE id = :id"), {"id": credential_id}
            )
        ).first()
        if row is None:
            raise TemplateError("mapping_invalid", f"credential {credential_id} not found")
        if str(row.type) != slot.type:
            raise TemplateError(
                "mapping_invalid",
                f"credential slot {slot.slot!r} needs type {slot.type!r}, got {row.type!r}",
            )
    profile_names: dict[str, str] = {}  # slot -> importer profile name
    used_model_slots = referenced_model_slots(package)
    for model_slot_req in requires.models:
        profile_id = model_map.get(model_slot_req.slot)
        if profile_id is None:
            if model_slot_req.slot not in used_model_slots:
                # Declared but unused — catalog metadata, not a binding the
                # install needs. Leaving it out of `profile_names` means the
                # flow-node rewrite simply doesn't fire for it.
                continue
            raise TemplateError(
                "mapping_incomplete", f"model slot {model_slot_req.slot!r} is not bound"
            )
        row = (
            await conn.execute(
                text("SELECT name FROM model_profiles WHERE id = :id"), {"id": profile_id}
            )
        ).first()
        if row is None:
            raise TemplateError("mapping_invalid", f"model profile {profile_id} not found")
        profile_names[model_slot_req.slot] = str(row.name)
    return profile_names


@dataclass
class _Installer:
    """What every step of one install shares: the caller's transaction, the
    collision plan, and the ids installed so far."""

    conn: AsyncConnection
    workspace_id: str
    plan: "InstallPlan"
    result: InstallResult = field(default_factory=InstallResult)

    def planned_name(
        self, kind: str, resource: ResourceEnvelope, default: str | None = None
    ) -> str | None:
        """The name to create this resource under, or `None` when the
        plan says to bind to an existing one instead. Every colliding kind
        asks this immediately before its INSERT, so rename and reuse are one
        decision made in one place rather than five.

        `default` is the name the kind would have used before — every kind
        but `Skill` takes `display_name or name`, while a skill takes the one
        parsed out of its markdown. `template_collisions.install_name_of` is
        the other half of that rule and has to agree with it.
        """
        entry = self.plan.get((kind, resource.metadata.name))
        if entry is None:
            return default if default is not None else _display_name(resource)
        if entry.action == "reuse":
            # The existing id goes into the same map a created one would, so
            # every downstream `_resolve_ref` resolves without knowing which
            # happened. `reused` is what keeps provenance honest about it.
            self.result.reused.add((kind, resource.metadata.name))
            return None
        return entry.name

    def update_target(self, kind: str, resource: ResourceEnvelope) -> str | None:
        """The existing resource the plan says to write a new draft
        or version onto, or `None`. Asked before `planned_name`, which would
        otherwise read an update as a create under the existing name."""
        entry = self.plan.get((kind, resource.metadata.name))
        if entry is None or entry.action != "update":
            return None
        self.result.updated.add((kind, resource.metadata.name))
        return str(entry.target_id)

    async def next_version(self, table: str, column: str, owner_id: str) -> int:
        # `table`/`column` are literals at every call site, never input; they
        # name a versions table, so map back to its parent to lock it.
        parent = next(p for p, tc in VERSIONED.items() if tc == (table, column))
        await lock_parent(self.conn, parent, owner_id)
        return await allocate_version(self.conn, parent, owner_id)

    async def add_content_version(
        self, kind: str, owner_id: str, content_md: str, extra: dict[str, Any] | None = None
    ) -> str:
        """A new active version of a persona or policy — how promote updates
        versioned content without touching its history."""
        table, versions, column = {
            "Persona": ("personas", "persona_versions", "persona_id"),
            "Policy": ("policies", "policy_versions", "policy_id"),
        }[kind]
        version_id = str(uuid7())
        await self.conn.execute(
            text(
                f"INSERT INTO {versions} (id, workspace_id, {column}, version, content_md)"
                " VALUES (:id, :ws, :owner, :version, :content_md)"
            ),
            {
                "id": version_id,
                "ws": self.workspace_id,
                "owner": owner_id,
                "version": await self.next_version(versions, column, owner_id),
                "content_md": content_md,
                **(extra or {}),
            },
        )
        await self.conn.execute(
            text(f"UPDATE {table} SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": owner_id},
        )
        return version_id


async def _install_personas(install: _Installer, package: TemplatePackage) -> None:
    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    for persona in package.by_kind("Persona"):
        target = install.update_target("Persona", persona)
        if target is not None:
            await install.add_content_version("Persona", target, _spec_str(persona, "content_md"))
            result.personas[persona.metadata.name] = target
            continue
        name = install.planned_name("Persona", persona)
        if name is None:
            result.personas[persona.metadata.name] = str(
                install.plan[("Persona", persona.metadata.name)].target_id
            )
            continue
        persona_id, version_id = str(uuid7()), str(uuid7())
        await conn.execute(
            text("INSERT INTO personas (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": persona_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO persona_versions (id, workspace_id, persona_id, version, content_md)"
                " VALUES (:id, :ws, :persona_id, 1, :content_md)"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "persona_id": persona_id,
                "content_md": _spec_str(persona, "content_md"),
            },
        )
        await conn.execute(
            text("UPDATE personas SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": persona_id},
        )
        result.personas[persona.metadata.name] = persona_id


async def _install_policies(install: _Installer, package: TemplatePackage) -> None:
    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    for policy in package.by_kind("Policy"):
        target = install.update_target("Policy", policy)
        if target is not None:
            # Content only: enforcement stays whatever the importer chose for
            # it — a promotion never makes a policy mandatory.
            await install.add_content_version("Policy", target, _spec_str(policy, "content_md"))
            result.policies[policy.metadata.name] = target
            continue
        name = install.planned_name("Policy", policy)
        if name is None:
            result.policies[policy.metadata.name] = str(
                install.plan[("Policy", policy.metadata.name)].target_id
            )
            continue
        policy_id, version_id = str(uuid7()), str(uuid7())
        # always advisory: mandatory enforcement is the importer's own
        # owner/admin decision, never imported content's
        await conn.execute(
            text(
                "INSERT INTO policies (id, workspace_id, name, enforcement)"
                " VALUES (:id, :ws, :name, 'advisory')"
            ),
            {"id": policy_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO policy_versions (id, workspace_id, policy_id, version, content_md)"
                " VALUES (:id, :ws, :policy_id, 1, :content_md)"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "policy_id": policy_id,
                "content_md": _spec_str(policy, "content_md"),
            },
        )
        await conn.execute(
            text("UPDATE policies SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": policy_id},
        )
        result.policies[policy.metadata.name] = policy_id


async def _install_skills(install: _Installer, package: TemplatePackage) -> None:
    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    for skill in package.by_kind("Skill"):
        content_md = _spec_str(skill, "content_md")
        try:
            parsed = parse_skill_markdown(content_md)
        except SkillMarkdownError as error:
            raise TemplateError(
                "template_invalid", f"skill {skill.metadata.name!r}: {error}"
            ) from error
        scan = scan_skill_markdown(content_md)
        if scan.status != "clean":
            # fail-closed: a skill the inline scan quarantines can never
            # attach, so the whole install aborts with the findings
            raise TemplateError(
                "template_skill_quarantined",
                f"skill {skill.metadata.name!r} failed the security scan",
                detail=[f"{f.rule} — {f.detail}" for f in scan.findings],
            )
        # Promote writes a new version onto the skill the last promotion
        # created — scanned inline above and re-scanned async after commit like
        # any imported skill, never a silent swap.
        update_skill_id = install.update_target("Skill", skill)
        if update_skill_id is not None:
            skill_id, version_id = update_skill_id, str(uuid7())
            skill_version = await install.next_version("skill_versions", "skill_id", skill_id)
        else:
            # Reuse is never offered for skills and
            # `resolve_dispositions` rejects it, so this is always a name —
            # renamed or as authored.
            skill_name = install.planned_name("Skill", skill, parsed.name) or parsed.name
            skill_id, version_id = str(uuid7()), str(uuid7())
            skill_version = 1
            await conn.execute(
                text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :ws, :name)"),
                {"id": skill_id, "ws": workspace_id, "name": skill_name},
            )
        await conn.execute(
            text(
                "INSERT INTO skill_versions (id, workspace_id, skill_id, version, content_md,"
                " description, scan_status, scan_findings)"
                " VALUES (:id, :ws, :skill_id, :version, :content_md, :description, :status,"
                " CAST('[]' AS jsonb))"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "skill_id": skill_id,
                "version": skill_version,
                "content_md": content_md,
                "description": parsed.description,
                "status": scan.status,
            },
        )
        await conn.execute(
            text("UPDATE skills SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": skill_id},
        )
        # Provenance: "from template" is a server-set kind, recorded here
        # so the skills page can say where an installed skill came from — with
        # the package name, so it says *which* template rather than just "a
        # template".
        await upsert_source_ref(
            conn,
            workspace_id,
            skill_id,
            kind="template",
            source_name=package.manifest.metadata.name,
        )
        result.skills[skill.metadata.name] = skill_id
        result.skill_versions[skill.metadata.name] = version_id


async def _install_knowledge_bases(install: _Installer, package: TemplatePackage) -> None:
    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    for kb in package.by_kind("KnowledgeBase"):
        update_kb_id = install.update_target("KnowledgeBase", kb)
        if update_kb_id is not None:
            # Config only, as on create: the documents prod ingested
            # stay exactly where they are.
            spec = {name: kb.spec.get(name) for name in _KB_FIELDS}
            await conn.execute(
                text(
                    "UPDATE knowledge_bases SET description = :description,"
                    " chunk_target_tokens = :chunk_target_tokens,"
                    " chunk_overlap_pct = :chunk_overlap_pct, retriever_mode = :retriever_mode,"
                    " retriever_top_k = :retriever_top_k,"
                    " retriever_min_score = :retriever_min_score,"
                    " retriever_filters = CAST(:retriever_filters AS jsonb) WHERE id = :id"
                ),
                {
                    "id": update_kb_id,
                    "description": spec.get("description") or "",
                    "chunk_target_tokens": spec.get("chunk_target_tokens") or 800,
                    "chunk_overlap_pct": spec.get("chunk_overlap_pct") or 15,
                    "retriever_mode": spec.get("retriever_mode") or "hybrid",
                    "retriever_top_k": spec.get("retriever_top_k") or 5,
                    "retriever_min_score": spec.get("retriever_min_score"),
                    "retriever_filters": json.dumps(spec.get("retriever_filters") or {}),
                },
            )
            result.knowledge_bases[kb.metadata.name] = update_kb_id
            continue
        kb_name = install.planned_name("KnowledgeBase", kb)
        if kb_name is None:
            result.knowledge_bases[kb.metadata.name] = str(
                install.plan[("KnowledgeBase", kb.metadata.name)].target_id
            )
            continue
        kb_id = str(uuid7())
        spec = {name: kb.spec.get(name) for name in _KB_FIELDS}
        await conn.execute(
            text(
                # Unbound — no `backing`, no store. A template never
                # decides where a customer's data goes; the KB refuses ingest and
                # search with `needs_storage` until someone binds it.
                "INSERT INTO knowledge_bases (id, workspace_id, name, description,"
                " embed_profile, chunk_target_tokens, chunk_overlap_pct, retriever_mode,"
                " retriever_top_k, retriever_min_score, retriever_filters)"
                " VALUES (:id, :ws, :name, :description, '', :chunk_target_tokens,"
                " :chunk_overlap_pct, :retriever_mode, :retriever_top_k, :retriever_min_score,"
                " CAST(:retriever_filters AS jsonb))"
            ),
            {
                "id": kb_id,
                "ws": workspace_id,
                "name": kb_name,
                "description": spec.get("description") or "",
                "chunk_target_tokens": spec.get("chunk_target_tokens") or 800,
                "chunk_overlap_pct": spec.get("chunk_overlap_pct") or 15,
                "retriever_mode": spec.get("retriever_mode") or "hybrid",
                "retriever_top_k": spec.get("retriever_top_k") or 5,
                "retriever_min_score": spec.get("retriever_min_score"),
                "retriever_filters": json.dumps(spec.get("retriever_filters") or {}),
            },
        )
        result.knowledge_bases[kb.metadata.name] = kb_id


async def _install_declarative_extensions(
    install: _Installer, package: TemplatePackage, registry: PluginRegistry
) -> None:
    """The declarative extensions a package can carry. One loop over both kinds
    (`Node` included) rather than a block each: the install rules — validate
    here so a malformed spec fails the install rather than the first *use*,
    refuse a code-tier clash, refuse an unbumped version — are
    family-agnostic, and two copies of them would drift."""
    result = install.result
    for kind, family, model, installed in (
        ("KnowledgeSource", GROUP_KNOWLEDGE_SOURCES, KnowledgeSourceSpec, result.knowledge_sources),
        ("Node", GROUP_NODES, DeclarativeNodeSpec, result.nodes),
    ):
        for resource in package.by_kind(kind):
            try:
                spec_model = model.model_validate(resource.spec)
            except ValidationError as error:
                raise TemplateError(
                    "template_invalid",
                    f"{kind} {resource.metadata.name!r} is not a valid spec",
                    detail=str(error),
                ) from error
            try:
                row_id = await upsert_declarative_extension(
                    install.conn,
                    workspace_id=install.workspace_id,
                    family=family,
                    name=spec_model.kind,
                    spec=resource.spec,
                    registry=registry,
                    managed_by=resource.metadata.managed_by,
                )
            except DeclarativeExtensionClash as error:
                raise TemplateError("declarative_extension_clash", str(error)) from error
            except SpecVersionError as error:
                # The upgrade path: re-importing a package over an
                # installed extension is the case versions exist for. A package
                # carrying changed content at the same or a lower version is
                # refused with both versions named, so the publisher learns
                # before the consumer does.
                raise TemplateError("spec_version_not_bumped", str(error)) from error
            installed[resource.metadata.name] = row_id


def _agent_refs(
    agent_name: str, spec: dict[str, Any], key: str, installed: dict[str, str], kind: str
) -> list[str]:
    refs = spec.get(key) or []
    if not isinstance(refs, list):
        raise TemplateError("template_invalid", f"agent {agent_name!r}: {key} must be a list")
    resolved = []
    for ref in refs:
        target = installed.get(str(ref))
        if target is None:
            raise TemplateError(
                "template_invalid",
                f"agent {agent_name!r} references unknown {kind} {ref!r}",
            )
        resolved.append(target)
    return resolved


def _agent_version_fields(
    result: InstallResult, agent: ResourceEnvelope, model_map: dict[str, str]
) -> "_VersionFields":
    """The agent version a package's agent installs as, with every reference
    resolved to what this install created or bound."""
    from tamtree_server.agents.api import _VersionFields

    spec = agent.spec
    model_slot = spec.get("model_slot")
    model_profile_id = model_map.get(str(model_slot)) if model_slot else None
    if model_slot and model_profile_id is None:
        raise TemplateError("mapping_incomplete", f"model slot {model_slot!r} is not bound")

    persona_ref = spec.get("persona")
    agent_persona_id: str | None = None
    if persona_ref:
        agent_persona_id = result.personas.get(str(persona_ref))
        if agent_persona_id is None:
            raise TemplateError(
                "template_invalid",
                f"agent {agent.metadata.name!r} references unknown persona {persona_ref!r}",
            )
    return _VersionFields(
        instructions=_spec_str(agent, "instructions"),
        model_profile_id=model_profile_id,
        persona_id=agent_persona_id,
        policy_ids=_agent_refs(agent.metadata.name, spec, "policies", result.policies, "policy"),
        allow_general_subagents=bool(spec.get("allow_general_subagents", False)),
        memory_mode=str(spec.get("memory_mode") or "long_term"),
        model_tier=str(spec["model_tier"]) if spec.get("model_tier") else None,
        skill_version_ids=_agent_refs(
            agent.metadata.name, spec, "skills", result.skill_versions, "skill"
        ),
        tool_ids=[],  # tools are environment-bound; the importer reconnects
        tool_allow_autonomous={},  # nothing attached yet, so nothing to opt out
        knowledge_base_ids=_agent_refs(
            agent.metadata.name,
            spec,
            "knowledge_bases",
            result.knowledge_bases,
            "knowledge base",
        ),
    )


async def _update_agent(install: _Installer, agent_id: str, fields: "_VersionFields") -> None:
    """A new active version carrying the package's config. Tools
    are environment-bound, so the agent keeps the ones prod attached
    (and their autonomy flags) rather than losing them to a package
    that never carries any."""
    from tamtree_server.agents.api import _SELECT as _AGENT_SELECT
    from tamtree_server.agents.api import _insert_version, _tool_flag_map

    conn = install.conn
    base = (await conn.execute(text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": agent_id})).first()
    if base is not None:
        fields = dataclass_replace(
            fields,
            tool_ids=[str(tid) for tid in base.tool_ids or []],
            tool_allow_autonomous=_tool_flag_map(base.tool_ids, base.tool_allow_autonomous),
        )
    version_id = await _insert_version(
        conn,
        workspace_id=install.workspace_id,
        agent_id=agent_id,
        version=await install.next_version("agent_versions", "agent_id", agent_id),
        fields=fields,
    )
    await conn.execute(
        text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
        {"vid": version_id, "id": agent_id},
    )


async def _bind_existing_agent(install: _Installer, agent: ResourceEnvelope) -> str:
    """The id of the existing agent the plan reuses, after applying the
    delta the user consented to, if any."""
    result = install.result
    entry = install.plan[("Agent", agent.metadata.name)]
    existing_agent_id = str(entry.target_id)
    if entry.apply_delta:
        # The second consent, and the only place an install writes
        # to a resource the workspace already owned. It attaches the
        # skills and policies *this package brought* — the ones the
        # existing agent was missing — as a new version, so the change
        # is visible in the agent's own history and revertible there.
        # Only what the delta named — not every attachment the
        # package's agent carries. The consent line itemised the
        # missing ones ("Also add 2 skills"); re-attaching a skill the
        # agent already had, as this package's freshly renamed copy of
        # it, would apply a change the user was never shown.
        delta = entry.delta
        await _apply_agent_delta(
            install.conn,
            install.workspace_id,
            existing_agent_id,
            skill_version_ids=[
                result.skill_versions[ref]
                for ref in (delta.missing_skill_refs if delta else [])
                if ref in result.skill_versions
            ],
            policy_ids=[
                result.policies[ref]
                for ref in (delta.missing_policy_refs if delta else [])
                if ref in result.policies
            ],
        )
    return existing_agent_id


async def _install_agents(
    install: _Installer, package: TemplatePackage, model_map: dict[str, str]
) -> None:
    from tamtree_server.agents.api import _insert_version

    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    for agent in package.by_kind("Agent"):
        fields = _agent_version_fields(result, agent, model_map)
        update_agent_id = install.update_target("Agent", agent)
        if update_agent_id is not None:
            await _update_agent(install, update_agent_id, fields)
            result.agents[agent.metadata.name] = update_agent_id
            continue
        agent_name = install.planned_name("Agent", agent)
        if agent_name is None:
            result.agents[agent.metadata.name] = await _bind_existing_agent(install, agent)
            continue
        agent_id = str(uuid7())
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": agent_name},
        )
        version_id = await _insert_version(
            conn, workspace_id=workspace_id, agent_id=agent_id, version=1, fields=fields
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
        result.agents[agent.metadata.name] = agent_id


async def _required_app_ids(conn: AsyncConnection, package: TemplatePackage) -> dict[str, str]:
    """An App step needs its App deployed here first, at every
    version the package's steps pin. Refused before any flow is written, with
    the App named, rather than installing a step that fails on its first run.
    Returns slug -> this workspace's App id."""
    app_ids: dict[str, str] = {}
    for app_req in package.manifest.spec.requires.apps:
        app_row = (
            await conn.execute(
                text("SELECT id FROM apps WHERE slug = :slug"), {"slug": app_req.slug}
            )
        ).first()
        if app_row is None:
            raise TemplateError(
                "app_missing",
                f"this workflow runs the App {app_req.slug!r}, which this workspace does"
                " not have — deploy it here first, then import again",
            )
        for pinned in app_req.versions:
            has_version = (
                await conn.execute(
                    text("SELECT 1 FROM app_versions WHERE app_id = :id AND version = :v"),
                    {"id": app_row.id, "v": pinned},
                )
            ).first()
            if has_version is None:
                raise TemplateError(
                    "app_missing",
                    f"this workflow runs version {pinned} of the App {app_req.slug!r},"
                    " which this workspace has not published",
                )
        app_ids[app_req.slug] = str(app_row.id)
    return app_ids


async def _install_assets(
    install: _Installer, package: TemplatePackage, store: Any
) -> dict[str, str]:
    """Carried files go into the Asset Library before the flows that load
    them. Content-addressed, so an identical file already here is reused —
    which is why the step is pointed at the resulting *id* rather than
    the name it travelled under: a dedupe hit keeps its own name.
    Returns display name -> asset id."""
    result = install.result
    asset_ids_by_name: dict[str, str] = {}
    for asset in package.by_kind("Asset"):
        if store is None:
            raise TemplateError(
                "template_invalid", "this package carries files, which needs the object store"
            )
        from tamtree_engine.assets import create_asset

        asset_spec = asset.spec
        try:
            record = await create_asset(
                install.conn,
                store,
                install.workspace_id,
                data=package.files[str(asset_spec["file"])],
                name=_display_name(asset),
                kind=str(asset_spec["asset_kind"]),
                mime_type=str(asset_spec["mime_type"]),
                metadata={"template": package.manifest.metadata.name},
            )
        except ValueError as error:
            raise TemplateError(
                "template_invalid", f"asset {asset.metadata.name!r}: {error}"
            ) from error
        if record.deduped:
            result.reused.add(("Asset", asset.metadata.name))
        result.assets[asset.metadata.name] = record.id
        asset_ids_by_name[_display_name(asset)] = record.id
    return asset_ids_by_name


@dataclass
class _FlowBindings:
    """What a flow's steps are rewritten against besides the installed
    resources: the importer's slot bindings and the ids resolved for them."""

    credential_map: dict[str, str]
    profile_names: dict[str, str]  # model slot -> importer profile name
    app_ids: dict[str, str]  # App slug -> id
    asset_ids_by_name: dict[str, str]


def _rewrite_ai_root_params(
    flow_name: str, params: dict[str, Any], result: InstallResult, profile_names: dict[str, str]
) -> None:
    agent_ref = params.get("agent_id")
    if agent_ref:
        mapped_agent_id = result.agents.get(str(agent_ref))
        if mapped_agent_id is None:
            raise TemplateError(
                "template_invalid",
                f"flow {flow_name!r} references unknown agent {agent_ref!r}",
            )
        params["agent_id"] = mapped_agent_id
    params.pop(PIN_PARAM, None)
    skills_ref = params.get("skills")
    if isinstance(skills_ref, list) and skills_ref:
        params["skills"] = [
            _resolve_ref(flow_name, ref, result.skill_versions, "skill") for ref in skills_ref
        ]
    members = params.get("members")
    if not isinstance(members, list):
        return
    for member in members:
        if not isinstance(member, dict):
            continue
        member.pop(PIN_PARAM, None)
        member_ref = member.get("agent_id")
        if member_ref:
            mapped_member_agent = result.agents.get(str(member_ref))
            if mapped_member_agent is None:
                raise TemplateError(
                    "template_invalid",
                    f"flow {flow_name!r} member"
                    f" {member.get('name')!r} references unknown agent"
                    f" {member_ref!r}",
                )
            member["agent_id"] = mapped_member_agent
        if member.get("model_profile"):
            member_slot = str(member["model_profile"])
            if member_slot in profile_names:
                member["model_profile"] = profile_names[member_slot]


def _rewrite_flow_refs(
    flow_name: str, params: dict[str, Any], node_type: str, flows: dict[str, str]
) -> None:
    # Both node types name their child flow in the same param, and both
    # halves of the slug round-trip have to agree — a loop whose body
    # arrived as a slug would fail at run time, not at install.
    if node_type in ("tamtree.subworkflow", "tamtree.loop") and params.get("flow_id"):
        params["flow_id"] = _resolve_flow_ref(flow_name, str(params["flow_id"]), flows)
    if node_type == "tamtree.crew" and params.get("crew_flow_id"):
        params["crew_flow_id"] = _resolve_flow_ref(flow_name, str(params["crew_flow_id"]), flows)


def _rewrite_install_node(
    flow_name: str,
    node: dict[str, Any],
    manifest: Any,
    result: InstallResult,
    bindings: _FlowBindings,
) -> None:
    """Point one step of an installing flow at this workspace: package names
    become the ids they were installed under, slots become the importer's
    bindings."""
    params = node["params"]
    if manifest is not None and manifest.kind == "ai_root":
        _rewrite_ai_root_params(flow_name, params, result, bindings.profile_names)
    # The other half of the slug round-trip — the base named in
    # the package resolves to the id it was installed under, so the
    # step indexes into (or searches) the KB that arrived with it.
    if declares_kb_param(manifest) and params.get("kb_id"):
        params["kb_id"] = _resolve_ref(
            flow_name, str(params["kb_id"]), result.knowledge_bases, "knowledge base"
        )
    _rewrite_flow_refs(flow_name, params, node["type"], result.flows)
    profile_param = params.get("model_profile")
    if isinstance(profile_param, str) and profile_param in bindings.profile_names:
        params["model_profile"] = bindings.profile_names[profile_param]
    if node["type"] == "tamtree.app":
        app_ref = params.get("app_id")
        if isinstance(app_ref, str) and app_ref in bindings.app_ids:
            params["app_id"] = bindings.app_ids[app_ref]
    if node["type"] == "tamtree.load_asset" and not params.get("asset_id"):
        asset_name = params.get("name")
        if isinstance(asset_name, str) and asset_name in bindings.asset_ids_by_name:
            params["asset_id"] = bindings.asset_ids_by_name[asset_name]
            params["name"] = ""
    for cred_type, cred_slot in list(node.get("credentials", {}).items()):
        mapped_credential_id = bindings.credential_map.get(str(cred_slot))
        if mapped_credential_id is None:
            raise TemplateError(
                "mapping_incomplete",
                f"flow {flow_name!r} needs credential slot {cred_slot!r} bound",
            )
        node["credentials"][cred_type] = mapped_credential_id


def _rewrite_install_definition(
    flow: ResourceEnvelope,
    manifests: dict[str, Any],
    result: InstallResult,
    bindings: _FlowBindings,
) -> dict[str, Any]:
    """The package's flow definition, cleared of environment-bound state and
    rewritten to point at this workspace."""
    try:
        definition = FlowDefinition.model_validate(flow.spec)
    except ValueError as error:
        raise TemplateError("template_invalid", f"flow {flow.metadata.name!r}: {error}") from error
    data = definition.model_dump()
    data["pinned_data"] = {}
    data["settings"]["test_data_sources"] = {}
    error_ref = data["settings"].get("error_flow_id")
    if error_ref:
        data["settings"]["error_flow_id"] = _resolve_flow_ref(
            flow.metadata.name, error_ref, result.flows
        )
    for node in data["nodes"]:
        _rewrite_install_node(
            flow.metadata.name, node, manifests.get(node["type"]), result, bindings
        )
    return data


async def _install_flows(
    install: _Installer,
    package: TemplatePackage,
    registry: PluginRegistry,
    bindings: _FlowBindings,
) -> None:
    from tamtree_server.code.packages import ensure_package_sets, node_package_sets
    from tamtree_server.flows.studio_shared import _flow_routing
    from tamtree_server.v1.api import _check_skill_attachments, _validate_definition

    conn, workspace_id, result = install.conn, install.workspace_id, install.result
    # allocate every id first so cross-references resolve in one pass
    flow_resources = package.by_kind("Flow")
    update_flow_ids: dict[str, str] = {}
    for flow in flow_resources:
        # An updated flow keeps its id, so triggers, callbacks, webhook
        # URLs and run history all stay with it — the whole point of promoting.
        target = install.update_target("Flow", flow)
        if target is not None:
            update_flow_ids[flow.metadata.name] = target
        result.flows[flow.metadata.name] = target or str(uuid7())

    taken_flow_names = {
        str(row.name)
        for row in (
            await conn.execute(
                text("SELECT name FROM flows WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        )
    }

    manifests = _node_manifests(registry)
    for flow in flow_resources:
        data = _rewrite_install_definition(flow, manifests, result, bindings)
        # A package from before every member was an agent still carries
        # blank members. They become agents here, as the migration made them.
        await materialize_blank_members(conn, workspace_id, data, _display_name(flow))
        rewritten = FlowDefinition.model_validate(data)
        # On this connection: a package may install a `Node` resource and a flow
        # that uses it in the same transaction.
        _validate_definition(
            rewritten,
            registry,
            extra_manifests=await declarative_node_manifests_on(conn, workspace_id),
        )
        await _check_skill_attachments(conn, rewritten, registry)
        flow_type, task_queue = _flow_routing(rewritten)
        if flow.metadata.name in update_flow_ids:
            # The same write `git_sync._upsert_flow` makes for a push: the draft
            # is replaced and nothing else moves. The published version keeps
            # running until someone publishes this draft (never automatic),
            # and that publish is what runs the eval gate.
            await record_draft_revision(
                conn,
                workspace_id=workspace_id,
                flow_id=update_flow_ids[flow.metadata.name],
                definition=rewritten.model_dump(),
                source="import",
            )
            await conn.execute(
                text(
                    "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                    " flow_type = :flow_type, task_queue = :task_queue, updated_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "id": update_flow_ids[flow.metadata.name],
                    "flow_type": flow_type,
                    "task_queue": task_queue,
                    "definition": json.dumps(rewritten.model_dump()),
                },
            )
        else:
            flow_plan = install.plan.get(("Flow", flow.metadata.name))
            await conn.execute(
                text(
                    "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                    " draft_definition) VALUES (:id, :ws, :name, :flow_type, :task_queue,"
                    " CAST(:definition AS jsonb))"
                ),
                {
                    "id": result.flows[flow.metadata.name],
                    "ws": workspace_id,
                    "name": _unique_display_name(
                        flow_plan.name if flow_plan is not None else _display_name(flow),
                        taken_flow_names,
                    ),
                    "flow_type": flow_type,
                    "task_queue": task_queue,
                    "definition": json.dumps(rewritten.model_dump()),
                },
            )
        # The package-set rows a studio save would have created, so
        # an imported Code step resolves its packages without anyone having to
        # open and re-save the flow. Dispatch waits for the commit (API layer).
        for set_id in await ensure_package_sets(conn, workspace_id, node_package_sets(rewritten)):
            if set_id not in result.package_sets:
                result.package_sets.append(set_id)


async def _install_eval_suites(
    conn: AsyncConnection,
    workspace_id: str,
    package: TemplatePackage,
    plan: "InstallPlan",
    result: InstallResult,
    profile_names: dict[str, str],
) -> None:
    """The package's evaluation suites, attached as promotion gates on
    the flows they gated where they were exported — so publishing in the
    target workspace runs the same `PromotionWorkflow` gate.

    Reuse binds the gate to a suite already here and leaves its cases alone;
    update (promote mode) replaces the suite's cases with the package's, which
    is what re-promoting a workflow with an edited dataset should do."""
    for suite in package.by_kind("EvalSuite"):
        spec = suite.spec
        judge_slot = spec.get("judge_model_slot")
        judge = profile_names.get(str(judge_slot)) if judge_slot else None
        entry = plan.get(("EvalSuite", suite.metadata.name))
        write_cases = True
        if spec.get("suite_kind") == "flow_tests":
            # A flow's own suite is found by its flow, not
            # its name (the name is unique only among shared suites), so it
            # never collides. A flow updated by promoting already has one; the
            # package's cases replace its cases, as they replace its draft.
            suite_id = await _flow_test_suite(
                conn,
                workspace_id,
                _resolve_ref(suite.metadata.name, str(spec.get("flow")), result.flows, "flow"),
                description=str(spec.get("description") or ""),
                judge=judge,
            )
            await conn.execute(
                text("DELETE FROM eval_cases WHERE suite_id = :id"), {"id": suite_id}
            )
        elif entry is not None and entry.action == "reuse":
            suite_id = str(entry.target_id)
            result.reused.add(("EvalSuite", suite.metadata.name))
            write_cases = False
        elif entry is not None and entry.action == "update":
            suite_id = str(entry.target_id)
            result.updated.add(("EvalSuite", suite.metadata.name))
            await conn.execute(
                text(
                    "UPDATE eval_suites SET description = :description, kind = :kind,"
                    " judge_profile_name = :judge, updated_at = now() WHERE id = :id"
                ),
                {
                    "id": suite_id,
                    "description": str(spec.get("description") or ""),
                    "kind": str(spec.get("suite_kind") or "standard"),
                    "judge": judge,
                },
            )
            await conn.execute(
                text("DELETE FROM eval_cases WHERE suite_id = :id"), {"id": suite_id}
            )
        else:
            suite_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO eval_suites"
                    " (id, workspace_id, name, description, judge_profile_name, kind)"
                    " VALUES (:id, :ws, :name, :description, :judge, :kind)"
                ),
                {
                    "id": suite_id,
                    "ws": workspace_id,
                    "name": entry.name if entry is not None else _display_name(suite),
                    "description": str(spec.get("description") or ""),
                    "judge": judge,
                    "kind": str(spec.get("suite_kind") or "standard"),
                },
            )
        if write_cases:
            for case in spec.get("cases") or []:
                case_id = str(uuid7())
                if spec.get("suite_kind") == "flow_tests":
                    result.test_cases.setdefault(str(spec.get("flow")), case_id)
                await conn.execute(
                    text(
                        "INSERT INTO eval_cases"
                        " (id, workspace_id, suite_id, name, input, assertions, weight, source,"
                        " fixture) VALUES (:id, :ws, :suite_id, :name, CAST(:input AS jsonb),"
                        " CAST(:assertions AS jsonb), :weight, 'manual', CAST(:fixture AS jsonb))"
                    ),
                    {
                        "id": case_id,
                        "ws": workspace_id,
                        "suite_id": suite_id,
                        "name": str(case.get("name") or ""),
                        "input": json.dumps(case.get("input") or {}),
                        "assertions": json.dumps(case.get("assertions") or []),
                        "weight": float(case.get("weight") or 1),
                        "fixture": (
                            FlowFixture.model_validate(case["fixture"]).model_dump_json()
                            if case.get("fixture") is not None
                            else None
                        ),
                    },
                )
        for gate in spec.get("gates") or []:
            flow_id = _resolve_ref(suite.metadata.name, str(gate.get("flow")), result.flows, "flow")
            await conn.execute(
                text(
                    "INSERT INTO promotion_gates (workspace_id, flow_id, suite_id, threshold)"
                    " VALUES (:ws, :flow_id, :suite_id, :threshold)"
                    " ON CONFLICT (flow_id, suite_id) DO UPDATE SET threshold = EXCLUDED.threshold"
                ),
                {
                    "ws": workspace_id,
                    "flow_id": flow_id,
                    "suite_id": suite_id,
                    "threshold": float(gate.get("threshold", 0.9)),
                },
            )
        result.eval_suites[suite.metadata.name] = suite_id


async def _flow_test_suite(
    conn: AsyncConnection, workspace_id: str, flow_id: str, *, description: str, judge: str | None
) -> str:
    """The installed flow's `flow_tests` suite id, created when it has none —
    named as the editor names it on first save ("Tests · <flow>")."""
    flow_name = (
        await conn.execute(text("SELECT name FROM flows WHERE id = :id"), {"id": flow_id})
    ).scalar_one()
    await conn.execute(
        text(
            "INSERT INTO eval_suites"
            " (id, workspace_id, name, description, judge_profile_name, kind, flow_id)"
            " VALUES (:id, :ws, :name, :description, :judge, 'flow_tests', :flow_id)"
            " ON CONFLICT (flow_id) WHERE kind = 'flow_tests' DO UPDATE"
            " SET description = EXCLUDED.description,"
            " judge_profile_name = EXCLUDED.judge_profile_name, updated_at = now()"
        ),
        {
            "id": str(uuid7()),
            "ws": workspace_id,
            "name": f"Tests · {flow_name}",
            "description": description,
            "judge": judge,
            "flow_id": flow_id,
        },
    )
    suite_id = (
        await conn.execute(
            text("SELECT id FROM eval_suites WHERE flow_id = :id AND kind = 'flow_tests'"),
            {"id": flow_id},
        )
    ).scalar_one()
    return str(suite_id)


def _resolve_flow_ref(owner: str, ref: str, flows: dict[str, str]) -> str:
    return _resolve_ref(owner, ref, flows, "flow")


def _resolve_ref(owner: str, ref: str, installed: dict[str, str], kind: str) -> str:
    target = installed.get(str(ref))
    if target is None:
        raise TemplateError("template_invalid", f"flow {owner!r} references unknown {kind} {ref!r}")
    return target
