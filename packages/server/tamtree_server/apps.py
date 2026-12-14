"""Apps — the deployable unit of the App Runtime (batch 6).

The Code node is a formula cell: a snippet inside a workflow, no version, no
deploy moment. An **App** is the other half of the pair — code that lives
outside any workflow, is published deliberately, and is pinned by App nodes as
`app@version#entrypoint`.

This module is the control-plane side of a publish: validate the manifest,
identify the bytes, reuse the Code node's package resolution, and insert an
immutable version row. It does **not** build anything. Pipeline B — a BuildKit
job in the cluster — turns a `pending` version into a `ready` one with an image
digest, and it is the only thing that writes those columns (the migration makes
that a GRANT, not an agreement).

**Three publish routes, one function.** `tamtree publish` from a laptop, a
git-sync webhook on push, and the customer's own CI running
`tamtree/publish-action` all land on `publish_version()`. That is deliberate
and load-bearing: an entitlement check, a manifest rule or an audit stamp added
here is added to all three at once, and a fourth route later is a caller, not a
code path.

**Republishing identical bytes is not a new version.** `content_hash` is the
SHA-256 of the tree, so an unchanged publish returns the version that already
exists instead of inserting a twin. This is what makes "merge to main = new App
version" safe to wire to every push: a CI run that changes nothing costs a
lookup rather than a build, and a workflow pinned to that version keeps meaning
what it meant.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

if TYPE_CHECKING:
    # `tamtree_nodes` is a plugin package (microkernel): importing it at
    # module load breaks the zero-plugin kernel-smoke boot. Same rule, same
    # lazy import, as `code_packages.py`.
    from tamtree_nodes.packages import PackageSpec

__all__ = [
    "LANGUAGES",
    "MAX_ENTRYPOINTS",
    "STATUS_BUILDING",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "STATUS_READY",
    "AppManifest",
    "PendingBuildLimitError",
    "PublishedVersion",
    "app_context_key",
    "build_context_archive",
    "content_hash",
    "parse_manifest",
    "publish_version",
]

#: Fixed at App creation and inherited by every version — see the migration.
LANGUAGES = ("python", "javascript")

#: One App, a handful of callable entrypoints. The cap is not a resource limit;
#: it is a design signal. An App exposing thirty functions is a library that
#: wants to be several Apps, and the App node's picker is unusable long before
#: the thirtieth.
MAX_ENTRYPOINTS = 20

STATUS_PENDING = "pending"
STATUS_BUILDING = "building"
STATUS_READY = "ready"
STATUS_FAILED = "failed"

#: Manifest keys we accept. Unknown keys are refused rather than ignored: a
#: typo'd `entrypoint:` that silently did nothing would surface as a confusing
#: publish, and a manifest is small enough that being told about the typo is
#: cheap. It also keeps the field set the thing we can extend compatibly later.
_MANIFEST_KEYS = frozenset(
    {"name", "language", "entrypoints", "packages", "cpu_millis", "memory_mb", "timeout_s"}
)

#: Resource hints. The runtime's own ceilings (`workspace_runtimes`) are
#: what actually bind; a manifest asking for more than the workspace allows is
#: clamped at dispatch, not refused at publish — a workspace's plan can change
#: after a version is published, and a published version must not become
#: unpublishable because of it.
_HINT_BOUNDS = {
    "cpu_millis": (100, 8000),
    "memory_mb": (128, 16384),
    "timeout_s": (1, 3600),
}


class AppManifest(NamedTuple):
    """A validated `tamtree.yaml`.

    `raw` is what the author actually wrote, kept so the stored manifest can be
    read back a year later without depending on this parser's current shape.
    """

    language: str
    entrypoints: list[str]
    packages: list[PackageSpec]
    hints: dict[str, int]
    raw: dict[str, Any]


class PendingBuildLimitError(Exception):
    """This workspace already has as many versions waiting for a build
    as it may. Raised only for a publish that would *add* one — republishing an
    unchanged tree still answers with the version it already has."""

    def __init__(self, limit: int) -> None:
        super().__init__(limit)
        self.limit = limit


class PublishedVersion(NamedTuple):
    id: str
    version: int
    #: False when identical bytes were already published — the caller reports
    #: "already published as v3" rather than pretending it built something.
    created: bool
    #: `code_package_sets` rows this publish moved to `resolving` and that
    #: nobody has been asked to resolve yet. Reported rather than resolved here
    #: because this function owns a transaction, not a Temporal client: the
    #: caller dispatches once the insert has committed.
    package_sets_resolving: tuple[str, ...] = ()


def content_hash(files: Mapping[str, bytes]) -> str:
    """SHA-256 over an App's tree: `path\\0len(bytes)\\0bytes` per file, sorted.

    The length is in the digest on purpose. Without it, `{"a": b"xy"}` and
    `{"a": b"x", "b": b"y"}` can be made to hash alike by choosing paths that
    make the concatenations agree — a collision an attacker controls both sides
    of. With it, every field is unambiguously delimited.

    Sorted by path so two publishes of the same tree agree regardless of how
    the files were enumerated; this value is half of Pipeline B's cache key and
    the whole of "have we seen these bytes before".
    """
    digest = hashlib.sha256()
    for path in sorted(files):
        payload = files[path]
        digest.update(path.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(len(payload)).encode("ascii"))
        digest.update(b"\0")
        digest.update(payload)
    return digest.hexdigest()


def _entrypoints(value: Any) -> list[str]:
    if value in (None, ""):
        raise ValueError("manifest must declare at least one entrypoint")
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise ValueError("`entrypoints` must be a list of function names")
    if not value:
        # An empty list is not the same mistake as a missing key, but it is the
        # same outcome, and it has to be caught here: left alone it reaches the
        # `cardinality(entrypoints) > 0` CHECK and the publisher is told about
        # their manifest in Postgres's words rather than ours.
        raise ValueError("manifest must declare at least one entrypoint")
    if len(value) > MAX_ENTRYPOINTS:
        raise ValueError(
            f"an app can expose at most {MAX_ENTRYPOINTS} entrypoints "
            f"(this manifest lists {len(value)})"
        )

    names: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not entry:
            raise ValueError("every entrypoint must be a non-empty function name")
        # `app@2#handler` is the reference syntax, so an entrypoint containing
        # `#` or `@` would produce a reference nothing can parse back. Refusing
        # here beats discovering it on a canvas.
        if not entry.isidentifier():
            raise ValueError(
                f"entrypoint {entry!r} is not a valid function name — "
                "letters, digits and underscores only"
            )
        if entry in names:
            raise ValueError(f"entrypoint {entry!r} is declared twice")
        names.append(entry)
    return names


def _hints(manifest: Mapping[str, Any]) -> dict[str, int]:
    hints: dict[str, int] = {}
    for key, (low, high) in _HINT_BOUNDS.items():
        if key not in manifest or manifest[key] is None:
            continue
        value = manifest[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"`{key}` must be a whole number")
        if not low <= value <= high:
            raise ValueError(f"`{key}` must be between {low} and {high} (got {value})")
        hints[key] = value
    return hints


def parse_manifest(raw: Any, *, language: str) -> AppManifest:
    """Validate a `tamtree.yaml` mapping against the App it is being published to.

    Raises `ValueError` with a plain-language message the publish API turns into
    a 422 — the same contract `build_packages` follows, because the person
    reading it is a developer at a terminal, not an operator.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("manifest must be a mapping (a `tamtree.yaml` object)")

    unknown = sorted(set(raw) - _MANIFEST_KEYS)
    if unknown:
        raise ValueError(
            f"manifest has unknown key(s): {', '.join(unknown)}. "
            f"Known keys: {', '.join(sorted(_MANIFEST_KEYS))}"
        )

    declared = raw.get("language")
    if declared is not None and declared != language:
        # The App's language is fixed at creation and everything downstream —
        # the resolved package set, the built image — is derived from it. A
        # manifest disagreeing is a mistake worth naming, not a value to prefer.
        raise ValueError(
            f"manifest declares language {declared!r} but the app is {language!r}; "
            "an app's language is fixed at creation"
        )

    from tamtree_nodes.packages import build_packages

    return AppManifest(
        language=language,
        entrypoints=_entrypoints(raw.get("entrypoints")),
        packages=build_packages(raw.get("packages"), language=language),
        hints=_hints(raw),
        raw=dict(raw),
    )


