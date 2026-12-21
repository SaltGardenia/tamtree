"""Object-store composition + the S3 backend.

`build_object_store` dispatch (incl. the multi-node `file://` refusal) and
`S3ObjectStore` glue against an in-memory fake modelling the S3 API surface we
use (put/get/list-paginate/delete) — deterministic, no Docker, no network.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from tamtree_engine import FileObjectStore, gc_orphan_binaries
from tamtree_server.platform.objectstore import build_object_store
from tamtree_server.platform.s3store import S3ObjectStore


@pytest.fixture(autouse=True)
def _isolated_aws_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    """boto3 resolves credentials eagerly when the client is built, so without
    this the developer's own `~/.aws` config decides whether the test passes.
    Pin dummy env credentials (first in the provider chain) and point the shared
    config/credentials files at empty paths: no ambient AWS state, no network.
    """
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret-key")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "aws-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "aws-credentials"))


# ---- build_object_store dispatch -------------------------------------------


def test_file_url_builds_file_store(tmp_path: Any) -> None:
    store = build_object_store(f"file://{tmp_path}")
    assert isinstance(store, FileObjectStore)


def test_file_url_refused_in_multi_node() -> None:
    # A shared local volume can't back pods on different nodes.
    with pytest.raises(ValueError, match="multi-node"):
        build_object_store("file:///data/objects", multi_node=True)


def test_s3_url_builds_s3_store() -> None:
    store = build_object_store(
        "s3://tamtree-objects/tenant-a",
        multi_node=True,
        s3_endpoint_url="http://minio:9000",
        s3_region="us-east-1",
    )
    assert isinstance(store, S3ObjectStore)
    assert store._bucket == "tamtree-objects"
    assert store._prefix == "tenant-a"


def test_unknown_scheme_rejected() -> None:
    with pytest.raises(ValueError, match="unsupported object store URL"):
        build_object_store("gs://bucket/prefix")


def test_from_url_rejects_malformed() -> None:
    with pytest.raises(ValueError, match="invalid s3 object store URL"):
        S3ObjectStore.from_url("s3://")


# ---- S3ObjectStore glue against a fake client ------------------------------


class _NoSuchKey(Exception):
    pass


class _FakeExceptions:
    NoSuchKey = _NoSuchKey


class _FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:
        # Whole-object read (get_bytes) when size<0; a bounded chunk (stream).
        if size is None or size < 0:
            chunk, self._pos = self._data[self._pos :], len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk

    def close(self) -> None:
        pass


class _FakePaginator:
    def __init__(self, store: dict[str, bytes], times: dict[str, datetime]) -> None:
        self._store = store
        self._times = times

    def paginate(self, *, Bucket: str, Prefix: str) -> Any:
        keys = sorted(k for k in self._store if k.startswith(Prefix))
        # Yield in pages of 2 so pagination + batching are actually exercised.
        for i in range(0, len(keys), 2):
            yield {
                "Contents": [{"Key": k, "LastModified": self._times[k]} for k in keys[i : i + 2]]
            }


class FakeS3Client:
    """In-memory S3 modelling only the calls S3ObjectStore makes."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        # Per-key last-modified, mirroring S3's tz-aware UTC LastModified; a test
        # can back-date an entry to exercise the GC cutoff.
        self.times: dict[str, datetime] = {}
        self.exceptions = _FakeExceptions()

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.store[Key] = Body
        self.times[Key] = datetime.now(UTC)

    def get_object(self, *, Bucket: str, Key: str) -> Any:
        if Key not in self.store:
            raise self.exceptions.NoSuchKey()
        return {"Body": _FakeBody(self.store[Key])}

    def get_paginator(self, name: str) -> _FakePaginator:
        assert name == "list_objects_v2"
        return _FakePaginator(self.store, self.times)

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> None:
        for obj in Delete["Objects"]:
            self.store.pop(obj["Key"], None)
            self.times.pop(obj["Key"], None)

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        self.store.pop(Key, None)
        self.times.pop(Key, None)

    def generate_presigned_url(self, op: str, *, Params: dict[str, Any], ExpiresIn: int) -> str:
        # boto3 signs locally (no network); model that by echoing the inputs into
        # a URL the test can inspect.
        from urllib.parse import quote, urlencode

        assert op == "get_object"
        query = urlencode(
            {
                "key": Params["Key"],
                "rcd": Params["ResponseContentDisposition"],
                "exp": ExpiresIn,
            },
            quote_via=quote,
        )
        return f"https://s3.example/{Params['Bucket']}?{query}"


