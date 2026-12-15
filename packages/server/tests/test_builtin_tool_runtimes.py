"""The built-in tool runtimes (`web_fetch`, `http_request`, `current_datetime`).

The network is an `httpx.MockTransport` behind a real `SafeHttpClient`, with
DNS answered by a table, so every egress check (scheme, private ranges, the
per-hop redirect re-check, the size cap) runs exactly as in production.
"""

import socket
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from tamtree_ai.tools.builtin import BuiltinToolEntry, builtin_tool_specs
from tamtree_ai.tools.runtime import CompositeToolRuntime
from tamtree_plugin_sdk import http_client
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.tools import ToolLimits, ToolSpec
from tamtree_server.builtin_tools import (
    CURRENT_DATETIME,
    FETCH_MAX_BYTES,
    HTTP_REQUEST,
    MAX_TEXT_CHARS,
    WEB_FETCH,
    WEB_FETCH_TIMEOUT_S,
    CurrentDatetimeRuntime,
    HttpRequestRuntime,
    WebFetchRuntime,
)

_DNS = {
    "example.com": "93.184.215.14",
    "api.example.com": "93.184.215.15",
    "internal.example.com": "10.0.0.7",
}


@pytest.fixture(autouse=True)
def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int) -> list[tuple[socket.AddressFamily, str]]:
        if host in _DNS:
            return [(socket.AF_INET, _DNS[host])]
        return [(socket.AF_INET, host)]  # an IP literal resolves to itself

    monkeypatch.setattr(http_client, "_resolve_host", resolve)


def _factory(handler: Any) -> Any:
    """A real `SafeHttpClient` whose wire is `handler`."""

    def build(timeout: float) -> SafeHttpClient:
        client = SafeHttpClient(block_private=True, timeout=timeout)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return client

    return build


def _spec(tool_id: str) -> ToolSpec:
    [spec] = builtin_tool_specs([BuiltinToolEntry(id=tool_id)])  # type: ignore[arg-type]
    return spec


async def _call(runtime: Any, tool_id: str, **input: Any) -> Any:
    return await runtime.execute(
        _spec(tool_id), input, workspace_id="ws", idempotency_key=None, limits=ToolLimits()
    )


_PAGE = (
    b"<html><head><title>Brief - Acme</title><style>p{}</style></head><body>"
    b"<h1>Launch brief</h1><p>Ship on <b>Friday</b>.</p><script>alert(1)</script>"
    b"</body></html>"
)


async def test_web_fetch_returns_readable_text_and_title() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "example.com"  # dialled at the pinned IP
        return httpx.Response(200, content=_PAGE, headers={"content-type": "text/html"})

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)),
        "web_fetch",
        url="https://example.com/brief",
    )
    assert result.ok, result.error
    output = result.output
    assert output["url"] == "https://example.com/brief"
    assert output["status"] == 200
    assert output["title"] == "Launch brief"
    # The ingest extractor's output: the <title>, then one block per heading section.
    assert output["text"] == "Brief - Acme\n\nLaunch brief Ship on Friday ."
    assert "alert" not in output["text"] and "p{}" not in output["text"]
    assert output["truncated"] is False


async def test_web_fetch_drops_nul_characters() -> None:
    """A plain-text page can carry NUL, which Postgres refuses in the cached
    result (`idempotency_keys.result_json`); the model never needs it either."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"Rule\x00 text\x00", headers={"content-type": "text/plain"}
        )

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)), "web_fetch", url="https://example.com/r"
    )
    assert result.ok, result.error
    assert "\x00" not in result.output["text"] and "\x00" not in result.output["title"]
    assert "Rule text" in result.output["text"]


async def test_web_fetch_waits_at_most_its_own_ceiling() -> None:
    """One slow page holds a member's whole parallel batch, so `web_fetch`
    caps the call's timeout below the 60 s tool default; a shorter one stays."""
    seen: list[float] = []

    def build(timeout: float) -> SafeHttpClient:
        seen.append(timeout)
        client: SafeHttpClient = _factory(lambda request: httpx.Response(200, content=b"ok"))(
            timeout
        )
        return client

    runtime = WebFetchRuntime(client_factory=build)
    for limits in (ToolLimits(), ToolLimits(timeout_s=5)):
        await runtime.execute(
            _spec("web_fetch"),
            {"url": "https://example.com/"},
            workspace_id="ws",
            idempotency_key=None,
            limits=limits,
        )
    assert seen == [WEB_FETCH_TIMEOUT_S, 5.0]
    assert ToolLimits().timeout_s > WEB_FETCH_TIMEOUT_S


async def test_web_fetch_refuses_a_private_address() -> None:
    def handler(request: httpx.Request) -> httpx.Response:  # never reached
        raise AssertionError("dialled a private address")

    runtime = WebFetchRuntime(client_factory=_factory(handler))
    for url in ("http://127.0.0.1/admin", "http://internal.example.com/", "file:///etc/passwd"):
        result = await _call(runtime, "web_fetch", url=url)
        assert not result.ok
        assert "blocked" in result.error


