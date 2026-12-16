"""`tamtree app-runtime register` — the operator's way to name a runtime pod
this control plane did not install (external-runtime).

The shape it serves has been documented since batch 3 and unreachable until
now: with no chart configured the reconciler derives no address, parks the row
at `provisioning` saying none is registered, and nothing could write one. The
assertions that matter are the two refusals — a deployment that *does* install
charts, where a registered address would silently shadow the pod being rolled,
and a workspace that never asked for a runtime at all — plus the status reset,
which is what stops admission dispatching to an address nobody has probed.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.cli import main
from tamtree_server.cli.admin import _normalise_runtime_endpoint


async def _cli(argv: list[str]) -> int:
    """`main` owns its event loop, so it runs on a thread as a shell would."""
    return await asyncio.to_thread(main, argv)


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _runtime(admin_engine: AsyncEngine, workspace_id: str, status: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspace_runtimes (workspace_id, status) VALUES (:ws, :status)"),
            {"ws": workspace_id, "status": status},
        )


async def _row(admin_engine: AsyncEngine, workspace_id: str) -> tuple[str, str | None, str | None]:
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, endpoint, status_reason FROM workspace_runtimes"
                    " WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).one()
    return str(row.status), row.endpoint, row.status_reason


@pytest.fixture
def operator_env(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI writes through the owner URL, and this deployment installs no
    chart — which is the whole precondition of the command."""
    monkeypatch.setenv("TAMTREE_DATABASE_URL", migrated_db)
    monkeypatch.delenv("TAMTREE_APP_RUNTIME_CHART", raising=False)


async def test_register_points_a_stuck_row_at_a_pod_and_unprobes_it(
    operator_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws, "provisioning")

    code = await _cli(
        ["app-runtime", "register", "--workspace", ws, "--endpoint", "runtime.internal:8443"]
    )

    assert code == 0
    status, endpoint, reason = await _row(admin_engine, ws)
    assert endpoint == "dns:///runtime.internal:8443"
    # Back to `requested`, not left where it was: admission reads `status`, and
    # an address nobody has asked `Health` yet is not one to dispatch to.
    assert status == "requested"
    assert reason is None
    assert "the next reconcile probes it" in capsys.readouterr().out


async def test_register_is_refused_where_the_deployment_provisions_its_own(
    operator_env: None, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chart deployment derives its own address, and `_converge` prefers the
    row's — so a registered one would shadow the pod helm goes on rolling."""
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws, "provisioning")
    monkeypatch.setenv("TAMTREE_APP_RUNTIME_CHART", "deploy/charts/workspace-runtime")

    with pytest.raises(SystemExit) as raised:
        await _cli(
            ["app-runtime", "register", "--workspace", ws, "--endpoint", "runtime.internal:8443"]
        )

    assert "provisions App Runtimes" in str(raised.value)
    assert (await _row(admin_engine, ws))[1] is None


async def test_register_will_not_invent_a_runtime_nobody_asked_for(
    operator_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    """The row is a tenant's ask and the entitlement gate is on that route.
    Creating one here would be a plan change made from a shell."""
    ws = await _workspace(admin_engine)

    code = await _cli(
        ["app-runtime", "register", "--workspace", ws, "--endpoint", "runtime.internal:8443"]
    )

    assert code == 1
    assert "has no App Runtime row" in capsys.readouterr().err


async def test_register_will_not_resurrect_a_runtime_being_given_back(
    operator_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = await _workspace(admin_engine)
    await _runtime(admin_engine, ws, "deprovisioning")

    code = await _cli(
        ["app-runtime", "register", "--workspace", ws, "--endpoint", "runtime.internal:8443"]
    )

    assert code == 1
    assert "giving its App Runtime back" in capsys.readouterr().err
    assert (await _row(admin_engine, ws))[0] == "deprovisioning"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("runtime.internal:8443", "dns:///runtime.internal:8443"),
        ("  runtime.internal:8443  ", "dns:///runtime.internal:8443"),
        # An operator who has already chosen a resolver keeps it.
        ("unix:///var/run/agent.sock", "unix:///var/run/agent.sock"),
        (
            "dns:///runtime.tenants.svc.cluster.local:8443",
            "dns:///runtime.tenants.svc.cluster.local:8443",
        ),
    ],
)
def test_an_endpoint_becomes_a_grpc_target(given: str, expected: str) -> None:
    assert _normalise_runtime_endpoint(given) == expected


@pytest.mark.parametrize(
    ("given", "complaint"),
    [
        # The mistake every operator makes first, because everything else they
        # configure takes a URL.
        ("https://runtime.internal:8443", "is a URL"),
        ("runtime.internal", "names no port"),
        ("   ", "is empty"),
    ],
)
def test_an_endpoint_that_is_not_a_grpc_target_is_refused(given: str, complaint: str) -> None:
    with pytest.raises(SystemExit) as raised:
        _normalise_runtime_endpoint(given)
    assert complaint in str(raised.value)
