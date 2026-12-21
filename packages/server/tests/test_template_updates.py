"""Managed templates: a gallery install offers the gallery's newer versions.

One copy of the `data-stamper` gallery package, followed through releases of
a gallery that lives in a temp dir so each test can ship a new version:

- installed: managed, current, unedited, its base recorded;
- a release: `available`, with what it changes ("theirs") and nothing changed
  here ("yours"); "apply all" takes it in place (same flow id, no copy);
- edited, then a release: "apply all" skips it; **Keep mine** dismisses the
  version, **Take update** writes it as a new draft (with draft history),
  **Install as copy** makes a second flow;
- `auto_update` also publishes what "apply all" takes.
"""

import shutil
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.templates import api as templates_api
from tamtree_server.templates import updates
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
SLUG = "data-stamper"


@pytest.fixture
def gallery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    root = tmp_path / "templates"
    shutil.copytree(templates_api.gallery_dir() / SLUG, root / SLUG)
    monkeypatch.setattr(templates_api, "gallery_dir", lambda: root)
    updates._gallery_package.cache_clear()
    yield root / SLUG
    updates._gallery_package.cache_clear()


def release(package: Path, version: str, *, seed_name: str) -> None:
    """Ship `version` of the package, with the `seed` step's name changed."""
    manifest = yaml.safe_load((package / "template.yaml").read_text())
    manifest["metadata"]["version"] = version
    (package / "template.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    flow_path = package / "flows" / f"{SLUG}.yaml"
    flow = yaml.safe_load(flow_path.read_text())
    for node in flow["spec"]["nodes"]:
        if node["id"] == "seed":
            node["params"]["fields"]["name"] = seed_name
    flow_path.write_text(yaml.safe_dump(flow, sort_keys=False))
    updates._gallery_package.cache_clear()


@pytest.fixture
async def api(app_engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    registry = PluginRegistry()
    registry.discover()
    app: FastAPI = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="tpl-updates-secret-0123456789abcdef0"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Updates",
                "email": f"tpl-upd-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _draft(admin: AsyncEngine, flow_id: str) -> dict[str, Any]:
    async with admin.begin() as conn:
        return dict(
            (
                await conn.execute(
                    text("SELECT draft_definition FROM flows WHERE id = :id"), {"id": flow_id}
                )
            ).scalar_one()
        )


def _seed_name(draft: dict[str, Any]) -> str:
    seed = next(n for n in draft["nodes"] if n["id"] == "seed")
    return str(seed["params"]["fields"]["name"])


async def test_a_gallery_copy_offers_updates_and_never_overwrites_an_edit(
    gallery: Path, api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    imported = await api.post("/api/templates/import", json={"gallery": SLUG}, headers=CSRF)
    assert imported.status_code == 201, imported.text
    flow_id = imported.json()["flows"][SLUG]

    state = (await api.get(f"/api/flows/{flow_id}/template-update")).json()
    assert state["managed"] is True and state["status"] == "current"
    assert state["installed_version"] == "1.0.0" and state["edited"] is False

    # A release nobody here has touched: apply-all takes it in place.
    release(gallery, "1.1.0", seed_name="Grace")
    state = (await api.get(f"/api/flows/{flow_id}/template-update")).json()
    assert state["status"] == "available" and state["available_version"] == "1.1.0"
    assert state["theirs"] == {"added": [], "removed": [], "changed": ["seed"]}
    assert state["yours"] == {"added": [], "removed": [], "changed": []}
    listed = (await api.get("/api/templates/updates")).json()["items"]
    assert [item["flow_id"] for item in listed] == [flow_id]
    applied = (await api.post("/api/templates/updates/apply", headers=CSRF)).json()
    assert [a["flow_ids"] for a in applied["applied"]] == [[flow_id]], applied
    assert applied["applied"][0]["published"] == []  # auto_update is off
    assert _seed_name(await _draft(admin_engine, flow_id)) == "Grace"
    state = (await api.get(f"/api/flows/{flow_id}/template-update")).json()
    assert state["status"] == "current" and state["installed_version"] == "1.1.0"
    assert state["edited"] is False
    flows = (await api.get("/api/flows")).json()["items"]
    assert [f["id"] for f in flows] == [flow_id]  # updated, not copied

    # Edited here, then a release: apply-all leaves it alone.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = jsonb_set(draft_definition,"
                " '{nodes,2,params,fields,label}', '\"mine\"') WHERE id = :id"
            ),
            {"id": flow_id},
        )
    release(gallery, "1.2.0", seed_name="Hopper")
    state = (await api.get(f"/api/flows/{flow_id}/template-update")).json()
    assert state["status"] == "available" and state["edited"] is True
    assert state["yours"]["changed"] == ["label"]
    skipped = (await api.post("/api/templates/updates/apply", headers=CSRF)).json()
    assert skipped["applied"] == []
    assert [(s["reason"], s["flow_ids"]) for s in skipped["skipped"]] == [("edited", [flow_id])]
    assert _seed_name(await _draft(admin_engine, flow_id)) == "Grace"

    # Keep mine: that version is dismissed.
    stale = await api.post(
        f"/api/flows/{flow_id}/template-update",
        json={"action": "keep", "version": "9.9.9"},
        headers=CSRF,
    )
    assert stale.status_code == 409
    kept = await api.post(
        f"/api/flows/{flow_id}/template-update",
        json={"action": "keep", "version": "1.2.0"},
        headers=CSRF,
    )
    assert kept.status_code == 200, kept.text
    state = (await api.get(f"/api/flows/{flow_id}/template-update")).json()
    assert state["status"] == "dismissed"

    # Take update: the edit is replaced, and draft history has the old draft.
    taken = await api.post(
        f"/api/flows/{flow_id}/template-update",
        json={"action": "take", "version": "1.2.0"},
        headers=CSRF,
    )
    assert taken.status_code == 200, taken.text
    assert taken.json()["flow_id"] == flow_id
    draft = await _draft(admin_engine, flow_id)
    assert _seed_name(draft) == "Hopper"
    assert "mine" not in str(draft)
    async with admin_engine.begin() as conn:
        sources = (
            (
                await conn.execute(
                    text("SELECT source FROM flow_draft_revisions WHERE flow_id = :id"),
                    {"id": flow_id},
                )
            )
            .scalars()
            .all()
        )
    assert "import" in sources

    # Install as copy: a second flow, this one untouched.
    release(gallery, "1.3.0", seed_name="Lovelace")
    copied = await api.post(
        f"/api/flows/{flow_id}/template-update",
        json={"action": "copy", "version": "1.3.0"},
        headers=CSRF,
    )
    assert copied.status_code == 200, copied.text
    copy_id = copied.json()["flow_id"]
    assert copy_id != flow_id
    assert _seed_name(await _draft(admin_engine, copy_id)) == "Lovelace"
    assert _seed_name(await _draft(admin_engine, flow_id)) == "Hopper"


async def test_auto_update_publishes_what_apply_all_takes(
    gallery: Path, api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    imported = await api.post("/api/templates/import", json={"gallery": SLUG}, headers=CSRF)
    flow_id = imported.json()["flows"][SLUG]
    install_id = imported.json()["install_id"]

    bad = await api.put(
        "/api/templates/installs/not-a-uuid/auto-update", json={"enabled": True}, headers=CSRF
    )
    assert bad.status_code == 404
    on = await api.put(
        f"/api/templates/installs/{install_id}/auto-update", json={"enabled": True}, headers=CSRF
    )
    assert on.status_code == 200, on.text

    release(gallery, "2.0.0", seed_name="Turing")
    applied = (await api.post("/api/templates/updates/apply", headers=CSRF)).json()
    assert applied["applied"][0]["published"] == [flow_id], applied
    async with admin_engine.begin() as conn:
        published = (
            await conn.execute(
                text(
                    "SELECT v.definition FROM flows f"
                    " JOIN flow_versions v ON v.id = f.active_version_id WHERE f.id = :id"
                ),
                {"id": flow_id},
            )
        ).scalar_one()
    assert _seed_name(dict(published)) == "Turing"

    # Not every flow is a template copy.
    unmanaged = (await api.get(f"/api/flows/{uuid.uuid4()}/template-update")).json()
    assert unmanaged == {**unmanaged, "managed": False, "status": "unmanaged"}
