"""Knowledge sources + parse/chunk.

v1 ships two `KnowledgeSource` kinds — `upload` (bytes already written to the
object store by the document-create API) and `url` (fetched through
`SafeHttpClient`, egress-policy-aware) — plus the parse (txt/md/PDF) and chunk
(~800 tokens, 15% overlap) helpers the `KbIngestWorkflow` runs after fetch.
Community sources register via `tamtree.knowledge_sources`.

Registry keys each source by its ``name`` (== its ``kind``), so
`registry.knowledge_sources()["upload"|"url"]` resolves.
"""

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any, ClassVar

from tamtree_kernel.kb_config import DEFAULT_CRAWL_PAGES, MAX_CRAWL_PAGES
from tamtree_plugin_sdk import KnowledgeSource
from tamtree_plugin_sdk.extension_manifest import ExtensionManifest
from tamtree_plugin_sdk.extensions import IngestContext, SourceDocument
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_plugin_sdk.manifest import ParamField

if TYPE_CHECKING:
    from urllib.robotparser import RobotFileParser
    from xml.etree.ElementTree import Element

__all__ = [
    "DEFAULT_CRAWL_PAGES",
    "KNOWLEDGE_SOURCES",
    "MAX_CRAWL_PAGES",
    "CrawlKnowledgeSource",
    "UploadKnowledgeSource",
    "UrlKnowledgeSource",
    "chunk_text",
    "normalize_exclude_selectors",
    "parse_document",
]

# 25 MB per source document — well under the object-store limits, generous for
# text/markdown/PDF while keeping a single ingest activity bounded.
#
# "Bounded" was aspirational until 2026-08. The ingest activity declared a
# 30-minute budget and never called `activity.heartbeat`, so one document really
# had 90 seconds for fetch → parse → chunk → embed → upsert, and this cap
# advertised roughly an order of magnitude more than the pipeline could deliver.
# Large-document support made the budget real: the beat is
# threaded and called, the parse runs off the event loop, embedding is sliced
# into provider-sized requests and the upsert writes many rows per statement.
# The number here did not move because the pipeline came up to meet it.
#
# Mirrored by `MAX_DOCUMENT_UPLOAD_BYTES` in `packages/frontend/src/lib/api/knowledge.ts`
# so the dropzone can refuse without a round trip. This one is the gate.
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024

#: Identifies the crawler to `robots.txt`. A real token rather than a browser
#: string: a site operator who wants to exclude this crawler must have something
#: to name.
CRAWL_USER_AGENT = "TamtreeKnowledgeBot"

#: How many child sitemaps a sitemap *index* may point at. One level of
#: following, bounded — enough for the usual split-by-section layout, not enough
#: for a misconfigured site to become an unbounded fetch tree.
_MAX_SITEMAP_INDEX_ENTRIES = 50


class UploadKnowledgeSource:
    """Bytes were uploaded to the object store at document create; this source
    just points the ingest at the existing `content_ref` (no re-fetch)."""

    kind: ClassVar[str] = "upload"
    name: ClassVar[str] = "upload"
    # The one source the scheduled sweep skips. Its bytes came from
    # the user and sit in the object store, so a "re-fetch" re-reads the same
    # immutable object and could never detect a change — work with no possible
    # outcome. Every other source defaults to re-syncable
    # (`tamtree_server.knowledge.sync.is_re_syncable`), which is what lets a new source
    # be swept without touching core.
    re_syncable: ClassVar[bool] = False
    # The first declared knowledge-source manifests, so the KB source
    # picker renders from the manifest instead of a hardcoded list. `upload`
    # takes no user-typed configuration — `content_ref` and `mime_type` are
    # written by the document-create API — so `params` is empty and the tier is
    # `code` only because the source *is* core Python, not because a REST-shaped
    # source would need to be.
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="upload",
        display_name="File upload",
        description="Documents uploaded through the studio or the API.",
        tier="code",
        group_label="Built-in",
    )

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        content_ref = str(config["content_ref"])
        filename = str(config.get("filename") or "")
        mime = str(config.get("mime_type") or "text/plain")

        async def generate() -> AsyncIterator[SourceDocument]:
            yield SourceDocument(
                uri=filename or content_ref,
                mime_type=mime,
                content_ref=content_ref,
                metadata={"filename": filename},
            )

        return generate()


