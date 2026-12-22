"""The declarative tier's storage and its resolution point.

Two tiers, **one** resolution point per family. `ServerIngestor` used to look a
source kind up in `registry.knowledge_sources()`; it now calls
`resolve_knowledge_source()`, which checks the registry first and then this
table, and returns one `ResolvedKnowledgeSource` handle either way. Nothing
downstream of that call knows or cares which tier it got — the property that lets
a family gain the declarative tier without disturbing its code tier.

**Code wins a name clash**: an operator-installed plugin is a more
privileged, more deliberate act than a row of tenant data, so letting the row
shadow it would be a privilege inversion. The clash is always *surfaced* — a 422
on the resource write naming the conflicting plugin, and a boot warning for a row
that predates the plugin — and never silent.

Note the deliberate asymmetry with credential types, where a clash is an
error rather than a precedence: there, both carriers are equally authoritative, so
there is no ordering to appeal to.

**Version discipline is refusal, not convention** (/BC-G). Every write goes
through `upsert_declarative_extension`, and a write whose spec content changed
while `version` did not increase is refused — over the API, over git sync, over
template re-import, identically. Without it a workspace editing a spec silently
changes behaviour for every flow already using it, which is the single gap that
hurt self-hosters, SaaS users and marketplace publishers at once.
"""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.declarative_node_spec import DeclarativeNodeSpec, DeclarativeTriggerSpec
from tamtree_kernel.declarative_spec import DeclarativeExtensionSpec
from tamtree_kernel.ids import uuid7
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.extension_manifest import extension_manifest_of
from tamtree_plugin_sdk.extensions import IngestContext, SourceDocument
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_NODES
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.manifest import HttpOperationSpec, NodeManifest

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.bounded_cache import BoundedTTLCache

if TYPE_CHECKING:
    from tamtree_nodes.knowledge.chunking import FieldMap

logger = logging.getLogger(__name__)

#: What a declarative source's fetched records are stored as. JSONL rather than
#: a JSON array because it is append-shaped and because `record_format` already
#: routes this mime to the shared decoder — no new format, no new branch.
_RECORDS_MIME = "application/x-ndjson"

__all__ = [
    "DECLARATIVE_SPEC_MODELS",
    "DeclarativeExtensionClash",
    "DeclarativeKnowledgeSource",
    "PostgresDeclarativeNodeGate",
    "ResolvedKnowledgeSource",
    "ResolvedSource",
    "SpecVersionError",
    "check_version_bump",
    "declarative_extension_rows",
    "declarative_node_specs",
    "declarative_node_specs_on",
    "declarative_source_specs",
    "declarative_trigger_specs_on",
    "resolve_knowledge_source",
    "resolve_node_manifests",
    "spec_version",
    "upsert_declarative_extension",
    "warn_on_shadowed_declarative_extensions",
]

# Which declarative spec model validates a row, per family. A family absent here
# has no declarative tier yet; its rows (there should be none) are listed with a
# minimal manifest rather than dropped, so a spec that outlives its validator is
# visible instead of silently missing. Also what `check_version_bump` normalizes
# through, so key order and omitted defaults never read as a content change.
DECLARATIVE_SPEC_MODELS: dict[str, type[DeclarativeExtensionSpec]] = {
    GROUP_KNOWLEDGE_SOURCES: KnowledgeSourceSpec,
    GROUP_NODES: DeclarativeNodeSpec,
}


@runtime_checkable
class ResolvedKnowledgeSource(Protocol):
    """What the resolution point returns, whichever tier answered.

    Deliberately narrower than `KnowledgeSource`: it declares `fetch` and not
    `kind`. The kind is the key you looked *up* by, never something the caller
    reads back — and declaring it here would be unsatisfiable by both tiers at
    once, since the Protocol types it `ClassVar` (one kind per class, true of the
    code tier) while a declarative source is one class serving many kinds.
    """

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]: ...


@dataclass(frozen=True)
class ResolvedSource:
    """What the resolution point hands back: the handle, and what version it is.

    The version rides *beside* the handle rather than on `ResolvedKnowledgeSource`
    for the same reason `kind` is not on that Protocol (see above) — a data member
    there would be unsatisfiable by the code tier, whose implementations are
    classes written before versions existed. The design wanted the field on the
    Protocol; this is that requirement met without breaking tier symmetry.
    """

    source: "ResolvedKnowledgeSource"
    version: int


