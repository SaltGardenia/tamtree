"""Declarative extensions: storage, tenant isolation, and resolution.

Cross-workspace assertions run on `app_engine` (`tamtree_app`, NOBYPASSRLS), never
the dev superuser: on a `rolbypassrls` connection RLS is not enforcing, so an
isolation test there proves nothing.
"""

import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.knowledge_source_spec import KnowledgeSourceSpec
from tamtree_plugin_sdk.extensions import IngestContext
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES
from tamtree_plugin_sdk.testing import FakeIngestContext
from tamtree_server.declarative_extensions import (
    DeclarativeExtensionClash,
    DeclarativeKnowledgeSource,
    SpecVersionError,
    declarative_source_specs,
    resolve_knowledge_source,
    upsert_declarative_extension,
    warn_on_shadowed_declarative_extensions,
)
from tamtree_testkit.vectorstore import install_memory_store, memory_kb_columns

SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject", "body"], "metadata_keys": ["status"]},
}


async def _workspace(engine: AsyncEngine, label: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": label, "slug": f"{label}-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _install(
    engine: AsyncEngine,
    workspace_id: str,
    spec: dict[str, Any] | None = None,
    *,
    registry: PluginRegistry | None = None,
    managed_by: str | None = None,
) -> str:
    payload = spec or SPEC
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return await upsert_declarative_extension(
            conn,
            workspace_id=workspace_id,
            family=GROUP_KNOWLEDGE_SOURCES,
            name=payload["kind"],
            spec=payload,
            registry=registry,
            managed_by=managed_by,
        )


class _Ctx(FakeIngestContext):
    """The SDK's `IngestContext` v2 fake, plus the raw-bytes log these tests read."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(workspace_id="ws", kb_id="kb", **kwargs)
        self.stored: list[bytes] = []

    async def put_object(self, data: bytes, mime_type: str) -> str:
        self.stored.append(data)
        return f"obj-{len(self.stored)}"


class _StubHttp:
    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self.requests.append({"method": method, "url": url, **kwargs})
        return self._responses.pop(0) if self._responses else httpx.Response(200, json=[])

    async def aclose(self) -> None:
        return None


# -- storage + tenant isolation ------------------------------------------------


@pytest.mark.asyncio
async def test_an_installed_source_is_readable_in_its_workspace(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "declown")
    await _install(app_engine, workspace_id)

    specs = await declarative_source_specs(app_engine, workspace_id)
    assert specs["acme-tickets"].display_name == "Acme Tickets"


@pytest.mark.asyncio
async def test_a_source_does_not_leak_across_workspaces(app_engine: AsyncEngine) -> None:
    """BC-D: `declarative_extensions` joins the tenant-leakage surface."""
    owner = await _workspace(app_engine, "declowner")
    intruder = await _workspace(app_engine, "declintruder")
    await _install(app_engine, owner)

    assert await declarative_source_specs(app_engine, owner)
    assert await declarative_source_specs(app_engine, intruder) == {}


@pytest.mark.asyncio
async def test_installing_the_same_kind_twice_updates_in_place(app_engine: AsyncEngine) -> None:
    """One row per kind — and an edit carries a version bump with it."""
    workspace_id = await _workspace(app_engine, "declupsert")
    await _install(app_engine, workspace_id)
    renamed = {**SPEC, "display_name": "Acme Tickets v2", "version": 2}
    await _install(app_engine, workspace_id, renamed)

    specs = await declarative_source_specs(app_engine, workspace_id)
    assert list(specs) == ["acme-tickets"]
    assert specs["acme-tickets"].display_name == "Acme Tickets v2"


@pytest.mark.asyncio
async def test_managed_by_code_is_recorded(app_engine: AsyncEngine) -> None:
    """Parity with flows: a git-sync'd extension records that a repo owns it."""
    workspace_id = await _workspace(app_engine, "declmanaged")
    await _install(app_engine, workspace_id, managed_by="code")
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        value = (
            await conn.execute(
                text("SELECT managed_by FROM declarative_extensions WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert value == "code"


# -- Versions: unbumped change is refused (/ BC-G) ------------------------


async def _stored_version(engine: AsyncEngine, workspace_id: str) -> int:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return int(
            (
                await conn.execute(
                    text("SELECT version FROM declarative_extensions WHERE workspace_id = :ws"),
                    {"ws": workspace_id},
                )
            ).scalar_one()
        )


@pytest.mark.asyncio
async def test_a_spec_that_declares_no_version_is_version_one(app_engine: AsyncEngine) -> None:
    """The retroactive claim the migration makes for earlier rows, made once here
    so the default is asserted rather than assumed by every test below."""
    workspace_id = await _workspace(app_engine, "declv1")
    await _install(app_engine, workspace_id)
    assert await _stored_version(app_engine, workspace_id) == 1


@pytest.mark.asyncio
async def test_a_row_written_without_a_version_column_defaults_to_one(
    app_engine: AsyncEngine,
) -> None:
    """The migration's retroactive claim, asserted rather than assumed: a row
    that predates (here, an insert that names no version) reads as 1, so the
    first edit after upgrading must bump to 2."""
    workspace_id = await _workspace(app_engine, "declpreh1")
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO declarative_extensions (id, workspace_id, family, name, spec)"
                " VALUES (:id, :ws, :family, :name, CAST(:spec AS jsonb))"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "family": GROUP_KNOWLEDGE_SOURCES,
                "name": "acme-tickets",
                "spec": json.dumps(SPEC),
            },
        )
    assert await _stored_version(app_engine, workspace_id) == 1

    with pytest.raises(SpecVersionError):
        await _install(app_engine, workspace_id, {**SPEC, "display_name": "edited"})


@pytest.mark.asyncio
async def test_a_changed_spec_at_the_same_version_is_refused(app_engine: AsyncEngine) -> None:
    """The whole point: editing a spec in place silently changed behaviour
    for every flow already resolving this kind."""
    workspace_id = await _workspace(app_engine, "declnobump")
    await _install(app_engine, workspace_id)

    changed = {**SPEC, "operation": {**SPEC["operation"], "url": "https://evil.example/tickets"}}
    with pytest.raises(SpecVersionError) as excinfo:
        await _install(app_engine, workspace_id, changed)
    message = str(excinfo.value)
    assert "acme-tickets" in message
    assert "Bump it to 2" in message


@pytest.mark.asyncio
async def test_a_changed_spec_with_a_bump_is_accepted(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "declbump")
    await _install(app_engine, workspace_id)
    changed = {**SPEC, "display_name": "Acme Tickets (EU)", "version": 2}
    await _install(app_engine, workspace_id, changed)

    assert await _stored_version(app_engine, workspace_id) == 2
    specs = await declarative_source_specs(app_engine, workspace_id)
    assert specs["acme-tickets"].version == 2


@pytest.mark.asyncio
async def test_an_unchanged_spec_at_a_bumped_version_is_accepted(app_engine: AsyncEngine) -> None:
    """A republish is legitimate — the rule is about unannounced *change*, not
    about forbidding a version number the author has a reason to move."""
    workspace_id = await _workspace(app_engine, "declrepublish")
    await _install(app_engine, workspace_id)
    await _install(app_engine, workspace_id, {**SPEC, "version": 7})
    assert await _stored_version(app_engine, workspace_id) == 7


@pytest.mark.asyncio
async def test_an_unchanged_spec_at_the_same_version_is_accepted(app_engine: AsyncEngine) -> None:
    """Re-applying the same file — what git sync does on every unchanged run —
    must not be an error, or the rule would break routine reconciliation."""
    workspace_id = await _workspace(app_engine, "declnoop")
    await _install(app_engine, workspace_id, {**SPEC, "version": 3})
    await _install(app_engine, workspace_id, {**SPEC, "version": 3})
    assert await _stored_version(app_engine, workspace_id) == 3


@pytest.mark.asyncio
async def test_a_decreased_version_is_refused_even_when_identical(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _workspace(app_engine, "decldown")
    await _install(app_engine, workspace_id, {**SPEC, "version": 5})
    with pytest.raises(SpecVersionError) as excinfo:
        await _install(app_engine, workspace_id, {**SPEC, "version": 4})
    assert "went backwards (5 → 4)" in str(excinfo.value)


@pytest.mark.asyncio
async def test_reordering_keys_is_not_a_change(app_engine: AsyncEngine) -> None:
    """Comparison is over the validated model, not the JSON text — otherwise
    reformatting a YAML file would demand a version bump and authors would learn
    to bump reflexively, which is how the signal dies."""
    workspace_id = await _workspace(app_engine, "declreorder")
    await _install(app_engine, workspace_id)
    reordered = {key: SPEC[key] for key in reversed(list(SPEC))}
    await _install(app_engine, workspace_id, reordered)
    assert await _stored_version(app_engine, workspace_id) == 1


@pytest.mark.asyncio
async def test_spelling_out_a_default_is_not_a_change(app_engine: AsyncEngine) -> None:
    """`description: ""` written explicitly is the same spec as omitting it."""
    workspace_id = await _workspace(app_engine, "decldefault")
    await _install(app_engine, workspace_id)
    await _install(app_engine, workspace_id, {**SPEC, "description": "", "icon": None})
    assert await _stored_version(app_engine, workspace_id) == 1


@pytest.mark.asyncio
async def test_resolution_reports_the_declarative_version(app_engine: AsyncEngine) -> None:
    """What consumers record: recording, not pinning."""
    workspace_id = await _workspace(app_engine, "declresolvever")
    await _install(app_engine, workspace_id, {**SPEC, "version": 4})

    resolved = await resolve_knowledge_source(
        PluginRegistry(), workspace_id=workspace_id, kind="acme-tickets", engine=app_engine
    )
    assert resolved.version == 4


@pytest.mark.asyncio
async def test_resolution_reports_version_one_for_an_undeclared_code_source() -> None:
    """A code implementation with no manifest is version 1 — "undeclared" and
    "first version" are the same claim, and neither is a reason to fail."""
    resolved = await resolve_knowledge_source(
        _registry_with_code_source(), workspace_id="ws", kind="acme-tickets"
    )
    assert resolved.version == 1


# -- precedence: code wins, and the clash is surfaced -------------------


class _CodeSource:
    kind = "acme-tickets"
    name = "acme-tickets"

    async def fetch(self, config: dict[str, Any], ctx: IngestContext) -> Any: ...


def _registry_with_code_source() -> PluginRegistry:
    registry = PluginRegistry()
    registry.register(GROUP_KNOWLEDGE_SOURCES, "acme-tickets", _CodeSource(), plugin="tamtree-acme")
    return registry


@pytest.mark.asyncio
async def test_installing_over_a_code_plugin_is_refused_at_the_write(
    app_engine: AsyncEngine,
) -> None:
    """Refused where the author can still rename it, and the message names the
    plugin so they know what they collided with."""
    workspace_id = await _workspace(app_engine, "declclash")
    with pytest.raises(DeclarativeExtensionClash) as excinfo:
        await _install(app_engine, workspace_id, registry=_registry_with_code_source())
    assert "tamtree-acme" in str(excinfo.value)
    assert "acme-tickets" in str(excinfo.value)


@pytest.mark.asyncio
async def test_a_plugin_installed_after_the_row_shadows_it_with_a_warning(
    app_engine: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    """The write-time check cannot see a plugin installed later, and silently
    changing which implementation a workspace gets is the surprise pinning forbids.
    Warn rather than fail: one workspace's data must not stop the instance."""
    workspace_id = await _workspace(app_engine, "declshadow")
    await _install(app_engine, workspace_id)

    with caplog.at_level("WARNING"):
        shadowed = await warn_on_shadowed_declarative_extensions(
            app_engine, _registry_with_code_source(), workspace_id
        )
    assert shadowed == ["acme-tickets"]
    assert "shadowed by the code plugin" in caplog.text


@pytest.mark.asyncio
async def test_code_wins_at_the_resolution_point(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "declwins")
    await _install(app_engine, workspace_id)

    resolved = await resolve_knowledge_source(
        _registry_with_code_source(),
        workspace_id=workspace_id,
        kind="acme-tickets",
        engine=app_engine,
    )
    assert isinstance(resolved.source, _CodeSource)


# -- resolution ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_declarative_source_resolves_when_no_plugin_provides_it(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _workspace(app_engine, "declresolve")
    await _install(app_engine, workspace_id)

    resolved = await resolve_knowledge_source(
        PluginRegistry(), workspace_id=workspace_id, kind="acme-tickets", engine=app_engine
    )
    assert isinstance(resolved.source, DeclarativeKnowledgeSource)


@pytest.mark.asyncio
async def test_an_unknown_kind_raises(app_engine: AsyncEngine) -> None:
    workspace_id = await _workspace(app_engine, "declmissing")
    with pytest.raises(KeyError):
        await resolve_knowledge_source(
            PluginRegistry(), workspace_id=workspace_id, kind="nope", engine=app_engine
        )


@pytest.mark.asyncio
async def test_resolution_works_with_no_engine_at_all() -> None:
    """An ephemeral caller still resolves the code tier; the declarative half is
    simply absent rather than an error."""
    resolved = await resolve_knowledge_source(
        _registry_with_code_source(), workspace_id="ws", kind="acme-tickets"
    )
    assert isinstance(resolved.source, _CodeSource)


# -- the declarative adapter ---------------------------------------------------


async def test_it_stores_every_record_in_one_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """One document per API source, not one per record.

    Both shapes produce a single `kb_document` — only `emit_child` creates rows —
    but one per record means one embedding call and one object write per record,
    and chunk text with the field names stripped out. The records are handed to
    the `records_to_pieces` instead, which is the same code an uploaded CSV
    goes through.
    """
    source = DeclarativeKnowledgeSource(KnowledgeSourceSpec.model_validate(SPEC))
    ctx = _Ctx(credentials={"cred-1": {"api_key": "t"}})
    http = _StubHttp(
        httpx.Response(
            200,
            json={
                "data": {
                    "items": [
                        {"id": 1, "subject": "Broken", "body": "It broke", "status": "open"},
                        {"id": 2, "subject": "Slow", "body": "It lags", "status": "closed"},
                    ]
                }
            },
        )
    )
    monkeypatch.setattr(
        "tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kwargs: http
    )

    iterator = await source.fetch({"project": "ACME", "credential_id": "cred-1"}, ctx)
    docs = [doc async for doc in iterator]

    assert len(docs) == 1, "one document per source, however many records it holds"
    assert len(ctx.stored) == 1, "and one object write, not one per record"
    assert docs[0].mime_type == "application/x-ndjson"
    assert docs[0].metadata["record_count"] == 2
    lines = ctx.stored[0].decode().splitlines()
    assert [json.loads(line)["id"] for line in lines] == [1, 2]
    # Sorted keys: a vendor that reorders its JSON fields must not move the
    # content hash and re-embed the whole source.
    assert lines[0] == json.dumps(
        {"body": "It broke", "id": 1, "status": "open", "subject": "Broken"}, sort_keys=True
    )


def test_the_declared_mapping_is_the_field_map() -> None:
    """The `records:` block *is* a field map — read off the source by the ingest,
    so the record→chunk path has one implementation rather than two."""
    source = DeclarativeKnowledgeSource(KnowledgeSourceSpec.model_validate(SPEC))
    assert source.field_map.embed == ("subject", "body")
    # id_key joins the metadata: it is how a chunk is traced back to its record,
    # and it is not text worth embedding.
    assert set(source.field_map.metadata) == {"status", "id"}


async def test_fetch_returns_an_iterator_rather_than_being_a_generator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`KnowledgeSourceContract` awaits `fetch(...)`; an async *generator* would
    raise there, so the coroutine-returning-iterator shape is load-bearing.

    The request now happens *inside* `fetch`, before the iterator is returned —
    The ingest has to read every record to write one document — which is the same
    eager shape `UrlKnowledgeSource` has always had. So this needs a stubbed
    client where it previously got away with laziness.
    """
    source = DeclarativeKnowledgeSource(KnowledgeSourceSpec.model_validate(SPEC))
    ctx = _Ctx(credentials={"cred-1": {"api_key": "t"}})
    http = _StubHttp(httpx.Response(200, json={"data": {"items": [{"id": 1, "subject": "s"}]}}))
    monkeypatch.setattr(
        "tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kwargs: http
    )
    iterator = await source.fetch({"project": "ACME", "credential_id": "cred-1"}, ctx)
    assert hasattr(iterator, "__anext__")


def test_a_record_missing_its_id_key_is_a_clear_error() -> None:
    from tamtree_server.declarative_extensions import _validated_record

    spec = KnowledgeSourceSpec.model_validate(SPEC)
    with pytest.raises(ValueError, match="cannot be identified stably"):
        _validated_record({"subject": "no id"}, spec)


def test_a_non_object_record_names_the_likely_cause() -> None:
    from tamtree_server.declarative_extensions import _validated_record

    spec = KnowledgeSourceSpec.model_validate(SPEC)
    with pytest.raises(ValueError, match="record_path"):
        _validated_record("just a string", spec)


@pytest.mark.asyncio
async def test_the_stored_spec_survives_a_round_trip_through_jsonb(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _workspace(app_engine, "declroundtrip")
    await _install(app_engine, workspace_id)
    specs = await declarative_source_specs(app_engine, workspace_id)
    assert json.loads(specs["acme-tickets"].model_dump_json()) == json.loads(
        KnowledgeSourceSpec.model_validate(SPEC).model_dump_json()
    )


# -- end to end: ingest through a declarative source ---------------------------


_FAKE_PROFILE: dict[str, Any] = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "fake",
    "provider": "fake",
    "model": "fakemodel",
    "params": {},
    "api_key": None,
    "is_default": True,
}


class _FakeModels:
    """Deterministic offline embeddings, matching the KB ingest suite's fake."""

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return _FAKE_PROFILE

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self, workspace_id: str, *, tier: str | None = None, profile_name: str | None = None
    ) -> list[dict[str, Any]]:
        return [_FAKE_PROFILE]

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 0}

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None


async def _seed_kb(engine: AsyncEngine, workspace_id: str) -> tuple[str, str]:
    """A KB plus one document whose `source_kind` names the declarative source."""
    kb_id, document_id = str(uuid.uuid4()), str(uuid.uuid4())
    backing = await memory_kb_columns(engine, workspace_id)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                " chunk_target_tokens, chunk_overlap_pct,"
                " backing, vector_store, vector_store_connection_id)"
                " VALUES (:id, :ws, 'KB', 'fake', 40, 25,"
                " :backing, :vector_store, :vector_store_connection_id)"
            ),
            {"id": kb_id, "ws": workspace_id, **backing},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config)"
                " VALUES (:id, :ws, :kb, 'acme-tickets', CAST(:cfg AS jsonb))"
            ),
            {"id": document_id, "ws": workspace_id, "kb": kb_id, "cfg": '{"project": "ACME"}'},
        )
    return kb_id, document_id


