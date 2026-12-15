"""Template export — one flow and its dependency closure as a package.

Split from `template_io` (which parses and verifies packages): export walks
the flow's closure, rewrites every workspace id into a package-local slug or
requirement slot, and refuses to emit secret material. See `template_io`
for the normative rules.
"""

import contextlib
import hashlib
import json
import posixpath
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import (
    AppRequirement,
    CredentialSlot,
    FlowDefinition,
    ModelSlot,
    PluginRegistry,
    PluginRequirement,
    ResourceEnvelope,
    ResourceMeta,
    TemplateManifest,
    TemplateMeta,
    TemplateRequires,
    TemplateSource,
    TemplateSpec,
    ToolRequirement,
)
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES

from tamtree_server.agent_pins import PIN_PARAM
from tamtree_server.flow_refs import ERROR_FLOW, referenced_flows
from tamtree_server.template_io import (
    _KB_FIELDS,
    _KIND_DIRS,
    ASSET_DIR,
    MAX_PACKAGE_BYTES,
    TemplateError,
    TemplatePackage,
    _node_manifests,
    _numeric_version,
    _slugify,
    _unique_slug,
    declares_kb_param,
    lint_external_slot_refs,
    scan_package_for_secrets,
)

if TYPE_CHECKING:  # `template_collisions` imports this module, so the
    # runtime dependency stays one-way and the plan type is a type only.
    pass


@dataclass
class _ExportedFlow:
    """One flow of the closure, with the definition that is actually exported
    and which version it came from (`None` for the draft)."""

    id: str
    name: str
    definition: dict[str, Any]
    version: int | None


ExportVersion = str | int  # "published" | "draft" | a flow_versions.version


async def _load_flow_for_export(
    conn: AsyncConnection, flow_id: str, version: ExportVersion, warnings: list[str]
) -> _ExportedFlow | None:
    """The definition to export for one flow.

    `published` reads the active `flow_versions` row — what triggers and
    production chat actually run, and so what was tested and gated — falling
    back to the draft with a warning when nothing was ever published. A number
    reads exactly that version. `draft` is the pre-promotion behaviour, kept
    for catalog publishing, which shares this exporter."""
    row = (
        await conn.execute(
            text(
                "SELECT f.id, f.name, f.draft_definition, v.definition AS published_definition,"
                " v.version AS published_version"
                " FROM flows f LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                " WHERE f.id = :id"
            ),
            {"id": flow_id},
        )
    ).first()
    if row is None:
        return None
    if version == "draft":
        return _ExportedFlow(str(row.id), str(row.name), dict(row.draft_definition or {}), None)
    if version == "published":
        if row.published_definition is None:
            warnings.append(
                f"“{row.name}” has never been published, so its current draft was exported"
                " instead — publish it first to export exactly what you tested"
            )
            return _ExportedFlow(str(row.id), str(row.name), dict(row.draft_definition or {}), None)
        return _ExportedFlow(
            str(row.id),
            str(row.name),
            dict(row.published_definition),
            int(row.published_version),
        )
    pinned = (
        await conn.execute(
            text("SELECT definition FROM flow_versions WHERE flow_id = :id AND version = :v"),
            {"id": flow_id, "v": int(version)},
        )
    ).first()
    if pinned is None:
        raise TemplateError("not_found", f"“{row.name}” has no version {version}")
    return _ExportedFlow(str(row.id), str(row.name), dict(pinned.definition), int(version))


