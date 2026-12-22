"""Global search over the `search_documents` index (`/api/search`).

One query serves every indexed kind. It matches on the full-text vector
(whole words, stemmed on the body, and a prefix form so a half-typed word
already matches) or on title trigrams (typos), ranks each kind on its own and
returns the top `limit` of each with the kind's total.

Runs are not indexed. A query that looks like a run id (eight or more hex
digits) is also looked up against `runs` by id range, which the primary key
serves.

Access follows the authz core. Workflows sit in projects through
their folder, so they are filtered by `list_scope("read:workspace")`. Agents,
skills and templates are shared workspace content: holding `read:workspace`
anywhere (which the route row already demands) is enough. Runs are filtered by
`list_scope("read:runs")` through their workflow's folder.

More kinds come later (knowledge bases, personas, credentials, models,
model collections, assets, eval suites, policies). Each kind names the
permission that shows it at all (`SearchKind.permission`): assets need
`read:assets`, the rest `read:workspace`. When the query is not a run id,
the run group holds the newest runs of the workflows that matched. Live
details (a workflow's last five runs and seven-day run counts, a knowledge
base's document count, an eval suite's last score) are read for the returned
hits only, in one query per kind, and merged into `meta`; they are never
stored in the index.

Recents (server-side): `POST /api/search/recent` records that the member
opened something, `GET /api/search/recent` lists their newest opens, read
through the same access rules, so a lost grant hides an old recent too.
"""

import html
import re
import time
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.auth.authz import Authz, AuthzDep, ListScope
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.sql_like import like_escape
from tamtree_server.db.tenant import tenant_tx as _tx
from tamtree_server.knowledge.search_index import SEARCH_KINDS
from tamtree_server.system_flows.runs import visible_runs_sql
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = [
    "RUN_KIND",
    "RecentHit",
    "SearchGroup",
    "SearchHit",
    "SearchResults",
    "list_recent",
    "record_open",
    "run_search",
    "search_router",
]

search_router = APIRouter(prefix="/api/search", dependencies=[Depends(require_workspace)])

RUN_KIND = "run"
MAX_QUERY = 200
MAX_LIMIT = 20
#: Deep pages of a fuzzy search are noise; this keeps the window function cheap.
MAX_OFFSET = 1000

# A one-letter typo in a seven-letter word scores 0.57 ("invoce" vs
# "Invoice"); the extension's default of 0.6 would miss it.
_WORD_SIMILARITY_THRESHOLD = 0.5

# ts_headline marks matches with these; the body is HTML-escaped afterwards and
# only then are they turned into <mark>, so no other markup can reach the page.
_START, _STOP = "\x02", "\x03"

_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_RUN_PREFIX = re.compile(r"^[0-9a-f]{8,32}$")

# The order groups are returned in (the palette's order); runs after workflows.
_GROUP_ORDER = (
    "flow",
    "agent",
    RUN_KIND,
    "skill",
    "knowledge",
    "template",
    "persona",
    "model",
    "model_collection",
    "credential",
    "asset",
    "eval",
    "policy",
)

#: A run of a matching workflow ranks below the workflow itself.
_RELATED_RUN_SCORE = 0.5


class SearchHit(BaseModel):
    kind: str
    id: str
    title: str
    subtitle: str | None
    #: `ts_headline` of the body, HTML-escaped, with `<mark>` as the only tag.
    snippet_html: str | None
    url: str
    meta: dict[str, Any]
    score: float


class SearchGroup(BaseModel):
    kind: str
    label: str
    total: int
    items: list[SearchHit]


class SearchResults(BaseModel):
    groups: list[SearchGroup]
    took_ms: int


def _prefix_tsquery(q: str) -> str | None:
    """`invo tri` -> `invo:* & tri:*`. Tokens are letters and digits only, so nothing the
    user typed can reach `to_tsquery`'s own syntax."""
    tokens = _TOKEN.findall(q.lower())
    if not tokens:
        return None
    return " & ".join(f"{token}:*" for token in tokens[:8])


def _run_prefix(q: str) -> str | None:
    compact = q.strip().lower().replace("-", "")
    return compact if _RUN_PREFIX.match(compact) else None


