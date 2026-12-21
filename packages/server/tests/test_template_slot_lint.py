"""Packaged resources reference external MCP servers / knowledge bases only
by `requires` slot name; a raw endpoint URL in an MCP/KB field is refused."""

import pytest
from tamtree_kernel import (
    ResourceEnvelope,
    ResourceMeta,
    TemplateManifest,
    TemplateMeta,
    TemplateSpec,
)
from tamtree_server.templates.package_io import (
    TemplateError,
    TemplatePackage,
    lint_external_slot_refs,
)


def _package(spec: dict[str, object]) -> TemplatePackage:
    return TemplatePackage(
        manifest=TemplateManifest(metadata=TemplateMeta(name="acme"), spec=TemplateSpec()),
        resources=[
            (
                "flow.yaml",
                ResourceEnvelope(kind="Flow", metadata=ResourceMeta(name="triage"), spec=spec),
            )
        ],
    )


def test_raw_mcp_url_in_resource_refused() -> None:
    package = _package({"nodes": [{"mcp_server": "https://crm.acme.example/mcp"}]})
    with pytest.raises(TemplateError, match="slot") as exc:
        lint_external_slot_refs(package)
    assert exc.value.code == "external_ref_not_a_slot"


def test_raw_knowledge_url_in_resource_refused() -> None:
    package = _package({"agent": {"knowledge_base": "https://docs.acme.example"}})
    with pytest.raises(TemplateError, match="declare it under"):
        lint_external_slot_refs(package)


def test_slot_name_reference_passes() -> None:
    # A slot-name reference (not a URL) under an MCP/KB key is fine.
    package = _package(
        {"nodes": [{"mcp_server": "crm"}], "agent": {"knowledge_base": "product-docs"}}
    )
    lint_external_slot_refs(package)  # does not raise


def test_url_outside_mcp_kb_field_passes() -> None:
    # A legitimate URL param (e.g. an HTTP node) is not an MCP/KB binding.
    package = _package({"nodes": [{"url": "https://api.acme.example/webhook"}]})
    lint_external_slot_refs(package)  # does not raise