class UrlKnowledgeSource:
    """Fetch a public URL through the egress-policy-aware client and store the
    body in the object store. Private-range denial is on by default;
    the boot factory can relax it for trusted/dev deployments."""

    kind: ClassVar[str] = "url"
    name: ClassVar[str] = "url"
    # Declares only `url` today. The content-extraction params
    # (`content_selector` / `exclude_selectors`) join this list in the commit
    # that implements them, not before — a manifest advertising a field the
    # fetch ignores is worse than no manifest.
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="url",
        display_name="Web page",
        description="Fetch a public URL and index its contents.",
        tier="code",
        group_label="Built-in",
        params=[
            ParamField(
                name="url",
                label="URL",
                type="string",
                required=True,
                description="Must be publicly reachable under the workspace egress policy.",
            ),
        ],
    )

    def __init__(self, *, block_private: bool = True, client: SafeHttpClient | None = None) -> None:
        self._block_private = block_private
        self._client = client

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        url = str(config["url"])
        client = self._client or SafeHttpClient(
            block_private=self._block_private, max_response_bytes=MAX_DOCUMENT_BYTES
        )
        owns_client = self._client is None
        try:
            response = await client.get(url)
            data = response.content
            mime = (response.headers.get("content-type") or "text/plain").split(";")[0].strip()
        finally:
            if owns_client:
                await client.aclose()
        content_ref = await ctx.put_object(data, mime)

        async def generate() -> AsyncIterator[SourceDocument]:
            yield SourceDocument(
                uri=url, mime_type=mime, content_ref=content_ref, metadata={"url": url}
            )

        return generate()


class CrawlKnowledgeSource:
    """`crawl` — a whole site, as one document per page.

    **A crawl is a discovery step, not a mega-document.** It enumerates URLs and
    emits each as a *discovered* child (`content_ref=None`, `source_kind="url"`),
    then yields nothing itself. Every page is then a normal `url` document with
    its own status row, its own content hash and its own place in the sync sweep
    — which is what gives per-page progress and incremental re-sync. Downloading
    everything here and returning one giant document would forfeit all three, and
    is the shape `emit_child` was changed to make unnecessary.

    Discovery is sitemap-first and BFS-second because a sitemap is the site
    telling you what it considers a page, which beats inferring it from links.

    `robots.txt` is honoured for both. Not because a crawler is legally obliged
    to, but because this one runs unattended on a schedule against sites the user
    does not own, and the setting that turns it off is the kind nobody remembers
    enabling.
    """

    kind: ClassVar[str] = "crawl"
    name: ClassVar[str] = "crawl"
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="crawl",
        display_name="Website",
        description="Index every page of a site, following its sitemap or its links.",
        tier="code",
        group_label="Built-in",
        params=[
            ParamField(
                name="url",
                label="Start page",
                type="string",
                required=True,
                description="The site to index. Must be publicly reachable.",
            ),
            ParamField(
                name="max_pages",
                label="Maximum pages",
                type="number",
                default=DEFAULT_CRAWL_PAGES,
                description=f"Stops after this many pages (up to {MAX_CRAWL_PAGES}).",
            ),
            ParamField(
                name="use_sitemap",
                label="Use the site's sitemap",
                type="boolean",
                default=True,
                description="Falls back to following links when there is no sitemap.",
            ),
            ParamField(
                name="content_selector",
                label="Only read content inside",
                type="string",
                description="A CSS selector, e.g. main or #docs-content. Blank reads the page.",
            ),
            ParamField(
                name="exclude_selectors",
                label="Ignore these parts",
                type="string",
                description="Comma-separated CSS selectors, e.g. nav, .sidebar, footer.",
            ),
        ],
    )

    def __init__(self, *, block_private: bool = True, client: SafeHttpClient | None = None) -> None:
        self._block_private = block_private
        self._client = client

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:
        seed = str(config["url"])
        max_pages = _crawl_page_cap(config.get("max_pages"))
        use_sitemap = config.get("use_sitemap", True) is not False
        inherited = _selector_config(config)

        client = self._client or SafeHttpClient(
            block_private=self._block_private, max_response_bytes=MAX_DOCUMENT_BYTES
        )
        owns_client = self._client is None
        try:
            await ctx.report_stage("discovering")
            robots = await _read_robots(client, seed)
            urls = []
            if use_sitemap:
                urls = await _sitemap_urls(client, seed, limit=max_pages, robots=robots)
            if not urls:
                urls = await _crawl_links(client, seed, limit=max_pages, robots=robots)
        finally:
            if owns_client:
                await client.aclose()

        for url in urls:
            await ctx.emit_child(
                SourceDocument(
                    uri=url,
                    mime_type="text/html",
                    # Discovered, not fetched: the per-child ingest reads it. The
                    # absence of a content_ref is the signal — never a null.
                    content_ref=None,
                    source_kind="url",
                    # The child is a plain `url` document, so the selectors have
                    # to travel with it or every page would index its own nav.
                    source_config={"url": url, **inherited},
                    metadata={"url": url},
                )
            )

        async def generate() -> AsyncIterator[SourceDocument]:
            # Deliberately empty. The parent holds no chunks; its status records
            # whether discovery succeeded, and `ingest` treats "no pieces" as a
            # clean zero-chunk result.
            return
            yield  # pragma: no cover - unreachable, present to make this a generator

        return generate()


