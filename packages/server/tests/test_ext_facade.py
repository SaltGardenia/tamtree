"""The extension facade (`tamtree_server.ext`): every promised name resolves,
re-exports are the originals, and the version is a plain semver."""

import importlib
import re

import pytest
from tamtree_server import ext
from tamtree_server.audit import writer as audit
from tamtree_server.auth import authz
from tamtree_server.auth import session as auth
from tamtree_server.db import tenant
from tamtree_server.ext import api as ext_api
from tamtree_server.ext import audit as ext_audit
from tamtree_server.ext import auth as ext_auth
from tamtree_server.ext import db as ext_db
from tamtree_server.ext import egress as ext_egress
from tamtree_server.ext import telemetry as ext_telemetry
from tamtree_server.ext import temporal as ext_temporal
from tamtree_server.platform import deps, telemetry
from tamtree_server.v1 import api as v1

MODULES = ("api", "audit", "auth", "db", "egress", "telemetry", "temporal")


def test_ext_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", ext.EXT_VERSION)


@pytest.mark.parametrize("name", MODULES)
def test_every_promised_name_resolves(name: str) -> None:
    module = importlib.import_module(f"tamtree_server.ext.{name}")
    assert module.__all__ == sorted(module.__all__)
    for exported in module.__all__:
        assert getattr(module, exported) is not None, f"ext.{name}.{exported}"


def test_the_facade_lists_its_modules() -> None:
    assert ext.__doc__ is not None
    for name in MODULES:
        assert f"ext.{name}" in ext.__doc__


def test_reexports_are_the_originals() -> None:
    assert ext_auth.require_workspace is auth.require_workspace
    assert ext_auth.Authz is authz.Authz
    assert ext_auth.AuthzDep is authz.AuthzDep
    assert ext_auth.ResourceRef is authz.ResourceRef
    assert ext_db.workspace_tx is deps.workspace_tx
    assert ext_db.V1Deps is deps.V1Deps
    assert ext_db.set_tenant is tenant.set_tenant
    assert ext_audit.record_audit is audit.record_audit
    assert ext_api.V1AuthDep is v1.V1AuthDep
    assert ext_api.V1AuthzDep is v1.V1AuthzDep
    assert ext_api.ApiError is v1.ApiError
    for name in ext_telemetry.__all__:
        assert getattr(ext_telemetry, name) is getattr(telemetry, name)


def test_tenant_table_sql_matches_the_core_policy() -> None:
    statements = ext_db.tenant_table_sql("x_things", api="SELECT, INSERT", workers="")
    assert statements == [
        "ALTER TABLE x_things ENABLE ROW LEVEL SECURITY",
        "ALTER TABLE x_things FORCE ROW LEVEL SECURITY",
        "CREATE POLICY tenant_isolation ON x_things USING "
        "(workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::uuid)",
        "GRANT SELECT, INSERT ON x_things TO tamtree_app",
    ]
    assert ext_db.tenant_table_sql("x_things")[-1] == (
        "GRANT SELECT ON x_things TO tamtree_engine, tamtree_ai"
    )


@pytest.mark.parametrize("table", ["x things", "x;drop", "X_Things", "", "public.x"])
def test_tenant_table_sql_refuses_anything_but_a_plain_name(table: str) -> None:
    with pytest.raises(ValueError, match="plain table name"):
        ext_db.tenant_table_sql(table)


def test_tenant_table_sql_refuses_an_unknown_privilege() -> None:
    with pytest.raises(ValueError, match="privilege list"):
        ext_db.tenant_table_sql("x_things", api="ALL")


def test_system_client_reads_the_deps() -> None:
    class _Deps:
        temporal_system = None

    assert ext_temporal.system_client(_Deps()) is None  # type: ignore[arg-type]


def test_egress_answers_from_the_operator_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    monkeypatch.delenv("TAMTREE_EGRESS_BLOCK_PRIVATE", raising=False)
    assert ext_egress.https_required() is True
    assert ext_egress.block_private() is True
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "0")
    assert ext_egress.block_private() is False


def test_emit_test_span_without_a_tracer_emits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry, "_TRACER", None)
    assert ext_telemetry.emit_test_span("ws") is False
