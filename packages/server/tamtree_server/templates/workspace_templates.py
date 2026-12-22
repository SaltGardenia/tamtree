"""Publishing a flow into the workspace's own catalog tier.

The data layer behind `POST /api/templates/publish` and
`DELETE /api/templates/workspace/{id}`. The publish *contract* lives here
rather than in the route because every one of its five outcomes is a rule about
rows, and each must be a test — a route handler that reads the
table twice and branches on what it finds makes those rules hard to see and
harder to assert.

The contract (`[R#6, A#6]`):

| Case | Outcome |
|---|---|
| no `metadata.catalog` in the package | derived via and stored → **201** |
| same name, same version, already published | **200**, a no-op re-publish |
| same name, a *different* version | **422** naming the published version |
| same name, published by another editor | **409** naming the publisher |
| a different name deriving to a used slug | **409** naming the conflicting row |

Ordering is deliberate: ownership is checked before version, so a second
editor is told to ask the publisher rather than told to bump a version they
cannot unpublish. Admins bypass the ownership check, matching unpublish's
"publisher or admin" rule — an admin is who you escalate to when the publisher
has left.

**Installs are copies.** Unpublishing removes the catalog row and its stored
package; it never touches a resource some other workspace already installed,
because an install is a copy and carries no link home (`0089`'s "origin, not
ownership" again).
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import ObjectStore

from tamtree_server.templates.catalog import DerivedCatalog
from tamtree_server.templates.package_io import TemplateError

__all__ = [
    "PublishResult",
    "WorkspaceTemplateRow",
    "delete_workspace_template",
    "find_workspace_template_by_name",
    "find_workspace_template_by_slug",
    "list_workspace_templates",
    "package_object_key",
    "publish_workspace_template",
    "template_slug",
]


def template_slug(name: str) -> str:
    """The catalog id component for a published name.

    Same rule as `template_io._slugify`, kept as its own function because this
    one is persisted and compared: changing it silently re-points every
    workspace catalog URL, so it wants a name that shows up in a grep.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "template"


def package_object_key(workspace_id: str, template_id: str) -> str:
    """Where a published zip lives. Workspace-prefixed like every other
    tenant object, so the purge sweep and the GDPR erase path reach it
    with the prefix they already use."""
    return f"ws/{workspace_id}/templates/{template_id}.zip"


@dataclass(frozen=True)
class WorkspaceTemplateRow:
    id: str
    name: str
    slug: str
    version: str
    manifest: dict[str, Any]
    catalog: dict[str, Any]
    shape: dict[str, Any] | None
    source_url: str | None
    package_key: str
    published_by: str | None
    published_at: Any
    updated_at: Any


@dataclass(frozen=True)
class PublishResult:
    """`created` drives the route's 201-vs-200: a fresh row is 201, a no-op
    re-publish of the identical version is 200."""

    row: WorkspaceTemplateRow
    created: bool


_TEMPLATE_COLUMNS = (
    "id::text AS id, name, slug, version, manifest, catalog, shape,"
    " source_url, package_key, published_by::text AS published_by,"
    " published_at, updated_at"
)


def _row(record: Any) -> WorkspaceTemplateRow:
    return WorkspaceTemplateRow(
        id=record.id,
        name=record.name,
        slug=record.slug,
        version=record.version,
        manifest=record.manifest,
        catalog=record.catalog,
        shape=record.shape,
        source_url=record.source_url,
        package_key=record.package_key,
        published_by=record.published_by,
        published_at=record.published_at,
        updated_at=record.updated_at,
    )


def merged_catalog(authored: dict[str, Any] | None, derived: DerivedCatalog) -> dict[str, Any]:
    """The derivation under whatever the manifest supplied, field by field.

    An author-supplied value always wins (`template_catalog.DerivedCatalog`'s
    own contract). A direct API caller that sends no `metadata.catalog` at all
    still gets a complete, renderable card — which is the whole reason the
    no-catalog case is a 201 rather than a validation error.
    """
    merged: dict[str, Any] = {
        "title": derived.title,
        "category": derived.category,
        "summary": derived.summary,
        "integrations": list(derived.integrations),
        "primitives": list(derived.primitives),
        "setup_minutes": derived.setup_minutes,
        "author": {"name": derived.author_name, "url": None},
    }
    for key, value in (authored or {}).items():
        if value is not None:
            merged[key] = value
    return merged


async def list_workspace_templates(conn: AsyncConnection) -> list[WorkspaceTemplateRow]:
    """This workspace's published tier, newest first. RLS scopes it — the
    caller's transaction has already set `app.workspace_id`."""
    result = await conn.execute(
        text(f"SELECT {_TEMPLATE_COLUMNS} FROM templates ORDER BY published_at DESC")
    )
    return [_row(record) for record in result]


async def find_workspace_template_by_name(
    conn: AsyncConnection, name: str
) -> WorkspaceTemplateRow | None:
    """Is this package name already published here? The preview asks before
    the modal opens, so a republish can say what it is about to replace
    instead of letting the contract refuse a filled-in form."""
    return await _find_by_name(conn, name)


async def _find_by_name(conn: AsyncConnection, name: str) -> WorkspaceTemplateRow | None:
    result = await conn.execute(
        text(f"SELECT {_TEMPLATE_COLUMNS} FROM templates WHERE name = :name"),
        {"name": name},
    )
    record = result.first()
    return _row(record) if record is not None else None


async def find_workspace_template_by_slug(
    conn: AsyncConnection, slug: str
) -> WorkspaceTemplateRow | None:
    """The row behind a published catalog entry, by the slug its `id` carries.
     installs through it: the object key comes off the row rather than being
    rebuilt from the slug, so the lookup and the fetch cannot disagree."""
    return await _find_by_slug(conn, slug)


