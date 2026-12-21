"""user-profile batch 2: the workspace mail server, the mailer, and changing
the account's email through a mailed link."""

import re
import uuid
from collections.abc import AsyncIterator, Iterator
from email.message import EmailMessage
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.registry import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.profile import Preferences
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform import mailer
from tamtree_server.platform.app import create_app
from tamtree_server.platform.mailer import MailError, SmtpConfig, build_message, vet_address
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio", "Origin": "http://studio.test"}
PASSWORD = "correct horse ok"
ROOT_KEY = bytes(range(32))
SMTP: dict[str, Any] = {
    "host": "smtp.example.com",
    "port": 587,
    "security": "starttls",
    "username": "mailer",
    "password": "s3cret-smtp-pass",
    "from_name": "Tamtree",
    "from_address": "no-reply@example.com",
}


class Outbox:
    def __init__(self) -> None:
        self.sent: list[tuple[SmtpConfig, EmailMessage]] = []
        self.fail: str | None = None

    async def __call__(self, config: SmtpConfig, message: EmailMessage) -> None:
        if self.fail:
            raise MailError(self.fail)
        self.sent.append((config, message))

    def link_token(self) -> str:
        body = self.sent[-1][1].get_content()
        found = re.search(r"/confirm-email\?token=(\S+)", body)
        assert found, body
        return found.group(1)


