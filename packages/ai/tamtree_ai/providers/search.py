"""First-party web search provider: Tavily.

Bring-your-own key: the workspace stores a `tavily` credential and pays its own
bill (the free tier is 1,000 basic searches a month, no card). Called over the
egress-policed client the runtime hands it; no Tavily SDK, no LangChain wrapper.
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from tamtree_plugin_sdk import SearchProvider
from tamtree_plugin_sdk.http_client import SafeHttpClient, request_bounded
from tamtree_plugin_sdk.search import SearchProviderError, SearchResult

__all__ = ["SEARCH_PROVIDERS", "TavilySearchProvider"]

_TAVILY_URL = "https://api.tavily.com/search"
_MAX_BYTES = 512 * 1024
_SNIPPET_CHARS = 500


class TavilySearchProvider:
    """`basic` depth (1 credit a search); `k` is capped at Tavily's 20."""

    name: ClassVar[str] = "tavily"
    display_name: ClassVar[str] = "Tavily"
    credential_type: ClassVar[str] = "tavily"

    async def search(
        self,
        query: str,
        k: int,
        *,
        credential: Mapping[str, str],
        http: SafeHttpClient,
    ) -> list[SearchResult]:
        key = (credential.get("api_key") or "").strip()
        if not key:
            raise SearchProviderError("The Tavily connection has no API key.")
        response = await request_bounded(
            http,
            "POST",
            _TAVILY_URL,
            max_bytes=_MAX_BYTES,
            follow_redirects=False,
            headers={"Authorization": f"Bearer {key}"},
            json={"query": query, "max_results": max(1, min(k, 20)), "search_depth": "basic"},
        )
        if response.status_code in (401, 403):
            raise SearchProviderError("Tavily rejected the API key.")
        if response.status_code == 429:
            raise SearchProviderError("Tavily's rate limit or monthly credits are used up.")
        if response.status_code >= 400:
            raise SearchProviderError(f"Tavily answered {response.status_code}.")
        try:
            payload: Any = response.json()
        except ValueError as error:
            raise SearchProviderError("Tavily sent a reply that is not JSON.") from error
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise SearchProviderError("Tavily sent a reply without results.")
        return [
            SearchResult(
                title=str(item.get("title") or item.get("url")),
                url=str(item["url"]),
                snippet=str(item.get("content") or "")[:_SNIPPET_CHARS],
            )
            for item in results[:k]
            if isinstance(item, dict)
            and str(item.get("url") or "").startswith(("http://", "https://"))
        ]


SEARCH_PROVIDERS: list[type[SearchProvider]] = [TavilySearchProvider]
