"""`PluginRegistry` — the only code that imports plugin modules.

Discovery walks the standardized entry-point groups, resolves each entry
point's distribution manifest (`tamtree-plugin.toml` inside the root import
package), and fails fast: contract-semver mismatch, undeclared capability,
unknown/reserved group, or an allowlist miss refuses the plugin at boot with
a clear error — never a runtime surprise. Core packages resolve every
extension through the typed lookups here (never a concrete import).
"""

import hashlib
import importlib.metadata
import importlib.resources
import importlib.util
import logging
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from tamtree_plugin_sdk._version import CONTRACTS_VERSION
from tamtree_plugin_sdk.context import Node
from tamtree_plugin_sdk.credential_setup import CredentialSetupProvider
from tamtree_plugin_sdk.credential_types import CredentialTypeSpec
from tamtree_plugin_sdk.curated import CuratedBackend
from tamtree_plugin_sdk.embeddings import EmbeddingProvider
from tamtree_plugin_sdk.extension_manifest import extension_manifest_of
from tamtree_plugin_sdk.extensions import (
    CredentialProvider,
    EvalJudge,
    GuardrailDetector,
    KnowledgeSource,
    MemoryStore,
    SkillSource,
    TelemetryExporter,
)
from tamtree_plugin_sdk.functions import FunctionProvider
from tamtree_plugin_sdk.groups import (
    ENTRY_POINT_GROUPS,
    GROUP_CHUNK_ENRICHERS,
    GROUP_CHUNKERS,
    GROUP_CREDENTIAL_PROVIDERS,
    GROUP_CREDENTIAL_SETUP,
    GROUP_CREDENTIAL_TYPES,
    GROUP_CURATED_BACKENDS,
    GROUP_DOCUMENT_PARSERS,
    GROUP_EMBEDDING_PROVIDERS,
    GROUP_EVAL_JUDGES,
    GROUP_FUNCTION_PROVIDERS,
    GROUP_GUARDRAILS,
    GROUP_KNOWLEDGE_PROVIDERS,
    GROUP_KNOWLEDGE_SOURCES,
    GROUP_MEMORY_STORES,
    GROUP_NODES,
    GROUP_PLUGINS,
    GROUP_QUERY_TRANSFORMS,
    GROUP_RECORD_SOURCES,
    GROUP_RERANKERS,
    GROUP_SEARCH_PROVIDERS,
    GROUP_SKILL_SOURCES,
    GROUP_TELEMETRY_EXPORTERS,
    GROUP_TOOLBOX_IMAGES,
    GROUP_TOOLS,
    GROUP_VECTOR_STORES,
    RESERVED_ENTRY_POINT_GROUPS,
)
from tamtree_plugin_sdk.host import HostServices
from tamtree_plugin_sdk.knowledge_provider import KnowledgeProvider
from tamtree_plugin_sdk.pipeline import ChunkEnricher, Chunker, DocumentParser, QueryTransform
from tamtree_plugin_sdk.plugin_manifest import KIND_BY_GROUP, PluginManifest, PluginManifestError
from tamtree_plugin_sdk.records import RecordSource
from tamtree_plugin_sdk.registrar import PluginRegistrar
from tamtree_plugin_sdk.reranker import Reranker
from tamtree_plugin_sdk.search import SearchProvider
from tamtree_plugin_sdk.tiers import SUPPORTED_TIERS
from tamtree_plugin_sdk.toolbox import ToolboxImage, pinned_image_problem
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter

from tamtree_kernel.hooks import (
    AuditSink,
    AuthorizationPolicy,
    AuthProvider,
    EntitlementGate,
    PromotionApprover,
    WorkspaceResolver,
    WorkspaceSpanRouter,
)
from tamtree_kernel.semver import satisfies
from tamtree_kernel.svg_icon import IconAsset, IconRejected, validate_icon

logger = logging.getLogger(__name__)

HookName = Literal[
    "auth_provider",
    "workspace_resolver",
    "entitlement_gate",
    "audit_sink",
    "authorization_policy",
    "promotion_approver",
    "workspace_span_router",
]

_HOOK_PROTOCOLS: dict[str, type] = {
    "auth_provider": AuthProvider,
    "workspace_resolver": WorkspaceResolver,
    "entitlement_gate": EntitlementGate,
    "audit_sink": AuditSink,
    "authorization_policy": AuthorizationPolicy,
    "promotion_approver": PromotionApprover,
    "workspace_span_router": WorkspaceSpanRouter,
}

_FAMILY_PROTOCOLS: dict[str, type] = {
    GROUP_NODES: Node,
    GROUP_GUARDRAILS: GuardrailDetector,
    GROUP_EVAL_JUDGES: EvalJudge,
    GROUP_MEMORY_STORES: MemoryStore,
    GROUP_SKILL_SOURCES: SkillSource,
    GROUP_KNOWLEDGE_SOURCES: KnowledgeSource,
    GROUP_VECTOR_STORES: VectorStoreAdapter,
    GROUP_EMBEDDING_PROVIDERS: EmbeddingProvider,
    GROUP_RERANKERS: Reranker,
    GROUP_CREDENTIAL_PROVIDERS: CredentialProvider,
    GROUP_TELEMETRY_EXPORTERS: TelemetryExporter,
    GROUP_CURATED_BACKENDS: CuratedBackend,
    GROUP_FUNCTION_PROVIDERS: FunctionProvider,
    GROUP_RECORD_SOURCES: RecordSource,
    GROUP_KNOWLEDGE_PROVIDERS: KnowledgeProvider,
    GROUP_DOCUMENT_PARSERS: DocumentParser,
    GROUP_CHUNKERS: Chunker,
    GROUP_CHUNK_ENRICHERS: ChunkEnricher,
    GROUP_QUERY_TRANSFORMS: QueryTransform,
    GROUP_SEARCH_PROVIDERS: SearchProvider,
    GROUP_CREDENTIAL_SETUP: CredentialSetupProvider,
    GROUP_TOOLBOX_IMAGES: ToolboxImage,
}

