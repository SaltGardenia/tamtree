"""Git sync — whole-workspace export/import as K8s-style YAML.

Git sync is the config-as-code backbone: **push** exports the workspace's
config-tier state to the directory layout (flows/agents/skills/policies/
models plus the personas/knowledge an agent references), **pull** validates and
upserts that desired state back. It shares the `ResourceEnvelope`
serialization with template packages but differs in three ways that make
it a *sync* rather than a one-time install:

* **name-based, not slot-based** — resources reference each other by their real
  workspace name; import resolves name → id and upserts by name (create if
  absent, new draft version if present). There is no credential/model mapping
  step: credentials and model profiles are referenced by name (`secretRef`),
  and secrets themselves never travel.
* **whole workspace, not one flow's closure** — every flow/agent/skill/policy/
  model profile in the workspace is exported.
* **desired-state upsert** — pull re-applies names that already exist. It is
  additive (never prunes remote resources absent locally, v1) and installs
  everything as drafts; activation stays behind the promotion gate.

Normative rules preserved from templates: no secret material in any
serialized resource (scanned at export and import); imported skills go through
the quarantine scan (fail-closed — a quarantining skill aborts the sync);
triggers arrive inert because drafts never register them.
"""

import io
import json
import zipfile
from dataclasses import dataclass, field
from typing import Any, Literal

import yaml
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_ai.skills.scan import scan_skill_markdown
from tamtree_kernel import (
    FlowDefinition,
    PluginRegistry,
    ResourceEnvelope,
    ResourceMeta,
    uuid7,
)
from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES

from tamtree_server.flows.draft_history import record_draft_revision
from tamtree_server.flows.versioning import lock_parent, next_version
from tamtree_server.plugins.declarative import (
    DeclarativeExtensionClash,
    SpecVersionError,
    declarative_node_manifests_on,
    upsert_declarative_extension,
)
from tamtree_server.templates.package_io import (
    _KB_FIELDS,
    TemplateError,
    _node_manifests,
    _resource_yaml,
    _safe_member_path,
)

# Layout. Skills are raw SKILL.md (already markdown); every other kind
# is a `apiVersion/kind/metadata/spec` YAML envelope. Personas + knowledge are
# not in the headline layout but an agent references them, so they ride along in
# their own directories to keep the sync self-consistent.
_KIND_DIRS = {
    "Flow": "flows",
    "Agent": "agents",
    "Policy": "policies",
    "ModelProfile": "models",
    "Persona": "personas",
    "KnowledgeBase": "knowledge",
    "KnowledgeSource": "knowledge-sources",
    "Node": "nodes",
}
_SKILLS_DIR = "skills"

MAX_SNAPSHOT_BYTES = 5 * 1024 * 1024
MAX_SNAPSHOT_FILES = 2000

# A snapshot is the on-disk workspace tree: relative POSIX path -> file bytes.
WorkspaceSnapshot = dict[str, bytes]


@dataclass
class SyncReport:
    """What a pull changed, per kind — names created vs updated (drafts)."""

    created: dict[str, list[str]] = field(default_factory=dict)
    updated: dict[str, list[str]] = field(default_factory=dict)

    def _record(self, bucket: dict[str, list[str]], kind: str, name: str) -> None:
        bucket.setdefault(kind, []).append(name)

    def created_(self, kind: str, name: str) -> None:
        self._record(self.created, kind, name)

    def updated_(self, kind: str, name: str) -> None:
        self._record(self.updated, kind, name)


# -- zip transport --------------------------------------------------------------


def snapshot_to_zip(snapshot: WorkspaceSnapshot) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(snapshot):
            archive.writestr(path, snapshot[path])
    return buffer.getvalue()


def parse_snapshot_zip(data: bytes) -> WorkspaceSnapshot:
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise TemplateError("sync_invalid", "workspace archive exceeds the 5 MB limit")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise TemplateError("sync_invalid", "not a zip archive") from error
    snapshot: WorkspaceSnapshot = {}
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_SNAPSHOT_FILES:
            raise TemplateError("sync_invalid", "workspace archive has too many files")
        for info in infos:
            if info.is_dir():
                continue
            if info.file_size > MAX_SNAPSHOT_BYTES:
                raise TemplateError("sync_invalid", f"{info.filename} is too large")
            snapshot[_safe_member_path(info.filename)] = archive.read(info)
    return snapshot


# -- diff (backs the CLI `diff` verb) -------------------------------------


@dataclass
class SyncDiff:
    """What a push would do to the instance, per file. Additive by design —
    remote-only paths are reported but never pruned."""

    added: list[str]  # local-only paths — a push creates these
    changed: list[str]  # on both sides but different — a push updates these
    remote_only: list[str]  # instance-only paths — a push keeps them (additive, never prunes)
    unchanged: list[str]


