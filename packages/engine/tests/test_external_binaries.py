"""`get_binary` for a ref whose bytes start outside Tamtree.

Signed by the platform or never read; fetched once and kept in the run's
scratch; never written anywhere a ref's own `storage_key` points."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from tamtree_engine import InMemoryObjectStore, WorkspaceObjectStore, external_binaries
from tamtree_engine.external_binaries import resolve_binary
from tamtree_engine.stores import run_scratch_key
from tamtree_plugin_sdk import (
    BinaryRef,
    NodeConfigurationError,
    S3Source,
    StepExecutionError,
    UrlSource,
    source_signature,
)

WS = "ws-1"
RUN = "run-1"
KEY = "test-binary-source-key"
URL = "https://renders.example/out.mp4?X-Amz-Signature=abc"


@pytest.fixture(autouse=True)
def _source_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_BINARY_SOURCE_KEY", KEY)
    monkeypatch.delenv("TAMTREE_EXTERNAL_BINARY_MAX_BYTES", raising=False)
    external_binaries.register_s3_source_reader(None)


def _ref(
    source: UrlSource | S3Source,
    *,
    signed: bool = True,
    ref_id: str = "b1",
    storage_key: str | None = None,
    workspace_id: str = WS,
) -> BinaryRef:
    sig = (
        source_signature(key=KEY.encode(), workspace_id=workspace_id, ref_id=ref_id, source=source)
        if signed
        else None
    )
    return BinaryRef(
        id=ref_id,
        file_name="out.mp4",
        mime_type="video/mp4",
        size_bytes=7,
        storage_key=storage_key or run_scratch_key(WS, "run-0", ref_id),
        source=source,
        source_sig=sig,
    )


class _Http:
    """A recording `MockTransport` client; `responses` are served in order."""

    def __init__(self, *responses: httpx.Response) -> None:
        self._responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self) -> httpx.AsyncClient:
        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self._responses.pop(0)

        return httpx.AsyncClient(transport=httpx.MockTransport(handle))


async def _no_credential(credential_id: str) -> dict[str, str]:
    raise AssertionError("no credential should be read")


def _store() -> WorkspaceObjectStore:
    return WorkspaceObjectStore(InMemoryObjectStore(), WS)


async def _resolve(
    ref: BinaryRef,
    store: WorkspaceObjectStore,
    http: _Http,
    credential: Any = _no_credential,
) -> bytes:
    return await resolve_binary(
        ref, workspace_id=WS, run_id=RUN, store=store, http=http, credential=credential
    )


async def test_a_signed_link_is_fetched_once_and_kept_in_this_runs_scratch() -> None:
    store = _store()
    http = _Http(httpx.Response(200, content=b"mp4data"))
    ref = _ref(UrlSource(kind="url", url=URL))

    assert await _resolve(ref, store, http) == b"mp4data"
    assert await _resolve(ref, store, http) == b"mp4data"

    assert [str(request.url) for request in http.requests] == [URL]
    assert await store.get_bytes(run_scratch_key(WS, RUN, "b1")) == b"mp4data"


async def test_a_forged_source_fails_on_the_signature_without_a_network_call() -> None:
    store = _store()
    http = _Http()
    for ref in (
        _ref(UrlSource(kind="url", url=URL), signed=False),
        _ref(UrlSource(kind="url", url=URL), workspace_id="ws-2"),
        _ref(UrlSource(kind="url", url=URL)).model_copy(
            update={"source": UrlSource(kind="url", url="https://evil.example/")}
        ),
    ):
        with pytest.raises(NodeConfigurationError, match="Tamtree did not make it"):
            await _resolve(ref, store, http)
    assert http.requests == []


async def test_without_a_source_key_nothing_external_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TAMTREE_BINARY_SOURCE_KEY")
    http = _Http()
    with pytest.raises(NodeConfigurationError, match="TAMTREE_BINARY_SOURCE_KEY"):
        await _resolve(_ref(UrlSource(kind="url", url=URL)), _store(), http)
    assert http.requests == []


async def test_bytes_go_to_this_runs_key_never_to_the_refs_storage_key() -> None:
    # A copied signed ref pointed at another object must not overwrite it.
    store = _store()
    victim = f"ws/{WS}/assets/a1/content"
    ref = _ref(UrlSource(kind="url", url=URL), storage_key=victim)
    await _resolve(ref, store, _Http(httpx.Response(200, content=b"fetched")))
    assert await store.get_bytes(victim) is None
    assert await store.get_bytes(run_scratch_key(WS, RUN, "b1")) == b"fetched"


async def test_bytes_already_stored_are_read_without_a_fetch() -> None:
    store = _store()
    ref = _ref(UrlSource(kind="url", url=URL), signed=False)
    await store.put_bytes(ref.storage_key, b"already")
    http = _Http()
    assert await _resolve(ref, store, http) == b"already"
    assert http.requests == []


async def test_an_expired_link_gives_the_documented_error_without_a_call() -> None:
    expired = datetime.now(UTC) - timedelta(minutes=1)
    http = _Http()
    ref = _ref(UrlSource(kind="url", url=URL, expires_at=expired))
    with pytest.raises(StepExecutionError) as caught:
        await _resolve(ref, _store(), http)
    message = str(caught.value)
    assert f"expired at {expired.isoformat()}" in message
    assert "`s3` location" in message and "Right away" in message
    assert http.requests == []


async def test_an_error_status_fails_and_stores_nothing() -> None:
    store = _store()
    soon = datetime.now(UTC) + timedelta(minutes=5)
    ref = _ref(UrlSource(kind="url", url=URL, expires_at=soon))
    with pytest.raises(StepExecutionError, match=r"answered 403\. The link may have expired"):
        await _resolve(ref, store, _Http(httpx.Response(403, text="<Error/>")))
    assert await store.get_bytes(run_scratch_key(WS, RUN, "b1")) is None


async def test_a_file_over_the_cap_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_EXTERNAL_BINARY_MAX_BYTES", "4")
    with pytest.raises(NodeConfigurationError, match="TAMTREE_EXTERNAL_BINARY_MAX_BYTES"):
        await _resolve(
            _ref(UrlSource(kind="url", url=URL)),
            _store(),
            _Http(httpx.Response(200, content=b"too large")),
        )


_S3 = S3Source(
    kind="s3",
    bucket="renders",
    key="jobs/1/out.mp4",
    region="ap-southeast-2",
    credential_id="cred-1",
    credential_type="aws_role",
)


async def test_an_s3_source_is_read_with_its_workspace_connection() -> None:
    read: list[tuple[S3Source, dict[str, str], int]] = []

    async def reader(
        source: S3Source, fields: dict[str, str], *, max_bytes: int, session_name: str
    ) -> bytes:
        read.append((source, fields, max_bytes))
        return b"s3bytes"

    loaded: list[str] = []

    async def credential(credential_id: str) -> dict[str, str]:
        loaded.append(credential_id)
        return {"role_arn": "arn:aws:iam::123456789012:role/tamtree-storage-x"}

    external_binaries.register_s3_source_reader(reader)
    store = _store()
    assert await _resolve(_ref(_S3), store, _Http(), credential) == b"s3bytes"
    assert loaded == ["cred-1"]
    assert read[0][0] == _S3 and read[0][2] == 512 * 1024 * 1024
    assert await store.get_bytes(run_scratch_key(WS, RUN, "b1")) == b"s3bytes"


async def test_an_s3_source_naming_a_connection_this_workspace_lacks_is_refused() -> None:
    async def reader(*args: Any, **kwargs: Any) -> bytes:
        raise AssertionError("must not read")

    async def credential(credential_id: str) -> dict[str, str]:
        raise KeyError(credential_id)

    external_binaries.register_s3_source_reader(reader)
    with pytest.raises(NodeConfigurationError, match="no longer exists in this workspace"):
        await _resolve(_ref(_S3), _store(), _Http(), credential)


async def test_without_a_registered_reader_an_s3_source_is_refused() -> None:
    with pytest.raises(NodeConfigurationError, match="cannot read S3 sources"):
        await _resolve(_ref(_S3), _store(), _Http())


async def test_saving_an_external_ref_as_an_asset_reads_it_first() -> None:
    from tamtree_engine.activities.pipeline.node_context import _ResolvingAssetStore

    saved: list[object] = []

    class _Assets:
        async def save(self, *, data: object, **kwargs: object) -> str:
            saved.append(data)
            return "asset-1"

        def list_assets(self) -> str:
            return "passed through"

    read: list[BinaryRef] = []

    async def get_binary(ref: BinaryRef) -> bytes:
        read.append(ref)
        return b"fetched"

    assets: Any = _ResolvingAssetStore(_Assets(), get_binary)  # type: ignore[arg-type]
    external = _ref(UrlSource(kind="url", url=URL))
    plain = external.model_copy(update={"source": None, "source_sig": None})

    assert await assets.save(data=external, name="clip", mime_type="video/mp4") == "asset-1"
    await assets.save(data=plain, name="clip", mime_type="video/mp4")
    assert saved == [b"fetched", plain]
    assert read == [external]
    assert assets.list_assets() == "passed through"


# -- A link a function can download ---------------------------------------


async def _link(ref: BinaryRef, store: Any, credential: Any = _no_credential) -> Any:
    from tamtree_engine.external_binaries import binary_link

    return await binary_link(
        ref, workspace_id=WS, run_id=RUN, store=store, credential=credential, expires_s=900
    )


async def test_a_forged_source_is_never_signed_or_passed_on() -> None:
    with pytest.raises(NodeConfigurationError, match="will not be sent on"):
        await _link(_ref(UrlSource(kind="url", url=URL), signed=False), _store())


async def test_a_valid_link_source_is_passed_on_and_an_expired_one_is_refused() -> None:
    soon = datetime.now(UTC) + timedelta(minutes=5)
    sent = await _link(_ref(UrlSource(kind="url", url=URL, expires_at=soon)), _store())
    assert sent.url == URL and sent.expires_at == soon and sent.s3 is None
    gone = datetime.now(UTC) - timedelta(minutes=1)
    with pytest.raises(StepExecutionError, match="expired"):
        await _link(_ref(UrlSource(kind="url", url=URL, expires_at=gone)), _store())


async def test_an_s3_source_is_signed_from_its_connection_with_its_location() -> None:
    signed: list[int] = []

    async def signer(
        source: S3Source, fields: dict[str, str], *, expires_s: int, session_name: str
    ) -> str:
        signed.append(expires_s)
        return "https://renders.s3.amazonaws.com/jobs/1/out.mp4?X-Amz-Signature=new"

    async def credential(credential_id: str) -> dict[str, str]:
        return {"role_arn": "arn:aws:iam::123456789012:role/tamtree-storage-x"}

    external_binaries.register_s3_source_signer(signer)
    try:
        sent = await _link(_ref(_S3), _store(), credential)
    finally:
        external_binaries.register_s3_source_signer(None)
    assert signed == [900]
    assert sent.url.endswith("X-Amz-Signature=new")
    assert sent.s3 is not None and (sent.s3.bucket, sent.s3.key) == ("renders", "jobs/1/out.mp4")


async def test_bytes_on_a_store_that_cannot_presign_are_refused() -> None:
    # An in-memory or file:// store has no link to give.
    plain = BinaryRef(
        id="b9", mime_type="video/mp4", size_bytes=3, storage_key=f"ws/{WS}/binary/b9"
    )
    store = _store()
    await store.put_bytes(plain.storage_key, b"abc")
    with pytest.raises(NodeConfigurationError, match="on its own disk"):
        await _link(plain, store)


async def test_bytes_on_an_s3_store_get_a_presigned_link() -> None:
    plain = BinaryRef(
        id="b9", file_name="a.mp4", mime_type="video/mp4", size_bytes=3, storage_key="k"
    )

    class _Presigning:
        async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str:
            return f"https://assets.example/{key}?e={expires_s}&n={download_name}"

    sent = await _link(plain, _Presigning())
    assert sent.url == "https://assets.example/k?e=900&n=a.mp4"
    assert sent.file_name == "a.mp4" and sent.expires_at is not None


# -- A copy made on read is the run's scratch, swept and erased with it ----


async def test_a_copy_made_on_read_is_reclaimed_with_the_run_and_the_source_is_untouched() -> None:
    from tamtree_engine.stores import gc_orphan_objects

    inner = InMemoryObjectStore()
    store = WorkspaceObjectStore(inner, WS)
    http = _Http(httpx.Response(200, content=b"mp4data"))
    await _resolve(_ref(UrlSource(kind="url", url=URL)), store, http)

    copy = run_scratch_key(WS, RUN, "b1")
    # Under the run's folder: the prefix privacy erase deletes for the run.
    assert copy.startswith(f"ws/{WS}/runs/{RUN}/")
    now = datetime.now(UTC)
    inner.set_mtime(copy, now - timedelta(days=90))

    async def finished(workspace_id: str, run_ids: Any, before: Any) -> set[str]:
        return set(run_ids) & {RUN}

    counts = await gc_orphan_objects(
        inner, now=now, ttl=timedelta(days=30), finished_run_ids=finished
    )
    assert counts.run_binaries == 1
    assert await inner.get_bytes(copy) is None
    # Tamtree only ever GETs the source; it never writes or deletes it.
    assert [request.method for request in http.requests] == ["GET"]
