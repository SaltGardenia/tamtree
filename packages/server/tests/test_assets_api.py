"""Phase 1 — asset library API tests: multipart upload + kind auto-detect,
list filters (kind/source/tags/name), download, metadata patch, dedupe by
content hash, delete (row + object), and RLS cross-tenant isolation."""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
import pytest
from fastapi import FastAPI, UploadFile
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import ApiError, V1Deps
from tamtree_server.workspace_assets import api as assets_api
from tamtree_server.workspace_assets.api import _content_disposition, _read_capped
from tamtree_server.workspace_assets.service import AssetGroup, AssetRecord

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p14-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Asset Tester",
            "email": f"assets-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app)
    yield client
    await client.aclose()


async def _upload(
    api: httpx.AsyncClient,
    *,
    filename: str = "logo.png",
    content: bytes = b"\x89PNG\r\n\x1a\npixels",
    content_type: str = "image/png",
    data: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post(
        "/api/assets",
        files={"file": (filename, content, content_type)},
        data=data or {},
        headers=CSRF,
    )


async def test_upload_roundtrip_and_download(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    created = await _upload(api, data={"name": "Brand Logo", "tags": "brand,logo"})
    assert created.status_code == 201, created.text
    asset = created.json()
    assert asset["name"] == "Brand Logo"
    assert asset["kind"] == "image"  # auto-detected from image/png
    assert asset["mime_type"] == "image/png"
    assert asset["size_bytes"] == len(b"\x89PNG\r\n\x1a\npixels")
    assert asset["source"] == "uploaded"  # no creating run
    assert asset["created_by_run_id"] is None
    assert asset["metadata"]["tags"] == ["brand", "logo"]

    # The bytes live one segment below the row's storage_key prefix.
    got = await api.get(f"/api/assets/{asset['id']}")
    assert got.status_code == 200

    download = await api.get(f"/api/assets/{asset['id']}/content")
    assert download.status_code == 200
    assert download.content == b"\x89PNG\r\n\x1a\npixels"
    assert download.headers["content-type"].startswith("image/png")
    assert "attachment" in download.headers["content-disposition"]


async def test_kind_autodetect_and_explicit(api: httpx.AsyncClient) -> None:
    audio = await _upload(api, filename="beat.mp3", content=b"ID3audio", content_type="audio/mpeg")
    assert audio.json()["kind"] == "audio"
    # `logo` is semantic — must be passed explicitly, never auto-detected.
    logo = await _upload(api, data={"kind": "logo"})
    assert logo.json()["kind"] == "logo"
    bad = await _upload(api, data={"kind": "sticker"})
    assert bad.status_code == 422


async def test_dedupe_by_content_hash(api: httpx.AsyncClient) -> None:
    first = await _upload(api, content=b"identical-bytes", data={"name": "one"})
    second = await _upload(api, content=b"identical-bytes", data={"name": "two"})
    assert first.status_code == 201 and second.status_code == 201
    # Same bytes → same asset row is returned, not a duplicate.
    assert first.json()["id"] == second.json()["id"]
    listed = await api.get("/api/assets")
    assert len({a["id"] for a in listed.json()["items"]}) == 1


async def test_list_filters(api: httpx.AsyncClient) -> None:
    await _upload(
        api,
        filename="a.png",
        content=b"img-a",
        content_type="image/png",
        data={"name": "Alpha", "tags": "brand"},
    )
    await _upload(
        api,
        filename="b.mp4",
        content=b"vid-b",
        content_type="video/mp4",
        data={"name": "Beta", "tags": "promo"},
    )

    images = await api.get("/api/assets", params={"kind": "image"})
    assert [a["name"] for a in images.json()["items"]] == ["Alpha"]

    tagged = await api.get("/api/assets", params={"tag": "promo"})
    assert [a["name"] for a in tagged.json()["items"]] == ["Beta"]

    by_name = await api.get("/api/assets", params={"q": "alph"})
    assert [a["name"] for a in by_name.json()["items"]] == ["Alpha"]

    uploaded = await api.get("/api/assets", params={"source": "uploaded"})
    assert len(uploaded.json()["items"]) == 2  # both are uploads
    generated = await api.get("/api/assets", params={"source": "generated"})
    assert generated.json()["items"] == []


async def test_patch_metadata(api: httpx.AsyncClient) -> None:
    asset = (await _upload(api, data={"name": "Draft"})).json()
    patched = await api.patch(
        f"/api/assets/{asset['id']}",
        json={"name": "Final", "metadata": {"language": "en"}},
        headers=CSRF,
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["name"] == "Final"
    assert body["metadata"] == {"language": "en"}


async def test_delete_removes_row_and_object(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    asset = (await _upload(api)).json()
    assert any(k.startswith("ws/") and asset["id"] in k for k in object_store._bytes)

    deleted = await api.delete(f"/api/assets/{asset['id']}?permanent=true", headers=CSRF)
    assert deleted.status_code == 204
    assert (await api.get(f"/api/assets/{asset['id']}")).status_code == 404
    assert not any(asset["id"] in k for k in object_store._bytes)


async def test_missing_asset_is_404(api: httpx.AsyncClient) -> None:
    missing = await api.get(f"/api/assets/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert (await api.get(f"/api/assets/{uuid.uuid4()}/content")).status_code == 404


# -- Download Content-Disposition survives arbitrary Unicode names --------


def test_content_disposition_ascii_unchanged() -> None:
    cd = _content_disposition("report.pdf")
    assert cd == "attachment; filename=\"report.pdf\"; filename*=UTF-8''report.pdf"


def test_content_disposition_strips_control_chars_no_injection() -> None:
    # CR/LF (and the rest) are stripped, so a name can't inject a header.
    cd = _content_disposition('a\r\nSet-Cookie: x="evil".png')
    assert "\r" not in cd and "\n" not in cd
    # The stray quote is dropped from the ASCII fallback (stays a single token).
    assert cd.count('"') == 2


def test_content_disposition_unicode_is_encoded() -> None:
    # A CJK/emoji name has a percent-encoded RFC 5987 form and a safe ASCII
    # fallback, and the whole header is latin-1 encodable (never a 500).
    cd = _content_disposition("年度报告🎉.pdf")
    assert "filename*=UTF-8''" in cd and "%" in cd
    cd.encode("latin-1")  # would raise if any raw non-latin-1 leaked through


async def test_download_unicode_named_asset(api: httpx.AsyncClient) -> None:
    created = await _upload(api, filename="x.pdf", content=b"pdf", content_type="application/pdf")
    asset_id = created.json()["id"]
    patched = await api.patch(
        f"/api/assets/{asset_id}", json={"name": "年度报告🎉.pdf"}, headers=CSRF
    )
    assert patched.status_code == 200
    download = await api.get(f"/api/assets/{asset_id}/content")
    assert download.status_code == 200  # CJK/emoji name no longer 500s
    assert download.content == b"pdf"
    assert "filename*=UTF-8''" in download.headers["content-disposition"]


# -- Upload size cap (declared Content-Length + chunked running cap) -------


async def test_upload_rejects_oversize_declared_length(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assets_api, "MAX_ASSET_BYTES", 8)
    resp = await _upload(api, content=b"way past the tiny cap")
    assert resp.status_code == 413


class _ChunkedUpload:
    """A minimal `UploadFile`-shaped stub whose `read` yields fixed chunks with
    no declared length, to exercise the chunked running cap directly."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def read(self, size: int = -1) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


async def test_read_capped_aborts_over_limit() -> None:
    file = cast(UploadFile, _ChunkedUpload([b"aaaa", b"bbbb"]))
    with pytest.raises(ApiError) as excinfo:
        await _read_capped(file, cap=6)  # 8 bytes total > 6
    assert excinfo.value.status == 413


async def test_read_capped_happy_path() -> None:
    file = cast(UploadFile, _ChunkedUpload([b"aaaa", b"bbbb"]))
    assert await _read_capped(file, cap=100) == b"aaaabbbb"


# -- The row DELETE commits before (and independently of) the object drop --


async def test_delete_row_durable_even_if_object_drop_fails(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    asset = (await _upload(api)).json()

    async def boom(prefix: str) -> None:
        raise RuntimeError("store down")

    object_store.delete_prefix = boom  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="store down"):
        await api.delete(f"/api/assets/{asset['id']}?permanent=true", headers=CSRF)
    # The object drop failed, but the row DELETE already committed (ordering).
    assert (await api.get(f"/api/assets/{asset['id']}")).status_code == 404


# -- Storage EntitlementGate at the upload boundary ---------------------


class _DenyStorageGate:
    """Stub control-plane gate for a SaaS plan at its storage cap: refuses the
    `assets.storage` feature, allows everything else."""

    async def check(self, workspace_id: str, feature: str) -> bool:
        return feature != "assets.storage"


def _app_with_gate(
    app_engine: AsyncEngine, object_store: InMemoryObjectStore, gate: object
) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    registry.register_hook("entitlement_gate", gate)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p14-test-secret-0123456789abcdef"),
    )


async def test_storage_gate_denies_upload(
    app_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    app = _app_with_gate(app_engine, object_store, _DenyStorageGate())
    client = await _register(app)
    try:
        resp = await _upload(client, data={"name": "Over Quota"})
        assert resp.status_code == 402, resp.text
        assert resp.json()["error"]["code"] == "storage_limit_reached"
        # Denied before any read: no row, no bytes.
        assert (await client.get("/api/assets")).json()["items"] == []
        assert object_store._bytes == {}
    finally:
        await client.aclose()


async def test_oss_default_gate_allows_upload(api: httpx.AsyncClient) -> None:
    # The discover()-default AllowAllEntitlementGate lets uploads through, so
    # single-tenant/core sees no behavior change.
    assert (await _upload(api)).status_code == 201


async def test_usage_summary_reports_storage_bytes(api: httpx.AsyncClient) -> None:
    # The storage meter the gate weighs against: a per-workspace SUM(size_bytes)
    # on the usage summary, and a dedupe hit does not double-count.
    assert (await api.get("/api/usage/summary")).json()["storage_bytes"] == 0
    await _upload(api, content=b"12345")  # 5 bytes
    await _upload(api, filename="b.png", content=b"6789")  # 4 bytes, distinct hash
    assert (await api.get("/api/usage/summary")).json()["storage_bytes"] == 9
    await _upload(api, content=b"12345")  # same bytes → dedupes, no double-count
    assert (await api.get("/api/usage/summary")).json()["storage_bytes"] == 9


# -- Presigned download URLs (setting-gated) ----------------------------


async def test_download_redirects_to_presigned_url_when_enabled(
    ws_app: FastAPI, object_store: InMemoryObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # With the setting on and a presign-capable store, the endpoint 302s to a
    # short-TTL URL instead of proxying bytes.
    async def fake_presign(key: str, *, expires_s: int, download_name: str) -> str:
        return f"https://s3.example/signed?k={key}&exp={expires_s}"

    monkeypatch.setattr(object_store, "presign_get", fake_presign, raising=False)
    # Lifespan doesn't run under ASGITransport, so app.state.settings is unset
    # and the endpoint falls back to Settings(), which reads this env flag.
    monkeypatch.setenv("TAMTREE_ASSET_PRESIGN", "true")
    client = await _register(ws_app)
    try:
        asset = (await _upload(client)).json()
        resp = await client.get(f"/api/assets/{asset['id']}/content", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["location"].startswith("https://s3.example/signed")
        assert "exp=300" in resp.headers["location"]  # default TTL
    finally:
        await client.aclose()


async def test_download_proxies_when_presign_disabled_by_default(
    api: httpx.AsyncClient,
) -> None:
    # Default (setting off / in-memory store returns None): the current
    # proxy-stream path is unchanged.
    asset = (await _upload(api)).json()
    resp = await api.get(f"/api/assets/{asset['id']}/content", follow_redirects=False)
    assert resp.status_code == 200
    assert resp.content == b"\x89PNG\r\n\x1a\npixels"


async def test_cross_workspace_isolation(ws_app: FastAPI) -> None:
    a = await _register(ws_app)
    b = await _register(ws_app)
    try:
        created = await a.post(
            "/api/assets",
            files={"file": ("secret.png", b"tenant-a-bytes", "image/png")},
            data={"name": "A Secret"},
            headers=CSRF,
        )
        asset_id = created.json()["id"]
        # Workspace B cannot see, download, or delete A's asset (RLS-scoped).
        assert (await b.get("/api/assets")).json()["items"] == []
        assert (await b.get(f"/api/assets/{asset_id}")).status_code == 404
        assert (await b.get(f"/api/assets/{asset_id}/content")).status_code == 404
        assert (await b.delete(f"/api/assets/{asset_id}", headers=CSRF)).status_code == 404
        # A still sees it.
        assert (await a.get(f"/api/assets/{asset_id}")).status_code == 200
    finally:
        await a.aclose()
        await b.aclose()


# -- grouped listing: the library as outputs (one per run) --------------------


async def _seed_flow_run(admin_engine: AsyncEngine, workspace_id: str, flow_name: str) -> str:
    flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": flow_id, "ws": workspace_id, "name": flow_name},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
    return run_id


async def _generated(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    run_id: str,
    filename: str,
    content_type: str,
    *,
    minutes_ago: int = 0,
) -> str:
    """Upload a file, then make it look saved by `run_id` — what `Save Asset`
    writes — at a known time so the group order is deterministic."""
    uploaded = await _upload(
        api, filename=filename, content=uuid.uuid4().bytes, content_type=content_type
    )
    assert uploaded.status_code == 201, uploaded.text
    asset_id = str(uploaded.json()["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE assets SET created_by_run_id = :run,"
                " created_at = now() - make_interval(mins => :mins) WHERE id = :id"
            ),
            {"run": run_id, "mins": minutes_ago, "id": asset_id},
        )
    return asset_id


async def _workspace_of(api: httpx.AsyncClient) -> str:
    return str((await api.get("/api/auth/me", headers=CSRF)).json()["workspace_id"])


async def test_groups_bundle_a_runs_files_newest_first(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    older = await _seed_flow_run(admin_engine, ws, "Reader skits")
    newer = await _seed_flow_run(admin_engine, ws, "Stick skits")
    for name, mime in [
        ("The Plant.mp4", "video/mp4"),
        ("The Plant.srt", "application/x-subrip"),
        ("The Plant.thumbnail.png", "image/png"),
        ("The Plant.cover.png", "image/png"),
    ]:
        await _generated(api, admin_engine, newer, name, mime, minutes_ago=5)
    await _generated(api, admin_engine, older, "The Reader.mp4", "video/mp4", minutes_ago=60)
    await _generated(api, admin_engine, older, "The Reader.txt", "text/plain", minutes_ago=60)
    upload = await _upload(api, filename="brand.png")  # now — the newest group
    assert upload.status_code == 201

    body = (await api.get("/api/assets/groups")).json()
    assert body["total"] == 3
    upload_group, plant, reader = body["items"]

    assert upload_group["key"] == upload.json()["id"]
    assert upload_group["run_id"] is None and upload_group["flow_name"] is None
    assert upload_group["title"] == "brand.png"
    assert [a["name"] for a in upload_group["items"]] == ["brand.png"]

    assert plant["key"] == plant["run_id"] == newer
    assert plant["flow_name"] == "Stick skits"
    assert plant["title"] == "The Plant"
    assert plant["cover"]["name"] == "The Plant.cover.png"
    assert [a["name"] for a in plant["items"]] == [
        "The Plant.cover.png",
        "The Plant.mp4",
        "The Plant.srt",
        "The Plant.thumbnail.png",
    ]
    assert plant["size_bytes"] == sum(a["size_bytes"] for a in plant["items"])

    assert reader["run_id"] == older
    assert reader["cover"]["name"] == "The Reader.mp4"  # no image: the video pictures it


async def test_groups_page_by_group_never_splitting_a_run(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    runs = [await _seed_flow_run(admin_engine, ws, f"flow {i}") for i in range(3)]
    for i, run in enumerate(runs):
        for ext, mime in [("mp4", "video/mp4"), ("txt", "text/plain"), ("png", "image/png")]:
            await _generated(api, admin_engine, run, f"out{i}.{ext}", mime, minutes_ago=i)

    first = (await api.get("/api/assets/groups", params={"limit": 2})).json()
    second = (await api.get("/api/assets/groups", params={"limit": 2, "offset": 2})).json()
    assert first["total"] == second["total"] == 3
    assert [g["run_id"] for g in first["items"]] == runs[:2]
    assert [g["run_id"] for g in second["items"]] == runs[2:]
    assert all(len(g["items"]) == 3 for g in first["items"] + second["items"])


async def test_groups_filter_files_before_grouping(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    run = await _seed_flow_run(admin_engine, ws, "Skits")
    await _generated(api, admin_engine, run, "Skit.mp4", "video/mp4")
    await _generated(api, admin_engine, run, "Skit.txt", "text/plain")
    await _upload(api, filename="notes.txt", content=b"n", content_type="text/plain")

    videos = (await api.get("/api/assets/groups", params={"kind": "video"})).json()
    assert videos["total"] == 1
    assert [a["name"] for a in videos["items"][0]["items"]] == ["Skit.mp4"]

    generated = (await api.get("/api/assets/groups", params={"source": "generated"})).json()
    assert [g["run_id"] for g in generated["items"]] == [run]

    assert (await api.get("/api/assets/groups", params={"kind": "nope"})).status_code == 422


async def test_list_filters_by_run_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    ws = await _workspace_of(api)
    run = await _seed_flow_run(admin_engine, ws, "Skits")
    mine = await _generated(api, admin_engine, run, "Skit.mp4", "video/mp4")
    await _upload(api, filename="other.png")

    body = (await api.get("/api/assets", params={"run_id": run})).json()
    assert [a["id"] for a in body["items"]] == [mine]
    assert (await api.get("/api/assets", params={"run_id": "not-a-uuid"})).status_code == 422


async def test_facets_count_each_dimension_under_the_other_filters(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    run = await _seed_flow_run(admin_engine, ws, "Skits")
    await _generated(api, admin_engine, run, "Skit.mp4", "video/mp4")
    await _generated(api, admin_engine, run, "Skit.png", "image/png")
    await _upload(api, filename="a.png", content=b"a", data={"tags": "brand,logo"})
    await _upload(api, filename="b.png", content=b"b", data={"tags": "brand"})

    body = (await api.get("/api/assets/facets")).json()
    assert body["kinds"] == [{"value": "image", "count": 3}, {"value": "video", "count": 1}]
    assert body["sources"] == {"uploaded": 2, "generated": 2}
    assert body["tags"] == [{"value": "brand", "count": 2}, {"value": "logo", "count": 1}]

    # Picking a kind leaves every kind counted, but narrows sources and tags.
    videos = (await api.get("/api/assets/facets", params={"kind": "video"})).json()
    assert [k["value"] for k in videos["kinds"]] == ["image", "video"]
    assert videos["sources"] == {"uploaded": 0, "generated": 1}
    assert videos["tags"] == []

    # Picking a source narrows the kinds but not the sources.
    uploaded = (await api.get("/api/assets/facets", params={"source": "uploaded"})).json()
    assert uploaded["kinds"] == [{"value": "image", "count": 2}]
    assert uploaded["sources"] == {"uploaded": 2, "generated": 2}

    # Tags combine by AND, so the tag counts are what co-occurs with the pick.
    logo = (await api.get("/api/assets/facets", params={"tag": "logo"})).json()
    assert logo["tags"] == [{"value": "brand", "count": 1}, {"value": "logo", "count": 1}]

    assert (await api.get("/api/assets/facets", params={"kind": "nope"})).status_code == 422


def _record(name: str, kind: str) -> AssetRecord:
    now = datetime.now(UTC)
    return AssetRecord(
        id=str(uuid.uuid4()),
        workspace_id="ws",
        name=name,
        kind=kind,
        mime_type="application/octet-stream",
        size_bytes=1,
        storage_key="k",
        metadata={},
        collection_id=None,
        created_by_run_id="run",
        content_hash=None,
        created_at=now,
        updated_at=now,
    )


def _group(*items: AssetRecord, flow_name: str | None = "My flow") -> AssetGroup:
    return AssetGroup(
        key="run",
        run_id="run",
        flow_id="flow",
        flow_name=flow_name,
        created_at=items[0].created_at,
        items=list(items),
    )


def test_group_title_falls_back_to_the_flow_when_names_share_nothing() -> None:
    group = _group(_record("a.mp4", "video"), _record("b.txt", "other"))
    assert group.title == "My flow"
    assert _group(_record("a.mp4", "video"), _record("b.txt", "other"), flow_name=None).title == (
        "a.mp4"
    )


def test_group_cover_prefers_cover_then_thumbnail_then_any_image() -> None:
    thumb = _record("x.thumbnail.png", "image")
    still = _record("x.still.png", "image")
    assert _group(still, thumb).cover is thumb
    assert _group(still, _record("x.mp4", "video")).cover is still
    assert _group(_record("x.txt", "other")).cover is None


# -- Trash, restore, bulk delete, delete impact ----------------------------


async def test_delete_moves_to_trash_and_restore_brings_it_back(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    asset = (await _upload(api)).json()

    assert (await api.delete(f"/api/assets/{asset['id']}", headers=CSRF)).status_code == 204
    # Gone from every read, bytes kept.
    assert (await api.get(f"/api/assets/{asset['id']}")).status_code == 404
    assert (await api.get("/api/assets")).json()["items"] == []
    assert (await api.get("/api/assets/groups")).json()["total"] == 0
    assert any(asset["id"] in k for k in object_store._bytes)

    trash = (await api.get("/api/assets/trash")).json()
    assert [a["id"] for a in trash["items"]] == [asset["id"]]
    assert trash["items"][0]["deleted_at"] is not None
    assert trash["total_files"] == 1
    assert trash["total_bytes"] == asset["size_bytes"]
    assert trash["purge_after_days"] == 30
    # The meter still counts it, and says how much is in the trash.
    usage = (await api.get("/api/usage/summary")).json()
    assert usage["storage_bytes"] == usage["storage_trash_bytes"] == asset["size_bytes"]

    restored = await api.post(f"/api/assets/{asset['id']}/restore", headers=CSRF)
    assert restored.status_code == 200, restored.text
    assert restored.json()["deleted_at"] is None
    assert (await api.get(f"/api/assets/{asset['id']}")).status_code == 200
    again = await api.post(f"/api/assets/{asset['id']}/restore", headers=CSRF)
    assert again.status_code == 404  # not in the trash any more


async def test_dedupe_never_hands_back_a_trashed_row(api: httpx.AsyncClient) -> None:
    first = (await _upload(api, content=b"same bytes")).json()
    await api.delete(f"/api/assets/{first['id']}", headers=CSRF)

    second = (await _upload(api, content=b"same bytes")).json()

    assert second["id"] != first["id"]  # a fresh row, not the one the purge will drop


async def test_bulk_delete_and_empty_trash(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    ids = [
        (await _upload(api, filename=f"f{i}.png", content=uuid.uuid4().bytes)).json()["id"]
        for i in range(3)
    ]

    bulk = await api.post("/api/assets/bulk-delete", json={"ids": ids[:2]}, headers=CSRF)
    assert bulk.status_code == 200, bulk.text
    assert sorted(bulk.json()["trashed"]) == sorted(ids[:2])
    # Already-trashed ids are skipped, not an error.
    again = await api.post("/api/assets/bulk-delete", json={"ids": ids[:2]}, headers=CSRF)
    assert again.json()["trashed"] == []
    assert [a["id"] for a in (await api.get("/api/assets")).json()["items"]] == [ids[2]]

    emptied = await api.post("/api/assets/trash/empty", headers=CSRF)
    assert emptied.json() == {"purged": 2}
    assert (await api.get("/api/assets/trash")).json()["total_files"] == 0
    assert not any(ids[0] in k or ids[1] in k for k in object_store._bytes)
    assert any(ids[2] in k for k in object_store._bytes)  # the live one is untouched


async def test_list_orders_largest_first(api: httpx.AsyncClient) -> None:
    small = (await _upload(api, filename="s.png", content=b"x" * 10)).json()
    large = (await _upload(api, filename="l.png", content=b"y" * 1000)).json()

    flat = (await api.get("/api/assets", params={"order": "largest"})).json()["items"]
    assert [a["id"] for a in flat] == [large["id"], small["id"]]
    groups = (await api.get("/api/assets/groups", params={"order": "largest"})).json()["items"]
    assert [g["key"] for g in groups] == [large["id"], small["id"]]


async def test_delete_impact_reports_shared_runs_flows_and_name_resolution(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    run_a = await _seed_flow_run(admin_engine, ws, "Skits")
    run_b = await _seed_flow_run(admin_engine, ws, "Reels")
    older = await _generated(api, admin_engine, run_a, "intro.mp4", "video/mp4", minutes_ago=60)
    newer = await _generated(api, admin_engine, run_a, "intro.mp4", "video/mp4", minutes_ago=5)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_assets (workspace_id, run_id, asset_id)"
                " VALUES (:ws, :a, :id), (:ws, :b, :id)"
            ),
            {"ws": ws, "a": run_a, "b": run_b, "id": newer},
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:d AS jsonb) WHERE workspace_id = :ws"
                " AND name = 'Reels'"
            ),
            {
                "ws": ws,
                "d": '{"nodes": [{"id": "l", "type": "tamtree.load_asset",'
                ' "params": {"name": "intro.mp4"}}]}',
            },
        )

    resp = await api.get("/api/assets/delete-impact", params={"ids": [newer]})
    assert resp.status_code == 200, resp.text
    (impact,) = resp.json()["items"]
    assert impact["run_count"] == 2
    assert sorted(impact["run_ids"]) == sorted([run_a, run_b])
    assert [f["name"] for f in impact["flows"]] == ["Reels"]
    assert impact["load_by_name"] == "repoints"  # the older intro.mp4 takes over

    both = (await api.get("/api/assets/delete-impact", params={"ids": [newer, older]})).json()
    by_id = {i["asset_id"]: i["load_by_name"] for i in both["items"]}
    assert by_id == {newer: "missing", older: "unchanged"}


async def test_trashed_asset_is_not_patchable_or_downloadable(api: httpx.AsyncClient) -> None:
    asset = (await _upload(api)).json()
    await api.delete(f"/api/assets/{asset['id']}", headers=CSRF)

    patched = await api.patch(f"/api/assets/{asset['id']}", json={"name": "x"}, headers=CSRF)
    assert patched.status_code == 404
    assert (await api.get(f"/api/assets/{asset['id']}/content")).status_code == 404


# -- Output retention -------------------------------------------------------


async def test_retention_is_off_by_default_and_previews_what_it_would_trash(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    run = await _seed_flow_run(admin_engine, ws, "Daily reel")
    stale = await _generated(api, admin_engine, run, "old.mp4", "video/mp4")
    kept = await _generated(api, admin_engine, run, "keeper.mp4", "video/mp4")
    await _upload(api, filename="brand.png")  # uploads are never candidates
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE assets SET last_used_at = now() - interval '60 days'"
                " WHERE id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": [stale, kept]},
        )
        await conn.execute(
            text('UPDATE assets SET metadata = \'{"tags": ["keep"]}\' WHERE id = :id'),
            {"id": kept},
        )

    off = (await api.get("/api/assets/retention")).json()
    assert off["retention_days"] is None and off["preview"] is None
    assert off["keep_tag"] == "keep"

    preview = (await api.get("/api/assets/retention", params={"days": 30})).json()["preview"]
    assert preview["outputs"] == 1 and preview["files"] == 1

    on = await api.put("/api/assets/retention", json={"retention_days": 30}, headers=CSRF)
    assert on.status_code == 200, on.text
    assert on.json()["retention_days"] == 30
    assert on.json()["preview"]["files"] == 1

    off_again = await api.put("/api/assets/retention", json={"retention_days": None}, headers=CSRF)
    assert off_again.json()["retention_days"] is None


# -- Folders, the knowledge folder's clock, deletes_at ------


async def test_upload_into_a_folder_lists_it_and_filters_by_it(api: httpx.AsyncClient) -> None:
    filed = (await _upload(api, content=b"a", data={"folder": "Brand kit"})).json()
    loose = (await _upload(api, content=b"b", filename="b.png")).json()

    assert filed["folder"] == "Brand kit" and loose["folder"] is None
    assert filed["expires_at"] is None and filed["deletes_at"] is None
    folders = (await api.get("/api/assets/folders")).json()["items"]
    assert [(f["name"], f["files"], f["managed"]) for f in folders] == [("Brand kit", 1, False)]
    inside = (await api.get("/api/assets", params={"folder": "Brand kit"})).json()["items"]
    assert [a["id"] for a in inside] == [filed["id"]]
    top = (await api.get("/api/assets", params={"folder": "/"})).json()["items"]
    assert [a["id"] for a in top] == [loose["id"]]


async def test_a_folder_name_is_checked(api: httpx.AsyncClient) -> None:
    refused = await _upload(api, data={"folder": "../etc"})
    assert refused.status_code == 422


async def test_a_knowledge_upload_is_tagged_expires_in_24h_and_never_dedupes(
    api: httpx.AsyncClient,
) -> None:
    existing = (await _upload(api, content=b"handbook")).json()

    before = datetime.now(UTC)
    knowledge = (await _upload(api, content=b"handbook", data={"folder": "knowledge"})).json()

    assert knowledge["id"] != existing["id"]  # nobody else's file is put on a clock
    assert knowledge["folder"] == "knowledge"
    assert "knowledge" in knowledge["metadata"]["tags"]
    expires = datetime.fromisoformat(knowledge["expires_at"])
    assert 23.9 * 3600 < (expires - before).total_seconds() <= 24 * 3600 + 60
    assert knowledge["deletes_at"] == knowledge["expires_at"]
    # …and a later ordinary upload of the same bytes does not land on it.
    again = (await _upload(api, content=b"handbook")).json()
    assert again["id"] == existing["id"]
    folders = (await api.get("/api/assets/folders")).json()["items"]
    assert folders[0]["managed"] is True and folders[0]["next_expiry"] is not None


async def test_moving_a_knowledge_upload_out_keeps_it_and_nothing_moves_in(
    api: httpx.AsyncClient,
) -> None:
    knowledge = (await _upload(api, content=b"k", data={"folder": "knowledge"})).json()
    other = (await _upload(api, content=b"o")).json()

    moved = await api.patch(f"/api/assets/{knowledge['id']}", json={"folder": "Kept"}, headers=CSRF)
    assert moved.status_code == 200, moved.text
    assert moved.json()["folder"] == "Kept" and moved.json()["expires_at"] is None
    to_top = await api.patch(f"/api/assets/{knowledge['id']}", json={"folder": None}, headers=CSRF)
    assert to_top.json()["folder"] is None

    refused = await api.patch(
        f"/api/assets/{other['id']}", json={"folder": "knowledge"}, headers=CSRF
    )
    assert refused.status_code == 422


async def test_restoring_an_expired_upload_clears_its_clock(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    knowledge = (await _upload(api, content=b"r", data={"folder": "knowledge"})).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE assets SET deleted_at = now() WHERE id = :id"), {"id": knowledge["id"]}
        )

    restored = (await api.post(f"/api/assets/{knowledge['id']}/restore", headers=CSRF)).json()

    assert restored["expires_at"] is None and restored["deletes_at"] is None


async def test_deletes_at_for_the_trash_and_for_retention(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_of(api)
    run = await _seed_flow_run(admin_engine, ws, "Daily reel")
    output = await _generated(api, admin_engine, run, "clip.mp4", "video/mp4")
    trashed = (await _upload(api, content=b"t")).json()
    await api.delete(f"/api/assets/{trashed['id']}", headers=CSRF)

    in_trash = (await api.get("/api/assets/trash")).json()["items"][0]
    deleted = datetime.fromisoformat(in_trash["deleted_at"])
    assert datetime.fromisoformat(in_trash["deletes_at"]) - deleted == timedelta(days=30)

    no_retention = (await api.get(f"/api/assets/{output}")).json()
    assert no_retention["deletes_at"] is None
    await api.put("/api/assets/retention", json={"retention_days": 7}, headers=CSRF)
    with_retention = (await api.get(f"/api/assets/{output}")).json()
    last_used = datetime.fromisoformat(with_retention["last_used_at"])
    assert datetime.fromisoformat(with_retention["deletes_at"]) - last_used == timedelta(days=7)
