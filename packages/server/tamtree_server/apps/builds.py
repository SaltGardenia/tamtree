"""Pipeline B's control plane (batch 6) — published App versions become
images.

`apps.py` inserts a version and returns; this is what makes that insert a
promise. Every tick claims the versions still waiting for an image, fetches the
tree the publish route stored, hands it to the runtime repository's builder, and
writes down what came back through the **column-scoped** grant the engine role
holds: `status`, `status_reason`, `image_digest`, `sbom_uri`, `scan_status`,
`built_at`. The manifest, the content hash and the entrypoints are not in that
grant and are not this module's business — the answer to "that published version
is wrong" is always a new version.

**Two kinds of failure, and they are not written the same way.**

* A *tenant* fault — packages that will not install, a tree that will not build,
  an image the scanner refuses — moves the version to `failed` with a sentence
  the publisher can act on. It is terminal, because trying it again produces the
  same message and an alert nobody reads.
* An *operations* fault — no object store on this worker, no base image
  configured, a BuildKit that is down — leaves the version exactly where it is.
  A publisher must not have to republish because our cluster was having a bad
  afternoon, and `pending` is not a broken state: nothing dispatches to a
  version that is not `ready`, so waiting is the safe direction.

**What is refused rather than guessed at.** A version whose `context_uri` is
null names bytes nobody stored. Substituting an empty tree would produce an
image that builds, pushes, scans clean and executes nothing, so the builder is
never asked: the version fails with the reason. That refusal is the reason the
column is nullable at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.models import AppBuildResult, AppBuildTarget
from tamtree_engine.stores import ObjectStore

from tamtree_server.apps.core import (
    STATUS_BUILDING,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_READY,
)
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.settings import Settings

__all__ = [
    "APP_NODE_TYPE",
    "KEEP_VERSIONS_PER_APP",
    "AppBuildOutcome",
    "AppBuildPlan",
    "AppImageBuilder",
    "ImageReaper",
    "PgAppBuildReconciler",
    "SubprocessAppImageBuilder",
    "SubprocessImageReaper",
    "build_app_build_reconciler",
    "image_repository",
    "in_scope",
    "pinned_app_versions",
    "pinned_app_versions_by_source",
    "sbom_key",
]

logger = logging.getLogger(__name__)

#: How long a `building` row may sit untouched before the sweep assumes the
#: worker holding it is gone. Generously past the build timeout: reclaiming a
#: build that is still running would push the same image twice, and the cost of
#: waiting is one extra tick.
_STALE_BUILD = timedelta(minutes=45)

#: How many versions of an App keep an image once nothing pins them. Three is
#: not a storage budget — it is "the last one, the one before it, and the one you
#: are about to roll back to". Everything a *flow* still pins is kept regardless
#: of this number; see `_keep_map`.
KEEP_VERSIONS_PER_APP = 3

#: The node type whose params carry a pin. Named by string rather than imported:
#: `tamtree_nodes` is a plugin package (microkernel) and the server must not
#: import one at module load.
APP_NODE_TYPE = "tamtree.app"


def image_repository(workspace_id: str, app_id: str) -> str:
    """The repository an App's images live in — the same string
    `app_image.image_reference()` builds in the runtime repo, minus the registry
    host and the tag. Both halves of Pipeline B have to agree about this or the
    GC would sweep repositories the builder is filling; it is written twice
    because neither repo imports the other, and it is asserted in both suites.
    """
    return f"ws/{workspace_id}/apps/{app_id}"


def in_scope(row_workspace_id: object, workspace_id: str) -> bool:
    """Whether a row a scoped query returned really belongs to the scope.

    Every fleet-wide sweep here is a loop that sets `app.workspace_id` and then
    queries an RLS'd table, and the answer it gets back is a tenant fence: it
    becomes `ws/<workspace>/` in the registry, the `workspace.id` a pod is
    installed with, and the label an operator reads. That fence therefore rests
    on one database policy being in force — and a runtime role with
    `BYPASSRLS` (a superuser, the shape the boot check warns about and dev
    allows) silently turns every iteration into a fleet-wide query. The first
    workspace in the loop then claims *every* pending version and pushes each
    one under its own prefix, which is a cross-tenant write that reports
    success.

    Observed, not theorised: a laptop worker connected as the owner role built
    one workspace's App into another workspace's repository, and
    `app_versions.image_digest` recorded the address it was given. The row
    carries `workspace_id`, so the check costs a column and fails closed — the
    version is simply skipped here and built by its own iteration.
    """
    return str(row_workspace_id) == workspace_id


def sbom_key(workspace_id: str, app_id: str, content_hash: str) -> str:
    """Where this image's SBOM lives — beside the build context it came from,
    under the same `ws/` fence, keyed by the same content hash. The licence
    inventory is a per-*bytes* fact, so two versions of identical bytes share
    one document rather than accumulating twins."""
    return f"ws/{workspace_id}/apps/{app_id}/{content_hash}.spdx.json"


@dataclass(frozen=True)
class AppBuildPlan:
    """One version, as the builder needs it. The wire form of this is the JSON
    object `build_app.py` reads on stdin — see `docs/app-pipeline.md` in the
    runtime repo — so the field names here are a contract, not a convenience."""

    workspace_id: str
    app_id: str
    app_slug: str
    version_id: str
    version: int
    language: str
    content_hash: str
    #: Where the published tree is. `None` is what this module refuses.
    context_uri: str | None
    entrypoints: Sequence[str]
    packages: Sequence[dict[str, Any]]
    manifest: dict[str, Any]


@dataclass(frozen=True)
class AppBuildOutcome:
    """What the builder came back with. `ok` is the whole verdict; everything
    else is what gets written to the row."""

    ok: bool
    image_digest: str | None = None
    scan_status: str | None = None
    sbom: bytes | None = None
    reason: str | None = None
    #: The builder ran past our clock and was killed. Still ours on a
    #: first overrun, so `reason` stays `None`; `build()` counts these and fails
    #: the version once it has overrun `app_build_max_timeouts` times.
    timed_out: bool = False


@runtime_checkable
class AppImageBuilder(Protocol):
    """The seam across the repository line.

    Takes a plan and the published bytes, returns an outcome. It is handed the
    *bytes* rather than an object-store key on purpose: the store is the control
    plane's, the credentials for it are the control plane's, and a builder that
    could fetch from it would be a second component with a reason to hold them.
    """

    async def build(self, plan: AppBuildPlan, context: bytes) -> AppBuildOutcome: ...


class SubprocessAppImageBuilder:
    """`deploy/build/build_app.py` from the runtime repository, as a subprocess.

    The same shape `HelmRuntimeProvisioner` uses for `helm`, and for the same
    reason: the thing that knows how to build an App image ships with the
    runtime, not with the product, and shelling it keeps that true without
    either repository importing the other. The plan goes in on stdin, one JSON
    object comes back on stdout, and a failed build is a *result* — the row has
    to be written either way.
    """

    def __init__(
        self,
        builder_bin: str,
        *,
        buildkit_addr: str,
        registry: str,
        external_registry: str = "",
        base_image: str,
        insecure_registry: bool = False,
        timeout_s: float = 900.0,
        python_bin: str = "python3",
    ) -> None:
        self._builder_bin = builder_bin
        self._buildkit_addr = buildkit_addr
        self._registry = registry
        self._external_registry = external_registry
        self._base_image = base_image
        self._insecure_registry = insecure_registry
        self._timeout_s = timeout_s
        self._python_bin = python_bin

    async def build(self, plan: AppBuildPlan, context: bytes) -> AppBuildOutcome:
        import tempfile
        from pathlib import Path

        payload = {
            "workspace_id": plan.workspace_id,
            "app_id": plan.app_id,
            "app_slug": plan.app_slug,
            "version": plan.version,
            "language": plan.language,
            "content_hash": plan.content_hash,
            "base_image": self._base_image,
            "registry": self._registry,
            "external_registry": self._external_registry,
            "entrypoints": list(plan.entrypoints),
            "packages": list(plan.packages),
            "manifest": plan.manifest,
        }
        with tempfile.TemporaryDirectory(prefix="tamtree-app-build-") as tmp:
            # The context is written to a file rather than piped: it is a tar
            # the builder has to seek in, and stdin is already carrying the plan.
            context_path = Path(tmp) / "context.tar.gz"
            context_path.write_bytes(context)
            sbom_path = Path(tmp) / "sbom.spdx.json"
            argv = [
                self._python_bin,
                self._builder_bin,
                "--context",
                str(context_path),
                "--sbom-out",
                str(sbom_path),
                "--buildkit-addr",
                self._buildkit_addr,
                "--timeout-s",
                str(int(self._timeout_s)),
            ]
            if self._insecure_registry:
                argv.append("--insecure-registry")
            logger.info("app build: %s", shlex.join(argv))
            try:
                process = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as error:
                # The builder itself failing to run is *ours*, not the App's —
                # reported as an outcome with no reason the publisher would be
                # asked to act on, so the caller can tell the two apart.
                logger.warning("app build could not be started: %s", error)
                return AppBuildOutcome(ok=False, reason=None)
            try:
                stdout, stderr = await asyncio.wait_for(
                    process.communicate(json.dumps(payload).encode()),
                    timeout=self._timeout_s,
                )
            except TimeoutError:
                # `wait_for` cancels `communicate()`, not the child. Left
                # running, it may still push after the version is requeued and a
                # second builder is started beside it — so kill and reap it here.
                await _kill(process)
                logger.warning("app build ran past %ss and was killed", self._timeout_s)
                return AppBuildOutcome(ok=False, reason=None, timed_out=True)
            if stderr:
                logger.info("app build output:\n%s", stderr.decode(errors="replace")[-4000:])
            try:
                result = json.loads(stdout.decode() or "{}")
            except ValueError:
                logger.warning("app build produced no readable result")
                return AppBuildOutcome(ok=False, reason=None)
            sbom = sbom_path.read_bytes() if sbom_path.exists() else None
        return AppBuildOutcome(
            ok=bool(result.get("ok")),
            image_digest=result.get("image_digest"),
            scan_status=result.get("scan_status"),
            sbom=sbom,
            reason=result.get("reason"),
        )


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill and reap a child `wait_for` gave up on. `ProcessLookupError` is the
    child having exited between the timeout and the kill, which is the outcome
    we wanted anyway."""
    with contextlib.suppress(ProcessLookupError):
        process.kill()
    await process.wait()


