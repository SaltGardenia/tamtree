"""The server's `IngestContext` v2 against a real database.

The cross-workspace assertion runs on `app_engine` (`tamtree_app`, NOBYPASSRLS).
On the dev superuser connection RLS is not enforcing, so an isolation test there
would prove nothing — the known-environment caveat this work carries.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import IngestContext, SourceDocument
from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_PROVIDERS, GROUP_KNOWLEDGE_SOURCES
from tamtree_plugin_sdk.http_client import SafeHttpClient
from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider
from tamtree_server.knowledge.ingest import _IngestContext
from tamtree_server.platform.host_services import ServerHostServices
from tamtree_server.platform.settings import Settings

ROOT = b"\x2b" * 32


async def _seed_kb(admin: AsyncEngine, slug: str) -> tuple[str, str, str]:
    """Seeded on `admin_engine`; every assertion below runs the context on
    `app_engine`, the NOBYPASSRLS role where isolation is actually enforcing."""
    workspace_id, kb_id, document_id = str(uuid.uuid4()), str(uuid7()), str(uuid7())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": workspace_id, "s": f"{slug}-{uuid.uuid4().hex[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile)"
                " VALUES (:id, :ws, 'KB', 'fake')"
            ),
            {"id": kb_id, "ws": workspace_id},
        )
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, uri)"
                " VALUES (:id, :ws, :kb, 'crawl', 'https://example.invalid/index')"
            ),
            {"id": document_id, "ws": workspace_id, "kb": kb_id},
        )
    return workspace_id, kb_id, document_id


def _context(
    engine: AsyncEngine,
    workspace_id: str,
    kb_id: str,
    document_id: str,
    *,
    host: Any = None,
) -> _IngestContext:
    return _IngestContext(
        InMemoryObjectStore(),
        workspace_id,
        kb_id,
        document_id=document_id,
        engine=engine,
        host=host,
    )


def _host_with_credentials(engine: AsyncEngine) -> ServerHostServices:
    """A host whose credential provider is the real envelope one."""
    host = ServerHostServices(settings=Settings(), engine=engine)
    registry = PluginRegistry(host=host)
    registry.register(
        GROUP_CREDENTIAL_PROVIDERS,
        "envelope",
        EnvelopeEncryptionProvider(engine, EnvelopeCrypto(ROOT)),
        plugin="tamtree-server",
    )
    host.bind(registry)
    return host


async def _store_credential(engine: AsyncEngine, workspace_id: str, payload: str) -> str:
    credential_id = str(uuid7())
    crypto = EnvelopeCrypto(ROOT)
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(
            conn, workspace_id, payload, aad=credential_aad(workspace_id, credential_id)
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'acme', 'api_key', :blob)"
            ),
            {"id": credential_id, "ws": workspace_id, "blob": blob},
        )
    return credential_id


# -- the protocol --------------------------------------------------------------


def test_the_server_context_satisfies_v2() -> None:
    ctx = _IngestContext(InMemoryObjectStore(), "ws", "kb")
    assert isinstance(ctx, IngestContext)


def test_http_is_the_policed_client() -> None:
    ctx = _IngestContext(InMemoryObjectStore(), "ws", "kb")
    assert isinstance(ctx.http(), SafeHttpClient)


async def test_credential_without_a_host_is_a_key_error() -> None:
    """An ephemeral registry has no host. That must look to a source exactly like
    a credential that does not exist, never like an empty one that does."""
    ctx = _IngestContext(InMemoryObjectStore(), "ws", "kb")
    with pytest.raises(KeyError):
        await ctx.credential("cred-1")


# -- credential() ---------------------------------------------------------------


async def test_credential_resolves_in_workspace(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "credok")
    credential_id = await _store_credential(app_engine, workspace_id, '{"api_key":"s3cret"}')
    ctx = _context(
        app_engine, workspace_id, kb_id, document_id, host=_host_with_credentials(app_engine)
    )
    assert await ctx.credential(credential_id) == {"api_key": "s3cret"}


async def test_credential_cannot_reach_out_of_the_workspace(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """BC-D: the context is workspace-scoped and takes no `workspace_id`, so the
    only workspace a source can name is its own — and the provider enforces it
    regardless. Another workspace's id is indistinguishable from a missing one."""
    owner, _, _ = await _seed_kb(admin_engine, "credowner")
    intruder_ws, intruder_kb, intruder_doc = await _seed_kb(admin_engine, "credintruder")
    credential_id = await _store_credential(app_engine, owner, '{"api_key":"s3cret"}')

    ctx = _context(
        app_engine,
        intruder_ws,
        intruder_kb,
        intruder_doc,
        host=_host_with_credentials(app_engine),
    )
    with pytest.raises(KeyError):
        await ctx.credential(credential_id)


