"""The `workspace_span_router` hook decides whether a workspace's spans go
anywhere beyond the operator's pipeline. Step 1 changes no behaviour: the
community default adds nothing, and a router's processors sit beside the
operator's without changing what the operator's exporter receives."""

from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from tamtree_kernel import PluginRegistry
from tamtree_kernel.defaults import NoWorkspaceSpanRouter
from tamtree_kernel.defaults import register as register_defaults
from tamtree_kernel.registry import _Registrar
from tamtree_server.platform import telemetry

WS = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def clean_telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("_TRACER", "_RECORDER", "_PROVIDER", "_WORKSPACE_ROUTER"):
        monkeypatch.setattr(telemetry, name, None)
    monkeypatch.delenv("TAMTREE_OTEL_CONTENT", raising=False)
    yield


class _FakeRouter:
    def __init__(self, processor: Any, *, content: bool) -> None:
        self._processor = processor
        self._content = content

    def span_processors(self) -> list[Any]:
        return [self._processor]

    def wants_content(self, workspace_id: str) -> bool:
        return self._content and workspace_id == WS


def _operator_pipeline() -> tuple[TracerProvider, InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    telemetry._PROVIDER = provider
    telemetry._TRACER = provider.get_tracer("tamtree.runs.test")
    return provider, exporter


def _emit(name: str) -> None:
    span = telemetry._TRACER.start_span(name, attributes={"tamtree.workspace_id": WS})
    span.end()


def test_the_kernel_registers_the_community_router_by_default() -> None:
    registry = PluginRegistry()
    register_defaults(_Registrar(registry, plugin="tamtree-kernel"))
    assert isinstance(registry.workspace_span_router(), NoWorkspaceSpanRouter)


@pytest.mark.usefixtures("clean_telemetry")
def test_the_default_router_adds_no_processor_and_wants_no_content() -> None:
    telemetry.install_workspace_span_router(NoWorkspaceSpanRouter())
    assert telemetry._PROVIDER is None
    assert telemetry._TRACER is None
    assert telemetry._WORKSPACE_ROUTER is None
    assert telemetry.content_wanted(WS) is False


@pytest.mark.usefixtures("clean_telemetry")
def test_no_router_at_all_is_the_same_as_the_default() -> None:
    telemetry.install_workspace_span_router(None)
    assert telemetry._PROVIDER is None
    assert telemetry.content_wanted(WS) is False


@pytest.mark.usefixtures("clean_telemetry")
def test_a_routers_processor_sees_spans_beside_an_unchanged_operator_pipeline() -> None:
    _, operator = _operator_pipeline()
    _emit("before")
    before = [(s.name, dict(s.attributes or {})) for s in operator.get_finished_spans()]
    operator.clear()

    workspace = InMemorySpanExporter()
    telemetry.install_workspace_span_router(
        _FakeRouter(SimpleSpanProcessor(workspace), content=False)
    )
    _emit("before")

    after = [(s.name, dict(s.attributes or {})) for s in operator.get_finished_spans()]
    assert after == before
    assert [s.name for s in workspace.get_finished_spans()] == ["before"]


@pytest.mark.usefixtures("clean_telemetry")
def test_content_is_asked_of_the_installed_router() -> None:
    _operator_pipeline()
    assert telemetry.content_wanted(WS) is False
    telemetry.install_workspace_span_router(
        _FakeRouter(SimpleSpanProcessor(InMemorySpanExporter()), content=True)
    )
    assert telemetry.content_wanted(WS) is True
    assert telemetry.content_wanted("another-workspace") is False


@pytest.mark.usefixtures("clean_telemetry")
def test_a_second_install_does_not_stack_processors() -> None:
    _operator_pipeline()
    first, second = InMemorySpanExporter(), InMemorySpanExporter()
    telemetry.install_workspace_span_router(_FakeRouter(SimpleSpanProcessor(first), content=False))
    telemetry.install_workspace_span_router(_FakeRouter(SimpleSpanProcessor(second), content=False))
    _emit("once")
    assert len(first.get_finished_spans()) == 1
    assert second.get_finished_spans() == ()