def _same_resource(path: str, remote: bytes, local: bytes) -> bool:
    # YAML envelopes compare by parsed structure so reserialization noise (key
    # order, quoting, flow style) never reads as a change; skills (.md) and any
    # file that fails to parse fall back to exact byte equality.
    if remote == local:
        return True
    if not path.endswith(".yaml"):
        return False
    try:
        return bool(yaml.safe_load(remote) == yaml.safe_load(local))
    except yaml.YAMLError:
        return False


def compute_sync_diff(remote: WorkspaceSnapshot, local: WorkspaceSnapshot) -> SyncDiff:
    """Pure diff of a local workspace tree against the instance's export."""
    added, changed, unchanged = [], [], []
    for path in local:
        if path not in remote:
            added.append(path)
        elif _same_resource(path, remote[path], local[path]):
            unchanged.append(path)
        else:
            changed.append(path)
    remote_only = [path for path in remote if path not in local]
    return SyncDiff(
        added=sorted(added),
        changed=sorted(changed),
        remote_only=sorted(remote_only),
        unchanged=sorted(unchanged),
    )


# -- secret scan (at export AND import) ------------------------------


def scan_snapshot_for_secrets(snapshot: WorkspaceSnapshot) -> None:
    """Refuse any file that looks like it carries secret material. Reuses the
     skill scanner's secret/entropy rules; the `size` rule applies only to
    skill markdown (a large flow definition is legitimate)."""
    findings: list[str] = []
    for path in sorted(snapshot):
        try:
            content = snapshot[path].decode("utf-8")
        except UnicodeDecodeError:
            raise TemplateError("sync_invalid", f"{path}: not valid UTF-8") from None
        result = scan_skill_markdown(content)
        for finding in result.findings:
            # Secret material only — the advisory tier is authoring
            # feedback, not a reason to refuse a whole workspace archive.
            if finding.severity != "block":
                continue
            if finding.rule == "size" and not path.startswith(f"{_SKILLS_DIR}/"):
                continue
            findings.append(f"{path}: {finding.rule} — {finding.detail}")
    if findings:
        raise TemplateError(
            "secret_material_found",
            "the workspace archive contains material that looks like secrets",
            detail=findings,
        )


# -- export ---------------------------------------------------------------------


