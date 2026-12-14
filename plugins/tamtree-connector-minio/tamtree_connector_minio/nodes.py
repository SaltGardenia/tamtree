"""The two workflow nodes: list a bucket, read an object.

Together they are the explicit half of this connector — the half you can see on
the canvas, put a Loop around, and step through in a run timeline. The managed
half (`source.py`) does the same work on a schedule with no flow at all.

**Why these exist alongside the built-in `tamtree.s3_*` nodes.** Three reasons,
all of them load-bearing for indexing a bucket:

1. `tamtree.s3_list_objects` issues one `list_objects_v2` and clamps `max_keys`
   to 1000. Object 1001 does not exist as far as a flow is concerned, and
   nothing says so. `MinioListObjectsNode` paginates.
2. `tamtree.s3_get_object` emits a binary ref and nothing else, while
   `tamtree.knowledge_chunk` reads a `text` field. The two do not compose
   without a Code node in between. `MinioReadObjectNode` emits both.
3. The `aws_s3` credential type does not declare `endpoint_url`, so the endpoint
   those nodes read cannot be entered. This connector ships its own type.

Both nodes follow: one pass over `ctx.input_items()`, every param resolved
per item so `{{ $json.key }}` works, and the credential fetched **once** for the
whole step rather than per item — each read is a decrypt-audit row.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar, override

from tamtree_plugin_sdk import (
    ExecutionContext,
    Item,
    Node,
    NodeConfigurationError,
    NodeManifest,
    ProgrammaticNode,
)

from tamtree_connector_minio.client import (
    build_client,
    endpoint_host_port,
    endpoint_of,
    guess_mime,
    iter_objects,
    normalise_etag,
    object_uri,
)
from tamtree_connector_minio.extract import extract_text

__all__ = ["NODES", "MinioListObjectsNode", "MinioReadObjectNode"]

CREDENTIAL_TYPE = "minio"

# A listing is cheap; a listing of a bucket used as a data lake is not. The cap
# is high enough that no ordinary document bucket meets it and low enough that a
# mistyped prefix cannot produce a million-item step output.
MAX_OBJECTS = 10_000
DEFAULT_MAX_OBJECTS = 1000

# 25 MB. A single item's bytes are held in memory to hash, store and extract, so
# this is a worker-memory bound rather than a policy about document size.
DEFAULT_MAX_BYTES = 25 * 1024 * 1024


async def _connect(ctx: ExecutionContext) -> tuple[dict[str, str], str | None]:
    """The credential and validated endpoint for this step.

    **The egress check is the only SSRF control on this path.** boto3 does not
    go through `ctx.http()`, so `SafeHttpClient`'s policy never sees these
    requests; a user-supplied `endpoint_url` pointing at `169.254.169.254` would
    otherwise be a metadata-service pivot with a credential attached. AWS's own
    regional endpoints (no `endpoint_url`) are trusted and skipped.
    """
    credential = await ctx.credential(CREDENTIAL_TYPE)
    endpoint_url = endpoint_of(credential)
    if endpoint_url:
        host, port = endpoint_host_port(endpoint_url)
        await ctx.validate_egress(host, port)
    return credential, endpoint_url


def _required(value: object, param: str) -> str:
    """A required string param, or a non-retryable refusal.

    `NodeConfigurationError` rather than `ValueError` deliberately: a blank
    bucket is the flow being wrong, and retrying it three times before failing
    buries the message under `RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED`.
    """
    text = str(value or "").strip()
    if not text:
        raise NodeConfigurationError(f"{param!r} must resolve to a non-empty string")
    return text


def _bounded_int(value: object, *, default: int, maximum: int) -> int:
    """A number param clamped into range, falling back on anything unparseable.

    A cleared number box reads as `0` or `""`, and failing the run over it
    teaches nobody anything — the same posture the built-in RAG nodes take.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    if parsed <= 0:
        return default
    return min(parsed, maximum)


def _extension_filter(raw: object) -> frozenset[str]:
    """`"md, pdf"` or `".md,.pdf"` as a normalised set. Empty means everything."""
    text = str(raw or "").strip()
    if not text:
        return frozenset()
    return frozenset(
        part.strip().lower().lstrip(".") for part in text.split(",") if part.strip().strip(".")
    )


