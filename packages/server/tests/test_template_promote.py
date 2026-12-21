"""workflow-promote — moving a tested workflow to another workspace and
updating it there.

The headline assertion is the update: a second promote-mode import of a
workflow lands as a **new draft on the same flow** (same id, so its triggers,
webhook URL and run history stay), where a plain import still adds a copy.
Around it: export takes the published version by default, provenance is
stamped and recorded, carried assets and eval gates arrive wired up, a
missing App is refused by name, and remembered bindings never pre-fill a
target that no longer exists.
"""

import base64
import hashlib
import io
import json
import uuid
import zipfile
from collections.abc import AsyncIterator
from typing import Any, cast
from urllib.parse import unquote

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry, TemplateManifest
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.templates.package_io import TemplateError, parse_package_zip
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}


class FakeSystemClient:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"id": id, "arg": arg, "task_queue": task_queue})
        return object()


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="promote-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Promoter",
            "email": f"promote-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    yield client
    await client.aclose()


# -- building blocks -------------------------------------------------------------


def _definition(*extra_nodes: dict[str, Any], note: str = "") -> dict[str, Any]:
    nodes = [
        {
            "id": "start",
            "type": "tamtree.manual_trigger",
            "position": [0.0, 0.0],
            "params": {},
            **({"note": note} if note else {}),
        },
        *extra_nodes,
    ]
    return {
        "api_version": "tamtree.dev/v1",
        "flow_type": "pipeline",
        "nodes": nodes,
        "connections": [],
        "nodes_in_order": [node["id"] for node in nodes],
    }


def _resource(kind: str, name: str, spec: dict[str, Any], display: str | None = None) -> str:
    metadata: dict[str, Any] = {"name": name}
    if display is not None:
        metadata["display_name"] = display
    return yaml.safe_dump(
        {"apiVersion": "tamtree.dev/v1", "kind": kind, "metadata": metadata, "spec": spec}
    )


def _package(
    resources: dict[str, str],
    *,
    source_flow_id: str | None = None,
    requires: dict[str, Any] | None = None,
    files: dict[str, bytes] | None = None,
    flow: dict[str, Any] | None = None,
) -> str:
    """A package whose root flow is `entry` ("Support triage"), optionally
    stamped with `metadata.source` the way Export stamps it."""
    resources = {
        "flows/entry.yaml": _resource("Flow", "entry", flow or _definition(), "Support triage"),
        **resources,
    }
    metadata: dict[str, Any] = {"name": "entry", "version": "1.0.0"}
    if source_flow_id is not None:
        metadata["source"] = {
            "instance": "http://local.test",
            "flow_id": source_flow_id,
            "version": 3,
            "content_sha": "0" * 64,
        }
    manifest = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Template",
            "metadata": metadata,
            "spec": {"requires": requires or {}, "resources": sorted(resources)},
        }
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("template.yaml", manifest)
        for path, content in resources.items():
            archive.writestr(path, content)
        for path, data in (files or {}).items():
            archive.writestr(path, data)
    return base64.b64encode(buffer.getvalue()).decode()


async def _inspect(api: httpx.AsyncClient, package: str, mode: str = "promote") -> dict[str, Any]:
    resp = await api.post(
        "/api/templates/inspect", json={"data_base64": package, "mode": mode}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json())


async def _import(
    api: httpx.AsyncClient, package: str, mode: str = "promote", **body: Any
) -> httpx.Response:
    return await api.post(
        "/api/templates/import",
        json={"data_base64": package, "mode": mode, **body},
        headers=CSRF,
    )


async def _flow(api: httpx.AsyncClient, flow_id: str) -> dict[str, Any]:
    resp = await api.get(f"/api/flows/{flow_id}")
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json())


async def _flow_count(api: httpx.AsyncClient) -> int:
    resp = await api.get("/api/flows")
    assert resp.status_code == 200, resp.text
    return len(resp.json()["items"])


# -- export ----------------------------------------------------------