async def export_workspace(conn: AsyncConnection, registry: PluginRegistry) -> WorkspaceSnapshot:  # noqa: C901
    """Serialize the whole workspace's config tier to the layout. Runs
    inside a workspace-scoped transaction — RLS bounds every read to the
    caller's workspace."""
    manifests = _node_manifests(registry)
    snapshot: WorkspaceSnapshot = {}

    async def _all(query: str) -> list[Any]:
        return list((await conn.execute(text(query))).all())

    # name maps (id -> name) per kind, for rewriting cross-references.
    persona_rows = await _all(
        "SELECT p.id, p.name, v.content_md FROM personas p"
        " JOIN persona_versions v ON v.id = p.active_version_id"
    )
    policy_rows = await _all(
        "SELECT p.id, p.name, p.enforcement::text AS enforcement, p.enabled, v.content_md"
        " FROM policies p JOIN policy_versions v ON v.id = p.active_version_id"
    )
    skill_rows = await _all(
        "SELECT s.id AS skill_id, s.name, v.id AS version_id, v.content_md"
        " FROM skills s JOIN skill_versions v ON v.id = s.active_version_id"
    )
    kb_rows = await _all(
        "SELECT id, name, description, chunk_target_tokens, chunk_overlap_pct,"
        " retriever_mode, retriever_top_k, retriever_min_score, retriever_filters"
        " FROM knowledge_bases"
    )
    profile_rows = await _all(
        "SELECT p.id, p.name, p.provider, p.model, p.params, p.is_default,"
        " c.name AS credential_name FROM model_profiles p"
        " LEFT JOIN credentials c ON c.id = p.credential_id"
    )
    tool_rows = await _all("SELECT id, name FROM tools")
    credential_rows = await _all("SELECT id, name FROM credentials")

    from tamtree_server.agents.api import _SELECT as _AGENT_SELECT

    agent_rows = await _all(f"{_AGENT_SELECT} ORDER BY a.name")
    flow_rows = await _all(
        "SELECT id, name, draft_definition, managed_by FROM flows"
        " WHERE owner_kind IS NULL ORDER BY name"
    )

    persona_name = {str(r.id): r.name for r in persona_rows}
    policy_name = {str(r.id): r.name for r in policy_rows}
    skill_name = {str(r.version_id): r.name for r in skill_rows}
    kb_name = {str(r.id): r.name for r in kb_rows}
    profile_name = {str(r.id): r.name for r in profile_rows}
    tool_name = {str(r.id): r.name for r in tool_rows}
    credential_name = {str(r.id): r.name for r in credential_rows}
    flow_name = {str(r.id): r.name for r in flow_rows}
    agent_name = {str(r.id): r.name for r in agent_rows}

    def _add(
        kind: str,
        name: str,
        display: str,
        spec: dict[str, Any],
        *,
        managed_by: str | None = None,
    ) -> None:
        envelope = ResourceEnvelope(
            kind=kind,  # type: ignore[arg-type]
            metadata=ResourceMeta(
                name=name,
                display_name=display if display != name else None,
                managed_by=managed_by,  # type: ignore[arg-type]
            ),
            spec=spec,
        )
        snapshot[f"{_KIND_DIRS[kind]}/{name}.yaml"] = _resource_yaml(envelope).encode("utf-8")

    for persona in persona_rows:
        _add("Persona", persona.name, persona.name, {"content_md": persona.content_md})
    for policy in policy_rows:
        _add(
            "Policy",
            policy.name,
            policy.name,
            {
                "content_md": policy.content_md,
                "enforcement": policy.enforcement,
                "enabled": policy.enabled,
            },
        )
    for kb in kb_rows:
        _add(
            "KnowledgeBase",
            kb.name,
            kb.name,
            {name: getattr(kb, name) for name in _KB_FIELDS},
        )
    # Declarative knowledge sources are config, so a whole-workspace sync
    # carries them like any other resource. Stamped `managed_by: code` on apply
    # so the studio knows the repo owns them.
    declarative_rows = (
        await conn.execute(
            text(
                "SELECT name, spec, family FROM declarative_extensions"
                " WHERE family = ANY(CAST(:families AS text[])) ORDER BY family, name"
            ),
            {"families": [GROUP_KNOWLEDGE_SOURCES, GROUP_NODES]},
        )
    ).all()
    for source in declarative_rows:
        raw = source.spec if isinstance(source.spec, dict) else json.loads(source.spec)
        kind = "Node" if str(source.family) == GROUP_NODES else "KnowledgeSource"
        _add(kind, str(source.name), str(source.name), raw)
    for profile in profile_rows:
        _add(
            "ModelProfile",
            profile.name,
            profile.name,
            {
                "provider": profile.provider,
                "model": profile.model,
                "params": profile.params or {},
                "is_default": bool(profile.is_default),
                # secretRef only — the key itself stays in the target env
                "credential": profile.credential_name,
            },
        )
    for skill in skill_rows:
        # skills are raw SKILL.md in the layout (already markdown)
        snapshot[f"{_SKILLS_DIR}/{skill.name}.md"] = skill.content_md.encode("utf-8")

    def _ids(value: object) -> list[str]:
        return [str(item) for item in value] if isinstance(value, (list, tuple)) else []

    for agent in agent_rows:
        _add(
            "Agent",
            agent.name,
            agent.name,
            {
                "instructions": agent.instructions or "",
                "memory_mode": str(agent.memory_mode or "long_term"),
                "model_tier": str(agent.model_tier) if agent.model_tier else None,
                "allow_general_subagents": bool(agent.allow_general_subagents),
                "model_profile": profile_name.get(str(agent.model_profile_id))
                if agent.model_profile_id
                else None,
                "persona": persona_name.get(str(agent.persona_id)) if agent.persona_id else None,
                "skills": [skill_name[v] for v in _ids(agent.skill_version_ids) if v in skill_name],
                "knowledge_bases": [
                    kb_name[k] for k in _ids(agent.knowledge_base_ids) if k in kb_name
                ],
                "policies": [policy_name[p] for p in _ids(agent.policy_ids) if p in policy_name],
                "tools": [tool_name[t] for t in _ids(agent.tool_ids) if t in tool_name],
            },
        )

    for flow in flow_rows:
        definition = FlowDefinition.model_validate(flow.draft_definition)
        data = definition.model_dump()
        data["pinned_data"] = {}  # editor pins never travel
        data["settings"]["test_data_sources"] = {}  # nor what they came from
        error_ref = data["settings"].get("error_flow_id")
        if error_ref and str(error_ref) in flow_name:
            data["settings"]["error_flow_id"] = flow_name[str(error_ref)]
        for node in data["nodes"]:
            manifest = manifests.get(node["type"])
            params = node["params"]
            if manifest is not None and manifest.kind == "ai_root":
                agent_id = params.get("agent_id")
                if agent_id and str(agent_id) in agent_name:
                    params["agent_id"] = agent_name[str(agent_id)]
                if _ids(params.get("skills")):
                    params["skills"] = [skill_name.get(v, v) for v in _ids(params.get("skills"))]
            if node["type"] == "tamtree.subworkflow" and params.get("flow_id"):
                params["flow_id"] = flow_name.get(str(params["flow_id"]), params["flow_id"])
            for cred_type, cred_id in list(node.get("credentials", {}).items()):
                node["credentials"][cred_type] = credential_name.get(str(cred_id), str(cred_id))
        _add("Flow", flow.name, flow.name, data, managed_by=flow.managed_by)

    scan_snapshot_for_secrets(snapshot)  # export refuses secret material
    return snapshot


