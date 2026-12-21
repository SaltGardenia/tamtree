"""Pipeline B's control plane: the queue, the claim, and what gets written back.

Everything here runs against a real Postgres, and the reconcile tests connect as
**`tamtree_engine`** — the role the worker actually uses — so the column-scoped
grant from migration `1788037460` is part of what is under test. A write this
component is not entitled to make fails here rather than in production, which is
the whole reason immutability was expressed as a GRANT instead of a convention.

Three properties carry this module, and each one fails silently if it regresses:

1. **A version is built once.** Two workers scan the same tick; the claim is
   what makes that one build rather than two pushes of the same tag.
2. **Our faults do not fail a publisher's version.** A missing builder, a base
   image that disagrees with the fleet, packages still resolving — the row stays
   `pending` and the next tick tries again. Only a fault the publisher can act
   on is terminal.
3. **A version with no bytes is refused rather than guessed at.** An empty tree
   would build, push, scan clean and run nothing.
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_server.apps.builds import (
    AppBuildOutcome,
    AppBuildPlan,
    PgAppBuildReconciler,
    SubprocessAppImageBuilder,
    SubprocessImageReaper,
    build_app_build_reconciler,
    image_repository,
    sbom_key,
)
from tamtree_server.platform.settings import Settings

BASE = "ghcr.io/tamtree-ai/tamtree-runtime-agent@sha256:" + "a" * 64
DIGEST = "sha256:" + "e" * 64


def settings(**overrides: Any) -> Settings:
    """Built through the env aliases, the way a deployment does — `Settings`
    fields are alias-only, so a keyword under the field name silently gets the
    default and the test proves nothing."""
    values: dict[str, Any] = {
        "TAMTREE_APP_BUILD_BUILDER_BIN": "/opt/tamtree-runtime/deploy/build/build_app.py",
        "TAMTREE_APP_BUILD_BUILDKIT_ADDR": "tcp://buildkitd:1234",
        "TAMTREE_APP_BUILD_REGISTRY": "registry.tamtree.svc:5000",
        "TAMTREE_APP_BUILD_BASE_IMAGE": BASE,
        "TAMTREE_APP_RUNTIME_IMAGE_DIGEST": "sha256:" + "a" * 64,
    }
    values.update(overrides)
    return Settings(**values)


class FakeBuilder:
    """A builder that does what it is told, and remembers being asked."""

    def __init__(self, outcome: AppBuildOutcome | None = None) -> None:
        self.calls: list[AppBuildPlan] = []
        self.contexts: list[bytes] = []
        self._outcome = outcome or AppBuildOutcome(
            ok=True, image_digest=DIGEST, scan_status="passed", sbom=b'{"spdx": true}'
        )

    async def build(self, plan: AppBuildPlan, context: bytes) -> AppBuildOutcome:
        self.calls.append(plan)
        self.contexts.append(context)
        return self._outcome


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _package_set(
    admin_engine: AsyncEngine, workspace_id: str, *, status: str, resolved: Any = None
) -> str:
    set_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO code_package_sets (id, workspace_id, set_hash, language, spec,"
                " resolved, status)"
                " VALUES (:id, :ws, :hash, 'python', CAST(:spec AS jsonb),"
                " CAST(:resolved AS jsonb), :status)"
            ),
            {
                "id": set_id,
                "ws": workspace_id,
                "hash": uuid.uuid4().hex,
                "spec": json.dumps([{"name": "httpx"}]),
                "resolved": json.dumps(resolved) if resolved is not None else None,
                "status": status,
            },
        )
    return set_id


async def _version(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    status: str = "pending",
    context_uri: str | None = "ws/x/apps/y/z.tar.gz",
    package_set_id: str | None = None,
    updated_at: Any = None,
) -> tuple[str, str]:
    """One App and one version of it. Returns (app_id, version_id)."""
    app_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO apps (id, workspace_id, slug, name, language)"
                " VALUES (:id, :ws, :slug, 'Pricing', 'python')"
            ),
            {"id": app_id, "ws": workspace_id, "slug": f"pricing-{app_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO app_versions (id, app_id, workspace_id, version, content_hash,"
                " manifest, entrypoints, package_set_id, context_uri, status, updated_at)"
                " VALUES (:id, :app, :ws, 1, :hash, CAST(:manifest AS jsonb),"
                " CAST(:entrypoints AS text[]), CAST(:pkg AS uuid), :context, :status,"
                " COALESCE(CAST(:updated AS timestamptz), now()))"
            ),
            {
                "id": version_id,
                "app": app_id,
                "ws": workspace_id,
                "hash": uuid.uuid4().hex,
                "manifest": json.dumps({"entrypoints": ["price_order"]}),
                "entrypoints": ["price_order"],
                "pkg": package_set_id,
                "context": context_uri,
                "status": status,
                "updated": updated_at,
            },
        )
    return app_id, version_id


async def _row(admin_engine: AsyncEngine, version_id: str) -> Any:
    async with admin_engine.begin() as conn:
        return (
            (
                await conn.execute(
                    text("SELECT * FROM app_versions WHERE id = :id"), {"id": version_id}
                )
            )
            .mappings()
            .first()
        )


def _reconciler(
    engine: AsyncEngine,
    *,
    builder: Any = None,
    store: InMemoryObjectStore | None = None,
    **setting_overrides: Any,
) -> PgAppBuildReconciler:
    return PgAppBuildReconciler(
        engine,
        settings=settings(**setting_overrides),
        builder=builder,
        object_store=store if store is not None else InMemoryObjectStore(),
    )


# --- the queue ----------------------------------------------------------------


async def test_the_sweep_finds_versions_waiting_for_an_image(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    _, pending = await _version(admin_engine, ws, status="pending")

    found = await _reconciler(engine_role_engine, builder=FakeBuilder()).scan(limit=50)
    assert pending in [target.version_id for target in found]


async def test_one_busy_workspace_does_not_queue_ahead_of_a_quiet_one(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Round-robin by workspace, not first-come across the fleet — a
    quiet workspace's one version is built before a busy one's second."""
    busy = await _workspace(admin_engine)
    busy_versions = [(await _version(admin_engine, busy, updated_at=None))[1] for _ in range(3)]
    quiet = await _workspace(admin_engine)
    _, quiet_version = await _version(admin_engine, quiet)

    found = [
        target.version_id
        for target in await _reconciler(engine_role_engine, builder=FakeBuilder()).scan(limit=1000)
    ]
    assert found.index(quiet_version) < found.index(busy_versions[1])


