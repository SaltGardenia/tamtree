"""Apps surface — `/api/apps` (batch 6).

The control plane for the deployable unit: create an App, publish a version,
list what a workflow may pin. Three publish routes — `tamtree publish`, a
git-sync webhook, and `tamtree/publish-action` in the customer's own CI — all
arrive here, at one `POST /api/apps/{app_id}/versions`, so an entitlement rule
or an audit stamp is written once.

**Publishing is an editor act; creating an App is an admin one.** A version is
a change to code the workspace already decided to run, and the person iterating
on it is the developer — gating that at admin would push every publish through
someone who is not reading the diff. Creating an App is the decision to run a
new deployable unit at all, which is the governance moment, and it is where the
git binding (a repository this workspace will execute from) is set.

**An App is only useful on an entitled workspace, and the surface says so
rather than failing later.** Creating one is refused with 402 when the plan
does not include the App Runtime — the same distinction the runtime surface
draws: the feature exists and is being withheld, which is not a permission
error. Reading is never gated that way; a workspace whose plan lapsed can still
see what it has.

**Nothing here builds anything.** A published version lands `pending`, and
Pipeline B — a BuildKit job in the cluster — is what makes it `ready`. So the
`201` from a publish means "recorded and queued", never "running", and the
response says which state it is in rather than implying the other.
"""

from __future__ import annotations

import base64
import binascii
import logging
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.apps.core import (
    LANGUAGES,
    AppManifest,
    PendingBuildLimitError,
    app_context_key,
    build_context_archive,
    content_hash,
    parse_manifest,
    publish_version,
)
from tamtree_server.apps.git_sync import GitSyncError, fetch_app_source
from tamtree_server.apps.runtime import APP_RUNTIME_FEATURE
from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.code.packages import dispatch_resolution
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1AuthDep, V1Deps, _audit_ctx, scope

logger = logging.getLogger(__name__)

__all__ = ["apps_router", "apps_v1_router"]

apps_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

#: The same surface for a principal that is not a browser. `tamtree app
#: publish` carries a `ttk_…` key and `tamtree/publish-action` runs in CI, so
#: neither can hold the session cookie `/api` authenticates with — the routes
#: below exist because two of the three publishers this module was written for
#: could not reach it. They add no logic: each one resolves the key context and
#: calls the very function the `/api` route calls, so the entitlement rule, the
#: audit stamp and the upload limits stay written once. What differs is only who
#: is allowed to ask, and that is declared as a scope rather than the
#: session authz matrix.
apps_v1_router = APIRouter(prefix="/v1", tags=["apps"])

#: The publish payload's ceiling. An App is source, not assets: a tree this
#: large is a build context that wants a git binding rather than a POST body,
#: and accepting it here would mean holding it in the API process's memory to
#: hash it. The git-sync route has no such limit because it never passes
#: through here.
MAX_UPLOAD_BYTES = 10 * 1024 * 1024

#: Per file, so one pathological blob cannot consume the whole budget while
#: looking like a reasonable tree.
MAX_FILE_BYTES = 2 * 1024 * 1024

MAX_FILES = 200


def _principal_user_id(principal: str) -> str | None:
    """The acting user's id when the principal is a user, else None — the same
    helper the other surfaces carry, for the same nullable column."""
    return principal[len("user:") :] if principal.startswith("user:") else None


