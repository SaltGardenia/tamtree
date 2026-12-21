"""The authenticator-app second factor (`mfa.py`): RFC 6238 codes, enrolment,
the two-step sign-in, replay and throttling, recovery codes, turning it off,
the owner reset, and root-key rotation of the sealed secret."""

import base64
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.mfa import RECOVERY_CODE_COUNT, TOTP_PERIOD_S, match_totp, totp_code
from tamtree_server.auth.session import (
    MFA_PENDING_COOKIE,
    SESSION_COOKIE,
    AuthDeps,
    _mint_mfa_pending,
)
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

JWT_SECRET = "mfa-test-secret-0123456789abcdef"
CSRF = {"X-Tamtree-Client": "studio"}
PASSWORD = "correct horse ok"


# -- RFC 6238 -------------------------------------------------------------------

RFC_SECRET = b"12345678901234567890"


@pytest.mark.parametrize(
    ("unix_time", "expected"),
    # RFC 6238 appendix B, SHA-1, last six of the eight digits.
    [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"), (1234567890, "005924")],
)
def test_rfc_6238_vectors(unix_time: int, expected: str) -> None:
    assert totp_code(RFC_SECRET, unix_time // TOTP_PERIOD_S) == expected


def test_a_code_matches_one_step_either_side_and_never_an_older_one() -> None:
    now = 1_700_000_000.0
    step = int(now // TOTP_PERIOD_S)
    for drift in (-1, 0, 1):
        code = totp_code(RFC_SECRET, step + drift)
        assert match_totp(RFC_SECRET, code, now=now) == step + drift
    assert match_totp(RFC_SECRET, totp_code(RFC_SECRET, step + 2), now=now) is None
    assert match_totp(RFC_SECRET, totp_code(RFC_SECRET, step - 2), now=now) is None
    # Replay: a step at or before the last one used is refused.
    code = totp_code(RFC_SECRET, step)
    assert match_totp(RFC_SECRET, code, now=now, last_used_step=step) is None
    assert match_totp(RFC_SECRET, code, now=now, last_used_step=step - 1) == step
    assert match_totp(RFC_SECRET, "12345", now=now) is None
    assert match_totp(RFC_SECRET, "abcdef", now=now) is None
    spaced = f"{code[:3]} {code[3:]}"
    assert match_totp(RFC_SECRET, spaced, now=now) == step


# -- fixtures -------------------------------------------------------------------


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(secrets.token_bytes(32))


@pytest.fixture
def mfa_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET, crypto=crypto),
    )
    app.state.registry = registry
    return app


@pytest.fixture
async def clients(mfa_app: FastAPI) -> AsyncIterator[Any]:
    opened: list[httpx.AsyncClient] = []

    def make() -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=mfa_app, client=("203.0.113.9", 40000))
        client = httpx.AsyncClient(transport=transport, base_url="http://studio")
        opened.append(client)
        return client

    yield make
    for client in opened:
        await client.aclose()


def _email() -> str:
    return f"mfa-{uuid.uuid4().hex[:10]}@example.com"


async def _register(client: httpx.AsyncClient, email: str) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/register",
        json={"name": "Ada", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _login(client: httpx.AsyncClient, email: str) -> httpx.Response:
    client.cookies.clear()
    return await client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF
    )