_GROUPS_REQUIRING_SECRETS = frozenset({GROUP_CREDENTIAL_PROVIDERS})

# This package's import root: where the core defaults' entry point lives.
_KERNEL_ROOT = __name__.split(".", 1)[0]


def _missing_members(protocol: type, implementation: object) -> str:
    """The half of a failed `isinstance` the author actually needs: *which*
    member is absent.

    mypy already produces exactly this fact (`missing following "KnowledgeSource"
    protocol member: fetch`) and the registry has the same information — it just
    discarded it, leaving the boot error the least useful signal in the chain.

    Two constraints held here. `__protocol_attrs__` is a CPython 3.12
    implementation detail rather than public `typing` API, so it is read
    defensively and a future rename degrades the message instead of breaking the
    boot. And the empty diff is reported honestly: `isinstance` can fail with
    every member present — a non-`runtime_checkable` protocol, or a member
    shadowed by a falsy class attribute — and printing an empty list there would
    imply nothing is wrong.

    Called only from the two refusal branches, which abort the boot, so it has no
    cost on any success path.
    """
    attrs = getattr(protocol, "__protocol_attrs__", None)
    if not attrs:
        return ""
    missing = sorted(attr for attr in attrs if not hasattr(implementation, attr))
    if not missing:
        return (
            " — every declared member is present, so the mismatch is structural: "
            "check that the protocol is runtime_checkable and that no member is "
            "shadowed by a falsy class attribute"
        )
    return f" — missing: {', '.join(missing)}"


class PluginError(Exception):
    pass


class PluginRefusedError(PluginError):
    """Raised at boot when a plugin fails validation — the boot must not proceed."""


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    groups: list[str] = field(default_factory=list)
    # The installed distribution this plugin's entry point came from,
    # e.g. `("acme-tamtree-confluence", "1.2.0")`. The manifest name is the
    # plugin's identity; the *distribution* is what a pip requirement line pins,
    # so a convergence check between a declared `plugin_set` and what a process
    # actually loaded has to speak this vocabulary. `None` when the entry point
    # carries no distribution metadata — a test provider constructing
    # `EntryPoint`s by hand, most commonly — and every consumer tolerates that
    # rather than guessing.
    distribution: str | None = None
    distribution_version: str | None = None


@dataclass(frozen=True)
class FailedPlugin:
    """A plugin quarantined at boot.

    Its `load()`, an implementation's constructor or its `register()` raised
    something that is not a refusal, so everything it had registered was
    removed and boot went on without it. `error` is the exception's one-line
    form; `traceback_digest` names the full traceback in the log line written
    at the same moment, so the two can be matched without putting a traceback
    — which may carry paths or values — in an API response."""

    name: str
    group: str
    error: str
    traceback_digest: str
    at: str
    version: str = ""
    kinds: tuple[str, ...] = ()


def _default_entry_point_provider() -> Iterable[importlib.metadata.EntryPoint]:
    all_eps = importlib.metadata.entry_points()
    for group in sorted(ENTRY_POINT_GROUPS):
        yield from all_eps.select(group=group)


def _distribution_of(
    entry_point: importlib.metadata.EntryPoint,
) -> tuple[str | None, str | None]:
    """`(distribution name, version)` for the dist an entry point came from.

    Best-effort by design: `EntryPoint.dist` is populated when the entry point
    was read from installed metadata, and absent when one was constructed by
    hand (tests, ad-hoc registries). Nothing about loading a plugin depends on
    the answer, so a missing or unreadable dist is `(None, None)`, never a
    refusal.
    """
    dist = getattr(entry_point, "dist", None)
    if dist is None:
        return None, None
    try:
        return dist.name, dist.version
    except Exception:  # pragma: no cover - malformed installed metadata
        return None, None


def _icon_path_of(implementation: object) -> str | None:
    """The `icon` a node's or an extension's manifest declares, if any.

    Both `NodeManifest` and `ExtensionManifest` carry the field and mean the
    same thing by it, so this reads it structurally rather than
    branching on which of the two an implementation happens to hold.
    """
    manifest = getattr(implementation, "manifest", None)
    if manifest is None:
        return None
    icon = getattr(manifest, "icon", None)
    return icon if isinstance(icon, str) and icon else None