async def test_web_fetch_refuses_a_redirect_to_a_private_address() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "example.com":
            return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})
        raise AssertionError("followed the redirect into the metadata range")

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)), "web_fetch", url="https://example.com/"
    )
    assert not result.ok
    assert "blocked" in result.error


async def test_web_fetch_refuses_a_body_over_the_cap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"a" * (FETCH_MAX_BYTES + 1), headers={"content-type": "text/plain"}
        )

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)), "web_fetch", url="https://example.com/"
    )
    assert not result.ok
    assert "too large" in result.error


async def test_web_fetch_cuts_long_text_and_says_so() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"b" * (MAX_TEXT_CHARS + 10), headers={"content-type": "text/plain"}
        )

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)), "web_fetch", url="https://example.com/"
    )
    assert result.ok
    assert len(result.output["text"]) == MAX_TEXT_CHARS
    assert result.output["truncated"] is True


async def test_web_fetch_does_not_read_binary_content() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"\x89PNG", headers={"content-type": "image/png"})

    result = await _call(
        WebFetchRuntime(client_factory=_factory(handler)), "web_fetch", url="https://example.com/x"
    )
    assert result.ok
    assert result.output["text"] == ""
    assert "image/png" in result.output["note"]


async def test_http_request_sends_json_and_parses_the_reply() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = request.content
        seen["auth"] = request.headers.get("x-api-key")
        return httpx.Response(
            201,
            json={"id": 7},
            headers={"content-type": "application/json", "set-cookie": "s=1"},
        )

    result = await _call(
        HttpRequestRuntime(client_factory=_factory(handler)),
        "http_request",
        method="post",
        url="https://api.example.com/orders",
        headers={"x-api-key": "model-supplied"},
        json={"sku": "A1"},
    )
    assert result.ok, result.error
    assert seen == {"method": "POST", "body": b'{"sku":"A1"}', "auth": "model-supplied"}
    assert result.output["status"] == 201
    assert result.output["json"] == {"id": 7}
    assert "set-cookie" not in result.output["headers"]


async def test_http_request_returns_a_redirect_rather_than_following_it() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://example.com/elsewhere"})

    result = await _call(
        HttpRequestRuntime(client_factory=_factory(handler)),
        "http_request",
        method="POST",
        url="https://api.example.com/orders",
        body="x",
    )
    assert result.ok
    assert result.output["status"] == 307
    assert result.output["headers"]["location"] == "https://example.com/elsewhere"


async def test_http_request_refuses_an_unknown_method_and_a_private_host() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("sent")

    runtime = HttpRequestRuntime(client_factory=_factory(handler))
    bad_method = await _call(runtime, "http_request", method="TRACE", url="https://example.com/")
    assert not bad_method.ok and "TRACE" in bad_method.error
    private = await _call(runtime, "http_request", method="GET", url="http://10.1.2.3/")
    assert not private.ok and "blocked" in private.error


class _MemoryIdempotency:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get(self, key: str) -> dict[str, Any] | None:
        return self.rows.get(key)

    async def put(self, key: str, value: dict[str, Any], *, ttl_s: int) -> None:
        self.rows[key] = value


async def test_http_request_retry_with_the_same_key_sends_once() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        return httpx.Response(200, text="ok")

    store = _MemoryIdempotency()
    composite = CompositeToolRuntime(
        native_runtimes={HTTP_REQUEST: HttpRequestRuntime(client_factory=_factory(handler))},
        idempotency_factory=lambda workspace_id: store,
    )
    spec = _spec("http_request")
    args = {"method": "POST", "url": "https://api.example.com/charge"}
    first = await composite.execute(
        spec, args, workspace_id="ws", idempotency_key="run:1:call-1", limits=ToolLimits()
    )
    again = await composite.execute(
        spec, args, workspace_id="ws", idempotency_key="run:1:call-1", limits=ToolLimits()
    )
    assert first.ok and again.ok
    assert again.deduplicated is True
    assert sent == ["POST"]


async def test_current_datetime_in_utc_and_a_named_zone() -> None:
    fixed = datetime(2026, 10, 31, 23, 30, tzinfo=UTC)
    runtime = CurrentDatetimeRuntime(clock=lambda: fixed)
    utc = await _call(runtime, "current_datetime")
    assert utc.output["iso"] == "2026-10-31T23:30:00+00:00"
    assert utc.output["weekday"] == "Saturday"
    colombo = await _call(runtime, "current_datetime", timezone="Asia/Colombo")
    assert colombo.output["date"] == "2026-11-01"
    bad = await _call(runtime, "current_datetime", timezone="Mars/Olympus")
    assert not bad.ok and "IANA" in bad.error


def test_entrypoints_match_the_registry() -> None:
    assert {
        _spec(tool).entrypoint for tool in ("web_fetch", "http_request", "current_datetime")
    } == {
        WEB_FETCH,
        HTTP_REQUEST,
        CURRENT_DATETIME,
    }
