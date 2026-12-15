"""Template packages — export closure + import install.

A package is a zip (or directory) of Git-sync YAML resources plus a
`template.yaml` manifest. Export walks a flow's dependency closure (nested
sub-workflows and error handlers, agents, personas, skills, knowledge-base
configs, policies), rewrites every workspace id into a package-local slug or
requirement slot, and refuses to emit secret material. Import re-verifies the
package (manifest, plugin requirements, secret scan), then installs everything
as drafts in one transaction with the importer's own credential/model bindings.

Normative rules enforced here: no secret material at export or import;
drafts only (activation stays behind publish + gate); imported skills go
through the scan machinery (inline verdict here, async re-scan dispatched
by the API layer); triggers arrive inert because drafts never register them;
policies always install as `advisory` — promoting to mandatory is the
importer's RBAC-gated decision, never the package author's.
"""

import contextlib
import hashlib
import io
import json
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_ai.skills.scan import scan_skill_markdown
from tamtree_evals import FlowFixture
from tamtree_kernel import (
    AppRequirement,
    CredentialSlot,
    FlowDefinition,
    LoadedPlugin,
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
    spec_errors,
    uuid7,
)
from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_kernel.semver import satisfies
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES

from tamtree_server.agent_pins import PIN_PARAM
from tamtree_server.crew_member_agents import materialize_blank_members
from tamtree_server.declarative_extensions import (
    DeclarativeExtensionClash,
    SpecVersionError,
    declarative_node_manifests_on,
    upsert_declarative_extension,
)
from tamtree_server.draft_history import record_draft_revision
from tamtree_server.flow_refs import ERROR_FLOW, referenced_flows
from tamtree_server.skill_provenance import upsert_source_ref
from tamtree_server.versioning import VERSIONED, lock_parent
from tamtree_server.versioning import next_version as allocate_version

if TYPE_CHECKING:  # `template_collisions` imports this module, so the
    # runtime dependency stays one-way and the plan type is a type only.
    from tamtree_server.template_collisions import InstallPlan

MANIFEST_PATH = "template.yaml"
MAX_PACKAGE_BYTES = 5 * 1024 * 1024  # compressed and per decompressed member
MAX_PACKAGE_FILES = 200
# The decompressed total, so a package of many
# members just under the per-member cap cannot unpack to hundreds of MB.
MAX_PACKAGE_UNPACKED_BYTES = 4 * MAX_PACKAGE_BYTES

_KIND_DIRS = {
    "Flow": "flows",
    "Agent": "agents",
    "Skill": "skills",
    "Persona": "personas",
    "Policy": "policies",
    "KnowledgeBase": "knowledge",
    "KnowledgeSource": "knowledge-sources",
    "Node": "nodes",
    # workflow-promote. An Asset's YAML sits at `assets/<slug>.yaml` and its
    # bytes at `assets/<slug>/<file>` — one directory, no clash.
    "EvalSuite": "evals",
    "Asset": "assets",
}

# The kb columns a template carries — config only, never documents.
_KB_FIELDS = (
    "description",
    "chunk_target_tokens",
    "chunk_overlap_pct",
    "retriever_mode",
    "retriever_top_k",
    "retriever_min_score",
    "retriever_filters",
)