# -- report_stage ---------------------------------------------------------------


async def test_report_stage_records_progress(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "stage")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)
    await ctx.report_stage("downloading 12/40")
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        stage = (
            await conn.execute(
                text("SELECT ingest_stage FROM kb_documents WHERE id = :d"), {"d": document_id}
            )
        ).scalar_one()
    assert stage == "downloading 12/40"


async def test_report_stage_failure_does_not_fail_the_ingest(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Best-effort by contract: a source that has already pulled gigabytes must
    not lose them because a progress write lost a race."""
    workspace_id, kb_id, _ = await _seed_kb(admin_engine, "stagefail")
    # A document id that is not a uuid at all — the write raises inside the driver.
    ctx = _context(app_engine, workspace_id, kb_id, "not-a-uuid")
    await ctx.report_stage("still going")  # must not raise


async def test_report_stage_is_a_noop_without_a_document(app_engine: AsyncEngine) -> None:
    ctx = _IngestContext(InMemoryObjectStore(), "ws", "kb", engine=app_engine)
    await ctx.report_stage("nowhere to put this")


# -- emit_child -----------------------------------------------------------------


def _child(uri: str, *, mime: str = "text/plain", ref: str = "obj-1") -> SourceDocument:
    return SourceDocument(uri=uri, mime_type=mime, content_ref=ref, metadata={"etag": "v1"})


async def test_emit_child_creates_a_row_linked_to_its_parent(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "child")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)
    child_id = await ctx.emit_child(_child("s3://bucket/a.pdf", mime="application/pdf"))

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text(
                    "SELECT parent_document_id, kb_id, uri, mime_type, status, source_config"
                    " FROM kb_documents WHERE id = :id"
                ),
                {"id": child_id},
            )
        ).first()
    assert row is not None
    assert str(row.parent_document_id) == document_id
    assert str(row.kb_id) == kb_id
    assert row.uri == "s3://bucket/a.pdf"
    assert row.mime_type == "application/pdf"
    assert row.status == "pending"
    assert row.source_config["content_ref"] == "obj-1"


async def test_emit_child_is_idempotent_on_the_same_key(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """A re-fetch rediscovers the same remote object; it must update that child,
    not add a second one, or every re-ingest would double the KB."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "childdedupe")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)
    first = await ctx.emit_child(_child("s3://bucket/a.pdf"))
    again = await ctx.emit_child(_child("s3://bucket/a.pdf", mime="application/pdf", ref="obj-2"))
    other = await ctx.emit_child(_child("s3://bucket/b.pdf"))

    assert first == again
    assert other != first
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        count = (
            await conn.execute(
                text("SELECT count(*) FROM kb_documents WHERE parent_document_id = :p"),
                {"p": document_id},
            )
        ).scalar_one()
        updated = (
            await conn.execute(
                text("SELECT mime_type, source_config FROM kb_documents WHERE id = :id"),
                {"id": first},
            )
        ).first()
    assert count == 2
    assert updated is not None
    assert updated.mime_type == "application/pdf"
    assert updated.source_config["content_ref"] == "obj-2"


async def test_children_go_when_their_parent_does(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """`ON DELETE CASCADE`: a child has no meaning without its parent, and an
    orphan is a row the pruning pass would have to hunt for."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "childcascade")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)
    await ctx.emit_child(_child("s3://bucket/a.pdf"))
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(text("DELETE FROM kb_documents WHERE id = :d"), {"d": document_id})
        remaining = (
            await conn.execute(
                text("SELECT count(*) FROM kb_documents WHERE kb_id = :kb"), {"kb": kb_id}
            )
        ).scalar_one()
    assert remaining == 0


async def test_two_top_level_documents_may_share_a_uri(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The unique index is partial on purpose: uploading the same file twice is
    two legitimate documents, and only *children* are deduped by URI."""
    workspace_id, kb_id, _ = await _seed_kb(admin_engine, "sharuri")
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        for _ in range(2):
            await conn.execute(
                text(
                    "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, uri)"
                    " VALUES (:id, :ws, :kb, 'upload', 'upload://same.pdf')"
                ),
                {"id": str(uuid7()), "ws": workspace_id, "kb": kb_id},
            )
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM kb_documents"
                    " WHERE kb_id = :kb AND uri = 'upload://same.pdf'"
                ),
                {"kb": kb_id},
            )
        ).scalar_one()
    assert count == 2