def _matches(key: str, extensions: frozenset[str]) -> bool:
    """Whether a key's extension is wanted. An empty filter wants everything.

    Matched on the **basename**, so `docs.v2/README` is extensionless rather
    than an object of type `v2/README`.
    """
    if not extensions:
        return True
    basename = key.rsplit("/", 1)[-1]
    stem, dot, suffix = basename.rpartition(".")
    return bool(dot and stem) and suffix.lower() in extensions


class MinioListObjectsNode(ProgrammaticNode):
    """Emit one item per object under a prefix.

    One item per object **is** the fan-out — the engine is item-based, so this
    output feeds a downstream read node directly with no loop construct at all,
    and feeds `tamtree.loop` in `for_each` mode when you want per-object failure
    isolation, per-object retry and visible progress instead.
    """

    name: ClassVar[str] = "minio.list_objects"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "minio.list_objects",
            "display_name": "MinIO — List objects",
            "description": (
                "List objects in a MinIO or S3-compatible bucket, one item per object. "
                "Pages through the whole prefix."
            ),
            # One of the nine categories the palette knows, so the node gets a
            # real glyph and a sensible section with no frontend change.
            "category": "Connectors",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {"name": "bucket", "label": "Bucket", "type": "string", "required": True},
                {
                    "name": "prefix",
                    "label": "Key prefix",
                    "type": "string",
                    "default": "",
                    "description": "Only list objects whose key starts with this, e.g. docs/2026/.",
                },
                {
                    "name": "extensions",
                    "label": "Only these file types",
                    "type": "string",
                    "default": "",
                    "description": (
                        "Comma-separated extensions, e.g. md, pdf, txt. Blank lists every object."
                    ),
                },
                {
                    "name": "max_objects",
                    "label": "Maximum objects",
                    "type": "number",
                    "default": DEFAULT_MAX_OBJECTS,
                    "description": (
                        f"Stop after this many objects (hard cap {MAX_OBJECTS:,}). "
                        "Guards against a mistyped prefix matching a whole data lake."
                    ),
                },
            ],
        }
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        credential, endpoint_url = await _connect(ctx)
        outputs: list[Item] = []

        for item in ctx.input_items() or [Item()]:
            bucket = _required(ctx.param("bucket", item=item), "bucket")
            prefix = str(ctx.param("prefix", item=item) or "")
            extensions = _extension_filter(ctx.param("extensions", item=item))
            limit = _bounded_int(
                ctx.param("max_objects", item=item),
                default=DEFAULT_MAX_OBJECTS,
                maximum=MAX_OBJECTS,
            )

            def _list(
                bucket_name: str = bucket,
                key_prefix: str = prefix,
                wanted: frozenset[str] = extensions,
                cap: int = limit,
            ) -> list[dict[str, Any]]:
                client = build_client(credential, endpoint_url)
                # Filtering inside the thread keeps the whole boto3 interaction
                # on one side of the boundary; `iter_objects` is a generator, so
                # a filtered-out page never materialises.
                found: list[dict[str, Any]] = []
                for obj in iter_objects(client, bucket_name, key_prefix, limit=cap):
                    key = str(obj.get("Key", ""))
                    if _matches(key, wanted):
                        found.append(obj)
                return found

            for obj in await asyncio.to_thread(_list):
                key = str(obj.get("Key", ""))
                last_modified = obj.get("LastModified")
                outputs.append(
                    Item.model_validate(
                        {
                            "json": {
                                "bucket": bucket,
                                "key": key,
                                "uri": object_uri(bucket, key),
                                "size_bytes": obj.get("Size"),
                                "etag": normalise_etag(obj.get("ETag")),
                                "last_modified": (
                                    last_modified.isoformat() if last_modified is not None else None
                                ),
                                # Guessed from the extension: a listing does not
                                # carry ContentType, and fetching each object to
                                # learn it would defeat the point of listing.
                                "mime_type": guess_mime(key),
                            }
                        }
                    )
                )

        return {"main": outputs}