class TemplateError(Exception):
    """A package problem the caller reports verbatim (API maps to 422)."""

    def __init__(self, code: str, message: str, detail: object = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


@dataclass
class TemplatePackage:
    manifest: TemplateManifest
    resources: list[tuple[str, ResourceEnvelope]]  # (package path, resource)
    # The binary members an `Asset` resource points at,
    # by package path. Never YAML and never listed in `spec.resources`; the
    # parser admits a member here only when an Asset names it and its sha256
    # matches, so a package cannot smuggle arbitrary files past the manifest.
    files: dict[str, bytes] = field(default_factory=dict)
    # Export-time notes for the person downloading: the draft went
    # because nothing was published, a sub-workflow was never published, an
    # asset id was an expression. Not part of the package.
    warnings: list[str] = field(default_factory=list)

    def by_kind(self, kind: str) -> list[ResourceEnvelope]:
        return [resource for _, resource in self.resources if resource.kind == kind]


@dataclass
class InstallResult:
    flows: dict[str, str] = field(default_factory=dict)  # slug -> new id
    agents: dict[str, str] = field(default_factory=dict)
    skills: dict[str, str] = field(default_factory=dict)  # slug -> skill id
    skill_versions: dict[str, str] = field(default_factory=dict)  # slug -> version id
    personas: dict[str, str] = field(default_factory=dict)
    knowledge_bases: dict[str, str] = field(default_factory=dict)
    policies: dict[str, str] = field(default_factory=dict)
    # Declarative extensions installed from the package (name -> row id).
    knowledge_sources: dict[str, str] = field(default_factory=dict)
    nodes: dict[str, str] = field(default_factory=dict)
    # The `(kind, package slug)` pairs this install **bound to** an
    # existing workspace resource rather than creating. They appear in the maps
    # above like any other id — references resolve identically — so provenance
    # needs this set to tell the two apart and record `disposition = 'reused'`.
    # A reused resource is never deleted by a lifecycle operation:
    # the workspace owned it first.
    reused: set[tuple[str, str]] = field(default_factory=set)
    # The `(kind, slug)` pairs this install wrote a
    # new draft or version onto an existing resource for (`disposition =
    # 'updated'`). Like `reused`, the workspace owned them first.
    updated: set[tuple[str, str]] = field(default_factory=set)
    eval_suites: dict[str, str] = field(default_factory=dict)
    # Flow slug -> the first case its own shipped suite
    # installed, so "Open the workflow" lands on Test with that case.
    test_cases: dict[str, str] = field(default_factory=dict)
    assets: dict[str, str] = field(default_factory=dict)
    # Package sets the imported Code steps declare that are now
    # `resolving` — the API dispatches their resolution after commit.
    package_sets: list[str] = field(default_factory=list)


# -- slugs / serialization -----------------------------------------------------


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "resource"


def _unique_display_name(name: str, taken: set[str]) -> str:
    """A free workspace-visible name. Unlike `_unique_slug` this keeps the
    author's punctuation and only suffixes when the name is already taken —
    which is what the unique `(workspace_id, name)` constraint on flows
    requires of a second package that would otherwise 409."""
    if name not in taken:
        taken.add(name)
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    candidate = f"{name} ({n})"
    taken.add(candidate)
    return candidate


def _unique_slug(name: str, taken: set[str]) -> str:
    base = _slugify(name)
    slug = base
    counter = 2
    while slug in taken:
        slug = f"{base}-{counter}"
        counter += 1
    taken.add(slug)
    return slug


def _resource_yaml(resource: ResourceEnvelope) -> str:
    return yaml.safe_dump(resource.model_dump(by_alias=True, exclude_none=True), sort_keys=False)


def package_to_zip(package: TemplatePackage) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        manifest_yaml = yaml.safe_dump(
            package.manifest.model_dump(by_alias=True, exclude_none=True), sort_keys=False
        )
        archive.writestr(MANIFEST_PATH, manifest_yaml)
        for path, resource in package.resources:
            archive.writestr(path, _resource_yaml(resource))
        for path, data in sorted(package.files.items()):
            archive.writestr(path, data)
    return buffer.getvalue()


def _safe_member_path(name: str) -> str:
    """Reject absolute paths and traversal — package paths are plain relative."""
    normalized = posixpath.normpath(name)
    if normalized.startswith(("/", "..")) or "\\" in name:
        raise TemplateError("template_invalid", f"unsafe path in package: {name!r}")
    return normalized


def parse_package_zip(data: bytes) -> TemplatePackage:
    """Parse + structurally validate an uploaded package (fail-fast)."""
    if len(data) > MAX_PACKAGE_BYTES:
        raise TemplateError("template_invalid", "package exceeds the 5 MB limit")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise TemplateError("template_invalid", "not a zip archive") from error
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_PACKAGE_FILES:
            raise TemplateError("template_invalid", "package has too many files")
        files: dict[str, bytes] = {}
        unpacked = 0
        for info in infos:
            if info.is_dir():
                continue
            if info.file_size > MAX_PACKAGE_BYTES:
                raise TemplateError("template_invalid", f"{info.filename} is too large")
            # The header's size bounds what `read` returns, so the running
            # total is checked before anything is decompressed.
            unpacked += info.file_size
            if unpacked > MAX_PACKAGE_UNPACKED_BYTES:
                raise TemplateError("template_invalid", "package unpacks to more than 20 MB")
            files[_safe_member_path(info.filename)] = archive.read(info)
    return _package_from_files(files)


def load_package_dir(root: "Path") -> TemplatePackage:
    """Parse an unpacked package directory (CLI install, `examples/` CI)."""
    files: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = path.read_bytes()
    return _package_from_files(files)


def _parse_yaml(path: str, data: bytes) -> Any:
    try:
        return yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as error:
        raise TemplateError("template_invalid", f"{path}: not valid YAML") from error


def _package_from_files(files: dict[str, bytes]) -> TemplatePackage:
    if MANIFEST_PATH not in files:
        raise TemplateError("template_invalid", f"package has no {MANIFEST_PATH}")
    try:
        manifest = TemplateManifest.model_validate(_parse_yaml(MANIFEST_PATH, files[MANIFEST_PATH]))
    except ValueError as error:
        raise TemplateError("template_invalid", f"invalid {MANIFEST_PATH}: {error}") from error
    resources: list[tuple[str, ResourceEnvelope]] = []
    seen: set[tuple[str, str]] = set()
    for path in manifest.spec.resources:
        safe = _safe_member_path(path)
        if safe not in files:
            raise TemplateError("template_invalid", f"manifest names missing file {path}")
        try:
            resource = ResourceEnvelope.model_validate(_parse_yaml(safe, files[safe]))
        except ValueError as error:
            raise TemplateError("template_invalid", f"{path}: invalid resource: {error}") from error
        problems = spec_errors(resource.kind, resource.spec)
        if problems:
            # `extra="forbid"` on the envelope only ever guarded
            # apiVersion/kind/metadata/spec — never anything *inside* spec — so a
            # typo'd key was not an error. `instuctions:` installed an agent with
            # empty instructions and returned 201. Now the parse fails and names
            # the field, at export, at import, and in `template validate`.
            raise TemplateError(
                "template_invalid",
                f"{path}: invalid {resource.kind} spec: " + "; ".join(problems),
                detail=problems,
            )
        key = (resource.kind, resource.metadata.name)
        if key in seen:
            raise TemplateError(
                "template_invalid", f"duplicate {resource.kind} {resource.metadata.name!r}"
            )
        seen.add(key)
        resources.append((safe, resource))
    if not any(resource.kind == "Flow" for _, resource in resources):
        raise TemplateError("template_invalid", "a template must contain at least one Flow")
    _check_flow_test_suites(resources)
    return TemplatePackage(
        manifest=manifest, resources=resources, files=_asset_members(resources, files)
    )


def _check_flow_test_suites(resources: list[tuple[str, ResourceEnvelope]]) -> None:
    """A `flow_tests` suite names a Flow in this package,
    and each case's `fixture` is a valid `FlowFixture`. The kernel's spec
    model checks the rest; it cannot see `tamtree_evals`, so this is where the
    fixture's shape is held to the one the API and the eval gateway use. Step
    ids the flow no longer has are not an error here — the case reads stale."""
    flows = {resource.metadata.name for _, resource in resources if resource.kind == "Flow"}
    for path, resource in resources:
        if resource.kind != "EvalSuite":
            continue
        flow = resource.spec.get("flow")
        if flow is not None and flow not in flows:
            raise TemplateError(
                "template_invalid",
                f"{path}: `flow` names {flow!r}, which this package has no Flow for",
            )
        for n, case in enumerate(resource.spec.get("cases") or []):
            fixture = case.get("fixture")
            if fixture is None:
                continue
            try:
                FlowFixture.model_validate(fixture)
            except ValidationError as error:
                label = case.get("name") or f"#{n + 1}"
                raise TemplateError(
                    "template_invalid",
                    f"{path}: case {label!r}: invalid fixture: {error.errors()[0]['msg']}",
                ) from error


ASSET_DIR = "assets"


def _asset_members(
    resources: list[tuple[str, ResourceEnvelope]], files: dict[str, bytes]
) -> dict[str, bytes]:
    """The binary members the package's `Asset` resources name, each
    checked against the digest its resource declares. A member no Asset names
    is ignored rather than carried — the manifest stays the only list of what
    a package contains."""
    members: dict[str, bytes] = {}
    for path, resource in resources:
        if resource.kind != "Asset":
            continue
        file_path = _safe_member_path(str(resource.spec.get("file", "")))
        if not file_path.startswith(f"{ASSET_DIR}/"):
            raise TemplateError(
                "template_invalid", f"{path}: an asset's file must live under {ASSET_DIR}/"
            )
        data = files.get(file_path)
        if data is None:
            raise TemplateError("template_invalid", f"{path}: names missing file {file_path}")
        if hashlib.sha256(data).hexdigest() != resource.spec.get("sha256"):
            raise TemplateError(
                "template_invalid", f"{path}: {file_path} does not match its sha256"
            )
        members[file_path] = data
    return members


# -- secret scan (at export AND import) ---------------------------------


def scan_package_for_secrets(package: TemplatePackage) -> None:
    """Refuse any secret material anywhere in the package. Reuses the
    skill scanner's secret rules over every serialized resource; the `size`
    rule only applies to skills (a large flow definition is legitimate)."""
    findings: list[str] = []
    for path, resource in package.resources:
        result = scan_skill_markdown(_resource_yaml(resource))
        for finding in result.findings:
            # Secret material only: the scanner's advisory tier is
            # authoring feedback for a skill author, and a flow definition that
            # links to a documentation site is not smuggling a credential.
            if finding.severity != "block":
                continue
            if finding.rule == "size" and resource.kind != "Skill":
                continue
            findings.append(f"{path}: {finding.rule} — {finding.detail}")
    # A carried asset that is text (a prompt file, a JSON lookup table)
    # can hold a key as easily as a flow can, so it is scanned like one. Binary
    # members are not text and the rules would only produce noise on them.
    for path, data in sorted(package.files.items()):
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for finding in scan_skill_markdown(content).findings:
            if finding.severity == "block" and finding.rule != "size":
                findings.append(f"{path}: {finding.rule} — {finding.detail}")
    if findings:
        raise TemplateError(
            "secret_material_found",
            "the package contains material that looks like secrets",
            detail=findings,
        )


# -- External-dependency slot lint (v2: mcp/knowledge slots) --------------

# Keys in a packaged resource spec that bind an external MCP server or KB. Such
# a binding must name a `requires` slot, never embed an endpoint (rule:
# "declare the requirement, bind it at install, never embed an endpoint").
_SLOT_BINDING_KEY = re.compile(r"mcp|knowledge|kb", re.IGNORECASE)
_URL_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)