class AppIn(BaseModel):
    slug: str = Field(min_length=2, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    language: str = "python"
    source_kind: str = "editor"
    git_repo_url: str | None = None
    git_ref: str | None = None
    git_path: str | None = None


class AppOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str | None = None
    language: str
    source_kind: str
    git_repo_url: str | None = None
    git_ref: str | None = None
    git_path: str | None = None
    #: `max(version)`, computed rather than stored. There is deliberately no
    #: `current_version` column: a floating pointer would be dispatched against,
    #: and then a merge to main would change a running workflow. This is for a
    #: person reading a list, not for the engine.
    latest_version: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class VersionOut(BaseModel):
    id: str
    version: int
    label: str | None = None
    content_hash: str
    entrypoints: list[str]
    status: str
    status_reason: str | None = None
    image_digest: str | None = None
    #: Where these bytes came from — the commit for a git-synced version, an
    #: upload id or None otherwise. Returned because "which commit is v3" is the
    #: first question anyone asks of a git-bound App, and the answer is already
    #: on the row.
    source_ref: str | None = None
    #: True when this publish inserted a version; False when identical bytes
    #: were already published and this is the version that already carried them.
    created: bool = True
    created_at: datetime | None = None
    built_at: datetime | None = None


class PublishIn(BaseModel):
    """One tree, one manifest.

    `files` maps a repo-relative path to **base64** content. Base64 rather than
    text because an App may legitimately contain a binary fixture, and a JSON
    string cannot carry arbitrary bytes — encoding at the edge beats discovering
    at build time that a file was mangled in transit.
    """

    manifest: dict[str, Any]
    files: dict[str, str]
    label: str | None = None
    source_ref: str | None = None


async def _require_entitlement(deps: V1Deps, workspace_id: str) -> None:
    gate = deps.registry.entitlement_gate()
    if not await gate.check(workspace_id, APP_RUNTIME_FEATURE):
        # 402, not 403: the plan withholds it, the caller's role does not.
        raise ApiError(
            402, "entitlement_denied", "this workspace's plan does not include the App Runtime"
        )


def _decode(files: dict[str, str]) -> dict[str, bytes]:
    """Base64 in, bytes out, with every limit checked before anything is kept.

    Paths are validated here rather than at build time because a build context
    is written to a filesystem: `../` in a path is a directory traversal against
    the builder, and an absolute path is the same bug spelled differently. Both
    are refused at the edge, where the caller can still be told which file.
    """
    if not files:
        raise ApiError(422, "invalid_files", "a version must contain at least one file")
    if len(files) > MAX_FILES:
        raise ApiError(422, "invalid_files", f"an app can contain at most {MAX_FILES} files")

    decoded: dict[str, bytes] = {}
    total = 0
    for path, encoded in files.items():
        if not path or path.startswith("/") or ".." in path.split("/") or "\\" in path:
            raise ApiError(
                422,
                "invalid_files",
                f"{path!r} is not a valid relative path inside the app",
            )
        try:
            payload = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ApiError(422, "invalid_files", f"{path}: content is not valid base64") from error
        if len(payload) > MAX_FILE_BYTES:
            raise ApiError(
                422, "invalid_files", f"{path}: file is larger than {MAX_FILE_BYTES} bytes"
            )
        total += len(payload)
        if total > MAX_UPLOAD_BYTES:
            raise ApiError(
                422,
                "invalid_files",
                f"the app is larger than {MAX_UPLOAD_BYTES} bytes — "
                "publish it from a git binding instead",
            )
        decoded[path] = payload
    return decoded


def _manifest_or_422(raw: Any, *, language: str) -> AppManifest:
    try:
        return parse_manifest(raw, language=language)
    except ValueError as error:
        # `parse_manifest` and `build_packages` both raise plain-language
        # messages aimed at a developer at a terminal. Passing one through beats
        # replacing it with a generic "invalid manifest".
        raise ApiError(422, "invalid_manifest", str(error)) from error


@apps_router.get("/apps")
async def list_apps(ctx: WorkspaceDep, deps: DepsDep) -> list[AppOut]:
    """Every App in this workspace, newest first, with its latest version.

    Not entitlement-gated: a workspace whose plan lapsed can still see what it
    has. Hiding a customer's own inventory because of a billing state is how
    data appears to have been deleted.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT a.*, ("
                    "  SELECT MAX(version) FROM app_versions v WHERE v.app_id = a.id"
                    ") AS latest_version"
                    " FROM apps a WHERE a.workspace_id = :ws"
                    " ORDER BY a.created_at DESC"
                ),
                {"ws": ctx.workspace_id},
            )
        ).mappings()
        return [AppOut(**{**row, "id": str(row["id"])}) for row in rows]


@apps_router.post("/apps", status_code=201)
async def create_app(body: AppIn, ctx: WorkspaceDep, deps: DepsDep) -> AppOut:
    """Register a deployable unit.

    The language is fixed here and never changes: every published version, its
    resolved package set and its built image are derived from it, and none of
    them can be reinterpreted. An App that needs the other language is a
    different App.
    """
    await _require_entitlement(deps, ctx.workspace_id)

    if body.language not in LANGUAGES:
        raise ApiError(422, "invalid_language", f"language must be one of {', '.join(LANGUAGES)}")
    if body.source_kind == "git" and not (body.git_repo_url and body.git_ref):
        raise ApiError(
            422, "invalid_source", "a git-sourced app needs both git_repo_url and git_ref"
        )
    if body.source_kind != "git" and body.git_repo_url:
        raise ApiError(
            422, "invalid_source", "git_repo_url is only meaningful when source_kind is 'git'"
        )

    async with _tx(deps, ctx.workspace_id) as conn:
        clash = (
            await conn.execute(
                text("SELECT 1 FROM apps WHERE workspace_id = :ws AND slug = :slug"),
                {"ws": ctx.workspace_id, "slug": body.slug},
            )
        ).first()
        if clash is not None:
            raise ApiError(409, "conflict", f"an app named {body.slug!r} already exists")

        row = (
            (
                await conn.execute(
                    text(
                        "INSERT INTO apps"
                        " (workspace_id, slug, name, description, language, source_kind,"
                        "  git_repo_url, git_ref, git_path, created_by)"
                        " VALUES (:ws, :slug, :name, :description, :language, :source_kind,"
                        "         :repo, :ref, :path, CAST(:by AS uuid))"
                        " RETURNING *"
                    ),
                    {
                        "ws": ctx.workspace_id,
                        "slug": body.slug,
                        "name": body.name,
                        "description": body.description,
                        "language": body.language,
                        "source_kind": body.source_kind,
                        "repo": body.git_repo_url,
                        "ref": body.git_ref,
                        "path": body.git_path,
                        "by": _principal_user_id(ctx.principal),
                    },
                )
            )
            .mappings()
            .first()
        )
        assert row is not None
        await record_audit(
            conn,
            ctx,
            action="app.created",
            target_type="app",
            target_id=str(row["id"]),
            metadata={"slug": body.slug, "language": body.language, "source": body.source_kind},
        )
        return AppOut(**{**row, "id": str(row["id"]), "latest_version": None})


@apps_router.get("/apps/{app_id}/versions")
async def list_versions(app_id: str, ctx: WorkspaceDep, deps: DepsDep) -> list[VersionOut]:
    """This App's published versions, newest first — what an App node may pin."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT * FROM app_versions WHERE app_id = CAST(:app AS uuid)"
                    " AND workspace_id = :ws ORDER BY version DESC"
                ),
                {"app": app_id, "ws": ctx.workspace_id},
            )
        ).mappings()
        return [
            VersionOut(**{**row, "id": str(row["id"]), "entrypoints": list(row["entrypoints"])})
            for row in rows
        ]