@pytest.fixture
def outbox() -> Iterator[Outbox]:
    box = Outbox()
    mailer.set_transport(box)
    yield box
    mailer.set_transport(None)


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def email_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="email-settings-test-secret-0123456789"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=("203.0.113.9", 40000))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _register(client: httpx.AsyncClient) -> dict[str, Any]:
    email = f"mail-{uuid.uuid4().hex[:10]}@example.com"
    response = await client.post(
        "/api/auth/register",
        json={"name": "Mail Tester", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    account: dict[str, Any] = response.json() | {"email": email}
    return account


@pytest.fixture
async def api(email_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _client(email_app) as client:
        yield client


# -- mailer (pure) -------------------------------------------------------------


@pytest.mark.parametrize(
    "address", ["169.254.169.254", "fe80::1", "::ffff:169.254.169.254", "fd00:ec2::254", "0.0.0.0"]
)
def test_metadata_and_link_local_addresses_are_refused(address: str) -> None:
    with pytest.raises(MailError):
        vet_address(address)


@pytest.mark.parametrize("address", ["10.0.0.25", "192.168.1.5", "93.184.216.34", "127.0.0.1"])
def test_private_and_public_relays_are_allowed(address: str) -> None:
    vet_address(address)


def test_message_carries_the_from_identity() -> None:
    config = SmtpConfig("h", 587, "starttls", "", "", "Tamtree", "no-reply@example.com")
    message = build_message(config, to="a@example.com", subject="Hi", body="Body")
    assert message["From"] == "Tamtree <no-reply@example.com>"
    assert message["To"] == "a@example.com"
    assert message.get_content().strip() == "Body"


def test_notification_switch() -> None:
    assert mailer.wants_notifications(Preferences())
    assert not mailer.wants_notifications(Preferences(notifications_enabled=False))


# -- settings ------------------------------------------------------------------


async def test_settings_roundtrip_never_returns_the_password(
    api: httpx.AsyncClient, outbox: Outbox
) -> None:
    account = await _register(api)
    empty = (await api.get("/api/settings/email")).json()
    assert empty["configured"] is False
    assert (await api.get("/api/auth/me")).json()["capabilities"]["can_change_email"] is False

    saved = await api.put("/api/settings/email", json=SMTP, headers=CSRF)
    assert saved.status_code == 200, saved.text
    assert SMTP["password"] not in saved.text
    body = saved.json()
    assert (body["configured"], body["has_password"], body["host"]) == (
        True,
        True,
        "smtp.example.com",
    )
    assert (await api.get("/api/auth/me")).json()["capabilities"]["can_change_email"] is True

    # An update without a password keeps the stored one.
    update = {k: v for k, v in SMTP.items() if k != "password"} | {"from_name": "Ops"}
    updated = await api.put("/api/settings/email", json=update, headers=CSRF)
    assert updated.json()["from_name"] == "Ops"
    assert updated.json()["has_password"] is True

    tested = (await api.post("/api/settings/email/test", headers=CSRF)).json()
    assert tested == {"ok": True, "message": f"Sent to {account['email']}"}
    config, message = outbox.sent[-1]
    assert config.password == SMTP["password"]
    assert message["To"] == account["email"]

    # The credentials list shows the mail server but never its password.
    assert SMTP["password"] not in (await api.get("/api/credentials")).text

    assert (await api.delete("/api/settings/email", headers=CSRF)).status_code == 204
    assert (await api.get("/api/settings/email")).json()["configured"] is False


async def test_test_send_reports_the_servers_error(api: httpx.AsyncClient, outbox: Outbox) -> None:
    await _register(api)
    assert (await api.post("/api/settings/email/test", headers=CSRF)).status_code == 409
    await api.put("/api/settings/email", json=SMTP, headers=CSRF)
    outbox.fail = "The mail server rejected the username or password"
    tested = (await api.post("/api/settings/email/test", headers=CSRF)).json()
    assert tested == {"ok": False, "message": outbox.fail}


async def test_the_instance_mail_server_stands_in_for_a_missing_one(
    api: httpx.AsyncClient, outbox: Outbox
) -> None:
    account = await _register(api)
    instance = SmtpConfig("relay.internal", 587, "starttls", "", "", "Ops", "ops@example.com")
    mailer.set_instance_mail(instance)
    try:
        shown = (await api.get("/api/settings/email")).json()
        assert (shown["configured"], shown["instance_fallback"]) == (False, True)
        assert shown["instance_from_address"] == "ops@example.com"
        assert "relay.internal" not in str(shown)
        assert (await api.get("/api/auth/me")).json()["capabilities"]["can_change_email"] is True

        tested = (await api.post("/api/settings/email/test", headers=CSRF)).json()
        assert tested["ok"] is True
        assert outbox.sent[-1][0] == instance

        # The workspace's own server wins once it has one.
        await api.put("/api/settings/email", json=SMTP, headers=CSRF)
        await api.post("/api/settings/email/test", headers=CSRF)
        assert outbox.sent[-1][0].host == "smtp.example.com"
        assert outbox.sent[-1][1]["To"] == account["email"]
    finally:
        mailer.set_instance_mail(None)


@pytest.mark.parametrize(
    "patch",
    [
        {"port": 22},
        {"host": "smtp example.com"},
        {"from_address": "not-an-email"},
        {"security": "tls13"},
        {"from_name": "A\nBcc: x@example.com"},
    ],
)
async def test_settings_reject_bad_input(api: httpx.AsyncClient, patch: dict[str, Any]) -> None:
    await _register(api)
    response = await api.put("/api/settings/email", json=SMTP | patch, headers=CSRF)
    assert response.status_code == 422


async def test_the_dev_mail_catcher_port_is_offered_outside_production(
    api: httpx.AsyncClient,
) -> None:
    await _register(api)
    assert 1025 in (await api.get("/api/settings/email")).json()["allowed_ports"]
    saved = await api.put("/api/settings/email", json=SMTP | {"port": 1025}, headers=CSRF)
    assert saved.status_code == 200
    assert mailer.allowed_ports("prod") == mailer.ALLOWED_PORTS


# -- changing email ------------------------------------------------------------


async def _change(client: httpx.AsyncClient, new_email: str, password: str = PASSWORD) -> Any:
    return await client.post(
        "/api/auth/email/change",
        json={"new_email": new_email, "current_password": password},
        headers=CSRF,
    )


async def _confirm(client: httpx.AsyncClient, token: str) -> Any:
    return await client.post("/api/auth/email/confirm", json={"token": token}, headers=CSRF)


async def test_email_change_end_to_end(email_app: FastAPI, outbox: Outbox) -> None:
    async with _client(email_app) as here, _client(email_app) as elsewhere:
        account = await _register(here)
        await here.put("/api/settings/email", json=SMTP, headers=CSRF)
        login = await elsewhere.post(
            "/api/auth/login", json={"email": account["email"], "password": PASSWORD}, headers=CSRF
        )
        assert login.status_code == 200

        new_email = f"new-{uuid.uuid4().hex[:8]}@example.com"
        asked = await _change(here, new_email)
        assert asked.status_code == 202, asked.text
        assert outbox.sent[-1][1]["To"] == new_email
        assert "http://studio.test/confirm-email?token=" in outbox.sent[-1][1].get_content()
        assert (await here.get("/api/auth/me")).json()["email"] == account["email"]  # not yet

        token = outbox.link_token()
        confirmed = await _confirm(here, token)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json()["email"] == new_email
        assert outbox.sent[-1][1]["To"] == account["email"]  # notice to the old inbox

        assert (await here.get("/api/auth/me")).json()["email"] == new_email
        assert (await elsewhere.get("/api/auth/me")).status_code == 401  # signed out
        assert (await _confirm(here, token)).status_code == 410  # single use


async def test_email_change_needs_the_current_password(
    api: httpx.AsyncClient, outbox: Outbox
) -> None:
    await _register(api)
    await api.put("/api/settings/email", json=SMTP, headers=CSRF)
    assert (await _change(api, "x@example.com", "wrong password!")).status_code == 403
    assert outbox.sent == []


async def test_email_change_without_a_mail_server(api: httpx.AsyncClient, outbox: Outbox) -> None:
    await _register(api)
    response = await _change(api, "x@example.com")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mail_not_configured"


async def test_taken_address_gets_the_same_reply_and_no_mail(
    email_app: FastAPI, outbox: Outbox
) -> None:
    async with _client(email_app) as here, _client(email_app) as other:
        await _register(here)
        existing = await _register(other)
        await here.put("/api/settings/email", json=SMTP, headers=CSRF)
        free = await _change(here, f"free-{uuid.uuid4().hex[:8]}@example.com")
        sent_after_free = len(outbox.sent)
        taken = await _change(here, existing["email"])
        assert (taken.status_code, set(taken.json())) == (free.status_code, set(free.json()))
        assert len(outbox.sent) == sent_after_free


async def test_a_link_only_works_for_the_account_that_asked(
    email_app: FastAPI, outbox: Outbox
) -> None:
    async with _client(email_app) as here, _client(email_app) as thief:
        await _register(here)
        await _register(thief)
        await here.put("/api/settings/email", json=SMTP, headers=CSRF)
        await _change(here, f"new-{uuid.uuid4().hex[:8]}@example.com")
        token = outbox.link_token()
        assert (await _confirm(thief, token)).status_code == 410
        async with _client(email_app) as anonymous:
            assert (await _confirm(anonymous, token)).status_code == 401
        assert (await _confirm(here, token)).status_code == 200


async def test_expired_link_is_refused(
    api: httpx.AsyncClient, outbox: Outbox, admin_engine: AsyncEngine
) -> None:
    account = await _register(api)
    await api.put("/api/settings/email", json=SMTP, headers=CSRF)
    await _change(api, f"new-{uuid.uuid4().hex[:8]}@example.com")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE email_change_requests SET expires_at = now() - interval '1 minute'"
                " WHERE user_id = :id"
            ),
            {"id": account["id"]},
        )
    assert (await _confirm(api, outbox.link_token())).status_code == 410


async def test_send_failure_is_reported_and_leaves_no_pending_link(
    api: httpx.AsyncClient, outbox: Outbox, admin_engine: AsyncEngine
) -> None:
    account = await _register(api)
    await api.put("/api/settings/email", json=SMTP, headers=CSRF)
    outbox.fail = "The mail server replied 550: mailbox unavailable"
    response = await _change(api, f"new-{uuid.uuid4().hex[:8]}@example.com")
    assert response.status_code == 502
    async with admin_engine.begin() as conn:
        pending = (
            await conn.execute(
                text("SELECT count(*) FROM email_change_requests WHERE user_id = :id"),
                {"id": account["id"]},
            )
        ).scalar()
    assert pending == 0


async def test_only_admins_reach_the_mail_server_settings(email_app: FastAPI) -> None:
    async with _client(email_app) as anonymous:
        assert (await anonymous.get("/api/settings/email")).status_code == 401