# -- import (pull) --------------------------------------------------------------


def _parse_envelope(path: str, data: bytes) -> ResourceEnvelope:
    try:
        raw = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as error:
        raise TemplateError("sync_invalid", f"{path}: not valid YAML") from error
    try:
        return ResourceEnvelope.model_validate(raw)
    except ValueError as error:
        raise TemplateError("sync_invalid", f"{path}: invalid resource: {error}") from error


def _envelopes(snapshot: WorkspaceSnapshot, kind: str) -> list[tuple[str, ResourceEnvelope]]:
    directory = f"{_KIND_DIRS[kind]}/"
    found: list[tuple[str, ResourceEnvelope]] = []
    for path in sorted(snapshot):
        if not (path.startswith(directory) and path.endswith(".yaml")):
            continue
        envelope = _parse_envelope(path, snapshot[path])
        if envelope.kind != kind:
            raise TemplateError("sync_invalid", f"{path}: expected a {kind}, got {envelope.kind}")
        found.append((path, envelope))
    return found


def _spec_str(envelope: ResourceEnvelope, key: str, default: str = "") -> str:
    value = envelope.spec.get(key, default)
    if not isinstance(value, str):
        raise TemplateError(
            "sync_invalid", f"{envelope.kind} {envelope.metadata.name!r}: {key} must be a string"
        )
    return value


# Put into SQL as identifiers, so only these names type-check.
NamedTable = Literal[
    "agents",
    "credentials",
    "flows",
    "knowledge_bases",
    "model_profiles",
    "personas",
    "policies",
    "tools",
]
VersionedTable = Literal["personas", "policies"]
VersionTable = Literal["persona_versions", "policy_versions"]
VersionKey = Literal["persona_id", "policy_id"]


async def _existing(conn: AsyncConnection, table: NamedTable) -> dict[str, str]:
    """name -> id for a per-workspace-named table (RLS-scoped)."""
    rows = (await conn.execute(text(f"SELECT id, name FROM {table}"))).all()
    return {str(r.name): str(r.id) for r in rows}