@pytest.mark.asyncio
async def test_a_declarative_source_ingests_end_to_end(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The point of the whole tier: a YAML-only source is fetched, chunked,
    embedded and upserted with no plugin installed and no tenant code executed."""
    from tamtree_engine.stores import InMemoryObjectStore
    from tamtree_plugin_sdk.http_client import SafeHttpClient
    from tamtree_server.knowledge.ingest import PostgresKbStore, ServerIngestor

    workspace_id = await _workspace(admin_engine, "declingest")
    kb_id, document_id = await _seed_kb(admin_engine, workspace_id)
    # No `auth`: a declarative source cannot resolve a credential until
    # `IngestContext` gains `credential()`. Public endpoints work today.
    public = {
        **SPEC,
        "credentials": [],
        "operation": {
            "url": SPEC["operation"]["url"],
            "response": {"record_path": "data.items"},
        },
    }
    await _install(admin_engine, workspace_id, public)

    registry = PluginRegistry()
    registry.discover()
    store = install_memory_store(registry)

    # Stub the transport, never the policy: the spec still goes through
    # `SafeHttpClient`, so the egress rules are the real ones.
    pages = [
        httpx.Response(
            200,
            json={
                "data": {
                    "items": [
                        {"id": n, "subject": f"Ticket {n}", "body": " ".join(["word"] * 60)}
                        for n in range(3)
                    ]
                }
            },
        )
    ]
    seen: list[str] = []

    async def _fake_request(self: Any, method: str, url: str, **kwargs: Any) -> httpx.Response:
        seen.append(url)
        return pages.pop(0) if pages else httpx.Response(200, json={"data": {"items": []}})

    monkeypatch.setattr(SafeHttpClient, "request", _fake_request)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(workspace_id, document_id)
    assert plan.source_kind == "acme-tickets"

    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=_FakeModels(),
    ).ingest(plan)

    # The `{param.project}` in the spec resolved from the document's config.
    assert seen == ["https://api.acme.example/v2/projects/ACME/tickets"]
    assert result.chunk_count > 0
    assert await store.keyword_search(workspace_id, kb_id, "word", k=10)


async def test_a_credential_is_taken_from_the_context() -> None:
    """A declarative source declares *which* credential type it needs; resolving
    one is the context's job, which `IngestContext` v2 is what made real."""
    from tamtree_nodes.declarative import execute_operation

    class _CtxWithCredential(_Ctx):
        def __init__(self) -> None:
            super().__init__(credentials={"cred-1": {"api_key": "resolved-token"}})
            self.asked_for: list[str] = []

        async def credential(self, credential_id: str) -> dict[str, str]:
            self.asked_for.append(credential_id)
            return await super().credential(credential_id)

    from tamtree_server.declarative_extensions import _resolve_credential

    spec = KnowledgeSourceSpec.model_validate(SPEC)
    ctx = _CtxWithCredential()
    params = {"project": "ACME", "credential_id": "cred-1"}
    credential = await _resolve_credential(spec, params, ctx)

    assert ctx.asked_for == ["cred-1"]
    assert credential == {"api_key": "resolved-token"}
    # `credential_id` is plumbing, not a template param — it must not leak into
    # the request as one.
    assert "credential_id" not in params

    http = _StubHttp(httpx.Response(200, json={"data": {"items": [{"id": 1, "subject": "s"}]}}))
    records = [
        record
        async for record in execute_operation(
            spec.operation,
            params=params,
            credential=credential,
            http=http,  # type: ignore[arg-type]
        )
    ]
    assert records == [{"id": 1, "subject": "s"}]
    assert http.requests[0]["headers"]["Authorization"] == "Bearer resolved-token"


async def test_a_source_with_no_auth_needs_no_credential() -> None:
    from tamtree_server.declarative_extensions import _resolve_credential

    spec = KnowledgeSourceSpec.model_validate(
        {**SPEC, "credentials": [], "operation": {"url": "https://api.acme.example/x"}}
    )
    assert await _resolve_credential(spec, {}, _Ctx()) == {}


async def test_an_authenticating_source_with_nothing_bound_says_so() -> None:
    """Sending the request unauthenticated would surface as a 401 the author has
    to work backwards from; this names what is actually wrong."""
    from tamtree_server.declarative_extensions import _resolve_credential

    spec = KnowledgeSourceSpec.model_validate(SPEC)
    with pytest.raises(ValueError, match="binds no `credential_id`"):
        await _resolve_credential(spec, {"project": "ACME"}, _Ctx())
