"""Phase 1 asset nodes — Save / Load / List Asset.

These `kind="action"` nodes are the flow-facing surface of the workspace
Asset Library (`ctx.assets`). `Save Asset` graduates a run's binary into
a durable, listable object (this is what promotes bytes out of the run-orphan
`ws/{ws}/binary/…` transport into the library); `Load Asset` resolves one back
as a `BinaryRef` a downstream node can read; `List Asset` fans a filtered
listing out to one item per asset. Assets are immutable — there is no update or
delete path from a node (that lives in the `/api/assets` control plane).

Nodes reach the library only through the SDK `AssetStore` Protocol — they never
import the engine or server (lint-imports Rule 1). Registered through the same
`tamtree.nodes` entry point as the utility nodes, via `UTILITY_NODES`.
"""

from typing import Any, ClassVar, override

from tamtree_plugin_sdk import AssetInfo, BinaryRef, ExecutionContext, Item, Node, NodeManifest
from tamtree_plugin_sdk.assets import ASSET_KINDS

from tamtree_nodes._support import node_manifest

__all__ = ["ListAssetsNode", "LoadAssetNode", "SaveAssetNode"]

# The shared `kind` vocabulary — the node reaches it through the SDK, never
# the engine (lint-imports Rule 1).
_KIND_OPTIONS = [{"value": "auto", "label": "Auto-detect"}] + [
    {"value": k, "label": k.capitalize()} for k in ASSET_KINDS
]

# Matches the `/api/assets` server clamp (`limit` is `ge=1, le=500`), enforced
# here so the node fails loudly instead of a falsy `limit=0` silently becoming
# 100 or an unbounded value reaching the SQL `LIMIT`.
_MAX_LIST_LIMIT = 500


def _resolve_limit(raw: Any) -> int:
    """The `Maximum results` param as a 1..500 int. Empty ⇒ the 100 default; a
    non-integer or an out-of-range value is a clear node error (not silently
    coerced)."""
    if raw is None or raw == "":
        return 100
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise ValueError(
            f"List Assets: 'Maximum results' must be a whole number, got {raw!r}"
        ) from None
    if limit < 1 or limit > _MAX_LIST_LIMIT:
        raise ValueError(
            f"List Assets: 'Maximum results' must be between 1 and {_MAX_LIST_LIMIT}, got {limit}"
        )
    return limit


def _asset_json(info: AssetInfo) -> dict[str, Any]:
    """The library row as flow-visible JSON (the node never leaks server/DB
    types — just the `AssetInfo` fields a downstream node might branch on)."""
    return {
        "id": info.id,
        "name": info.name,
        "kind": info.kind,
        "mime_type": info.mime_type,
        "size_bytes": info.size_bytes,
        "source": info.source,
        "content_hash": info.content_hash,
        "metadata": dict(info.metadata),
        "created_by_run_id": info.created_by_run_id,
        "created_at": info.created_at.isoformat(),
        "updated_at": info.updated_at.isoformat(),
    }


#: `declared`: the library row every asset node emits, declared beside
#: the function that writes it (`_asset_json`) so the two move together. Every
#: key is unconditional there, so every key is required — which is what makes
#: a missing one worth a badge.
ASSET_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "name": {"type": "string"},
        "kind": {"type": "string"},
        "mime_type": {"type": "string"},
        "size_bytes": {"type": "integer"},
        "source": {"type": "string"},
        "content_hash": {"type": "string"},
        "metadata": {"type": "object"},
        # Null on an asset created outside a run, so untyped rather than a
        # string that sometimes is not one.
        "created_by_run_id": {},
        "created_at": {"type": "string"},
        "updated_at": {"type": "string"},
    },
    "required": [
        "id",
        "name",
        "kind",
        "mime_type",
        "size_bytes",
        "source",
        "content_hash",
        "metadata",
        "created_at",
        "updated_at",
    ],
}


def _asset_port(
    extra: dict[str, Any] | None = None, required: list[str] | None = None
) -> dict[str, Any]:
    """The main port of an asset node: the library row, plus whatever that node
    adds to it."""
    schema = dict(ASSET_SCHEMA)
    if extra:
        schema["properties"] = {**ASSET_SCHEMA["properties"], **extra}
    if required:
        schema["required"] = [*ASSET_SCHEMA["required"], *required]
    return {"name": "main", "output_schema": schema}