async def import_workspace(  # noqa: C901, PLR0912, PLR0915
    conn: AsyncConnection,
    workspace_id: str,
    registry: PluginRegistry,
    snapshot: WorkspaceSnapshot,
) -> SyncReport:
    """Validate + upsert the snapshot's desired state as drafts (name-based).
    Dependency order: personas/policies/skills/KBs/models → agents → flows.
    Fail-closed: a quarantining skill or an invalid flow aborts the whole sync
    inside the caller's transaction."""
    if len(snapshot) > MAX_SNAPSHOT_FILES:
        raise TemplateError("sync_invalid", "workspace archive has too many files")
    scan_snapshot_for_secrets(snapshot)  # import re-verifies

    report = SyncReport()

    # --- personas ---
    for _, persona in _envelopes(snapshot, "Persona"):
        existing = await _existing(conn, "personas")
        name = persona.metadata.name
        content = _spec_str(persona, "content_md")
        if name in existing:
            await _new_version(
                conn,
                workspace_id,
                "personas",
                "persona_versions",
                "persona_id",
                existing[name],
                {"content_md": content},
            )
            report.updated_("Persona", name)
        else:
            await _create_versioned(
                conn,
                workspace_id,
                "personas",
                "persona_versions",
                "persona_id",
                name,
                {"content_md": content},
            )
            report.created_("Persona", name)

    # --- policies (enforcement preserved; admin-scoped sync) ---
    for _, policy in _envelopes(snapshot, "Policy"):
        existing = await _existing(conn, "policies")
        name = policy.metadata.name
        enforcement = _spec_str(policy, "enforcement", "advisory")
        if enforcement not in ("advisory", "mandatory"):
            raise TemplateError("sync_invalid", f"policy {name!r}: bad enforcement {enforcement!r}")
        # Same shape as `enforcement`: carried on create, left alone on update.
        # Whether a rule is currently switched off is a live governance decision
        # in the target workspace, and a sync of the document must not silently
        # put a rule back into force there (0073).
        enabled = policy.spec.get("enabled", True)
        if not isinstance(enabled, bool):
            raise TemplateError("sync_invalid", f"policy {name!r}: enabled must be true or false")
        content = _spec_str(policy, "content_md")
        if name in existing:
            await _new_version(
                conn,
                workspace_id,
                "policies",
                "policy_versions",
                "policy_id",
                existing[name],
                {"content_md": content},
            )
            report.updated_("Policy", name)
        else:
            await _create_versioned(
                conn,
                workspace_id,
                "policies",
                "policy_versions",
                "policy_id",
                name,
                {"content_md": content},
                extra_cols={"enforcement": enforcement, "enabled": enabled},
            )
            report.created_("Policy", name)

    # --- Skills (raw .md; quarantine scan, fail-closed) ---
    skill_versions: dict[str, str] = {}  # name -> active version id
    for path in sorted(snapshot):
        if not (path.startswith(f"{_SKILLS_DIR}/") and path.endswith(".md")):
            continue
        content = snapshot[path].decode("utf-8")
        try:
            parsed = parse_skill_markdown(content)
        except SkillMarkdownError as error:
            raise TemplateError("sync_invalid", f"{path}: {error}") from error
        scan = scan_skill_markdown(content)
        if scan.status != "clean":
            raise TemplateError(
                "skill_quarantined",
                f"skill {parsed.name!r} failed the security scan",
                detail=[f"{f.rule} — {f.detail}" for f in scan.findings],
            )
        version_id, existed = await _upsert_skill(
            conn, workspace_id, parsed.name, parsed.description, content
        )
        skill_versions[parsed.name] = version_id
        (report.updated_ if existed else report.created_)("Skill", parsed.name)

    # --- knowledge bases (config-only) ---
    for _, kb in _envelopes(snapshot, "KnowledgeBase"):
        existing = await _existing(conn, "knowledge_bases")
        name = kb.metadata.name
        if name in existing:
            await _update_kb(conn, existing[name], kb)
            report.updated_("KnowledgeBase", name)
        else:
            await _create_kb(conn, workspace_id, kb)
            report.created_("KnowledgeBase", name)

    # --- model profiles (config + secretRef credential name) ---
    for _, profile in _envelopes(snapshot, "ModelProfile"):
        existing = await _existing(conn, "model_profiles")
        name = profile.metadata.name
        credential_id = None
        cred_ref = profile.spec.get("credential")
        if cred_ref:
            creds = await _existing(conn, "credentials")
            credential_id = creds.get(str(cred_ref))  # unknown secretRef ⇒ NULL (bind later)
        cols = {
            "provider": _spec_str(profile, "provider"),
            "model": _spec_str(profile, "model"),
            "params": json.dumps(profile.spec.get("params") or {}),
            "is_default": bool(profile.spec.get("is_default", False)),
            "credential_id": credential_id,
        }
        if name in existing:
            await _update_profile(conn, existing[name], cols)
            report.updated_("ModelProfile", name)
        else:
            await _create_profile(conn, workspace_id, name, cols)
            report.created_("ModelProfile", name)

    # --- declarative extensions: knowledge sources and nodes ---
    # Before flows, deliberately: a sync that adds a node and a flow using it
    # must install the node first or the flow fails validation on a type the
    # same commit is introducing.
    for kind, family, model in (
        ("KnowledgeSource", GROUP_KNOWLEDGE_SOURCES, KnowledgeSourceSpec),
        ("Node", GROUP_NODES, DeclarativeNodeSpec),
    ):
        for _, resource in _envelopes(snapshot, kind):
            try:
                spec_model = model.model_validate(resource.spec)
            except ValidationError as error:
                raise TemplateError(
                    "sync_invalid",
                    f"{kind} {resource.metadata.name!r} is not a valid spec: {error}",
                ) from error
            try:
                await upsert_declarative_extension(
                    conn,
                    workspace_id=workspace_id,
                    family=family,
                    name=spec_model.kind,
                    spec=resource.spec,
                    registry=registry,
                    managed_by="code",
                )
            except DeclarativeExtensionClash as error:
                raise TemplateError("declarative_extension_clash", str(error)) from error
            except SpecVersionError as error:
                # Applies to git sync identically: a repo is just another
                # author, and "it came from the repo" is not a licence to change
                # behaviour under flows that already resolve this name.
                raise TemplateError("spec_version_not_bumped", str(error)) from error
            report.updated_(kind, resource.metadata.name)

    # --- agents (refs resolved by name) ---
    id_maps = {
        "personas": await _existing(conn, "personas"),
        "policies": await _existing(conn, "policies"),
        "knowledge_bases": await _existing(conn, "knowledge_bases"),
        "model_profiles": await _existing(conn, "model_profiles"),
        "tools": await _existing(conn, "tools"),
    }
    for _, agent in _envelopes(snapshot, "Agent"):
        await _upsert_agent(conn, workspace_id, agent, id_maps, skill_versions, report)

    # --- flows (agent/subflow/credential refs resolved by name) ---
    agent_ids = await _existing(conn, "agents")
    flow_ids = await _existing(conn, "flows")
    credentials = await _existing(conn, "credentials")
    for _, flow in _envelopes(snapshot, "Flow"):
        await _upsert_flow(
            conn,
            workspace_id,
            flow,
            registry,
            agent_ids,
            flow_ids,
            skill_versions,
            credentials,
            report,
        )

    return report