def definition_sha(definition: dict[str, Any]) -> str:
    """`metadata.source.content_sha`: the sha256 of a definition's canonical
    JSON, so the same version exported twice stamps the same digest."""
    canonical = json.dumps(definition, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _is_expression(value: object) -> bool:
    return isinstance(value, str) and "{{" in value


async def export_flow_package(  # noqa: C901, PLR0912, PLR0915
    conn: AsyncConnection,
    registry: PluginRegistry,
    flow_id: str,
    *,
    version: ExportVersion = "draft",
    provenance: bool = False,
    instance: str | None = None,
    include_evals: bool = False,
    store: Any = None,
) -> TemplatePackage:
    """Build the template package for one flow + its dependency closure.
    Runs inside a workspace-scoped transaction — RLS keeps foreign rows
    invisible, so a cross-workspace reference simply fails as not-found.

    workflow-promote: `version` picks which definition of the *root* flow is
    exported; every sub-workflow in the closure exports its published
    definition whenever the root does not ask for the draft, for the same
    reason. `provenance` stamps `metadata.source`. `include_evals`
    carries the gate suites (opt-in). `store` is the workspace
    object store a carried asset's bytes are read from; a flow with a
    Load Asset step cannot be exported without one."""
    manifests = _node_manifests(registry)
    warnings: list[str] = []

    # 1. flows: BFS over sub-workflow params + error-handler settings
    flow_rows: dict[str, _ExportedFlow] = {}
    queue = [flow_id]
    while queue:
        current = queue.pop(0)
        if current in flow_rows:
            continue
        child_version: ExportVersion = (
            version if current == flow_id else ("draft" if version == "draft" else "published")
        )
        exported = await _load_flow_for_export(conn, current, child_version, warnings)
        if exported is None:
            raise TemplateError(
                "not_found" if current == flow_id else "template_invalid",
                f"flow {current} not found"
                if current == flow_id
                else f"referenced flow {current} not found in this workspace",
            )
        flow_rows[current] = exported
        definition = FlowDefinition.model_validate(exported.definition)
        # Sub-workflow, loop body, crew and error flow: the one walk of a
        # definition's flow references (`flow_refs`, shared with authz). A
        # loop's body is a dependency exactly as a sub-workflow's is; without
        # it the package installed a parent pointing at nothing. The error
        # flow goes first, as it always has, so the export order is unchanged.
        children = referenced_flows(definition)
        queue.extend(f for f, where in children.items() if where == ERROR_FLOW)
        queue.extend(f for f, where in children.items() if where != ERROR_FLOW)

    definitions = {
        fid: FlowDefinition.model_validate(row.definition) for fid, row in flow_rows.items()
    }

    # 2. agents referenced from Agent-root nodes, and from their crew members
    # (every member is based on an agent, so a crew travels with them).
    agent_ids: list[str] = []
    for definition in definitions.values():
        for node in definition.nodes:
            manifest = manifests.get(node.type)
            if manifest is None or manifest.kind != "ai_root":
                continue
            refs = [node.params.get("agent_id")]
            members = node.params.get("members")
            if isinstance(members, list):
                refs += [m.get("agent_id") for m in members if isinstance(m, dict)]
            for ref in refs:
                if ref and str(ref) not in agent_ids:
                    agent_ids.append(str(ref))

    from tamtree_server.agents_api import _SELECT as _AGENT_SELECT

    agents: dict[str, Any] = {}
    for agent_id in agent_ids:
        row = (
            await conn.execute(text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": agent_id})
        ).first()
        if row is None:
            raise TemplateError(
                "template_invalid", f"referenced agent {agent_id} not found in this workspace"
            )
        agents[agent_id] = row

    def _ids(value: object) -> list[str]:
        return [str(item) for item in value] if isinstance(value, (list, tuple)) else []

    # 3. the agents' attachments
    persona_ids: list[str] = []
    skill_version_ids: list[str] = []
    kb_ids: list[str] = []
    policy_ids: list[str] = []
    tool_ids: list[str] = []
    profile_ids: list[str] = []
    for row in agents.values():
        if row.persona_id and str(row.persona_id) not in persona_ids:
            persona_ids.append(str(row.persona_id))
        if row.model_profile_id and str(row.model_profile_id) not in profile_ids:
            profile_ids.append(str(row.model_profile_id))
        for version_id in _ids(row.skill_version_ids):
            if version_id not in skill_version_ids:
                skill_version_ids.append(version_id)
        for kb_id in _ids(row.knowledge_base_ids):
            if kb_id not in kb_ids:
                kb_ids.append(kb_id)
        for policy_id in _ids(row.policy_ids):
            if policy_id not in policy_ids:
                policy_ids.append(policy_id)
        for tool_id in _ids(row.tool_ids):
            if tool_id not in tool_ids:
                tool_ids.append(tool_id)
    # skills pinned directly on Agent-root nodes (`skills` param)
    for definition in definitions.values():
        for node in definition.nodes:
            manifest = manifests.get(node.type)
            if manifest is not None and manifest.kind == "ai_root":
                for version_id in _ids(node.params.get("skills")):
                    if version_id not in skill_version_ids:
                        skill_version_ids.append(version_id)
            # A flow names a knowledge base directly now —
            # `knowledge_search` reads one, `knowledge_upsert` writes one — so a
            # KB reaches the closure through a *node* as well as through an
            # agent's attachments. Found by asking the manifest whether it
            # declares a `kb_id`, not by listing node types, so a plugin node
            # that binds a KB travels without this module learning its name.
            if declares_kb_param(manifest) and node.params.get("kb_id"):
                node_kb_id = str(node.params["kb_id"])
                if node_kb_id not in kb_ids:
                    kb_ids.append(node_kb_id)

    async def _rows(query: str, ids: list[str]) -> list[Any]:
        if not ids:
            return []
        return list((await conn.execute(text(query), {"ids": ids})).all())

    persona_rows = await _rows(
        "SELECT p.id, p.name, v.content_md FROM personas p"
        " JOIN persona_versions v ON v.id = p.active_version_id"
        " WHERE p.id = ANY(CAST(:ids AS uuid[]))",
        persona_ids,
    )
    skill_rows = await _rows(
        "SELECT v.id, s.name, v.content_md FROM skill_versions v"
        " JOIN skills s ON s.id = v.skill_id WHERE v.id = ANY(CAST(:ids AS uuid[]))",
        skill_version_ids,
    )
    kb_rows = await _rows(
        "SELECT id, name, description, chunk_target_tokens, chunk_overlap_pct,"
        " retriever_mode, retriever_top_k, retriever_min_score, retriever_filters"
        " FROM knowledge_bases WHERE id = ANY(CAST(:ids AS uuid[]))",
        kb_ids,
    )
    # Export closure: a declarative knowledge source travels when one of the
    # exported KBs actually uses it. Keyed through `kb_documents.source_kind`
    # rather than exporting every row in the workspace — a package should carry
    # what it needs, not the workspace's whole extension inventory. Config only,
    # as ever: the documents themselves never travel.
    source_kind_rows = await _rows(
        "SELECT DISTINCT source_kind FROM kb_documents WHERE kb_id = ANY(CAST(:ids AS uuid[]))",
        kb_ids,
    )
    used_source_kinds = [str(row.source_kind) for row in source_kind_rows]
    # No workspace filter: the transaction is already RLS-scoped, as every other
    # query in this function relies on.
    declarative_source_rows = (
        list(
            (
                await conn.execute(
                    text(
                        "SELECT name, spec, managed_by FROM declarative_extensions"
                        " WHERE family = :family AND name = ANY(CAST(:names AS text[]))"
                        " ORDER BY name"
                    ),
                    {"family": GROUP_KNOWLEDGE_SOURCES, "names": used_source_kinds},
                )
            ).all()
        )
        if used_source_kinds
        else []
    )
    # Export closure, the node family's version of the same rule: a
    # declarative node travels when an exported flow actually steps through it.
    # `manifests` holds only the registry, so a node type missing from it is
    # either a declarative one or absent entirely — the query settles which, and
    # a type that is neither simply yields no row (the import then fails on the
    # flow, which is the honest outcome for a package that names a node nobody
    # has).
    used_node_types = sorted(
        {
            node.type
            for definition in definitions.values()
            for node in definition.nodes
            if node.type not in manifests
        }
    )
    declarative_node_rows = (
        list(
            (
                await conn.execute(
                    text(
                        "SELECT name, spec, managed_by FROM declarative_extensions"
                        " WHERE family = :family AND name = ANY(CAST(:names AS text[]))"
                        " ORDER BY name"
                    ),
                    {"family": GROUP_NODES, "names": used_node_types},
                )
            ).all()
        )
        if used_node_types
        else []
    )
    policy_rows = await _rows(
        "SELECT p.id, p.name, p.enforcement::text AS enforcement, v.content_md"
        " FROM policies p JOIN policy_versions v ON v.id = p.active_version_id"
        " WHERE p.id = ANY(CAST(:ids AS uuid[]))",
        policy_ids,
    )
    tool_rows = await _rows(
        "SELECT id, name, description FROM tools WHERE id = ANY(CAST(:ids AS uuid[]))",
        tool_ids,
    )
    profile_rows = await _rows(
        "SELECT id, name FROM model_profiles WHERE id = ANY(CAST(:ids AS uuid[]))",
        profile_ids,
    )

    # 4. slug maps per kind
    taken: dict[str, set[str]] = {kind: set() for kind in _KIND_DIRS}
    flow_slugs = {fid: _unique_slug(row.name, taken["Flow"]) for fid, row in flow_rows.items()}
    agent_slugs = {aid: _unique_slug(row.name, taken["Agent"]) for aid, row in agents.items()}
    persona_slugs = {str(r.id): _unique_slug(r.name, taken["Persona"]) for r in persona_rows}
    skill_slugs = {str(r.id): _unique_slug(r.name, taken["Skill"]) for r in skill_rows}
    kb_slugs = {str(r.id): _unique_slug(r.name, taken["KnowledgeBase"]) for r in kb_rows}
    policy_slugs = {str(r.id): _unique_slug(r.name, taken["Policy"]) for r in policy_rows}

    # 5. model slots — agents reference profiles by id, node params/members by
    # name; both collapse into one slot per profile.
    model_slot_taken: set[str] = set()
    profile_names = {str(r.id): str(r.name) for r in profile_rows}
    slot_by_profile_name: dict[str, str] = {}
    model_slots: list[ModelSlot] = []

    def _model_slot(profile_name: str, *, capability: str) -> str:
        existing = slot_by_profile_name.get(profile_name)
        if existing is not None:
            return existing
        slot = _unique_slug(profile_name, model_slot_taken)
        slot_by_profile_name[profile_name] = slot
        model_slots.append(ModelSlot(capability=capability, slot=slot))
        return slot

    known_profile_names = {
        str(row.name) for row in await conn.execute(text("SELECT name FROM model_profiles"))
    }

    # 6. credential slots: one per distinct (type, credential id)
    credential_slot_taken: set[str] = set()
    slot_by_credential: dict[tuple[str, str], str] = {}
    credential_slots: list[CredentialSlot] = []

    async def _credential_slot(cred_type: str, credential_id: str) -> str:
        key = (cred_type, credential_id)
        existing = slot_by_credential.get(key)
        if existing is not None:
            return existing
        slot = _unique_slug(cred_type, credential_slot_taken)
        slot_by_credential[key] = slot
        credential_slots.append(CredentialSlot(type=cred_type, slot=slot))
        return slot

    # 6b.: Asset Library files a Load Asset step reads travel with the
    # package, by the library name the node already resolves;: an App
    # step's App is *required* by slug, never carried.
    asset_resources: list[tuple[str, str, dict[str, Any]]] = []  # (slug, name, spec)
    asset_files: dict[str, bytes] = {}
    carried_assets: dict[str, str] = {}  # source asset id -> library name
    asset_slug_taken: set[str] = set()
    app_versions: dict[str, set[int]] = {}  # slug -> pinned versions

    async def _carry_asset(params: dict[str, Any]) -> None:
        from tamtree_engine.assets import resolve_asset

        asset_id, name = params.get("asset_id"), params.get("name")
        if _is_expression(asset_id) or (not asset_id and _is_expression(name)):
            warnings.append(
                "a Load Asset step picks its file with an expression, so no file"
                " was carried — make sure the target workspace has it"
            )
            return
        if not asset_id and not name:
            return
        record = await resolve_asset(
            conn, "", asset_id=str(asset_id) if asset_id else None, name=str(name or "") or None
        )
        if record is None:
            raise TemplateError(
                "template_invalid",
                f"a Load Asset step names asset {asset_id or name!r}, which is not in"
                " this workspace's Asset Library",
            )
        # The rewritten step loads by name: the importing workspace's copy has
        # a new id, and `name` is what the node resolves when no id is given.
        params["asset_id"] = ""
        params["name"] = record.name
        if record.id in carried_assets:
            return
        if store is None:
            raise TemplateError(
                "template_invalid", "this flow loads assets, which needs the object store"
            )
        data = await store.get_bytes(record.content_storage_key)
        if data is None:
            raise TemplateError(
                "template_invalid", f"asset {record.name!r} has no stored bytes to export"
            )
        if len(data) > MAX_PACKAGE_BYTES:
            raise TemplateError(
                "package_too_large",
                f"asset {record.name!r} is {len(data) // 1024} KB — a package carries"
                f" files up to {MAX_PACKAGE_BYTES // (1024 * 1024)} MB in all; upload it"
                " to the target workspace's Asset Library instead",
            )
        carried_assets[record.id] = record.name
        slug = _unique_slug(record.name, asset_slug_taken)
        file_name = posixpath.basename(record.name) or "file"
        path = f"{ASSET_DIR}/{slug}/{_slugify(file_name)}"
        asset_files[path] = data
        asset_resources.append(
            (
                slug,
                record.name,
                {
                    "file": path,
                    "asset_kind": record.kind,
                    "mime_type": record.mime_type,
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
            )
        )

    async def _require_app(params: dict[str, Any]) -> None:
        app_id = params.get("app_id")
        if not app_id or _is_expression(app_id):
            return
        app = (
            await conn.execute(text("SELECT slug FROM apps WHERE id = :id"), {"id": str(app_id)})
        ).first()
        if app is None:
            raise TemplateError(
                "template_invalid",
                f"an App step names App {app_id}, which is not in this workspace",
            )
        params["app_id"] = str(app.slug)
        pinned = app_versions.setdefault(str(app.slug), set())
        with contextlib.suppress(TypeError, ValueError):
            pinned.add(int(params.get("app_version")))  # type: ignore[arg-type]

    # 7. rewrite flow definitions into package-local form
    plugin_names: set[str] = set()
    node_plugins = registry.node_plugins()

    async def _rewrite_definition(definition: FlowDefinition) -> FlowDefinition:  # noqa: C901
        data = definition.model_dump()
        data["pinned_data"] = {}  # draft-only editor pins never travel
        data["settings"]["test_data_sources"] = {}  # nor what they came from
        if definition.settings.error_flow_id:
            data["settings"]["error_flow_id"] = flow_slugs[definition.settings.error_flow_id]
        for node in data["nodes"]:
            plugin = node_plugins.get(node["type"])
            if plugin is not None:
                plugin_names.add(plugin)
            manifest = manifests.get(node["type"])
            if manifest is not None and manifest.kind == "ai_root":
                if node["params"].get("agent_id"):
                    node["params"]["agent_id"] = agent_slugs[str(node["params"]["agent_id"])]
                # A pin names a version in *this* workspace; the importing
                # one pins its own at its next Publish.
                node["params"].pop(PIN_PARAM, None)
                if _ids(node["params"].get("skills")):
                    node["params"]["skills"] = [
                        skill_slugs[version_id] for version_id in _ids(node["params"]["skills"])
                    ]
                members = node["params"].get("members")
                if isinstance(members, list):
                    for member in members:
                        if not isinstance(member, dict):
                            continue
                        if member.get("agent_id"):
                            member["agent_id"] = agent_slugs[str(member["agent_id"])]
                        member.pop(PIN_PARAM, None)
                        profile = member.get("model_profile")
                        if profile and profile in known_profile_names:
                            member["model_profile"] = _model_slot(profile, capability="chat")
            # A KB-bound node's `kb_id` travels as the knowledge base's
            # slug, exactly as `agent_id` does. Without this it would travel as
            # the exporting workspace's uuid and resolve to nothing on import —
            # an "Index into knowledge" step pointing at a base that does not
            # exist, which fails at run time rather than at install.
            if declares_kb_param(manifest) and node["params"].get("kb_id"):
                node["params"]["kb_id"] = kb_slugs[str(node["params"]["kb_id"])]
            if node["type"] in ("tamtree.subworkflow", "tamtree.loop") and node["params"].get(
                "flow_id"
            ):
                node["params"]["flow_id"] = flow_slugs[str(node["params"]["flow_id"])]
            if node["type"] == "tamtree.crew" and node["params"].get("crew_flow_id"):
                node["params"]["crew_flow_id"] = flow_slugs[str(node["params"]["crew_flow_id"])]
            profile_param = node["params"].get("model_profile")
            if isinstance(profile_param, str) and profile_param in known_profile_names:
                node["params"]["model_profile"] = _model_slot(profile_param, capability="chat")
            if node["type"] == "tamtree.load_asset":
                await _carry_asset(node["params"])
            if node["type"] == "tamtree.app":
                await _require_app(node["params"])
            for cred_type, credential_id in list(node.get("credentials", {}).items()):
                node["credentials"][cred_type] = await _credential_slot(
                    cred_type, str(credential_id)
                )
        return FlowDefinition.model_validate(data)

    resources: list[tuple[str, ResourceEnvelope]] = []

    def _add(kind: str, slug: str, display_name: str, spec: dict[str, Any]) -> None:
        path = f"{_KIND_DIRS[kind]}/{slug}.yaml"
        resources.append(
            (
                path,
                ResourceEnvelope(
                    kind=kind,  # type: ignore[arg-type]
                    metadata=ResourceMeta(name=slug, display_name=display_name),
                    spec=spec,
                ),
            )
        )

    for persona in persona_rows:
        _add(
            "Persona",
            persona_slugs[str(persona.id)],
            persona.name,
            {"content_md": persona.content_md},
        )
    for policy in policy_rows:
        _add(
            "Policy",
            policy_slugs[str(policy.id)],
            policy.name,
            {"content_md": policy.content_md, "enforcement": policy.enforcement},
        )
    for skill in skill_rows:
        _add("Skill", skill_slugs[str(skill.id)], skill.name, {"content_md": skill.content_md})
    for kb in kb_rows:
        spec: dict[str, Any] = {name: getattr(kb, name) for name in _KB_FIELDS}
        # embedding profiles are environment-specific — the importer's default
        # applies and they re-ingest their own documents (config-only)
        _add("KnowledgeBase", kb_slugs[str(kb.id)], kb.name, spec)
    for source in declarative_source_rows:
        raw = source.spec if isinstance(source.spec, dict) else json.loads(source.spec)
        _add("KnowledgeSource", _slugify(str(source.name)), str(source.name), raw)
    for declarative_node in declarative_node_rows:
        raw = (
            declarative_node.spec
            if isinstance(declarative_node.spec, dict)
            else json.loads(declarative_node.spec)
        )
        _add("Node", _slugify(str(declarative_node.name)), str(declarative_node.name), raw)
    for agent_id, agent in agents.items():
        model_slot = None
        if agent.model_profile_id is not None:
            capability = "chat+tools" if _ids(agent.tool_ids) else "chat"
            model_slot = _model_slot(
                profile_names[str(agent.model_profile_id)], capability=capability
            )
        _add(
            "Agent",
            agent_slugs[agent_id],
            agent.name,
            {
                "instructions": agent.instructions or "",
                "memory_mode": str(agent.memory_mode or "long_term"),
                "model_tier": str(agent.model_tier) if agent.model_tier else None,
                "allow_general_subagents": bool(agent.allow_general_subagents),
                "model_slot": model_slot,
                "persona": persona_slugs.get(str(agent.persona_id)) if agent.persona_id else None,
                "skills": [skill_slugs[vid] for vid in _ids(agent.skill_version_ids)],
                "knowledge_bases": [kb_slugs[kid] for kid in _ids(agent.knowledge_base_ids)],
                "policies": [policy_slugs[pid] for pid in _ids(agent.policy_ids)],
            },
        )
    for fid, exported_flow in flow_rows.items():
        rewritten = await _rewrite_definition(definitions[fid])
        _add("Flow", flow_slugs[fid], exported_flow.name, rewritten.model_dump())

    for asset_slug, asset_name, asset_spec in asset_resources:
        _add("Asset", asset_slug, asset_name, asset_spec)
    if sum(len(data) for data in asset_files.values()) > MAX_PACKAGE_BYTES:
        raise TemplateError(
            "package_too_large",
            "the files this flow loads come to more than the 5 MB a package can carry"
            " — upload them to the target workspace's Asset Library instead",
            detail=sorted(carried_assets.values()),
        )

    # 7b.: the evaluation suites gating these flows, when asked for
    # (opt-in, because cases can hold real data; the secret scan below covers
    # them like every other spec).: and each flow's own
    # `flow_tests` suite, gate or not, carrying its fixtures.
    if include_evals:
        suite_rows = await _rows(
            "SELECT s.id, s.name, s.description, s.kind, s.judge_profile_name, s.flow_id,"
            " g.flow_id AS gate_flow_id, g.threshold FROM eval_suites s"
            " LEFT JOIN promotion_gates g ON g.suite_id = s.id"
            " AND g.flow_id = ANY(CAST(:ids AS uuid[]))"
            " WHERE g.flow_id IS NOT NULL"
            " OR (s.kind = 'flow_tests' AND s.flow_id = ANY(CAST(:ids AS uuid[])))"
            " ORDER BY s.name, g.flow_id",
            list(flow_rows),
        )
        suites: dict[str, dict[str, Any]] = {}
        suite_names: dict[str, str] = {}
        for row in suite_rows:
            suite_id = str(row.id)
            if suite_id not in suites:
                judge = row.judge_profile_name
                suite_names[suite_id] = str(row.name)
                suites[suite_id] = {
                    "description": row.description or "",
                    "suite_kind": str(row.kind or "standard"),
                    "judge_model_slot": (
                        _model_slot(str(judge), capability="chat")
                        if judge and str(judge) in known_profile_names
                        else None
                    ),
                    "gates": [],
                    "cases": [],
                }
                if row.kind == "flow_tests":
                    suites[suite_id]["flow"] = flow_slugs[str(row.flow_id)]
            if row.gate_flow_id is not None:
                suites[suite_id]["gates"].append(
                    {"flow": flow_slugs[str(row.gate_flow_id)], "threshold": float(row.threshold)}
                )
        for case in await _rows(
            "SELECT suite_id, name, input, assertions, weight, fixture FROM eval_cases"
            " WHERE suite_id = ANY(CAST(:ids AS uuid[])) ORDER BY created_at, id",
            list(suites),
        ):
            case_spec: dict[str, Any] = {
                "name": case.name or "",
                "input": case.input if isinstance(case.input, dict) else {},
                "assertions": list(case.assertions or []),
                "weight": float(case.weight),
            }
            fixture = json.loads(case.fixture) if isinstance(case.fixture, str) else case.fixture
            if isinstance(fixture, dict):
                case_spec["fixture"] = fixture
            suites[str(case.suite_id)]["cases"].append(case_spec)
        suite_slug_taken: set[str] = set()
        for suite_id, spec in suites.items():
            name = suite_names[suite_id]
            _add("EvalSuite", _unique_slug(name, suite_slug_taken), name, spec)

    # 8. plugin requirements from the node types actually used
    plugins = registry.plugins()
    plugin_requirements = []
    for name in sorted(plugin_names):
        plugin = plugins.get(name)
        if plugin is None:
            continue
        parts = [*_numeric_version(plugin.manifest.version).split("."), "0", "0"]
        plugin_requirements.append(
            PluginRequirement(name=name, contracts={"plugin": f"^{parts[0]}.{parts[1]}"})
        )

    root = flow_rows[flow_id]
    stamped_source = (
        TemplateSource(
            instance=instance,
            flow_id=root.id,
            version=root.version,
            content_sha=definition_sha(root.definition),
        )
        if provenance
        else None
    )
    package = TemplatePackage(
        manifest=TemplateManifest(
            metadata=TemplateMeta(
                name=flow_slugs[flow_id],
                # A promoted package carries the flow's own version number, so
                # the wizard can say "v7" about the thing the user published.
                version=f"{root.version}.0.0" if provenance and root.version else "1.0.0",
                description=(
                    f"Exported from the flow {root.name!r}"
                    + (f", version {root.version}" if provenance and root.version else "")
                ),
                source=stamped_source,
            ),
            spec=TemplateSpec(
                requires=TemplateRequires(
                    credentials=credential_slots,
                    models=model_slots,
                    plugins=plugin_requirements,
                    tools=[
                        ToolRequirement(name=t.name, description=t.description or "")
                        for t in tool_rows
                    ],
                    apps=[
                        AppRequirement(slug=slug, versions=sorted(pinned))
                        for slug, pinned in sorted(app_versions.items())
                    ],
                ),
                resources=[path for path, _ in resources],
            ),
        ),
        resources=resources,
        files=asset_files,
        warnings=warnings,
    )
    scan_package_for_secrets(package)  # Export refuses secret material
    lint_external_slot_refs(package)  # External deps as slots, not URLs
    return package