def _snippet(raw: str | None) -> str | None:
    if not raw or _START not in raw:
        return None
    escaped = html.escape(" ".join(raw.split()), quote=True)
    return escaped.replace(_START, "<mark>").replace(_STOP, "</mark>")


def _scope_clause(scope: ListScope, column: str, name: str) -> tuple[str, dict[str, Any]]:
    """SQL restricting `column` (a project id) to what `scope` allows."""
    if scope.all:
        return "TRUE", {}
    if not scope.project_ids:
        return "FALSE", {}
    return f"{column} = ANY(CAST(:{name} AS uuid[]))", {name: list(scope.project_ids)}


_DOCUMENTS_SQL = (
    "WITH p AS ("
    "   SELECT websearch_to_tsquery('simple', :q) || websearch_to_tsquery('english', :q) AS full_q,"
    "          CASE WHEN CAST(:prefix AS text) IS NULL THEN NULL"
    "               ELSE to_tsquery('simple', :prefix) END AS prefix_q"
    " ), hits AS ("
    "   SELECT d.kind, d.entity_id, d.title, d.subtitle, d.url, d.meta, d.body, d.updated_at,"
    "          (CASE WHEN lower(d.title) = lower(:q) THEN 2 ELSE 0 END"
    "           + CASE WHEN d.title ILIKE :starts ESCAPE '\\' THEN 1 ELSE 0 END"
    "           + word_similarity(:q, d.title)"
    "           + ts_rank_cd(d.tsv, coalesce(nullif(p.full_q, ''::tsquery), p.prefix_q), 32)"
    "           + CASE WHEN p.prefix_q IS NOT NULL AND d.tsv @@ p.prefix_q THEN 0.1 ELSE 0 END"
    "          )::float8 AS score,"
    "          p.full_q"
    "     FROM search_documents d"
    "     LEFT JOIN folders fo ON fo.id = d.folder_id"
    "    CROSS JOIN p"
    "    WHERE d.workspace_id = CAST(:ws AS uuid)"
    "      AND d.kind = ANY(CAST(:kinds AS text[]))"
    "      AND (d.tsv @@ p.full_q"
    "           OR (p.prefix_q IS NOT NULL AND d.tsv @@ p.prefix_q)"
    "           OR :q <% d.title)"
    "      AND (d.kind <> 'flow' OR {flow_scope})"
    "      AND (d.kind <> 'flow' OR NOT EXISTS ("
    "           SELECT 1 FROM flows af WHERE af.id::text = d.entity_id AND af.owner_kind IS NOT"
    " NULL))"
    " ), ranked AS ("
    "   SELECT h.*,"
    "          row_number() OVER (PARTITION BY kind ORDER BY score DESC, updated_at DESC,"
    " entity_id)"
    "            AS rn,"
    "          count(*) OVER (PARTITION BY kind) AS total"
    "     FROM hits h"
    " )"
    " SELECT kind, entity_id, title, subtitle, url, meta, score, total,"
    "        CASE WHEN body IS NULL OR full_q = ''::tsquery THEN NULL"
    "             ELSE ts_headline('english', translate(body, chr(2) || chr(3), ''), full_q,"
    "                              'StartSel=' || chr(2) || ', StopSel=' || chr(3)"
    "                              || ', MaxWords=24, MinWords=8, MaxFragments=1') END AS headline"
    "   FROM ranked"
    "  WHERE rn > :offset AND rn <= :offset + :limit"
    "  ORDER BY kind, rn"
)

_RUN_COLUMNS = (
    "r.id::text AS id, r.status::text AS status, r.trigger_type::text AS trigger_type,"
    " r.started_at, r.completed_at, r.created_at, r.total_cost_usd,"
    " split_part(r.error->>'message', E'\n', 1) AS error,"
    " f.id::text AS flow_id,"
    " CASE WHEN f.owner_kind IS NULL THEN f.name ELSE 'Ask' END AS flow_name"
)

