"""Code-node package sets — the control-plane side.

What happens when a flow containing Code nodes is saved: each node's declared
packages are validated, hashed into a set, and a `code_package_sets` row is
ensured for it. A set that has never been seen goes in `resolving` and a
resolution job is dispatched; a set already `ready` is reused untouched, which is
why two nodes (or two flows) declaring the same packages resolve once.

Resolution deliberately happens **here, at save time**, not at run time. Run time
would mean a registry fetch inside the sandbox's own step — the exact implicit
network grant the package rules exist to avoid. By the time a run starts, a set is either
warm or it is an honest error.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

if TYPE_CHECKING:
    # `tamtree_nodes` is a plugin package (microkernel) — the server must not
    # import it at module load, or the zero-plugin kernel-smoke env can't boot.
    # `PackageSpec` is only used in annotations (stringized by PEP 563 above);
    # the runtime helpers are imported lazily where they are used.
    from tamtree_nodes.packages import PackageSpec

__all__ = [
    "PackageSetRef",
    "dispatch_resolution",
    "ensure_package_sets",
    "node_package_sets",
]


class PackageSetRef(NamedTuple):
    node_id: str
    language: str
    hash: str
    specs: list[PackageSpec]


def node_package_sets(definition: Any) -> list[PackageSetRef]:
    """Every distinct package set a flow's Code nodes declare.

    Raises `ValueError` with a node-prefixed, plain-language message if a node's
    declaration is invalid — the caller turns that into a 422 while the author is
    still looking at the step.
    """
    from tamtree_nodes.packages import build_packages, set_hash

    refs: dict[tuple[str, str], PackageSetRef] = {}
    for node in definition.nodes:
        if node.type != "tamtree.code":
            continue
        language = str(node.params.get("language") or "python")
        try:
            specs = build_packages(node.params.get("packages"), language=language)
        except ValueError as error:
            raise ValueError(f"{node.id}: {error}") from error
        if not specs:
            continue
        digest = set_hash(specs, language=language)
        # Keyed by (language, hash) so two nodes sharing a set collapse to one
        # row and one resolution; the first node id is kept for error reporting.
        refs.setdefault(
            (language, digest),
            PackageSetRef(node_id=node.id, language=language, hash=digest, specs=specs),
        )
    return list(refs.values())


async def ensure_package_sets(
    conn: AsyncConnection, workspace_id: str, refs: list[PackageSetRef]
) -> list[str]:
    """Insert any set we haven't seen, and report which ones are newly resolving.

    Idempotent by (workspace, language, set_hash): re-saving an unchanged flow
    inserts nothing and re-resolves nothing. A set that previously `failed` is
    reset to `resolving` so fixing a typo elsewhere and saving again retries,
    rather than leaving the author stuck with a stale error.
    """
    created: list[str] = []
    for ref in refs:
        spec_json = [{"name": s.name, "version": s.version} for s in ref.specs]
        row = (
            await conn.execute(
                text(
                    "INSERT INTO code_package_sets"
                    " (workspace_id, set_hash, language, spec, status)"
                    " VALUES (:ws, :hash, :language, CAST(:spec AS jsonb), 'resolving')"
                    " ON CONFLICT (workspace_id, language, set_hash) DO UPDATE"
                    "   SET status = CASE WHEN code_package_sets.status = 'failed'"
                    "                     THEN 'resolving' ELSE code_package_sets.status END,"
                    "       error = CASE WHEN code_package_sets.status = 'failed'"
                    "                    THEN NULL ELSE code_package_sets.error END,"
                    "       updated_at = now()"
                    " RETURNING id, status,"
                    "   (xmax = 0) AS inserted"
                ),
                {
                    "ws": workspace_id,
                    "hash": ref.hash,
                    "language": ref.language,
                    "spec": _json(spec_json),
                },
            )
        ).first()
        if row is not None and str(row.status) == "resolving":
            created.append(str(row.id))
    return created


async def sync_code_packages(
    conn: AsyncConnection, ctx: Any, definition: Any, *, deps: Any = None
) -> list[str]:
    """Ensure package-set rows for a just-saved flow, audit any new ones, and
    dispatch resolution. Returns the ids that are now `resolving`.

    Called *after* the definition is written, so a save that fails validation
    never leaves a set behind. Best-effort on dispatch: a set stuck in
    `resolving` because the system client was unavailable is retried by the next
    save, and execution against an unresolved set is a plain node error — never
    an implicit network grant."""
    from tamtree_server.audit.writer import record_audit

    refs = node_package_sets(definition)
    if not refs:
        return []
    created = await ensure_package_sets(conn, ctx.workspace_id, refs)
    if not created:
        return []
    by_hash = {ref.hash: ref for ref in refs}
    await record_audit(
        conn,
        ctx,
        action="code.packages_changed",
        target_type="flow",
        target_id=str(getattr(definition, "id", "") or ""),
        metadata={
            "sets": [
                {
                    "language": ref.language,
                    "hash": ref.hash,
                    "packages": [{"name": s.name, "version": s.version} for s in ref.specs],
                }
                for ref in by_hash.values()
            ]
        },
    )
    await dispatch_resolution(deps, ctx.workspace_id, created)
    return created


async def dispatch_resolution(deps: Any, workspace_id: str, set_ids: list[str]) -> None:
    """Fire `CodePackageResolveWorkflow` on tamtree-system, mirroring the skill
    scan dispatch. Best-effort: a boot without the system client is a
    no-op, and the set simply stays `resolving` until the next save.

    Public because a flow save is no longer the only thing that creates a set:
    an App's manifest declares packages too, and `ensure_package_sets`
    creating a row is not the same event as somebody resolving it. Whoever
    creates a set is the one that has to ask for it to be resolved."""
    if deps is None or getattr(deps, "temporal_system", None) is None:
        return
    from tamtree_engine import TQ_DEFAULT, CodePackageResolveInput
    from tamtree_engine.workflows.jobs import CodePackageResolveWorkflow
    from tamtree_kernel.ids import uuid7

    for set_id in set_ids:
        await deps.temporal_system.start_workflow(
            CodePackageResolveWorkflow.run,
            CodePackageResolveInput(workspace_id=workspace_id, package_set_id=set_id),
            id=f"code-packages-{set_id}-{uuid7()}",
            task_queue=TQ_DEFAULT,
        )


def _json(value: Any) -> str:
    import json

    return json.dumps(value, separators=(",", ":"))