async def _create_versioned(
    conn: AsyncConnection,
    workspace_id: str,
    parent_table: VersionedTable,
    version_table: VersionTable,
    fk: VersionKey,
    name: str,
    version_cols: dict[str, str],
    *,
    extra_cols: dict[str, Any] | None = None,
) -> str:
    parent_id = str(uuid7())
    extra = extra_cols or {}
    col_names = ", ".join(["id", "workspace_id", "name", *extra])
    col_binds = ", ".join([":id", ":ws", ":name", *(f":{c}" for c in extra)])
    await conn.execute(
        text(f"INSERT INTO {parent_table} ({col_names}) VALUES ({col_binds})"),
        {"id": parent_id, "ws": workspace_id, "name": name, **extra},
    )
    version_id = await _insert_version_row(
        conn, workspace_id, version_table, fk, parent_id, 1, version_cols
    )
    await conn.execute(
        text(f"UPDATE {parent_table} SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": parent_id},
    )
    return version_id


async def _insert_version_row(
    conn: AsyncConnection,
    workspace_id: str,
    version_table: VersionTable,
    fk: VersionKey,
    parent_id: str,
    version: int,
    cols: dict[str, str],
) -> str:
    version_id = str(uuid7())
    col_names = ", ".join(["id", "workspace_id", fk, "version", *cols])
    col_binds = ", ".join([":id", ":ws", ":fk", ":version", *(f":{c}" for c in cols)])
    await conn.execute(
        text(f"INSERT INTO {version_table} ({col_names}) VALUES ({col_binds})"),
        {"id": version_id, "ws": workspace_id, "fk": parent_id, "version": version, **cols},
    )
    return version_id


async def _new_version(
    conn: AsyncConnection,
    workspace_id: str,
    parent_table: VersionedTable,
    version_table: VersionTable,
    fk: VersionKey,
    parent_id: str,
    version_cols: dict[str, str],
) -> str:
    await lock_parent(conn, parent_table, parent_id)
    version = await next_version(conn, parent_table, parent_id)
    version_id = await _insert_version_row(
        conn, workspace_id, version_table, fk, parent_id, version, version_cols
    )
    await conn.execute(
        text(f"UPDATE {parent_table} SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": parent_id},
    )
    return version_id


async def _upsert_skill(
    conn: AsyncConnection, workspace_id: str, name: str, description: str, content: str
) -> tuple[str, bool]:
    row = (
        await conn.execute(text("SELECT id FROM skills WHERE name = :name"), {"name": name})
    ).first()
    existed = row is not None
    if row is None:
        skill_id, version = str(uuid7()), 1
        await conn.execute(
            text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": skill_id, "ws": workspace_id, "name": name},
        )
    else:
        skill_id = str(row.id)
        await lock_parent(conn, "skills", skill_id)
        version = await next_version(conn, "skills", skill_id)
    version_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO skill_versions (id, workspace_id, skill_id, version, content_md,"
            " description, scan_status, scan_findings)"
            " VALUES (:id, :ws, :skill_id, :version, :content_md, :description, 'clean',"
            " CAST('[]' AS jsonb))"
        ),
        {
            "id": version_id,
            "ws": workspace_id,
            "skill_id": skill_id,
            "version": version,
            "content_md": content,
            "description": description,
        },
    )
    await conn.execute(
        text("UPDATE skills SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": skill_id},
    )
    return version_id, existed


async def _create_kb(conn: AsyncConnection, workspace_id: str, kb: ResourceEnvelope) -> None:
    await conn.execute(
        text(
            # Unbound, like a template import — git carries the KB's
            # settings, never where its knowledge lives.
            "INSERT INTO knowledge_bases (id, workspace_id, name, description, embed_profile,"
            " chunk_target_tokens, chunk_overlap_pct, retriever_mode, retriever_top_k,"
            " retriever_min_score, retriever_filters)"
            " VALUES (:id, :ws, :name, :description, '', :ctt, :cop, :mode, :topk, :minscore,"
            " CAST(:filters AS jsonb))"
        ),
        {
            "id": str(uuid7()),
            "ws": workspace_id,
            "name": kb.metadata.name,
            "description": kb.spec.get("description") or "",
            "ctt": kb.spec.get("chunk_target_tokens") or 800,
            "cop": kb.spec.get("chunk_overlap_pct") or 15,
            "mode": kb.spec.get("retriever_mode") or "hybrid",
            "topk": kb.spec.get("retriever_top_k") or 5,
            "minscore": kb.spec.get("retriever_min_score"),
            "filters": json.dumps(kb.spec.get("retriever_filters") or {}),
        },
    )