def _walk_slot_urls(value: object, key: str, findings: list[str]) -> None:
    """Recurse a resource spec; flag raw URLs found under MCP/knowledge keys."""
    if isinstance(value, dict):
        for child_key, child in value.items():
            _walk_slot_urls(child, str(child_key), findings)
    elif isinstance(value, list):
        for item in value:
            _walk_slot_urls(item, key, findings)
    elif (
        isinstance(value, str)
        and _SLOT_BINDING_KEY.search(key)
        and _URL_SCHEME.match(value.strip())
    ):
        findings.append(f"{key} = {value!r}")


def lint_external_slot_refs(package: TemplatePackage) -> None:
    """Packaged resources reference external MCP servers and knowledge bases only
    by `requires` slot name — a raw endpoint URL in an MCP/KB field is refused.

    The rule applies to a resource *referencing* a dependency by slot, not to
    the dependency's own *declaration*. A `KnowledgeSource` resource is the
    declaration: its `operation` block is the endpoint, which is the entire point
    of it, so that subtree is exempt. Everything else about the resource is
    linted as normal — a KnowledgeSource may not embed an MCP endpoint either.
    """
    findings: list[str] = []
    for path, resource in package.resources:
        resource_findings: list[str] = []
        spec = resource.spec
        if resource.kind in ("KnowledgeSource", "Node"):
            spec = {key: value for key, value in spec.items() if key != "operation"}
        _walk_slot_urls(spec, "", resource_findings)
        findings.extend(f"{path}: {f}" for f in resource_findings)
    if findings:
        raise TemplateError(
            "external_ref_not_a_slot",
            "a packaged resource embeds an external MCP/knowledge endpoint URL "
            "directly; declare it under `spec.requires.mcp` or `spec.requires.knowledge` "
            "as a slot and reference it by slot name so the importer can bind their own",
            detail=findings,
        )