async def test_emit_child_needs_a_parent(app_engine: AsyncEngine) -> None:
    ctx = _IngestContext(InMemoryObjectStore(), "ws", "kb", engine=app_engine)
    with pytest.raises(RuntimeError, match="parent document"):
        await ctx.emit_child(_child("s3://bucket/a.pdf"))


# -- Discovery without content -----------------------------------------------


def _discovered(uri: str, *, kind: str = "url", **config: Any) -> SourceDocument:
    """A child the source found but has not read — no `content_ref`."""
    return SourceDocument(uri=uri, mime_type="text/html", source_kind=kind, source_config=config)


class _StubSource:
    """The minimum that satisfies the `KnowledgeSource` Protocol at registration."""

    kind: ClassVar[str] = ""

    async def fetch(
        self, config: dict[str, Any], ctx: IngestContext
    ) -> AsyncIterator[SourceDocument]:  # pragma: no cover - registration only
        raise NotImplementedError


def _registry_serving(*kinds: str) -> PluginRegistry:
    """A registry that really serves `kinds`, registered through the real API.

    Goes through `register()` rather than poking `_families` so the boot-time
    Protocol check runs — otherwise this fixture could vouch for a shape the
    platform would refuse at boot, and the test would prove the wrong thing.
    """
    registry = PluginRegistry()
    for kind in kinds:
        source = type(f"Source_{kind}", (_StubSource,), {"kind": kind})
        registry.register(GROUP_KNOWLEDGE_SOURCES, kind, source(), plugin="tests")
    return registry


async def test_a_discovered_child_lands_pending_with_its_kind_and_config(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 1: enumeration without download. A crawl lists URLs it has not
    fetched; each becomes a routable `pending` row carrying what the later
    per-child ingest needs (here, the inherited DOM selectors)."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "discover")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    child_id = await ctx.emit_child(
        _discovered("https://example.invalid/a", content_selector="main", exclude_selectors=["nav"])
    )

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text(
                    "SELECT source_kind, status, source_config, parent_document_id"
                    " FROM kb_documents WHERE id = :id"
                ),
                {"id": child_id},
            )
        ).first()
    assert row is not None
    # Routable: the dispatch keys on `source_kind`, and `child` is served by nobody.
    assert row.source_kind == "url"
    assert row.status == "pending"
    assert str(row.parent_document_id) == document_id
    assert row.source_config["content_selector"] == "main"
    assert row.source_config["exclude_selectors"] == ["nav"]


async def test_a_discovered_child_is_distinguishable_from_a_failed_fetch(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 4. `content_ref` is *absent*, not null: a reader tests for the
    key, so "not yet fetched" cannot be misread as "fetched and the bytes went
    missing" — which the progress UI and retry logic would otherwise have to guess."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "discovervsfail")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    discovered = await ctx.emit_child(_discovered("https://example.invalid/a"))
    fetched = await ctx.emit_child(_child("https://example.invalid/b", ref="obj-9"))

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = {
            str(r.id): r.source_config
            for r in (
                await conn.execute(
                    text(
                        "SELECT id, source_config FROM kb_documents WHERE parent_document_id = :p"
                    ),
                    {"p": document_id},
                )
            ).all()
        }
    assert "content_ref" not in rows[discovered]
    assert rows[fetched]["content_ref"] == "obj-9"