_RUNS_SQL = (
    "SELECT {columns},"
    "        count(*) OVER () AS total"
    "   FROM runs r"
    "   JOIN flows f ON f.id = r.flow_id"
    "   LEFT JOIN folders fo ON fo.id = f.folder_id"
    "  WHERE r.workspace_id = CAST(:ws AS uuid)"
    "    AND r.id BETWEEN CAST(:lo AS uuid) AND CAST(:hi AS uuid)"
    "    AND {run_scope}"
    "  ORDER BY r.created_at DESC"
    "  LIMIT :limit OFFSET :offset"
)

# The newest runs of the workflows that matched (runs are not indexed).
_RELATED_RUNS_SQL = (
    "SELECT {columns},"
    "        count(*) OVER () AS total"
    "   FROM runs r"
    "   JOIN flows f ON f.id = r.flow_id"
    "   LEFT JOIN folders fo ON fo.id = f.folder_id"
    "  WHERE r.workspace_id = CAST(:ws AS uuid)"
    "    AND r.flow_id = ANY(CAST(:flows AS uuid[]))"
    "    AND {run_scope}"
    "  ORDER BY r.created_at DESC"
    "  LIMIT :limit OFFSET :offset"
)


async def _documents(
    conn: AsyncConnection, authz: Authz, q: str, kinds: list[str], limit: int, offset: int = 0
) -> list[SearchGroup]:
    kinds = _allowed(authz, kinds)
    if not kinds:
        return []
    flow_scope, params = _scope_clause(
        authz.list_scope("read:workspace"), "fo.project_id", "flow_projects"
    )
    await conn.execute(
        text(f"SET LOCAL pg_trgm.word_similarity_threshold = {_WORD_SIMILARITY_THRESHOLD}")
    )
    rows = await conn.execute(
        text(_DOCUMENTS_SQL.format(flow_scope=flow_scope)),
        {
            "ws": authz.ctx.workspace_id,
            "q": q,
            "prefix": _prefix_tsquery(q),
            "starts": like_escape(q) + "%",
            "kinds": kinds,
            "limit": limit,
            "offset": offset,
            **params,
        },
    )
    groups: dict[str, SearchGroup] = {}
    for row in rows:
        kind = SEARCH_KINDS[row.kind]
        group = groups.get(row.kind)
        if group is None:
            group = groups[row.kind] = SearchGroup(
                kind=row.kind, label=kind.plural, total=int(row.total), items=[]
            )
        group.items.append(
            SearchHit(
                kind=row.kind,
                id=row.entity_id,
                title=row.title,
                subtitle=row.subtitle,
                snippet_html=_snippet(row.headline),
                url=row.url,
                meta=dict(row.meta or {}),
                score=round(float(row.score), 4),
            )
        )
    return list(groups.values())


def _run_hit(row: Any, score: float) -> SearchHit:
    duration_ms = (
        int((row.completed_at - row.started_at).total_seconds() * 1000)
        if row.started_at and row.completed_at
        else None
    )
    return SearchHit(
        kind=RUN_KIND,
        id=row.id,
        title=f"{row.flow_name} · run {row.id[:8]}",
        subtitle=row.status,
        snippet_html=None,
        url=f"/runs/{row.id}",
        meta={
            "status": row.status,
            "trigger": row.trigger_type,
            "flow_id": row.flow_id,
            "flow_name": row.flow_name,
            "created_at": row.created_at.isoformat(),
            "started_at": row.started_at.isoformat() if row.started_at else None,
            "duration_ms": duration_ms,
            "cost_usd": float(row.total_cost_usd),
            "error": row.error or None,
        },
        score=score,
    )