class SpecVersionError(Exception):
    """A declarative spec's content changed without its version increasing.

    Carries both versions because the message has to be actionable by an author
    who is looking at a file, not at a database: "you are at 3, bump to 4".
    """

    def __init__(
        self, family: str, name: str, *, installed: int, incoming: int, decreased: bool
    ) -> None:
        if decreased:
            reason = (
                f"version went backwards ({installed} → {incoming}). A republish may reuse "
                "its version only with identical content; going down is never allowed."
            )
        else:
            reason = (
                f"the spec changed but version stayed at {incoming}. Bump it to "
                f"{installed + 1} or higher — every flow already using this extension "
                "resolves it by name, and an unversioned edit changes their behaviour "
                "silently."
            )
        super().__init__(f"{name!r} in {family}: {reason}")
        self.family = family
        self.name = name
        self.installed = installed
        self.incoming = incoming


class DeclarativeExtensionClash(Exception):
    """A declarative extension names something a code plugin already provides."""

    def __init__(self, family: str, name: str, plugin: str) -> None:
        super().__init__(
            f"a code plugin already provides {name!r} for {family} "
            f"(from {plugin!r}); a declarative extension may not shadow it. "
            "Rename this resource, or uninstall the plugin."
        )
        self.family = family
        self.name = name
        self.plugin = plugin


# -- the declarative adapter ---------------------------------------------------


class DeclarativeKnowledgeSource:
    """A `KnowledgeSource` whose implementation is a spec, not a class.

    Satisfies the same Protocol the code tier does by delegating to the generic
     runtime — so the resolution point returns one shape and the ingest
    pipeline is unaware there are two tiers at all.
    """

    def __init__(self, spec: KnowledgeSourceSpec, *, block_private: bool = True) -> None:
        self.spec = spec
        self.kind = spec.kind
        self.name = spec.kind
        self._block_private = block_private

    @property
    def field_map(self) -> "FieldMap":
        """The declared `records:` block as the field map.

        Read reflectively by the ingest, so the record→chunk mapping is the *one*
        implementation shared with uploaded CSV/JSON files rather than a second
        one living here. `id_key` and `uri_key` join the metadata: both are how a
        retrieved chunk is traced back to the record it came from, and neither is
        text worth embedding.
        """
        from tamtree_nodes.knowledge.chunking import FieldMap

        mapping = self.spec.records
        metadata = [*mapping.metadata_keys, mapping.id_key]
        if mapping.uri_key:
            metadata.append(mapping.uri_key)
        # `dict.fromkeys` rather than a set: a stable order keeps the chunk
        # metadata comparable between runs, which the config fingerprint cares
        # about.
        return FieldMap(embed=tuple(mapping.embed_keys), metadata=tuple(dict.fromkeys(metadata)))

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        """Run the operation and yield **one** document holding every record.

        One document per API source, not one per record. Both shapes
        produce a single `kb_document` — only `emit_child` creates rows — but the
        difference matters three times over: a hundred one-line records become a
        hundred embedding calls and a hundred object writes when each is its own
        document, and the chunk text loses the field names that make a value
        findable. Handing the records to the `records_to_pieces` instead packs
        them, writes `"key: value"` lines, and means the mapping has exactly one
        implementation.

        The records are serialized as JSONL with **sorted keys**: that is the
        normalization the content hash needs, so a vendor that reorders its
        JSON fields between calls does not re-embed the whole source.

        A coroutine *returning* an async iterator, never an async generator —
        `KnowledgeSourceContract` awaits this call, and the generator form would
        raise. The inner `generate` is where the iteration actually lives.
        """
        from tamtree_nodes.declarative import execute_operation

        params = dict(config)
        credential = await _resolve_credential(self.spec, params, ctx)
        client = SafeHttpClient(block_private=self._block_private)
        spec = self.spec

        records: list[dict[str, Any]] = []
        try:
            async for record in execute_operation(
                spec.operation, params=params, credential=credential, http=client
            ):
                records.append(_validated_record(record, spec))
        finally:
            await client.aclose()

        body = "\n".join(
            json.dumps(record, sort_keys=True, default=str) for record in records
        ).encode("utf-8")
        content_ref = await ctx.put_object(body, _RECORDS_MIME)

        async def generate() -> AsyncIterator[SourceDocument]:
            yield SourceDocument(
                uri=spec.kind,
                mime_type=_RECORDS_MIME,
                content_ref=content_ref,
                metadata={"source_kind": spec.kind, "record_count": len(records)},
            )

        return generate()


