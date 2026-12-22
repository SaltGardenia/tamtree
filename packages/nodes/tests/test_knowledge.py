"""Knowledge sources + parse/chunk tests."""

import io
from typing import Any

import httpx
import pypdf
from tamtree_kernel import PluginRegistry
from tamtree_nodes.knowledge.sources import (
    MAX_CRAWL_PAGES,
    CrawlKnowledgeSource,
    UploadKnowledgeSource,
    UrlKnowledgeSource,
    chunk_text,
    normalize_exclude_selectors,
    parse_document,
)
from tamtree_plugin_sdk.extension_manifest import extension_manifest_of
from tamtree_plugin_sdk.testing import FakeIngestContext as SdkFakeIngestContext


class FakeIngestContext(SdkFakeIngestContext):
    """The SDK's v2 fake, plus the `(data, mime_type)` log these tests assert on.

    Subclassed rather than re-implemented now that `IngestContext` is v2: a
    hand-rolled v1-shaped context no longer satisfies the Protocol, and a second
    copy of the four new methods here would drift from the real one."""

    def __init__(self) -> None:
        super().__init__(workspace_id="ws-1", kb_id="kb-1")
        self.stored: list[tuple[bytes, str]] = []

    async def put_object(self, data: bytes, mime_type: str) -> str:
        self.stored.append((data, mime_type))
        return f"obj-{len(self.stored)}"


class FakeHttpClient:
    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    async def get(self, url: str) -> httpx.Response:
        return self._response


def test_chunk_windows_and_overlap() -> None:
    words = " ".join(f"w{i}" for i in range(100))
    chunks = chunk_text(words, target_tokens=40, overlap_pct=25)
    # step = 40 - 10 = 30 → windows start at 0, 30, 60 (60+40 covers the tail).
    assert len(chunks) == 3
    assert chunks[0].split()[0] == "w0"
    assert chunks[1].split()[0] == "w30"  # 25% overlap re-reads w30..w39
    assert chunks[0].split()[-1] == "w39"
    assert chunks[-1].split()[-1] == "w99"


def test_chunk_empty_and_single() -> None:
    assert chunk_text("") == []
    assert chunk_text("   ") == []
    assert chunk_text("only a few words", target_tokens=800) == ["only a few words"]


def test_parse_text_and_markdown() -> None:
    assert parse_document(b"# Title\n\nbody text", "text/markdown") == "# Title\n\nbody text"
    assert parse_document("café".encode(), "text/plain") == "café"


def test_parse_pdf_routes_through_pypdf() -> None:
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    parsed = parse_document(buffer.getvalue(), "application/pdf")
    assert isinstance(parsed, str)  # blank page → "", but the pypdf path ran


async def test_upload_source_points_at_existing_ref() -> None:
    source = UploadKnowledgeSource()
    ctx = FakeIngestContext()
    iterator = await source.fetch(
        {"content_ref": "obj-42", "filename": "handbook.md", "mime_type": "text/markdown"},
        ctx,
    )
    docs = [doc async for doc in iterator]
    assert len(docs) == 1
    assert docs[0].content_ref == "obj-42"
    assert docs[0].mime_type == "text/markdown"
    assert ctx.stored == []  # upload never re-writes the object store


async def test_url_source_fetches_and_stores() -> None:
    response = httpx.Response(200, content=b"hello world", headers={"content-type": "text/plain"})
    source = UrlKnowledgeSource(client=FakeHttpClient(response))  # type: ignore[arg-type]
    ctx = FakeIngestContext()
    iterator = await source.fetch({"url": "https://example.com/doc.txt"}, ctx)
    docs = [doc async for doc in iterator]
    assert len(docs) == 1
    assert docs[0].uri == "https://example.com/doc.txt"
    assert docs[0].mime_type == "text/plain"
    assert ctx.stored == [(b"hello world", "text/plain")]
    assert docs[0].content_ref == "obj-1"


def test_registry_discovers_both_kinds() -> None:
    registry = PluginRegistry()
    registry.discover()
    sources: dict[str, Any] = registry.knowledge_sources()
    assert "upload" in sources
    assert "url" in sources


def test_both_kinds_declare_an_extension_manifest() -> None:
    """The manifest is what the source picker renders from."""
    registry = PluginRegistry()
    registry.discover()
    for kind in ("upload", "url"):
        manifest = extension_manifest_of(registry.knowledge_sources()[kind])
        assert manifest is not None, f"{kind} declares no ExtensionManifest"
        # register() would have refused a mismatch; assert it anyway so the
        # relationship is stated where a reader of the backfill will see it.
        assert manifest.name == kind
        assert manifest.tier == "code"
        assert manifest.display_name