async def _runs(
    conn: AsyncConnection,
    authz: Authz,
    q: str,
    limit: int,
    flow_ids: list[str],
    offset: int = 0,
) -> SearchGroup | None:
    """Runs whose id starts with the query or, failing that, the newest runs of
    the workflows that matched (`flow_ids`, already filtered to what the
    caller can see)."""
    if not authz.can("read:runs"):
        return None
    prefix = _run_prefix(q)
    run_scope, params = _scope_clause(
        authz.list_scope("read:runs"), "fo.project_id", "run_projects"
    )
    mine, mine_params = visible_runs_sql(authz, "r.flow_id")
    run_scope, params = f"({run_scope}) AND {mine}", params | mine_params
    args: dict[str, Any] = {
        "ws": authz.ctx.workspace_id,
        "limit": limit,
        "offset": offset,
        **params,
    }
    if prefix is not None:
        sql = _RUNS_SQL.format(columns=_RUN_COLUMNS, run_scope=run_scope)
        args |= {"lo": prefix.ljust(32, "0"), "hi": prefix.ljust(32, "f")}
        # An id match is what the user meant: above any text match.
        score = 3.0
    elif flow_ids:
        sql = _RELATED_RUNS_SQL.format(columns=_RUN_COLUMNS, run_scope=run_scope)
        args["flows"] = flow_ids
        score = _RELATED_RUN_SCORE
    else:
        return None
    rows = (await conn.execute(text(sql), args)).all()
    if not rows:
        return None
    return SearchGroup(
        kind=RUN_KIND,
        label="Runs",
        total=int(rows[0].total),
        items=[_run_hit(row, score) for row in rows],
    )


# -- live details: read for the returned hits only, never stored -------------------

_FLOW_LIVE_SQL = (
    "SELECT f.id::text AS id,"
    "        (SELECT coalesce(jsonb_agg(jsonb_build_object("
    "                  'id', lr.id::text, 'status', lr.status::text, 'at', lr.created_at)"
    "                  ORDER BY lr.created_at DESC), '[]'::jsonb)"
    "           FROM (SELECT id, status, created_at FROM runs"
    "                  WHERE workspace_id = CAST(:ws AS uuid) AND flow_id = f.id"
    "                  ORDER BY created_at DESC LIMIT 5) lr) AS last_runs,"
    "        ARRAY(SELECT count(r.id)::int"
    "                FROM generate_series(6, 0, -1) g"
    "                LEFT JOIN runs r"
    "                  ON r.workspace_id = CAST(:ws AS uuid) AND r.flow_id = f.id"
    "                 AND r.created_at >= date_trunc('day', now()) - g * interval '1 day'"
    "                 AND r.created_at <  date_trunc('day', now()) - (g - 1) * interval '1 day'"
    "               GROUP BY g ORDER BY g DESC) AS runs_7d"
    "   FROM flows f"
    "   LEFT JOIN folders fo ON fo.id = f.folder_id"
    "  WHERE f.workspace_id = CAST(:ws AS uuid)"
    "    AND f.id = ANY(CAST(:ids AS uuid[]))"
    "    AND {run_scope}"
)

_KNOWLEDGE_LIVE_SQL = (
    "SELECT k.id::text AS id, count(d.id)::int AS doc_count"
    "   FROM knowledge_bases k"
    "   LEFT JOIN kb_documents d ON d.kb_id = k.id AND d.parent_document_id IS NULL"
    "  WHERE k.workspace_id = CAST(:ws AS uuid) AND k.id = ANY(CAST(:ids AS uuid[]))"
    "  GROUP BY k.id"
)

_EVAL_LIVE_SQL = (
    "SELECT s.id::text AS id, lr.score AS last_score, lr.status AS last_status,"
    "        lr.created_at AS last_run_at"
    "   FROM eval_suites s"
    "   LEFT JOIN LATERAL ("
    "     SELECT score, status, created_at FROM eval_runs"
    "      WHERE workspace_id = CAST(:ws AS uuid) AND suite_id = s.id"
    "      ORDER BY created_at DESC LIMIT 1) lr ON TRUE"
    "  WHERE s.workspace_id = CAST(:ws AS uuid) AND s.id = ANY(CAST(:ids AS uuid[]))"
)


