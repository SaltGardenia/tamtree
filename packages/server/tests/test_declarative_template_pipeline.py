"""A `KnowledgeSource` travels through the template pipeline.

The slot lint, the secret scan, and the two rules that meet awkwardly in
this resource: its `operation.url` *is* a literal endpoint (it is the dependency
declaration, not a reference to one), while a literal token in `operation.headers`
is exactly the authoring mistake the secret scan exists to catch.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import (
    PluginRegistry,
    ResourceEnvelope,
    ResourceMeta,
    TemplateManifest,
    TemplateMeta,
    TemplateSpec,
)
from tamtree_server.declarative_extensions import declarative_source_specs
from tamtree_server.templates.install import install_template_package
from tamtree_server.templates.package_io import (
    TemplateError,
    TemplatePackage,
    lint_external_slot_refs,
    scan_package_for_secrets,
)

_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject", "body"]},
}


def _package(spec: dict[str, Any], kind: str = "KnowledgeSource") -> TemplatePackage:
    return TemplatePackage(
        manifest=TemplateManifest(metadata=TemplateMeta(name="acme"), spec=TemplateSpec()),
        resources=[
            (
                "knowledge-sources/acme-tickets.yaml",
                ResourceEnvelope(
                    kind=kind,  # type: ignore[arg-type]
                    metadata=ResourceMeta(name="acme-tickets"),
                    spec=spec,
                ),
            )
        ],
    )


# -- The slot lint ----------------------------------------------------------


def test_a_declarative_sources_own_endpoint_passes_the_slot_lint() -> None:
    """The ban on raw endpoints applies to a resource *referencing* a
    dependency by slot, not to the dependency's own declaration. Get this
    backwards and every declarative source fails validation."""
    lint_external_slot_refs(_package(_SPEC))


def test_a_knowledge_source_may_still_not_embed_an_mcp_endpoint() -> None:
    """Only the `operation` subtree is exempt — the rest is linted as normal."""
    spec = {**_SPEC, "mcp_server": "https://mcp.acme.example"}
    with pytest.raises(TemplateError) as excinfo:
        lint_external_slot_refs(_package(spec))
    assert excinfo.value.code == "external_ref_not_a_slot"


def test_the_exemption_does_not_leak_to_other_kinds() -> None:
    """A Flow with an `operation.url` gets no such pass."""
    spec = {"operation": {"knowledge_url": "https://kb.acme.example"}}
    with pytest.raises(TemplateError):
        lint_external_slot_refs(_package(spec, kind="Flow"))


# -- the secret scan -----------------------------------------------------------


def test_a_credential_placeholder_passes_the_secret_scan() -> None:
    """`{credential.*}` is the correct way to author auth — it must not read as
    secret material, or the right answer would be unshippable."""
    spec = {
        **_SPEC,
        "operation": {**_SPEC["operation"], "headers": {"X-Key": "{credential.api_key}"}},
    }
    scan_package_for_secrets(_package(spec))


def test_a_literal_token_in_operation_headers_is_caught() -> None:
    """The obvious authoring mistake: pasting the working token into the spec."""
    spec = {
        **_SPEC,
        "operation": {
            **_SPEC["operation"],
            "headers": {"Authorization": "Bearer sk-live-Xy8Qw3rTn0PbV6mLz1KdE7aJhU4sGf2C"},
        },
    }
    with pytest.raises(TemplateError) as excinfo:
        scan_package_for_secrets(_package(spec))
    assert excinfo.value.code == "secret_material_found"


def test_an_aws_key_in_a_query_value_is_caught_too() -> None:
    spec = {
        **_SPEC,
        "operation": {**_SPEC["operation"], "query": {"key": "AKIAIOSFODNN7EXAMPLE"}},
    }
    with pytest.raises(TemplateError):
        scan_package_for_secrets(_package(spec))


# -- The upgrade path -----------------------------------------------


async def _workspace(engine: AsyncEngine, label: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": label, "slug": f"{label}-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _install(engine: AsyncEngine, workspace_id: str, spec: dict[str, Any]) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await install_template_package(
            conn,
            workspace_id,
            PluginRegistry(),
            _package(spec),
            credential_map={},
            model_map={},
        )


@pytest.mark.asyncio
async def test_reinstalling_a_changed_package_at_the_same_version_is_refused(
    app_engine: AsyncEngine,
) -> None:
    """Re-import over an installed extension is the case versions exist for: the
    publisher learns their package changed behaviour before the consumer does."""
    workspace_id = await _workspace(app_engine, "tplver")
    await _install(app_engine, workspace_id, _SPEC)

    changed = {**_SPEC, "operation": {**_SPEC["operation"], "url": "https://api.acme.example/v3"}}
    with pytest.raises(TemplateError) as excinfo:
        await _install(app_engine, workspace_id, changed)
    assert excinfo.value.code == "spec_version_not_bumped"
    assert "acme-tickets" in excinfo.value.message


@pytest.mark.asyncio
async def test_reinstalling_a_bumped_package_upgrades_in_place(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _workspace(app_engine, "tplbump")
    await _install(app_engine, workspace_id, _SPEC)
    await _install(app_engine, workspace_id, {**_SPEC, "display_name": "Acme v2", "version": 2})

    specs = await declarative_source_specs(app_engine, workspace_id)
    assert specs["acme-tickets"].version == 2
    assert specs["acme-tickets"].display_name == "Acme v2"


# -- A `Node` travels the same pipeline ------------------------------------

_NODE_SPEC: dict[str, Any] = {
    "kind": "custom.acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
}

_FLOW_USING_THE_NODE: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {
            "id": "tickets",
            "type": "custom.acme-tickets",
            "position": [0.0, 0.0],
            "params": {"project": "atlas"},
        }
    ],
    "connections": [],
    "nodes_in_order": ["tickets"],
}


def _node_and_flow_package() -> TemplatePackage:
    """A package that installs a node *and* a flow that steps through it.

    The interesting case: both land in one transaction, so the flow's validation
    has to see a node the same import is introducing."""
    return TemplatePackage(
        manifest=TemplateManifest(metadata=TemplateMeta(name="acme"), spec=TemplateSpec()),
        resources=[
            (
                "nodes/acme-tickets.yaml",
                ResourceEnvelope(
                    kind="Node",
                    metadata=ResourceMeta(name="acme-tickets"),
                    # No credential slot: binding one is the credential-mapping
                    # machinery's job and is covered elsewhere; what this package
                    # is here to prove is that the *node type* resolves.
                    spec={
                        **_NODE_SPEC,
                        "credentials": [],
                        "operation": {
                            "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
                            "response": {"record_path": "data.items"},
                        },
                    },
                ),
            ),
            (
                "flows/ticket-sync.yaml",
                ResourceEnvelope(
                    kind="Flow",
                    metadata=ResourceMeta(name="ticket-sync"),
                    spec=_FLOW_USING_THE_NODE,
                ),
            ),
        ],
    )


def test_a_declarative_nodes_own_endpoint_passes_the_slot_lint() -> None:
    """Same exemption as a knowledge source's, for the same reason: the
    operation's URL *is* the dependency declaration."""
    lint_external_slot_refs(_package(_NODE_SPEC, kind="Node"))
    scan_package_for_secrets(_package(_NODE_SPEC, kind="Node"))