async def _store_context(
    deps: V1Deps,
    workspace_id: str,
    app_id: str,
    files: dict[str, bytes],
    digest: str,
) -> str | None:
    """Put this tree in the object store, and answer where.

    **Before the insert, deliberately.** A version row that names bytes which
    are not there yet is a build that fails for a reason nobody can see; the
    reverse — an object with no row, because the transaction below rolled back —
    is an orphan keyed by content hash that the next attempt at the same tree
    simply reuses. One of those two failure modes is free and this is the order
    that picks it.

    `None` where the instance has no object store: a dev box publishing to a
    database and nothing else is a real configuration, and refusing every
    publish there would be a strange way to enforce a rule about builds. The
    refusal lives with Pipeline B, which is the thing that actually needs the
    bytes.
    """
    if deps.object_store is None:
        return None
    key = app_context_key(workspace_id, app_id, digest)
    await deps.object_store.put_bytes(key, build_context_archive(files))
    return key


@apps_router.post("/apps/{app_id}/versions", status_code=201)
async def publish(app_id: str, body: PublishIn, ctx: WorkspaceDep, deps: DepsDep) -> VersionOut:
    """Publish an immutable version. The one door all three publish routes use.

    Republishing an unchanged tree returns the version that already carries
    those bytes, with `created=false` and a `200`-shaped body under the `201` —
    which is what makes "merge to main = new App version" safe to wire to every
    push. A CI run that changed nothing costs a lookup, not a build, and the
    workflows pinned to that version keep meaning what they meant.
    """
    await _require_entitlement(deps, ctx.workspace_id)

    async with _tx(deps, ctx.workspace_id) as conn:
        app = (
            await conn.execute(
                text(
                    "SELECT id, slug, language FROM apps"
                    " WHERE id = CAST(:app AS uuid) AND workspace_id = :ws"
                ),
                {"app": app_id, "ws": ctx.workspace_id},
            )
        ).first()
    if app is None:
        raise ApiError(404, "not_found", "no such app")

    return await _publish_tree(
        deps,
        ctx,
        app_id=str(app.id),
        slug=str(app.slug),
        language=str(app.language),
        raw_manifest=body.manifest,
        files=_decode(body.files),
        label=body.label,
        source_ref=body.source_ref,
    )