def _jsonable(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


async def _live_details(conn: AsyncConnection, authz: Authz, groups: list[SearchGroup]) -> None:
    """Merge live details into the hits' `meta`, one query per kind present.
    Run history needs `read:runs` over the workflow's project; without it a
    workflow hit simply carries no run details."""
    by_kind = {g.kind: g for g in groups}
    ws = authz.ctx.workspace_id
    plans: list[tuple[str, str, dict[str, Any]]] = []
    if "flow" in by_kind and authz.can("read:runs"):
        scope, params = _scope_clause(authz.list_scope("read:runs"), "fo.project_id", "lp")
        plans.append(("flow", _FLOW_LIVE_SQL.format(run_scope=scope), params))
    if "knowledge" in by_kind:
        plans.append(("knowledge", _KNOWLEDGE_LIVE_SQL, {}))
    if "eval" in by_kind and authz.can("read:runs"):
        plans.append(("eval", _EVAL_LIVE_SQL, {}))
    for kind, sql, params in plans:
        group = by_kind[kind]
        ids = [hit.id for hit in group.items]
        rows = await conn.execute(text(sql), {"ws": ws, "ids": ids, **params})
        details = {
            row.id: {k: _jsonable(v) for k, v in row._mapping.items() if k != "id"} for row in rows
        }
        for hit in group.items:
            extra = details.get(hit.id)
            if extra:
                if kind == "flow":
                    runs = extra.get("last_runs") or []
                    extra["last_run"] = runs[0] if runs else None
                hit.meta.update({k: v for k, v in extra.items() if v is not None})


def _allowed(authz: Authz, kinds: list[str]) -> list[str]:
    """The indexed kinds among `kinds` the caller may see at all."""
    if not authz.can("read:workspace"):
        return []
    return [k for k in kinds if k in SEARCH_KINDS and authz.can(SEARCH_KINDS[k].permission)]


def _parse_kinds(raw: str | None) -> list[str]:
    known = [*SEARCH_KINDS, RUN_KIND]
    if raw is None or not raw.strip():
        return known
    kinds = [k.strip() for k in raw.split(",") if k.strip()]
    unknown = sorted(set(kinds) - set(known))
    if unknown:
        raise ApiError(422, "invalid_kinds", f"Unknown search kind(s): {', '.join(unknown)}")
    return list(dict.fromkeys(kinds))


async def run_search(
    conn: AsyncConnection,
    authz: Authz,
    q: str,
    kinds: list[str],
    limit: int,
    offset: int = 0,
) -> list[SearchGroup]:
    """The search itself, in the caller's workspace-scoped transaction.
    `offset` skips that many hits in each kind (the `/search` page's pages).
    Related runs follow the first page of matching workflows, whatever the
    offset, so paging the run group is stable."""
    q = " ".join(q.split())
    if not q:
        return []
    doc_kinds = [k for k in kinds if k in SEARCH_KINDS]
    groups = await _documents(conn, authz, q, doc_kinds, limit, offset)
    await _live_details(conn, authz, groups)
    if RUN_KIND in kinds:
        flow_ids = [hit.id for g in groups if g.kind == "flow" for hit in g.items]
        if offset or "flow" not in kinds:
            # The run group pages on its own; anchor it to the top workflows.
            top = await _documents(conn, authz, q, ["flow"], MAX_LIMIT)
            flow_ids = [hit.id for g in top for hit in g.items]
        runs = await _runs(conn, authz, q, limit, flow_ids, offset)
        if runs is not None:
            groups.append(runs)
    order = {kind: i for i, kind in enumerate(_GROUP_ORDER)}
    groups.sort(key=lambda g: order.get(g.kind, len(order)))
    return groups


@search_router.get("")
async def search(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    q: str = Query("", max_length=MAX_QUERY),
    kinds: str | None = Query(None, description="Comma-separated kinds; all when omitted."),
    limit: int = Query(5, ge=1, le=MAX_LIMIT, description="Hits per kind."),
    offset: int = Query(0, ge=0, le=MAX_OFFSET, description="Hits to skip in each kind."),
) -> SearchResults:
    started = time.perf_counter()
    wanted = _parse_kinds(kinds)
    async with _tx(deps.db, ctx.workspace_id) as conn:
        groups = await run_search(conn, authz, q, wanted, limit, offset)
    return SearchResults(groups=groups, took_ms=int((time.perf_counter() - started) * 1000))


# -- recents (server-side) ---------------------------------------------------

RECENT_KEEP = 30
RECENT_MAX = 20


class RecentOpen(BaseModel):
    kind: str
    id: str = Field(min_length=1, max_length=64)


class RecentHit(BaseModel):
    kind: str
    id: str
    title: str
    subtitle: str | None
    url: str
    meta: dict[str, Any]
    opened_at: datetime


class RecentItems(BaseModel):
    items: list[RecentHit]


_RECENT_DOCS_SQL = (
    "SELECT ri.kind, ri.entity_id, ri.opened_at, d.title, d.subtitle, d.url, d.meta"
    "   FROM recent_items ri"
    "   JOIN search_documents d"
    "     ON d.workspace_id = ri.workspace_id AND d.kind = ri.kind AND d.entity_id = ri.entity_id"
    "   LEFT JOIN folders fo ON fo.id = d.folder_id"
    "  WHERE ri.workspace_id = CAST(:ws AS uuid) AND ri.user_id = CAST(:user AS uuid)"
    "    AND ri.kind = ANY(CAST(:kinds AS text[]))"
    "    AND (d.kind <> 'flow' OR {flow_scope})"
    "    AND (d.kind <> 'flow' OR NOT EXISTS ("
    "         SELECT 1 FROM flows af WHERE af.id::text = d.entity_id AND af.owner_kind IS NOT"
    " NULL))"
    "  ORDER BY ri.opened_at DESC"
    "  LIMIT :limit"
)

# Run ids were checked to be uuids when recorded, so the cast is safe; it is
# done in a CTE of run rows only, so no other kind's id ever meets it.
_RECENT_RUNS_SQL = (
    "WITH mine AS ("
    "   SELECT CAST(entity_id AS uuid) AS run_id, opened_at"
    "     FROM recent_items"
    "    WHERE workspace_id = CAST(:ws AS uuid) AND user_id = CAST(:user AS uuid) AND kind = 'run'"
    " )"
    " SELECT r.id::text AS id, r.status::text AS status, mine.opened_at,"
    "        f.id::text AS flow_id, f.name AS flow_name"
    "   FROM mine"
    "   JOIN runs r ON r.id = mine.run_id AND r.workspace_id = CAST(:ws AS uuid)"
    "   JOIN flows f ON f.id = r.flow_id"
    "   LEFT JOIN folders fo ON fo.id = f.folder_id"
    "  WHERE {run_scope}"
    "  ORDER BY mine.opened_at DESC"
    "  LIMIT :limit"
)

_VISIBLE_DOC_SQL = (
    "SELECT 1 FROM search_documents d LEFT JOIN folders fo ON fo.id = d.folder_id"
    "  WHERE d.workspace_id = CAST(:ws AS uuid) AND d.kind = :kind AND d.entity_id = :id"
    "    AND (d.kind <> 'flow' OR {flow_scope})"
)

_VISIBLE_RUN_SQL = (
    "SELECT 1 FROM runs r JOIN flows f ON f.id = r.flow_id LEFT JOIN folders fo ON fo.id ="
    " f.folder_id"
    "  WHERE r.workspace_id = CAST(:ws AS uuid) AND r.id = CAST(:id AS uuid) AND {run_scope}"
)


def _member(ctx: WorkspaceContext) -> str:
    if not ctx.principal.startswith("user:"):
        raise ApiError(403, "forbidden", "Recent items belong to a signed-in member")
    return ctx.principal.removeprefix("user:")


def _uuid(value: str) -> str | None:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


async def _visible(conn: AsyncConnection, authz: Authz, kind: str, entity_id: str) -> bool:
    ws = authz.ctx.workspace_id
    if kind == RUN_KIND:
        if not authz.can("read:runs"):
            return False
        scope, params = _scope_clause(authz.list_scope("read:runs"), "fo.project_id", "p")
        mine, mine_params = visible_runs_sql(authz, "r.flow_id")
        scope, params = f"({scope}) AND {mine}", params | mine_params
        sql, args = _VISIBLE_RUN_SQL.format(run_scope=scope), {"ws": ws, "id": entity_id}
    else:
        if not _allowed(authz, [kind]):
            return False
        scope, params = _scope_clause(authz.list_scope("read:workspace"), "fo.project_id", "p")
        sql = _VISIBLE_DOC_SQL.format(flow_scope=scope)
        args = {"ws": ws, "kind": kind, "id": entity_id}
    return (await conn.scalar(text(sql), {**args, **params})) is not None


async def record_open(
    conn: AsyncConnection, authz: Authz, user_id: str, kind: str, raw_id: str
) -> None:
    """Remember that the member opened this; keep their newest `RECENT_KEEP`.
    Something they cannot see answers 404, as a direct read of it would."""
    if kind not in SEARCH_KINDS and kind != RUN_KIND:
        raise ApiError(422, "invalid_kinds", f"Unknown search kind: {kind}")
    entity_id = _uuid(raw_id) if kind == RUN_KIND else raw_id
    if entity_id is None or not await _visible(conn, authz, kind, entity_id):
        raise ApiError(404, "not_found", f"{kind} {raw_id} not found")
    params = {"ws": authz.ctx.workspace_id, "user": user_id, "kind": kind, "id": entity_id}
    await conn.execute(
        text(
            "INSERT INTO recent_items (workspace_id, user_id, kind, entity_id)"
            " VALUES (CAST(:ws AS uuid), CAST(:user AS uuid), :kind, :id)"
            " ON CONFLICT (workspace_id, user_id, kind, entity_id)"
            " DO UPDATE SET opened_at = now()"
        ),
        params,
    )
    await conn.execute(
        text(
            "DELETE FROM recent_items ri"
            " WHERE ri.workspace_id = CAST(:ws AS uuid) AND ri.user_id = CAST(:user AS uuid)"
            "   AND (ri.kind, ri.entity_id) NOT IN ("
            "     SELECT kind, entity_id FROM recent_items"
            "      WHERE workspace_id = CAST(:ws AS uuid) AND user_id = CAST(:user AS uuid)"
            "      ORDER BY opened_at DESC LIMIT :keep)"
        ),
        {"ws": authz.ctx.workspace_id, "user": user_id, "keep": RECENT_KEEP},
    )


async def list_recent(
    conn: AsyncConnection, authz: Authz, user_id: str, limit: int
) -> list[RecentHit]:
    """The member's recent opens, newest first, each still visible to them.
    Titles and links are read now, so renames show and deletions drop out."""
    ws = authz.ctx.workspace_id
    hits: list[RecentHit] = []
    kinds = _allowed(authz, list(SEARCH_KINDS))
    if kinds:
        scope, params = _scope_clause(authz.list_scope("read:workspace"), "fo.project_id", "p")
        rows = await conn.execute(
            text(_RECENT_DOCS_SQL.format(flow_scope=scope)),
            {"ws": ws, "user": user_id, "kinds": kinds, "limit": limit, **params},
        )
        hits += [
            RecentHit(
                kind=row.kind,
                id=row.entity_id,
                title=row.title,
                subtitle=row.subtitle,
                url=row.url,
                meta=dict(row.meta or {}),
                opened_at=row.opened_at,
            )
            for row in rows
        ]
    if authz.can("read:runs"):
        scope, params = _scope_clause(authz.list_scope("read:runs"), "fo.project_id", "p")
        rows = await conn.execute(
            text(_RECENT_RUNS_SQL.format(run_scope=scope)),
            {"ws": ws, "user": user_id, "limit": limit, **params},
        )
        hits += [
            RecentHit(
                kind=RUN_KIND,
                id=row.id,
                title=f"{row.flow_name} · run {row.id[:8]}",
                subtitle=row.status,
                url=f"/runs/{row.id}",
                meta={"status": row.status, "flow_id": row.flow_id},
                opened_at=row.opened_at,
            )
            for row in rows
        ]
    hits.sort(key=lambda hit: hit.opened_at, reverse=True)
    return hits[:limit]


@search_router.get("/recent")
async def get_recent(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    limit: int = Query(10, ge=1, le=RECENT_MAX),
) -> RecentItems:
    user_id = _member(ctx)
    async with _tx(deps.db, ctx.workspace_id) as conn:
        return RecentItems(items=await list_recent(conn, authz, user_id, limit))


@search_router.post("/recent", status_code=204)
async def post_recent(
    body: RecentOpen, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> Response:
    user_id = _member(ctx)
    async with _tx(deps.db, ctx.workspace_id) as conn:
        await record_open(conn, authz, user_id, body.kind, body.id)
    return Response(status_code=204)
