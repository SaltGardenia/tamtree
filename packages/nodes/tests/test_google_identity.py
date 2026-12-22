"""sheet-records 3b — the workspace's Google bot.

Tamtree's own identity (a key file) makes one service account per workspace and
acts as it; the tests stand in for Google's IAM APIs with a mock transport and
check what was asked of them, and that a bot from another workspace is refused
before Google is asked anything.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from tamtree_nodes.google.identity import (
    BOT_KEY_ENV,
    GoogleIdentityUnavailable,
    bot_account_id,
    bot_token,
    clear_cache,
    ensure_workspace_bot,
    is_workspace_bot,
)
from tamtree_nodes.google.sheets import GoogleSheetsRecordSource
from tamtree_plugin_sdk import RecordQuery, RecordSourceError
from tamtree_plugin_sdk.testing import FakeExecutionContext

_PRIVATE = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_PEM = _PRIVATE.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
PLATFORM = "tamtree-platform@ops.iam.gserviceaccount.com"
WORKSPACE = "ws-0193"
BOT = f"{bot_account_id(WORKSPACE)}@bots.iam.gserviceaccount.com"


class FakeGoogle:
    def __init__(self, *, create_status: int = 200, act_status: int = 200) -> None:
        self.create_status = create_status
        self.act_status = act_status
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            form = dict(p.split("=", 1) for p in request.content.decode().split("&"))
            claims = jwt.decode(
                form["assertion"],
                _PRIVATE.public_key(),
                algorithms=["RS256"],
                audience="https://oauth2.googleapis.com/token",
            )
            assert claims["iss"] == PLATFORM
            return httpx.Response(200, json={"access_token": "platform-token", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer platform-token"
        body = json.loads(request.content)
        self.calls.append((url, body))
        if url.endswith("/serviceAccounts"):
            return httpx.Response(self.create_status, json={})
        if url.endswith(":generateAccessToken"):
            if self.act_status != 200:
                return httpx.Response(self.act_status, json={})
            return httpx.Response(200, json={"accessToken": "bot-token"})
        return httpx.Response(404)


@pytest.fixture(autouse=True)
def _platform_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    key = {"type": "service_account", "client_email": PLATFORM, "private_key": _PEM}
    path = tmp_path / "platform.json"
    path.write_text(json.dumps(key))
    monkeypatch.setenv(BOT_KEY_ENV, str(path))
    clear_cache()


def _client(google: FakeGoogle) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(google.handler))


def test_the_bot_is_named_by_the_workspace_and_says_nothing_about_it() -> None:
    account = bot_account_id(WORKSPACE)
    assert account.startswith("tt-") and 6 <= len(account) <= 30
    assert WORKSPACE not in account
    assert is_workspace_bot(BOT, WORKSPACE)
    assert not is_workspace_bot(BOT, "ws-other")
    assert not is_workspace_bot(f"{account}@gmail.com", WORKSPACE)


async def test_making_the_bot_creates_it_in_the_project() -> None:
    google = FakeGoogle()
    async with _client(google) as http:
        email = await ensure_workspace_bot(http, workspace_id=WORKSPACE, project="bots")
    assert email == BOT
    url, body = google.calls[0]
    assert url == "https://iam.googleapis.com/v1/projects/bots/serviceAccounts"
    assert body["accountId"] == bot_account_id(WORKSPACE)


async def test_a_bot_that_already_exists_is_reused() -> None:
    async with _client(FakeGoogle(create_status=409)) as http:
        assert await ensure_workspace_bot(http, workspace_id=WORKSPACE, project="bots") == BOT


async def test_without_a_project_or_a_key_there_is_no_bot(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _client(FakeGoogle()) as http:
        with pytest.raises(GoogleIdentityUnavailable, match="no Google bot project"):
            await ensure_workspace_bot(http, workspace_id=WORKSPACE, project="")
        monkeypatch.delenv(BOT_KEY_ENV)
        with pytest.raises(GoogleIdentityUnavailable, match="no Google bot set up"):
            await ensure_workspace_bot(http, workspace_id=WORKSPACE, project="bots")


async def test_acting_as_the_bot_asks_for_its_token_once() -> None:
    google = FakeGoogle()
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    async with _client(google) as http:
        first = await bot_token(http, email=BOT, workspace_id=WORKSPACE, scopes=scopes)
        second = await bot_token(http, email=BOT, workspace_id=WORKSPACE, scopes=scopes)
    assert first == second == "bot-token"
    assert len(google.calls) == 1
    url, body = google.calls[0]
    assert url.endswith(f"/serviceAccounts/{BOT}:generateAccessToken")
    assert body["scope"] == scopes


async def test_another_workspaces_bot_is_refused_before_google_is_asked() -> None:
    google = FakeGoogle()
    async with _client(google) as http:
        with pytest.raises(GoogleIdentityUnavailable, match="another workspace"):
            await bot_token(http, email=BOT, workspace_id="ws-other", scopes=["s"])
    assert google.calls == []


async def test_a_bot_google_will_not_act_as_says_what_to_do() -> None:
    async with _client(FakeGoogle(act_status=404)) as http:
        with pytest.raises(GoogleIdentityUnavailable, match="wait a minute"):
            await bot_token(http, email=BOT, workspace_id=WORKSPACE, scopes=["s"])


async def test_the_sheets_source_uses_the_bot_and_names_it_when_not_shared() -> None:
    google = FakeGoogle()

    def handler(request: httpx.Request) -> httpx.Response:
        if "sheets.googleapis.com" in str(request.url):
            assert request.headers["authorization"] == "Bearer bot-token"
            return httpx.Response(403, json={"error": {"message": "no permission"}})
        return google.handler(request)

    class BotContext(FakeExecutionContext):
        def http(self) -> httpx.AsyncClient:
            return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    ctx = BotContext(
        workspace_id=WORKSPACE, credentials={"google_workspace_bot": {"client_email": BOT}}
    )
    with pytest.raises(RecordSourceError, match=f"Share it with {BOT} as an Editor"):
        await GoogleSheetsRecordSource().find(
            ctx,
            {"spreadsheet": "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789", "sheet": "Q"},
            RecordQuery(),
        )
