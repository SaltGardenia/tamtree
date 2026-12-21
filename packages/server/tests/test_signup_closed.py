"""After the first account, sign-up
without an invite is refused unless the operator opts in."""

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from tamtree_server.auth import session as auth
from tamtree_server.v1.api import ApiError

from .test_workspace_api import CSRF, _client, _email, _invite, _register, owner, ws_app


async def test_a_stranger_cannot_sign_up_once_the_instance_has_accounts(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    studio, workspace_id = owner  # the instance has an account now
    monkeypatch.setenv("TAMTREE_ALLOW_OPEN_SIGNUP", "false")
    email = _email("closed-invited")
    invite = await _invite(studio, email)

    async with _client(ws_app) as stranger:
        refused = await stranger.post(
            "/api/auth/register",
            json={"name": "Stranger", "email": _email("closed"), "password": "correct horse ok"},
            headers=CSRF,
        )
        assert refused.status_code == 403, refused.text
        assert "invitation" in refused.json()["error"]["message"]

    async with _client(ws_app) as joiner:  # an invite still gets in
        me = await _register(joiner, "Invited", email, token=invite["token"])
        assert me["workspace_id"] == workspace_id


async def test_open_signup_is_an_explicit_opt_in(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_ALLOW_OPEN_SIGNUP", "true")
    async with _client(ws_app) as stranger:
        me = await _register(stranger, "Opted In", _email("open"))
        assert me["role"] == "owner"


class _Conn:
    """Answers the advisory lock and the EXISTS, recording what was asked."""

    def __init__(self, has_accounts: bool) -> None:
        self.has_accounts = has_accounts
        self.sql: list[str] = []

    async def execute(self, statement: Any, params: Any = None) -> Any:
        self.sql.append(str(statement))
        has = self.has_accounts

        class _Result:
            def scalar_one(self) -> bool:
                return has

        return _Result()


async def test_the_first_account_is_allowed_under_a_lock() -> None:
    conn = _Conn(has_accounts=False)
    await auth._require_first_account(conn)
    assert "pg_advisory_xact_lock" in conn.sql[0]


async def test_a_later_account_is_refused() -> None:
    with pytest.raises(ApiError) as raised:
        await auth._require_first_account(_Conn(has_accounts=True))
    assert raised.value.status == 403


def test_the_default_is_closed() -> None:
    from tamtree_server.platform.settings import Settings

    assert Settings.model_fields["allow_open_signup"].default is False


__all__ = ["owner", "ws_app"]  # fixtures shared with test_workspace_api


def test_webhook_links_use_their_own_origin_when_set() -> None:
    """Resume and test-capture links follow TAMTREE_WEBHOOK_PUBLIC_URL."""
    from tamtree_server.platform.settings import Settings

    same = Settings.model_validate({"TAMTREE_PUBLIC_URL": "https://studio.example"})
    assert same.webhook_url() == "https://studio.example"
    split = Settings.model_validate(
        {
            "TAMTREE_PUBLIC_URL": "https://studio.example",
            "TAMTREE_WEBHOOK_PUBLIC_URL": "https://hooks.example",
        }
    )
    assert split.webhook_url() == "https://hooks.example"