class MinioReadObjectNode(ProgrammaticNode):
    """Download one object per item, as text **and** as a binary attachment.

    Emitting both is what lets one node serve two shapes of flow: `text` feeds
    `tamtree.knowledge_chunk` → `tamtree.knowledge_upsert` with nothing in
    between, and the binary ref feeds Save Asset, the media nodes, or an HTTP
    upload. The bytes themselves never ride in item JSON — they graduate into
    the workspace binary store and the item carries a reference.
    """

    name: ClassVar[str] = "minio.read_object"
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "minio.read_object",
            "display_name": "MinIO — Read object",
            "description": (
                "Download an object from MinIO or an S3-compatible store as extracted "
                "text plus a binary attachment."
            ),
            "category": "Connectors",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "credentials": [{"type": CREDENTIAL_TYPE, "required": True}],
            "params": [
                {"name": "bucket", "label": "Bucket", "type": "string", "required": True},
                {
                    "name": "key",
                    "label": "Object key",
                    "type": "string",
                    "required": True,
                    "description": "Usually {{ $json.key }} from a List objects node.",
                },
                {
                    "name": "extract_text",
                    "label": "Extract text",
                    "type": "boolean",
                    "default": True,
                    "description": (
                        "Parse PDF, HTML and text objects into a `text` field for chunking "
                        "and indexing. Turn off to move bytes without reading them."
                    ),
                },
                {
                    "name": "output_binary_property",
                    "label": "Save file as",
                    "type": "string",
                    "default": "data",
                    "description": "Attachment name to store the downloaded bytes under.",
                },
                {
                    "name": "max_bytes",
                    "label": "Maximum size (bytes)",
                    "type": "number",
                    "default": DEFAULT_MAX_BYTES,
                    "description": (
                        "Refuse objects larger than this. The bytes are held in memory "
                        "to store and parse, so this bounds worker memory."
                    ),
                },
            ],
        }
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        credential, endpoint_url = await _connect(ctx)
        outputs: list[Item] = []

        for item in ctx.input_items() or [Item()]:
            bucket = _required(ctx.param("bucket", item=item), "bucket")
            key = _required(ctx.param("key", item=item), "key")
            out_prop = str(ctx.param("output_binary_property", item=item) or "data")
            wants_text = ctx.param("extract_text", item=item)
            max_bytes = _bounded_int(
                ctx.param("max_bytes", item=item),
                default=DEFAULT_MAX_BYTES,
                # No meaningful ceiling beyond the default; the parameter exists
                # to be lowered, not raised past what a worker can hold.
                maximum=DEFAULT_MAX_BYTES * 40,
            )

            def _download(
                bucket_name: str = bucket, object_key: str = key, cap: int = max_bytes
            ) -> tuple[bytes, str, str]:
                client = build_client(credential, endpoint_url)
                response = client.get_object(Bucket=bucket_name, Key=object_key)
                # Checked before reading the body: `ContentLength` comes with the
                # response headers, so an oversized object costs one round trip
                # rather than a full transfer into memory.
                size = int(response.get("ContentLength") or 0)
                if size > cap:
                    raise NodeConfigurationError(
                        f"{object_key!r} is {size:,} bytes, over the {cap:,}-byte limit "
                        "for this node — raise 'Maximum size' or filter it out upstream"
                    )
                data: bytes = response["Body"].read()
                content_type = str(response.get("ContentType") or "").strip()
                return data, content_type, normalise_etag(response.get("ETag"))

            data, content_type, etag = await asyncio.to_thread(_download)

            # The store's own ContentType wins when it has one; a great many
            # objects are uploaded as `application/octet-stream` or `binary/
            # octet-stream` by tools that never set it, and the extension is a
            # better guess than "opaque" in that case.
            mime_type = content_type
            if not mime_type or mime_type.endswith("octet-stream"):
                mime_type = guess_mime(key)

            ref = await ctx.put_binary(data, mime_type, file_name=key.rsplit("/", 1)[-1])
            text = extract_text(data, mime_type) if wants_text is not False else ""

            outputs.append(
                Item.model_validate(
                    {
                        "json": {
                            "bucket": bucket,
                            "key": key,
                            "uri": object_uri(bucket, key),
                            "mime_type": mime_type,
                            "size_bytes": len(data),
                            "etag": etag,
                            # The field `tamtree.knowledge_chunk` reads by
                            # default. Empty for an object with no extractable
                            # text — the chunk node skips blank text, so an
                            # image in the bucket costs nothing downstream.
                            "text": text,
                        },
                        "binary": {out_prop: ref},
                    }
                )
            )

        return {"main": outputs}


# `tamtree.nodes` entry-point target. Instances, matching how the first-party
# node package exports its own; the registry accepts a class or a list of either.
NODES: list[Node] = [MinioListObjectsNode(), MinioReadObjectNode()]