# -- install-time consent ---------------------------------------------


@dataclass
class GrantEndpoint:
    host: str
    resources: list[str] = field(default_factory=list)
    # True when the host is a `{param.…}` template rather than a literal. "This
    # package sends your data to a host you will type in later" is exactly what
    # an installer should be told, and it is not a lesser fact than a fixed host.
    user_supplied: bool = False


@dataclass
class GrantCredential:
    type: str
    resources: list[str] = field(default_factory=list)


@dataclass
class GrantAddition:
    kind: str
    name: str
    version: int = 1


@dataclass
class PackageGrants:
    """What installing this package will let it do — **derived, never declared**.

    The import pipeline already scanned for the *publisher's* mistakes and
    showed the *installer* nothing about what the package would do, while the
    artifact contained every fact needed. So this reads the validated specs — the
    same objects the runtime will execute — rather than any prose the publisher
    wrote. A package cannot understate its own reach, because it is not asked.
    """

    endpoints: list[GrantEndpoint] = field(default_factory=list)
    credentials: list[GrantCredential] = field(default_factory=list)
    adds: list[GrantAddition] = field(default_factory=list)
    settings: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        """True when there is nothing to consent to.

        A pure-content package — flows, agents, personas — reaches nothing and
        wants no credential, and interrupting its install with a confirm step
        would train people to click through the ones that matter.
        """
        return not (self.endpoints or self.credentials or self.adds or self.settings)


def _host_of(url: str) -> tuple[str, bool]:
    """The host an operation's URL points at, and whether the installer supplies it.

    Parsed off the raw template rather than a rendered URL, because nothing is
    rendered yet: a `{param.host}` authority stays as written and is flagged.
    already forbids `{credential.*}` here, so a templated authority can only ever
    be config the installer will provide.
    """
    authority = urlsplit(url).netloc or url
    return authority, "{" in authority