async def test_the_sweep_leaves_ready_and_failed_versions_alone(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`ready` is done and `failed` is terminal: retrying a build that produced
    a message the publisher has to act on is how an alert becomes noise."""
    ws = await _workspace(admin_engine)
    _, ready = await _version(admin_engine, ws, status="ready")
    _, failed = await _version(admin_engine, ws, status="failed")

    found = {t.version_id for t in await _reconciler(engine_role_engine).scan(limit=50)}
    assert ready not in found
    assert failed not in found


async def test_a_build_whose_worker_died_is_picked_up_again(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """A `building` row nobody has touched for an hour is a worker that went
    away, not a build in flight — otherwise the version waits forever for a
    process that no longer exists."""
    ws = await _workspace(admin_engine)
    _, fresh = await _version(admin_engine, ws, status="building")
    _, stale = await _version(
        admin_engine, ws, status="building", updated_at=datetime(2020, 1, 1, tzinfo=UTC)
    )

    found = {t.version_id for t in await _reconciler(engine_role_engine).scan(limit=50)}
    assert stale in found
    assert fresh not in found


async def test_the_scan_carries_the_workspace_with_the_version(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Everything downstream is workspace-scoped — the row is read under RLS and
    the image is pushed under the tenant's prefix — so a bare version id would
    make the build activity guess at the scope it has to be sure of."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)

    found = [t for t in await _reconciler(engine_role_engine).scan(limit=50)]
    assert next(t.workspace_id for t in found if t.version_id == version_id) == ws


# --- the build ----------------------------------------------------------------


async def test_a_built_version_records_the_digest_the_scan_and_the_sbom(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    app_id, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder()

    result = await _reconciler(engine_role_engine, builder=builder, store=store).build(
        ws, version_id
    )

    assert result.status == "ready"
    row = await _row(admin_engine, version_id)
    assert row["status"] == "ready"
    assert row["image_digest"] == DIGEST
    assert row["scan_status"] == "passed"
    assert row["built_at"] is not None
    # The SBOM is filed beside the context it came from, keyed by the same hash.
    assert row["sbom_uri"] == sbom_key(ws, app_id, row["content_hash"])
    assert await store.get_bytes(row["sbom_uri"]) == b'{"spdx": true}'
    # The builder was handed the published bytes, not a key to fetch them with.
    assert builder.contexts == [b"a tree"]


async def test_the_plan_carries_the_apps_language_slug_and_locked_packages(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    locked = [{"name": "httpx", "version": "0.27.0", "hashes": ["sha256:" + "b" * 64]}]
    package_set = await _package_set(admin_engine, ws, status="ready", resolved=locked)
    _, version_id = await _version(admin_engine, ws, package_set_id=package_set)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder()

    await _reconciler(engine_role_engine, builder=builder, store=store).build(ws, version_id)

    plan = builder.calls[0]
    assert plan.language == "python"
    assert plan.app_slug.startswith("pricing-")
    assert plan.packages == locked
    assert list(plan.entrypoints) == ["price_order"]


async def test_a_failed_build_says_why_and_is_terminal(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder(AppBuildOutcome(ok=False, reason="pip: no matching distribution"))

    result = await _reconciler(engine_role_engine, builder=builder, store=store).build(
        ws, version_id
    )

    assert result.status == "failed"
    row = await _row(admin_engine, version_id)
    assert row["status"] == "failed"
    assert "no matching distribution" in row["status_reason"]


async def test_an_image_the_scanner_refuses_does_not_become_ready(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The push already happened — what keeps the image from running is this
    row, not its absence from the registry."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder(
        AppBuildOutcome(
            ok=False,
            image_digest=DIGEST,
            scan_status="failed",
            reason="this image has fixable HIGH or CRITICAL vulnerabilities",
        )
    )

    await _reconciler(engine_role_engine, builder=builder, store=store).build(ws, version_id)

    row = await _row(admin_engine, version_id)
    assert row["status"] == "failed"
    assert row["scan_status"] == "failed"


async def test_a_version_is_built_once_however_many_workers_scanned_it(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder()
    reconciler = _reconciler(engine_role_engine, builder=builder, store=store)

    first = await reconciler.build(ws, version_id)
    second = await reconciler.build(ws, version_id)

    assert first.status == "ready"
    # The second call finds nothing to claim and reports the version's status
    # rather than pushing the same tag again.
    assert second.status == "ready"
    assert len(builder.calls) == 1


# --- refusals -----------------------------------------------------------------


async def test_a_version_with_no_bytes_is_refused_never_guessed_at(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws, context_uri=None)
    builder = FakeBuilder()

    result = await _reconciler(engine_role_engine, builder=builder).build(ws, version_id)

    assert result.status == "failed"
    assert builder.calls == []
    row = await _row(admin_engine, version_id)
    assert "not stored" in row["status_reason"]


async def test_bytes_the_store_has_lost_fail_the_version(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Not a deployment fault: those bytes were this version's identity, and no
    later attempt will find them."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    builder = FakeBuilder()

    result = await _reconciler(
        engine_role_engine, builder=builder, store=InMemoryObjectStore()
    ).build(ws, version_id)

    assert result.status == "failed"
    assert builder.calls == []


async def test_packages_still_resolving_leave_the_version_queued(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Publish-then-resolve is meant to overlap. The next tick asks again."""
    ws = await _workspace(admin_engine)
    package_set = await _package_set(admin_engine, ws, status="resolving")
    _, version_id = await _version(admin_engine, ws, package_set_id=package_set)
    builder = FakeBuilder()

    result = await _reconciler(engine_role_engine, builder=builder).build(ws, version_id)

    assert result.status == "pending"
    assert builder.calls == []
    assert (await _row(admin_engine, version_id))["status"] == "pending"


async def test_packages_that_could_not_be_resolved_fail_the_version(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    package_set = await _package_set(admin_engine, ws, status="failed")
    _, version_id = await _version(admin_engine, ws, package_set_id=package_set)

    result = await _reconciler(engine_role_engine, builder=FakeBuilder()).build(ws, version_id)

    assert result.status == "failed"
    assert (
        "packages could not be resolved" in (await _row(admin_engine, version_id))["status_reason"]
    )


async def test_a_deployment_with_no_builder_queues_rather_than_fails(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Self-host without a build cluster is a real deployment. Nothing
    dispatches to a version that is not `ready`, so waiting is the safe
    direction — and a publisher must not have to republish over our
    configuration."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)

    result = await _reconciler(engine_role_engine, builder=None).build(ws, version_id)

    assert result.status == "pending"
    assert (await _row(admin_engine, version_id))["status"] == "pending"


async def test_a_base_image_that_is_not_the_fleets_digest_is_refused(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """An App built on one agent and served by a pod running another is a skew
    nothing downstream would notice: the image starts, the handshake passes, and
    only the App's behaviour is wrong."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    builder = FakeBuilder()

    result = await _reconciler(
        engine_role_engine,
        builder=builder,
        TAMTREE_APP_RUNTIME_IMAGE_DIGEST="sha256:" + "f" * 64,
    ).build(ws, version_id)

    assert result.status == "pending"
    assert builder.calls == []


async def test_a_builder_that_could_not_run_puts_the_version_back_in_the_queue(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`ok=False` with no reason is *our* failure — the builder did not run.
    A publisher never sees it and the version stays buildable."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")

    result = await _reconciler(
        engine_role_engine, builder=FakeBuilder(AppBuildOutcome(ok=False)), store=store
    ).build(ws, version_id)

    assert result.status == "pending"
    row = await _row(admin_engine, version_id)
    assert row["status"] == "pending"
    assert row["status_reason"] is None


async def test_a_build_that_ran_out_of_time_is_requeued_and_counted(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The first overrun is still ours — a slow BuildKit — so the
    version goes back in the queue, but the overrun is counted against it."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    builder = FakeBuilder(AppBuildOutcome(ok=False, timed_out=True))

    result = await _reconciler(engine_role_engine, builder=builder, store=store).build(
        ws, version_id
    )

    assert result.status == "pending"
    row = await _row(admin_engine, version_id)
    assert row["status"] == "pending"
    assert row["build_timeouts"] == 1


async def test_a_build_that_keeps_running_out_of_time_fails_with_a_reason(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Past the cap, the tree is the problem — it fails, and says so,
    instead of cycling `pending` → `building` forever."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)
    store = InMemoryObjectStore()
    await store.put_bytes("ws/x/apps/y/z.tar.gz", b"a tree")
    reconciler = _reconciler(
        engine_role_engine,
        builder=FakeBuilder(AppBuildOutcome(ok=False, timed_out=True)),
        store=store,
        TAMTREE_APP_BUILD_MAX_TIMEOUTS="2",
    )

    assert (await reconciler.build(ws, version_id)).status == "pending"
    result = await reconciler.build(ws, version_id)

    assert result.status == "failed"
    row = await _row(admin_engine, version_id)
    assert row["status"] == "failed"
    assert "did not finish within" in row["status_reason"]
    assert row["build_timeouts"] == 2


async def test_a_builder_that_runs_past_the_timeout_is_killed(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`wait_for` cancels `communicate()`, not the child — the builder
    has to be killed, or it keeps running (and may still push) beside the
    next attempt."""
    import os
    import sys

    pidfile = tmp_path / "pid"
    script = tmp_path / "slow_builder.py"
    script.write_text(
        "import os, pathlib, time\n"
        "pathlib.Path(os.environ['SLOW_BUILDER_PIDFILE']).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    monkeypatch.setenv("SLOW_BUILDER_PIDFILE", str(pidfile))
    builder = SubprocessAppImageBuilder(
        str(script),
        buildkit_addr="tcp://buildkitd:1234",
        registry="registry:5000",
        base_image=BASE,
        timeout_s=1.0,
        python_bin=sys.executable,
    )
    plan = AppBuildPlan(
        workspace_id=str(uuid.uuid4()),
        app_id=str(uuid.uuid4()),
        app_slug="slow",
        version_id=str(uuid.uuid4()),
        version=1,
        language="python",
        content_hash="h",
        context_uri="ws/x/apps/y/z.tar.gz",
        entrypoints=["main"],
        packages=[],
        manifest={},
    )

    outcome = await builder.build(plan, b"a tree")

    assert outcome.timed_out and not outcome.ok and outcome.reason is None
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


async def test_a_version_deleted_between_the_scan_and_the_build_is_not_an_error(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    result = await _reconciler(engine_role_engine, builder=FakeBuilder()).build(
        ws, str(uuid.uuid4())
    )
    assert result.status == "absent"


# --- the grant ----------------------------------------------------------------


async def test_the_builder_role_cannot_rewrite_what_was_published(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The immutability promise, checked against the role rather than the code.
    A future convenience that wanted to "just fix" a manifest would hit this."""
    ws = await _workspace(admin_engine)
    _, version_id = await _version(admin_engine, ws)

    async with engine_role_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        with pytest.raises(ProgrammingError):
            await conn.execute(
                text("UPDATE app_versions SET content_hash = 'rewritten' WHERE id = :id"),
                {"id": version_id},
            )


# --- boot ---------------------------------------------------------------------


def test_no_builder_is_built_when_the_deployment_configures_none(
    engine_role_engine: AsyncEngine,
) -> None:
    """An absent builder is a missing component rather than a flag inside one,
    so it cannot be called by mistake."""
    reconciler = build_app_build_reconciler(
        engine_role_engine,
        settings=settings(TAMTREE_APP_BUILD_BUILDKIT_ADDR=""),
        object_store=InMemoryObjectStore(),
    )
    assert reconciler._builder is None


def test_the_gc_talks_to_the_registry_from_where_it_actually_runs(
    engine_role_engine: AsyncEngine,
) -> None:
    """One registry, two names. BuildKit pushes and a kubelet pulls using the
    in-cluster name; the GC runs in *this* worker and cannot resolve it, so it
    is handed the external one. Handing it the Service name is a sweep that
    reaches nothing and reports success forever."""
    reconciler = build_app_build_reconciler(
        engine_role_engine,
        settings=settings(
            TAMTREE_APP_BUILD_REAPER_BIN="/opt/tamtree-runtime/deploy/build/registry_gc.py",
            TAMTREE_APP_BUILD_EXTERNAL_REGISTRY="registry.example.test:15000",
        ),
        object_store=InMemoryObjectStore(),
    )
    reaper = reconciler._reaper
    assert isinstance(reaper, SubprocessImageReaper)
    assert reaper._registry == "registry.example.test:15000"
    # And the builder still pushes to the name the cluster knows.
    builder = reconciler._builder
    assert isinstance(builder, SubprocessAppImageBuilder)
    assert builder._registry == "registry.tamtree.svc:5000"
    assert builder._external_registry == "registry.example.test:15000"


def test_where_one_name_works_from_both_sides_it_need_not_be_said_twice(
    engine_role_engine: AsyncEngine,
) -> None:
    """Every registry with real DNS is this case, so an unset external name
    falls back rather than refusing — and the GC still has somewhere to dial."""
    reconciler = build_app_build_reconciler(
        engine_role_engine,
        settings=settings(
            TAMTREE_APP_BUILD_REAPER_BIN="/opt/tamtree-runtime/deploy/build/registry_gc.py"
        ),
        object_store=InMemoryObjectStore(),
    )
    reaper = reconciler._reaper
    assert isinstance(reaper, SubprocessImageReaper)
    assert reaper._registry == "registry.tamtree.svc:5000"


# --- Garbage collection -----------------------------------------------


def test_the_repository_name_matches_the_one_the_builder_pushes_to() -> None:
    """Written twice — here and in `app_image.image_reference()` — because
    neither repository imports the other, and asserted literally in both,
    because a GC sweeping a prefix the builder does not fill would delete
    nothing and report success forever."""
    assert image_repository("ws-1", "app-1") == "ws/ws-1/apps/app-1"


class FakeReaper:
    """A registry that remembers the keep-map it was handed. What is worth
    testing here is the *decision* — which tags survive — not the HTTP."""

    def __init__(self) -> None:
        self.keeps: list[dict[str, list[str]]] = []

    async def collect(self, keep: dict[str, list[str]]) -> int:
        self.keeps.append(keep)
        return 0


async def _flow(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    app_id: str,
    version: int,
    published: bool = True,
) -> None:
    """A flow with one App step pinned to `app@version` — published, or left as
    a draft somebody is still editing."""
    flow_id = str(uuid.uuid4())
    definition = {
        "nodes": [
            {
                "id": "step-1",
                "type": "tamtree.app",
                "params": {
                    "app_id": app_id,
                    "app_version": str(version),
                    "entrypoint": "price_order",
                },
            }
        ]
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, draft_definition)"
                " VALUES (:id, :ws, :name, CAST(:draft AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": f"flow-{flow_id[:8]}",
                "draft": json.dumps({} if published else definition),
            },
        )
        if published:
            await conn.execute(
                text(
                    "INSERT INTO flow_versions (workspace_id, flow_id, version, definition)"
                    " VALUES (:ws, :flow, 1, CAST(:definition AS jsonb))"
                ),
                {"ws": workspace_id, "flow": flow_id, "definition": json.dumps(definition)},
            )


async def _versions(
    admin_engine: AsyncEngine, workspace_id: str, app_id: str, count: int, *, status: str = "ready"
) -> list[str]:
    """`count` further versions of an existing App. Returns their content
    hashes, newest last."""
    hashes: list[str] = []
    async with admin_engine.begin() as conn:
        current = (
            await conn.execute(
                text("SELECT COALESCE(MAX(version), 0) AS v FROM app_versions WHERE app_id = :a"),
                {"a": app_id},
            )
        ).scalar_one()
        for offset in range(1, count + 1):
            digest = uuid.uuid4().hex
            await conn.execute(
                text(
                    "INSERT INTO app_versions (app_id, workspace_id, version, content_hash,"
                    " manifest, entrypoints, status)"
                    " VALUES (:app, :ws, :version, :hash, '{}'::jsonb,"
                    " CAST(:entrypoints AS text[]), :status)"
                ),
                {
                    "app": app_id,
                    "ws": workspace_id,
                    "version": int(current) + offset,
                    "hash": digest,
                    "entrypoints": ["price_order"],
                    "status": status,
                },
            )
            hashes.append(digest)
    return hashes


async def test_the_gc_keeps_the_last_three_versions_of_an_app(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    app_id, _ = await _version(admin_engine, ws, status="ready")
    hashes = await _versions(admin_engine, ws, app_id, 4)
    reaper = FakeReaper()

    await PgAppBuildReconciler(
        engine_role_engine,
        settings=settings(),
        builder=None,
        object_store=InMemoryObjectStore(),
        reaper=reaper,
    ).collect()

    kept = set(reaper.keeps[0][image_repository(ws, app_id)])
    # v3, v4, v5 (the last three of five) plus the App's build cache.
    assert set(hashes[-3:]) <= kept
    assert "buildcache" in kept
    assert hashes[0] not in kept


async def test_a_version_a_flow_still_pins_is_never_collected(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The App node's promise, defended by the GC. `app@1` has to mean the same
    bytes in a year — which is worthless if a sweep deletes the image because
    four newer versions exist."""
    ws = await _workspace(admin_engine)
    app_id, _ = await _version(admin_engine, ws, status="ready")
    async with admin_engine.begin() as conn:
        old_hash = (
            await conn.execute(
                text("SELECT content_hash FROM app_versions WHERE app_id = :a"), {"a": app_id}
            )
        ).scalar_one()
    await _versions(admin_engine, ws, app_id, 5)
    await _flow(admin_engine, ws, app_id=app_id, version=1)
    reaper = FakeReaper()

    await PgAppBuildReconciler(
        engine_role_engine,
        settings=settings(),
        builder=None,
        object_store=InMemoryObjectStore(),
        reaper=reaper,
    ).collect()

    assert old_hash in reaper.keeps[0][image_repository(ws, app_id)]


async def test_a_draft_pin_counts_too(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """An author who pinned v1 last week and has not published yet would
    otherwise come back to a step whose image was collected while they were
    away."""
    ws = await _workspace(admin_engine)
    app_id, _ = await _version(admin_engine, ws, status="ready")
    async with admin_engine.begin() as conn:
        old_hash = (
            await conn.execute(
                text("SELECT content_hash FROM app_versions WHERE app_id = :a"), {"a": app_id}
            )
        ).scalar_one()
    await _versions(admin_engine, ws, app_id, 5)
    await _flow(admin_engine, ws, app_id=app_id, version=1, published=False)
    reaper = FakeReaper()

    await PgAppBuildReconciler(
        engine_role_engine,
        settings=settings(),
        builder=None,
        object_store=InMemoryObjectStore(),
        reaper=reaper,
    ).collect()

    assert old_hash in reaper.keeps[0][image_repository(ws, app_id)]


async def test_a_version_still_building_keeps_its_tag(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """Its image may be mid-push. Collecting a tag the builder is writing is the
    one race this sweep could lose badly."""
    ws = await _workspace(admin_engine)
    app_id, _ = await _version(admin_engine, ws, status="ready")
    await _versions(admin_engine, ws, app_id, 4)
    building = (await _versions(admin_engine, ws, app_id, 1, status="building"))[0]
    reaper = FakeReaper()

    await PgAppBuildReconciler(
        engine_role_engine,
        settings=settings(),
        builder=None,
        object_store=InMemoryObjectStore(),
        reaper=reaper,
    ).collect()

    assert building in reaper.keeps[0][image_repository(ws, app_id)]


async def test_a_deployment_with_no_reaper_collects_nothing(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _version(admin_engine, ws)

    deleted = await PgAppBuildReconciler(
        engine_role_engine,
        settings=settings(),
        builder=None,
        object_store=InMemoryObjectStore(),
        reaper=None,
    ).collect()

    assert deleted == 0
