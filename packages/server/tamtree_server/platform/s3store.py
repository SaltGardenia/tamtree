"""S3-compatible object store — the production/multi-node backend.

`TAMTREE_OBJECT_STORE=s3://<bucket>[/<prefix>]` composes this in place of the
single-node `file://` `FileObjectStore`; the two are interchangeable behind the
engine `ObjectStore` protocol, so no caller changes. Any S3-compatible
endpoint works — AWS S3, GCS (XML/S3 API), Cloudflare, or a bundled MinIO —
selected with `TAMTREE_S3_ENDPOINT_URL` (empty ⇒ real AWS S3). Credentials come
from the standard boto3 provider chain (`AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`
env, IAM role, …), so the Helm chart supplies them as a mounted secret.

The two payload channels (`.json` / `.bin`) use the same key-suffix convention
as `FileObjectStore` so a store can be swapped without rewriting keys, and a
`delete_prefix` sweep removes both channels under one run prefix.

`boto3` is an optional dependency (`pip install tamtree-server[s3]`); it is
lazy-imported here so a `file://` deployment (and the minimal kernel) never
pays for it. It is already present in the production image via `tamtree-nodes`.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

__all__ = ["S3ObjectStore"]

# Download streaming chunk: mirrors the engine store's chunk size.
_STREAM_CHUNK_BYTES = 1024 * 1024

# One S3 key segment. Mirrors `tamtree_engine.stores._KEY_SEGMENT` so the two
# backends accept exactly the same keys (a `file://` dev run and an `s3://` prod
# run map identically) — including `:`, which namespaces a step id (`{node}:{k}`
# for a loop pass, `delegate:{turn}:{member}` for a crew hand-off). `:` is a
# legal S3 object-key character; boto3 percent-encodes it in the SigV4 canonical
# URI, so presigned GETs are unaffected.
_KEY_SEGMENT = re.compile(r"^[A-Za-z0-9._:-]+$")


def _validate(key: str, *, kind: str) -> list[str]:
    parts = [part for part in key.split("/") if part]
    if not parts or any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
        raise ValueError(f"invalid object {kind} {key!r}")
    return parts


class S3ObjectStore:
    """`ObjectStore` over an S3-compatible bucket. boto3 is synchronous, so
    each call runs in a worker thread (`asyncio.to_thread`) — the same "sync IO
    inside an async method" shape as `FileObjectStore`, but off the event loop
    because these are network calls."""

    def __init__(self, client: Any, bucket: str, prefix: str = "") -> None:
        self._client = client
        self._bucket = bucket
        # A URL prefix (`s3://bucket/tenant-a`) namespaces every key; keep it
        # normalized without a trailing slash so `_key` joins cleanly.
        self._prefix = prefix.strip("/")

    @classmethod
    def from_url(cls, url: str, *, endpoint_url: str = "", region: str = "") -> S3ObjectStore:
        parsed = urlparse(url)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise ValueError(f"invalid s3 object store URL {url!r} (expected s3://bucket[/prefix])")
        try:
            import boto3  # type: ignore[import-untyped]
            from botocore.config import Config  # type: ignore[import-untyped]
        except ModuleNotFoundError as exc:  # pragma: no cover - env-specific
            raise RuntimeError(
                "s3:// object store needs boto3 — install tamtree-server[s3]"
            ) from exc
        # Path-style addressing is required for MinIO and most non-AWS S3
        # endpoints (bucket-in-host virtual-hosted style breaks them); AWS S3
        # accepts it too. `mode=standard` gives adaptive retries with backoff.
        config = Config(
            retries={"max_attempts": 5, "mode": "standard"},
            s3={"addressing_style": "path"} if endpoint_url else {},
        )
        client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region or None,
            config=config,
        )
        return cls(client, bucket=parsed.netloc, prefix=parsed.path)

    def _key(self, key: str, suffix: str) -> str:
        parts = _validate(key, kind="key")
        joined = "/".join(parts) + suffix
        return f"{self._prefix}/{joined}" if self._prefix else joined

    async def put_json(self, key: str, value: Any) -> None:
        body = json.dumps(value).encode()
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._bucket,
            Key=self._key(key, ".json"),
            Body=body,
        )

    async def get_json(self, key: str) -> Any | None:
        data = await self._get(self._key(key, ".json"))
        return None if data is None else json.loads(data)

    async def put_bytes(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._bucket,
            Key=self._key(key, ".bin"),
            Body=data,
        )

    async def get_bytes(self, key: str) -> bytes | None:
        return await self._get(self._key(key, ".bin"))

    async def _get(self, full_key: str) -> bytes | None:
        def _read() -> bytes | None:
            try:
                resp = self._client.get_object(Bucket=self._bucket, Key=full_key)
            except self._client.exceptions.NoSuchKey:
                return None
            return resp["Body"].read()  # type: ignore[no-any-return]

        return await asyncio.to_thread(_read)

    async def stream_bytes(self, key: str) -> AsyncIterator[bytes]:
        """Stream the object body a chunk at a time off the event loop (each
        blocking read runs in a worker thread), so a large download never
        buffers the whole object in the api process. A missing object
        yields nothing."""
        full_key = self._key(key, ".bin")

        def _open() -> Any | None:
            try:
                resp = self._client.get_object(Bucket=self._bucket, Key=full_key)
            except self._client.exceptions.NoSuchKey:
                return None
            return resp["Body"]

        body = await asyncio.to_thread(_open)
        if body is None:
            return
        try:
            while True:
                chunk = await asyncio.to_thread(body.read, _STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(body.close)

    async def delete_prefix(self, prefix: str) -> None:
        """Delete every object under `prefix` (both `.json` and `.bin` channels
        match a key prefix, so a run's whole `ws/{ws}/runs/{run_id}/` subtree is
        removed in one sweep). Paginates the list and batches deletes at the S3
        1000-key limit. An empty prefix would delete the whole bucket, so it is
        rejected the same way as a key."""
        parts = _validate(prefix, kind="key prefix")
        joined = "/".join(parts) + "/"
        full = f"{self._prefix}/{joined}" if self._prefix else joined

        def _delete() -> None:
            paginator = self._client.get_paginator("list_objects_v2")
            batch: list[dict[str, str]] = []
            for page in paginator.paginate(Bucket=self._bucket, Prefix=full):
                for obj in page.get("Contents", []):
                    batch.append({"Key": obj["Key"]})
                    if len(batch) == 1000:
                        self._client.delete_objects(Bucket=self._bucket, Delete={"Objects": batch})
                        batch = []
            if batch:
                self._client.delete_objects(Bucket=self._bucket, Delete={"Objects": batch})

        await asyncio.to_thread(_delete)

    async def iter_keys(self, prefix: str) -> AsyncIterator[tuple[str, datetime]]:
        """Yield `(logical_key, last_modified_utc)` for every object under
        `prefix` (GC). Pages `list_objects_v2` and advances one page per
        worker-thread hop so the listing never blocks the event loop and a huge
        bucket is not buffered whole. The backend `.json`/`.bin` suffix and the
        URL `prefix` namespace are stripped so the key returned is the same
        logical key `get_bytes`/`delete` take. S3 `LastModified` is already a
        tz-aware UTC datetime."""
        parts = [part for part in prefix.split("/") if part]
        if any(not _KEY_SEGMENT.match(part) or set(part) == {"."} for part in parts):
            raise ValueError(f"invalid object key prefix {prefix!r}")
        joined = "/".join(parts)
        full = f"{self._prefix}/{joined}" if self._prefix else joined
        strip = f"{self._prefix}/" if self._prefix else ""

        pages = await asyncio.to_thread(
            lambda: iter(
                self._client.get_paginator("list_objects_v2").paginate(
                    Bucket=self._bucket, Prefix=full
                )
            )
        )
        sentinel: Any = object()
        while True:
            page = await asyncio.to_thread(next, pages, sentinel)
            if page is sentinel:
                break
            for obj in page.get("Contents", []):
                raw = obj["Key"]
                if strip and raw.startswith(strip):
                    raw = raw[len(strip) :]
                if raw.endswith(".json"):
                    logical = raw[: -len(".json")]
                elif raw.endswith(".bin"):
                    logical = raw[: -len(".bin")]
                else:
                    continue
                if logical.startswith(prefix):
                    yield logical, obj["LastModified"]

    async def delete(self, key: str) -> None:
        """Delete a single object by logical key across both channels (GC).
        A missing key is a no-op — S3 `delete_object` is idempotent."""

        def _delete() -> None:
            for suffix in (".json", ".bin"):
                self._client.delete_object(Bucket=self._bucket, Key=self._key(key, suffix))

        await asyncio.to_thread(_delete)

    async def presign_get(self, key: str, *, expires_s: int, download_name: str) -> str | None:
        """A time-boxed presigned GET on the object's `.bin` body, so a
        SaaS client fetches large media straight from S3 instead of proxying
        every byte through the API. `ResponseContentDisposition` forces the
         attachment semantics (never inline) and carries the download
        filename onto the redirect. `generate_presigned_url` signs locally (no
        network), but runs off the event loop for uniformity with the other
        methods. The bearer URL is a capability — the endpoint keeps its TTL
        short and gates minting behind a setting (default off)."""
        full_key = self._key(key, ".bin")
        disposition = _attachment_disposition(download_name)

        def _sign() -> str:
            return self._client.generate_presigned_url(  # type: ignore[no-any-return]
                "get_object",
                Params={
                    "Bucket": self._bucket,
                    "Key": full_key,
                    "ResponseContentDisposition": disposition,
                },
                ExpiresIn=expires_s,
            )

        return await asyncio.to_thread(_sign)


def _attachment_disposition(name: str) -> str:
    """An `attachment` `Content-Disposition` value safe for arbitrary
    Unicode asset names: control chars (incl. CR/LF — no header injection into
    the signed response) are stripped and the name is RFC 5987 percent-encoded,
    which cannot carry a raw separator. Mirrors the API's `_content_disposition`
    for the presigned path."""
    from urllib.parse import quote

    cleaned = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip() or "download"
    ascii_fallback = (
        "".join(ch for ch in cleaned if 0x20 <= ord(ch) < 0x7F and ch not in '"\\') or "download"
    )
    encoded = quote(cleaned, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"