async def _resolve_credential(
    spec: KnowledgeSourceSpec, params: dict[str, Any], ctx: IngestContext
) -> dict[str, str]:
    """The decrypted credential fields the operation's `auth` needs.

    A declarative source declares *which* credential type it needs; resolving one
    is the ingest context's job, and `IngestContext` v2 is where that landed.
    `credential_id` travels in the *document's own config* — that is where the
    binding a user made actually lives, and it is plumbing rather than a template
    param, so it is popped before the operation ever sees it.

    An `auth` block with nothing bound to it is refused here rather than sent
    unauthenticated: the request would fail at the vendor with a 401 the author
    has to work backwards from, and this says the actual thing that is wrong.
    """
    if spec.operation.auth is None:
        return {}
    credential_id = str(params.pop("credential_id", "") or "")
    if not credential_id:
        raise ValueError(
            f"{spec.kind}: this source authenticates, but the document's config binds no "
            "`credential_id`. Set one to a credential of type "
            f"{[c.type for c in spec.credentials] or 'the source declares'}."
        )
    return await ctx.credential(credential_id)


def _validated_record(record: Any, spec: KnowledgeSourceSpec) -> dict[str, Any]:
    """One fetched record, checked against what the spec claims about it.

    Both refusals name the block to fix, because both are authoring mistakes that
    otherwise surface as a confusing ingest failure on someone else's instance:
    a `record_path` pointing at a list of strings, and an `id_key` naming a field
    the vendor does not return.
    """
    mapping = spec.records
    if not isinstance(record, dict):
        raise ValueError(
            f"{spec.kind}: expected an object per record, got {type(record).__name__} — "
            "check `operation.response.record_path`"
        )
    if mapping.id_key not in record:
        raise ValueError(
            f"{spec.kind}: record has no {mapping.id_key!r} field, so it cannot be "
            "identified stably across re-fetches — check `records.id_key`"
        )
    return record


# -- storage -------------------------------------------------------------------


async def declarative_extension_rows(
    engine: AsyncEngine, workspace_id: str, family: str
) -> dict[str, dict[str, Any]]:
    """Raw `(name -> spec)` for one family in one workspace.

    Family-agnostic on purpose: the inventory lists every family through
    one query, and validating each spec against its family's model is the
    caller's job — a row for a family this build does not know about must still
    be listable rather than crash the page."""
    async with engine.begin() as conn:
        await set_tenant(conn, workspace_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT name, spec FROM declarative_extensions"
                    " WHERE workspace_id = :ws AND family = :family ORDER BY name"
                ),
                {"ws": workspace_id, "family": family},
            )
        ).all()
    return {
        str(row.name): (row.spec if isinstance(row.spec, dict) else json.loads(row.spec))
        for row in rows
    }


async def declarative_source_specs(
    engine: AsyncEngine, workspace_id: str
) -> dict[str, KnowledgeSourceSpec]:
    """Every declarative knowledge source installed in this workspace."""
    return {
        name: KnowledgeSourceSpec.model_validate(raw)
        for name, raw in (
            await declarative_extension_rows(engine, workspace_id, GROUP_KNOWLEDGE_SOURCES)
        ).items()
    }


async def declarative_node_specs_on(conn: Any, workspace_id: str) -> dict[str, DeclarativeNodeSpec]:
    """This workspace's declarative node specs, read on an open connection.

    The import paths (template install, git sync) and trigger registration write
    `Node` resources and the flows that use them in **one** transaction, so they
    must read the catalog through the same connection — a separate engine read
    would not see the node the package just installed, and importing a package
    containing both would fail on the flow with "unknown node type". Committed
    rows are visible here too, so an import that uses an already-installed node
    works the same way.
    """
    rows = (
        await conn.execute(
            text(
                "SELECT name, spec FROM declarative_extensions"
                " WHERE workspace_id = :ws AND family = :family ORDER BY name"
            ),
            {"ws": workspace_id, "family": GROUP_NODES},
        )
    ).all()
    specs: dict[str, DeclarativeNodeSpec] = {}
    for row in rows:
        raw = row.spec if isinstance(row.spec, dict) else json.loads(row.spec)
        try:
            specs[str(row.name)] = DeclarativeNodeSpec.model_validate(raw)
        except Exception:
            logger.warning(
                "declarative node %r in workspace %s does not validate and is omitted",
                row.name,
                workspace_id,
                exc_info=True,
            )
    return specs


