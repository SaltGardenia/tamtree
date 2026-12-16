"""Reading an attachment whose bytes start outside Tamtree.

A `BinaryRef` with a `source` names a link or an S3 object rather than bytes
in the store. The first `get_binary` of such a ref fetches them, stores them in
the run's scratch, and every later read in the run is a store hit. Nothing is
fetched for a ref no step reads.

**The boundary.** An item's `binary` can be shaped by a user: a Code step can
emit any `BinaryRef` it likes. So a `source` is read only when its
`source_sig` is the platform's HMAC over (workspace, ref id, source), checked
here, before any network call. The signature does not cover `storage_key`, so
the fetched bytes are written to a key this module derives from the run and the
ref id, never to whatever `storage_key` a ref carries: a copied signed ref
cannot be pointed at another object to overwrite it.

**S3 needs the AWS code in `tamtree_nodes`,** which the engine may not import
(rule 1). The worker registers a reader at boot, the
`tamtree_ai.providers.aws_role_credentials` precedent; with none registered an S3 source
is refused, never read some other way.
"""

import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx
from tamtree_plugin_sdk import (
    BINARY_SOURCE_KEY_ENV,
    BinaryRef,
    EnvelopeBinary,
    EnvelopeS3Location,
    NodeConfigurationError,
    S3Source,
    StepExecutionError,
    UrlSource,
    binary_source_key,
    get_bounded,
    source_signature_valid,
)
from tamtree_plugin_sdk.http_client import EgressPolicyError, ResponseTooLargeError

from tamtree_engine.stores import ObjectStore, run_scratch_key

__all__ = [
    "BINARY_SOURCE_KEY_ENV",
    "EXTERNAL_BINARY_MAX_BYTES_ENV",
    "S3SourceReader",
    "S3SourceSigner",
    "binary_link",
    "binary_source_key",
    "external_binary_max_bytes",
    "materialize_binary",
    "register_s3_source_reader",
    "register_s3_source_signer",
    "resolve_binary",
]

EXTERNAL_BINARY_MAX_BYTES_ENV = "TAMTREE_EXTERNAL_BINARY_MAX_BYTES"
_MAX_BYTES_DEFAULT = 512 * 1024 * 1024


class S3SourceReader(Protocol):
    """Reads one S3 source with its connection's fields, refusing more than
    `max_bytes` before downloading them. Registered by the worker."""

    async def __call__(
        self,
        source: S3Source,
        fields: dict[str, str],
        *,
        max_bytes: int,
        session_name: str,
    ) -> bytes: ...


_s3_reader: S3SourceReader | None = None


def register_s3_source_reader(reader: S3SourceReader | None) -> None:
    global _s3_reader
    _s3_reader = reader


class S3SourceSigner(Protocol):
    """Signs a download link for one S3 source with its connection's fields,
    valid for `expires_s`. Registered by the worker beside the reader."""

    async def __call__(
        self,
        source: S3Source,
        fields: dict[str, str],
        *,
        expires_s: int,
        session_name: str,
    ) -> str: ...


_s3_signer: S3SourceSigner | None = None


def register_s3_source_signer(signer: S3SourceSigner | None) -> None:
    global _s3_signer
    _s3_signer = signer