async def _find_by_slug(conn: AsyncConnection, slug: str) -> WorkspaceTemplateRow | None:
    result = await conn.execute(
        text(f"SELECT {_TEMPLATE_COLUMNS} FROM templates WHERE slug = :slug"),
        {"slug": slug},
    )
    record = result.first()
    return _row(record) if record is not None else None


async def publish_workspace_template(
    conn: AsyncConnection,
    store: ObjectStore,
    *,
    workspace_id: str,
    name: str,
    version: str,
    manifest: dict[str, Any],
    catalog: dict[str, Any],
    shape: dict[str, Any] | None,
    package: bytes,
    actor_user_id: str | None,
    actor_is_admin: bool,
) -> PublishResult:
    """Apply the publish contract and, if it passes, store the package.

    Raises `TemplateError` for every refusal, so the route maps them through
    the same `_api_error` the rest of `/api/templates` uses.
    """
    slug = template_slug(name)

    existing = await _find_by_name(conn, name)
    if existing is not None:
        # Ownership before version: a second editor cannot fix a version
        # mismatch on a row they may not unpublish, so telling them to is
        # advice they cannot take.
        if (
            existing.published_by is not None
            and actor_user_id != existing.published_by
            and not actor_is_admin
        ):
            raise TemplateError(
                "resource_exists",
                f"another editor published {name!r}; ask them to unpublish it first",
                detail={
                    "template_id": existing.id,
                    "name": existing.name,
                    "published_by": existing.published_by,
                },
            )
        if existing.version != version:
            raise TemplateError(
                "version_conflict",
                f"{name!r} is already published at version {existing.version}; "
                f"unpublish it before publishing {version}",
                detail={
                    "template_id": existing.id,
                    "name": existing.name,
                    "published_version": existing.version,
                    "requested_version": version,
                },
            )

        # Same name, same version, same (or privileged) publisher: a no-op
        # re-publish. The package is rewritten so a re-export with fixed
        # content lands, and `updated_at` moves to say it happened.
        await store.put_bytes(existing.package_key, package)
        await conn.execute(
            text(
                "UPDATE templates"
                "    SET manifest = CAST(:manifest AS jsonb),"
                "        catalog = CAST(:catalog AS jsonb),"
                "        shape = CAST(:shape AS jsonb),"
                "        updated_at = now()"
                "  WHERE id = CAST(:id AS uuid)"
            ),
            {
                "id": existing.id,
                "manifest": _json(manifest),
                "catalog": _json(catalog),
                "shape": _json(shape) if shape is not None else None,
            },
        )
        refreshed = await _find_by_name(conn, name)
        assert refreshed is not None
        return PublishResult(row=refreshed, created=False)

    # A different name that slugifies onto a taken slug would produce two
    # entries fighting over one catalog URL.
    clash = await _find_by_slug(conn, slug)
    if clash is not None:
        raise TemplateError(
            "resource_exists",
            f"{name!r} and the published {clash.name!r} share the catalog id {slug!r}; "
            "rename one of them",
            detail={"template_id": clash.id, "name": clash.name, "slug": slug},
        )

    template_id = str(uuid.uuid4())
    key = package_object_key(workspace_id, template_id)
    # The object lands before the row: a stored package with no row is
    # unreferenced garbage the purge sweep collects, while a row pointing at an
    # absent object is a catalog entry that 404s on install.
    await store.put_bytes(key, package)
    await conn.execute(
        text(
            "INSERT INTO templates"
            "   (id, workspace_id, name, slug, version, manifest, catalog, shape,"
            "    source, package_key, published_by)"
            " VALUES"
            "   (CAST(:id AS uuid), CAST(:workspace_id AS uuid), :name, :slug, :version,"
            "    CAST(:manifest AS jsonb), CAST(:catalog AS jsonb), CAST(:shape AS jsonb),"
            "    'workspace', :package_key, CAST(:published_by AS uuid))"
        ),
        {
            "id": template_id,
            "workspace_id": workspace_id,
            "name": name,
            "slug": slug,
            "version": version,
            "manifest": _json(manifest),
            "catalog": _json(catalog),
            "shape": _json(shape) if shape is not None else None,
            "package_key": key,
            "published_by": actor_user_id,
        },
    )
    created = await _find_by_name(conn, name)
    assert created is not None
    return PublishResult(row=created, created=True)


async def delete_workspace_template(
    conn: AsyncConnection,
    store: ObjectStore,
    *,
    template_id: str,
    actor_user_id: str | None,
    actor_is_admin: bool,
) -> WorkspaceTemplateRow:
    """Unpublish. Removes the catalog row and the stored package; installed
    copies in any workspace are untouched by construction — nothing links
    them back here."""
    try:
        uuid.UUID(template_id)
    except ValueError:
        raise TemplateError("not_found", "template not found") from None

    result = await conn.execute(
        text(f"SELECT {_TEMPLATE_COLUMNS} FROM templates WHERE id = CAST(:id AS uuid)"),
        {"id": template_id},
    )
    record = result.first()
    if record is None:
        raise TemplateError("not_found", "template not found")
    row = _row(record)

    if row.published_by is not None and actor_user_id != row.published_by and not actor_is_admin:
        raise TemplateError(
            "forbidden",
            f"{row.name!r} was published by another editor; an admin can unpublish it",
            detail={"template_id": row.id, "published_by": row.published_by},
        )

    await conn.execute(
        text("DELETE FROM templates WHERE id = CAST(:id AS uuid)"), {"id": template_id}
    )
    # After the row, so a failed delete leaves a row pointing at a real object
    # rather than a catalog entry whose package has evaporated.
    await store.delete_prefix(row.package_key)
    return row


def _json(value: Any) -> str:
    return json.dumps(value)