async def declarative_node_manifests_on(conn: Any, workspace_id: str) -> dict[str, NodeManifest]:
    """This workspace's declarative node manifests, read on an open connection."""
    return {
        name: spec.node_manifest()
        for name, spec in (await declarative_node_specs_on(conn, workspace_id)).items()
    }


async def declarative_trigger_specs_on(
    conn: Any, workspace_id: str
) -> dict[str, DeclarativeTriggerSpec]:
    """`{node type: trigger spec}` for this workspace's declarative *triggers*.

    Only the trigger half — an action node has no entry here, which is what makes
    "is this type in this dict" the answer to "is this node a trigger" at
    registration time. Before, that question was a static map of shipped node
    types; a workspace's own triggers are rows, so it cannot be one any more.
    """
    return {
        name: spec.trigger
        for name, spec in (await declarative_node_specs_on(conn, workspace_id)).items()
        if spec.trigger is not None
    }


async def declarative_node_specs(
    engine: AsyncEngine, workspace_id: str, *, skip_invalid: bool = False
) -> dict[str, DeclarativeNodeSpec]:
    """Every declarative node installed in this workspace.

    `skip_invalid` is for the read paths that serve a *whole flow* — the palette
    and the engine's manifest overlay. There, one row whose spec no longer parses
    (a spec written against a later build, an operation whose validation tightened)
    must not take every other step down with it: the bad row goes missing and is
    logged, and every good one still resolves. The write paths never pass it —
    an invalid spec must fail loudly at the moment someone is installing it.
    """
    specs: dict[str, DeclarativeNodeSpec] = {}
    for name, raw in (await declarative_extension_rows(engine, workspace_id, GROUP_NODES)).items():
        try:
            specs[name] = DeclarativeNodeSpec.model_validate(raw)
        except Exception:
            if not skip_invalid:
                raise
            logger.warning(
                "declarative node %r in workspace %s does not validate against this build "
                "and is omitted from the catalog",
                name,
                workspace_id,
                exc_info=True,
            )
    return specs


def spec_version(spec: dict[str, Any]) -> int:
    """The version a raw spec dict declares, defaulting to 1.

    Read positionally rather than through the family's model so it works for a
    family whose validator this build does not have — an unknown row still gets
    version discipline, which is the half of it that matters most.
    """
    raw = spec.get("version", 1)
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 1 else 1


def _comparable_spec(family: str, spec: dict[str, Any]) -> dict[str, Any]:
    """The spec's content, normalized, with `version` removed.

    Round-tripped through the family's pydantic model where one exists, so an
    omitted default and a reordered key are not "changes" — otherwise reformatting
    a YAML file would demand a version bump and the rule would be noise. `version`
    itself is excluded or a bump alone would read as a content change.
    """
    model = DECLARATIVE_SPEC_MODELS.get(family)
    data: dict[str, Any]
    if model is None:
        data = dict(spec)
    else:
        try:
            data = model.model_validate(spec).model_dump(mode="json")
        except Exception:
            # An invalid spec is a real error, but it is the *caller's* to raise
            # with its own message; comparing raw here keeps this function from
            # turning a validation problem into a confusing version problem.
            data = dict(spec)
    data.pop("version", None)
    return data


def check_version_bump(
    *,
    family: str,
    name: str,
    old_spec: dict[str, Any],
    old_version: int,
    new_spec: dict[str, Any],
    new_version: int,
) -> None:
    """Refuse a changed spec that did not raise its version (BC-G).

    Equal content with a bumped version is allowed — a republish is legitimate.
    A decreased version is always refused, even with identical content: it makes
    the ordering consumers record meaningless.
    """
    if new_version < old_version:
        raise SpecVersionError(
            family, name, installed=old_version, incoming=new_version, decreased=True
        )
    if new_version > old_version:
        return
    if _comparable_spec(family, old_spec) != _comparable_spec(family, new_spec):
        raise SpecVersionError(
            family, name, installed=old_version, incoming=new_version, decreased=False
        )