def _step() -> int:
    return int(time.time() // TOTP_PERIOD_S)


def _secret(start: dict[str, Any]) -> bytes:
    raw = str(start["secret"])
    return base64.b32decode(raw + "=" * (-len(raw) % 8))


def _wrong_code(secret: bytes) -> str:
    valid = {totp_code(secret, _step() + drift) for drift in (-1, 0, 1, 2)}
    return next(c for c in ("000000", "111111", "222222", "333333", "444444") if c not in valid)


async def _enrol(client: httpx.AsyncClient) -> tuple[bytes, list[str]]:
    """Turn the factor on for the signed-in account. Returns its secret and
    recovery codes; the confirm used the current step's code."""
    start = await client.post("/api/auth/mfa/totp/start", json={"password": PASSWORD}, headers=CSRF)
    assert start.status_code == 200, start.text
    body = start.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/Tamtree%3A")
    assert f"secret={body['secret']}" in body["otpauth_uri"]
    secret = _secret(body)
    confirm = await client.post(
        "/api/auth/mfa/totp/confirm", json={"code": totp_code(secret, _step())}, headers=CSRF
    )
    assert confirm.status_code == 200, confirm.text
    codes = confirm.json()["recovery_codes"]
    assert len(codes) == RECOVERY_CODE_COUNT == len(set(codes))
    return secret, codes


async def _verify(client: httpx.AsyncClient, **body: str) -> httpx.Response:
    return await client.post("/api/auth/mfa/verify", json=body, headers=CSRF)


# -- enrolment ------------------------------------------------------------------


async def test_enrolment_needs_the_password_and_a_working_code(clients: Any) -> None:
    client = clients()
    await _register(client, _email())

    status = await client.get("/api/auth/mfa")
    assert status.json() == {"enabled": False, "enabled_at": None, "recovery_codes_left": 0}

    refused = await client.post(
        "/api/auth/mfa/totp/start", json={"password": "not my password"}, headers=CSRF
    )
    assert refused.status_code == 403

    start = await client.post("/api/auth/mfa/totp/start", json={"password": PASSWORD}, headers=CSRF)
    secret = _secret(start.json())
    wrong = await client.post(
        "/api/auth/mfa/totp/confirm", json={"code": _wrong_code(secret)}, headers=CSRF
    )
    assert wrong.status_code == 422
    assert (await client.get("/api/auth/mfa")).json()["enabled"] is False

    confirm = await client.post(
        "/api/auth/mfa/totp/confirm", json={"code": totp_code(secret, _step())}, headers=CSRF
    )
    assert confirm.status_code == 200, confirm.text
    # The session that turned it on keeps working (it got a fresh cookie).
    status = (await client.get("/api/auth/mfa")).json()
    assert status["enabled"] is True and status["recovery_codes_left"] == RECOVERY_CODE_COUNT

    again = await client.post("/api/auth/mfa/totp/start", json={"password": PASSWORD}, headers=CSRF)
    assert again.status_code == 409


async def test_turning_it_on_signs_out_other_sessions(clients: Any) -> None:
    first, second = clients(), clients()
    email = _email()
    await _register(first, email)
    assert (await _login(second, email)).status_code == 200
    await _enrol(first)
    assert (await second.get("/api/auth/me")).status_code == 401
    assert (await first.get("/api/auth/me")).status_code == 200


# -- the two-step sign-in -------------------------------------------------------


async def test_password_then_code_signs_in_and_a_replayed_code_is_refused(
    clients: Any, admin_engine: AsyncEngine
) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    secret, _ = await _enrol(client)

    first = await _login(client, email)
    assert first.status_code == 200
    assert first.json() == {"mfa_required": True}
    assert SESSION_COOKIE not in client.cookies
    assert MFA_PENDING_COOKIE in client.cookies
    assert (await client.get("/api/auth/me")).status_code == 401

    # The confirm used the current step, so it cannot sign in again.
    replayed = await _verify(client, code=totp_code(secret, _step()))
    assert replayed.status_code == 401

    code = totp_code(secret, _step() + 1)
    signed_in = await _verify(client, code=code)
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json()["id"] == registered["id"]
    assert MFA_PENDING_COOKIE not in client.cookies
    assert (await client.get("/api/auth/me")).status_code == 200

    # The same code again, on a fresh password step: refused.
    await _login(client, email)
    assert (await _verify(client, code=code)).status_code == 401

    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT outcome, metadata FROM audit_log WHERE action = 'auth.login'"
                    " AND target_id = :id ORDER BY created_at"
                ),
                {"id": registered["id"]},
            )
        ).all()
    assert any(r.outcome == "success" and r.metadata.get("second_factor") == "totp" for r in rows)
    assert any(
        r.outcome == "denied" and r.metadata.get("reason") == "bad_second_factor" for r in rows
    )


async def test_a_recovery_code_signs_in_once(clients: Any) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    _, codes = await _enrol(client)

    await _login(client, email)
    # Case and the hyphen do not matter.
    squashed = codes[0].upper().replace("-", "")
    assert (await _verify(client, recovery_code=squashed)).status_code == 200
    assert (await client.get("/api/auth/mfa")).json()["recovery_codes_left"] == 9

    await _login(client, email)
    assert (await _verify(client, recovery_code=codes[0])).status_code == 401
    assert (await _verify(client, recovery_code=codes[1])).status_code == 200


async def test_wrong_codes_are_throttled_per_account(clients: Any) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    secret, _ = await _enrol(client)
    await _login(client, email)
    wrong = _wrong_code(secret)
    for _ in range(10):
        assert (await _verify(client, code=wrong)).status_code == 401
    # Now even the right code waits out the window.
    throttled = await _verify(client, code=totp_code(secret, _step() + 1))
    assert throttled.status_code == 429


async def test_verify_needs_a_pending_sign_in_and_exactly_one_kind_of_code(
    clients: Any,
) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    secret, _ = await _enrol(client)

    # A session cookie is not a pending sign-in.
    assert (await _verify(client, code=totp_code(secret, _step() + 1))).status_code == 401
    client.cookies.clear()
    assert (await _verify(client, code="123456")).status_code == 401

    await _login(client, email)
    assert (await _verify(client)).status_code == 422
    both = await _verify(client, code="123456", recovery_code="abcde-fghjk")
    assert both.status_code == 422


async def test_the_pending_token_is_never_a_session(clients: Any, mfa_app: FastAPI) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    await _enrol(client)
    pending = _mint_mfa_pending(mfa_app.state.auth, user_id=registered["id"], tv=1)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, pending)
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_a_password_change_ends_a_pending_sign_in(
    clients: Any, admin_engine: AsyncEngine
) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    secret, _ = await _enrol(client)
    await _login(client, email)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET token_version = token_version + 1 WHERE id = :id"),
            {"id": registered["id"]},
        )
    assert (await _verify(client, code=totp_code(secret, _step() + 1))).status_code == 401


