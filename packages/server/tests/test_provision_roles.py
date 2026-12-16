"""Batch 1: `tamtree db provision-roles` gives a non-owner runtime role
a LOGIN from the password embedded in its runtime URL, run as the owner.

Exercised against `tamtree_ai` (created NOLOGIN by migration 0002 and not used by
any other fixture) so provisioning it can't disturb the session-scoped
`tamtree_app` / `tamtree_engine` logins the rest of the suite depends on."""

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from tamtree_server.cli.db import _provision_roles
from tamtree_server.db import create_engine


async def test_provision_roles_mints_a_login(
    migrated_db: str, admin_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    password = "ai-provisioned-pw"  # test-container-only
    ai_url = str(make_url(admin_url).set(username="tamtree_ai", password=password))

    monkeypatch.setenv("TAMTREE_DATABASE_URL", admin_url)
    # Put the ai role in the runtime slot for the test — provision-roles reads
    # the runtime + engine URLs and provisions any allowlisted non-owner role.
    monkeypatch.setenv("TAMTREE_DATABASE_URL_RUNTIME", ai_url)
    monkeypatch.delenv("TAMTREE_ENGINE_DATABASE_URL", raising=False)

    await asyncio.to_thread(_provision_roles)

    # The role can now log in with the provisioned password and is NOBYPASSRLS.
    engine = create_engine(ai_url)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT current_user AS u, rolsuper, rolbypassrls "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).one()
        assert row.u == "tamtree_ai"
        assert row.rolsuper is False
        assert row.rolbypassrls is False
    finally:
        await engine.dispose()


async def test_provision_roles_never_touches_the_owner(
    migrated_db: str, admin_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A runtime URL that (mis)names the owner must be ignored — the allowlist +
    # owner check mean provision-roles can only ever LOGIN-enable the non-owner
    # runtime roles, never the superuser.
    owner_url = str(make_url(admin_url).set(password="should-not-be-applied"))
    monkeypatch.setenv("TAMTREE_DATABASE_URL", admin_url)
    monkeypatch.setenv("TAMTREE_DATABASE_URL_RUNTIME", owner_url)
    monkeypatch.delenv("TAMTREE_ENGINE_DATABASE_URL", raising=False)

    # No-op: the owner password is left unchanged, so its login still works.
    await asyncio.to_thread(_provision_roles)

    engine = create_engine(admin_url)
    try:
        async with engine.connect() as conn:
            assert (await conn.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await engine.dispose()