async def _publish_tree(
    deps: V1Deps,
    ctx: WorkspaceContext,
    *,
    app_id: str,
    slug: str,
    language: str,
    raw_manifest: dict[str, Any],
    files: dict[str, bytes],
    label: str | None,
    source_ref: str | None,
) -> VersionOut:
    """The one door, once — validate, store the bytes, insert, audit, answer.

    Both publish routes end here on purpose: an entitlement rule, an audit stamp
    or a storage change written here is written for the upload path, the git
    binding, and whatever fourth route arrives later, which is the argument the
    module header makes for `publish_version` and applies just as well one layer
    up.
    """
    digest = content_hash(files)
    context_uri = await _store_context(deps, ctx.workspace_id, app_id, files, digest)

    async with _tx(deps, ctx.workspace_id) as conn:
        manifest = _manifest_or_422(raw_manifest, language=language)
        try:
            published = await publish_version(
                conn,
                workspace_id=ctx.workspace_id,
                app_id=app_id,
                manifest=manifest,
                files_hash=digest,
                published_by=_principal_user_id(ctx.principal),
                label=label,
                source_ref=source_ref,
                context_uri=context_uri,
                max_pending=Settings().app_build_max_pending,
            )
        except PendingBuildLimitError as error:
            raise ApiError(
                429,
                "rate_limited",
                f"this workspace already has {error.limit} App versions waiting to be "
                "built — publish again once some of them have finished",
            ) from error

        if published.created:
            # Only a real publish is audited. Auditing a no-op republish would
            # fill the log with a webhook's heartbeat and bury the events that
            # changed something.
            await record_audit(
                conn,
                ctx,
                action="app.version_published",
                target_type="app",
                target_id=app_id,
                metadata={
                    "slug": slug,
                    "version": published.version,
                    "content_hash": digest,
                    "entrypoints": manifest.entrypoints,
                    "source_ref": source_ref,
                },
            )

        row = (
            (
                await conn.execute(
                    text("SELECT * FROM app_versions WHERE id = :id"),
                    {"id": published.id},
                )
            )
            .mappings()
            .first()
        )
        assert row is not None
        out = VersionOut(
            **{
                **row,
                "id": str(row["id"]),
                "entrypoints": list(row["entrypoints"]),
                "created": published.created,
            }
        )

    # After the commit, not inside it. A publish that declares packages leaves
    # their set `resolving`, and something has to ask for it to be resolved —
    # for a long time nothing did on this path, so an App with a dependency sat
    # `pending` behind "waiting for this App's packages to finish resolving"
    # until it was republished as part of a flow. Best-effort by the same rule
    # as the flow-save path: a deployment with no system client leaves the set
    # queued rather than failing a publish over it.
    await dispatch_resolution(deps, ctx.workspace_id, list(published.package_sets_resolving))
    if published.created:
        await _kick_build_sweep(deps, published.id)
    return out