async def test_an_invite_carries_through_the_second_step(clients: Any) -> None:
    owner, invitee = clients(), clients()
    await _register(owner, _email())
    email = _email()
    await _register(invitee, email)
    secret, _ = await _enrol(invitee)
    invite = await owner.post(
        "/api/workspaces/invites", json={"email": email, "role": "editor"}, headers=CSRF
    )
    assert invite.status_code == 201, invite.text
    token = invite.json()["token"]

    invitee.cookies.clear()
    first = await invitee.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD, "invite_token": token},
        headers=CSRF,
    )
    assert first.json() == {"mfa_required": True}
    me = await _verify(invitee, code=totp_code(secret, _step() + 1), invite_token=token)
    assert me.status_code == 200, me.text
    assert me.json()["workspace_id"] == (await owner.get("/api/auth/me")).json()["workspace_id"]


# -- turning it off -------------------------------------------------------------


async def test_turning_it_off_needs_proof(clients: Any) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    _, codes = await _enrol(client)

    refused = await client.post(
        "/api/auth/mfa/disable", json={"password": "not my password"}, headers=CSRF
    )
    assert refused.status_code == 403
    assert (await client.get("/api/auth/mfa")).json()["enabled"] is True

    off = await client.post("/api/auth/mfa/disable", json={"recovery_code": codes[0]}, headers=CSRF)
    assert off.status_code == 204, off.text
    assert (await client.get("/api/auth/mfa")).json() == {
        "enabled": False,
        "enabled_at": None,
        "recovery_codes_left": 0,
    }
    assert (await _login(client, email)).json()["email"] == email  # a session again

    await _enrol(client)
    off = await client.post("/api/auth/mfa/disable", json={"password": PASSWORD}, headers=CSRF)
    assert off.status_code == 204
    assert (
        await client.post("/api/auth/mfa/disable", json={"password": PASSWORD}, headers=CSRF)
    ).status_code == 409


# -- owner reset ----------------------------------------------------------------


async def test_an_owner_resets_a_members_factor(clients: Any, admin_engine: AsyncEngine) -> None:
    owner, admin, member = clients(), clients(), clients()
    await _register(owner, _email())
    admin_email, member_email = _email(), _email()
    await _register(admin, admin_email)
    member_me = await _register(member, member_email)
    for email, role in ((admin_email, "admin"), (member_email, "editor")):
        added = await owner.post(
            "/api/workspaces/members", json={"email": email, "role": role}, headers=CSRF
        )
        assert added.status_code == 201, added.text
    # The admin signs in again to hold the new membership in its session.
    owner_ws = (await owner.get("/api/auth/me")).json()["workspace_id"]
    await _login(admin, admin_email)
    switched = await admin.post(
        "/api/auth/workspaces/switch", json={"workspace_id": owner_ws}, headers=CSRF
    )
    assert switched.status_code == 200, switched.text

    await _enrol(member)
    path = f"/api/workspaces/members/{member_me['id']}/mfa/reset"

    assert (await admin.post(path, headers=CSRF)).status_code == 403  # owner only
    reset = await owner.post(path, headers=CSRF)
    assert reset.status_code == 204, reset.text
    assert (await member.get("/api/auth/me")).status_code == 401  # sessions revoked
    assert (await _login(member, member_email)).json()["email"] == member_email
    assert (await owner.post(path, headers=CSRF)).status_code == 409  # nothing left to reset
    stranger = f"/api/workspaces/members/{uuid.uuid4()}/mfa/reset"
    assert (await owner.post(stranger, headers=CSRF)).status_code == 404

    async with admin_engine.connect() as conn:
        audited = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM audit_log WHERE action = 'member.mfa_reset'"
                    " AND target_id = :id AND outcome = 'success'"
                ),
                {"id": member_me["id"]},
            )
        ).scalar_one()
    assert audited == 1


# -- root-key rotation ----------------------------------------------------------


async def test_rotate_root_reseals_the_secret(
    clients: Any, mfa_app: FastAPI, app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    secret, _ = await _enrol(client)

    old_key = crypto._root_key
    rotated = EnvelopeCrypto(secrets.token_bytes(32), previous_root_key=old_key)
    # Scoped to this account: other tests' rows sit under other keys.
    scope = [registered["id"]]
    assert await rotated.reseal_account_secrets(app_engine, user_ids=scope) == 1
    assert await rotated.reseal_account_secrets(app_engine, user_ids=scope) == 0

    # The new key alone now opens it.
    mfa_app.state.auth.crypto = EnvelopeCrypto(rotated._root_key)
    await _login(client, email)
    assert (await _verify(client, code=totp_code(secret, _step() + 1))).status_code == 200
