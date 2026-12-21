"""The core `http` knowledge provider.

A knowledge base backed by `http` searches any service that implements
`schemas/knowledge-http.yaml`. That is the declarative answer to "my
knowledge lives in my own service": no plugin, just an endpoint and a
`knowledge_http` credential holding its URL, an optional bearer token and an
optional Standard Webhooks signing secret. It is also how a cloud-only provider
is developed against locally — `examples/knowledge-http-mock/` stands in for it.

Modelled on the Cloud Function step's `https` provider, deliberately: the URL is
on the credential, so the token and the signature only ever go to that origin,
and no request follows a redirect with them attached.

All HTTP goes through `host.http()`, so the egress policy applies.
"""

import base64
import json
from collections.abc import Callable
from typing import Any, ClassVar
from urllib.parse import quote

import httpx
from pydantic import ValidationError
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import CredentialRequirement, ExtensionManifest, ParamField
from tamtree_plugin_sdk.knowledge_provider import (
    IngestDocument,
    IngestOutcome,
    KnowledgeProvider,
    KnowledgeProviderError,
    ProviderCapabilities,
    ProviderHealth,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.retrieval import (
    Citation,
    RetrievalPayload,
    RetrievalUsed,
    RetrievedChunk,
)
from tamtree_plugin_sdk.standard_webhooks import signed_headers

__all__ = ["HttpKnowledgeProvider"]

#: Generous for a search, short enough that an agent waiting on a dead service
#: is told so while the user is still there.
_TIMEOUT_S = 20.0
#: The contract caps `k` at 50; a response longer than that is the service's bug.
_MAX_CHUNKS = 50

HttpFactory = Callable[[], Any]

#: The capabilities the Studio offers as switches. Each one changes what Tamtree
#: does: `filters` and `acl` decide what a search request carries, and `ingest`
#: opens the upload screens and the document routes. The form stores them as flat
#: keys of `provider_config`, next to `credential_id`.
_SWITCHES = ("filters", "ingest", "acl")


class HttpKnowledgeProvider:
    """`KnowledgeProvider` over the knowledge HTTP contract.

    The instance registered at boot has no endpoint; `for_config` binds one KB's
    credential and returns the instance that actually searches. A KB that
    declares `capabilities.ingest` gets the ingesting variant, so the declared
    capability and the implemented `Ingestable` always agree.
    """

    name: ClassVar[str] = "http"

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="http",
        display_name="Your own service (HTTP)",
        description=(
            "Searches a service you run that speaks Tamtree's knowledge HTTP contract. "
            "Tamtree keeps no copy of the knowledge."
        ),
        group_label="Bring your own",
        docs_url="https://docs.tamtree.io/developer-guide/add-capabilities/knowledge-service/",
        credentials=[CredentialRequirement(type="knowledge_http")],
        params=[
            ParamField(
                name="filters",
                label="Supports metadata filters",
                type="boolean",
                default=True,
                description="Send each search's metadata filters to the service.",
            ),
            ParamField(
                name="ingest",
                label="Accepts uploads",
                type="boolean",
                default=False,
                description=(
                    "The service answers POST /documents and DELETE /documents, so "
                    "documents uploaded here are sent to it."
                ),
            ),
            ParamField(
                name="acl",
                label="Checks the end user's permissions",
                type="boolean",
                default=False,
                description="Send the end user with each search, for the service to filter by.",
            ),
        ],
    )

    def __init__(
        self,
        *,
        http: HttpFactory | None = None,
        url: str = "",
        token: str = "",
        signing_secret: str = "",
        capabilities: ProviderCapabilities | None = None,
    ) -> None:
        self._http = http
        self._url = url.rstrip("/")
        self._token = token
        self._signing_secret = signing_secret
        self.capabilities = capabilities or ProviderCapabilities(filters=True)

    def for_config(
        self, *, config: dict[str, Any], credential: dict[str, str]
    ) -> KnowledgeProvider:
        """Bound to one KB. What the service can do comes from
        `config["capabilities"]` (a KB made through the API) with the Studio's
        flat switches (`_SWITCHES`) laid over it, and each switch's manifest
        default where neither says."""
        url = str(credential.get("url") or config.get("url") or "")
        if not url.startswith("https://") and not url.startswith("http://"):
            raise KnowledgeProviderError(
                "the knowledge HTTP credential needs a URL starting with https://"
            )
        try:
            raw = dict(config.get("capabilities") or {})
            raw.update({key: config[key] for key in _SWITCHES if key in config})
            # The Studio shows a switch's default but saves only a switch the
            # user touched, so an absent one means its default.
            for field in self.manifest.params:
                raw.setdefault(field.name, field.default)
            declared = ProviderCapabilities.model_validate(raw)
        except ValidationError as error:
            raise KnowledgeProviderError(f"invalid capabilities: {error}") from error
        cls = _IngestingHttpKnowledgeProvider if declared.ingest else HttpKnowledgeProvider
        return cls(
            http=self._http,
            url=url,
            token=str(credential.get("token") or ""),
            signing_secret=str(credential.get("signing_secret") or ""),
            capabilities=declared,
        )

    async def search(self, request: RetrievalRequest) -> RetrievalPayload:
        body = {
            "workspace_id": request.workspace_id,
            "kb_id": request.kb_id,
            "query": request.query,
            "variants": list(request.variants),
            "k": request.k,
            "filters": dict(request.filters),
            "threshold": request.threshold,
            "principal": request.principal if self.capabilities.acl else None,
            "options": dict(request.provider_options),
        }
        reply = await self._call("POST", "/search", body)
        raw = reply.get("chunks") if isinstance(reply, dict) else None
        if not isinstance(raw, list):
            raise KnowledgeProviderError("the knowledge service returned no `chunks` list")
        chunks = [_chunk(item) for item in raw[: min(request.k, _MAX_CHUNKS)]]
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(mode="provider", k=request.k, alpha=None, vector_store=self.name),
        )

    async def delete(self, workspace_id: str, kb_id: str, doc_ids: list[str]) -> None:
        for doc_id in doc_ids:
            await self._call(
                "DELETE",
                f"/documents/{quote(doc_id, safe='')}",
                None,
                params={"workspace_id": workspace_id, "kb_id": kb_id},
            )

    async def health(self) -> ProviderHealth:
        try:
            reply = await self._call("GET", "/health", None)
        except KnowledgeProviderError as error:
            return ProviderHealth(ok=False, detail=str(error))
        ok = bool(reply.get("ok")) if isinstance(reply, dict) else False
        detail = str(reply.get("detail") or "") if isinstance(reply, dict) else ""
        return ProviderHealth(ok=ok, detail=detail)

    async def _call(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        *,
        params: dict[str, str] | None = None,
    ) -> Any:
        if not self._url:
            raise KnowledgeProviderError("this knowledge base has no HTTP endpoint configured")
        content = json.dumps(body).encode() if body is not None else b""
        headers = {"content-type": "application/json"} if body is not None else {}
        if self._token:
            headers["authorization"] = f"Bearer {self._token}"
        if self._signing_secret:
            headers.update(
                signed_headers(self._signing_secret, msg_id=f"msg_{uuid7()}", body=content)
            )
        target = f"{self._url}{path}"
        client = self._client()
        try:
            response = await client.request(
                method,
                target,
                content=content or None,
                headers=headers,
                params=params,
                follow_redirects=False,
                extensions={"timeout": httpx.Timeout(_TIMEOUT_S).as_dict()},
            )
        except httpx.HTTPError as error:
            raise StoreUnavailableError(self._target(), type(error).__name__) from error
        finally:
            # `host.http()` hands out a fresh client per call, so each one is
            # closed here rather than leaked per search.
            close = getattr(client, "aclose", None)
            if close is not None:
                await close()
        if response.status_code >= 500:
            raise StoreUnavailableError(self._target(), f"HTTP {response.status_code}")
        if response.status_code >= 400:
            raise KnowledgeProviderError(
                f"the knowledge service refused the request (HTTP {response.status_code}):"
                f" {_error_text(response)}"
            )
        if response.status_code == 204 or not response.content:
            return {}
        try:
            return response.json()
        except ValueError as error:
            raise KnowledgeProviderError("the knowledge service did not return JSON") from error

    def _client(self) -> Any:
        if self._http is not None:
            return self._http()
        from tamtree_plugin_sdk.http_client import SafeHttpClient

        return SafeHttpClient()

    def _target(self) -> str:
        return f"http:{httpx.URL(self._url).host}"