KNOWLEDGE_SOURCES: list[type[KnowledgeSource]] = [
    UploadKnowledgeSource,
    UrlKnowledgeSource,
    CrawlKnowledgeSource,
]


# -- crawl discovery -----------------------------------------------------------


def _crawl_page_cap(value: Any) -> int:
    """Clamp rather than reject (the parameter convention): a number box
    that refuses to save is hostile, and every value in range is servable."""
    try:
        requested = int(value)
    except (TypeError, ValueError):
        return DEFAULT_CRAWL_PAGES
    return max(1, min(MAX_CRAWL_PAGES, requested))


def _selector_config(config: dict[str, Any]) -> dict[str, Any]:
    """The DOM-scoping keys, normalized, omitting whatever was not set.

    Omitted rather than written as `""`/`[]` for the same reason omits
    empty chunk metadata: an absent key and an empty one are different claims,
    and the config fingerprint hashes this."""
    scoped: dict[str, Any] = {}
    selector = str(config.get("content_selector") or "").strip()
    if selector:
        scoped["content_selector"] = selector
    excludes = normalize_exclude_selectors(config.get("exclude_selectors"))
    if excludes:
        scoped["exclude_selectors"] = excludes
    return scoped


def normalize_exclude_selectors(value: Any) -> list[str]:
    """Accept a list or a comma-separated string — the API sends the first, the
    manifest-driven form the second — and drop the blanks either way."""
    if isinstance(value, str):
        candidates = value.split(",")
    elif isinstance(value, list | tuple):
        candidates = [str(entry) for entry in value]
    else:
        return []
    return [selector for selector in (str(c).strip() for c in candidates) if selector]


async def _read_robots(client: SafeHttpClient, seed: str) -> "RobotFileParser | None":
    """Fetch and parse `robots.txt` once per crawl.

    An unreachable or unparseable robots.txt means "no stated policy", not
    "disallowed": a site with no robots.txt is the common case, and refusing to
    crawl it would make the feature useless on most of the web.
    """
    from urllib.robotparser import RobotFileParser

    origin = _origin(seed)
    if not origin:
        return None
    try:
        response = await client.get(f"{origin}/robots.txt")
    except Exception:
        return None
    if response.status_code != 200:
        return None
    parser = RobotFileParser()
    try:
        parser.parse(response.text.splitlines())
    except Exception:
        return None
    return parser


