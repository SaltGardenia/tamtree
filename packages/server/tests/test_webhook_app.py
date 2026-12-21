"""The webhook role is its own app, and discovers plugins only for.

`test_import_budget` proves what the role does not load; these pin the two
decisions that make that safe: the registry is discovered only when the traces
exporter is a plugin's, and then only the telemetry-exporter family.
"""

import pytest
from tamtree_plugin_sdk import GROUP_TELEMETRY_EXPORTERS
from tamtree_server.platform.settings import Settings
from tamtree_server.plugins import boot as plugin_boot
from tamtree_server.plugins.boot import build_registry
from tamtree_server.webhooks.app import _telemetry_registry, create_webhook_app


@pytest.mark.parametrize("exporter", ["", "none", "console", "otlp", " OTLP "])
def test_a_built_in_exporter_needs_no_registry(
    monkeypatch: pytest.MonkeyPatch, exporter: str
) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", exporter)
    assert _telemetry_registry(Settings()) is None


def test_a_plugin_exporter_discovers_only_the_exporters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OTEL_TRACES_EXPORTER", "some_vendor")
    asked: list[frozenset[str] | None] = []

    def _record(settings: Settings, **kwargs: object) -> object:
        asked.append(kwargs.get("groups"))  # type: ignore[arg-type]
        return object()

    monkeypatch.setattr(plugin_boot, "build_registry", _record)
    assert _telemetry_registry(Settings()) is not None
    assert asked == [frozenset({GROUP_TELEMETRY_EXPORTERS})]


def test_a_grouped_discovery_loads_no_other_family() -> None:
    registry = build_registry(Settings(), groups=frozenset({GROUP_TELEMETRY_EXPORTERS}))
    assert registry.nodes() == {}
    assert registry.tools() == {}
    assert registry.vector_stores() == {}


def test_the_webhook_app_serves_only_the_ingress() -> None:
    # The OpenAPI paths, not `app.routes`: an included router is one entry there.
    paths = set(create_webhook_app().openapi()["paths"])
    assert "/api/health" in paths
    assert {"/webhook/{path}", "/webhook/test/{token}", "/webhook/resume/{token}"} <= paths
    assert not any(path.startswith("/v1") for path in paths)
    assert not any(path.startswith("/api/flows") for path in paths)