async def _package_set_id(
    conn: AsyncConnection, workspace_id: str, manifest: AppManifest
) -> tuple[str | None, tuple[str, ...]]:
    """Ensure the App's dependencies are resolving, and return the set's id.

    Reuses `code_package_sets` rather than resolving separately: an App and a
    Code node declaring the same dependencies share one row and one resolution,
    which is what the plan means by "reuses the hash pipeline". Resolution
    happens at publish time, for the same reason it happens at flow-save time —
    a registry fetch inside the sandbox at run time is the implicit network
    grant the package rules exist to refuse.

    The second half of the pair is the sets this call newly moved to
    `resolving`. Inserting a row and asking for it to be resolved are two
    events, and for a long time this path did only the first: an App declaring
    any package sat `pending` forever behind "waiting for this App's packages
    to finish resolving", because the only thing that ever fired
    `CodePackageResolveWorkflow` was saving a flow. It went unseen because every
    App published until now had no dependencies — which is most of the reason
    to publish an App rather than write a Code node.
    """
    if not manifest.packages:
        return None, ()

    from tamtree_nodes.packages import set_hash

    from tamtree_server.code_packages import PackageSetRef, ensure_package_sets

    ref = PackageSetRef(
        node_id="app",
        language=manifest.language,
        hash=set_hash(manifest.packages, language=manifest.language),
        specs=manifest.packages,
    )
    created = await ensure_package_sets(conn, workspace_id, [ref])
    row = (
        await conn.execute(
            text(
                "SELECT id FROM code_package_sets"
                " WHERE workspace_id = :ws AND language = :language AND set_hash = :hash"
            ),
            {"ws": workspace_id, "language": ref.language, "hash": ref.hash},
        )
    ).first()
    return (None if row is None else str(row.id)), tuple(created)


