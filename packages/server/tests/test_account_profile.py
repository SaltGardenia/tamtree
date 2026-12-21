"""user-profile batch 1: the caller's own profile, picture and sessions."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel.registry import PluginRegistry
from tamtree_server.auth.profile import (
    AVATAR_PRESETS,
    Preferences,
    avatar_out,
    clean_phone,
    parse_preferences,
    valid_timezone,
)
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

JWT_SECRET = "x" * 32
CSRF = {"X-Tamtree-Client": "studio"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 64


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def account_app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET, object_store=InMemoryObjectStore()),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.7", 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://studio")


@pytest.fixture
async def api(account_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(account_app) as client:
        yield client


async def _register(api: httpx.AsyncClient, name: str = "Ada Lovelace") -> Any:
    email = f"user-{uuid.uuid4().hex[:10]}@example.com"
    response = await api.post(
        "/api/auth/register",
        json={"name": name, "email": email, "password": "correct horse ok"},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return response.json() | {"email": email}


async def _patch(api: httpx.AsyncClient, body: dict[str, Any]) -> httpx.Response:
    return await api.patch("/api/auth/me", json=body, headers=CSRF)


# -- pure helpers --------------------------------------------------------------


def test_avatar_resolves_photo_then_preset_then_initials() -> None:
    photo = avatar_out("u1", "accounts/u1/avatar/abc123.webp", "leaf")
    assert (photo.kind, photo.url) == ("photo", "/api/users/u1/avatar?v=abc123")
    preset = avatar_out("u1", None, "leaf")
    assert (preset.kind, preset.preset) == ("preset", "leaf")
    assert avatar_out("u1", None, None).kind == "initials"
    assert avatar_out("u1", None, "retired-avatar").kind == "initials"


def test_stored_preferences_are_read_tolerantly() -> None:
    parsed = parse_preferences({"theme": "light", "gone": 1, "time_format": "13h"})
    assert parsed == Preferences(theme="light")
    assert parse_preferences(None) == Preferences()


def test_timezone_and_phone_validation() -> None:
    assert valid_timezone("Asia/Colombo")
    assert not valid_timezone("Mars/Olympus")
    assert not valid_timezone("")
    assert clean_phone(" +94 (77) 123-4567 ") == "+94 (77) 123-4567"
    assert clean_phone("call me") is None


# -- profile -------------------------------------------------------------------


async def test_new_account_has_default_profile(api: httpx.AsyncClient) -> None:
    await _register(api)
    me = (await api.get("/api/auth/me")).json()
    assert me["timezone"] is None
    assert me["avatar"] == {"kind": "initials", "url": None, "preset": None}
    assert me["preferences"] == {
        "theme": None,
        "time_format": "auto",
        "start_page": "dashboard",
        "notifications_enabled": True,
        "notify_approvals": True,
        "notify_run_failures": True,
    }


async def test_patch_updates_and_clears_fields(api: httpx.AsyncClient) -> None:
    await _register(api)
    updated = await _patch(
        api,
        {
            "name": "  Ada L.  ",
            "job_title": "Engineer",
            "phone": "+94 77 123 4567",
            "timezone": "Asia/Colombo",
        },
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert (body["name"], body["job_title"], body["timezone"]) == (
        "Ada L.",
        "Engineer",
        "Asia/Colombo",
    )
    cleared = (await _patch(api, {"timezone": None, "phone": "", "job_title": None})).json()
    assert (cleared["timezone"], cleared["phone"], cleared["job_title"]) == (None, None, None)
    assert cleared["name"] == "Ada L."  # untouched fields stay


async def test_login_returns_the_profile(api: httpx.AsyncClient) -> None:
    account = await _register(api)
    await _patch(api, {"timezone": "Europe/London", "preferences": {"theme": "light"}})
    login = await api.post(
        "/api/auth/login",
        json={"email": account["email"], "password": "correct horse ok"},
        headers=CSRF,
    )
    assert login.status_code == 200
    assert login.json()["timezone"] == "Europe/London"
    assert login.json()["preferences"]["theme"] == "light"


@pytest.mark.parametrize(
    "body",
    [
        {"timezone": "Mars/Olympus"},
        {"phone": "call me"},
        {"name": "   "},
        {"avatar_preset": "nope"},
        {"preferences": {"theme": "neon"}},
        {"preferences": {"unknown_key": True}},
        {"preferences": {"start_page": "/admin"}},
        {"email": "other@example.com"},
    ],
)
async def test_patch_rejects_bad_input(api: httpx.AsyncClient, body: dict[str, Any]) -> None:
    await _register(api)
    assert (await _patch(api, body)).status_code == 422


async def test_preferences_merge_key_by_key(api: httpx.AsyncClient) -> None:
    await _register(api)
    await _patch(api, {"preferences": {"theme": "dark", "start_page": "runs"}})
    await _patch(api, {"preferences": {"notify_run_failures": False}})
    merged = (await _patch(api, {"preferences": {"notifications_enabled": False}})).json()
    assert merged["preferences"] == {
        "theme": "dark",
        "time_format": "auto",
        "start_page": "runs",
        "notifications_enabled": False,
        "notify_approvals": True,
        "notify_run_failures": False,
    }


async def test_patch_requires_a_session(api: httpx.AsyncClient) -> None:
    assert (await _patch(api, {"name": "x"})).status_code == 401


# -- avatar --------------------------------------------------------------------


async def test_avatar_preset_photo_and_fallback(api: httpx.AsyncClient) -> None:
    account = await _register(api)
    picked = (await _patch(api, {"avatar_preset": AVATAR_PRESETS[0]})).json()
    assert picked["avatar"]["kind"] == "preset"

    uploaded = await api.put(
        "/api/auth/me/avatar", files={"file": ("me.png", PNG, "image/png")}, headers=CSRF
    )
    assert uploaded.status_code == 200, uploaded.text
    avatar = uploaded.json()["avatar"]
    assert avatar["kind"] == "photo"
    image = await api.get(avatar["url"])
    assert image.status_code == 200
    assert image.content == PNG
    assert image.headers["content-type"] == "image/png"
    assert "immutable" in image.headers["cache-control"]

    # A new photo replaces the old one under a new URL.
    replaced = await api.put(
        "/api/auth/me/avatar", files={"file": ("me.webp", WEBP, "image/webp")}, headers=CSRF
    )
    assert replaced.json()["avatar"]["url"] != avatar["url"]

    # Removing the photo brings the picked avatar back.
    removed = await api.delete("/api/auth/me/avatar", headers=CSRF)
    assert removed.json()["avatar"] == {
        "kind": "preset",
        "url": None,
        "preset": AVATAR_PRESETS[0],
    }
    assert (await api.get(f"/api/users/{account['id']}/avatar")).status_code == 404


async def test_avatar_rejects_non_images_and_oversize(api: httpx.AsyncClient) -> None:
    await _register(api)
    # The declared type is not trusted: the bytes decide.
    fake = await api.put(
        "/api/auth/me/avatar",
        files={"file": ("me.png", b"<svg onload=alert(1)>", "image/png")},
        headers=CSRF,
    )
    assert fake.status_code == 415
    big = await api.put(
        "/api/auth/me/avatar",
        files={"file": ("me.png", PNG + b"\x00" * (512 * 1024), "image/png")},
        headers=CSRF,
    )
    assert big.status_code == 413


async def test_avatar_is_hidden_from_other_workspaces(account_app: FastAPI) -> None:
    async with _client(account_app) as owner, _client(account_app) as stranger:
        account = await _register(owner)
        await owner.put(
            "/api/auth/me/avatar", files={"file": ("me.png", PNG, "image/png")}, headers=CSRF
        )
        await _register(stranger)  # a different workspace
        path = f"/api/users/{account['id']}/avatar"
        assert (await owner.get(path)).status_code == 200
        assert (await stranger.get(path)).status_code == 404
        assert (await stranger.get("/api/users/not-a-uuid/avatar")).status_code == 404


async def test_members_list_carries_avatar_and_job_title(api: httpx.AsyncClient) -> None:
    await _register(api)
    await _patch(api, {"job_title": "Engineer", "avatar_preset": AVATAR_PRESETS[1]})
    members = (await api.get("/api/workspaces/members")).json()["items"]
    assert members[0]["job_title"] == "Engineer"
    assert members[0]["avatar"]["preset"] == AVATAR_PRESETS[1]


# -- sessions ------------------------------------------------------------------


async def test_revoke_others_keeps_this_session_only(account_app: FastAPI) -> None:
    async with _client(account_app) as here, _client(account_app) as elsewhere:
        account = await _register(here)
        login = await elsewhere.post(
            "/api/auth/login",
            json={"email": account["email"], "password": "correct horse ok"},
            headers=CSRF,
        )
        assert login.status_code == 200
        assert (await elsewhere.get("/api/auth/me")).status_code == 200

        revoked = await here.post("/api/auth/sessions/revoke-others", headers=CSRF)
        assert revoked.status_code == 204
        assert (await here.get("/api/auth/me")).status_code == 200
        assert (await elsewhere.get("/api/auth/me")).status_code == 401
