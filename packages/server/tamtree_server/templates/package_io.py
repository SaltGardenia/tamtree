"""Template packages — export closure + import install.

A package is a zip (or directory) of Git-sync YAML resources plus a
`template.yaml` manifest. Export walks a flow's dependency closure (nested
sub-workflows and error handlers, agents, personas, skills, knowledge-base
configs, policies), rewrites every workspace id into a package-local slug or
requirement slot, and refuses to emit secret material. Import re-verifies the
package (manifest, plugin requirements, secret scan), then installs everything
as drafts in one transaction with the importer's own credential/model bindings.
Export lives in `templates.export` and the install in `templates.install`;
this module parses and verifies packages, and holds what both share.

Normative rules enforced here: no secret material at export or import;
drafts only (activation stays behind publish + gate); imported skills go
through the scan machinery (inline verdict here, async re-scan dispatched
by the API layer); triggers arrive inert because drafts never register them;
policies always install as `advisory` — promoting to mandatory is the
importer's RBAC-gated decision, never the package author's.
"""

import hashlib
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError
from tamtree_ai.skills.scan import scan_skill_markdown
from tamtree_evals import FlowFixture
from tamtree_kernel import (
    LoadedPlugin,
    PluginRegistry,
    PluginRequirement,
    ResourceEnvelope,
    TemplateManifest,
    spec_errors,
)
from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_kernel.semver import satisfies

if TYPE_CHECKING:  # `template_collisions` imports this module, so the
    # runtime dependency stays one-way and the plan type is a type only.
    pass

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


def _node_manifests(registry: PluginRegistry) -> dict[str, Any]:
    return {name: impl.manifest for name, impl in registry.nodes().items()}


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


def _spec_str(resource: ResourceEnvelope, key: str, default: str = "") -> str:
    value = resource.spec.get(key, default)
    if not isinstance(value, str):
        raise TemplateError(
            "template_invalid",
            f"{resource.kind} {resource.metadata.name!r}: {key} must be a string",
        )
    return value
