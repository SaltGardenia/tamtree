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
from dataclasses import dataclass, field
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

from tamtree_server.agents.pins import PIN_PARAM
from tamtree_server.flows.refs import ERROR_FLOW, referenced_flows
from tamtree_server.templates.package_io import (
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
                " WHERE f.id = :id AND f.owner_kind IS NULL"  # never a generated flow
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


async def export_flow_package(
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
    flow_rows = await _flow_closure(conn, flow_id, version, warnings)
    definitions = {
        fid: FlowDefinition.model_validate(row.definition) for fid, row in flow_rows.items()
    }
    agents = await _closure_agents(conn, definitions, manifests)
    rows = await _closure_rows(
        conn, _closure_attachments(agents, definitions, manifests), definitions, manifests
    )
    export = _Exporter(
        conn=conn,
        store=store,
        warnings=warnings,
        manifests=manifests,
        node_plugins=registry.node_plugins(),
        slugs=_closure_slugs(flow_rows, agents, rows),
        known_profile_names={
            str(row.name) for row in await conn.execute(text("SELECT name FROM model_profiles"))
        },
    )
    # The order is the package's resource order, and the order slots are
    # numbered in: agents claim their model slots before the flows do.
    _add_closure_resources(export, rows, agents)
    for fid, exported_flow in flow_rows.items():
        rewritten = await export.rewrite_definition(definitions[fid])
        export.add("Flow", export.slugs.flow[fid], exported_flow.name, rewritten.model_dump())
    export.add_assets()
    if include_evals:
        await _add_eval_suites(export, list(flow_rows))

    package = TemplatePackage(
        manifest=_export_manifest(
            export,
            registry,
            flow_rows[flow_id],
            export.slugs.flow[flow_id],
            rows.tools,
            provenance=provenance,
            instance=instance,
        ),
        resources=export.resources,
        files=export.asset_files,
        warnings=warnings,
    )
    scan_package_for_secrets(package)  # Export refuses secret material
    lint_external_slot_refs(package)  # External deps as slots, not URLs
    return package


async def _flow_closure(
    conn: AsyncConnection, flow_id: str, version: ExportVersion, warnings: list[str]
) -> dict[str, _ExportedFlow]:
    """The root flow and every flow it reaches: BFS over sub-workflow params
    and error-handler settings."""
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
    return flow_rows


def _ids(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def _append_new(target: list[str], values: list[str]) -> None:
    for value in values:
        if value not in target:
            target.append(value)


def _ai_root_nodes(definitions: dict[str, FlowDefinition], manifests: dict[str, Any]) -> list[Any]:
    return [
        node
        for definition in definitions.values()
        for node in definition.nodes
        if (manifest := manifests.get(node.type)) is not None and manifest.kind == "ai_root"
    ]


async def _closure_agents(
    conn: AsyncConnection, definitions: dict[str, FlowDefinition], manifests: dict[str, Any]
) -> dict[str, Any]:
    """Agents referenced from Agent-root nodes, and from their crew members
    (every member is based on an agent, so a crew travels with them)."""
    from tamtree_server.agents.api import _SELECT as _AGENT_SELECT

    agent_ids: list[str] = []
    for node in _ai_root_nodes(definitions, manifests):
        refs = [node.params.get("agent_id")]
        members = node.params.get("members")
        if isinstance(members, list):
            refs += [m.get("agent_id") for m in members if isinstance(m, dict)]
        _append_new(agent_ids, [str(ref) for ref in refs if ref])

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
    return agents


@dataclass
class _Attachments:
    """The ids the closure's agents and nodes attach, in first-seen order."""

    persona_ids: list[str] = field(default_factory=list)
    skill_version_ids: list[str] = field(default_factory=list)
    kb_ids: list[str] = field(default_factory=list)
    policy_ids: list[str] = field(default_factory=list)
    tool_ids: list[str] = field(default_factory=list)
    profile_ids: list[str] = field(default_factory=list)


def _closure_attachments(
    agents: dict[str, Any], definitions: dict[str, FlowDefinition], manifests: dict[str, Any]
) -> _Attachments:
    found = _Attachments()
    for row in agents.values():
        if row.persona_id:
            _append_new(found.persona_ids, [str(row.persona_id)])
        if row.model_profile_id:
            _append_new(found.profile_ids, [str(row.model_profile_id)])
        _append_new(found.skill_version_ids, _ids(row.skill_version_ids))
        _append_new(found.kb_ids, _ids(row.knowledge_base_ids))
        _append_new(found.policy_ids, _ids(row.policy_ids))
        _append_new(found.tool_ids, _ids(row.tool_ids))
    for definition in definitions.values():
        for node in definition.nodes:
            manifest = manifests.get(node.type)
            # skills pinned directly on Agent-root nodes (`skills` param)
            if manifest is not None and manifest.kind == "ai_root":
                _append_new(found.skill_version_ids, _ids(node.params.get("skills")))
            # A flow names a knowledge base directly now —
            # `knowledge_search` reads one, `knowledge_upsert` writes one — so a
            # KB reaches the closure through a *node* as well as through an
            # agent's attachments. Found by asking the manifest whether it
            # declares a `kb_id`, not by listing node types, so a plugin node
            # that binds a KB travels without this module learning its name.
            if declares_kb_param(manifest) and node.params.get("kb_id"):
                _append_new(found.kb_ids, [str(node.params["kb_id"])])
    return found


async def _rows(conn: AsyncConnection, query: str, ids: list[str]) -> list[Any]:
    if not ids:
        return []
    return list((await conn.execute(text(query), {"ids": ids})).all())


async def _declarative_rows(conn: AsyncConnection, family: str, names: list[str]) -> list[Any]:
    if not names:
        return []
    # No workspace filter: the transaction is already RLS-scoped, as every
    # other export query relies on.
    return list(
        (
            await conn.execute(
                text(
                    "SELECT name, spec, managed_by FROM declarative_extensions"
                    " WHERE family = :family AND name = ANY(CAST(:names AS text[]))"
                    " ORDER BY name"
                ),
                {"family": family, "names": names},
            )
        ).all()
    )


@dataclass
class _ClosureRows:
    personas: list[Any]
    skills: list[Any]
    kbs: list[Any]
    knowledge_sources: list[Any]
    nodes: list[Any]
    policies: list[Any]
    tools: list[Any]
    profiles: list[Any]


async def _closure_rows(
    conn: AsyncConnection,
    found: _Attachments,
    definitions: dict[str, FlowDefinition],
    manifests: dict[str, Any],
) -> _ClosureRows:
    kb_rows = await _rows(
        conn,
        "SELECT id, name, description, chunk_target_tokens, chunk_overlap_pct,"
        " retriever_mode, retriever_top_k, retriever_min_score, retriever_filters"
        " FROM knowledge_bases WHERE id = ANY(CAST(:ids AS uuid[]))",
        found.kb_ids,
    )
    # Export closure: a declarative knowledge source travels when one of the
    # exported KBs actually uses it. Keyed through `kb_documents.source_kind`
    # rather than exporting every row in the workspace — a package should carry
    # what it needs, not the workspace's whole extension inventory. Config only,
    # as ever: the documents themselves never travel.
    source_kind_rows = await _rows(
        conn,
        "SELECT DISTINCT source_kind FROM kb_documents WHERE kb_id = ANY(CAST(:ids AS uuid[]))",
        found.kb_ids,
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
    return _ClosureRows(
        personas=await _rows(
            conn,
            "SELECT p.id, p.name, v.content_md FROM personas p"
            " JOIN persona_versions v ON v.id = p.active_version_id"
            " WHERE p.id = ANY(CAST(:ids AS uuid[]))",
            found.persona_ids,
        ),
        skills=await _rows(
            conn,
            "SELECT v.id, s.name, v.content_md FROM skill_versions v"
            " JOIN skills s ON s.id = v.skill_id WHERE v.id = ANY(CAST(:ids AS uuid[]))",
            found.skill_version_ids,
        ),
        kbs=kb_rows,
        knowledge_sources=await _declarative_rows(
            conn, GROUP_KNOWLEDGE_SOURCES, [str(row.source_kind) for row in source_kind_rows]
        ),
        nodes=await _declarative_rows(conn, GROUP_NODES, used_node_types),
        policies=await _rows(
            conn,
            "SELECT p.id, p.name, p.enforcement::text AS enforcement, v.content_md"
            " FROM policies p JOIN policy_versions v ON v.id = p.active_version_id"
            " WHERE p.id = ANY(CAST(:ids AS uuid[]))",
            found.policy_ids,
        ),
        tools=await _rows(
            conn,
            "SELECT id, name, description FROM tools WHERE id = ANY(CAST(:ids AS uuid[]))",
            found.tool_ids,
        ),
        profiles=await _rows(
            conn,
            "SELECT id, name FROM model_profiles WHERE id = ANY(CAST(:ids AS uuid[]))",
            found.profile_ids,
        ),
    )


@dataclass
class _ExportSlugs:
    """Workspace id -> package-local slug, per kind."""

    flow: dict[str, str]
    agent: dict[str, str]
    persona: dict[str, str]
    skill: dict[str, str]
    kb: dict[str, str]
    policy: dict[str, str]


def _closure_slugs(
    flow_rows: dict[str, _ExportedFlow], agents: dict[str, Any], rows: _ClosureRows
) -> _ExportSlugs:
    taken: dict[str, set[str]] = {kind: set() for kind in _KIND_DIRS}
    return _ExportSlugs(
        flow={fid: _unique_slug(row.name, taken["Flow"]) for fid, row in flow_rows.items()},
        agent={aid: _unique_slug(row.name, taken["Agent"]) for aid, row in agents.items()},
        persona={str(r.id): _unique_slug(r.name, taken["Persona"]) for r in rows.personas},
        skill={str(r.id): _unique_slug(r.name, taken["Skill"]) for r in rows.skills},
        kb={str(r.id): _unique_slug(r.name, taken["KnowledgeBase"]) for r in rows.kbs},
        policy={str(r.id): _unique_slug(r.name, taken["Policy"]) for r in rows.policies},
    )


@dataclass
class _Exporter:
    """What every step of one export shares: the closure's slugs, the
    resources written so far, and the requirement slots the rewrite claims."""

    conn: AsyncConnection
    store: Any
    warnings: list[str]
    manifests: dict[str, Any]
    node_plugins: dict[str, str]
    slugs: _ExportSlugs
    known_profile_names: set[str]
    resources: list[tuple[str, ResourceEnvelope]] = field(default_factory=list)
    plugin_names: set[str] = field(default_factory=set)
    # model slots — agents reference profiles by id, node params/members by
    # name; both collapse into one slot per profile.
    model_slots: list[ModelSlot] = field(default_factory=list)
    model_slot_taken: set[str] = field(default_factory=set)
    slot_by_profile_name: dict[str, str] = field(default_factory=dict)
    # credential slots: one per distinct (type, credential id)
    credential_slots: list[CredentialSlot] = field(default_factory=list)
    credential_slot_taken: set[str] = field(default_factory=set)
    slot_by_credential: dict[tuple[str, str], str] = field(default_factory=dict)
    # Asset Library files a Load Asset step reads travel with the
    # package, by the library name the node already resolves; an App
    # step's App is *required* by slug, never carried.
    asset_resources: list[tuple[str, str, dict[str, Any]]] = field(
        default_factory=list
    )  # (slug, name, spec)
    asset_files: dict[str, bytes] = field(default_factory=dict)
    carried_assets: dict[str, str] = field(default_factory=dict)  # source asset id -> name
    asset_slug_taken: set[str] = field(default_factory=set)
    app_versions: dict[str, set[int]] = field(default_factory=dict)  # slug -> pinned versions

    def add(self, kind: str, slug: str, display_name: str, spec: dict[str, Any]) -> None:
        path = f"{_KIND_DIRS[kind]}/{slug}.yaml"
        self.resources.append(
            (
                path,
                ResourceEnvelope(
                    kind=kind,  # type: ignore[arg-type]
                    metadata=ResourceMeta(name=slug, display_name=display_name),
                    spec=spec,
                ),
            )
        )

    def model_slot(self, profile_name: str, *, capability: str) -> str:
        existing = self.slot_by_profile_name.get(profile_name)
        if existing is not None:
            return existing
        slot = _unique_slug(profile_name, self.model_slot_taken)
        self.slot_by_profile_name[profile_name] = slot
        self.model_slots.append(ModelSlot(capability=capability, slot=slot))
        return slot

    def credential_slot(self, cred_type: str, credential_id: str) -> str:
        key = (cred_type, credential_id)
        existing = self.slot_by_credential.get(key)
        if existing is not None:
            return existing
        slot = _unique_slug(cred_type, self.credential_slot_taken)
        self.slot_by_credential[key] = slot
        self.credential_slots.append(CredentialSlot(type=cred_type, slot=slot))
        return slot

    async def carry_asset(self, params: dict[str, Any]) -> None:
        from tamtree_engine.assets import resolve_asset

        asset_id, name = params.get("asset_id"), params.get("name")
        if _is_expression(asset_id) or (not asset_id and _is_expression(name)):
            self.warnings.append(
                "a Load Asset step picks its file with an expression, so no file"
                " was carried — make sure the target workspace has it"
            )
            return
        if not asset_id and not name:
            return
        record = await resolve_asset(
            self.conn,
            "",
            asset_id=str(asset_id) if asset_id else None,
            name=str(name or "") or None,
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
        if record.id in self.carried_assets:
            return
        if self.store is None:
            raise TemplateError(
                "template_invalid", "this flow loads assets, which needs the object store"
            )
        data = await self.store.get_bytes(record.content_storage_key)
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
        self.carried_assets[record.id] = record.name
        slug = _unique_slug(record.name, self.asset_slug_taken)
        file_name = posixpath.basename(record.name) or "file"
        path = f"{ASSET_DIR}/{slug}/{_slugify(file_name)}"
        self.asset_files[path] = data
        self.asset_resources.append(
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

    def add_assets(self) -> None:
        for asset_slug, asset_name, asset_spec in self.asset_resources:
            self.add("Asset", asset_slug, asset_name, asset_spec)
        if sum(len(data) for data in self.asset_files.values()) > MAX_PACKAGE_BYTES:
            raise TemplateError(
                "package_too_large",
                "the files this flow loads come to more than the 5 MB a package can carry"
                " — upload them to the target workspace's Asset Library instead",
                detail=sorted(self.carried_assets.values()),
            )

    async def require_app(self, params: dict[str, Any]) -> None:
        app_id = params.get("app_id")
        if not app_id or _is_expression(app_id):
            return
        app = (
            await self.conn.execute(
                text("SELECT slug FROM apps WHERE id = :id"), {"id": str(app_id)}
            )
        ).first()
        if app is None:
            raise TemplateError(
                "template_invalid",
                f"an App step names App {app_id}, which is not in this workspace",
            )
        params["app_id"] = str(app.slug)
        pinned = self.app_versions.setdefault(str(app.slug), set())
        with contextlib.suppress(TypeError, ValueError):
            pinned.add(int(params.get("app_version")))  # type: ignore[arg-type]

    async def rewrite_definition(self, definition: FlowDefinition) -> FlowDefinition:
        """A flow definition in package-local form: workspace ids become
        slugs, bindings become requirement slots."""
        data = definition.model_dump()
        data["pinned_data"] = {}  # draft-only editor pins never travel
        data["settings"]["test_data_sources"] = {}  # nor what they came from
        if definition.settings.error_flow_id:
            data["settings"]["error_flow_id"] = self.slugs.flow[definition.settings.error_flow_id]
        for node in data["nodes"]:
            await self._rewrite_node(node)
        return FlowDefinition.model_validate(data)

    def _rewrite_ai_root(self, params: dict[str, Any]) -> None:
        if params.get("agent_id"):
            params["agent_id"] = self.slugs.agent[str(params["agent_id"])]
        # A pin names a version in *this* workspace; the importing
        # one pins its own at its next Publish.
        params.pop(PIN_PARAM, None)
        if _ids(params.get("skills")):
            params["skills"] = [self.slugs.skill[vid] for vid in _ids(params["skills"])]
        members = params.get("members")
        if not isinstance(members, list):
            return
        for member in members:
            if not isinstance(member, dict):
                continue
            if member.get("agent_id"):
                member["agent_id"] = self.slugs.agent[str(member["agent_id"])]
            member.pop(PIN_PARAM, None)
            profile = member.get("model_profile")
            if profile and profile in self.known_profile_names:
                member["model_profile"] = self.model_slot(profile, capability="chat")

    async def _rewrite_node(self, node: dict[str, Any]) -> None:
        params = node["params"]
        plugin = self.node_plugins.get(node["type"])
        if plugin is not None:
            self.plugin_names.add(plugin)
        manifest = self.manifests.get(node["type"])
        if manifest is not None and manifest.kind == "ai_root":
            self._rewrite_ai_root(params)
        # A KB-bound node's `kb_id` travels as the knowledge base's
        # slug, exactly as `agent_id` does. Without this it would travel as
        # the exporting workspace's uuid and resolve to nothing on import —
        # an "Index into knowledge" step pointing at a base that does not
        # exist, which fails at run time rather than at install.
        if declares_kb_param(manifest) and params.get("kb_id"):
            params["kb_id"] = self.slugs.kb[str(params["kb_id"])]
        if node["type"] in ("tamtree.subworkflow", "tamtree.loop") and params.get("flow_id"):
            params["flow_id"] = self.slugs.flow[str(params["flow_id"])]
        if node["type"] == "tamtree.crew" and params.get("crew_flow_id"):
            params["crew_flow_id"] = self.slugs.flow[str(params["crew_flow_id"])]
        profile_param = params.get("model_profile")
        if isinstance(profile_param, str) and profile_param in self.known_profile_names:
            params["model_profile"] = self.model_slot(profile_param, capability="chat")
        if node["type"] == "tamtree.load_asset":
            await self.carry_asset(params)
        if node["type"] == "tamtree.app":
            await self.require_app(params)
        for cred_type, credential_id in list(node.get("credentials", {}).items()):
            node["credentials"][cred_type] = self.credential_slot(cred_type, str(credential_id))


def _add_closure_resources(export: _Exporter, rows: _ClosureRows, agents: dict[str, Any]) -> None:
    """Everything in the closure but the flows, assets and eval suites."""
    slugs = export.slugs
    for persona in rows.personas:
        export.add(
            "Persona",
            slugs.persona[str(persona.id)],
            persona.name,
            {"content_md": persona.content_md},
        )
    for policy in rows.policies:
        export.add(
            "Policy",
            slugs.policy[str(policy.id)],
            policy.name,
            {"content_md": policy.content_md, "enforcement": policy.enforcement},
        )
    for skill in rows.skills:
        export.add(
            "Skill", slugs.skill[str(skill.id)], skill.name, {"content_md": skill.content_md}
        )
    for kb in rows.kbs:
        spec: dict[str, Any] = {name: getattr(kb, name) for name in _KB_FIELDS}
        # embedding profiles are environment-specific — the importer's default
        # applies and they re-ingest their own documents (config-only)
        export.add("KnowledgeBase", slugs.kb[str(kb.id)], kb.name, spec)
    for kind, extension_rows in (("KnowledgeSource", rows.knowledge_sources), ("Node", rows.nodes)):
        for extension in extension_rows:
            raw = extension.spec if isinstance(extension.spec, dict) else json.loads(extension.spec)
            export.add(kind, _slugify(str(extension.name)), str(extension.name), raw)
    profile_names = {str(r.id): str(r.name) for r in rows.profiles}
    for agent_id, agent in agents.items():
        model_slot = None
        if agent.model_profile_id is not None:
            capability = "chat+tools" if _ids(agent.tool_ids) else "chat"
            model_slot = export.model_slot(
                profile_names[str(agent.model_profile_id)], capability=capability
            )
        export.add(
            "Agent",
            slugs.agent[agent_id],
            agent.name,
            {
                "instructions": agent.instructions or "",
                "memory_mode": str(agent.memory_mode or "long_term"),
                "model_tier": str(agent.model_tier) if agent.model_tier else None,
                "allow_general_subagents": bool(agent.allow_general_subagents),
                "model_slot": model_slot,
                "persona": slugs.persona.get(str(agent.persona_id)) if agent.persona_id else None,
                "skills": [slugs.skill[vid] for vid in _ids(agent.skill_version_ids)],
                "knowledge_bases": [slugs.kb[kid] for kid in _ids(agent.knowledge_base_ids)],
                "policies": [slugs.policy[pid] for pid in _ids(agent.policy_ids)],
            },
        )


async def _add_eval_suites(export: _Exporter, flow_ids: list[str]) -> None:
    """The evaluation suites gating these flows (opt-in, because cases can
    hold real data; the secret scan covers them like every other spec), and
    each flow's own `flow_tests` suite, gate or not, carrying its fixtures."""
    suite_rows = await _rows(
        export.conn,
        "SELECT s.id, s.name, s.description, s.kind, s.judge_profile_name, s.flow_id,"
        " g.flow_id AS gate_flow_id, g.threshold FROM eval_suites s"
        " LEFT JOIN promotion_gates g ON g.suite_id = s.id"
        " AND g.flow_id = ANY(CAST(:ids AS uuid[]))"
        " WHERE g.flow_id IS NOT NULL"
        " OR (s.kind = 'flow_tests' AND s.flow_id = ANY(CAST(:ids AS uuid[])))"
        " ORDER BY s.name, g.flow_id",
        flow_ids,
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
                    export.model_slot(str(judge), capability="chat")
                    if judge and str(judge) in export.known_profile_names
                    else None
                ),
                "gates": [],
                "cases": [],
            }
            if row.kind == "flow_tests":
                suites[suite_id]["flow"] = export.slugs.flow[str(row.flow_id)]
        if row.gate_flow_id is not None:
            suites[suite_id]["gates"].append(
                {
                    "flow": export.slugs.flow[str(row.gate_flow_id)],
                    "threshold": float(row.threshold),
                }
            )
    for case in await _rows(
        export.conn,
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
        export.add("EvalSuite", _unique_slug(name, suite_slug_taken), name, spec)


def _export_manifest(
    export: _Exporter,
    registry: PluginRegistry,
    root: _ExportedFlow,
    root_slug: str,
    tool_rows: list[Any],
    *,
    provenance: bool,
    instance: str | None,
) -> TemplateManifest:
    # plugin requirements from the node types actually used
    plugins = registry.plugins()
    plugin_requirements = []
    for name in sorted(export.plugin_names):
        plugin = plugins.get(name)
        if plugin is None:
            continue
        parts = [*_numeric_version(plugin.manifest.version).split("."), "0", "0"]
        plugin_requirements.append(
            PluginRequirement(name=name, contracts={"plugin": f"^{parts[0]}.{parts[1]}"})
        )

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
    return TemplateManifest(
        metadata=TemplateMeta(
            name=root_slug,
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
                credentials=export.credential_slots,
                models=export.model_slots,
                plugins=plugin_requirements,
                tools=[
                    ToolRequirement(name=t.name, description=t.description or "") for t in tool_rows
                ],
                apps=[
                    AppRequirement(slug=slug, versions=sorted(pinned))
                    for slug, pinned in sorted(export.app_versions.items())
                ],
            ),
            resources=[path for path, _ in export.resources],
        ),
    )