def external_binary_max_bytes() -> int:
    raw = os.environ.get(EXTERNAL_BINARY_MAX_BYTES_ENV, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return _MAX_BYTES_DEFAULT
    return value if value > 0 else _MAX_BYTES_DEFAULT


def _name(ref: BinaryRef) -> str:
    return repr(ref.file_name or ref.id)


async def resolve_binary(
    ref: BinaryRef,
    *,
    workspace_id: str,
    run_id: str,
    store: ObjectStore,
    http: Callable[[], httpx.AsyncClient],
    credential: Callable[[str], Awaitable[dict[str, str]]],
) -> bytes:
    """The bytes of `ref`: from the store when they are there, else fetched
    once from its signed `source` and stored in this run's scratch.

    `store` must be the run's `WorkspaceObjectStore`, so neither read can leave
    the workspace. `credential` loads a connection of this workspace by id."""
    _, data = await _resolve(
        ref,
        workspace_id=workspace_id,
        run_id=run_id,
        store=store,
        http=http,
        credential=credential,
    )
    return data


async def materialize_binary(
    ref: BinaryRef,
    *,
    workspace_id: str,
    run_id: str,
    store: ObjectStore,
    http: Callable[[], httpx.AsyncClient],
    credential: Callable[[str], Awaitable[dict[str, str]]],
) -> str:
    """`resolve_binary`, for a caller that hands the bytes on by key: the key
    they are stored under once read (the ref's own, or this run's copy)."""
    key, _ = await _resolve(
        ref,
        workspace_id=workspace_id,
        run_id=run_id,
        store=store,
        http=http,
        credential=credential,
    )
    return key


async def _resolve(
    ref: BinaryRef,
    *,
    workspace_id: str,
    run_id: str,
    store: ObjectStore,
    http: Callable[[], httpx.AsyncClient],
    credential: Callable[[str], Awaitable[dict[str, str]]],
) -> tuple[str, bytes]:

    data = await store.get_bytes(ref.storage_key)
    if data is not None:
        return ref.storage_key, data
    if ref.source is None:
        raise KeyError(f"no binary at {ref.storage_key!r}")
    key = binary_source_key()
    if key is None:
        raise NodeConfigurationError(
            f"attachment {_name(ref)} is stored outside Tamtree, and this Tamtree has no "
            f"{BINARY_SOURCE_KEY_ENV} to check it with. Ask whoever runs it to set one"
        )
    if not source_signature_valid(key=key, workspace_id=workspace_id, ref=ref):
        raise NodeConfigurationError(
            f"attachment {_name(ref)} points outside Tamtree, but Tamtree did not make it, "
            "so it will not be fetched. Only a step's own reply can attach a file by link "
            "or S3 location"
        )
    cache_key = run_scratch_key(workspace_id, run_id, ref.id)
    if cache_key != ref.storage_key:
        cached = await store.get_bytes(cache_key)
        if cached is not None:
            return cache_key, cached
    cap = external_binary_max_bytes()
    if isinstance(ref.source, UrlSource):
        data = await _fetch_url(ref, ref.source, http(), cap)
    else:
        data = await _fetch_s3(ref, ref.source, credential, cap, run_id)
    await store.put_bytes(cache_key, data)
    return cache_key, data


async def _fetch_url(
    ref: BinaryRef, source: UrlSource, client: httpx.AsyncClient, cap: int
) -> bytes:
    expires_at = source.expires_at
    if expires_at is not None:
        aware = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
        if aware <= datetime.now(UTC):
            raise StepExecutionError(_expired(ref, aware))
    try:
        response = await get_bounded(client, source.url, max_bytes=cap)
    except ResponseTooLargeError as error:
        raise NodeConfigurationError(_too_large(ref, cap)) from error
    except EgressPolicyError as error:
        raise NodeConfigurationError(
            f"attachment {_name(ref)}'s link is refused by this Tamtree's network policy: {error}"
        ) from error
    except httpx.HTTPError as error:
        raise StepExecutionError(
            f"could not download attachment {_name(ref)} ({type(error).__name__})"
        ) from error
    if response.status_code >= 400:
        hint = (
            f" The link may have expired at {expires_at.isoformat()}."
            if expires_at is not None and response.status_code in (400, 403)
            else ""
        )
        raise StepExecutionError(
            f"downloading attachment {_name(ref)} failed: the server answered "
            f"{response.status_code}.{hint}"
        )
    return response.content


def _expired(ref: BinaryRef, expires_at: datetime) -> str:
    return (
        f"the link to attachment {_name(ref)} expired at {expires_at.isoformat()}, before a "
        "step read it. Have the function return an `s3` location and set the step's Files "
        "connection, or set 'Fetch reply files' to 'Right away'"
    )


def _too_large(ref: BinaryRef, cap: int) -> str:
    return (
        f"attachment {_name(ref)} is over the {cap:,}-byte limit for files fetched from "
        f"outside Tamtree ({EXTERNAL_BINARY_MAX_BYTES_ENV})"
    )


async def _fetch_s3(
    ref: BinaryRef,
    source: S3Source,
    credential: Callable[[str], Awaitable[dict[str, str]]],
    cap: int,
    run_id: str,
) -> bytes:
    if _s3_reader is None:
        raise NodeConfigurationError(
            f"attachment {_name(ref)} is in S3, and this worker cannot read S3 sources"
        )
    try:
        fields = await credential(source.credential_id)
    except KeyError as error:
        # Loaded from this workspace only: a ref naming another workspace's
        # connection finds nothing, the same as a deleted one.
        raise NodeConfigurationError(
            f"attachment {_name(ref)} is in s3://{source.bucket}/{source.key}, but the "
            "connection it was read with no longer exists in this workspace"
        ) from error
    return await _s3_reader(source, fields, max_bytes=cap, session_name=f"tamtree-{run_id}")


async def binary_link(
    ref: BinaryRef,
    *,
    workspace_id: str,
    run_id: str,
    store: ObjectStore,
    credential: Callable[[str], Awaitable[dict[str, str]]],
    expires_s: int,
) -> EnvelopeBinary:
    """`ctx.binary_url`: a link another system can download `ref` from.

    The same boundary as a read: a `source` is used only with a valid
    signature, so Tamtree never signs a link for an object an item named on
    its own. Bytes Tamtree holds are presigned from the object store, which
    only an S3-compatible store can do (a `file://` store is refused)."""
    described = EnvelopeBinary(
        url="",
        file_name=ref.file_name,
        mime_type=ref.mime_type,
        size_bytes=ref.size_bytes or None,
    )
    if ref.source is not None:
        key = binary_source_key()
        if key is None or not source_signature_valid(key=key, workspace_id=workspace_id, ref=ref):
            raise NodeConfigurationError(
                f"attachment {_name(ref)} points outside Tamtree, but Tamtree did not make it, "
                "so it will not be sent on"
            )
        if isinstance(ref.source, UrlSource):
            expires_at = ref.source.expires_at
            if expires_at is not None:
                aware = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)
                if aware <= datetime.now(UTC):
                    raise StepExecutionError(_expired(ref, aware))
            return described.model_copy(
                update={"url": ref.source.url, "expires_at": ref.source.expires_at}
            )
        return await _sign_s3(ref, ref.source, described, credential, expires_s, run_id)
    url = await store.presign_get(
        ref.storage_key, expires_s=expires_s, download_name=ref.file_name or ref.id
    )
    if url is None:
        raise NodeConfigurationError(
            f"attachment {_name(ref)} cannot be sent to a function: this Tamtree keeps files "
            "on its own disk, which a function cannot download from. Its operator can move "
            "the object store to S3"
        )
    return described.model_copy(
        update={"url": url, "expires_at": datetime.now(UTC) + timedelta(seconds=expires_s)}
    )


async def _sign_s3(
    ref: BinaryRef,
    source: S3Source,
    described: EnvelopeBinary,
    credential: Callable[[str], Awaitable[dict[str, str]]],
    expires_s: int,
    run_id: str,
) -> EnvelopeBinary:
    if _s3_signer is None:
        raise NodeConfigurationError(
            f"attachment {_name(ref)} is in S3, and this worker cannot sign links for it"
        )
    try:
        fields = await credential(source.credential_id)
    except KeyError as error:
        raise NodeConfigurationError(
            f"attachment {_name(ref)} is in s3://{source.bucket}/{source.key}, but the "
            "connection it was read with no longer exists in this workspace"
        ) from error
    url = await _s3_signer(source, fields, expires_s=expires_s, session_name=f"tamtree-{run_id}")
    return described.model_copy(
        update={
            "url": url,
            "expires_at": datetime.now(UTC) + timedelta(seconds=expires_s),
            # The lasting location rides beside the link, so a function in the
            # same account can read it with its own role.
            "s3": EnvelopeS3Location(
                bucket=source.bucket,
                key=source.key,
                region=source.region,
                version_id=source.version_id,
            ),
        }
    )