def app_context_key(workspace_id: str, app_id: str, content_hash: str) -> str:
    """Where this tree's bytes live — `ws/{workspace}/…`, the prefix every
    workspace-bound object in this product already uses, so a build context is
    fenced by the same rule as a run's output rather than by a new one.

    Keyed by `content_hash` rather than by version: identical trees are the same
    object, which is what makes a republish of unchanged bytes free at the
    storage layer too, and what lets Pipeline B's cache key `(workspace_id,
    content_hash)` name a real object.
    """
    return f"ws/{workspace_id}/apps/{app_id}/{content_hash}.tar.gz"


def build_context_archive(files: Mapping[str, bytes]) -> bytes:
    """The App's tree as a **deterministic** gzipped tar.

    Deterministic on purpose, and it is not a nicety: the same tree must produce
    the same object, because the key is the content hash and a second publish of
    unchanged bytes overwrites the first. If the archive carried a timestamp or
    a uid, two identical trees would produce two different objects at one key,
    and the question "are these the bytes v3 was built from" would stop having
    an answer. So: paths sorted, mtime 0, uid/gid 0, no user or group names, a
    fixed mode, and gzip's own header timestamp zeroed — which is the field
    `tarfile`'s convenience wrapper would otherwise fill in for us.
    """
    raw = io.BytesIO()
    # `mtime=0` is the whole reason for the explicit GzipFile: `tarfile.open`
    # with mode "w:gz" stamps the current time into the gzip header.
    with (
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for path in sorted(files):
            payload = files[path]
            info = tarfile.TarInfo(name=path)
            info.size = len(payload)
            info.mtime = 0
            info.mode = 0o644
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(payload))
    return raw.getvalue()