class SaveAssetNode(Node):
    """Persist each input item's binary attachment(s) into the workspace Asset
    Library. One asset per binary (an item with several attachments yields
    several assets), immutably and content-hash deduped — a re-run producing
    the same bytes resolves to the existing asset instead of duplicating.
    Emits one item per saved asset (its library record as JSON)."""

    name: ClassVar[str] = "tamtree.save_asset"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.save_asset",
        display_name="Save Asset",
        outputs=[_asset_port({"deduped": {"type": "boolean"}}, ["deduped"])],
        description="Saves a file from the flow into your reusable Asset Library.",
        category="Files & media",
        params=[
            {
                "name": "name",
                "label": "Asset name",
                "type": "string",
                "description": (
                    "Name for the saved asset (supports expressions). Leave empty "
                    "to use the file's own name."
                ),
            },
            {
                "name": "kind",
                "label": "Type",
                "type": "options",
                "default": "auto",
                "options": _KIND_OPTIONS,
                "description": "What kind of asset this is. Auto-detect uses the file type.",
            },
            {
                "name": "binary_property",
                "label": "Which attachment",
                "type": "string",
                "description": (
                    "The item attachment to save. Leave empty to save every "
                    "attachment on the item as its own asset."
                ),
            },
            {
                "name": "metadata",
                "label": "Extra details",
                "type": "json",
                "description": (
                    "Optional key/value details stored with the asset (e.g. tags in a `tags` list)."
                ),
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        saved: list[Item] = []
        for item in ctx.input_items():
            binaries = item.binary or {}
            if not binaries:
                continue
            selected = ctx.param("binary_property", item=item)
            keys = [selected] if selected else list(binaries)
            name_template = ctx.param("name", item=item)
            kind = ctx.param("kind", item=item)
            metadata = ctx.param("metadata", item=item)
            meta = metadata if isinstance(metadata, dict) else None
            for key in keys:
                ref = binaries.get(key)
                if ref is None:
                    raise KeyError(f"no attachment named {key!r} on item")
                name = name_template or ref.file_name or key
                # Disambiguate when one name would collide across several
                # attachments of the same item.
                if name_template and len(keys) > 1:
                    name = f"{name_template}-{key}"
                info = await ctx.assets.save(
                    data=ref,
                    name=str(name),
                    mime_type=ref.mime_type,
                    kind=None if not kind or kind == "auto" else str(kind),
                    metadata=meta,
                )
                # `deduped` lets a flow branch on "already in the library"
                # (identical bytes resolved to an existing asset).
                saved.append(
                    Item.model_validate({"json": {**_asset_json(info), "deduped": info.deduped}})
                )
        return {"main": saved}


class LoadAssetNode(Node):
    """Resolve a library asset (by id, else by exact name) and attach its bytes
    as a `BinaryRef` for a downstream node to read. Driven per input item so
    the id/name can come from the data (expressions); with no input it runs
    once. Fails loudly when the asset does not resolve in this workspace."""

    name: ClassVar[str] = "tamtree.load_asset"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.load_asset",
        display_name="Load Asset",
        outputs=[_asset_port()],
        description="Loads a file from your Asset Library into the flow.",
        category="Files & media",
        params=[
            {
                "name": "asset_id",
                "label": "Asset ID",
                "type": "string",
                "description": "The id of the asset to load (supports expressions).",
            },
            {
                "name": "name",
                "label": "Asset name",
                "type": "string",
                "description": (
                    "Load by name instead of id (the most recent match). Ignored "
                    "when an id is given."
                ),
            },
            {
                "name": "binary_property",
                "label": "Attachment name",
                "type": "string",
                "default": "data",
                "description": "The attachment name to store the loaded file under.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        items = ctx.input_items() or [Item()]
        out: list[Item] = []
        for item in items:
            asset_id = ctx.param("asset_id", item=item)
            name = ctx.param("name", item=item)
            if not asset_id and not name:
                raise ValueError("Load Asset needs an asset id or a name")
            info = await ctx.assets.resolve(
                asset_id=str(asset_id) if asset_id else None,
                name=str(name) if name else None,
            )
            if info is None:
                raise KeyError(f"no asset matching id={asset_id!r} name={name!r}")
            prop = ctx.param("binary_property", item=item) or "data"
            ref = BinaryRef(
                id=info.id,
                file_name=info.name,
                mime_type=info.mime_type,
                size_bytes=info.size_bytes,
                storage_key=info.content_storage_key,
            )
            out.append(Item.model_validate({"json": _asset_json(info), "binary": {str(prop): ref}}))
        return {"main": out}


class ListAssetsNode(Node):
    """List Asset Library entries matching the given filters — one item per
    asset (its library record as JSON), newest first. A read-only query over
    `ctx.assets`, tenant-scoped to the run's workspace."""

    name: ClassVar[str] = "tamtree.list_assets"
    manifest: ClassVar[NodeManifest] = node_manifest(
        name="tamtree.list_assets",
        display_name="List Assets",
        outputs=[_asset_port()],
        description="Lists files in your Asset Library, filtered by type, source, or tags.",
        category="Files & media",
        inputs=[],
        params=[
            {
                "name": "kind",
                "label": "Type",
                "type": "options",
                "default": "auto",
                "options": [{"value": "auto", "label": "Any type"}]
                + [{"value": k, "label": k.capitalize()} for k in ASSET_KINDS],
                "description": "Only list assets of this type. Any type by default.",
            },
            {
                "name": "source",
                "label": "Source",
                "type": "options",
                "default": "any",
                "options": [
                    {"value": "any", "label": "Any source"},
                    {"value": "uploaded", "label": "Uploaded"},
                    {"value": "generated", "label": "Generated by a flow"},
                ],
                "description": "Uploaded brand assets, flow-generated ones, or both.",
            },
            {
                "name": "tags",
                "label": "Tags",
                "type": "string",
                "description": "Comma-separated tags; only assets carrying all of them are listed.",
            },
            {
                "name": "name_query",
                "label": "Name contains",
                "type": "string",
                "description": "Only list assets whose name contains this text.",
            },
            {
                "name": "limit",
                "label": "Maximum results",
                "type": "number",
                "default": 100,
                "description": "How many assets to return at most.",
            },
        ],
    )

    @override
    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        kind_raw = ctx.param("kind")
        source = ctx.param("source")
        tags_raw = ctx.param("tags")
        name_query = ctx.param("name_query")
        kind = None if not kind_raw or kind_raw == "auto" else str(kind_raw)
        if kind is not None and kind not in ASSET_KINDS:
            raise ValueError(
                f"List Assets: unknown type {kind!r} (expected one of {', '.join(ASSET_KINDS)})"
            )
        tags = [t.strip() for t in str(tags_raw).split(",") if t.strip()] if tags_raw else None
        infos = await ctx.assets.list(
            kind=kind,
            source=source if source in ("uploaded", "generated") else None,
            tags=tags,
            name_query=str(name_query) if name_query else None,
            limit=_resolve_limit(ctx.param("limit")),
        )
        return {"main": [Item.model_validate({"json": _asset_json(info)}) for info in infos]}