@runtime_checkable
class ImageReaper(Protocol):
    """The other seam across the repository line: what deletes an image.

    Same shape as `AppImageBuilder` and for the same reason — talking the
    registry v2 API is deployment knowledge, and it ships with the runtime.
    What crosses is a keep-map: repository → the tags that still have a reason
    to exist. Nothing on this side of the line knows how a manifest is deleted;
    nothing on the other side knows why a version is worth keeping.
    """

    async def collect(self, keep: dict[str, list[str]]) -> int: ...


class SubprocessImageReaper:
    """`deploy/build/registry_gc.py` from the runtime repository, as a
    subprocess. The plan goes in on stdin, a result comes back on stdout, and a
    registry that refused every delete is a number in a log rather than a raise:
    the next tick finds the same tags.

    It is handed the registry's **external** name where there is one: the GC
    talks to the registry from this worker, not from inside the cluster, so it
    shares the scanners' vantage rather than BuildKit's.
    """

    def __init__(
        self,
        reaper_bin: str,
        *,
        registry: str,
        insecure_registry: bool = False,
        timeout_s: float = 300.0,
        python_bin: str = "python3",
    ) -> None:
        self._reaper_bin = reaper_bin
        self._registry = registry
        self._insecure_registry = insecure_registry
        self._timeout_s = timeout_s
        self._python_bin = python_bin

    async def collect(self, keep: dict[str, list[str]]) -> int:
        payload = {
            "registry": self._registry,
            "insecure": self._insecure_registry,
            "prefix": "ws/",
            "keep": keep,
        }
        try:
            process = await asyncio.create_subprocess_exec(
                self._python_bin,
                self._reaper_bin,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as error:
            logger.warning("app image GC could not be started: %s", error)
            return 0
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(json.dumps(payload).encode()), timeout=self._timeout_s
            )
        except TimeoutError:
            # same as the builder: the next tick must not find the last
            # one's GC still deleting beside it.
            await _kill(process)
            logger.warning("app image GC ran past %ss and was killed", self._timeout_s)
            return 0
        if stderr:
            logger.info("app image GC output:\n%s", stderr.decode(errors="replace")[-2000:])
        try:
            result = json.loads(stdout.decode() or "{}")
        except ValueError:
            logger.warning("app image GC produced no readable result")
            return 0
        if not result.get("ok"):
            logger.warning("app image GC refused: %s", result.get("reason"))
            return 0
        if result.get("failed"):
            # Almost always a registry with deletion switched off. Worth saying
            # once a tick; not worth failing a sweep that deleted the rest.
            logger.warning(
                "app image GC could not delete %d tag(s)", len(result.get("failed") or [])
            )
        return len(result.get("deleted") or [])