async def test_a_fetched_child_is_unchanged_by_discovery(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 3: byte-identical for every earlier caller. A source that passes
    a `content_ref` and names no kind still gets the platform's `child` marker and
    the same `source_config` shape — asserted, not assumed."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "fetchedsame")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    child_id = await ctx.emit_child(_child("s3://bucket/a.pdf", ref="obj-1"))

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT source_kind, source_config FROM kb_documents WHERE id = :id"),
                {"id": child_id},
            )
        ).first()
    assert row is not None
    assert row.source_kind == "child"
    assert row.source_config == {"content_ref": "obj-1", "metadata": {"etag": "v1"}}


async def test_a_discovered_child_must_name_a_source(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """No content and no kind means nothing would ever ingest the row. Refused at
    emit time, where the caller's bug is, rather than leaving a document stuck at
    `pending` for someone to diagnose later."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "nokind")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    with pytest.raises(ValueError, match="no source_kind"):
        await ctx.emit_child(SourceDocument(uri="https://example.invalid/a", mime_type="text/html"))


async def test_an_unserved_source_kind_is_refused_naming_the_kind(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 5, and: validated against the registry, never a hardcoded
    vendor list. The message names the kind because the caller typed it."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "badkind")
    ctx = _IngestContext(
        InMemoryObjectStore(),
        workspace_id,
        kb_id,
        document_id=document_id,
        engine=app_engine,
        registry=_registry_serving("url", "upload"),
    )

    with pytest.raises(ValueError, match="'s3'"):
        await ctx.emit_child(_discovered("s3://bucket/a.pdf", kind="s3"))
    # ...and the kinds it does serve are accepted.
    assert await ctx.emit_child(_discovered("https://example.invalid/a", kind="url"))


async def test_re_discovery_updates_the_kind_and_config(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 2 for the discovered shape: the partial unique index keys on
    `(parent, uri)`, so a second sweep that finds the same page with new selectors
    updates it rather than adding a duplicate."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "rediscover")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    first = await ctx.emit_child(_discovered("https://example.invalid/a", content_selector="main"))
    again = await ctx.emit_child(
        _discovered("https://example.invalid/a", content_selector="article")
    )

    assert first == again
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        count = (
            await conn.execute(
                text("SELECT count(*) FROM kb_documents WHERE parent_document_id = :p"),
                {"p": document_id},
            )
        ).scalar_one()
        row = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"), {"id": first}
            )
        ).first()
    assert count == 1
    assert row is not None
    assert row.source_config["content_selector"] == "article"


async def test_a_source_cannot_forge_the_content_pointer(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The platform's keys win a clash in `source_config`. A source that put its
    own `content_ref` in there would otherwise choose which bytes the later ingest
    reads — including another document's."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "noforge")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    child_id = await ctx.emit_child(
        SourceDocument(
            uri="s3://bucket/a.pdf",
            mime_type="application/pdf",
            content_ref="obj-real",
            source_config={"content_ref": "obj-someone-elses"},
        )
    )

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"), {"id": child_id}
            )
        ).first()
    assert row is not None
    assert row.source_config["content_ref"] == "obj-real"


async def test_a_discovered_child_lands_in_the_parents_workspace_only(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Acceptance 6, on `app_engine` where RLS is actually enforcing. The child's
    workspace comes from the context, never from the caller, so a source cannot
    plant a discovered row in someone else's KB — and the neighbouring workspace
    sees nothing."""
    workspace_id, kb_id, document_id = await _seed_kb(admin_engine, "discoveriso")
    neighbour_ws, _, _ = await _seed_kb(admin_engine, "discoverneighbour")
    ctx = _context(app_engine, workspace_id, kb_id, document_id)

    child_id = await ctx.emit_child(_discovered("https://example.invalid/a"))

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": neighbour_ws}
        )
        visible = (
            await conn.execute(
                text("SELECT count(*) FROM kb_documents WHERE id = :id"), {"id": child_id}
            )
        ).scalar_one()
    assert visible == 0