def test_url_declares_the_field_it_actually_reads() -> None:
    manifest = extension_manifest_of(UrlKnowledgeSource())
    assert manifest is not None
    assert [param.name for param in manifest.params] == ["url"]
    assert manifest.params[0].required is True


def test_upload_declares_no_user_facing_params() -> None:
    """`content_ref`/`mime_type` come from the document-create API, not a form."""
    manifest = extension_manifest_of(UploadKnowledgeSource())
    assert manifest is not None
    assert manifest.params == []


# -- Crawl discovery ----------------------------------------------


class RoutedHttpClient:
    """A fake keyed by URL, because a crawl makes many different requests.

    Anything not in the map answers 404, which is what a real site does for the
    `robots.txt` and `sitemap.xml` most of them do not have — so the default is
    the common case rather than a special one each test has to set up.
    """

    def __init__(self, pages: dict[str, httpx.Response]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    async def get(self, url: str) -> httpx.Response:
        self.requested.append(str(url))
        return self.pages.get(str(url), httpx.Response(404, content=b""))

    async def aclose(self) -> None:  # pragma: no cover - never owned by the source
        pass


def _html(body: str) -> httpx.Response:
    return httpx.Response(200, content=body.encode(), headers={"content-type": "text/html"})


def _xml(body: str) -> httpx.Response:
    return httpx.Response(200, content=body.encode(), headers={"content-type": "application/xml"})


def _sitemap(*urls: str) -> httpx.Response:
    entries = "".join(f"<url><loc>{url}</loc></url>" for url in urls)
    return _xml(
        '<?xml version="1.0"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{entries}</urlset>'
    )


async def _crawl(pages: dict[str, httpx.Response], config: dict[str, Any]) -> FakeIngestContext:
    source = CrawlKnowledgeSource(client=RoutedHttpClient(pages))  # type: ignore[arg-type]
    ctx = FakeIngestContext()
    iterator = await source.fetch(config, ctx)
    assert [doc async for doc in iterator] == [], "a crawl parent holds no content of its own"
    return ctx


async def test_crawl_emits_each_sitemap_url_as_a_discovered_child() -> None:
    """The shape discovery exists for: children with **no** content_ref, so nothing is
    downloaded during discovery and each page keeps its own status row."""
    ctx = await _crawl(
        {
            "https://docs.test/sitemap.xml": _sitemap("https://docs.test/a", "https://docs.test/b"),
        },
        {"url": "https://docs.test/"},
    )
    assert [child.uri for child in ctx.children] == ["https://docs.test/a", "https://docs.test/b"]
    for child in ctx.children:
        assert child.content_ref is None, "discovery must not fetch"
        assert child.source_kind == "url", "the child is ingested as a normal page later"


async def test_crawl_passes_its_selectors_down_to_every_page() -> None:
    """A child is a plain `url` document, so the DOM scoping has to travel with
    it — otherwise every page would index the site's navigation."""
    ctx = await _crawl(
        {"https://docs.test/sitemap.xml": _sitemap("https://docs.test/a")},
        {
            "url": "https://docs.test/",
            "content_selector": "main",
            "exclude_selectors": "nav, .sidebar",
        },
    )
    config = ctx.children[0].source_config
    assert config["url"] == "https://docs.test/a"
    assert config["content_selector"] == "main"
    assert config["exclude_selectors"] == ["nav", ".sidebar"]


async def test_crawl_falls_back_to_following_links_without_a_sitemap() -> None:
    ctx = await _crawl(
        {
            "https://docs.test/": _html(
                '<a href="/a">A</a><a href="/b">B</a><a href="#top">anchor</a>'
            ),
            "https://docs.test/a": _html('<a href="/c">C</a>'),
            "https://docs.test/b": _html(""),
            "https://docs.test/c": _html(""),
        },
        {"url": "https://docs.test/"},
    )
    found = [child.uri for child in ctx.children]
    assert found[0] == "https://docs.test/"
    # Breadth-first: the seed's own links come before anything they link to.
    assert found.index("https://docs.test/b") < found.index("https://docs.test/c")
    # A fragment is the same page; following it would index one document twice.
    assert not any("#" in uri for uri in found)


async def test_crawl_stays_on_the_seed_site() -> None:
    """Otherwise `max_pages` becomes a budget for indexing the internet."""
    ctx = await _crawl(
        {
            "https://docs.test/": _html(
                '<a href="https://evil.test/x">Away</a><a href="/a">Home</a>'
            ),
            "https://docs.test/a": _html(""),
        },
        {"url": "https://docs.test/", "use_sitemap": False},
    )
    assert all("evil.test" not in child.uri for child in ctx.children)


async def test_crawl_honours_max_pages_and_its_cap() -> None:
    ctx = await _crawl(
        {
            "https://docs.test/sitemap.xml": _sitemap(
                *[f"https://docs.test/p{i}" for i in range(50)]
            ),
        },
        {"url": "https://docs.test/", "max_pages": 3},
    )
    assert len(ctx.children) == 3

    capped = await _crawl(
        {
            "https://docs.test/sitemap.xml": _sitemap(
                *[f"https://docs.test/p{i}" for i in range(MAX_CRAWL_PAGES + 20)]
            ),
        },
        # Clamped, not rejected (the convention) — every value in range is
        # servable, and a number box that refuses to save is hostile.
        {"url": "https://docs.test/", "max_pages": 5000},
    )
    assert len(capped.children) == MAX_CRAWL_PAGES


async def test_crawl_respects_robots_txt() -> None:
    """It runs unattended, on a schedule, against sites the user does not own."""
    ctx = await _crawl(
        {
            "https://docs.test/robots.txt": httpx.Response(
                200, content=b"User-agent: *\nDisallow: /private\n"
            ),
            "https://docs.test/sitemap.xml": _sitemap(
                "https://docs.test/public", "https://docs.test/private/secret"
            ),
        },
        {"url": "https://docs.test/"},
    )
    assert [child.uri for child in ctx.children] == ["https://docs.test/public"]


async def test_a_missing_robots_txt_is_no_policy_rather_than_a_refusal() -> None:
    """Most sites have none, and reading its absence as "disallowed" would make
    the feature useless on most of the web."""
    ctx = await _crawl(
        {"https://docs.test/sitemap.xml": _sitemap("https://docs.test/a")},
        {"url": "https://docs.test/"},
    )
    assert [child.uri for child in ctx.children] == ["https://docs.test/a"]


async def test_crawl_follows_one_level_of_sitemap_index() -> None:
    index = _xml(
        '<?xml version="1.0"?>'
        '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<sitemap><loc>https://docs.test/sitemap-1.xml</loc></sitemap>"
        "</sitemapindex>"
    )
    ctx = await _crawl(
        {
            "https://docs.test/sitemap.xml": index,
            "https://docs.test/sitemap-1.xml": _sitemap("https://docs.test/deep"),
        },
        {"url": "https://docs.test/"},
    )
    assert [child.uri for child in ctx.children] == ["https://docs.test/deep"]


async def test_crawl_refuses_a_sitemap_that_declares_entities() -> None:
    """The sitemap is attacker-supplied XML, and stdlib ElementTree expands
    internal entities (billion laughs). The entity here is harmless — stdlib
    would expand it into a `<loc>` — so the test proves refusal without
    shipping a bomb: the crawl treats the document as unusable and falls back
    to following links."""
    bomb = _xml(
        '<?xml version="1.0"?>'
        '<!DOCTYPE urlset [<!ENTITY a "https://docs.test/from-entity">]>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        "<url><loc>&a;</loc></url></urlset>"
    )
    ctx = await _crawl(
        {"https://docs.test/sitemap.xml": bomb, "https://docs.test/": _html("")},
        {"url": "https://docs.test/"},
    )
    assert [child.uri for child in ctx.children] == ["https://docs.test/"]


async def test_crawl_declares_a_manifest_and_registers() -> None:
    registry = PluginRegistry()
    registry.discover()
    assert "crawl" in registry.knowledge_sources()
    manifest = extension_manifest_of(registry.knowledge_sources()["crawl"])
    assert manifest is not None
    assert manifest.name == "crawl"
    assert {param.name for param in manifest.params} == {
        "url",
        "max_pages",
        "use_sitemap",
        "content_selector",
        "exclude_selectors",
    }


def test_exclude_selectors_accept_a_string_or_a_list() -> None:
    """The API sends a list; the manifest-driven form sends one comma-separated
    string. Both mean the same thing and must hash the same (fingerprint)."""
    assert normalize_exclude_selectors("nav, .sidebar , footer") == ["nav", ".sidebar", "footer"]
    assert normalize_exclude_selectors(["nav", " ", "footer"]) == ["nav", "footer"]
    assert normalize_exclude_selectors(None) == []
    assert normalize_exclude_selectors("") == []
