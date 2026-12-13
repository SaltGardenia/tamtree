"""Knowledge bases that read an existing collection (knowledge indexing Phase 6,
ADR D3 attached collections).

An attached knowledge base names a collection someone else made, on one of the
workspace's vector-store connections, and how its points read as passages
(`AttachedMapping`). Tamtree only searches it: every write is refused here, in
one dependency the write routes declare, and `test_knowledge_attached` walks
the router to keep it that way.

Attaching checks before it saves: the collection exists, the text field is in
its payload, a named vector is one it has, and the embedding model's vectors
are as wide as the collection's, because a model of another width can never
match what is there.
"""

from __future__ import annotations

from fastapi import Depends, Request
from pydantic import BaseModel
from sqlalchemy import text
from tamtree_plugin_sdk.vectorstore import AttachableCollections, CollectionInfo

from tamtree_server.api_errors import ApiError
from tamtree_server.auth import WorkspaceDep
from tamtree_server.deps import V1Deps, base_deps, workspace_tx
from tamtree_server.knowledge_attached_model import AttachedIn, attached_mapping

__all__ = [
    "ATTACHED_READ_ONLY",
    "AttachedIn",
    "NotAttached",
    "attached_mapping",
    "refuse_attached",
    "validate_attach",
]

#: The error code every refused write answers with.
ATTACHED_READ_ONLY = "attached_read_only"


async def validate_attach(
    deps: V1Deps,
    workspace_id: str,
    *,
    connection_id: str,
    vector_store: str,
    embed_profile: str,
    attached: AttachedIn,
) -> CollectionInfo:
    """Refuse an attach that could never search: no such collection, a text
    field it does not have, a vector it does not have, or an embedding model of
    another width. Returns what the collection holds."""
    from tamtree_server.vector_store_connections import embedding_width
    from tamtree_server.vector_store_resolution import (
        ConnectionMisconfiguredError,
        resolve_kb_adapter,
    )
    from tamtree_server.vectorstores import UnknownVectorStoreError

    async with workspace_tx(deps, workspace_id) as conn:
        try:
            adapter = await resolve_kb_adapter(
                conn,
                deps.registry,
                workspace_id=workspace_id,
                vector_store=vector_store,
                connection_id=connection_id,
            )
        except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
            raise ApiError(422, "validation_error", str(error)) from error
    if not isinstance(adapter, AttachableCollections):
        raise ApiError(
            422,
            "validation_error",
            f"the {vector_store!r} store can't attach an existing collection",
        )
    info = await adapter.describe_collection(workspace_id, attached.collection)
    if info is None:
        raise ApiError(
            422, "validation_error", f"there is no collection {attached.collection!r} there"
        )
    if info.fields and attached.text_field not in info.fields:
        raise ApiError(
            422,
            "validation_error",
            f"{attached.collection!r} has no field {attached.text_field!r};"
            f" it has {', '.join(info.fields)}",
        )
    if attached.vector and attached.vector not in info.vectors:
        raise ApiError(
            422,
            "validation_error",
            f"{attached.collection!r} has no vector {attached.vector!r}",
        )
    if not attached.vector and info.vectors:
        raise ApiError(
            422,
            "validation_error",
            f"{attached.collection!r} has named vectors ({', '.join(info.vectors)}); choose one",
        )
    dim, problem = await embedding_width(deps, workspace_id, embed_profile)
    if dim is None:
        raise ApiError(422, "validation_error", problem or "couldn't read the model's width")
    if info.dim and dim != info.dim:
        raise ApiError(
            422,
            "validation_error",
            f"this embedding model makes {dim}-dimension vectors and {attached.collection!r}"
            f" holds {info.dim}; choose the model that made its vectors",
        )
    return info


async def refuse_attached(kb_id: str, ctx: WorkspaceDep, request: Request) -> None:
    """ADR D3: a write to an attached knowledge base is refused, naming the
    collection. Declared by every write route; see the module docstring.
    The workspace comes from `ctx`; the deps only give the database."""
    async with workspace_tx(base_deps(request), ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text("SELECT mode, attached FROM knowledge_bases WHERE id = :id"),
                {"id": kb_id},
            )
        ).first()
    if row is None or row.mode != "attached":
        return
    found = attached_mapping(row.attached)
    collection = found[0] if found else "its collection"
    raise ApiError(
        409,
        ATTACHED_READ_ONLY,
        f"this knowledge base reads {collection!r} and never writes to it;"
        " manage its documents where that collection is filled",
    )


#: The dependency a write route declares: `dependencies=[NotAttached]`.
NotAttached = Depends(refuse_attached)


# -- browsing an attached collection (Phase 6) ----------------------------------


class AttachedPointOut(BaseModel):
    """One point of an attached collection, read through its mapping."""

    id: str
    document_id: str
    text: str
    metadata: dict[str, object]


class AttachedPointPage(BaseModel):
    items: list[AttachedPointOut]
    #: Pass back as `cursor` for the next page; `None` at the end.
    next_cursor: str | None = None


#: The most points one page returns.
MAX_BROWSE_PAGE = 100


async def browse_attached(
    deps: V1Deps, workspace_id: str, kb_id: str, *, cursor: str | None, limit: int
) -> AttachedPointPage:
    """A page of an attached base's points, read through its mapping, for the
    chunk browser. Refused for a managed base (it has its documents) and for
    a store that cannot page through a collection (`AttachedScrollable`)."""
    from tamtree_plugin_sdk.vectorstore import AttachedScrollable

    from tamtree_server.vector_store_resolution import (
        ConnectionMisconfiguredError,
        resolve_kb_adapter,
    )
    from tamtree_server.vectorstores import UnknownVectorStoreError

    async with workspace_tx(deps, workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT mode, attached, vector_store, vector_store_connection_id"
                    " FROM knowledge_bases WHERE id = :id"
                ),
                {"id": kb_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"knowledge base {kb_id} not found")
        found = attached_mapping(row.attached) if row.mode == "attached" else None
        if found is None:
            raise ApiError(
                409, "not_attached", "only an attached knowledge base is browsed this way"
            )
        try:
            adapter = await resolve_kb_adapter(
                conn,
                deps.registry,
                workspace_id=workspace_id,
                vector_store=str(row.vector_store or ""),
                connection_id=str(row.vector_store_connection_id),
            )
        except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
            raise ApiError(422, "validation_error", str(error)) from error
    if not isinstance(adapter, AttachedScrollable):
        raise ApiError(
            409,
            "browse_unsupported",
            f"the {row.vector_store!r} store can't list a collection's points",
        )
    collection, mapping = found
    chunks, next_cursor = await adapter.scroll_attached(
        workspace_id, collection, mapping, cursor=cursor, limit=max(1, min(limit, MAX_BROWSE_PAGE))
    )
    return AttachedPointPage(
        items=[
            AttachedPointOut(
                id=chunk.id,
                document_id=chunk.document_id,
                text=chunk.text,
                metadata=dict(chunk.metadata),
            )
            for chunk in chunks
        ],
        next_cursor=next_cursor,
    )