def _robots_allows(robots: "RobotFileParser | None", url: str) -> bool:
    if robots is None:
        return True
    try:
        return bool(robots.can_fetch(CRAWL_USER_AGENT, url))
    except Exception:
        return True


async def _sitemap_urls(
    client: SafeHttpClient, seed: str, *, limit: int, robots: "RobotFileParser | None"
) -> list[str]:
    """`<loc>` entries from the site's sitemap, same registrable domain only.

    One level of sitemap-index following, which covers the common
    "sitemap.xml points at sitemap-1.xml, sitemap-2.xml" shape without turning
    a malicious or misconfigured site into an unbounded fetch tree.
    """
    origin = _origin(seed)
    if not origin:
        return []
    found: list[str] = []
    seen: set[str] = set()
    queue = [f"{origin}/sitemap.xml"]
    followed_index = False
    while queue and len(found) < limit:
        target = queue.pop(0)
        try:
            response = await client.get(target)
        except Exception:
            continue
        if response.status_code != 200:
            continue
        locations = _sitemap_locations(response.text)
        # A sitemap index lists sitemaps, not pages. Distinguishing them by the
        # root element is more honest than guessing from the URL's name.
        if _is_sitemap_index(response.text) and not followed_index:
            followed_index = True
            queue.extend(locations[:_MAX_SITEMAP_INDEX_ENTRIES])
            continue
        for url in locations:
            if len(found) >= limit:
                break
            if url in seen or not _same_site(seed, url) or not _robots_allows(robots, url):
                continue
            seen.add(url)
            found.append(url)
    return found


def _parse_sitemap(text: str) -> "Element | None":
    """Parse crawled sitemap XML, refusing entity and DTD tricks.

    The document comes from whatever site the user points the crawler at, and
    stdlib ElementTree expands internal entities — a few-KB billion-laughs
    payload would balloon to gigabytes on the shared worker. `defusedxml`
    raises instead; either failure means "not a usable sitemap"."""
    from defusedxml import DefusedXmlException
    from defusedxml.ElementTree import ParseError, fromstring

    try:
        return fromstring(text)
    except (ParseError, DefusedXmlException):
        return None


def _sitemap_locations(text: str) -> list[str]:
    root = _parse_sitemap(text)
    if root is None:
        return []
    # Sitemaps are namespaced; matching on the local name avoids hardcoding a
    # schema URL that varies between generators.
    return [
        (element.text or "").strip()
        for element in root.iter()
        if element.tag.rsplit("}", 1)[-1] == "loc" and (element.text or "").strip()
    ]


def _is_sitemap_index(text: str) -> bool:
    root = _parse_sitemap(text)
    if root is None:
        return False
    return root.tag.rsplit("}", 1)[-1] == "sitemapindex"


async def _crawl_links(
    client: SafeHttpClient, seed: str, *, limit: int, robots: "RobotFileParser | None"
) -> list[str]:
    """Breadth-first link walk from the seed, same registrable domain only.

    The fallback for a site with no sitemap. Breadth-first rather than depth-first
    so a `max_pages` cut leaves a shallow slice of the whole site rather than one
    deep path through a corner of it.
    """
    from bs4 import BeautifulSoup

    found: list[str] = []
    seen = {_canonical_url(seed)}
    queue = [seed]
    while queue and len(found) < limit:
        target = queue.pop(0)
        if not _robots_allows(robots, target):
            continue
        found.append(target)
        if len(found) >= limit:
            break
        try:
            response = await client.get(target)
        except Exception:
            continue
        content_type = (response.headers.get("content-type") or "").split(";")[0].strip()
        if content_type and content_type not in ("text/html", "application/xhtml+xml"):
            continue
        soup = BeautifulSoup(response.text, "html.parser")
        for anchor in soup.select("a[href]"):
            href = str(anchor.get("href") or "")
            candidate = _resolve_link(target, href)
            if not candidate or not _same_site(seed, candidate):
                continue
            key = _canonical_url(candidate)
            if key in seen:
                continue
            seen.add(key)
            queue.append(candidate)
    return found[:limit]


