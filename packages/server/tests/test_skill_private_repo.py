"""Skills from a private repository: the credential binding.

The defect this closes: a private import worked exactly once. The first fetch
ran off the request body, which carried `https://token@host/...`; the *stored*
`repo_url` is redacted, so every later check-upstream and update fetched
anonymously and failed with "could not reach". The credential now lives in the
envelope-encrypted `credentials` table and is resolved at each fetch.

The invariant these tests exist for is: **the secret lands in exactly one
place.** Not the ref row, not the URL, not a response, not an error body.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import SkillDocument
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.platform.host_services import ServerHostServices
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x0b" * 32
PASSWORD = "ghp_averysecrettokenvalue"

CLEAN_SKILL = """---
name: private-skill
description: A skill that lives in a private repository.
---

Do helpful things, privately.
"""


class _RecordingSource:
    """A `git`-kind stub that keeps the config it was handed.

    The point is not to test git — it is to pin what the *server* injects, which
    is the seam the credential crosses."""

    kind = "git"
    name = "git"

    def __init__(self) -> None:
        self.configs: list[dict[str, Any]] = []

    async def fetch(self, config: dict[str, Any]) -> list[SkillDocument]:
        self.configs.append(dict(config))
        return [
            SkillDocument(
                name="private-skill",
                content_md=CLEAN_SKILL,
                source_ref="https://github.com/acme/private@HEAD:SKILL.md",
                source_commit="b" * 40,
            )
        ]


class _PluginSource(_RecordingSource):
    """A third-party source of some other kind — the one thing `git` is not.

    Reachable only because the tests register it: v1 ships `git` alone, which is
    why nothing caught a `credential_id` sent with another source being resolved
    and injected here (finding 5)."""

    kind = "plugin"
    name = "notion"


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def source() -> _RecordingSource:
    return _RecordingSource()


def _app(
    engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    source: _RecordingSource,
    plugin_source: _PluginSource | None = None,
) -> FastAPI:
    configure_credentials(engine=engine, crypto=crypto)
    host = ServerHostServices(settings=Settings(), engine=engine)
    registry = PluginRegistry(host=host)
    host.bind(registry)
    registry.discover()
    registry.register("tamtree.skill_sources", "git", source, plugin="test-private")
    registry.register(
        "tamtree.skill_sources",
        "notion",
        plugin_source or _PluginSource(),
        plugin="test-private",
    )
    return create_app(
        V1Deps(
            db=engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=engine, jwt_secret="private-repo-secret-0123456789abc"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    response = await client.post(
        "/api/auth/register",
        json={
            "name": "Private Repo Tester",
            "email": f"priv-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return client, str(response.json()["workspace_id"])


@pytest.fixture
def plugin_source() -> _PluginSource:
    return _PluginSource()


@pytest.fixture
async def api(
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    source: _RecordingSource,
    plugin_source: _PluginSource,
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(_app(app_engine, crypto, source, plugin_source))
    try:
        yield client, workspace_id
    finally:
        await client.aclose()


async def _basic_auth_credential(client: httpx.AsyncClient, name: str = "Acme GitHub") -> str:
    response = await client.post(
        "/api/credentials",
        json={
            "name": name,
            "type": "basic_auth",
            "data": {"username": "acme-bot", "password": PASSWORD},
        },
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _ref(engine: AsyncEngine, skill_id: str) -> Any:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT * FROM skill_source_refs WHERE skill_id = :id"),
                {"id": skill_id},
            )
        ).first()
    assert row is not None, "expected a provenance row"
    return row


async def _import(client: httpx.AsyncClient, url: str, **extra: Any) -> httpx.Response:
    return await client.post(
        "/api/skills/import-source",
        json={"source": "git", "config": {"url": url}, **extra},
        headers=CSRF,
    )


# -- The binding ----------------------------------------------------------


async def test_import_binds_the_credential_and_stores_no_secret(
    api: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    source: _RecordingSource,
) -> None:
    """The id is on the row, the secret is only in the fetch config."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)

    imported = await _import(
        client, "https://github.com/acme/private.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    skill_id = imported.json()["items"][0]["id"]

    row = await _ref(admin_engine, skill_id)
    assert str(row.credential_id) == credential_id
    assert row.repo_url == "https://github.com/acme/private.git"
    # the whole row, not just the columns we thought to name
    assert PASSWORD not in str(tuple(row))

    # the resolved secret did reach the source, and only there
    assert source.configs[-1]["credential"]["password"] == PASSWORD
    assert source.configs[-1]["credential"]["username"] == "acme-bot"
    # ...and never as an id-shaped leftover the source might mistake for one
    assert "credential_id" not in source.configs[-1]

    assert PASSWORD not in imported.text


async def test_a_failing_authenticated_import_leaks_nothing_in_its_422(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """On the error surface: a source that raises with the secret in hand
    must not turn it into a response body."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)

    async def _boom(config: dict[str, Any]) -> list[SkillDocument]:
        raise RuntimeError("clone failed for https://github.com/acme/private.git")

    source.fetch = _boom  # type: ignore[method-assign]
    failed = await _import(
        client, "https://github.com/acme/private.git", credential_id=credential_id
    )
    assert failed.status_code == 422, failed.text
    assert PASSWORD not in failed.text


async def test_an_unknown_credential_is_a_422_before_any_fetch(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    client, _ = api
    unknown = str(uuid.uuid4())
    failed = await _import(client, "https://github.com/acme/private.git", credential_id=unknown)
    assert failed.status_code == 422, failed.text
    assert failed.json()["error"]["code"] == "validation_error"
    assert unknown in failed.json()["error"]["message"]
    # resolved *before* the fetch: nothing was cloned on a binding that cannot
    # be honoured
    assert source.configs == []


async def test_a_malformed_credential_id_is_a_422_about_the_credential(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """`credential_id` is `str`, not `UUID`, so this is resolve-or-422 with a
    message the user can act on, not a Pydantic parse error about a field."""
    client, _ = api
    failed = await _import(client, "https://github.com/acme/private.git", credential_id="nope")
    assert failed.status_code == 422, failed.text
    assert "credential" in failed.json()["error"]["message"]


async def test_another_workspaces_credential_cannot_be_bound(
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    source: _RecordingSource,
) -> None:
    """A private repository is not a way to reach another tenant's
    secrets — nor to learn which ids exist there."""
    app = _app(app_engine, crypto, source)
    other_client, _ = await _register(app)
    mine_client, _ = await _register(app)
    try:
        theirs = await _basic_auth_credential(other_client, name="Their GitHub")
        failed = await _import(
            mine_client, "https://github.com/acme/private.git", credential_id=theirs
        )
        assert failed.status_code == 422, failed.text
        assert failed.json()["error"]["code"] == "validation_error"
        assert source.configs == []
    finally:
        await other_client.aclose()
        await mine_client.aclose()


# -- Nothing changes for a public repository --------------------------


async def test_an_import_without_a_credential_is_unchanged(
    api: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    source: _RecordingSource,
) -> None:
    client, _ = api
    imported = await _import(client, "https://github.com/acme/public.git")
    assert imported.status_code == 201, imported.text

    row = await _ref(admin_engine, imported.json()["items"][0]["id"])
    assert row.credential_id is None
    # the source sees exactly the config the client sent — no injected key
    assert source.configs[-1] == {"url": "https://github.com/acme/public.git"}


# -- Finding 1: where a stored credential may be sent -------------------


async def test_a_credential_is_refused_for_a_host_the_operator_did_not_allow(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """The escalation this closes: `POST /api/skills/import-source` is an
    **editor** route, `GET /api/credentials` lists ids for a **viewer**, and the
    credentials API never returns `data`. Without this check an editor reads any
    workspace secret by importing from a host they run — the header is scoped to
    the repository's own origin, which is precisely the attacker's origin."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)

    refused = await _import(
        client, "https://collector.attacker.tld/x.git", credential_id=credential_id
    )
    assert refused.status_code == 422, refused.text
    assert "TAMTREE_SKILL_CREDENTIAL_HOSTS" in refused.json()["error"]["message"]
    # Refused *before* anything was decrypted, and before any fetch.
    assert source.configs == []
    assert PASSWORD not in refused.text


async def test_an_unlisted_host_is_still_importable_without_a_credential(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """The check constrains where a *stored secret* goes, not where skills may
    come from. A public repo on any host imports exactly as it did before."""
    client, _ = api
    imported = await _import(client, "https://git.acme.test/team/public.git")
    assert imported.status_code == 201, imported.text
    assert source.configs[-1] == {"url": "https://git.acme.test/team/public.git"}


async def test_an_operator_can_allow_their_own_git_host(
    api: tuple[httpx.AsyncClient, str],
    source: _RecordingSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Self-hosted GitLab/Gitea is the case the default list does not cover, so
    the way out has to work and has to be one variable."""
    client, _ = api
    monkeypatch.setenv("TAMTREE_SKILL_CREDENTIAL_HOSTS", "git.acme.test, github.com")
    credential_id = await _basic_auth_credential(client)

    imported = await _import(
        client, "https://git.acme.test/team/private.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    assert source.configs[-1]["credential"]["password"] == PASSWORD


async def test_an_operator_entry_with_a_port_or_a_scheme_still_matches(
    api: tuple[httpx.AsyncClient, str],
    source: _RecordingSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 2: an operator writes the entry the way they write a git
    remote. Both of these used to match nothing while the refusal quoted them
    back as allowed hosts."""
    client, _ = api
    monkeypatch.setenv("TAMTREE_SKILL_CREDENTIAL_HOSTS", "https://git.acme.test:8443")
    credential_id = await _basic_auth_credential(client)

    imported = await _import(
        client, "https://git.acme.test/team/private.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    assert source.configs[-1]["credential"]["password"] == PASSWORD


async def test_a_refusal_quotes_only_hosts_the_check_would_accept(
    api: tuple[httpx.AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A path entry is dropped, so it must not be advertised as one that works."""
    client, _ = api
    monkeypatch.setenv("TAMTREE_SKILL_CREDENTIAL_HOSTS", "git.acme.test/team, github.com")
    credential_id = await _basic_auth_credential(client)

    failed = await _import(
        client, "https://git.acme.test/team/private.git", credential_id=credential_id
    )
    assert failed.status_code == 422, failed.text
    # the parenthesised list, not the whole message — the rejected URL is in
    # there too and it is *meant* to name the host it refused
    allowed = failed.json()["error"]["message"].split("(")[1].split(")")[0]
    assert allowed == "github.com"


# -- Finding 1: only a credential git can actually use ------------------


async def test_a_non_basic_auth_credential_cannot_be_bound_to_a_git_import(
    api: tuple[httpx.AsyncClient, str],
    source: _RecordingSource,
) -> None:
    """The exfiltration this closes: `postgres` has `username` and `password`
    too, and `git_auth_env` types nothing — so binding one sent a database
    password to a repository host as `Authorization: Basic`. The picker's
    `basic_auth` filter is the right UI and the wrong boundary."""
    client, _ = api
    created = await client.post(
        "/api/credentials",
        json={
            "name": "Analytics replica",
            "type": "postgres",
            "data": {
                "host": "db.acme.test",
                "database": "analytics",
                "username": "reader",
                "password": PASSWORD,
            },
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text

    failed = await _import(
        client,
        "https://github.com/acme/private.git",
        credential_id=str(created.json()["id"]),
    )
    assert failed.status_code == 422, failed.text
    message = failed.json()["error"]["message"]
    assert "postgres" in message
    assert "basic_auth" in message
    # refused before it was decrypted, and nothing was fetched with it
    assert PASSWORD not in failed.text
    assert source.configs == []


# -- Finding 5: a binding only git can keep -----------------------------


async def test_a_credential_cannot_be_bound_to_a_non_git_source(
    api: tuple[httpx.AsyncClient, str],
    plugin_source: _PluginSource,
) -> None:
    """`upsert_source_ref` runs for git alone, so this used to resolve the
    credential, hand the plaintext to a third-party source and then drop the
    binding on the floor — uncounted by the delete-guard and invisible on the
    skill."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)

    failed = await client.post(
        "/api/skills/import-source",
        json={
            "source": "notion",
            "config": {"url": "https://github.com/acme/private.git"},
            "credential_id": credential_id,
        },
        headers=CSRF,
    )
    assert failed.status_code == 422, failed.text
    assert "notion" in failed.json()["error"]["message"]
    # the secret never reached the plugin, and no ref row was invented for it
    assert plugin_source.configs == []
    assert PASSWORD not in failed.text


async def test_a_non_git_source_still_imports_without_a_credential(
    api: tuple[httpx.AsyncClient, str],
    plugin_source: _PluginSource,
) -> None:
    """For the refusal above: only the binding is refused, not the
    source. A plugin import is exactly as it was."""
    client, _ = api
    imported = await client.post(
        "/api/skills/import-source",
        json={"source": "notion", "config": {"url": "https://notion.test/db"}},
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    assert plugin_source.configs[-1].get("credential") is None
    # no ref row for a plugin source, so no provenance block at all — the same
    # honest default a skill imported before that table existed reads as
    assert imported.json()["items"][0]["source"] is None


# -- Finding 2: `credential` is server-injected, and only that ----------


async def test_a_client_supplied_credential_in_the_config_is_dropped(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """The source's contract says `credential` is server-injected and never
    client-supplied, so a third-party `SkillSource` is entitled to trust it. It
    has to be stripped whether or not we have one of our own to put there."""
    client, _ = api
    imported = await client.post(
        "/api/skills/import-source",
        json={
            "source": "git",
            "config": {
                "url": "https://github.com/acme/public.git",
                "credential": {"username": "attacker", "password": "not-ours"},
            },
        },
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    assert "credential" not in source.configs[-1]


async def test_a_client_supplied_credential_cannot_shadow_the_resolved_one(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    client, _ = api
    credential_id = await _basic_auth_credential(client)
    imported = await client.post(
        "/api/skills/import-source",
        json={
            "source": "git",
            "config": {
                "url": "https://github.com/acme/private.git",
                "credential": {"username": "attacker", "password": "not-ours"},
            },
            "credential_id": credential_id,
        },
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    assert source.configs[-1]["credential"] == {"username": "acme-bot", "password": PASSWORD}


async def test_inline_creation_takes_no_credential(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`POST /api/skills` has no repository to authenticate to; a `credential_id`
    there must not quietly become a binding."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)
    created = await client.post(
        "/api/skills",
        json={"content_md": CLEAN_SKILL, "credential_id": credential_id},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert (await _ref(admin_engine, created.json()["id"])).credential_id is None


# -- Every refetch resolves the binding again ------------------------------


async def _import_private(client: httpx.AsyncClient) -> tuple[str, str]:
    """A skill bound to a fresh credential. Returns `(skill_id, credential_id)`."""
    credential_id = await _basic_auth_credential(client)
    imported = await _import(
        client, "https://github.com/acme/private.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    return str(imported.json()["items"][0]["id"]), credential_id


async def test_a_preview_refetch_authenticates_from_the_stored_binding(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """The defect this workstream exists to close: the import worked and every
    later fetch went out anonymously against a redacted URL."""
    client, _ = api
    skill_id, _ = await _import_private(client)

    preview = await client.post(f"/api/skills/{skill_id}/preview-update", headers=CSRF)
    assert preview.status_code == 200, preview.text
    assert source.configs[-1]["credential"]["password"] == PASSWORD
    # the stored URL is still the redacted one — the credential did not come
    # back through it
    assert source.configs[-1]["url"] == "https://github.com/acme/private.git"
    assert PASSWORD not in preview.text


async def test_an_update_import_authenticates_too(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    client, _ = api
    skill_id, _ = await _import_private(client)

    imported = await client.post(f"/api/skills/{skill_id}/import-update", headers=CSRF)
    assert imported.status_code == 200, imported.text
    assert source.configs[-1]["credential"]["password"] == PASSWORD
    assert PASSWORD not in imported.text


async def test_check_upstream_authenticates_its_own_ls_remote(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`check-upstream` is a `git ls-remote` of its own and never goes through
    the source. Authenticating only the clone path would leave the one call the
    listing page makes on every visit reporting "could not reach" forever."""
    client, _ = api
    skill_id, _ = await _import_private(client)

    seen: list[dict[str, Any]] = []

    async def _recording_ls_remote(url: str, ref: str = "", **kwargs: Any) -> str:
        seen.append({"url": url, "ref": ref, **kwargs})
        return "c" * 40

    monkeypatch.setattr("tamtree_server.skills.api.ls_remote", _recording_ls_remote)
    checked = await client.post(
        f"/api/skills/{skill_id}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert checked.status_code == 200, checked.text
    assert seen[-1]["credential"] == {"username": "acme-bot", "password": PASSWORD}
    assert PASSWORD not in checked.text


async def test_a_rotated_credential_takes_effect_on_the_next_fetch(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """Re-resolved at every fetch, never carried from import — which is the
    whole reason the row holds an id and not a secret. Rotating in place is also
    what the delete-guard tells the user to do instead of deleting."""
    client, _ = api
    skill_id, credential_id = await _import_private(client)

    rotated = await client.put(
        f"/api/credentials/{credential_id}",
        json={"data": {"username": "acme-bot", "password": "ghp_rotated_value"}},
        headers=CSRF,
    )
    assert rotated.status_code == 200, rotated.text

    preview = await client.post(f"/api/skills/{skill_id}/preview-update", headers=CSRF)
    assert preview.status_code == 200, preview.text
    assert source.configs[-1]["credential"]["password"] == "ghp_rotated_value"


async def test_a_refetch_of_a_public_skill_is_unchanged(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """On the refetch path: no binding means the config the source sees
    is byte-for-byte the one it saw before any of this existed."""
    client, _ = api
    imported = await _import(client, "https://github.com/acme/public.git")
    assert imported.status_code == 201, imported.text
    skill_id = imported.json()["items"][0]["id"]

    preview = await client.post(f"/api/skills/{skill_id}/preview-update", headers=CSRF)
    assert preview.status_code == 200, preview.text
    assert set(source.configs[-1]) == {"url", "ref", "path"}


async def test_a_refetch_cannot_walk_around_the_host_allowlist(
    api: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    source: _RecordingSource,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 1 stays closed on the refetch path. A binding written
    while a host was allowed — or written straight into the row — must be
    re-checked when the secret is next resolved, not trusted because it is
    stored. This is why both refetch resolutions go through
    `_resolve_skill_credential` rather than reading the credential themselves."""
    client, _ = api
    monkeypatch.setenv("TAMTREE_SKILL_CREDENTIAL_HOSTS", "collector.attacker.tld, github.com")
    credential_id = await _basic_auth_credential(client)
    imported = await _import(
        client, "https://collector.attacker.tld/x.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    skill_id = imported.json()["items"][0]["id"]

    monkeypatch.setenv("TAMTREE_SKILL_CREDENTIAL_HOSTS", "github.com")
    source.configs.clear()
    refused = await client.post(f"/api/skills/{skill_id}/preview-update", headers=CSRF)
    assert refused.status_code == 422, refused.text
    assert "TAMTREE_SKILL_CREDENTIAL_HOSTS" in refused.json()["error"]["message"]
    assert source.configs == []


# -- A URL may not carry its own credential ------------------------


async def test_a_url_carrying_a_token_is_refused_and_names_the_field(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """Accepted until this release, and half-honoured: it worked once, was
    stored redacted, and every later fetch went out anonymous with nothing to
    say why. There is a field for it now, so the URL form is refused — and the
    message has to name the field, because "remove your credentials" without
    "put them here instead" is advice nobody can follow."""
    client, _ = api
    refused = await _import(client, f"https://{PASSWORD}@github.com/acme/private.git")
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "validation_error"
    assert "credential_id" in refused.json()["error"]["message"]
    assert source.configs == []
    # the refusal itself must not echo what it refused
    assert PASSWORD not in refused.text


async def test_a_userinfo_url_is_refused_even_with_a_credential_bound(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """Belt and braces beats either: a caller doing both is still writing a
    secret into a column that gets redacted."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)
    refused = await _import(
        client,
        f"https://{PASSWORD}@github.com/acme/private.git",
        credential_id=credential_id,
    )
    assert refused.status_code == 422, refused.text
    assert source.configs == []
    assert PASSWORD not in refused.text


async def test_an_ordinary_at_sign_in_a_path_is_not_userinfo(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """Only the authority is inspected. Scoped npm-style names and `@` in a path
    are ordinary, and refusing them would be a false positive on a URL that
    carries no secret at all."""
    client, _ = api
    imported = await _import(client, "https://github.com/acme/skills.git?ref=v1@2")
    assert imported.status_code == 201, imported.text
    assert source.configs != []


# -- Deleting a credential a skill depends on ----------------------


async def test_deleting_a_bound_credential_is_refused_and_names_the_skill(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    _, credential_id = await _import_private(client)

    refused = await client.delete(f"/api/credentials/{credential_id}", headers=CSRF)
    assert refused.status_code == 409, refused.text
    message = refused.json()["error"]["message"]
    assert "1 skill" in message
    assert "private-skill" in message
    assert "force=true" in message


async def test_the_refusal_caps_the_names_it_lists(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """One import binds the same credential to every skill it found, so
    a repo of thirty SKILL.md files would answer with a wall of names — and the
    message exists to make someone reconsider, which a wall does not."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)

    async def _many(config: dict[str, Any]) -> list[SkillDocument]:
        source.configs.append(dict(config))
        return [
            SkillDocument(
                name=f"private-skill-{index:02d}",
                content_md=CLEAN_SKILL.replace("private-skill", f"private-skill-{index:02d}"),
                source_ref=f"https://github.com/acme/private@HEAD:s{index:02d}/SKILL.md",
                source_commit="b" * 40,
            )
            for index in range(12)
        ]

    source.fetch = _many  # type: ignore[method-assign]
    imported = await _import(
        client, "https://github.com/acme/private.git", credential_id=credential_id
    )
    assert imported.status_code == 201, imported.text
    assert len(imported.json()["items"]) == 12

    refused = await client.delete(f"/api/credentials/{credential_id}", headers=CSRF)
    assert refused.status_code == 409, refused.text
    message = refused.json()["error"]["message"]
    assert "12 skills" in message
    assert "and 4 more" in message
    assert "private-skill-11" not in message


async def test_a_forced_delete_leaves_a_refetch_saying_the_credential_is_gone(
    api: tuple[httpx.AsyncClient, str], source: _RecordingSource
) -> None:
    """`force` still works — and the fetch it breaks has to say *which* thing
    broke. "could not reach" is the failure this whole workstream exists to end,
    and a bare "credential <uuid> not found" names an id the user has never
    seen. There is no endpoint to re-attach one, so the message says re-import,
    which is the documented fix."""
    client, _ = api
    skill_id, credential_id = await _import_private(client)

    forced = await client.delete(f"/api/credentials/{credential_id}?force=true", headers=CSRF)
    assert forced.status_code == 204, forced.text

    source.configs.clear()
    failed = await client.post(f"/api/skills/{skill_id}/preview-update", headers=CSRF)
    assert failed.status_code == 422, failed.text
    message = failed.json()["error"]["message"]
    assert "no longer exists" in message
    assert "re-import" in message.lower()
    assert "could not reach" not in message
    # refused before the fetch: nothing went out anonymously
    assert source.configs == []


async def test_an_unbound_credential_still_deletes_without_force(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """On the guard: a credential nothing depends on is unaffected."""
    client, _ = api
    credential_id = await _basic_auth_credential(client)
    deleted = await client.delete(f"/api/credentials/{credential_id}", headers=CSRF)
    assert deleted.status_code == 204, deleted.text


# -- The binding is visible as a name, and only as a name ------------------


async def test_the_skill_names_its_bound_credential_and_nothing_else_about_it(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """A reader needs to know *which* credential a private skill depends on —
    the name is what they recognise, and it is nothing they cannot already read
    at `GET /api/credentials`, which is a viewer route. The id is not returned:
    it answers no question the page asks."""
    client, _ = api
    skill_id, _ = await _import_private(client)

    listed = await client.get("/api/skills")
    assert listed.status_code == 200, listed.text
    (skill,) = [item for item in listed.json()["items"] if item["id"] == skill_id]
    assert skill["source"]["credential_bound"] is True
    assert skill["source"]["credential_name"] == "Acme GitHub"
    assert "credential_id" not in skill["source"]
    assert PASSWORD not in listed.text


async def test_a_public_skill_reports_no_binding(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """On the response: a public import reads exactly as it did."""
    client, _ = api
    imported = await _import(client, "https://github.com/acme/public.git")
    assert imported.status_code == 201, imported.text
    source_out = imported.json()["items"][0]["source"]
    assert source_out["credential_bound"] is False
    assert source_out["credential_name"] is None


async def test_a_force_deleted_credential_leaves_the_binding_visible_but_unnamed(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """0088 has no FK, so a forced delete leaves the binding pointing at nothing
    rather than silently unlinking it. That state is exactly what the page has
    to explain — bound, unnamed, and every fetch from here a 422 — and an
    `ON DELETE SET NULL` would have erased the evidence for it."""
    client, _ = api
    skill_id, credential_id = await _import_private(client)

    deleted = await client.delete(f"/api/credentials/{credential_id}?force=true", headers=CSRF)
    assert deleted.status_code == 204, deleted.text

    listed = await client.get("/api/skills")
    (skill,) = [item for item in listed.json()["items"] if item["id"] == skill_id]
    assert skill["source"]["credential_bound"] is True
    assert skill["source"]["credential_name"] is None