async def upsert_declarative_extension(
    conn: Any,
    *,
    workspace_id: str,
    family: str,
    name: str,
    spec: dict[str, Any],
    registry: PluginRegistry | None = None,
    managed_by: str | None = None,
) -> str:
    """Write one declarative extension, refusing a clash with a code plugin.

    Checked here rather than by a database constraint because the registry is not
    visible from one — and refused on the *write* so the author learns at install
    time, which is the only moment they can still rename it.

    The version check lives here for the same reason: this is the single
    write path every caller already goes through, so no future one can forget it.
    """
    if registry is not None:
        owner = _code_plugin_for(registry, family, name)
        if owner is not None:
            raise DeclarativeExtensionClash(family, name, owner)
    version = spec_version(spec)
    installed = (
        await conn.execute(
            text(
                "SELECT spec, version FROM declarative_extensions"
                " WHERE workspace_id = :ws AND family = :family AND name = :name"
            ),
            {"ws": workspace_id, "family": family, "name": name},
        )
    ).first()
    if installed is not None:
        old = installed.spec if isinstance(installed.spec, dict) else json.loads(installed.spec)
        check_version_bump(
            family=family,
            name=name,
            old_spec=old,
            old_version=int(installed.version),
            new_spec=spec,
            new_version=version,
        )
    extension_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO declarative_extensions"
            " (id, workspace_id, family, name, spec, version, managed_by)"
            " VALUES (:id, :ws, :family, :name, CAST(:spec AS jsonb), :version, :managed_by)"
            " ON CONFLICT (workspace_id, family, name) DO UPDATE"
            " SET spec = EXCLUDED.spec, version = EXCLUDED.version,"
            "     managed_by = EXCLUDED.managed_by, updated_at = now()"
            " RETURNING id"
        ),
        {
            "id": extension_id,
            "ws": workspace_id,
            "family": family,
            "name": name,
            "spec": json.dumps(spec),
            "version": version,
            "managed_by": managed_by,
        },
    )
    return extension_id


def _code_plugin_for(registry: PluginRegistry, family: str, name: str) -> str | None:
    """The plugin providing `name` in `family`, if the code tier already has it."""
    installed = (
        name in registry.knowledge_sources()
        if family == GROUP_KNOWLEDGE_SOURCES
        else name in registry.nodes()
        if family == GROUP_NODES
        else False
    )
    if installed:
        # `provider_plugin` rather than a guess from the module path: this name
        # goes into a message telling someone which plugin to uninstall.
        return registry.provider_plugin(family, name) or "an installed plugin"
    return None


# -- resolution (the single point) ---------------------------------------


async def resolve_knowledge_source(
    registry: PluginRegistry,
    *,
    workspace_id: str,
    kind: str,
    engine: AsyncEngine | None = None,
    block_private: bool = True,
) -> ResolvedSource:
    """The one lookup for a knowledge source, across both tiers.

    Registry first, then this workspace's declarative rows. `engine` is optional
    so a caller with no database (tests, ephemeral contexts) still resolves the
    code tier — the declarative half is simply absent there rather than an error.

    Returns the resolved version alongside the handle so the consumer can
    *record* what it ran against. A code implementation that declares no manifest
    is version 1: "undeclared" and "first version" are the same claim here.
    """
    code_source = registry.knowledge_sources().get(kind)
    if code_source is not None:
        manifest = extension_manifest_of(code_source)
        return ResolvedSource(code_source, manifest.version if manifest else 1)
    if engine is not None:
        spec = (await declarative_source_specs(engine, workspace_id)).get(kind)
        if spec is not None:
            return ResolvedSource(
                DeclarativeKnowledgeSource(spec, block_private=block_private), spec.version
            )
    raise KeyError(f"no knowledge source for kind {kind!r}")


async def resolve_node_manifests(
    registry: PluginRegistry,
    *,
    workspace_id: str,
    engine: AsyncEngine | None = None,
) -> dict[str, NodeManifest]:
    """The node catalog for one workspace, across both tiers.

    The node family's counterpart to `resolve_knowledge_source`, and shaped
    differently for a reason: a knowledge source is resolved one kind at a time
    at ingest, while nodes are resolved a *catalog* at a time — the palette, the
    validator and the engine's overlay each need the whole set, and asking
    per-type would be one query per step.

    Registry first, so **code wins a name clash** exactly as it does at
    every other resolution point: `setdefault` cannot overwrite an installed
    node, and the clash is separately surfaced by the write refusal and the boot
    warning rather than silently applied here.
    """
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    if engine is not None:
        for name, spec in (
            await declarative_node_specs(engine, workspace_id, skip_invalid=True)
        ).items():
            manifests.setdefault(name, spec.node_manifest())
    return manifests