async def _kick_build_sweep(deps: V1Deps, version_id: str) -> None:
    """Start a build sweep now rather than at the next tick.

    The schedule is a backstop since this landed (`TAMTREE_APP_BUILD_INTERVAL_S`,
    120 s): a publish is what makes a version buildable, so it starts the sweep,
    and a developer's `tamtree publish` builds at once instead of up to a tick
    later. One sweep per version, by id, rather than "start unless running": a
    sweep already past its scan would not see this version, and two sweeps are
    safe because a build is claimed by a conditional UPDATE. Only where a
    builder is configured; best-effort, since the backstop catches a
    publish whose kick did not land.
    """
    if deps.temporal_system is None or not Settings().app_builder_configured():
        return
    from tamtree_engine import TQ_DEFAULT, AppBuildSweepInput
    from tamtree_engine.workflows.sweeps import AppBuildSweepWorkflow
    from temporalio.exceptions import WorkflowAlreadyStartedError

    try:
        await deps.temporal_system.start_workflow(
            AppBuildSweepWorkflow.run,
            AppBuildSweepInput(),
            id=f"app-build-sweep-publish-{version_id}",
            task_queue=TQ_DEFAULT,
        )
    except WorkflowAlreadyStartedError:
        pass
    except Exception as exc:
        logger.warning("app build sweep kick after publish failed: %s", exc)


class SyncIn(BaseModel):
    """What a sync may override, and nothing more.

    The repository, the ref and the path come off the App's own row — they are
    the binding, and a request that could point a publish at a different
    repository would make the binding a suggestion. `credential_id` is here
    rather than on the row because this route is *pull*-triggered: a person or a
    CI job with a workspace credential is asking, and they can name the stored
    credential to clone with. A push-triggered webhook has no such caller, which
    is why it will need the binding column this deliberately does not add.
    """

    credential_id: str | None = None
    label: str | None = None


@apps_router.post("/apps/{app_id}/sync", status_code=201)
async def sync(app_id: str, body: SyncIn, ctx: WorkspaceDep, deps: DepsDep) -> VersionOut:
    """Publish the App's bound repository, at its ref, as a version.

    The third publish route, and the only one whose bytes Tamtree fetches rather
    than receives. It lands on the same `publish_version()` as the other two, so
    an unchanged tree is the version that already carries it (`created=false`) —
    which is what makes this safe to call on a schedule or after every merge.
    """
    await _require_entitlement(deps, ctx.workspace_id)

    async with _tx(deps, ctx.workspace_id) as conn:
        app = (
            await conn.execute(
                text(
                    "SELECT id, slug, language, source_kind, git_repo_url, git_ref, git_path"
                    " FROM apps WHERE id = CAST(:app AS uuid) AND workspace_id = :ws"
                ),
                {"app": app_id, "ws": ctx.workspace_id},
            )
        ).first()
    if app is None:
        raise ApiError(404, "not_found", "no such app")
    if app.source_kind != "git" or not app.git_repo_url or not app.git_ref:
        raise ApiError(
            422,
            "invalid_source",
            "this App has no git binding — publish it with `tamtree publish`, or bind it "
            "to a repository first",
        )

    credential = await _resolve_git_credential(
        deps, ctx.workspace_id, body.credential_id, repo_url=str(app.git_repo_url)
    )
    try:
        source = await fetch_app_source(
            repo_url=str(app.git_repo_url),
            ref=str(app.git_ref),
            path=str(app.git_path) if app.git_path else None,
            credential=credential,
        )
    except GitSyncError as error:
        # 422: the binding or the repository is wrong, and the person who bound
        # it is the one who can fix it. Never 500 — this is not our outage.
        raise ApiError(422, "sync_failed", str(error)) from error

    return await _publish_tree(
        deps,
        ctx,
        app_id=str(app.id),
        slug=str(app.slug),
        language=str(app.language),
        raw_manifest=source.manifest,
        files=source.files,
        label=body.label,
        source_ref=source.commit,
    )