@pytest.mark.asyncio
async def test_a_package_installs_a_node_and_a_flow_that_uses_it(
    app_engine: AsyncEngine,
) -> None:
    from tamtree_server.declarative_extensions import declarative_node_specs

    workspace_id = await _workspace(app_engine, "tplnode")
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        result = await install_template_package(
            conn,
            workspace_id,
            PluginRegistry(),
            _node_and_flow_package(),
            credential_map={},
            model_map={},
        )

    assert "acme-tickets" in result.nodes
    assert "ticket-sync" in result.flows
    specs = await declarative_node_specs(app_engine, workspace_id)
    assert specs["custom.acme-tickets"].display_name == "Acme Tickets"


@pytest.mark.asyncio
async def test_a_flow_naming_a_node_nobody_installs_is_refused(
    app_engine: AsyncEngine,
) -> None:
    """The overlay widens the catalog; it does not make it permissive."""
    from tamtree_server.v1 import ApiError

    workspace_id = await _workspace(app_engine, "tplnodemissing")
    package = TemplatePackage(
        manifest=TemplateManifest(metadata=TemplateMeta(name="acme"), spec=TemplateSpec()),
        resources=[
            (
                "flows/ticket-sync.yaml",
                ResourceEnvelope(
                    kind="Flow",
                    metadata=ResourceMeta(name="ticket-sync"),
                    spec=_FLOW_USING_THE_NODE,
                ),
            )
        ],
    )
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        with pytest.raises(ApiError):
            await install_template_package(
                conn, workspace_id, PluginRegistry(), package, credential_map={}, model_map={}
            )