# Workspaces whose parsed declarative node manifests a worker keeps.
MANIFEST_CACHE_SIZE = 1024


class PostgresDeclarativeNodeGate:
    """The engine's `DeclarativeNodeGate`, backed by `declarative_extensions`.

    Lives here rather than in `runstore.py` beside `PostgresPluginGate` because
    it is *this* module's other half: the same table, the same precedence rule,
    the same spec models — the only difference is which process is asking. It is
    the seam that lets the engine dispatch a declarative node without importing
    `tamtree_nodes` (rule 4), the same trick `ServerIngestor` plays for the
    declarative knowledge source.

    Note what it does **not** hold: an HTTP client. The client comes in per call
    from the step's own context, so the workspace egress policy that applies to
    the code-tier node in the next step applies here identically (BC-F).
    """

    def __init__(self, engine: AsyncEngine, *, registry: PluginRegistry) -> None:
        self._engine = engine
        self._registry = registry
        # workspace -> (stamp, manifests): see `node_manifests`.
        self._manifests: BoundedTTLCache[str, tuple[str, dict[str, dict[str, Any]]]] = (
            BoundedTTLCache(MANIFEST_CACHE_SIZE, clock=None)
        )

    async def node_manifests(self, workspace_id: str) -> dict[str, dict[str, Any]]:
        """This workspace's declarative node manifests, as JSON.

        Only the declarative half: the engine already has the registry, and
        sending it back would be one wire copy of data it is holding. Rows a code
        plugin shadows are omitted, so the overlay can never win a clash even if
        a future caller merged it the other way round.

        Every step asks, so the parsed manifests are kept per workspace under a
        stamp of the rows they came from (a hash of every name and spec,
        computed in the database). A step reads only the stamp and re-parses
        only when it changed, so a node installed or edited a moment ago is
        seen by the very next step, never a cached copy from before. The rows
        are read after the stamp, so they are at least as new as it: the worst
        a concurrent write can cause is one extra re-read."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            stamp = await conn.scalar(
                text(
                    "SELECT md5(string_agg(name || ':' || spec::text, ',' ORDER BY name))"
                    " FROM declarative_extensions WHERE workspace_id = :ws AND family = :family"
                ),
                {"ws": workspace_id, "family": GROUP_NODES},
            )
        if stamp is None:
            return {}  # no declarative nodes in this workspace
        cached = self._manifests.get(workspace_id)
        if cached is not None and cached[1][0] == stamp:
            manifests = cached[1][1]
        else:
            specs = await declarative_node_specs(self._engine, workspace_id, skip_invalid=True)
            manifests = {
                name: spec.node_manifest().model_dump(mode="json") for name, spec in specs.items()
            }
            self._manifests[workspace_id] = (0.0, (str(stamp), manifests))
        installed = self._registry.nodes()
        return {name: manifest for name, manifest in manifests.items() if name not in installed}

    async def run_node_operation(
        self,
        workspace_id: str,
        node_type: str,
        *,
        params: dict[str, Any],
        credential: dict[str, str] | None,
        items: list[dict[str, Any]],
        http: SafeHttpClient,
    ) -> list[dict[str, Any]]:
        """Run the node's operation and shape its records into output items.

        The spec is re-read here rather than carried from planning: a step may
        execute minutes after the plan was built, and the row it names is the one
        that should run. Re-reading also means the version discipline has
        exactly one meaning — what is stored is what executes.
        """
        from tamtree_nodes.declarative import execute_operation_for_items

        specs = await declarative_node_specs(self._engine, workspace_id)
        spec = specs.get(node_type)
        if spec is None:
            raise KeyError(f"no declarative node {node_type!r} in this workspace")
        records = [
            record
            async for record in execute_operation_for_items(
                spec.poll_or_action,
                items=items,
                params=params,
                credential=credential,
                http=http,
            )
        ]
        return [_record_to_item_json(record, spec) for record in records]

    async def run_trigger_poll(
        self,
        workspace_id: str,
        node_type: str,
        *,
        params: dict[str, Any],
        credential: dict[str, str] | None,
        watermark: str | None,
        http: SafeHttpClient,
    ) -> tuple[list[Any], str | None]:
        """Run one poll and report the records plus the advanced watermark.

        Returns raw records, not shaped items: everything downstream of here —
        the dedupe diff, the ingress filter, the fire-mode fan-out — is the
        polling trigger's existing machinery, and it works on the records the
        feed actually returned. Shaping is an *action* node's concern.

        The watermark comes back rather than being written here because it must
        advance only on a poll that succeeded *and* whose state write succeeded,
        and that transaction belongs to the caller. A raised exception therefore
        advances nothing, which is the promised failure semantics.
        """
        from tamtree_nodes.declarative import execute_operation

        specs = await declarative_node_specs(self._engine, workspace_id)
        spec = specs.get(node_type)
        if spec is None or spec.trigger is None:
            raise KeyError(f"no declarative trigger {node_type!r} in this workspace")
        trigger = spec.trigger
        records = [
            record
            async for record in execute_operation(
                _with_watermark(trigger, watermark),
                params=params,
                credential=credential,
                http=http,
            )
        ]
        return records, _next_watermark(trigger, records, watermark)


def _with_watermark(trigger: DeclarativeTriggerSpec, watermark: str | None) -> HttpOperationSpec:
    """The poll operation, with the high-watermark added as a query parameter.

    The value is escaped as a *literal* template (`{` → `{{`) before it goes into
    the spec copy, because query values are rendered like every other templated
    string and a vendor timestamp containing a brace would otherwise be read as a
    placeholder. Substitution, never concatenation — the same rule the whole
    declarative tier runs on, applied to a value the platform supplies rather
    than the author.
    """
    cursor = trigger.cursor
    if cursor.mode == "none" or not watermark or cursor.request_param is None:
        return trigger.operation
    literal = watermark.replace("{", "{{").replace("}", "}}")
    return trigger.operation.model_copy(
        update={"query": {**trigger.operation.query, cursor.request_param: literal}}
    )


def _next_watermark(
    trigger: DeclarativeTriggerSpec, records: list[Any], current: str | None
) -> str | None:
    """The highest `record_field` seen, never going backwards.

    Compared as strings: the field is a vendor value the platform does not get to
    interpret, and ISO-8601 timestamps and monotonic ids — the two shapes anyone
    uses for this — both order correctly that way. A feed whose field does not
    order lexically is one the code tier should be polling.
    """
    cursor = trigger.cursor
    if cursor.mode == "none" or cursor.record_field is None:
        return None
    seen = [
        str(record[cursor.record_field])
        for record in records
        if isinstance(record, dict) and record.get(cursor.record_field) is not None
    ]
    if not seen:
        return current
    highest = max(seen)
    return max(highest, current) if current else highest


def _record_to_item_json(record: Any, spec: DeclarativeNodeSpec) -> dict[str, Any]:
    """One fetched record as one output item's `json`.

    A record that is not an object still becomes an item — a CSV row read as
    text, a line of a `format: text` body — because it is data the flow asked
    for, and refusing it would make a working operation look broken. `scalar_key`
    names where it lands rather than leaving it to a convention nobody declared.
    """
    output = spec.output
    if not isinstance(record, dict):
        return {output.scalar_key: record}
    if not output.include_keys:
        return dict(record)
    return {key: record[key] for key in output.include_keys if key in record}


async def warn_on_shadowed_declarative_extensions(
    engine: AsyncEngine, registry: PluginRegistry, workspace_id: str
) -> list[str]:
    """Log every declarative row a code plugin now shadows, and return them.

    The write-time check cannot catch a plugin installed *after* the row, and
    silently changing which implementation a workspace gets is exactly the kind of
    surprise pinning exists to prevent. Warn rather than fail: refusing the boot
    would let one workspace's data stop the whole instance.
    """
    shadowed: list[str] = []
    for family in (GROUP_KNOWLEDGE_SOURCES, GROUP_NODES):
        for name in await declarative_extension_rows(engine, workspace_id, family):
            owner = _code_plugin_for(registry, family, name)
            if owner is not None:
                shadowed.append(name)
                logger.warning(
                    "declarative %s %r in workspace %s is shadowed by the code plugin %r, "
                    "which takes precedence. Rename the resource or uninstall the "
                    "plugin.",
                    family,
                    name,
                    workspace_id,
                    owner,
                )
    return shadowed