def derive_package_grants(package: TemplatePackage) -> PackageGrants:
    """The consent summary for one package.

    Every declarative resource contributes: its operation's host (and, for a
    trigger, its poll's), every `load_options` dropdown's host — which is a real
    egress the config form performs, and would be a dishonest omission — and the
    credential types it asks for.
    """
    endpoints: dict[tuple[str, bool], list[str]] = {}
    credentials: dict[str, list[str]] = {}
    adds: list[GrantAddition] = []

    for kind, model in (("KnowledgeSource", KnowledgeSourceSpec), ("Node", DeclarativeNodeSpec)):
        for resource in package.by_kind(kind):
            try:
                spec = model.model_validate(resource.spec)
            except ValidationError:
                # An invalid spec is the *installer's* 422 from the install
                # itself, with a far better message than anything this could
                # say. Summarizing it here would turn a validation error into a
                # confusing consent error.
                continue
            name = spec.kind
            adds.append(GrantAddition(kind=kind, name=name, version=spec.version))
            operations = [
                spec.poll_or_action if isinstance(spec, DeclarativeNodeSpec) else spec.operation
            ]
            operations += [
                param.load_options.operation
                for param in spec.params
                if param.load_options is not None
            ]
            for operation in operations:
                endpoints.setdefault(_host_of(operation.url), []).append(name)
            for requirement in spec.credentials:
                credentials.setdefault(requirement.type, []).append(name)

    return PackageGrants(
        endpoints=[
            GrantEndpoint(host=host, resources=sorted(set(names)), user_supplied=templated)
            for (host, templated), names in sorted(endpoints.items())
        ],
        credentials=[
            GrantCredential(type=type_, resources=sorted(set(names)))
            for type_, names in sorted(credentials.items())
        ],
        adds=sorted(adds, key=lambda addition: (addition.kind, addition.name)),
        # Declared plugin settings belong to the *code* tier, which a
        # template cannot carry — stated as empty rather than omitted, so the
        # shape does not change when a future carrier can.
        settings=[],
    )


# -- Plugin requirements (fail-fast) --------------------------------------


def _numeric_version(version: str) -> str:
    """Truncate a version to its leading numeric dotted parts so dev builds
    ("0.1.0.dev0") still semver-match ("0.1.0")."""
    parts: list[str] = []
    for part in version.strip().split("."):
        if not part.isdigit() or len(parts) == 3:
            break
        parts.append(part)
    return ".".join(parts) if parts else version


def unsatisfied_plugin_requirement(
    requirement: PluginRequirement, loaded: dict[str, LoadedPlugin]
) -> str | None:
    """The reason `requirement` is not satisfied by `loaded` (`registry.plugins()`),
    or `None` if it is. Split out of `check_plugin_requirements` so the catalog
    endpoint's readiness check can ask this per-template without raising —
    `registry.plugins()` is in-memory, so callers may call this in a loop."""
    plugin = loaded.get(requirement.name)
    if plugin is None:
        return (
            f"this template needs the plugin {requirement.name!r}, which is not "
            "installed on this instance"
        )
    for contract, wanted in requirement.contracts.items():
        have = (
            plugin.manifest.version
            if contract == "plugin"
            else plugin.manifest.contracts.sdk
            if contract == "sdk"
            else None
        )
        try:
            ok = have is not None and satisfies(_numeric_version(have), wanted)
        except ValueError:
            ok = False
        if not ok:
            return (
                f"plugin {requirement.name!r} does not satisfy the template's "
                f"{contract} requirement {wanted!r} (installed: {have!r})"
            )
    return None


def referenced_model_slots(package: TemplatePackage) -> set[str]:
    """The model slots the package's resources actually bind to.

    A slot can be *declared* in `requires.models` without any resource using it:
    that is how a package says "this needs a tool-capable chat model" for the
    catalog to display, while leaving the agent unbound so the importer picks a
    model before publishing — the convention every package in
    `examples/templates/` follows.: install used to demand a binding for
    every declared slot regardless, so a gallery import (which posts no
    bindings at all) failed on the declaration alone, and
    `test_every_packaged_example_imports_cleanly` went down with it.

    Three places reference a slot: an Agent's `spec.model_slot`, a flow node's
    `params.model_profile`, and an EvalSuite's `spec.judge_model_slot` —
    the same three the installer rewrites."""
    referenced: set[str] = set()
    for _, resource in package.resources:
        if resource.kind in ("Agent", "EvalSuite"):
            slot = resource.spec.get(
                "model_slot" if resource.kind == "Agent" else "judge_model_slot"
            )
            if slot:
                referenced.add(str(slot))
        elif resource.kind == "Flow":
            nodes = resource.spec.get("nodes")
            for node in nodes if isinstance(nodes, list) else []:
                params = node.get("params") if isinstance(node, dict) else None
                profile = params.get("model_profile") if isinstance(params, dict) else None
                if isinstance(profile, str) and profile:
                    referenced.add(profile)
    return referenced


