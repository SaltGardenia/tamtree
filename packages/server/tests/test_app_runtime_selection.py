"""Driver selection: which runtime an App step reaches, and why.

`build_app_runtime` is the one place that answers for App steps. Code steps
and `code_run` are built-in code execution: they always get the app's own
sandbox, which the binding tests at the bottom pin.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.workspace_runtime import GrpcWorkspaceRuntime
from tamtree_plugin_sdk import ToolLimits, ToolResult, ToolSpec
from tamtree_server.apps.runtime import PostgresEndpointResolver
from tamtree_server.platform.settings import Settings
from tamtree_server.tools.runtime_wiring import bind_node_runtimes, build_app_runtime


class FakeSubprocessRuntime:
    name = "subprocess"

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: Any | None = None,
    ) -> ToolResult:
        return ToolResult(ok=True, output={}, error=None, duration_ms=0)


def _settings(**env: str) -> Settings:
    return Settings(**env)  # type: ignore[arg-type]


@pytest.fixture
def mtls(tmp_path: Any) -> dict[str, str]:
    """Edge ⑦ client material. Hosted refuses to boot without it (below), so
    every hosted test carries it — the files' *contents* are never parsed here,
    only read, because what is under test is the wiring and not TLS itself."""
    files = {}
    for name in ("ca", "cert", "key"):
        path = tmp_path / f"{name}.pem"
        path.write_text(f"-----BEGIN {name.upper()}-----\n")
        files[f"TAMTREE_APP_RUNTIME_{name.upper()}_FILE"] = str(path)
    return files


def test_without_an_endpoint_the_subprocess_driver_is_kept() -> None:
    """The default, and the whole self-host story: nothing configured means
    nothing changes."""
    subprocess_runtime = FakeSubprocessRuntime()
    assert build_app_runtime(_settings(), subprocess_runtime) is subprocess_runtime


def test_an_endpoint_selects_the_app_runtime_driver() -> None:
    selected = build_app_runtime(
        _settings(TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051"), FakeSubprocessRuntime()
    )
    assert isinstance(selected, GrpcWorkspaceRuntime)


def test_the_subprocess_driver_is_not_kept_as_a_fallback() -> None:
    """Falling back to a weaker boundary when the stronger one is unreachable is
    what the security design forbids. The selected driver holds no reference to the one it
    replaced, so there is nothing to fall back *to*."""
    subprocess_runtime = FakeSubprocessRuntime()
    selected = build_app_runtime(
        _settings(TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051"), subprocess_runtime
    )
    assert subprocess_runtime not in vars(selected).values()


def test_a_single_endpoint_is_refused_on_hosted_multi_tenant() -> None:
    """One address for every workspace is one pod for every tenant. Hosted
    resolves per workspace, so the single-tenant setting is refused at boot
    rather than quietly ignored — a setting that silently does nothing is how an
    operator comes to believe it did something."""
    with pytest.raises(RuntimeError, match="per-workspace runtime resolution"):
        build_app_runtime(
            _settings(
                TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051",
                TAMTREE_DEPLOYMENT_PROFILE="hosted",
            ),
            FakeSubprocessRuntime(),
        )


async def test_hosted_resolves_per_workspace(app_engine: AsyncEngine, mtls: dict[str, str]) -> None:
    """Batch 3's seam: on hosted the driver is always the App Runtime one, and
    its resolver reads `workspace_runtimes` — one answer per tenant, not one per
    deployment."""
    selected = build_app_runtime(
        _settings(TAMTREE_DEPLOYMENT_PROFILE="hosted", **mtls),
        FakeSubprocessRuntime(),
        db_engine=app_engine,
    )
    assert isinstance(selected, GrpcWorkspaceRuntime)
    assert isinstance(vars(selected)["_resolver"], PostgresEndpointResolver)


async def test_hosted_keeps_no_subprocess_fallback(
    app_engine: AsyncEngine, mtls: dict[str, str]
) -> None:
    """A hosted workspace with no runtime gets a failed step, not a quiet
    downgrade — which is only structurally true if the selected driver never
    holds the driver it replaced."""
    subprocess_runtime = FakeSubprocessRuntime()
    selected = build_app_runtime(
        _settings(TAMTREE_DEPLOYMENT_PROFILE="hosted", **mtls),
        subprocess_runtime,
        db_engine=app_engine,
    )
    assert subprocess_runtime not in vars(selected).values()


def test_hosted_without_a_database_refuses_to_boot(mtls: dict[str, str]) -> None:
    """The resolver *is* the control plane's database. A hosted process that
    cannot reach it cannot answer where a workspace executes, and guessing is
    the only failure that matters here."""
    with pytest.raises(RuntimeError, match="database engine"):
        build_app_runtime(
            _settings(TAMTREE_DEPLOYMENT_PROFILE="hosted", **mtls), FakeSubprocessRuntime()
        )


def test_whitespace_is_not_configuration() -> None:
    subprocess_runtime = FakeSubprocessRuntime()
    settings = _settings(TAMTREE_APP_RUNTIME_ENDPOINT="   ")
    assert build_app_runtime(settings, subprocess_runtime) is subprocess_runtime


# --- edge ⑦'s client identity (mTLS) ------------------------------------------


async def test_hosted_refuses_to_boot_without_mtls_material(app_engine: AsyncEngine) -> None:
    """Dialing a tenant's executor in plaintext is not a degraded mode of this
    design, it is a different one — so a hosted deployment that forgot the
    certificates fails at boot rather than at the first step. The database is
    supplied because its own refusal is checked first, and a test that tripped
    that one would prove nothing about this one."""
    with pytest.raises(RuntimeError, match="requires mTLS"):
        build_app_runtime(
            _settings(TAMTREE_DEPLOYMENT_PROFILE="hosted"),
            FakeSubprocessRuntime(),
            db_engine=app_engine,
        )


def test_a_partial_mtls_configuration_is_an_error_not_a_downgrade(tmp_path: Any) -> None:
    """The failure worth refusing: a mistyped path silently leaving the channel
    unauthenticated. Two of three is a mistake someone made, not a choice."""
    ca = tmp_path / "ca.pem"
    ca.write_text("-----BEGIN CA-----\n")
    with pytest.raises(RuntimeError, match="all three"):
        build_app_runtime(
            _settings(
                TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051",
                TAMTREE_APP_RUNTIME_CA_FILE=str(ca),
            ),
            FakeSubprocessRuntime(),
        )


def test_self_host_without_certificates_is_insecure_and_looks_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Compose profile on a private network has no edge ⑦ to protect. The
    channel is insecure, the resolver carries no credentials, and nothing
    pretends otherwise."""
    selected = build_app_runtime(
        _settings(TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051"), FakeSubprocessRuntime()
    )
    resolver = vars(selected)["_resolver"]
    assert vars(resolver)["_endpoint"].credentials is None


def test_the_configured_material_reaches_the_dialing_end(mtls: dict[str, str]) -> None:
    """Credentials that are built and then not handed to the driver would leave
    a hosted deployment believing it had mTLS while dialing without it."""
    selected = build_app_runtime(
        _settings(TAMTREE_APP_RUNTIME_ENDPOINT="127.0.0.1:50051", **mtls), FakeSubprocessRuntime()
    )
    resolver = vars(selected)["_resolver"]
    assert vars(resolver)["_endpoint"].credentials is not None


# --- the decision reaching the nodes that execute on it -----------------------


def test_code_gets_the_sandbox_and_app_gets_the_app_runtime() -> None:
    """Code execution is built in and never depends on the App Runtime: the
    Code node is bound to the sandbox, the App node to the App driver. Bound at
    all, because the nodes are instances built at import, and a node left on
    its private sandbox would miss the package cache attached to the
    registry's tool singleton."""
    registry = PluginRegistry()
    registry.discover()
    sandbox, app = FakeSubprocessRuntime(), FakeSubprocessRuntime()
    bind_node_runtimes(registry, code_runtime=sandbox, app_runtime=app)
    assert vars(registry.nodes()["tamtree.code"])["_runtime"] is sandbox
    assert vars(registry.nodes()["tamtree.app"])["_runtime"] is app


def test_binding_tolerates_a_registry_without_the_node_plugin() -> None:
    """The zero-plugin kernel boot registers no nodes at all. Binding is
    a hand-over, not a requirement, so it finds nothing and says nothing."""
    bind_node_runtimes(
        PluginRegistry(), code_runtime=FakeSubprocessRuntime(), app_runtime=FakeSubprocessRuntime()
    )