class _IngestingHttpKnowledgeProvider(HttpKnowledgeProvider):
    """The variant for a service that declares `capabilities.ingest`."""

    async def ingest(
        self, workspace_id: str, kb_id: str, docs: list[IngestDocument]
    ) -> list[IngestOutcome]:
        reply = await self._call(
            "POST",
            "/documents",
            {
                "workspace_id": workspace_id,
                "kb_id": kb_id,
                "documents": [
                    {
                        "document_id": doc.document_id,
                        "title": doc.title,
                        "uri": doc.uri,
                        "mime_type": doc.mime_type,
                        "content_base64": base64.b64encode(doc.content).decode(),
                        "metadata": dict(doc.metadata),
                    }
                    for doc in docs
                ],
            },
        )
        results = reply.get("results") if isinstance(reply, dict) else None
        by_id = {
            str(item.get("document_id")): item for item in results or [] if isinstance(item, dict)
        }
        outcomes: list[IngestOutcome] = []
        for doc in docs:
            item = by_id.get(doc.document_id)
            if item is None:
                outcomes.append(
                    IngestOutcome(document_id=doc.document_id, error="no result for this document")
                )
                continue
            outcomes.append(
                IngestOutcome(
                    document_id=doc.document_id,
                    provider_doc_id=str(item.get("provider_doc_id") or ""),
                    chunk_count=_as_int(item.get("chunk_count")),
                    error=str(item["error"]) if item.get("error") else None,
                )
            )
        return outcomes


def _chunk(item: Any) -> RetrievedChunk:
    if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item.get("id"):
        raise KnowledgeProviderError("a chunk from the knowledge service has no `id` or `text`")
    raw_citation = item.get("citation")
    citation = None
    if isinstance(raw_citation, dict):
        bbox = raw_citation.get("bbox")
        citation = Citation(
            uri=str(raw_citation.get("uri") or ""),
            title=str(raw_citation.get("title") or ""),
            page=_as_int(raw_citation.get("page")),
            bbox=(
                (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
                if isinstance(bbox, list) and len(bbox) == 4
                else None
            ),
            provider_doc_id=str(raw_citation.get("provider_doc_id") or ""),
            image_ref=str(raw_citation.get("image_ref") or ""),
        )
    metadata = item.get("metadata")
    score = item.get("score")
    return RetrievedChunk(
        id=str(item["id"]),
        document_id=str(item.get("document_id") or ""),
        document_title=str(item.get("document_title") or ""),
        ord=_as_int(item.get("ord")) or 0,
        text=item["text"],
        score=float(score) if isinstance(score, (int, float)) else 0.0,
        metadata=dict(metadata) if isinstance(metadata, dict) else {},
        citation=citation,
    )


def _as_int(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _error_text(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(body, dict) and body.get("error"):
        return str(body["error"])[:200]
    return response.text[:200]