async def _resolve_git_credential(
    deps: V1Deps, workspace_id: str, credential_id: str | None, *, repo_url: str
) -> dict[str, str] | None:
    """The stored secret behind a private repository, or None for a public one.

    Workspace-scoped by construction — `host.credential` will not return another
    workspace's row — so a cross-workspace id lands on the same 422 as an unknown
    one, and a private repository is not a way to probe which credentials another
    tenant holds. The host allowlist is checked in `apps_git`, next to the clone
    that would otherwise hand the secret over.
    """
    if not credential_id:
        return None
    host = deps.registry.host
    if host is None:
        raise ApiError(500, "internal", "this instance cannot resolve credentials")
    try:
        # Shape-checked here rather than left to the provider, for the reason
        # `skills_api` gives: the envelope provider's `WHERE id = :id` is a uuid
        # comparison, so a malformed id arrives as a driver-level DataError — a
        # 500 about SQL for what is someone typing the wrong thing.
        uuid.UUID(credential_id)
    except ValueError as error:
        raise ApiError(
            422, "validation_error", f"credential {credential_id!r} is not a credential id"
        ) from error
    try:
        secret = await host.credential(workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(
            422, "validation_error", f"credential {credential_id!r} not found"
        ) from error
    _ = repo_url  # the allowlist gate lives with the clone, not with the lookup
    return dict(secret)


# -- `/v1` (key auth) ---------------------------------------------------
#
# Each route delegates to the `/api` handler above rather than repeating its
# body. The handlers take a `WorkspaceContext` and a `V1Deps`; on the `/api`
# side FastAPI resolves those from the session gate, and here they come from the
# key context — so "one door" (this module's founding argument) stays literally
# true instead of becoming two doors that agree today.


@apps_v1_router.get("/apps", dependencies=[scope("read:apps")])
async def list_apps_v1(deps: DepsDep, context: V1AuthDep) -> list[AppOut]:
    """Every App in this workspace, newest first. See `list_apps`."""
    return await list_apps(_audit_ctx(deps, context), deps)


@apps_v1_router.post("/apps", status_code=201, dependencies=[scope("admin")])
async def create_app_v1(body: AppIn, deps: DepsDep, context: V1AuthDep) -> AppOut:
    """Register a deployable unit. See `create_app`.

    `admin`, not `publish:app`: a key that may publish into an App it was issued
    for should not be able to create a second one, because the workspace's
    decision to run a new deployable unit is exactly what the App record is.
    """
    return await create_app(body, _audit_ctx(deps, context), deps)


@apps_v1_router.get("/apps/{app_id}/versions", dependencies=[scope("read:apps")])
async def list_versions_v1(app_id: str, deps: DepsDep, context: V1AuthDep) -> list[VersionOut]:
    """This App's published versions, newest first. See `list_versions`."""
    return await list_versions(app_id, _audit_ctx(deps, context), deps)


@apps_v1_router.post(
    "/apps/{app_id}/versions", status_code=201, dependencies=[scope("publish:app")]
)
async def publish_v1(app_id: str, body: PublishIn, deps: DepsDep, context: V1AuthDep) -> VersionOut:
    """Publish an immutable version. See `publish`.

    This is the route `tamtree app publish` and `tamtree/publish-action` call,
    and the reason republishing an unchanged tree answers `created=false`
    instead of rebuilding: wiring this to every push has to be cheap.
    """
    return await publish(app_id, body, _audit_ctx(deps, context), deps)