class PgAppBuildReconciler:
    """Postgres-backed `AppBuilder`: the queue, the claim, and the write-back.

    Nothing here decides what an image contains. It decides *which* version is
    next, whether it can be built at all, and what the row says afterwards.
    """

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        settings: Settings,
        builder: AppImageBuilder | None,
        object_store: ObjectStore | None,
        reaper: ImageReaper | None = None,
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._builder = builder
        self._object_store = object_store
        self._reaper = reaper

    # --- the queue ---------------------------------------------------------

    async def scan(self, *, limit: int) -> list[AppBuildTarget]:
        """Versions waiting for an image — one per workspace per round, oldest
        publish first within a workspace.

        `app_versions` carries FORCE RLS, so this is a per-workspace read in one
        transaction — the same shape the runtime sweep uses, and it lands on the
        partial index the migration created for exactly this query (`status <>
        'ready'`), so an established workspace's thousand ready versions cost
        nothing to skip.

        Two kinds of row come back: `pending` (never built) and `building` rows
        that have sat untouched past `_STALE_BUILD`, which is a worker that died
        holding one. `failed` is terminal and is not swept — the publisher's next
        publish is what retries it.
        """
        stale_before = datetime.now(UTC) - _STALE_BUILD
        #: Per workspace, oldest first — `ORDER BY created_at` below.
        queues: list[list[tuple[datetime, AppBuildTarget]]] = []
        async with self._engine.begin() as conn:
            for workspace_id in await self._workspaces(conn):
                await set_tenant(conn, workspace_id)
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id, created_at, workspace_id FROM app_versions"
                            " WHERE status = :pending"
                            "    OR (status = :building AND updated_at < :stale)"
                            " ORDER BY created_at"
                            " LIMIT :limit"
                        ),
                        {
                            "pending": STATUS_PENDING,
                            "building": STATUS_BUILDING,
                            "stale": stale_before,
                            "limit": limit,
                        },
                    )
                ).all()
                queue = [
                    (
                        row.created_at,
                        AppBuildTarget(workspace_id=workspace_id, version_id=str(row.id)),
                    )
                    for row in rows
                    if in_scope(row.workspace_id, workspace_id)
                ]
                if queue:
                    queues.append(queue)
        # Round-robin across workspaces, not first-come across the
        # fleet. Global FIFO let a tenant who published 500 versions put every
        # other tenant's next build 500 builds back. Each round takes one version
        # from every workspace with work, the workspace waiting longest first,
        # so a quiet workspace's one version is built in the first round.
        queues.sort(key=lambda queue: queue[0][0])
        ordered: list[AppBuildTarget] = []
        for depth in range(max((len(queue) for queue in queues), default=0)):
            ordered.extend(queue[depth][1] for queue in queues if depth < len(queue))
        return ordered[:limit]

    async def _workspaces(self, conn: AsyncConnection) -> list[str]:
        """Every workspace id. `workspaces` is the tenant root and carries no
        RLS — the policy column *is* its id."""
        rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
        return [str(row.id) for row in rows]

    # --- one version -------------------------------------------------------

    async def build(self, workspace_id: str, version_id: str) -> AppBuildResult:
        """Claim, build, write back — and never inside one transaction.

        A build takes minutes; holding a workspace-scoped transaction open
        across it would idle a connection per build and make the claim useless
        anyway, since nothing else could read the row to see it was taken.
        """
        plan = await self._plan(workspace_id, version_id)
        if plan is None:
            # Deleted between the scan and now (or an App removed) —
            # nothing to do, and not an error.
            return AppBuildResult(version_id=version_id, status="absent")

        refusal = await self._refusal(workspace_id, plan)
        if refusal is not None:
            reason, terminal = refusal
            if not terminal:
                # Ours, not theirs. The row stays where it is and the next tick
                # tries again.
                logger.warning("app build deferred for version %s: %s", version_id, reason)
                return AppBuildResult(version_id=version_id, status=STATUS_PENDING, reason=reason)
            await self._write(workspace_id, version_id, status=STATUS_FAILED, reason=reason)
            return AppBuildResult(version_id=version_id, status=STATUS_FAILED, reason=reason)

        if not await self._claim(workspace_id, version_id):
            # Another worker took it between the scan and the claim. Its status
            # is whatever that worker has made of it — reported, not fought over.
            current = await self._status(workspace_id, version_id)
            return AppBuildResult(version_id=version_id, status=current or "absent")

        assert self._builder is not None and self._object_store is not None
        assert plan.context_uri is not None
        context = await self._object_store.get_bytes(plan.context_uri)
        if context is None:
            # The row names a key the store does not have. That is not a
            # deployment fault — those bytes were this version's identity, and
            # no later attempt will find them.
            reason = "this version's files are no longer in storage"
            await self._write(workspace_id, version_id, status=STATUS_FAILED, reason=reason)
            return AppBuildResult(version_id=version_id, status=STATUS_FAILED, reason=reason)

        outcome = await self._builder.build(plan, context)
        if not outcome.ok:
            if outcome.timed_out:
                # An overrun is ours the first times — a slow BuildKit —
                # and the tree's once it keeps happening, or a dependency whose
                # install hangs would cycle this version forever.
                timeouts = await self._count_timeout(workspace_id, version_id)
                if timeouts >= self._settings.app_build_max_timeouts:
                    reason = (
                        f"the build did not finish within {self._settings.app_build_timeout_s}s"
                        f" on {timeouts} attempts — a package whose install hangs is the"
                        " usual cause"
                    )
                    await self._write(workspace_id, version_id, status=STATUS_FAILED, reason=reason)
                    return AppBuildResult(
                        version_id=version_id, status=STATUS_FAILED, reason=reason
                    )
            if outcome.reason is None:
                # The builder could not run at all — ours. Put the version back
                # in the queue rather than failing a publish for it.
                await self._write(workspace_id, version_id, status=STATUS_PENDING, reason=None)
                return AppBuildResult(
                    version_id=version_id,
                    status=STATUS_PENDING,
                    reason="the builder could not be reached",
                )
            await self._write(
                workspace_id,
                version_id,
                status=STATUS_FAILED,
                reason=outcome.reason,
                scan_status=outcome.scan_status,
                image_digest=outcome.image_digest,
            )
            return AppBuildResult(
                version_id=version_id, status=STATUS_FAILED, reason=outcome.reason
            )

        sbom_uri = await self._store_sbom(plan, outcome.sbom)
        await self._write(
            workspace_id,
            version_id,
            status=STATUS_READY,
            reason=None,
            image_digest=outcome.image_digest,
            scan_status=outcome.scan_status,
            sbom_uri=sbom_uri,
            built=True,
        )
        return AppBuildResult(
            version_id=version_id, status=STATUS_READY, image_digest=outcome.image_digest
        )

    # --- Garbage collection ----------------------------------------

    async def collect(self) -> int:
        """Delete every App image nothing can run any more, fleet-wide.

        Two rules decide what survives, and the first one is the App node's
        promise rather than a storage policy:

        1. **Anything a flow still pins is kept.** `app@3` has to mean the same
           bytes in a year — that is the entire reason the App node stores a
           version — so an image a saved flow or a draft still names is never
           collected, however old it is. The pin lives in the flow definition's
           jsonb, which is why this reads flows rather than a join table.
        2. Plus the last `KEEP_VERSIONS_PER_APP` versions of each App, so the
           recent history stays re-pinnable without a rebuild, and plus any
           version that is not yet built — its image may be mid-push — and the
           App's build cache.

        Everything else goes: superseded versions, Apps that were deleted, and
        whole workspaces that were. The last of those is the registry half —
        the object store's half is already covered, because workspace deletion
        sweeps `ws/{workspace}/` and an App's context and SBOM live under it.
        """
        if self._reaper is None:
            return 0
        keep = await self._keep_map()
        if not keep:
            # Nothing to keep and nothing to say: an empty map makes the reaper
            # delete nothing at all, which is the correct reading of "we could
            # not find out" and the wrong thing to do about "the fleet has no
            # Apps" only in the sense that it wastes a tick.
            return 0
        return await self._reaper.collect(keep)

    async def _keep_map(self) -> dict[str, list[str]]:
        keep: dict[str, list[str]] = {}
        async with self._engine.begin() as conn:
            for workspace_id in await self._workspaces(conn):
                await set_tenant(conn, workspace_id)
                pinned = await self._pinned_versions(conn)
                rows = (
                    await conn.execute(
                        text(
                            "SELECT app_id, version, content_hash, status, workspace_id,"
                            "       row_number() OVER ("
                            "         PARTITION BY app_id ORDER BY version DESC"
                            "       ) AS recency"
                            "  FROM app_versions"
                        )
                    )
                ).all()
                for row in rows:
                    if not in_scope(row.workspace_id, workspace_id):
                        continue
                    repository = image_repository(workspace_id, str(row.app_id))
                    recent = int(row.recency) <= KEEP_VERSIONS_PER_APP
                    unbuilt = str(row.status) in (STATUS_PENDING, STATUS_BUILDING)
                    is_pinned = (str(row.app_id), int(row.version)) in pinned
                    tags = keep.setdefault(repository, ["buildcache"])
                    if recent or unbuilt or is_pinned:
                        tags.append(str(row.content_hash))
        return keep

    async def _pinned_versions(self, conn: AsyncConnection) -> set[tuple[str, int]]:
        return await pinned_app_versions(conn)

    # --- the decision before the build -------------------------------------

    async def _refusal(self, workspace_id: str, plan: AppBuildPlan) -> tuple[str, bool] | None:
        """Why this version cannot be built now, and whether that is terminal.

        `(reason, True)` fails the version — the publisher has to act.
        `(reason, False)` leaves it queued — we have to act.
        """
        if self._builder is None or self._object_store is None:
            return ("this deployment has no App builder configured", False)
        base = (self._settings.app_build_base_image or "").strip()
        if not base:
            return ("no runtime image is configured to build App images on", False)
        fleet_digest = (self._settings.app_runtime_image_digest or "").strip()
        if fleet_digest and not base.endswith(fleet_digest):
            # An App built on one agent and served by a pod running another is a
            # skew nothing downstream would notice — the image would start, the
            # gRPC handshake would pass, and only the App's behaviour would be
            # wrong. Two settings hold one fact; this is what keeps them honest.
            return ("the App build base image is not the digest this fleet runs", False)
        if plan.context_uri is None:
            # The publish that created this row had no object store. Refused
            # rather than guessed at: an empty tree would build and run nothing.
            return ("this version's files were not stored, so it cannot be built", True)
        packages = await self._package_state(workspace_id, plan.version_id)
        if packages == "resolving":
            # Not a failure and not ours either — the resolver is mid-flight.
            # The next tick asks again; publish-then-build is meant to overlap.
            return ("waiting for this App's packages to finish resolving", False)
        if packages == "failed":
            return ("this App's packages could not be resolved — check the versions", True)
        return None

    async def _package_state(self, workspace_id: str, version_id: str) -> str | None:
        async with self._scoped(workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT s.status FROM app_versions v"
                        " JOIN code_package_sets s ON s.id = v.package_set_id"
                        " WHERE v.id = CAST(:id AS uuid)"
                    ),
                    {"id": version_id},
                )
            ).first()
        return None if row is None else str(row.status)

    # --- persistence -------------------------------------------------------

    async def _plan(self, workspace_id: str, version_id: str) -> AppBuildPlan | None:
        async with self._scoped(workspace_id) as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT v.id, v.app_id, v.version, v.content_hash, v.context_uri,"
                            "       v.workspace_id,"
                            "       v.manifest, v.entrypoints, v.status,"
                            "       a.slug, a.language,"
                            "       s.resolved"
                            "  FROM app_versions v"
                            "  JOIN apps a ON a.id = v.app_id"
                            "  LEFT JOIN code_package_sets s ON s.id = v.package_set_id"
                            " WHERE v.id = CAST(:id AS uuid)"
                        ),
                        {"id": version_id},
                    )
                )
                .mappings()
                .first()
            )
        if row is None or not in_scope(row["workspace_id"], workspace_id):
            # The same fence as the scan's, restated where the plan that carries
            # it into the registry is actually built.
            return None
        return AppBuildPlan(
            workspace_id=workspace_id,
            app_id=str(row["app_id"]),
            app_slug=str(row["slug"]),
            version_id=str(row["id"]),
            version=int(row["version"]),
            language=str(row["language"]),
            content_hash=str(row["content_hash"]),
            context_uri=row["context_uri"],
            entrypoints=list(row["entrypoints"]),
            packages=list(row["resolved"] or []),
            manifest=dict(row["manifest"] or {}),
        )

    async def _claim(self, workspace_id: str, version_id: str) -> bool:
        """`pending → building`, conditionally. The `WHERE` is the whole of the
        mutual exclusion: two workers scanning the same tick both try, and
        Postgres decides which one is building this version."""
        stale_before = datetime.now(UTC) - _STALE_BUILD
        async with self._scoped(workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "UPDATE app_versions"
                        "   SET status = :building, status_reason = NULL, updated_at = now()"
                        " WHERE id = CAST(:id AS uuid)"
                        "   AND (status = :pending"
                        "        OR (status = :building AND updated_at < :stale))"
                        " RETURNING id"
                    ),
                    {
                        "id": version_id,
                        "building": STATUS_BUILDING,
                        "pending": STATUS_PENDING,
                        "stale": stale_before,
                    },
                )
            ).first()
        return row is not None

    async def _status(self, workspace_id: str, version_id: str) -> str | None:
        async with self._scoped(workspace_id) as conn:
            row = (
                await conn.execute(
                    text("SELECT status FROM app_versions WHERE id = CAST(:id AS uuid)"),
                    {"id": version_id},
                )
            ).first()
        return None if row is None else str(row.status)

    async def _write(
        self,
        workspace_id: str,
        version_id: str,
        *,
        status: str,
        reason: str | None,
        image_digest: str | None = None,
        scan_status: str | None = None,
        sbom_uri: str | None = None,
        built: bool = False,
    ) -> None:
        """Every column in this statement is in the engine role's grant, and
        none outside it is. A future convenience that wanted to "just fix" a
        manifest here would get a permission denied, which is the correct
        outcome — the answer is a new version."""
        async with self._scoped(workspace_id) as conn:
            await conn.execute(
                text(
                    "UPDATE app_versions"
                    "   SET status = :status,"
                    "       status_reason = :reason,"
                    "       image_digest = COALESCE(:image_digest, image_digest),"
                    "       scan_status = COALESCE(:scan_status, scan_status),"
                    "       sbom_uri = COALESCE(:sbom_uri, sbom_uri),"
                    "       built_at = CASE WHEN :built THEN now() ELSE built_at END,"
                    "       updated_at = now()"
                    " WHERE id = CAST(:id AS uuid)"
                ),
                {
                    "id": version_id,
                    "status": status,
                    "reason": reason[:500] if reason else None,
                    "image_digest": image_digest,
                    "scan_status": scan_status,
                    "sbom_uri": sbom_uri,
                    "built": built,
                },
            )

    async def _count_timeout(self, workspace_id: str, version_id: str) -> int:
        """Record one more overrun against this version, and answer the total.
        `build_timeouts` is in the engine role's column grant."""
        async with self._scoped(workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "UPDATE app_versions SET build_timeouts = build_timeouts + 1"
                        " WHERE id = CAST(:id AS uuid) RETURNING build_timeouts"
                    ),
                    {"id": version_id},
                )
            ).first()
        return int(row.build_timeouts) if row is not None else 0

    async def _store_sbom(self, plan: AppBuildPlan, sbom: bytes | None) -> str | None:
        if not sbom or self._object_store is None:
            return None
        key = sbom_key(plan.workspace_id, plan.app_id, plan.content_hash)
        try:
            await self._object_store.put_bytes(key, sbom)
        except Exception:
            # A build that produced an image and could not file its SBOM is
            # still a build that produced an image. Losing the inventory is
            # worth a log; failing the version over it would take a working App
            # away for a storage hiccup.
            logger.warning("could not store the SBOM for app version %s", plan.version_id)
            return None
        return key

    def _scoped(self, workspace_id: str) -> Any:
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _ctx() -> Any:
            async with self._engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                yield conn

        return _ctx()