async def _create_flow(api: httpx.AsyncClient, name: str, note: str) -> str:
    resp = await api.post(
        "/api/flows",
        json={"name": name, "definition": _definition(note=note)},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return cast(str, resp.json()["id"])


def _exported_flow(zip_bytes: bytes) -> tuple[TemplateManifest, dict[str, Any]]:
    package = parse_package_zip(zip_bytes)
    flow = next(
        r for r in package.by_kind("Flow") if r.metadata.name == package.manifest.metadata.name
    )
    return package.manifest, flow.spec


async def test_export_takes_the_published_version_not_a_later_draft(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _create_flow(api, "Promote me", note="tested")
    resp = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert resp.status_code == 200, resp.text
    resp = await api.put(
        f"/api/flows/{flow_id}",
        json={"definition": _definition(note="half-finished edit")},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text

    resp = await api.get(f"/api/flows/{flow_id}/export")
    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Tamtree-Export-Version"] == "1"
    assert json.loads(unquote(resp.headers["X-Tamtree-Export-Warnings"])) == []
    manifest, spec = _exported_flow(resp.content)
    assert spec["nodes"][0].get("note") == "tested"
    source = manifest.metadata.source
    assert source is not None
    assert (source.flow_id, source.version) == (flow_id, 1)
    assert manifest.metadata.version == "1.0.0"

    # The draft is still one query parameter away.
    resp = await api.get(f"/api/flows/{flow_id}/export?version=draft")
    _, draft_spec = _exported_flow(resp.content)
    assert draft_spec["nodes"][0].get("note") == "half-finished edit"
    assert resp.headers["X-Tamtree-Export-Version"] == "draft"


async def test_export_of_an_unpublished_flow_falls_back_to_the_draft_and_says_so(
    api: httpx.AsyncClient,
) -> None:
    flow_id = await _create_flow(api, "Never published", note="draft only")
    resp = await api.get(f"/api/flows/{flow_id}/export")
    assert resp.status_code == 200, resp.text
    assert resp.headers["X-Tamtree-Export-Version"] == "draft"
    warnings = json.loads(unquote(resp.headers["X-Tamtree-Export-Warnings"]))
    assert len(warnings) == 1 and "never been published" in warnings[0]


async def test_export_of_a_missing_version_is_not_found(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, "One version", note="v1")
    resp = await api.get(f"/api/flows/{flow_id}/export?version=9")
    assert resp.status_code == 404, resp.text
    resp = await api.get(f"/api/flows/{flow_id}/export?version=latest")
    assert resp.status_code == 422, resp.text


# -- promote import ---------------------------------------------


async def test_second_promote_import_updates_the_same_flow_with_a_new_draft(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    source = str(uuid.uuid4())
    first = await _import(api, _package({}, source_flow_id=source))
    assert first.status_code == 201, first.text
    flow_id = first.json()["flows"]["entry"]
    assert first.json()["updated"] == []

    # Renamed in production since — provenance still finds it.
    resp = await api.put(f"/api/flows/{flow_id}", json={"name": "Triage (prod)"}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    before = await _flow_count(api)

    second_package = _package({}, source_flow_id=source, flow=_definition(note="v2"))
    report = await _inspect(api, second_package)
    [collision] = report["collisions"]
    assert collision["kind"] == "flow"
    assert collision["match"] == "provenance"
    assert collision["update"] is True
    assert collision["existing_id"] == flow_id

    second = await _import(api, second_package)
    assert second.status_code == 201, second.text
    assert second.json()["flows"]["entry"] == flow_id
    assert second.json()["updated"] == ["Flow:entry"]
    assert await _flow_count(api) == before
    flow = await _flow(api, flow_id)
    assert flow["name"] == "Triage (prod)"
    assert flow["definition"]["nodes"][0].get("note") == "v2"

    async with admin_engine.connect() as conn:
        disposition = (
            await conn.execute(
                text(
                    "SELECT r.disposition FROM template_install_resources r"
                    " WHERE r.install_id = :id AND r.kind = 'Flow'"
                ),
                {"id": second.json()["install_id"]},
            )
        ).scalar_one()
        recorded = (
            await conn.execute(
                text("SELECT source_flow_id FROM template_installs WHERE id = :id"),
                {"id": second.json()["install_id"]},
            )
        ).scalar_one()
        # Draft history: the replaced draft is kept (baseline), then the import.
        revisions = (
            await conn.execute(
                text(
                    "SELECT source, definition FROM flow_draft_revisions"
                    " WHERE flow_id = :id ORDER BY id"
                ),
                {"id": flow_id},
            )
        ).all()
    assert disposition == "updated"
    assert recorded == source
    assert [r.source for r in revisions] == ["baseline", "import"]
    assert revisions[1].definition["nodes"][0].get("note") == "v2"


async def test_promote_falls_back_to_the_flow_name(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, "Support triage", note="hand-built")
    package = _package({}, source_flow_id=str(uuid.uuid4()))
    [collision] = (await _inspect(api, package))["collisions"]
    assert (collision["match"], collision["existing_id"]) == ("exact", flow_id)
    resp = await _import(api, package)
    assert resp.status_code == 201, resp.text
    assert resp.json()["flows"]["entry"] == flow_id


async def test_plain_import_still_adds_a_copy(api: httpx.AsyncClient) -> None:
    source = str(uuid.uuid4())
    first = await _import(api, _package({}, source_flow_id=source))
    assert first.status_code == 201, first.text
    assert (await _inspect(api, _package({}, source_flow_id=source), mode="install"))[
        "collisions"
    ] == []
    second = await _import(api, _package({}, source_flow_id=source), mode="install")
    assert second.status_code == 201, second.text
    assert second.json()["flows"]["entry"] != first.json()["flows"]["entry"]


async def test_update_is_refused_outside_promote_mode(api: httpx.AsyncClient) -> None:
    await _create_flow(api, "Support triage", note="x")
    resp = await _import(
        api,
        _package({}),
        mode="install",
        dispositions={"flow:entry": {"action": "update"}},
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "disposition_invalid"


async def test_promote_can_still_install_a_copy(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, "Support triage", note="keep me")
    resp = await _import(
        api,
        _package({}, source_flow_id=str(uuid.uuid4())),
        dispositions={"flow:entry": {"action": "rename", "name": "Support triage (staging)"}},
    )
    assert resp.status_code == 201, resp.text
    copy_id = resp.json()["flows"]["entry"]
    assert copy_id != flow_id
    assert (await _flow(api, copy_id))["name"] == "Support triage (staging)"
    assert (await _flow(api, flow_id))["definition"]["nodes"][0].get("note") == "keep me"


async def test_dependent_agent_from_the_last_promotion_gets_a_new_version(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    source = str(uuid.uuid4())

    def package(instructions: str) -> str:
        return _package(
            {
                "agents/helper.yaml": _resource(
                    "Agent", "helper", {"instructions": instructions}, "Helper"
                )
            },
            source_flow_id=source,
        )

    first = await _import(api, package("v1 instructions"))
    assert first.status_code == 201, first.text
    agent_id = first.json()["agents"]["helper"]
    second = await _import(api, package("v2 instructions"))
    assert second.status_code == 201, second.text
    assert second.json()["agents"]["helper"] == agent_id
    assert "Agent:helper" in second.json()["updated"]
    async with admin_engine.connect() as conn:
        versions = (
            await conn.execute(
                text("SELECT max(version) FROM agent_versions WHERE agent_id = :id"),
                {"id": agent_id},
            )
        ).scalar_one()
    assert versions == 2


async def test_remembered_bindings_drop_targets_that_no_longer_exist(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    source = str(uuid.uuid4())
    first = await _import(api, _package({}, source_flow_id=source))
    assert first.status_code == 201, first.text
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE template_installs SET bindings = CAST(:b AS jsonb) WHERE id = :id"),
            {
                "id": first.json()["install_id"],
                "b": json.dumps({"credentials": {"slack": str(uuid.uuid4())}, "models": {}}),
            },
        )
    report = await _inspect(
        api,
        _package(
            {},
            source_flow_id=source,
            requires={"credentials": [{"type": "slack_api", "slot": "slack"}]},
        ),
    )
    assert report["previous_bindings"] == {"credentials": {}, "models": {}}


# -- closure additions ----------------------------------------------------


async def test_eval_suite_arrives_attached_as_a_gate(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    suite = _resource(
        "EvalSuite",
        "triage-quality",
        {
            "description": "Routes tickets right",
            "gates": [{"flow": "entry", "threshold": 0.8}],
            "cases": [
                {"name": "refund", "input": {"text": "refund please"}, "assertions": []},
                {"name": "bug", "input": {"text": "it broke"}, "assertions": []},
            ],
        },
        "Triage quality",
    )
    resp = await _import(api, _package({"evals/triage-quality.yaml": suite}), mode="install")
    assert resp.status_code == 201, resp.text
    flow_id = resp.json()["flows"]["entry"]
    suite_id = resp.json()["eval_suites"]["triage-quality"]
    async with admin_engine.connect() as conn:
        threshold = (
            await conn.execute(
                text("SELECT threshold FROM promotion_gates WHERE flow_id = :f AND suite_id = :s"),
                {"f": flow_id, "s": suite_id},
            )
        ).scalar_one()
        cases = (
            await conn.execute(
                text("SELECT count(*) FROM eval_cases WHERE suite_id = :s"), {"s": suite_id}
            )
        ).scalar_one()
    assert float(threshold) == 0.8
    assert cases == 2
    publish = [item for item in resp.json()["checklist"] if item["kind"] == "publish"]
    assert publish and "evaluation gate" in publish[0]["detail"]


async def test_a_carried_asset_is_stored_and_the_step_points_at_it(
    api: httpx.AsyncClient,
) -> None:
    data = b"sku,price\nA,10\n"
    asset = _resource(
        "Asset",
        "price-list",
        {
            "file": "assets/price-list/price-list-csv",
            "asset_kind": "other",
            "mime_type": "text/csv",
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        },
        "price-list.csv",
    )
    load = {
        "id": "load",
        "type": "tamtree.load_asset",
        "position": [200.0, 0.0],
        "params": {"asset_id": "", "name": "price-list.csv"},
    }
    resp = await _import(
        api,
        _package(
            {"assets/price-list.yaml": asset},
            files={"assets/price-list/price-list-csv": data},
            flow=_definition(load),
        ),
        mode="install",
    )
    assert resp.status_code == 201, resp.text
    asset_id = resp.json()["assets"]["price-list"]
    flow = await _flow(api, resp.json()["flows"]["entry"])
    step = next(node for node in flow["definition"]["nodes"] if node["id"] == "load")
    assert step["params"]["asset_id"] == asset_id


async def test_a_missing_app_is_named_at_inspect_and_refused_at_install(
    api: httpx.AsyncClient,
) -> None:
    package = _package({}, requires={"apps": [{"slug": "pricing-engine", "versions": [3]}]})
    report = await _inspect(api, package, mode="install")
    assert report["apps"] == [{"slug": "pricing-engine", "versions": [3], "present": False}]
    resp = await _import(api, package, mode="install")
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "app_missing"
    assert "pricing-engine" in resp.json()["error"]["message"]


# -- format (no database) ---------------------------------------------------------


def test_an_asset_whose_bytes_do_not_match_its_digest_is_refused() -> None:
    asset = _resource(
        "Asset",
        "x",
        {
            "file": "assets/x/x",
            "asset_kind": "other",
            "mime_type": "text/plain",
            "size_bytes": 3,
            "sha256": hashlib.sha256(b"abc").hexdigest(),
        },
    )
    package = _package({"assets/x.yaml": asset}, files={"assets/x/x": b"xyz"})
    with pytest.raises(TemplateError, match="sha256"):
        parse_package_zip(base64.b64decode(package))


def test_a_manifest_without_source_still_parses() -> None:
    package = parse_package_zip(base64.b64decode(_package({})))
    assert package.manifest.metadata.source is None
    assert package.files == {}