def _load_icon(root_package: str, icon_path: str, *, plugin: str, name: str) -> IconAsset:
    """Read and validate a plugin's bundled brand icon, or refuse the boot.

    Resolved against the plugin's root import package — the same
    `importlib.resources` anchor `tamtree-plugin.toml` uses, so an author who
    has placed one has already learned where the other goes.
    """
    if icon_path.startswith("/") or ".." in icon_path.split("/"):
        raise PluginRefusedError(
            f"plugin {plugin!r}: {name!r} declares icon {icon_path!r} — an icon path is "
            "relative to the plugin's own package and may not escape it"
        )
    if not icon_path.lower().endswith(".svg"):
        raise PluginRefusedError(
            f"plugin {plugin!r}: {name!r} declares icon {icon_path!r} — brand icons are "
            "SVG only, so a raster asset is refused rather than served unrenderable"
        )
    try:
        resource = importlib.resources.files(root_package)
        for part in icon_path.split("/"):
            resource = resource / part
        data = resource.read_bytes()
    except (ModuleNotFoundError, FileNotFoundError, OSError) as exc:
        raise PluginRefusedError(
            f"plugin {plugin!r}: {name!r} declares icon {icon_path!r} but the file is not "
            f"in package {root_package!r} — refused ({exc}). Ship it inside the package, "
            "next to tamtree-plugin.toml"
        ) from exc
    try:
        return validate_icon(data)
    except IconRejected as exc:
        raise PluginRefusedError(
            f"plugin {plugin!r}: {name!r} ships an unservable icon ({icon_path!r}) — {exc}"
        ) from exc


def _load_manifest(root_package: str) -> PluginManifest:
    """The plugin's `tamtree-plugin.toml`, read **without importing** the package.

    Importing runs the package's `__init__`, and a plugin whose
    vendor SDK is missing fails right there. Read through `find_spec`, a broken
    import surfaces at `entry_point.load()` instead, where it is a crash the
    registry quarantines — not a missing manifest, which is a refusal. A
    package that is not a plain directory (a zip, a namespace) falls back to
    `importlib.resources`, which does import it.
    """
    try:
        spec = importlib.util.find_spec(root_package)
    except (ImportError, ValueError):
        spec = None
    for location in (spec.submodule_search_locations or []) if spec is not None else []:
        candidate = Path(location) / "tamtree-plugin.toml"
        if candidate.is_file():
            return PluginManifest.from_toml(
                candidate.read_text(encoding="utf-8"), source=f"{root_package}/tamtree-plugin.toml"
            )
    try:
        resource = importlib.resources.files(root_package) / "tamtree-plugin.toml"
        text = resource.read_text(encoding="utf-8")
    except (ModuleNotFoundError, FileNotFoundError, OSError) as exc:
        raise PluginRefusedError(
            f"plugin package {root_package!r} does not ship a tamtree-plugin.toml "
            f"in its root package — refused ({exc})"
        ) from exc
    return PluginManifest.from_toml(text, source=f"{root_package}/tamtree-plugin.toml")