async def _update_kb(conn: AsyncConnection, kb_id: str, kb: ResourceEnvelope) -> None:
    await conn.execute(
        text(
            "UPDATE knowledge_bases SET description = :description,"
            " chunk_target_tokens = :ctt, chunk_overlap_pct = :cop, retriever_mode = :mode,"
            " retriever_top_k = :topk, retriever_min_score = :minscore,"
            " retriever_filters = CAST(:filters AS jsonb) WHERE id = :id"
        ),
        {
            "id": kb_id,
            "description": kb.spec.get("description") or "",
            "ctt": kb.spec.get("chunk_target_tokens") or 800,
            "cop": kb.spec.get("chunk_overlap_pct") or 15,
            "mode": kb.spec.get("retriever_mode") or "hybrid",
            "topk": kb.spec.get("retriever_top_k") or 5,
            "minscore": kb.spec.get("retriever_min_score"),
            "filters": json.dumps(kb.spec.get("retriever_filters") or {}),
        },
    )


async def _create_profile(
    conn: AsyncConnection, workspace_id: str, name: str, cols: dict[str, Any]
) -> None:
    await conn.execute(
        text(
            "INSERT INTO model_profiles (id, workspace_id, name, provider, model, params,"
            " credential_id, is_default) VALUES (:id, :ws, :name, :provider, :model,"
            " CAST(:params AS jsonb), :credential_id, :is_default)"
        ),
        {"id": str(uuid7()), "ws": workspace_id, "name": name, **cols},
    )


async def _update_profile(conn: AsyncConnection, profile_id: str, cols: dict[str, Any]) -> None:
    await conn.execute(
        text(
            "UPDATE model_profiles SET provider = :provider, model = :model,"
            " params = CAST(:params AS jsonb), credential_id = :credential_id,"
            " is_default = :is_default, updated_at = now() WHERE id = :id"
        ),
        {"id": profile_id, **cols},
    )


async def _upsert_agent(
    conn: AsyncConnection,
    workspace_id: str,
    agent: ResourceEnvelope,
    id_maps: dict[str, dict[str, str]],
    skill_versions: dict[str, str],
    report: SyncReport,
) -> None:
    from tamtree_server.agents.api import _insert_version, _VersionFields

    spec = agent.spec
    name = agent.metadata.name

    def _resolve(key: str, table: str, kind: str) -> list[str]:
        refs = spec.get(key) or []
        if not isinstance(refs, list):
            raise TemplateError("sync_invalid", f"agent {name!r}: {key} must be a list")
        out = []
        for ref in refs:
            target = id_maps[table].get(str(ref))
            if target is None:
                raise TemplateError(
                    "sync_ref_missing", f"agent {name!r} references unknown {kind} {ref!r}"
                )
            out.append(target)
        return out

    persona_ref = spec.get("persona")
    persona_id = None
    if persona_ref:
        persona_id = id_maps["personas"].get(str(persona_ref))
        if persona_id is None:
            raise TemplateError(
                "sync_ref_missing", f"agent {name!r} references unknown persona {persona_ref!r}"
            )
    profile_ref = spec.get("model_profile")
    model_profile_id = None
    if profile_ref:
        model_profile_id = id_maps["model_profiles"].get(str(profile_ref))
        if model_profile_id is None:
            raise TemplateError(
                "sync_ref_missing",
                f"agent {name!r} references unknown model profile {profile_ref!r}",
            )
    skills = []
    for ref in spec.get("skills") or []:
        target = skill_versions.get(str(ref))
        if target is None:
            raise TemplateError(
                "sync_ref_missing", f"agent {name!r} references unknown skill {ref!r}"
            )
        skills.append(target)

    fields = _VersionFields(
        instructions=_spec_str(agent, "instructions"),
        model_profile_id=model_profile_id,
        persona_id=persona_id,
        policy_ids=_resolve("policies", "policies", "policy"),
        allow_general_subagents=bool(spec.get("allow_general_subagents", False)),
        memory_mode=str(spec.get("memory_mode") or "long_term"),
        model_tier=str(spec["model_tier"]) if spec.get("model_tier") else None,
        skill_version_ids=skills,
        tool_ids=_resolve("tools", "tools", "tool"),
        # Git-sync templates carry no per-tool attach options yet (that is
        # product-form only) -- every synced tool lands fully gated, same as
        # today, never a silent grant.
        tool_allow_autonomous={},
        knowledge_base_ids=_resolve("knowledge_bases", "knowledge_bases", "knowledge base"),
    )
    existing = await _existing(conn, "agents")
    if name in existing:
        agent_id = existing[name]
        await lock_parent(conn, "agents", agent_id)
        version = await next_version(conn, "agents", agent_id)
        report.updated_("Agent", name)
    else:
        agent_id, version = str(uuid7()), 1
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": name},
        )
        report.created_("Agent", name)
    version_id = await _insert_version(
        conn, workspace_id=workspace_id, agent_id=agent_id, version=version, fields=fields
    )
    await conn.execute(
        text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
        {"vid": version_id, "id": agent_id},
    )