def build_app_build_reconciler(
    engine: AsyncEngine, *, settings: Settings, object_store: ObjectStore | None
) -> PgAppBuildReconciler:
    """Worker boot's one call.

    The builder is present only when one is configured — a path to the runtime
    repository's `build_app.py`, a BuildKit address and a registry. Its absence
    is a real deployment (self-host without a build cluster, a dev box, the CLI
    runner), and it is expressed as a missing component rather than a flag
    inside one, so an absent builder cannot be called by mistake.
    """
    builder: AppImageBuilder | None = None
    builder_bin = (settings.app_build_builder_bin or "").strip()
    addr = (settings.app_build_buildkit_addr or "").strip()
    registry = (settings.app_build_registry or "").strip()
    # One registry, two vantages (see the setting). Empty means the one name
    # works from both, so the fall back is the in-cluster name rather than a
    # refusal — a deployment with real DNS never has to say it twice.
    external_registry = (settings.app_build_external_registry or "").strip()
    if settings.app_builder_configured():
        builder = SubprocessAppImageBuilder(
            builder_bin,
            buildkit_addr=addr,
            registry=registry,
            external_registry=external_registry,
            base_image=settings.app_build_base_image,
            insecure_registry=settings.app_build_insecure_registry,
            timeout_s=float(settings.app_build_timeout_s),
        )
    reaper: ImageReaper | None = None
    reaper_bin = (settings.app_build_reaper_bin or "").strip()
    if reaper_bin and registry:
        reaper = SubprocessImageReaper(
            reaper_bin,
            registry=external_registry or registry,
            insecure_registry=settings.app_build_insecure_registry,
        )
    return PgAppBuildReconciler(
        engine,
        settings=settings,
        builder=builder,
        object_store=object_store,
        reaper=reaper,
    )