class PluginRegistry:
    """Discovers, validates, and exposes every extension family."""

    def __init__(
        self,
        *,
        contracts_version: str = CONTRACTS_VERSION,
        allowed_plugins: frozenset[str] | None = None,
        host: HostServices | None = None,
        strict: bool = False,
    ) -> None:
        self._contracts_version = contracts_version
        # A plugin that *crashes* on load is quarantined and boot
        # goes on; `strict` restores the old behaviour, where it stops boot.
        # Refusals stop boot either way.
        self._strict = strict
        self._failed: dict[str, FailedPlugin] = {}
        self._allowed_plugins = allowed_plugins
        self._host = host
        self._families: dict[str, dict[str, object]] = {g: {} for g in ENTRY_POINT_GROUPS}
        self._hooks: dict[str, object] = {}
        self._plugins: dict[str, LoadedPlugin] = {}
        self._node_plugins: dict[str, str] = {}
        # (group, name) -> owning plugin manifest name, for every family. The
        # node-only map above predates it and stays for its existing callers.
        self._family_plugins: dict[tuple[str, str], str] = {}
        self._plugin_by_root_package: dict[str, str] = {}
        # The reverse of the map above: which package to resolve a plugin's
        # bundled assets (its brand icon) against.
        self._root_package_by_plugin: dict[str, str] = {}
        # (group, name) -> the validated brand icon that extension declared.
        # Read once at load; the route serves these bytes without touching disk.
        self._icons: dict[tuple[str, str], IconAsset] = {}
        self._credential_type_plugins: dict[str, str] = {}
        # Declared settings key -> the plugin that declared it. The host's
        # `setting()` reads this to answer for keys no core allowlist knows.
        self._plugin_settings: dict[str, str] = {}

    @property
    def host(self) -> HostServices | None:
        """Host resources for plugins, or `None`.

        `None` on the ephemeral registries — `seed`, `template`, local `run`,
        `engine.local` — which have no service behind them. Consumers must
        tolerate that rather than assume a host is present."""
        return self._host

    # -- discovery ---------------------------------------------------------

    def discover(
        self,
        provider: Callable[[], Iterable[importlib.metadata.EntryPoint]] | None = None,
    ) -> None:
        entry_points = list((provider or _default_entry_point_provider)())
        # Deterministic order; the kernel's core defaults first so any other
        # registration wins (last registration wins). The kernel's root is
        # this module's, computed rather than spelled: a string here once meant a
        # rename would silently let the defaults override a plugin.
        entry_points.sort(
            key=lambda ep: (ep.module.split(".")[0] != _KERNEL_ROOT, ep.group, ep.name)
        )
        for entry_point in entry_points:
            self._load_entry_point(entry_point)

    def _load_entry_point(self, entry_point: importlib.metadata.EntryPoint) -> None:
        group = entry_point.group
        root_package = entry_point.module.split(".")[0]
        try:
            manifest = _load_manifest(root_package)
        except PluginManifestError as exc:
            raise PluginRefusedError(str(exc)) from exc
        self._validate(manifest, group)
        if manifest.name in self._failed:
            # Quarantined by an earlier entry point: the plugin is one unit, and
            # half of it registered is worse than none of it.
            return

        first_sighting = manifest.name not in self._plugins
        loaded = self._plugins.setdefault(manifest.name, LoadedPlugin(manifest=manifest))
        loaded.groups.append(group)
        if loaded.distribution is None:
            # Read once, from whichever entry point sighted the plugin first.
            # A plugin registering into three groups ships from one distribution.
            distribution, distribution_version = _distribution_of(entry_point)
            loaded.distribution = distribution
            loaded.distribution_version = distribution_version
        if first_sighting:
            # Once per plugin, not once per entry point: a plugin registering
            # into three groups declares its settings once and must not collide
            # with itself.
            self._register_settings(manifest)
        # Records which import package each plugin ships under, so a call made
        # later can be attributed back to the manifest that declared its
        # permissions (`plugin_for_module`).
        self._plugin_by_root_package[root_package] = manifest.name
        self._root_package_by_plugin.setdefault(manifest.name, root_package)

        try:
            self._load_target(entry_point, manifest, group)
        except PluginRefusedError:
            raise
        except Exception as error:
            if self._strict:
                raise
            self._quarantine(manifest.name, group, error)

    def _load_target(
        self, entry_point: importlib.metadata.EntryPoint, manifest: PluginManifest, group: str
    ) -> None:
        """Import the entry point and register what it yields. Refusals raise
        `PluginRefusedError`; anything else is a crash the caller quarantines."""
        target = entry_point.load()
        if group == GROUP_PLUGINS:
            if not callable(target):
                raise PluginRefusedError(
                    f"plugin {manifest.name!r}: {GROUP_PLUGINS} entry point must be a "
                    f"callable register(registrar), got {type(target)!r}"
                )
            # The plugin contract's view of this registry, bound to this plugin
            # (contracts 2.0) — never `self`.
            target(_Registrar(self, plugin=manifest.name))
            return

        implementations = target if isinstance(target, list | tuple) else [target]
        for implementation in implementations:
            instance = implementation() if isinstance(implementation, type) else implementation
            node_manifest = getattr(instance, "manifest", None) if group == GROUP_NODES else None
            if node_manifest is not None and getattr(node_manifest, "abstract", False):
                continue
            if group == GROUP_NODES and node_manifest is not None:
                # A node's identity is `manifest.name`: it is the type saved
                # flows refer to. A `name` attribute is read only to refuse one
                # that disagrees, since picking either would silently change
                # which type those flows meet.
                name = str(node_manifest.name)
                declared = getattr(instance, "name", None)
                if declared is not None and declared != name:
                    raise PluginRefusedError(
                        f"plugin {manifest.name!r}: node name {declared!r} does not match "
                        f"manifest.name {name!r}; remove the name attribute"
                    )
            elif group == GROUP_CURATED_BACKENDS:
                # This family's identity is `id` — the Protocol member that
                # matches `ToolSpec.entrypoint` — exactly as a telemetry
                # exporter's is `name`. Keying on the entry-point name instead
                # would let a backend be reachable under one spelling while
                # every error it raises names another.
                name = str(getattr(instance, "id", entry_point.name))
            else:
                name = str(getattr(instance, "name", entry_point.name))
            self.register(group, name, instance, plugin=manifest.name)

    def _quarantine(self, name: str, group: str, error: Exception) -> None:
        """Remove everything plugin `name` registered, in every group, and
        record it as failed. Logged at ERROR with the full traceback;
        the API sees only the one-line error and the traceback's digest."""
        trace = "".join(traceback.format_exception(error))
        loaded = self._plugins.get(name)
        digest = hashlib.sha256(trace.encode()).hexdigest()[:12]
        for key in [key for key, owner in self._family_plugins.items() if owner == name]:
            family, implementation = key
            self._families[family].pop(implementation, None)
            self._family_plugins.pop(key, None)
            self._icons.pop(key, None)
            if family == GROUP_NODES:
                self._node_plugins.pop(implementation, None)
        for type_name, owner in list(self._credential_type_plugins.items()):
            if owner == name:
                self._credential_type_plugins.pop(type_name, None)
                self._families[GROUP_CREDENTIAL_TYPES].pop(type_name, None)
        for setting, owner in list(self._plugin_settings.items()):
            if owner == name:
                self._plugin_settings.pop(setting, None)
        for package, owner in list(self._plugin_by_root_package.items()):
            if owner == name:
                self._plugin_by_root_package.pop(package, None)
        self._root_package_by_plugin.pop(name, None)
        self._plugins.pop(name, None)
        self._failed[name] = FailedPlugin(
            name=name,
            group=group,
            error=f"{type(error).__name__}: {error}"[:500],
            traceback_digest=digest,
            at=datetime.now(UTC).isoformat(),
            version=loaded.manifest.version if loaded is not None else "",
            kinds=tuple(loaded.manifest.kinds) if loaded is not None else (),
        )
        logger.error(
            "plugin %r failed to load from %s and was quarantined [trace %s]:\n%s",
            name,
            group,
            digest,
            trace,
        )

    def failed(self) -> dict[str, FailedPlugin]:
        """Plugins quarantined at boot, by manifest name."""
        return dict(self._failed)

    def _register_settings(self, manifest: PluginManifest) -> None:
        """Record this plugin's declared settings keys, refusing a clash.

        A key claimed by two plugins is an error rather than a precedence, the
        same posture as a credential-type clash: neither declaration is
        more authoritative, so there is no ordering to appeal to and silently
        picking one would hand a plugin another's configuration. The manifest's
        own prefix rule makes this near-impossible in practice — it can only
        happen when two plugin *names* normalize to the same slug, which is
        exactly the case worth naming out loud.
        """
        for key in manifest.capabilities.settings:
            owner = self._plugin_settings.get(key)
            if owner is not None and owner != manifest.name:
                raise PluginRefusedError(
                    f"setting {key!r} is declared by both {owner!r} and "
                    f"{manifest.name!r} — two plugins cannot own one key. Their names "
                    "normalize to the same settings prefix; rename one"
                )
            self._plugin_settings[key] = manifest.name

    def plugin_settings(self) -> dict[str, str]:
        """Declared settings key -> declaring plugin, across every loaded plugin."""
        return dict(self._plugin_settings)

    def _validate(self, manifest: PluginManifest, group: str) -> None:
        if self._allowed_plugins is not None and manifest.name not in self._allowed_plugins:
            raise PluginRefusedError(
                f"plugin {manifest.name!r} is not in TAMTREE_PLUGINS_ALLOWED — refused at boot"
            )
        if group not in ENTRY_POINT_GROUPS:
            raise PluginRefusedError(
                f"plugin {manifest.name!r} registers unknown entry-point group {group!r}"
            )
        if group in RESERVED_ENTRY_POINT_GROUPS:
            raise PluginRefusedError(
                f"plugin {manifest.name!r}: group {group!r} is reserved and not implemented in v1"
            )
        if not satisfies(self._contracts_version, manifest.contracts.sdk):
            raise PluginRefusedError(
                f"plugin {manifest.name!r} was built against SDK contracts "
                f"{manifest.contracts.sdk!r} but this instance provides "
                f"{self._contracts_version!r} — refused at boot"
            )
        kind = KIND_BY_GROUP[group]
        if kind not in manifest.kinds:
            raise PluginRefusedError(
                f"plugin {manifest.name!r} registers into {group!r} but does not declare "
                f"kind {kind!r} in its manifest — undeclared capability, refused"
            )
        if group in _GROUPS_REQUIRING_SECRETS and "secrets" not in (
            manifest.capabilities.permissions
        ):
            raise PluginRefusedError(
                f"plugin {manifest.name!r} registers a credential provider without "
                "declaring the 'secrets' permission — undeclared capability, refused"
            )

    # -- registration ------------------------------------------------------

    def register(self, group: str, name: str, implementation: object, *, plugin: str) -> None:
        if group not in ENTRY_POINT_GROUPS:
            raise PluginRefusedError(f"unknown entry-point group {group!r}")
        if group == GROUP_CREDENTIAL_TYPES:
            self._register_credential_type(name, implementation, plugin=plugin)
            return
        protocol = _FAMILY_PROTOCOLS.get(group)
        if protocol is not None and not isinstance(implementation, protocol):
            raise PluginRefusedError(
                f"plugin {plugin!r}: {name!r} does not satisfy the "
                f"{protocol.__name__} contract for group {group!r}"
                f"{_missing_members(protocol, implementation)}"
            )
        if group == GROUP_TOOLBOX_IMAGES:
            # A tag can be moved after the image was vetted; a digest cannot.
            problem = pinned_image_problem(str(getattr(implementation, "image", "")))
            if problem is not None:
                raise PluginRefusedError(f"plugin {plugin!r}: toolbox image {name!r}: {problem}")
        if group == GROUP_NODES:
            node_name = getattr(getattr(implementation, "manifest", None), "name", name)
            if node_name != name:
                raise PluginRefusedError(
                    f"plugin {plugin!r}: node registered as {name!r} but its manifest.name "
                    f"is {node_name!r}; a node is registered under its manifest.name"
                )
        existing = self._family_plugins.get((group, name))
        if existing is not None and existing != plugin:
            # A second plugin under the same name used to replace the first
            # silently, so which one ran depended on load order. Refused like a
            # credential type clash: the ambiguity stops the boot. The same
            # plugin registering a name again (a second discovery) is allowed.
            raise PluginRefusedError(
                f"plugin {plugin!r}: {group!r} name {name!r} is already registered by "
                f"plugin {existing!r}; rename one of them or uninstall one plugin"
            )
        self._validate_extension_manifest(group, name, implementation, plugin=plugin)
        self._register_icon(group, name, implementation, plugin=plugin)
        self._families[group][name] = implementation
        self._family_plugins[(group, name)] = plugin
        if group == GROUP_NODES:
            self._node_plugins[name] = plugin

    def replace(self, group: str, name: str, implementation: object, *, plugin: str) -> None:
        """Register `implementation` under a name another plugin may hold, on
        purpose: for the application and tests (a fake in place of the real
        one). A plugin's registrar has no such method, so two plugins can never
        do this to each other; `register` refuses it."""
        self._families[group].pop(name, None)
        self._family_plugins.pop((group, name), None)
        self._icons.pop((group, name), None)
        if group == GROUP_NODES:
            self._node_plugins.pop(name, None)
        self.register(group, name, implementation, plugin=plugin)

    def _register_icon(self, group: str, name: str, implementation: object, *, plugin: str) -> None:
        """Resolve and validate a declared brand icon, once, at load.

        Doing it here rather than per request is what makes a bad icon a boot
        refusal naming the plugin instead of a blank tile someone notices weeks
        later. Declaring none is the common case and costs nothing.
        """
        icon_path = _icon_path_of(implementation)
        if icon_path is None:
            return
        root_package = self._root_package_by_plugin.get(plugin)
        if root_package is None:
            # A registry built by hand (seed, template, local run) never sighted
            # an entry point, so there is no package to resolve against. The
            # extension still registers; it simply has no servable icon.
            return
        self._icons[(group, name)] = _load_icon(root_package, icon_path, plugin=plugin, name=name)

    def icon(self, group: str, name: str) -> IconAsset | None:
        """The validated brand icon for an extension, or `None` if it declared none."""
        return self._icons.get((group, name))

    def _register_credential_type(self, name: str, spec: object, *, plugin: str) -> None:
        """Register a `CredentialTypeSpec` — data, so no Protocol check applies.

        The one family where a name clash is an **error rather than a
        precedence**. Sources have a privilege ordering to appeal to (an
        operator-installed plugin outranks tenant data); credential types do not,
        because both carriers are equally authoritative. So a silent shadow would
        mean a user's secret landing in a differently-shaped store than the form
        they filled in, and ambiguity has to stop the boot instead.
        """
        if not isinstance(spec, CredentialTypeSpec):
            raise PluginRefusedError(
                f"plugin {plugin!r}: {GROUP_CREDENTIAL_TYPES!r} entry {name!r} is a "
                f"{type(spec).__name__}, not a CredentialTypeSpec — this group carries "
                "data, not an implementation"
            )
        if spec.type != name:
            raise PluginRefusedError(
                f"plugin {plugin!r}: {GROUP_CREDENTIAL_TYPES!r} registers {name!r} but the "
                f"spec declares type {spec.type!r} — the credential form would be unresolvable"
            )
        existing = self._credential_type_plugins.get(name)
        if existing is not None and existing != plugin:
            raise PluginRefusedError(
                f"credential type {name!r} is contributed by both {existing!r} and "
                f"{plugin!r} — refused at boot. A shadowed credential type would store a "
                "user's secret in a differently-shaped record than the form they filled in; "
                "rename one of them."
            )
        self._families[GROUP_CREDENTIAL_TYPES][name] = spec
        self._family_plugins[(GROUP_CREDENTIAL_TYPES, name)] = plugin
        self._credential_type_plugins[name] = plugin

    def _validate_extension_manifest(
        self, group: str, name: str, implementation: object, *, plugin: str
    ) -> None:
        """Refuse a declared `ExtensionManifest` that disagrees with reality.

        Both checks exist because the manifest is what the inventory, the config
        form and the resolution point read: a name mismatch makes the extension
        unresolvable from its own listing, and a tier the family does not support
        would advertise an authoring path that cannot work. Declaring no manifest
        stays legal — it means "not yet declared", not "invalid".
        """
        manifest = extension_manifest_of(implementation)
        if manifest is None:
            return
        if manifest.name != name:
            raise PluginRefusedError(
                f"plugin {plugin!r}: {group!r} registers {name!r} but its "
                f"ExtensionManifest declares name {manifest.name!r} — the inventory "
                "would be unresolvable, refused"
            )
        supported = SUPPORTED_TIERS.get(group)
        if supported is not None and manifest.tier not in supported:
            raise PluginRefusedError(
                f"plugin {plugin!r}: {name!r} declares tier {manifest.tier!r}, which "
                f"{group!r} does not support (supported: {sorted(supported)}) — refused"
            )
        if manifest.supports_probe and not callable(getattr(implementation, "probe", None)):
            raise PluginRefusedError(
                f"plugin {plugin!r}: {name!r} declares supports_probe but has no callable "
                "probe(config, *, credential) — the inventory would offer a "
                "'Test connection' button that cannot be answered, refused"
            )

    def register_hook(self, hook: HookName, implementation: object) -> None:
        protocol = _HOOK_PROTOCOLS[hook]
        if not isinstance(implementation, protocol):
            raise PluginRefusedError(
                f"hook {hook!r}: {type(implementation).__name__} does not satisfy "
                f"the {protocol.__name__} contract"
                f"{_missing_members(protocol, implementation)}"
            )
        self._hooks[hook] = implementation

    # -- typed lookups ----------------------------------------------

    def plugins(self) -> dict[str, LoadedPlugin]:
        return dict(self._plugins)

    def node_plugins(self) -> dict[str, str]:
        """Map registered node name → owning plugin manifest name."""
        return dict(self._node_plugins)

    def provider_plugin(self, group: str, name: str) -> str | None:
        """The plugin that registered `name` in `group`, or `None`.

        Needed wherever an error has to name what a caller collided with: a guess
        derived from the implementation's module path is wrong often enough to be
        harmful when the message says which plugin to uninstall."""
        return self._family_plugins.get((group, name))

    def plugin_for_module(self, module: str) -> LoadedPlugin | None:
        """The discovered plugin that ships `module`, or `None` if none does.

        How a call-time capability check finds the manifest that declared the
        permissions: the caller's module name maps to its root import
        package, which discovery recorded against the manifest. `None` means the
        caller is not a discovered plugin — core code, a test, or something that
        was never validated at boot."""
        return self._plugins.get(self._plugin_by_root_package.get(module.split(".")[0], ""))

    def families(self, group: str) -> dict[str, object]:
        """Everything registered in one group, untyped.

        The typed lookups below stay the way core code resolves an
        implementation — they say what you get back. This is for the code that
        is generic *over* families by construction (the `/api/extensions`
        inventory), where a per-family branch would be a list to keep in sync
        with `ENTRY_POINT_GROUPS` and would silently omit any family added
        later."""
        return dict(self._families.get(group, {}))

    def nodes(self) -> dict[str, Node]:
        return cast(dict[str, Node], dict(self._families[GROUP_NODES]))

    def tools(self) -> dict[str, object]:
        return dict(self._families[GROUP_TOOLS])

    def guardrails(self) -> dict[str, GuardrailDetector]:
        return cast(dict[str, GuardrailDetector], dict(self._families[GROUP_GUARDRAILS]))

    def judges(self) -> dict[str, EvalJudge]:
        return cast(dict[str, EvalJudge], dict(self._families[GROUP_EVAL_JUDGES]))

    def telemetry_exporters(self) -> dict[str, TelemetryExporter]:
        """Span exporters, by `OTEL_TRACES_EXPORTER` name. Empty on
        every instance that has not installed one — the normal case, since
        core's `console` and `otlp` are in-tree rather than entry points."""
        return cast(dict[str, TelemetryExporter], dict(self._families[GROUP_TELEMETRY_EXPORTERS]))

    def memory_stores(self) -> dict[str, MemoryStore]:
        return cast(dict[str, MemoryStore], dict(self._families[GROUP_MEMORY_STORES]))

    def skill_sources(self) -> dict[str, SkillSource]:
        return cast(dict[str, SkillSource], dict(self._families[GROUP_SKILL_SOURCES]))

    def knowledge_sources(self) -> dict[str, KnowledgeSource]:
        return cast(dict[str, KnowledgeSource], dict(self._families[GROUP_KNOWLEDGE_SOURCES]))

    def vector_stores(self) -> dict[str, VectorStoreAdapter]:
        return cast(dict[str, VectorStoreAdapter], dict(self._families[GROUP_VECTOR_STORES]))

    def embedding_providers(self) -> dict[str, EmbeddingProvider]:
        """In-process embedders. Empty on every instance that has not
        installed one, which is the normal case — hosted APIs are a
        `ModelProfile`, and `embed_texts` only consults this map first."""
        return cast(dict[str, EmbeddingProvider], dict(self._families[GROUP_EMBEDDING_PROVIDERS]))

    def rerankers(self) -> dict[str, Reranker]:
        return cast(dict[str, Reranker], dict(self._families[GROUP_RERANKERS]))

    def function_providers(self) -> dict[str, FunctionProvider]:
        """The clouds the Cloud Function node can call, by `name`.
        `https` and `aws_lambda` are core; Cloud Run and Azure are first-party
        plugins in the verified image."""
        return cast(dict[str, FunctionProvider], dict(self._families[GROUP_FUNCTION_PROVIDERS]))

    def record_sources(self) -> dict[str, RecordSource]:
        """Where the Records nodes read and take work from, by
        `name`. Google Sheets is core; other providers are plugins."""
        return cast(dict[str, RecordSource], dict(self._families[GROUP_RECORD_SOURCES]))

    def knowledge_providers(self) -> dict[str, KnowledgeProvider]:
        """Providers a knowledge base may name as its backing, by
        `name`. `http` and `mcp` are core; every vendor is a plugin."""
        return cast(dict[str, KnowledgeProvider], dict(self._families[GROUP_KNOWLEDGE_PROVIDERS]))

    def document_parsers(self) -> dict[str, DocumentParser]:
        """Parsers a KB's pipeline may name, by `name`."""
        return cast(dict[str, DocumentParser], dict(self._families[GROUP_DOCUMENT_PARSERS]))

    def chunkers(self) -> dict[str, Chunker]:
        """Chunkers a KB's pipeline may name, by `name`."""
        return cast(dict[str, Chunker], dict(self._families[GROUP_CHUNKERS]))

    def chunk_enrichers(self) -> dict[str, ChunkEnricher]:
        """Enrichers a KB's pipeline may list, by `name`."""
        return cast(dict[str, ChunkEnricher], dict(self._families[GROUP_CHUNK_ENRICHERS]))

    def query_transforms(self) -> dict[str, QueryTransform]:
        """Query transforms retrieval may run, by `name`."""
        return cast(dict[str, QueryTransform], dict(self._families[GROUP_QUERY_TRANSFORMS]))

    def search_providers(self) -> dict[str, SearchProvider]:
        """The web search behind the built-in `web_search` tool, by
        `name`. Tavily is core (`tamtree_ai`); empty on a kernel-only boot."""
        return cast(dict[str, SearchProvider], dict(self._families[GROUP_SEARCH_PROVIDERS]))

    def toolbox_images(self) -> dict[str, ToolboxImage]:
        """Vetted tool images a Run tool step may name, by `name` (2.17.0).
        Each is pinned by digest; `register` refuses one that is not."""
        return cast(dict[str, ToolboxImage], dict(self._families[GROUP_TOOLBOX_IMAGES]))

    def curated_backends(self) -> dict[str, CuratedBackend]:
        """Contributed curated-tool backends, by `ToolSpec.entrypoint`.

        Read by the host when it composes the curated runtime, and empty on any
        instance that has installed none — the common case, since core's ffmpeg
        backend is in-tree rather than an entry point. A name here shadows
        nothing: the host merges its own backends first and refuses a clash, so
        a plugin cannot quietly replace `ffmpeg` with its own."""
        return cast(dict[str, CuratedBackend], dict(self._families[GROUP_CURATED_BACKENDS]))

    def credential_providers(self) -> dict[str, CredentialProvider]:
        return cast(dict[str, CredentialProvider], dict(self._families[GROUP_CREDENTIAL_PROVIDERS]))

    def credential_types(self) -> dict[str, CredentialTypeSpec]:
        """Contributed `CredentialTypeSpec`s — data, not implementations.

        Not `_FAMILY_PROTOCOLS`-checked, because there is no Protocol to satisfy:
        the merge with the server's built-in set is what consumes these."""
        return cast(dict[str, CredentialTypeSpec], dict(self._families[GROUP_CREDENTIAL_TYPES]))

    def credential_setup_providers(self) -> dict[str, CredentialSetupProvider]:
        """Contributed setup providers (credential setup), by `name`. The host
        merges its built-ins with these and refuses a name clash, the way it
        merges credential types — a provider is what a user follows into their
        own cloud account, so a silent shadow is not an option."""
        return cast(
            dict[str, CredentialSetupProvider], dict(self._families[GROUP_CREDENTIAL_SETUP])
        )

    def credential_type_plugins(self) -> dict[str, str]:
        """Map contributed credential type name → owning plugin manifest name."""
        return dict(self._credential_type_plugins)

    def auth_provider(self) -> AuthProvider:
        return cast(AuthProvider, self._hooks["auth_provider"])

    def workspace_resolver(self) -> WorkspaceResolver:
        return cast(WorkspaceResolver, self._hooks["workspace_resolver"])

    def entitlement_gate(self) -> EntitlementGate:
        return cast(EntitlementGate, self._hooks["entitlement_gate"])

    def audit_sink(self) -> AuditSink:
        return cast(AuditSink, self._hooks["audit_sink"])

    def authorization_policy(self) -> AuthorizationPolicy | None:
        """The registered policy, or `None`: the server then uses its own
        fixed-role table. Unlike the other hooks the kernel has no default,
        because the role table is the server's (authz-framework 3.1)."""
        return cast(AuthorizationPolicy | None, self._hooks.get("authorization_policy"))

    def promotion_approver(self) -> PromotionApprover | None:
        """The registered approver, or `None` on a registry the kernel defaults
        never ran on (a bare test registry): callers read that as "approve"."""
        return cast(PromotionApprover | None, self._hooks.get("promotion_approver"))

    def workspace_span_router(self) -> WorkspaceSpanRouter | None:
        """The registered router, or `None` on a registry the kernel defaults
        never ran on: callers read that as "no workspace destinations"."""
        return cast(WorkspaceSpanRouter | None, self._hooks.get("workspace_span_router"))


