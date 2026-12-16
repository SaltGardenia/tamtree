"""The Tavily search provider, over a mocked wire."""

import json
import socket
from typing import Any

import httpx
import pytest
from tamtree_ai.providers.search import SEARCH_PROVIDERS, TavilySearchProvider
from tamtree_plugin_sdk import http_client
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.search import SearchProvider, SearchProviderError


@pytest.fixture(autouse=True)
def _dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str, port: int) -> list[tuple[socket.AddressFamily, str]]:
        return [(socket.AF_INET, "93.184.215.20")]

    monkeypatch.setattr(http_client, "_resolve_host", resolve)


def _client(handler: Any) -> SafeHttpClient:
    client = SafeHttpClient(block_private=True)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client


def test_tavily_satisfies_the_protocol_and_is_registered() -> None:
    assert isinstance(TavilySearchProvider(), SearchProvider)
    assert [TavilySearchProvider] == SEARCH_PROVIDERS
    assert TavilySearchProvider.credential_type == "tavily"


async def test_tavily_sends_a_basic_search_and_maps_the_results() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["host"] = request.headers["host"]
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Tamtree", "url": "https://tamtree.dev/", "content": "x" * 900},
                    {"title": "No URL"},
                    {"url": "javascript:alert(1)", "title": "Not a page"},
                    {"url": "https://example.com/two", "content": "Second."},
                ]
            },
        )

    async with _client(handler) as client:
        results = await TavilySearchProvider().search(
            "tamtree", 50, credential={"api_key": " tvly-123 "}, http=client
        )
    assert seen["host"] == "api.tavily.com"
    assert seen["auth"] == "Bearer tvly-123"
    assert seen["body"] == {"query": "tamtree", "max_results": 20, "search_depth": "basic"}
    assert [(result.title, result.url) for result in results] == [
        ("Tamtree", "https://tamtree.dev/"),
        ("https://example.com/two", "https://example.com/two"),
    ]
    assert len(results[0].snippet) == 500


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "rejected the API key"),
        (429, "credits are used up"),
        (503, "answered 503"),
    ],
)
async def test_tavily_failures_are_provider_errors(status: int, message: str) -> None:
    async with _client(lambda request: httpx.Response(status)) as client:
        with pytest.raises(SearchProviderError, match=message):
            await TavilySearchProvider().search(
                "q", 5, credential={"api_key": "tvly-123"}, http=client
            )


async def test_tavily_without_a_key_never_calls_out() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("called Tavily without a key")

    async with _client(handler) as client:
        with pytest.raises(SearchProviderError, match="no API key"):
            await TavilySearchProvider().search("q", 5, credential={}, http=client)