async def publish_version(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    app_id: str,
    manifest: AppManifest,
    files_hash: str,
    published_by: str | None = None,
    label: str | None = None,
    source_ref: str | None = None,
    context_uri: str | None = None,
    max_pending: int | None = None,
) -> PublishedVersion:
    """Insert the next immutable version of an App, or return the one that
    already carries these bytes.

    `max_pending` bounds how many of this workspace's versions may be
    waiting for a build at once. Each one is a BuildKit build of up to
    `app_build_timeout_s`, so without it one tenant's publish loop is everyone's
    build queue. Checked after the identical-bytes lookup, so a CI republish of
    an unchanged tree is never refused.

    The version number is allocated as `max(version) + 1` **inside the caller's
    transaction, against a row-locked App**. Two publishes racing — a webhook
    and a CLI, which is an ordinary Tuesday once git-sync exists — would
    otherwise both read the same max and both try to insert it; one would lose
    on the unique index and the developer would see a constraint error for
    something that is not their fault. Locking the App row serialises them into
    v4 and v5.
    """
    locked = (
        await conn.execute(
            text("SELECT id FROM apps WHERE id = :id AND workspace_id = :ws FOR UPDATE"),
            {"id": app_id, "ws": workspace_id},
        )
    ).first()
    if locked is None:
        raise LookupError(app_id)

    # Identical bytes are the same version. Checked after the lock so a racing
    # publish of the same tree resolves to one version rather than two.
    existing = (
        await conn.execute(
            text(
                "SELECT id, version FROM app_versions"
                " WHERE app_id = :app AND content_hash = :hash"
                " ORDER BY version DESC LIMIT 1"
            ),
            {"app": app_id, "hash": files_hash},
        )
    ).first()
    if existing is not None:
        return PublishedVersion(id=str(existing.id), version=int(existing.version), created=False)

    if max_pending is not None:
        # The cap is per workspace, but the lock above is per app: without
        # this, two publishes of different apps both count the same queue and
        # both pass. Held to the end of the transaction, past the INSERT.
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('app-build-cap:' || :ws, 0))"),
            {"ws": workspace_id},
        )
        waiting = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM app_versions"
                    " WHERE workspace_id = :ws AND status IN (:pending, :building)"
                ),
                {"ws": workspace_id, "pending": STATUS_PENDING, "building": STATUS_BUILDING},
            )
        ).scalar_one()
        if int(waiting) >= max_pending:
            raise PendingBuildLimitError(max_pending)

    package_set_id, resolving = await _package_set_id(conn, workspace_id, manifest)

    row = (
        await conn.execute(
            text(
                "INSERT INTO app_versions"
                " (app_id, workspace_id, version, label, content_hash, manifest,"
                "  entrypoints, package_set_id, source_ref, context_uri, status, published_by)"
                " SELECT :app, :ws,"
                "        COALESCE(MAX(version), 0) + 1,"
                "        :label, :hash, CAST(:manifest AS jsonb),"
                "        CAST(:entrypoints AS text[]), CAST(:package_set AS uuid), :source_ref,"
                "        :context_uri,"
                "       :status, CAST(:published_by AS uuid)"
                "   FROM app_versions WHERE app_id = :app"
                " RETURNING id, version"
            ),
            {
                "app": app_id,
                "ws": workspace_id,
                "label": label,
                "hash": files_hash,
                "manifest": json.dumps(manifest.raw, sort_keys=True),
                "entrypoints": manifest.entrypoints,
                "package_set": package_set_id,
                "source_ref": source_ref,
                "context_uri": context_uri,
                "status": STATUS_PENDING,
                "published_by": published_by,
            },
        )
    ).first()
    assert row is not None
    return PublishedVersion(
        id=str(row.id),
        version=int(row.version),
        created=True,
        package_sets_resolving=resolving,
    )