def _store(prefix: str = "") -> tuple[S3ObjectStore, FakeS3Client]:
    client = FakeS3Client()
    return S3ObjectStore(client, bucket="b", prefix=prefix), client


async def test_json_roundtrip_and_missing() -> None:
    store, client = _store()
    assert await store.get_json("ws/w1/runs/r1/input") is None
    await store.put_json("ws/w1/runs/r1/input", {"main": [1, 2]})
    assert await store.get_json("ws/w1/runs/r1/input") == {"main": [1, 2]}
    # The .json suffix channel keeps JSON and bytes from colliding on one key.
    assert "ws/w1/runs/r1/input.json" in client.store


async def test_bytes_roundtrip_and_missing() -> None:
    store, client = _store()
    assert await store.get_bytes("ws/w1/binary/b1") is None
    await store.put_bytes("ws/w1/binary/b1", b"\x00\x01\x02")
    assert await store.get_bytes("ws/w1/binary/b1") == b"\x00\x01\x02"
    assert "ws/w1/binary/b1.bin" in client.store


async def test_stream_bytes_reassembles_and_missing() -> None:
    # The streaming download path returns the bytes and yields nothing for
    # a missing object (mirrors get_bytes → None).
    store, _ = _store()
    payload = b"stream-me" * 500
    await store.put_bytes("ws/w1/binary/big", payload)
    chunks = [chunk async for chunk in store.stream_bytes("ws/w1/binary/big")]
    assert b"".join(chunks) == payload
    assert [chunk async for chunk in store.stream_bytes("ws/w1/binary/none")] == []


async def test_url_prefix_namespaces_keys() -> None:
    store, client = _store(prefix="tenant-a")
    await store.put_json("ws/w1/runs/r1/out", {"ok": True})
    assert "tenant-a/ws/w1/runs/r1/out.json" in client.store
    assert await store.get_json("ws/w1/runs/r1/out") == {"ok": True}


async def test_delete_prefix_removes_both_channels() -> None:
    store, _ = _store()
    await store.put_json("ws/w1/runs/r1/input", {"a": 1})
    await store.put_bytes("ws/w1/runs/r1/blob", b"x")
    await store.put_json("ws/w1/runs/r2/input", {"b": 2})  # sibling run, untouched
    await store.delete_prefix("ws/w1/runs/r1")
    assert await store.get_json("ws/w1/runs/r1/input") is None
    assert await store.get_bytes("ws/w1/runs/r1/blob") is None
    assert await store.get_json("ws/w1/runs/r2/input") == {"b": 2}


async def test_delete_prefix_paginates_and_batches() -> None:
    store, client = _store()
    for i in range(5):
        await store.put_json(f"ws/w1/runs/r1/step-{i}", {"i": i})
    assert len(client.store) == 5
    await store.delete_prefix("ws/w1/runs/r1")
    assert client.store == {}


async def test_invalid_key_rejected() -> None:
    store, _ = _store()
    with pytest.raises(ValueError, match="invalid object key"):
        await store.put_json("ws/../secret", {})


async def test_colon_namespaced_step_ids_accepted() -> None:
    """Mirrors the engine store's charset: a step id namespaced with `:` — a
    loop pass (`{node}:{k}`) or a crew hand-off (`delegate:{turn}:{member}`) —
    is a legal S3 key segment, so the same run maps identically on `file://`
    and `s3://`."""
    store, client = _store()
    key = "ws/w1/runs/r1/steps/loop_1:0.agent_1/output.json"
    await store.put_json(key, {"main": []})
    assert await store.get_json(key) == {"main": []}
    assert f"{key}.json" in client.store