async def pinned_app_versions(conn: AsyncConnection) -> set[tuple[str, int]]:
    """Every `app@version` an App node in this workspace names — in a published
     flow version or in a draft somebody is still editing.

     Drafts count. An author who pinned v1 last week and has not published yet
     would otherwise come back to a step whose image was collected while they
     were away, and "your draft no longer builds" is not a message a GC gets to
     send.

     Module-level because two sweeps now ask this and must get the same answer:
     it decides which images survive *and* which versions get a pod.
    Two copies of the query would eventually mean an App with a
     pod and no image, or an image and nothing that can run it.
    """
    published, draft = await pinned_app_versions_by_source(conn)
    return published | draft


async def pinned_app_versions_by_source(
    conn: AsyncConnection,
) -> tuple[set[tuple[str, int]], set[tuple[str, int]]]:
    """`pinned_app_versions`, split into (published pins, draft pins).

    The deployment sweep needs the split: when a workspace is past its
    deployed-version cap, what a published flow calls has to win over what
    somebody's draft names.
    """
    published: set[tuple[str, int]] = set()
    draft: set[tuple[str, int]] = set()
    sources = (
        ("SELECT definition AS d FROM flow_versions", published),
        ("SELECT draft_definition AS d FROM flows", draft),
    )
    for source, pinned in sources:
        rows = (
            await conn.execute(
                text(
                    "SELECT node->'params'->>'app_id' AS app_id,"
                    "       node->'params'->>'app_version' AS version"
                    f"  FROM ({source}) AS defs,"
                    "       LATERAL jsonb_array_elements("
                    "         CASE WHEN jsonb_typeof(defs.d->'nodes') = 'array'"
                    "              THEN defs.d->'nodes' ELSE '[]'::jsonb END"
                    "       ) AS node"
                    " WHERE node->>'type' = :node_type"
                ),
                {"node_type": APP_NODE_TYPE},
            )
        ).all()
        for row in rows:
            if row.app_id and row.version and str(row.version).isdigit():
                pinned.add((str(row.app_id), int(row.version)))
    return published, draft
