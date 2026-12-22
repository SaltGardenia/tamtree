"""Credentials API acceptance: write-only storage, redaction, DEK rotation."""

import json
import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import _NONCE_BYTES, _VERSION_LEGACY, EnvelopeCrypto, _seal
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x09" * 32


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def credentials_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="credentials-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(credentials_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=credentials_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Credentials Tester",
                "email": f"creds-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def _create(api: httpx.AsyncClient, name: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "name": name,
        "type": "api_key",
        "data": {"api_key": "sk-test-secret-value"},
        **overrides,
    }
    response = await api.post("/api/credentials", json=payload, headers=CSRF)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_credential_types_listed(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    items = (await client.get("/api/credentials/types")).json()["items"]
    assert any(item["type"] == "api_key" for item in items)
    # Access keys only: the reserved AssumeRole placeholders are gone.
    (sigv4,) = [item for item in items if item["type"] == "aws_sigv4"]
    assert {field["name"] for field in sigv4["fields"]} == {
        "aws_access_key_id",
        "aws_secret_access_key",
        "aws_session_token",
        "aws_region_name",
    }
    (role,) = [item for item in items if item["type"] == "aws_role"]
    assert "Bedrock models" in role["description"]


async def test_create_list_delete_roundtrip(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create(client, "Stripe")
    assert created["has_secret"] is True
    assert "api_key" not in created
    listed = (await client.get("/api/credentials")).json()["items"]
    assert listed[0]["id"] == created["id"]
    deleted = await client.delete(f"/api/credentials/{created['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await client.get("/api/credentials")).json()["items"] == []


async def test_update_replaces_secret(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create(client, "GitHub")
    updated = (
        await client.put(
            f"/api/credentials/{created['id']}",
            json={"data": {"api_key": "sk-rotated"}},
            headers=CSRF,
        )
    ).json()
    assert updated["has_secret"] is True
    assert "sk-rotated" not in json.dumps(updated)


async def test_responses_never_echo_secrets(
    api: tuple[httpx.AsyncClient, str], caplog: pytest.LogCaptureFixture
) -> None:
    client, _ = api
    secret = "sk-live-never-leak"
    created = await _create(client, "Anthropic", data={"api_key": secret})
    for response in [
        await client.get("/api/credentials"),
        await client.put(
            f"/api/credentials/{created['id']}", json={"name": "Anthropic prod"}, headers=CSRF
        ),
    ]:
        assert secret not in response.text
    assert secret not in caplog.text


async def test_test_connection_without_url(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create(client, "Probe")
    result = (await client.post(f"/api/credentials/{created['id']}/test", headers=CSRF)).json()
    assert result["ok"] is True


async def test_dek_rotation_old_rows_still_decrypt(
    admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'rot', :slug)"),
            {"id": workspace_id, "slug": f"rot-{workspace_id[:8]}"},
        )
        old_dek = secrets.token_bytes(32)
        new_dek = secrets.token_bytes(32)
        await conn.execute(
            text(
                "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version, active)"
                " VALUES (:ws, :dek, 1, false)"
            ),
            {"ws": workspace_id, "dek": _seal(ROOT_KEY, old_dek)},
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version, active)"
                " VALUES (:ws, :dek, 1, true)"
            ),
            {"ws": workspace_id, "dek": _seal(ROOT_KEY, new_dek)},
        )
        # A legacy AAD-less 0x01 row (earlier) must still open without an aad.
        nonce = secrets.token_bytes(_NONCE_BYTES)
        ciphertext = AESGCM(old_dek).encrypt(nonce, b'{"api_key":"old"}', None)
        old_blob = _VERSION_LEGACY + nonce + ciphertext
        assert await crypto.decrypt(conn, workspace_id, old_blob) == '{"api_key":"old"}'


async def test_a_contributed_credential_type_is_listed_and_usable(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """End to end: a plugin's credential type reaches the picker and can
    hold a secret, with no core commit adding it to `CREDENTIAL_TYPES`."""
    from tamtree_plugin_sdk import CredentialFieldSpec, CredentialTypeSpec
    from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_TYPES

    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    registry.register(
        GROUP_CREDENTIAL_TYPES,
        "acme_api",
        CredentialTypeSpec(
            type="acme_api",
            display_name="Acme API",
            description="Token for the Acme API.",
            auth_kind="bearer",
            fields=[CredentialFieldSpec(name="token", label="Token", secret=True)],
        ),
        plugin="tamtree-acme",
    )
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="credentials-test-secret-0123456789ab"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Contrib Tester",
                "email": f"contrib-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text

        items = (await client.get("/api/credentials/types")).json()["items"]
        by_type = {item["type"]: item for item in items}
        assert "api_key" in by_type, "the built-ins must not be displaced"
        contributed = by_type["acme_api"]
        assert contributed["display_name"] == "Acme API"
        assert [field["name"] for field in contributed["fields"]] == ["token"]
        assert contributed["fields"][0]["secret"] is True

        created = await client.post(
            "/api/credentials",
            json={"name": "Acme", "type": "acme_api", "data": {"token": "t0ken"}},
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
        assert created.json()["type"] == "acme_api"
        assert "token" not in created.text


# -- generated fields (the AWS ExternalId) ------------------------------


async def _stored(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace_id: str, credential_id: str
) -> dict[str, str]:
    from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider

    return await EnvelopeEncryptionProvider(app_engine, crypto).get(workspace_id, credential_id)


_ROLE = "arn:aws:iam::123456789012:role/tamtree-functions"


async def test_a_generated_field_is_written_by_tamtree_on_create(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client, workspace_id = api
    first = await _create(client, "AWS a", type="aws_role", data={"role_arn": _ROLE})
    second = await _create(client, "AWS b", type="aws_role", data={"role_arn": _ROLE})
    one = await _stored(app_engine, crypto, workspace_id, first["id"])
    two = await _stored(app_engine, crypto, workspace_id, second["id"])
    assert one["external_id"].startswith("tamtree-")
    # Per connection, not per workspace: a second connection to the same role
    # does not match the trust policy written for the first.
    assert one["external_id"] != two["external_id"]


async def test_a_generated_field_cannot_be_chosen_by_the_client(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    response = await client.post(
        "/api/credentials",
        json={
            "name": "AWS",
            "type": "aws_role",
            "data": {"role_arn": _ROLE, "external_id": "someone-elses-id"},
        },
        headers=CSRF,
    )
    assert response.status_code == 422
    assert "set by Tamtree" in response.text


async def test_an_update_keeps_the_generated_field(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client, workspace_id = api
    created = await _create(client, "AWS", type="aws_role", data={"role_arn": _ROLE})
    before = await _stored(app_engine, crypto, workspace_id, created["id"])
    moved = _ROLE.replace("tamtree-functions", "tamtree-v2")
    updated = await client.put(
        f"/api/credentials/{created['id']}", json={"data": {"role_arn": moved}}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    after = await _stored(app_engine, crypto, workspace_id, created["id"])
    assert after == {**before, "role_arn": moved}

    changed = await client.put(
        f"/api/credentials/{created['id']}",
        json={"data": {"role_arn": moved, "external_id": "tamtree-mine"}},
        headers=CSRF,
    )
    assert changed.status_code == 422


async def test_hosted_refuses_a_role_in_its_own_account_at_save(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The mistake surfaces where it is made, not only at Test.
    from tamtree_nodes.functions import aws_identity

    client, _ = api
    monkeypatch.setenv("TAMTREE_DEPLOYMENT_PROFILE", "hosted")
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::111122223333:role/tamtree")
    aws_identity.clear_cache()
    own = "arn:aws:iam::111122223333:role/internal-tooling"
    refused = await client.post(
        "/api/credentials",
        json={"name": "AWS own", "type": "aws_role", "data": {"role_arn": own}},
        headers=CSRF,
    )
    assert refused.status_code == 422
    assert "this install's own AWS account" in refused.text

    created = await _create(client, "AWS theirs", type="aws_role", data={"role_arn": _ROLE})
    moved = await client.put(
        f"/api/credentials/{created['id']}", json={"data": {"role_arn": own}}, headers=CSRF
    )
    assert moved.status_code == 422
    # Saved before the role exists is still fine.
    await _create(client, "AWS later", type="aws_role", data={})


# -- Credential setup ---------------------------------------------------


async def test_every_type_lists_its_effective_setup(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    items = {
        item["type"]: item for item in (await client.get("/api/credentials/types")).json()["items"]
    }
    assert [(s["id"], s["stage"]) for s in items["api_key"]["setup"]] == [("secret", "create")]
    assert [(s["id"], s["action"]) for s in items["oauth2"]["setup"]] == [
        ("secret", None),
        ("connect", "authorize"),
    ]
    # The region is asked on the new form; the rest waits for the save.
    assert [(s["id"], s["stage"]) for s in items["aws_role"]["setup"]] == [
        ("region", "create"),
        ("create-role", "setup"),
        ("connect", "setup"),
        ("test", "setup"),
    ]


async def test_an_aws_role_is_listed_as_pending_until_connected(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client, workspace_id = api
    created = await _create(client, "AWS later", type="aws_role", data={"region": "eu-west-1"})
    assert created["setup_pending"] == "connect"
    (listed,) = [
        c
        for c in (await client.get("/api/credentials")).json()["items"]
        if c["id"] == created["id"]
    ]
    assert listed["setup_pending"] == "connect"

    before = await _stored(app_engine, crypto, workspace_id, created["id"])
    patched = await client.patch(
        f"/api/credentials/{created['id']}/data", json={"data": {"role_arn": _ROLE}}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["setup_pending"] is None
    # A merge, not a replace: the region and the generated External ID survive.
    after = await _stored(app_engine, crypto, workspace_id, created["id"])
    assert after == {**before, "role_arn": _ROLE}


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"external_id": "tamtree-mine"}, "set by Tamtree"),
        ({"nope": "x"}, "unknown credential field"),
        ({"role_arn": "  "}, "is required"),
    ],
)
async def test_a_setup_write_refuses_what_put_refuses(
    api: tuple[httpx.AsyncClient, str], data: dict[str, str], message: str
) -> None:
    client, _ = api
    created = await _create(client, "AWS", type="aws_role", data={})
    response = await client.patch(
        f"/api/credentials/{created['id']}/data", json={"data": data}, headers=CSRF
    )
    assert response.status_code == 422
    assert message in response.text


async def test_a_setup_step_renders_from_the_stored_fields(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::111122223333:role/tamtree")
    monkeypatch.delenv("TAMTREE_AWS_TEMPLATE_URL", raising=False)
    client, _ = api
    created = await _create(client, "AWS", type="aws_role", data={"region": "eu-west-1"})
    base = f"/api/credentials/{created['id']}/setup"

    role = await client.get(f"{base}/create-role", params={"choice": "bedrock"})
    assert role.status_code == 200, role.text
    (command,) = [b for b in role.json() if b["kind"] == "command"]
    assert "--region eu-west-1 --profile <profile>" in command["value"]
    assert "'BedrockModels=*'" in command["value"]
    assert "--stack-name tamtree-bedrock-" in command["value"]
    # An unknown choice falls back to the step's default, the Lambda role.
    fallback = await client.get(f"{base}/create-role", params={"choice": "everything"})
    (default,) = [b for b in fallback.json() if b["kind"] == "command"]
    assert "BedrockModels" not in default["value"]

    connect = await client.get(f"{base}/connect")
    (howto,) = connect.json()
    assert howto["kind"] == "howto"
    assert "describe-stacks --stack-name tamtree-functions-" in str(howto)
    # `connect` has no choice of its own; it is sent the one `create-role` made.
    connect = await client.get(f"{base}/connect", params={"choice": "bedrock"})
    assert "describe-stacks --stack-name tamtree-bedrock-" in str(connect.json())

    assert (await client.get(f"{base}/nope")).status_code == 404
    assert (await client.get(f"{base}/test")).json() == []


async def test_a_roles_purpose_is_stored_and_the_steps_open_on_it(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The choice is the connection's, not the page's: someone who made a
    Bedrock role and comes back is not shown the Lambda template."""
    monkeypatch.setenv("TAMTREE_AWS_PRINCIPAL_ARN", "arn:aws:iam::111122223333:role/tamtree")
    monkeypatch.delenv("TAMTREE_AWS_TEMPLATE_URL", raising=False)
    client, _ = api
    created = await _create(client, "AWS", type="aws_role", data={"region": "eu-west-1"})
    base = f"/api/credentials/{created['id']}"

    async def purpose() -> dict[str, object]:
        fields = (await client.get(f"{base}/fields")).json()
        return next(field for field in fields if field["name"] == "purpose")

    assert await purpose() == {"name": "purpose", "stored": False, "preview": None}
    refused = await client.patch(
        f"{base}/data", json={"data": {"purpose": "everything"}}, headers=CSRF
    )
    assert refused.status_code == 422 and "must be one of" in refused.text

    saved = await client.patch(f"{base}/data", json={"data": {"purpose": "bedrock"}}, headers=CSRF)
    assert saved.status_code == 200, saved.text
    # Stored beside the region, which it did not replace — and it finishes nothing.
    assert await purpose() == {"name": "purpose", "stored": True, "preview": "bedrock"}
    assert saved.json()["setup_pending"] == "connect"

    # With no choice sent, both steps follow what is stored.
    role = (await client.get(f"{base}/setup/create-role")).json()
    (command,) = [b for b in role if b["kind"] == "command"]
    assert "--stack-name tamtree-bedrock-" in command["value"]
    assert "--template-file tamtree-bedrock-role.yaml " in command["value"]
    assert "--region eu-west-1 " in command["value"]
    connect = (await client.get(f"{base}/setup/connect")).json()
    assert "describe-stacks --stack-name tamtree-bedrock-" in str(connect)
    # A choice that is sent still wins: the page is ahead of the save.
    every = (await client.get(f"{base}/setup/create-role", params={"choice": "all"})).json()
    assert "--stack-name tamtree-functions-all-" in str(every)


async def test_a_purpose_tamtree_does_not_offer_is_refused_on_create(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    response = await client.post(
        "/api/credentials",
        json={"name": "AWS", "type": "aws_role", "data": {"purpose": "everything"}},
        headers=CSRF,
    )
    assert response.status_code == 422 and "must be one of" in response.text


async def test_a_plain_credentials_setup_shows_no_secret(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    created = await _create(client, "Stripe")
    assert created["setup_pending"] is None
    response = await client.get(f"/api/credentials/{created['id']}/setup/secret")
    assert response.status_code == 200
    assert "sk-test-secret-value" not in response.text


async def test_stored_fields_show_plain_values_and_mask_the_rest(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    role = await _create(
        client, "AWS shown", type="aws_role", data={"role_arn": _ROLE, "region": "eu-west-1"}
    )
    fields = {
        f["name"]: f for f in (await client.get(f"/api/credentials/{role['id']}/fields")).json()
    }
    assert "external_id" not in fields
    assert fields["region"] == {"name": "region", "stored": True, "preview": "eu-west-1"}
    assert fields["role_arn"]["stored"] is True
    assert fields["role_arn"]["preview"] == "••••••••" + _ROLE[-4:]

    key = await _create(client, "Stripe shown")
    response = await client.get(f"/api/credentials/{key['id']}/fields")
    assert "sk-test-secret-value" not in response.text
    by_name = {f["name"]: f for f in response.json()}
    assert by_name["api_key"] == {"name": "api_key", "stored": True, "preview": None}


# -- sheet-records 3b: the workspace's Google bot ---------------------------------------


async def test_a_google_bot_connection_stores_the_workspaces_bot(
    api: tuple[httpx.AsyncClient, str],
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tamtree_nodes.google import identity as google_identity

    asked: list[tuple[str, str]] = []

    async def made(http: Any, *, workspace_id: str, project: str) -> str:
        asked.append((workspace_id, project))
        return f"{google_identity.bot_account_id(workspace_id)}@{project}.iam.gserviceaccount.com"

    monkeypatch.setattr(google_identity, "ensure_workspace_bot", made)
    monkeypatch.setenv("TAMTREE_GOOGLE_BOT_PROJECT", "bots")
    client, workspace_id = api
    created = await _create(client, "Google bot", type="google_workspace_bot", data={})
    stored = await _stored(app_engine, crypto, workspace_id, created["id"])
    assert asked == [(workspace_id, "bots")]
    assert google_identity.is_workspace_bot(stored["client_email"], workspace_id)
    types = (await client.get("/api/credentials/types")).json()["items"]
    assert "google_workspace_bot" in {t["type"] for t in types}


async def test_without_a_bot_project_the_google_bot_is_not_offered(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TAMTREE_GOOGLE_BOT_PROJECT", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    client, _ = api
    types = (await client.get("/api/credentials/types")).json()["items"]
    assert "google_workspace_bot" not in {t["type"] for t in types}
    response = await client.post(
        "/api/credentials",
        json={"name": "Google bot", "type": "google_workspace_bot", "data": {}},
        headers=CSRF,
    )
    assert response.status_code == 422
    assert "no Google bot" in response.text


# -- a model profile's key, edited on the Credentials page ------------------------------


async def test_a_model_profiles_bare_key_can_be_saved_from_the_credentials_page(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    """A model profile stores its key as the bare string; the Credentials page
    lists that row and merge-saves into it. That save used to 500 on parsing the
    stored key as JSON — and once saved, the profile must still get a bare key."""
    from tamtree_server.auth.crypto import credential_aad
    from tamtree_server.models.resolver import _profile_credential

    client, workspace_id = api
    created = await _create(client, "Profile key")
    credential_id = created["id"]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(
            conn, workspace_id, "sk-or-v1-bare", aad=credential_aad(workspace_id, credential_id)
        )
        await conn.execute(
            text("UPDATE credentials SET data_enc = :blob WHERE id = :id"),
            {"blob": blob, "id": credential_id},
        )

    fields = await client.get(f"/api/credentials/{credential_id}/fields")
    assert fields.status_code == 200, fields.text
    by_name = {f["name"]: f for f in fields.json()}
    assert by_name["api_key"] == {"name": "api_key", "stored": True, "preview": None}

    saved = await client.patch(
        f"/api/credentials/{credential_id}/data",
        json={"data": {"api_key": "sk-or-v1-new"}},
        headers=CSRF,
    )
    assert saved.status_code == 200, saved.text

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        stored = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"), {"id": credential_id}
            )
        ).scalar_one()
        plaintext = await crypto.decrypt(
            conn, workspace_id, stored, aad=credential_aad(workspace_id, credential_id)
        )
    assert json.loads(plaintext) == {"api_key": "sk-or-v1-new"}
    api_key, _, _ = _profile_credential("api_key", credential_id, plaintext, {})
    assert api_key == "sk-or-v1-new"