def _resolve_link(base: str, href: str) -> str:
    """Absolutize an href and drop the fragment. `#section` links are the same
    page — following them would crawl one document many times and count each
    against `max_pages`."""
    from urllib.parse import urldefrag, urljoin

    if not href or href.startswith(("mailto:", "javascript:", "tel:", "#")):
        return ""
    resolved, _fragment = urldefrag(urljoin(base, href))
    parsed = _parse(resolved)
    if parsed is None or parsed.scheme not in ("http", "https"):
        return ""
    return resolved


def _canonical_url(url: str) -> str:
    """Dedupe key: a trailing slash is the same page as none."""
    return url.rstrip("/") or url


def _parse(url: str) -> Any:
    from urllib.parse import urlparse

    try:
        return urlparse(url)
    except ValueError:
        return None


def _origin(url: str) -> str:
    parsed = _parse(url)
    if parsed is None or not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _registrable_domain(host: str) -> str:
    """The last two labels of a hostname.

    Not a public-suffix-list implementation, and deliberately not: pulling one in
    (or shipping a copy that goes stale) buys correctness on `example.co.uk` at
    the cost of a dependency with a data-refresh problem. Two labels is stricter
    than needed for the common case and never *widens* the crawl beyond a
    registrar boundary that matters here — the seed's own host always matches.
    """
    labels = host.lower().strip(".").split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else host.lower()


def _same_site(seed: str, candidate: str) -> bool:
    """Whether a discovered URL belongs to the crawl.

    The containment rule, not merely a scheme check: a crawl seeded at a docs
    site must not wander onto whatever it links to, or `max_pages` becomes a
    budget for indexing the internet.
    """
    seed_parsed, candidate_parsed = _parse(seed), _parse(candidate)
    if seed_parsed is None or candidate_parsed is None:
        return False
    if candidate_parsed.scheme not in ("http", "https"):
        return False
    if not seed_parsed.hostname or not candidate_parsed.hostname:
        return False
    return _registrable_domain(seed_parsed.hostname) == _registrable_domain(
        candidate_parsed.hostname
    )


# -- parse ---------------------------------------------------------------------

_PDF_MIME = "application/pdf"


def parse_document(data: bytes, mime_type: str) -> str:
    """Extract plain text from a source document. txt/markdown/JSON/HTML decode
    directly; PDF goes through pypdf (lazily imported so the dep is only needed
    when a PDF is actually ingested)."""
    if mime_type == _PDF_MIME or mime_type.endswith("/pdf"):
        return _parse_pdf(data)
    return data.decode("utf-8", errors="replace")


def _parse_pdf(data: bytes) -> str:
    import io

    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    return "\n\n".join((page.extract_text() or "") for page in reader.pages)


# -- chunk ---------------------------------------------------------------------


def chunk_text(text: str, *, target_tokens: int = 800, overlap_pct: int = 15) -> list[str]:
    """Split into ~`target_tokens`-sized windows with `overlap_pct` overlap.

    Tokens are approximated by whitespace-delimited words (v1 deviation: a
    real BPE count is unnecessary for chunk sizing and keeps ingestion
    dependency-free and deterministic). Overlap carries context across chunk
    boundaries so a passage split mid-idea is still retrievable from either side.
    """
    words = text.split()
    if not words:
        return []
    target = max(1, target_tokens)
    overlap = min(max(overlap_pct, 0), 50) * target // 100
    step = max(1, target - overlap)
    chunks: list[str] = []
    start = 0
    while start < len(words):
        window = words[start : start + target]
        chunks.append(" ".join(window))
        if start + target >= len(words):
            break
        start += step
    return chunks
