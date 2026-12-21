"""`StrandedRunScanner` over Postgres, for the
tamtree-system stranded-run sweep (`tamtree_engine.activities.stranded_runs`).

`runs` carries FORCE RLS, so there is no global scan: it reads per workspace
off the `workspaces` root, as the conversation-queue and KB re-sync sweeps do.
Every query also names its workspace rather than trusting RLS alone, so a
connection that bypasses it (the schema owner on a dev box) cannot stamp one
workspace's rows with another's id.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import StrandedRun

from tamtree_server.db.tenant import set_tenant

#: Only runs a request process starts. Every other trigger type is started by
#: a durable workflow (a schedule, poll or digest fire, an error run, an eval
#: case), which Temporal always resumes: failing one of those could race a
#: start that is merely late. Chat turns (`conversation_id`) wait behind each
#: other on purpose; the conversation-queue sweep owns them.
REQUEST_STARTED_TRIGGERS = ("api", "webhook")


class PgStrandedRunScanner:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def stranded_runs(self, *, older_than_s: int, limit: int) -> list[StrandedRun]:
        async with self._engine.connect() as conn:
            workspaces = [
                str(row.id) for row in (await conn.execute(text("SELECT id FROM workspaces"))).all()
            ]
        found: list[tuple[object, StrandedRun]] = []
        for workspace_id in workspaces:
            async with self._engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id, created_at FROM runs"
                            " WHERE workspace_id = :ws AND status = 'queued'"
                            " AND conversation_id IS NULL"
                            " AND CAST(trigger_type AS text) = ANY(CAST(:triggers AS text[]))"
                            " AND created_at < now() - make_interval(secs => :age)"
                            " ORDER BY created_at LIMIT :limit"
                        ),
                        {
                            "ws": workspace_id,
                            "triggers": list(REQUEST_STARTED_TRIGGERS),
                            "age": older_than_s,
                            "limit": limit,
                        },
                    )
                ).all()
            found.extend(
                (row.created_at, StrandedRun(workspace_id=workspace_id, run_id=str(row.id)))
                for row in rows
            )
        # Oldest first across workspaces, so one busy tenant cannot starve the rest.
        found.sort(key=lambda item: item[0])  # type: ignore[arg-type,return-value]
        return [run for _, run in found[:limit]]