class _Registrar:
    """`PluginRegistrar` over a `PluginRegistry`, bound to one plugin.

    What `_load_entry_point` hands a `tamtree.plugins` callable. `register`
    attributes every registration to the plugin the registrar was made for, so a
    plugin cannot register under another plugin's name."""

    def __init__(self, registry: PluginRegistry, *, plugin: str) -> None:
        self._registry = registry
        self._plugin = plugin

    @property
    def host(self) -> HostServices | None:
        return self._registry.host

    def register(self, group: str, name: str, implementation: object) -> None:
        self._registry.register(group, name, implementation, plugin=self._plugin)

    def register_hook(self, hook: str, implementation: object) -> None:
        """Not part of `PluginRegistrar`: refused by name so a 1.x plugin that
        still calls it learns why, instead of reading an `AttributeError`."""
        raise PluginRefusedError(
            f"plugin {self._plugin!r}: {hook!r} is an application hook, and application "
            "hooks are registered by the application, not by plugins (contracts 2.0)"
        )


def unwrap_registrar(registrar: PluginRegistrar) -> PluginRegistry:
    """The full registry behind a registrar, for the application's own
    `tamtree.plugins` callables (the core defaults, `tamtree_server`'s adapters),
    which register hooks or need lookups a plugin may not make.

    It lives in the kernel, which a plugin cannot import (it is never
    published), so the plugin contract stays narrow without a list of trusted
    package names. A `PluginRegistry` passed straight in is returned as is, so
    a test that calls a `register` function directly keeps working."""
    if isinstance(registrar, PluginRegistry):
        return registrar
    if isinstance(registrar, _Registrar):
        return registrar._registry
    raise TypeError(f"{type(registrar).__name__} is not a registrar the kernel made")