def check_plugin_requirements(package: TemplatePackage, registry: PluginRegistry) -> None:
    loaded = registry.plugins()
    for requirement in package.manifest.spec.requires.plugins:
        reason = unsatisfied_plugin_requirement(requirement, loaded)
        if reason is not None:
            code = (
                "plugin_missing"
                if requirement.name not in loaded
                else "plugin_contract_unsatisfied"
            )
            raise TemplateError(code, reason)


# -- export ---------------------------------------------------------------------


def _node_manifests(registry: PluginRegistry) -> dict[str, Any]:
    return {name: impl.manifest for name, impl in registry.nodes().items()}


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


# -- import ----------------------------------------------------------------------


def _spec_str(resource: ResourceEnvelope, key: str, default: str = "") -> str:
    value = resource.spec.get(key, default)
    if not isinstance(value, str):
        raise TemplateError(
            "template_invalid",
            f"{resource.kind} {resource.metadata.name!r}: {key} must be a string",
        )
    return value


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
    from tamtree_server.agents_api import _SELECT, _ids, _insert_version, _tool_flag_map
    from tamtree_server.agents_api import _VersionFields as _AgentVersionFields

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


async def _install_template_package(  # noqa: C901, PLR0912, PLR0915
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
                # flow-node rewrite below simply doesn't fire for it.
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

    result = InstallResult()

    def planned_name(
        kind: str, resource: ResourceEnvelope, default: str | None = None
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
        entry = plan.get((kind, resource.metadata.name))
        if entry is None:
            return default if default is not None else _display_name(resource)
        if entry.action == "reuse":
            # The existing id goes into the same map a created one would, so
            # every downstream `_resolve_ref` resolves without knowing which
            # happened. `reused` is what keeps provenance honest about it.
            result.reused.add((kind, resource.metadata.name))
            return None
        return entry.name

    def update_target(kind: str, resource: ResourceEnvelope) -> str | None:
        """The existing resource the plan says to write a new draft
        or version onto, or `None`. Asked before `planned_name`, which would
        otherwise read an update as a create under the existing name."""
        entry = plan.get((kind, resource.metadata.name))
        if entry is None or entry.action != "update":
            return None
        result.updated.add((kind, resource.metadata.name))
        return str(entry.target_id)

    async def next_version(table: str, column: str, owner_id: str) -> int:
        # `table`/`column` are literals at every call site, never input; they
        # name a versions table, so map back to its parent to lock it.
        parent = next(p for p, tc in VERSIONED.items() if tc == (table, column))
        await lock_parent(conn, parent, owner_id)
        return await allocate_version(conn, parent, owner_id)

    async def add_content_version(
        kind: str, owner_id: str, content_md: str, extra: dict[str, Any] | None = None
    ) -> str:
        """A new active version of a persona or policy — how promote updates
        versioned content without touching its history."""
        table, versions, column = {
            "Persona": ("personas", "persona_versions", "persona_id"),
            "Policy": ("policies", "policy_versions", "policy_id"),
        }[kind]
        version_id = str(uuid7())
        await conn.execute(
            text(
                f"INSERT INTO {versions} (id, workspace_id, {column}, version, content_md)"
                " VALUES (:id, :ws, :owner, :version, :content_md)"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "owner": owner_id,
                "version": await next_version(versions, column, owner_id),
                "content_md": content_md,
                **(extra or {}),
            },
        )
        await conn.execute(
            text(f"UPDATE {table} SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": owner_id},
        )
        return version_id

    for persona in package.by_kind("Persona"):
        target = update_target("Persona", persona)
        if target is not None:
            await add_content_version("Persona", target, _spec_str(persona, "content_md"))
            result.personas[persona.metadata.name] = target
            continue
        name = planned_name("Persona", persona)
        if name is None:
            result.personas[persona.metadata.name] = str(
                plan[("Persona", persona.metadata.name)].target_id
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

    for policy in package.by_kind("Policy"):
        target = update_target("Policy", policy)
        if target is not None:
            # Content only: enforcement stays whatever the importer chose for
            # it — a promotion never makes a policy mandatory.
            await add_content_version("Policy", target, _spec_str(policy, "content_md"))
            result.policies[policy.metadata.name] = target
            continue
        name = planned_name("Policy", policy)
        if name is None:
            result.policies[policy.metadata.name] = str(
                plan[("Policy", policy.metadata.name)].target_id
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
        update_skill_id = update_target("Skill", skill)
        if update_skill_id is not None:
            skill_id, version_id = update_skill_id, str(uuid7())
            skill_version = await next_version("skill_versions", "skill_id", skill_id)
        else:
            # Reuse is never offered for skills and
            # `resolve_dispositions` rejects it, so this is always a name —
            # renamed or as authored.
            skill_name = planned_name("Skill", skill, parsed.name) or parsed.name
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

    for kb in package.by_kind("KnowledgeBase"):
        update_kb_id = update_target("KnowledgeBase", kb)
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
        kb_name = planned_name("KnowledgeBase", kb)
        if kb_name is None:
            result.knowledge_bases[kb.metadata.name] = str(
                plan[("KnowledgeBase", kb.metadata.name)].target_id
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

    # The declarative extensions a package can carry. One loop over both kinds
    # (`Node` included) rather than a block each: the install rules — validate
    # here so a malformed spec fails the install rather than the first *use*,
    # refuse a code-tier clash, refuse an unbumped version — are
    # family-agnostic, and two copies of them would drift.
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
                    conn,
                    workspace_id=workspace_id,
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

    from tamtree_server.agents_api import _insert_version, _VersionFields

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

    for agent in package.by_kind("Agent"):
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
        fields = _VersionFields(
            instructions=_spec_str(agent, "instructions"),
            model_profile_id=model_profile_id,
            persona_id=agent_persona_id,
            policy_ids=_agent_refs(
                agent.metadata.name, spec, "policies", result.policies, "policy"
            ),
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
        update_agent_id = update_target("Agent", agent)
        if update_agent_id is not None:
            # A new active version carrying the package's config. Tools
            # are environment-bound, so the agent keeps the ones prod attached
            # (and their autonomy flags) rather than losing them to a package
            # that never carries any.
            from tamtree_server.agents_api import _SELECT as _AGENT_SELECT
            from tamtree_server.agents_api import _tool_flag_map

            base = (
                await conn.execute(
                    text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": update_agent_id}
                )
            ).first()
            if base is not None:
                fields = dataclass_replace(
                    fields,
                    tool_ids=[str(tid) for tid in base.tool_ids or []],
                    tool_allow_autonomous=_tool_flag_map(base.tool_ids, base.tool_allow_autonomous),
                )
            version_id = await _insert_version(
                conn,
                workspace_id=workspace_id,
                agent_id=update_agent_id,
                version=await next_version("agent_versions", "agent_id", update_agent_id),
                fields=fields,
            )
            await conn.execute(
                text(
                    "UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"
                ),
                {"vid": version_id, "id": update_agent_id},
            )
            result.agents[agent.metadata.name] = update_agent_id
            continue
        agent_name = planned_name("Agent", agent)
        if agent_name is None:
            entry = plan[("Agent", agent.metadata.name)]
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
                    conn,
                    workspace_id,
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
            result.agents[agent.metadata.name] = existing_agent_id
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

    # flows: allocate every id first so cross-references resolve in one pass
    from tamtree_server.studio import _flow_routing
    from tamtree_server.v1 import _check_skill_attachments, _validate_definition

    # An App step needs its App deployed here first, at every
    # version the package's steps pin. Refused before any flow is written, with
    # the App named, rather than installing a step that fails on its first run.
    app_ids: dict[str, str] = {}
    for app_req in requires.apps:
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

    # Carried files go into the Asset Library before the flows that load
    # them. Content-addressed, so an identical file already here is reused —
    # which is why the step is pointed at the resulting *id* below rather than
    # the name it travelled under: a dedupe hit keeps its own name.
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
                conn,
                store,
                workspace_id,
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

    flow_resources = package.by_kind("Flow")
    update_flow_ids: dict[str, str] = {}
    for flow in flow_resources:
        # An updated flow keeps its id, so triggers, callbacks, webhook
        # URLs and run history all stay with it — the whole point of promoting.
        target = update_target("Flow", flow)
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
        try:
            definition = FlowDefinition.model_validate(flow.spec)
        except ValueError as error:
            raise TemplateError(
                "template_invalid", f"flow {flow.metadata.name!r}: {error}"
            ) from error
        data = definition.model_dump()
        data["pinned_data"] = {}
        data["settings"]["test_data_sources"] = {}
        error_ref = data["settings"].get("error_flow_id")
        if error_ref:
            data["settings"]["error_flow_id"] = _resolve_flow_ref(
                flow.metadata.name, error_ref, result.flows
            )
        for node in data["nodes"]:
            manifest = manifests.get(node["type"])
            if manifest is not None and manifest.kind == "ai_root":
                agent_ref = node["params"].get("agent_id")
                if agent_ref:
                    mapped_agent_id = result.agents.get(str(agent_ref))
                    if mapped_agent_id is None:
                        raise TemplateError(
                            "template_invalid",
                            f"flow {flow.metadata.name!r} references unknown agent {agent_ref!r}",
                        )
                    node["params"]["agent_id"] = mapped_agent_id
                node["params"].pop(PIN_PARAM, None)
                skills_ref = node["params"].get("skills")
                if isinstance(skills_ref, list) and skills_ref:
                    node["params"]["skills"] = [
                        _resolve_ref(flow.metadata.name, ref, result.skill_versions, "skill")
                        for ref in skills_ref
                    ]
                members = node["params"].get("members")
                if isinstance(members, list):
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
                                    f"flow {flow.metadata.name!r} member"
                                    f" {member.get('name')!r} references unknown agent"
                                    f" {member_ref!r}",
                                )
                            member["agent_id"] = mapped_member_agent
                        if member.get("model_profile"):
                            member_slot = str(member["model_profile"])
                            if member_slot in profile_names:
                                member["model_profile"] = profile_names[member_slot]
            # The other half of the slug round-trip — the base named in
            # the package resolves to the id it was installed under, so the
            # step indexes into (or searches) the KB that arrived with it.
            if declares_kb_param(manifest) and node["params"].get("kb_id"):
                node["params"]["kb_id"] = _resolve_ref(
                    flow.metadata.name,
                    str(node["params"]["kb_id"]),
                    result.knowledge_bases,
                    "knowledge base",
                )
            # Both node types name their child flow in the same param, and both
            # halves of the slug round-trip have to agree — a loop whose body
            # arrived as a slug would fail at run time, not at install.
            if node["type"] in ("tamtree.subworkflow", "tamtree.loop") and node["params"].get(
                "flow_id"
            ):
                node["params"]["flow_id"] = _resolve_flow_ref(
                    flow.metadata.name, str(node["params"]["flow_id"]), result.flows
                )
            if node["type"] == "tamtree.crew" and node["params"].get("crew_flow_id"):
                node["params"]["crew_flow_id"] = _resolve_flow_ref(
                    flow.metadata.name, str(node["params"]["crew_flow_id"]), result.flows
                )
            profile_param = node["params"].get("model_profile")
            if isinstance(profile_param, str) and profile_param in profile_names:
                node["params"]["model_profile"] = profile_names[profile_param]
            if node["type"] == "tamtree.app":
                app_ref = node["params"].get("app_id")
                if isinstance(app_ref, str) and app_ref in app_ids:
                    node["params"]["app_id"] = app_ids[app_ref]
            if node["type"] == "tamtree.load_asset" and not node["params"].get("asset_id"):
                asset_name = node["params"].get("name")
                if isinstance(asset_name, str) and asset_name in asset_ids_by_name:
                    node["params"]["asset_id"] = asset_ids_by_name[asset_name]
                    node["params"]["name"] = ""
            for cred_type, cred_slot in list(node.get("credentials", {}).items()):
                mapped_credential_id = credential_map.get(str(cred_slot))
                if mapped_credential_id is None:
                    raise TemplateError(
                        "mapping_incomplete",
                        f"flow {flow.metadata.name!r} needs credential slot {cred_slot!r} bound",
                    )
                node["credentials"][cred_type] = mapped_credential_id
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
            flow_plan = plan.get(("Flow", flow.metadata.name))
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
        from tamtree_server.code_packages import ensure_package_sets, node_package_sets

        for set_id in await ensure_package_sets(conn, workspace_id, node_package_sets(rewritten)):
            if set_id not in result.package_sets:
                result.package_sets.append(set_id)

    await _install_eval_suites(conn, workspace_id, package, plan, result, profile_names)
    return result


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


def declares_kb_param(manifest: Any) -> bool:
    """Whether this node binds to a knowledge base.

    Asked of the manifest rather than of a list of node names, because core
    names no vendor or plugin: `knowledge_search` and `knowledge_upsert` are the two in core
    today, and a plugin node that binds a KB must travel in a package without
    this module having heard of it. A `kb_id` param is the binding, so a param
    named `kb_id` is the question.
    """
    if manifest is None:
        return False
    return any(getattr(param, "name", "") == "kb_id" for param in getattr(manifest, "params", []))


def _resolve_ref(owner: str, ref: str, installed: dict[str, str], kind: str) -> str:
    target = installed.get(str(ref))
    if target is None:
        raise TemplateError("template_invalid", f"flow {owner!r} references unknown {kind} {ref!r}")
    return target
