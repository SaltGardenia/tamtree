"""A new workspace starts with the gallery templates `TAMTREE_STARTER_WORKFLOWS`
names, installed as managed templates (`templates/starters.py`)."""

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.platform.settings import Settings
from tamtree_server.templates.api import _load_gallery_package
from tamtree_server.templates.package_io import derive_package_grants, parse_package_zip
from tamtree_server.templates.starters import starter_names

from .test_workspace_api import CSRF, _client, _email, _invite, _register, ws_app

__all__ = ["ws_app"]

DEFAULTS = ["data-stamper", "lead-qualifier", "content-outline-crew"]


def test_the_defaults_are_gallery_templates_that_need_no_consent() -> None:
    """A starter that needed consent would be skipped, so the defaults must not."""
    default = Settings.model_fields["starter_workflows"].default
    assert starter_names(Settings.model_construct(starter_workflows=default)) == DEFAULTS
    for name in DEFAULTS:
        package = parse_package_zip(_load_gallery_package(name))
        assert derive_package_grants(package).is_empty(), name


async def _installs(client: httpx.AsyncClient) -> list[dict[str, str]]:
    response = await client.get("/api/templates/installs")
    assert response.status_code == 200, response.text
    items: list[dict[str, str]] = response.json()["items"]
    return items


async def test_sign_up_installs_the_starters_as_managed_templates(
    ws_app: FastAPI, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_STARTER_WORKFLOWS", ",".join(DEFAULTS))
    async with _client(ws_app) as owner:
        me = await _register(owner, "Starter Owner", _email("starter"))
        installs = await _installs(owner)
        assert sorted(i["source_ref"] for i in installs) == sorted(DEFAULTS)
        assert {i["source_kind"] for i in installs} == {"gallery"}
        assert {i["imported_by_name"] for i in installs} == {"Starter Owner"}
        flows = (await owner.get("/api/flows")).json()["items"]
        assert len(flows) >= len(DEFAULTS)
        # Managed: every flow they wrote has a base, so gallery updates reach it.
        async with admin_engine.begin() as conn:
            missing = (
                await conn.execute(
                    text(
                        "SELECT count(*) FROM template_install_resources r"
                        " JOIN template_installs i ON i.id = r.install_id"
                        " WHERE i.workspace_id = :ws AND r.kind = 'Flow' AND r.base_hash IS NULL"
                    ),
                    {"ws": me["workspace_id"]},
                )
            ).scalar_one()
        assert missing == 0

        # Joining by invite creates no workspace, so it installs nothing.
        email = _email("starter-joiner")
        invite = await _invite(owner, email)
        async with _client(ws_app) as joiner:
            await _register(joiner, "Joiner", email, token=invite["token"])
        assert len(await _installs(owner)) == len(DEFAULTS)

        # A workspace a member creates starts with them too.
        created = await owner.post("/api/workspaces", json={"name": "Second"}, headers=CSRF)
        assert created.status_code == 201, created.text
        assert created.json()["workspace_id"] != me["workspace_id"]
        assert len(await _installs(owner)) == len(DEFAULTS)


async def test_a_starter_that_fails_is_skipped_and_never_fails_sign_up(
    ws_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_STARTER_WORKFLOWS", "no-such-template, data-stamper")
    async with _client(ws_app) as owner:
        await _register(owner, "Starter Skip", _email("starter-skip"))
        assert [i["source_ref"] for i in await _installs(owner)] == ["data-stamper"]


async def test_an_empty_setting_installs_nothing(
    ws_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_STARTER_WORKFLOWS", "")
    async with _client(ws_app) as owner:
        await _register(owner, "Starter None", _email("starter-none"))
        assert await _installs(owner) == []