async def _upsert_flow(
    conn: AsyncConnection,
    workspace_id: str,
    flow: ResourceEnvelope,
    registry: PluginRegistry,
    agent_ids: dict[str, str],
    flow_ids: dict[str, str],
    skill_versions: dict[str, str],
    credentials: dict[str, str],
    report: SyncReport,
) -> None:
    from tamtree_server.flows.studio_shared import _flow_routing
    from tamtree_server.v1.api import _check_skill_attachments, _validate_definition

    name = flow.metadata.name
    try:
        definition = FlowDefinition.model_validate(flow.spec)
    except ValueError as error:
        raise TemplateError("sync_invalid", f"flow {name!r}: {error}") from error
    data = definition.model_dump()
    data["pinned_data"] = {}
    data["settings"]["test_data_sources"] = {}
    manifests = _node_manifests(registry)

    error_ref = data["settings"].get("error_flow_id")
    if error_ref and str(error_ref) in flow_ids:
        data["settings"]["error_flow_id"] = flow_ids[str(error_ref)]

    for node in data["nodes"]:
        manifest = manifests.get(node["type"])
        params = node["params"]
        if manifest is not None and manifest.kind == "ai_root":
            agent_ref = params.get("agent_id")
            if agent_ref:
                mapped = agent_ids.get(str(agent_ref))
                if mapped is None:
                    raise TemplateError(
                        "sync_ref_missing", f"flow {name!r} references unknown agent {agent_ref!r}"
                    )
                params["agent_id"] = mapped
            skills_ref = params.get("skills")
            if isinstance(skills_ref, list) and skills_ref:
                resolved = []
                for ref in skills_ref:
                    target = skill_versions.get(str(ref))
                    if target is None:
                        raise TemplateError(
                            "sync_ref_missing", f"flow {name!r} references unknown skill {ref!r}"
                        )
                    resolved.append(target)
                params["skills"] = resolved
        if node["type"] == "tamtree.subworkflow" and params.get("flow_id"):
            mapped_flow = flow_ids.get(str(params["flow_id"]))
            if mapped_flow is None:
                raise TemplateError(
                    "sync_ref_missing",
                    f"flow {name!r} references unknown sub-workflow {params['flow_id']!r}",
                )
            params["flow_id"] = mapped_flow
        for cred_type, cred_ref in list(node.get("credentials", {}).items()):
            # secretRef name → id if the target env has it; else keep the name
            # (unbound secretRef — the user binds it before publishing)
            node["credentials"][cred_type] = credentials.get(str(cred_ref), str(cred_ref))

    rewritten = FlowDefinition.model_validate(data)
    # On this connection: a sync applies `Node` resources and the flows that use
    # them in the same transaction.
    _validate_definition(
        rewritten,
        registry,
        extra_manifests=await declarative_node_manifests_on(conn, workspace_id),
    )
    await _check_skill_attachments(conn, rewritten, registry)
    flow_type, task_queue = _flow_routing(rewritten)

    # Provenance travels with the artifact: a push from a code project stamps
    # `managed_by: code` so the studio guards hand-edits. A push always reasserts it
    # (repo is the source of truth), including clearing it back to studio-managed.
    managed_by = flow.metadata.managed_by

    existing = flow_ids.get(name)
    if existing is not None:
        await record_draft_revision(
            conn,
            workspace_id=workspace_id,
            flow_id=existing,
            definition=rewritten.model_dump(),
            source="push",
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " flow_type = :flow_type, task_queue = :task_queue,"
                " managed_by = :managed_by WHERE id = :id"
            ),
            {
                "id": existing,
                "definition": json.dumps(rewritten.model_dump()),
                "flow_type": flow_type,
                "task_queue": task_queue,
                "managed_by": managed_by,
            },
        )
        report.updated_("Flow", name)
    else:
        flow_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition, managed_by) VALUES (:id, :ws, :name, :flow_type,"
                " :task_queue, CAST(:definition AS jsonb), :managed_by)"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": name,
                "flow_type": flow_type,
                "task_queue": task_queue,
                "definition": json.dumps(rewritten.model_dump()),
                "managed_by": managed_by,
            },
        )
        flow_ids[name] = flow_id
        report.created_("Flow", name)