async def test_delete_prefix_rejects_empty() -> None:
    store, _ = _store()
    with pytest.raises(ValueError, match="invalid object key prefix"):
        await store.delete_prefix("")


# ---- Iter_keys / delete (GC seam) -------------------------------------


async def test_iter_keys_strips_channel_and_url_prefix() -> None:
    # iter_keys returns logical keys (no .json/.bin channel, no URL prefix), so
    # the GC works in the same key space as get_bytes/delete.
    store, _ = _store(prefix="tenant-a")
    await store.put_bytes("ws/w1/binary/b1", b"x")
    await store.put_json("ws/w1/runs/r1/out", {"a": 1})
    found = {key: modified async for key, modified in store.iter_keys("ws/")}
    assert set(found) == {"ws/w1/binary/b1", "ws/w1/runs/r1/out"}
    assert all(m.tzinfo is not None for m in found.values())


async def test_delete_removes_both_channels() -> None:
    store, _ = _store()
    await store.put_json("ws/w1/binary/b1", {"a": 1})
    await store.put_bytes("ws/w1/binary/b1", b"x")
    await store.delete("ws/w1/binary/b1")
    assert await store.get_json("ws/w1/binary/b1") is None
    assert await store.get_bytes("ws/w1/binary/b1") is None
    # Idempotent: a missing key is a no-op.
    await store.delete("ws/w1/binary/b1")


async def test_iter_keys_rejects_invalid_prefix() -> None:
    store, _ = _store()
    with pytest.raises(ValueError, match="invalid object key prefix"):
        [key async for key, _ in store.iter_keys("ws/../secret")]


# ---- Presign_get -------------------------------------------------------


async def test_presign_get_signs_bin_channel_with_attachment_disposition() -> None:
    # The presigned URL targets the .bin channel and forces attachment
    # semantics + the download filename via ResponseContentDisposition.
    from urllib.parse import unquote

    store, _ = _store(prefix="tenant-a")
    url = await store.presign_get(
        "ws/w1/assets/a1/content", expires_s=300, download_name="Brand Logo.png"
    )
    assert url is not None
    decoded = unquote(url)
    assert "tenant-a/ws/w1/assets/a1/content.bin" in decoded  # .bin channel, URL prefix applied
    assert "attachment" in decoded
    assert "exp=300" in decoded  # TTL carried through
    assert "filename" in decoded


async def test_presign_get_disposition_strips_control_chars() -> None:
    # A CR/LF in the name cannot inject a raw separator into the signed
    # response's Content-Disposition (percent-encoded).
    store, _ = _store()
    url = await store.presign_get(
        "ws/w1/assets/a1/content", expires_s=60, download_name="a\r\nb.png"
    )
    assert url is not None
    assert "%0D%0A" not in url  # no raw CRLF survived; the name was cleaned first


async def test_gc_orphan_binaries_over_s3() -> None:
    # End-to-end sweep against the S3 backend: only an aged binary/ leaf is
    # reclaimed; a fresh one, and non-binary/ keys, survive.
    store, client = _store()
    await store.put_bytes("ws/w1/binary/old", b"o")
    await store.put_bytes("ws/w1/binary/fresh", b"f")
    await store.put_bytes("ws/w1/assets/a1/content", b"asset")  # not a binary leaf
    now = datetime.now(UTC)
    client.times["ws/w1/binary/old.bin"] = now - timedelta(days=40)

    deleted = await gc_orphan_binaries(store, now=now, ttl=timedelta(days=30))

    assert deleted == 1
    assert await store.get_bytes("ws/w1/binary/old") is None
    assert await store.get_bytes("ws/w1/binary/fresh") == b"f"
    assert await store.get_bytes("ws/w1/assets/a1/content") == b"asset"
