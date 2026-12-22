"""Skills CRUD (`/api/skills`) — versioned SKILL.md modules with scan."""

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_ai.skills.markdown import SkillMarkdownError, parse_skill_markdown
from tamtree_ai.skills.scan import ScanResult, scan_skill_markdown
from tamtree_kernel.git_auth import (
    GIT_CREDENTIAL_TYPE,
    credential_host_allowed,
    credential_host_entries,
    url_carries_userinfo,
)
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.versioning import lock_parent, next_version
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.skills.gen_gateway import (
    SkillGenerateIn,
    SkillGenerateOut,
    SkillGenerator,
    SkillRefineIn,
    SkillRefineOut,
)
from tamtree_server.skills.provenance import (
    CLIENT_SOURCE_KINDS,
    SourceKind,
    frontmatter_version,
    redact_repo_url,
    relative_from_source_ref,
    repo_directory,
    upsert_source_ref,
)
from tamtree_server.skills.upstream import (
    UPSTREAM_CHECK_TTL_HOURS,
    UpstreamError,
    ls_remote,
)
from tamtree_server.skills.upstream import redact as redact_upstream
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["skills_router"]

skills_router = APIRouter(prefix="/api/skills", dependencies=[Depends(require_workspace)])


class ScanFindingOut(BaseModel):
    rule: str
    detail: str
    #: `block` | `warn` | `info`. Defaults to `block` so findings stored
    #: before the severity tier existed read as what they were — they did
    #: quarantine. Only `block` affects `scan_status`.
    severity: str = "block"


class SkillCreate(BaseModel):
    content_md: str
    #: Where this content came from, for the provenance line in the UI.
    #: Only the client-declarable kinds — `git` and `template` are server-set,
    #: so a client can never forge a "from Git" trust cue (422 if it tries).
    origin: str = "inline"


class SkillUpdate(BaseModel):
    content_md: str


class SkillSourceOut(BaseModel):
    """Where a skill came from. Absent on skills created before
    `skill_source_refs` existed, which the client renders as inline."""

    kind: str
    repo_url: str | None = None
    repo_ref: str | None = None
    repo_path: str | None = None
    upstream_state: str = "unknown"
    last_checked_at: datetime | None = None
    #: Whether a stored credential was bound at import. The id itself is
    #: not returned: it answers no question the UI has, and the *name* is what a
    #: reader recognises.
    credential_bound: bool = False
    #: That credential's name — never its secret, never a masked secret. `None`
    #: while `credential_bound` is true means it has since been deleted, which
    #: is the state every later fetch 422s on and the one worth showing: the fix
    #: is a re-import (there is no attach-to-existing endpoint, by decision).
    #:
    #: Read through the same workspace-scoped transaction as the skill, so RLS
    #: on `credentials` fences it — a row from another workspace cannot resolve
    #: to a name here even if a `credential_id` somehow named one.
    credential_name: str | None = None


class SkillOut(BaseModel):
    id: str
    name: str
    description: str
    content_md: str
    version: int
    skill_version_id: str
    scan_status: str
    scan_findings: list[ScanFindingOut]
    created_at: datetime
    updated_at: datetime
    #: Agents *currently* using this skill: their published version pins one of
    #: its versions. Historical agent versions are excluded deliberately — the
    #: number is there to answer "what breaks if I change this", and a pin on a
    #: version nobody runs breaks nothing.
    #:
    #: issues-manual #6: this is agents only. A crew member's inline skill
    #: reference lives in its flow's JSON definition (`params.members[].skills`),
    #: not `agent_skills`, so it is not counted here — the frontend labels this
    #: "published agents" rather than implying full-system usage (`skill-card.ts`
    #: `attachmentLabel`).
    attached_agents: int = 0
    source: SkillSourceOut | None = None


class SkillPage(BaseModel):
    items: list[SkillOut]


class SkillVersionOut(BaseModel):
    version: int
    skill_version_id: str
    description: str
    scan_status: str
    created_at: datetime
    is_active: bool


class SkillVersionPage(BaseModel):
    items: list[SkillVersionOut]


class SkillVersionDetailOut(SkillVersionOut):
    content_md: str
    scan_findings: list[ScanFindingOut]


class SkillRow(Protocol):
    id: object
    name: str
    description: str
    content_md: str
    version: int
    skill_version_id: str
    scan_status: str
    scan_findings: object
    created_at: datetime
    updated_at: datetime
    attached_agents: int
    source_kind: str | None
    repo_url: str | None
    repo_ref: str | None
    repo_path: str | None
    upstream_state: str | None
    last_checked_at: datetime | None
    credential_id: str | None
    credential_name: str | None


def _parse_findings(raw: object) -> list[ScanFindingOut]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parsed: Any = json.loads(raw)
    elif isinstance(raw, list):
        parsed = raw
    else:
        return []
    findings: list[ScanFindingOut] = []
    for item in parsed:
        if isinstance(item, Mapping):
            findings.append(
                ScanFindingOut(
                    rule=str(item["rule"]),
                    detail=str(item["detail"]),
                    severity=str(item.get("severity") or "block"),
                )
            )
    return findings


def _skill_out(row: SkillRow) -> SkillOut:
    source = (
        SkillSourceOut(
            kind=str(row.source_kind),
            repo_url=row.repo_url,
            repo_ref=row.repo_ref,
            repo_path=row.repo_path,
            upstream_state=str(row.upstream_state or "unknown"),
            last_checked_at=row.last_checked_at,
            credential_bound=row.credential_id is not None,
            credential_name=row.credential_name,
        )
        if row.source_kind
        else None
    )
    return SkillOut(
        id=str(row.id),
        name=str(row.name),
        description=str(row.description or ""),
        content_md=str(row.content_md or ""),
        version=int(row.version),
        skill_version_id=str(row.skill_version_id or ""),
        scan_status=str(row.scan_status or "pending"),
        scan_findings=_parse_findings(row.scan_findings),
        created_at=row.created_at,
        updated_at=row.updated_at,
        attached_agents=int(row.attached_agents or 0),
        source=source,
    )


# Agents whose *published* version pins any version of a skill, counted once per
# skill in one grouped pass — the list endpoint renders this for every row, and
# a per-row query would be an N+1 on the page that lists everything.
_ATTACHED_AGENTS_SQL = (
    "SELECT sv.skill_id AS skill_id, COUNT(DISTINCT a.id) AS attached_agents"
    " FROM agent_skills link"
    " JOIN skill_versions sv ON sv.id = link.skill_version_id"
    " JOIN agent_versions av ON av.id = link.agent_version_id"
    " JOIN agents a ON a.active_version_id = av.id"
    " GROUP BY sv.skill_id"
)

# The one shape every endpoint returns a skill in. Kept as a single fragment
# because create, update, import and restore all hand back a `SkillOut` and four
# hand-written copies of the same select is how the responses drift apart.
_SKILL_SELECT = (
    "SELECT s.id, s.name, s.created_at, s.updated_at,"
    " COALESCE(v.id::text, '') AS skill_version_id,"
    " COALESCE(v.content_md, '') AS content_md,"
    " COALESCE(v.description, '') AS description,"
    " COALESCE(v.version, 0) AS version,"
    " COALESCE(v.scan_status::text, 'pending') AS scan_status,"
    " COALESCE(v.scan_findings, '[]'::jsonb) AS scan_findings,"
    " COALESCE(att.attached_agents, 0) AS attached_agents,"
    " r.kind::text AS source_kind, r.repo_url, r.repo_ref, r.repo_path,"
    " r.upstream_state::text AS upstream_state, r.last_checked_at,"
    " r.credential_id::text AS credential_id, cred.name AS credential_name"
    " FROM skills s"
    " LEFT JOIN skill_versions v ON v.id = s.active_version_id"
    " LEFT JOIN skill_source_refs r ON r.skill_id = s.id"
    # LEFT, and no FK behind it (0088): a force-deleted credential leaves the
    # binding pointing at nothing, and the skill still has to render. That is
    # the row `credential_bound && !credential_name` is for.
    " LEFT JOIN credentials cred ON cred.id = r.credential_id"
    f" LEFT JOIN ({_ATTACHED_AGENTS_SQL}) att ON att.skill_id = s.id"
)


async def _fetch_skill(conn: AsyncConnection, skill_id: str) -> SkillRow | None:
    row = (await conn.execute(text(f"{_SKILL_SELECT} WHERE s.id = :id"), {"id": skill_id})).first()
    return cast(SkillRow, row) if row is not None else None


async def _attached_agent_count(conn: AsyncConnection, skill_id: str) -> int:
    return int(
        (
            await conn.execute(
                text(
                    f"SELECT COALESCE((SELECT attached_agents FROM ({_ATTACHED_AGENTS_SQL}) att"
                    " WHERE att.skill_id = :id), 0)"
                ),
                {"id": skill_id},
            )
        ).scalar_one()
    )


def _parse_and_scan(content_md: str) -> tuple[Any, ScanResult]:
    try:
        parsed = parse_skill_markdown(content_md)
    except SkillMarkdownError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    scan = scan_skill_markdown(content_md)
    return parsed, scan


async def _dispatch_skill_scan(deps: V1Deps, workspace_id: str, skill_version_id: str) -> None:
    """Fire `SkillScanWorkflow` on tamtree-system. The inline scan on
    create/edit sets an interim verdict; this upgrades it asynchronously with
    the injection heuristic and can flip the version to quarantined. Best-effort:
    a dev/test boot without the system client leaves the interim verdict."""
    if deps.temporal_system is None:
        return
    from tamtree_engine import TQ_DEFAULT, SkillScanInput
    from tamtree_engine.workflows.jobs import SkillScanWorkflow

    await deps.temporal_system.start_workflow(
        SkillScanWorkflow.run,
        SkillScanInput(workspace_id=workspace_id, skill_version_id=skill_version_id),
        id=f"skill-scan-{skill_version_id}-{uuid7()}",
        task_queue=TQ_DEFAULT,
    )


# -- draft generation ---------------------------------------------------
#
# Both routes are stateless: nothing here writes a `skills` or
# `skill_versions` row. What they return is text in the user's editor, and it
# becomes a skill only through `POST`/`PATCH` — which scans it like anything
# else. They live in this file, next to the funnel, so that "generated content
# is not privileged content" is visible rather than asserted.


@skills_router.post("/generate")
async def generate_skill(
    body: SkillGenerateIn, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> SkillGenerateOut:
    """Draft a SKILL.md from a sentence or two. Persists nothing.

    `request` is here for the spend gates — budget (402) and the per-workspace
    rate cap (429), whose limiter hangs off `app.state`."""
    return await SkillGenerator(deps, request=request).generate(ctx.workspace_id, body)


@skills_router.post("/refine")
async def refine_skill(
    body: SkillRefineIn, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> SkillRefineOut:
    """Revise a draft through one chat turn. Stateless — the client holds the
    transcript, so there is no conversation to leak, expire or migrate."""
    return await SkillGenerator(deps, request=request).refine(ctx.workspace_id, body)


@skills_router.get("")
async def list_skills(ctx: WorkspaceDep, deps: DepsDep) -> SkillPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (await conn.execute(text(f"{_SKILL_SELECT} ORDER BY s.name"))).all()
    return SkillPage(items=[_skill_out(cast(SkillRow, row)) for row in rows])


@skills_router.post("", status_code=201)
async def create_skill(body: SkillCreate, ctx: WorkspaceDep, deps: DepsDep) -> SkillOut:
    parsed, scan = _parse_and_scan(body.content_md)
    if body.origin not in CLIENT_SOURCE_KINDS:
        allowed = ", ".join(CLIENT_SOURCE_KINDS)
        raise ApiError(
            422,
            "validation_error",
            f"origin must be one of {allowed} — 'git' and 'template' are set by the server",
        )
    origin: SourceKind = body.origin
    skill_id = str(uuid7())
    version_id = str(uuid7())
    findings_json = json.dumps([finding.model_dump() for finding in scan.findings])
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :workspace_id, :name)"),
            {"id": skill_id, "workspace_id": ctx.workspace_id, "name": parsed.name},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions"
                " (id, workspace_id, skill_id, version, content_md, description,"
                " scan_status, scan_findings)"
                " VALUES (:id, :workspace_id, :skill_id, 1, :content_md, :description,"
                " :scan_status, CAST(:scan_findings AS jsonb))"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "skill_id": skill_id,
                "content_md": body.content_md,
                "description": parsed.description,
                "scan_status": scan.status,
                "scan_findings": findings_json,
            },
        )
        await conn.execute(
            text(
                "UPDATE skills SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": skill_id},
        )
        await upsert_source_ref(conn, ctx.workspace_id, skill_id, kind=origin)
        row = await _fetch_skill(conn, skill_id)
    if row is None:
        raise ApiError(500, "internal", "skill create failed")
    await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    return _skill_out(row)


class SkillImportBody(BaseModel):
    source: str  # a `tamtree.skill_sources` kind, e.g. "git"
    config: dict[str, Any] = {}
    #: The stored credential to authenticate a private repository with — an id,
    #: never a secret. Resolved server-side at every fetch and bound to the
    #: source ref so later update checks can resolve it again. `str` rather than
    #: `UUID` on purpose: a malformed id should 422 from resolve-or-422 with a
    #: message naming the credential, not from a Pydantic parse error.
    credential_id: str = Field(default="", max_length=100)


async def _resolve_skill_credential(
    deps: V1Deps,
    workspace_id: str,
    credential_id: str | None,
    *,
    repo_url: str,
    bound: bool = False,
) -> dict[str, str] | None:
    """The stored secret behind a binding, or None for a public repository.

    Modelled on `extensions_api._resolve_probe_credential`. Workspace-scoped by
    construction: `host.credential` will not return another workspace's row, so
    a cross-workspace id lands on the same 422 as an unknown one — a private
    repository is not a way to probe which credentials another tenant has.

    The return value is the secret itself. It goes into the config handed to the
    source and nowhere else — never a log line, never a column, never a
    response.

    **Every path that turns a `credential_id` into plaintext must come through
    here**, including the refetch — this is where the host check lives, and a
    second resolver would be a second way around it.

    `bound` says the id came off the skill's row rather than out of a request
    body, which changes only what a failure reads like. At import the user typed
    the id and naming it back is the useful thing; on a refetch the id is one
    they have never seen, and what they need to know is that the credential this
    skill was imported with is gone — the delete-guard's `force` path, or a
    provider that lost the row. There is no endpoint to re-attach one, so the
    message says re-import, which is the documented fix."""
    if not credential_id:
        return None
    host = deps.registry.host
    if host is None:
        raise ApiError(500, "internal", "this instance cannot resolve credentials")
    # Checked before the secret is fetched, not before it is sent: a refusal
    # should not have decrypted anything. `git clone` never passes
    # `SafeHttpClient`, so this is the only thing standing between an
    # editor-supplied URL and a workspace secret (finding 1).
    allowed = Settings().skill_credential_hosts_effective()
    if not credential_host_allowed(repo_url, allowed):
        raise ApiError(
            422,
            "validation_error",
            f"{redact_repo_url(repo_url) or 'this repository'} is not on the list of hosts "
            "allowed to receive a stored credential "
            # The normalised entries, not the raw setting: an entry the check can
            # never match must not be quoted back as one that works
            # (finding 2).
            f"({', '.join(credential_host_entries(allowed))}) — import it without a "
            # Not split so the variable name starts a string literal of its own:
            # `gen_docs_reference` reads a quoted `"TAMTREE_*"` as this module
            # reading the environment, which it does not — that is `Settings`.
            "credential, or ask an operator to add the host to TAMTREE_SKILL_CREDENTIAL_HOSTS",
        )
    try:
        # Shape-checked here rather than left to the provider: the envelope
        # provider's `WHERE id = :id` is a uuid comparison and a malformed id
        # reaches it as a driver-level DataError — a 500 about SQL for what is a
        # user typing the wrong thing. Requiring a uuid costs nothing a caller
        # could want, because `skill_source_refs.credential_id` is itself uuid:
        # an id that is not one could never be bound to a skill anyway.
        uuid.UUID(credential_id)
    except ValueError as error:
        raise ApiError(
            422, "validation_error", f"credential {credential_id!r} is not a credential id"
        ) from error
    await _require_git_credential_type(deps, workspace_id, credential_id, bound=bound)
    try:
        return await host.credential(workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(
            422,
            "validation_error",
            (
                "the credential this skill was imported with no longer exists — "
                "it was deleted. Re-import the skill with a current one"
                if bound
                else f"credential {credential_id!r} not found"
            ),
        ) from error


async def _require_git_credential_type(
    deps: V1Deps, workspace_id: str, credential_id: str, *, bound: bool
) -> None:
    """Refuse anything but a `basic_auth` credential, before it is decrypted.

    `git_auth_env` builds a `basic_auth` header and only that, and it is handed
    a bare `{username, password}` dict with no type on it — so a credential of
    *any* type carrying those two fields authenticates a git remote with them.
    `postgres` is the one that matters: it has `username` and `password` too, so
    without this an editor could bind a database credential to a skill import
    and have its plaintext password sent to a repository host as
    `Authorization: Basic`. Under the default allowlist the recipient is GitHub
    and cannot show them the header; under `TAMTREE_SKILL_CREDENTIAL_HOSTS=*` or
    a self-hosted entry the recipient is whoever they like. That is credential
    exfiltration by a workspace editor, and the credentials API exists to
    prevent exactly it — it is a write-only store (finding 1).

    `SkillImportDialog` already offers only `basic_auth`, which is the right UI
    and the wrong boundary: the picker is a convenience, `credential_id` is an
    API field, and a filter that lives only in the client filters only clients.

    The type comes from the `credentials` row rather than from the provider,
    because `CredentialProvider.get` returns the secret and no metadata. A
    credential with no row cannot be type-checked and is refused rather than
    trusted — it is also not selectable, since `/v1/credentials` lists that same
    table. FORCE RLS on `credentials` fences the lookup, so another workspace's
    row reads as absent here exactly as it does everywhere else."""
    async with _tx(deps, workspace_id) as conn:
        credential_type = (
            await conn.execute(
                text("SELECT type FROM credentials WHERE id = :id"), {"id": credential_id}
            )
        ).scalar_one_or_none()
    if credential_type == GIT_CREDENTIAL_TYPE:
        return
    if credential_type is None:
        raise ApiError(
            422,
            "validation_error",
            (
                "the credential this skill was imported with no longer exists — "
                "it was deleted. Re-import the skill with a current one"
                if bound
                else f"credential {credential_id!r} not found"
            ),
        )
    raise ApiError(
        422,
        "validation_error",
        f"a {str(credential_type)!r} credential cannot authenticate a git repository — "
        f"git over https is basic auth, so bind a {GIT_CREDENTIAL_TYPE!r} credential "
        "with a personal access token as the password",
    )


class SkillImportOut(BaseModel):
    created: list[str]
    updated: list[str]
    items: list[SkillOut]


@skills_router.post("/import-source", status_code=201)
async def import_skills_from_source(
    body: SkillImportBody, ctx: WorkspaceDep, deps: DepsDep
) -> SkillImportOut:
    """Import skills through a `SkillSource` (v1 ships `git`).

    The source only fetches; every document takes the exact create/edit path —
    frontmatter parse, inline scan verdict, async `SkillScanWorkflow` dispatch —
    so fetched skills land in quarantine until scanned (the source
    cannot bypass it). Upserts by frontmatter name: a re-import of the same
    repo lands as new versions, never duplicates."""
    sources = deps.registry.skill_sources()
    source = sources.get(body.source)
    if source is None:
        known = ", ".join(sorted(sources)) or "none installed"
        raise ApiError(
            422, "unknown_skill_source", f"no skill source {body.source!r} (available: {known})"
        )
    requested_url = str(body.config.get("url") or "")
    # Until this release there was nowhere else to put a token, so a URL
    # carrying one was accepted and half-honoured: it worked once, was stored
    # redacted, and every later fetch went out anonymous. There is a field for it
    # now, so the URL form is refused rather than silently degraded — and the
    # message has to name the field, because "remove your credentials" without
    # "put them here instead" is advice nobody can follow.
    if url_carries_userinfo(requested_url):
        raise ApiError(
            422,
            "validation_error",
            f"{redact_repo_url(requested_url)} carries a credential in the URL itself. "
            "Remove the part before the '@' and select a stored credential instead "
            "(the credential_id field): a URL like that puts the secret in git's "
            "command line, which is world-readable, and is stored redacted — so "
            "every later update check would fail with no way to tell you why",
        )
    is_git = body.source == "git"
    # Only `git` has somewhere to keep a binding: `upsert_source_ref` below runs
    # for git alone, so a `credential_id` sent with any other source used to be
    # resolved, decrypted, injected into that source's config — and then dropped
    # on the floor, uncounted by the delete-guard and invisible on the skill. A
    # secret handed to a plugin that was never asked to receive one, in exchange
    # for a binding that does not exist. Refused rather than half-honoured, the
    # same call made one check above.
    if body.credential_id and not is_git:
        raise ApiError(
            422,
            "validation_error",
            f"a credential cannot be bound to the {body.source!r} skill source — only "
            "git imports authenticate with one. Remove credential_id, or import from git",
        )
    # Resolved before the fetch so an unknown or cross-workspace binding is a
    # 422 about the credential rather than a clone that fails for a reason the
    # user cannot act on.
    credential = await _resolve_skill_credential(
        deps, ctx.workspace_id, body.credential_id, repo_url=requested_url
    )
    config = dict(body.config)
    # Unconditionally, before the injection below: `credential` is documented as
    # server-injected and a source — including a third-party one — is entitled to
    # read it as resolved-by-us. Setting it only when we have one would let a
    # caller who sends no `credential_id` supply the key themselves and be
    # believed (finding 2).
    config.pop("credential", None)
    if credential is not None:
        # Plumbing rather than a param (the shape `knowledge_api` uses): the
        # `SkillSource` protocol hands the source a plain dict and no host
        # handle, so the server resolves and injects. The source pops it before
        # it builds its subprocess environment.
        config["credential"] = credential
    try:
        documents = await source.fetch(config)
    except Exception as error:
        # A plugin boundary: sources are third-party code and may raise
        # anything; every failure surfaces as a plain-language 422.
        raise ApiError(422, "skill_source_error", str(error)) from error
    if not documents:
        raise ApiError(422, "no_skills_found", "the source returned no skills")

    # Parse + scan everything before the first write: one bad SKILL.md aborts
    # the whole import (same fail-closed posture as git sync).
    staged: list[tuple[Any, ScanResult, str, Any]] = []
    seen: set[str] = set()
    for document in documents:
        parsed, scan = _parse_and_scan(document.content_md)
        if parsed.name in seen:
            raise ApiError(
                422, "validation_error", f"the source has two skills named {parsed.name!r}"
            )
        seen.add(parsed.name)
        staged.append((parsed, scan, document.content_md, document))

    # Provenance is recorded for the `git` source only: `skill_source_kind`
    # has no member for a third-party source, and inventing one ("plugin") would
    # put a trust cue in the UI that nothing downstream knows how to check. A
    # plugin-source skill therefore has no ref row and reads as inline — the
    # same honest default as a skill imported before this table existed.
    repo_url = redact_repo_url(str(body.config.get("url") or "")) if is_git else None
    repo_ref = str(body.config.get("ref") or "") if is_git else None
    config_path = str(body.config.get("path") or "")

    created: list[str] = []
    updated: list[str] = []
    version_ids: list[str] = []
    rows: list[SkillRow] = []
    async with _tx(deps, ctx.workspace_id) as conn:
        for parsed, scan, content_md, document in staged:
            existing = (
                await conn.execute(
                    text("SELECT id FROM skills WHERE name = :name"), {"name": parsed.name}
                )
            ).first()
            if existing is None:
                skill_id = str(uuid7())
                version = 1
                await conn.execute(
                    text(
                        "INSERT INTO skills (id, workspace_id, name)"
                        " VALUES (:id, :workspace_id, :name)"
                    ),
                    {"id": skill_id, "workspace_id": ctx.workspace_id, "name": parsed.name},
                )
                created.append(parsed.name)
            else:
                skill_id = str(existing.id)
                await lock_parent(conn, "skills", skill_id)
                version = await next_version(conn, "skills", skill_id)
                updated.append(parsed.name)
            version_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO skill_versions"
                    " (id, workspace_id, skill_id, version, content_md, description,"
                    " scan_status, scan_findings)"
                    " VALUES (:id, :workspace_id, :skill_id, :version, :content_md,"
                    " :description, :scan_status, CAST(:scan_findings AS jsonb))"
                ),
                {
                    "id": version_id,
                    "workspace_id": ctx.workspace_id,
                    "skill_id": skill_id,
                    "version": version,
                    "content_md": content_md,
                    "description": parsed.description,
                    "scan_status": scan.status,
                    "scan_findings": json.dumps(
                        [finding.model_dump() for finding in scan.findings]
                    ),
                },
            )
            await conn.execute(
                text(
                    "UPDATE skills SET active_version_id = :version_id, updated_at = now()"
                    " WHERE id = :id"
                ),
                {"version_id": version_id, "id": skill_id},
            )
            if is_git:
                await upsert_source_ref(
                    conn,
                    ctx.workspace_id,
                    skill_id,
                    kind="git",
                    repo_url=repo_url,
                    repo_ref=repo_ref,
                    repo_path=repo_directory(
                        config_path, relative_from_source_ref(document.source_ref)
                    ),
                    # The name upstream knows this skill by. `skills.name` is
                    # editable and cannot serve as the match key for a refetch.
                    source_name=parsed.name,
                    # The binding, not the secret. Every later fetch resolves it
                    # again; without it a private repo would authenticate once
                    # and then fail forever against its redacted URL.
                    credential_id=body.credential_id or None,
                    imported_commit_sha=document.source_commit,
                    imported_frontmatter_version=frontmatter_version(content_md),
                    # Just fetched: this copy *is* the upstream one, and the
                    # check is throttled off `last_checked_at`.
                    upstream_state="current" if document.source_commit else "unknown",
                    touch_checked_at=True,
                )
            version_ids.append(version_id)
            row = await _fetch_skill(conn, skill_id)
            if row is None:
                raise ApiError(500, "internal", "skill import failed")
            rows.append(row)
    for version_id in version_ids:
        await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    return SkillImportOut(created=created, updated=updated, items=[_skill_out(r) for r in rows])


# -- upstream updates -----------------------------------------------


class UpstreamCheckIn(BaseModel):
    #: Ignore the 24h throttle. The button the user pressed, not the page load.
    force: bool = False


class UpstreamCheckOut(BaseModel):
    state: str
    imported_commit_sha: str | None = None
    upstream_commit_sha: str | None = None
    checked_at: datetime | None = None
    #: True when the stored answer was returned without a network call.
    throttled: bool = False


class UpdatePreviewOut(BaseModel):
    current_md: str
    upstream_md: str
    upstream_commit: str | None = None
    unchanged: bool


class UpdateImportOut(BaseModel):
    skill: SkillOut
    #: False when upstream turned out to hold the same bytes — the ref row is
    #: refreshed but no version is created, because a version that differs from
    #: its predecessor in nothing is history nobody wants.
    updated: bool


class _GitOrigin(Protocol):
    repo_url: str | None
    repo_ref: str | None
    repo_path: str | None
    imported_commit_sha: str | None
    upstream_commit_sha: str | None
    upstream_state: str
    last_checked_at: datetime | None
    #: The frontmatter name upstream calls this skill, recorded at import.
    #: NULL for rows written before migration 0087, which fall back to `name`.
    source_name: str | None
    #: The credential bound at import (migration 0088) — an id, never a secret,
    #: re-resolved at every fetch. NULL means a public repository, or a skill
    #: imported before this existed; both fetch anonymously, as they always did.
    credential_id: str | None
    #: The skill's *live* local name — editable, so never a match key.
    name: str


async def _git_origin(conn: AsyncConnection, skill_id: str) -> _GitOrigin:
    """The provenance row for a git-imported skill, or a plain 409.

    Update tracking only means anything for a skill with a repository behind it;
    for everything else there is no upstream to be newer than."""
    await _require_skill(conn, skill_id)
    row = (
        await conn.execute(
            text(
                "SELECT r.repo_url, r.repo_ref, r.repo_path, r.imported_commit_sha,"
                " r.upstream_commit_sha, r.upstream_state::text AS upstream_state,"
                # `::text` because the column is `uuid` and resolve-or-422 works
                # on the string form: handing it a driver-native UUID object
                # would blow up the shape check that exists to keep a malformed
                # id from becoming a 500 about SQL.
                " r.last_checked_at, r.source_name, r.credential_id::text AS credential_id, s.name"
                " FROM skill_source_refs r JOIN skills s ON s.id = r.skill_id"
                " WHERE r.skill_id = :id AND r.kind = 'git'"
            ),
            {"id": skill_id},
        )
    ).first()
    if row is None:
        raise ApiError(409, "not_git_imported", "this skill wasn't imported from a repository")
    return cast(_GitOrigin, row)


def _git_source(deps: V1Deps) -> Any:
    source = deps.registry.skill_sources().get("git")
    if source is None:
        raise ApiError(
            409, "unknown_skill_source", "the git skill source isn't installed on this instance"
        )
    return source


async def _fetch_upstream_document(
    deps: V1Deps, workspace_id: str, origin: _GitOrigin
) -> tuple[str, str | None]:
    """The upstream copy of this one skill: `(content_md, commit_sha)`.

    Refetches through the registered source with the stored coordinates, then
    matches on the frontmatter name **recorded at import** — not on
    `skills.name`, which `update_skill` rewrites from edited frontmatter. Keying
    on the live name meant that renaming an imported skill locally answered 409
    `gone_upstream` forever, with the file still sitting there untouched.

    Rows predating migration 0087 have no `source_name` and fall back to the
    live name, which is the behaviour they already had; the next import fills
    the column in."""
    source = _git_source(deps)
    url = str(origin.repo_url or "")
    # re-checked at the point of use: the stored URL is data, and this is
    # where it becomes a network call.
    if not url.startswith("https://") and not getattr(source, "allow_local_urls", False):
        raise ApiError(
            422,
            "skill_source_error",
            f"only https:// repository URLs are allowed, got {redact_upstream(url)!r}",
        )
    config: dict[str, Any] = {
        "url": url,
        "ref": origin.repo_ref or "",
        "path": origin.repo_path or "",
    }
    # Re-resolved here, not carried from import: the secret is never stored
    # beside the skill, and a rotated credential must take effect on the next
    # fetch without anyone re-importing. Through `_resolve_skill_credential`
    # because that is where the host allowlist lives (finding 1) — a
    # second resolver would be a second way around it. The stored `repo_url` is
    # redacted but keeps its host, which is all the check reads.
    credential = await _resolve_skill_credential(
        deps, workspace_id, origin.credential_id, repo_url=url, bound=True
    )
    if credential is not None:
        config["credential"] = credential
    try:
        documents = await source.fetch(config)
    except Exception as error:  # a plugin boundary: anything may come out
        raise ApiError(422, "skill_source_error", str(error)) from error
    wanted = origin.source_name or origin.name
    for document in documents:
        try:
            parsed = parse_skill_markdown(document.content_md)
        except SkillMarkdownError:
            continue
        if parsed.name == wanted:
            return document.content_md, document.source_commit
    raise ApiError(409, "gone_upstream", "this skill no longer exists in the repository")


@skills_router.post("/{skill_id}/check-upstream")
async def check_skill_upstream(
    skill_id: str, body: UpstreamCheckIn, ctx: WorkspaceDep, deps: DepsDep
) -> UpstreamCheckOut:
    """Has the repository moved since this skill was imported?

    One `git ls-remote`, throttled to once a day unless forced, so the page can
    ask for every git skill it lists without turning a page load into a burst of
    network calls.

    **Repo-level granularity.** A moved HEAD means the repository changed, not
    necessarily this skill's file — the file-level answer costs a clone and lives
    in `preview-update`, which the user asks for explicitly. Saying "update
    available" and then showing an identical diff is the honest failure mode
    here; the reverse would be silence about a real change."""
    async with _tx(deps, ctx.workspace_id) as conn:
        origin = await _git_origin(conn, skill_id)
    fresh = origin.last_checked_at is not None and (
        datetime.now(UTC) - origin.last_checked_at < timedelta(hours=UPSTREAM_CHECK_TTL_HOURS)
    )
    if fresh and not body.force:
        return UpstreamCheckOut(
            state=origin.upstream_state,
            imported_commit_sha=origin.imported_commit_sha,
            upstream_commit_sha=origin.upstream_commit_sha,
            checked_at=origin.last_checked_at,
            throttled=True,
        )

    allow_local = getattr(_git_source(deps), "allow_local_urls", False)
    # The seam that is easy to miss: this is a `git ls-remote` of its own and
    # never goes through the `SkillSource`, so authenticating the clone path
    # alone would leave a private repository reporting "could not reach" from
    # the one call the listing page makes on every visit.
    credential = await _resolve_skill_credential(
        deps,
        ctx.workspace_id,
        origin.credential_id,
        repo_url=str(origin.repo_url or ""),
        bound=True,
    )
    try:
        upstream_sha = await ls_remote(
            str(origin.repo_url or ""),
            str(origin.repo_ref or ""),
            credential=credential,
            allow_local_urls=allow_local,
        )
    except UpstreamError as error:
        raise ApiError(422, "skill_source_error", str(error)) from error

    if not origin.imported_commit_sha or not upstream_sha:
        # Imported before update tracking, or a ref that no longer resolves.
        # Either way we cannot compare, and claiming "current" would be a lie
        # that hides a real update.
        state = "unknown"
    elif upstream_sha == origin.imported_commit_sha:
        state = "current"
    else:
        state = "update_available"

    async with _tx(deps, ctx.workspace_id) as conn:
        checked_at = (
            await conn.execute(
                text(
                    "UPDATE skill_source_refs"
                    " SET upstream_commit_sha = :sha,"
                    "     upstream_state = CAST(:state AS skill_upstream_state),"
                    "     last_checked_at = now(), updated_at = now()"
                    " WHERE skill_id = :id RETURNING last_checked_at"
                ),
                {"sha": upstream_sha, "state": state, "id": skill_id},
            )
        ).scalar_one()
    return UpstreamCheckOut(
        state=state,
        imported_commit_sha=origin.imported_commit_sha,
        upstream_commit_sha=upstream_sha,
        checked_at=checked_at,
    )


@skills_router.post("/{skill_id}/preview-update")
async def preview_skill_update(skill_id: str, ctx: WorkspaceDep, deps: DepsDep) -> UpdatePreviewOut:
    """The upstream copy of this skill, side by side with the stored one. Writes
    nothing — the user decides after seeing the diff, which is the point."""
    async with _tx(deps, ctx.workspace_id) as conn:
        origin = await _git_origin(conn, skill_id)
        row = await _fetch_skill(conn, skill_id)
    if row is None:  # pragma: no cover - _git_origin already required it
        raise ApiError(404, "not_found", f"skill {skill_id} not found")
    upstream_md, upstream_commit = await _fetch_upstream_document(deps, ctx.workspace_id, origin)
    current_md = str(row.content_md or "")
    return UpdatePreviewOut(
        current_md=current_md,
        upstream_md=upstream_md,
        upstream_commit=upstream_commit,
        unchanged=upstream_md == current_md,
    )


@skills_router.post("/{skill_id}/import-update")
async def import_skill_update(skill_id: str, ctx: WorkspaceDep, deps: DepsDep) -> UpdateImportOut:
    """Take the upstream copy as a new version — through the funnel.

    **An update can quarantine, and that is the feature working.** Upstream
    content is untrusted every time it arrives, not only the first time; a repo
    that grows a leaked key between imports is exactly the case this check exists for.
    Agents keep the clean version they pinned until someone attaches the new
    one, so a bad update costs a review, not an outage."""
    async with _tx(deps, ctx.workspace_id) as conn:
        origin = await _git_origin(conn, skill_id)
        row = await _fetch_skill(conn, skill_id)
    if row is None:  # pragma: no cover - _git_origin already required it
        raise ApiError(404, "not_found", f"skill {skill_id} not found")
    upstream_md, upstream_commit = await _fetch_upstream_document(deps, ctx.workspace_id, origin)

    if upstream_md == str(row.content_md or ""):
        # Nothing to import. Record that we looked, so the badge clears.
        async with _tx(deps, ctx.workspace_id) as conn:
            await conn.execute(
                text(
                    "UPDATE skill_source_refs"
                    " SET imported_commit_sha = COALESCE(:sha, imported_commit_sha),"
                    "     upstream_commit_sha = COALESCE(:sha, upstream_commit_sha),"
                    "     upstream_state = 'current', last_checked_at = now(),"
                    "     updated_at = now()"
                    " WHERE skill_id = :id"
                ),
                {"sha": upstream_commit, "id": skill_id},
            )
            refreshed = await _fetch_skill(conn, skill_id)
        assert refreshed is not None
        return UpdateImportOut(skill=_skill_out(refreshed), updated=False)

    parsed, scan = _parse_and_scan(upstream_md)
    async with _tx(deps, ctx.workspace_id) as conn:
        await lock_parent(conn, "skills", skill_id)
        new_version = await next_version(conn, "skills", skill_id)
        version_id = str(uuid7())
        await conn.execute(
            text("UPDATE skills SET name = :name, updated_at = now() WHERE id = :id"),
            {"name": parsed.name, "id": skill_id},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions"
                " (id, workspace_id, skill_id, version, content_md, description,"
                " scan_status, scan_findings)"
                " VALUES (:id, :workspace_id, :skill_id, :version, :content_md,"
                " :description, :scan_status, CAST(:scan_findings AS jsonb))"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "skill_id": skill_id,
                "version": new_version,
                "content_md": upstream_md,
                "description": parsed.description,
                "scan_status": scan.status,
                "scan_findings": json.dumps([f.model_dump() for f in scan.findings]),
            },
        )
        await conn.execute(
            text(
                "UPDATE skills SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": skill_id},
        )
        await conn.execute(
            # `COALESCE`, as in the unchanged branch above: `source_commit` is
            # `None` whenever the source could not resolve a SHA, and writing
            # that over a known one strands the skill in `upstream_state =
            # 'unknown'` for good — every later check sees no imported SHA to
            # compare against, and no later import can restore it. Keeping the
            # last known SHA is the recoverable failure.
            text(
                "UPDATE skill_source_refs"
                " SET imported_commit_sha = COALESCE(:sha, imported_commit_sha),"
                "     upstream_commit_sha = COALESCE(:sha, upstream_commit_sha),"
                # This document is the one the refetch matched, so writing its
                # name is idempotent for a row that had one — and backfills a
                # row written before 0087, which had none.
                "     source_name = :name,"
                "     upstream_state = 'current', last_checked_at = now(), updated_at = now()"
                " WHERE skill_id = :id"
            ),
            {"sha": upstream_commit, "name": parsed.name, "id": skill_id},
        )
        refreshed = await _fetch_skill(conn, skill_id)
    if refreshed is None:  # pragma: no cover
        raise ApiError(500, "internal", "skill update failed")
    await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    return UpdateImportOut(skill=_skill_out(refreshed), updated=True)


@skills_router.patch("/{skill_id}")
async def update_skill(
    skill_id: str, body: SkillUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> SkillOut:
    parsed, scan = _parse_and_scan(body.content_md)
    findings_json = json.dumps([finding.model_dump() for finding in scan.findings])
    async with _tx(deps, ctx.workspace_id) as conn:
        current = (
            await conn.execute(text("SELECT id FROM skills WHERE id = :id"), {"id": skill_id})
        ).first()
        if current is None:
            raise ApiError(404, "not_found", f"skill {skill_id} not found")
        await lock_parent(conn, "skills", skill_id)
        new_version = await next_version(conn, "skills", skill_id)
        version_id = str(uuid7())
        await conn.execute(
            text("UPDATE skills SET name = :name, updated_at = now() WHERE id = :id"),
            {"name": parsed.name, "id": skill_id},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions"
                " (id, workspace_id, skill_id, version, content_md, description,"
                " scan_status, scan_findings)"
                " VALUES (:id, :workspace_id, :skill_id, :version, :content_md,"
                " :description, :scan_status, CAST(:scan_findings AS jsonb))"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "skill_id": skill_id,
                "version": new_version,
                "content_md": body.content_md,
                "description": parsed.description,
                "scan_status": scan.status,
                "scan_findings": findings_json,
            },
        )
        await conn.execute(
            text(
                "UPDATE skills SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": skill_id},
        )
        row = await _fetch_skill(conn, skill_id)
    if row is None:
        raise ApiError(404, "not_found", f"skill {skill_id} not found")
    await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    return _skill_out(row)


# -- version history -------------------------------------------------------


async def _require_skill(conn: AsyncConnection, skill_id: str) -> None:
    """404 unless the skill is visible in this workspace. RLS does the fencing,
    so a foreign id is simply not found — never a 403 that confirms it exists."""
    try:
        uuid.UUID(skill_id)
    except ValueError as error:
        raise ApiError(404, "not_found", f"skill {skill_id} not found") from error
    found = (
        await conn.execute(text("SELECT id FROM skills WHERE id = :id"), {"id": skill_id})
    ).first()
    if found is None:
        raise ApiError(404, "not_found", f"skill {skill_id} not found")


@skills_router.get("/{skill_id}/versions")
async def list_skill_versions(skill_id: str, ctx: WorkspaceDep, deps: DepsDep) -> SkillVersionPage:
    """Every stored version of a skill, newest first. No `content_md` here — the
    history drawer lists dozens of rows and fetches the body only when one is
    opened."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_skill(conn, skill_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT v.version, v.id::text AS skill_version_id, v.description,"
                    " v.scan_status::text AS scan_status, v.created_at,"
                    " (v.id = s.active_version_id) AS is_active"
                    " FROM skill_versions v JOIN skills s ON s.id = v.skill_id"
                    " WHERE v.skill_id = :id ORDER BY v.version DESC"
                ),
                {"id": skill_id},
            )
        ).all()
    return SkillVersionPage(
        items=[
            SkillVersionOut(
                version=int(row.version),
                skill_version_id=str(row.skill_version_id),
                description=str(row.description or ""),
                scan_status=str(row.scan_status),
                created_at=row.created_at,
                is_active=bool(row.is_active),
            )
            for row in rows
        ]
    )


@skills_router.get("/{skill_id}/versions/{version}")
async def get_skill_version(
    skill_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> SkillVersionDetailOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_skill(conn, skill_id)
        row = (
            await conn.execute(
                text(
                    "SELECT v.version, v.id::text AS skill_version_id, v.description,"
                    " v.scan_status::text AS scan_status, v.created_at, v.content_md,"
                    " v.scan_findings, (v.id = s.active_version_id) AS is_active"
                    " FROM skill_versions v JOIN skills s ON s.id = v.skill_id"
                    " WHERE v.skill_id = :id AND v.version = :version"
                ),
                {"id": skill_id, "version": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"skill {skill_id} has no version {version}")
    return SkillVersionDetailOut(
        version=int(row.version),
        skill_version_id=str(row.skill_version_id),
        description=str(row.description or ""),
        scan_status=str(row.scan_status),
        created_at=row.created_at,
        is_active=bool(row.is_active),
        content_md=str(row.content_md or ""),
        scan_findings=_parse_findings(row.scan_findings),
    )


@skills_router.post("/{skill_id}/versions/{version}/restore")
async def restore_skill_version(
    skill_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> SkillOut:
    """Bring an old version's content back as a NEW version (history is
    immutable — the old row is never touched, never re-activated).

    Restoring a version that was quarantined is allowed. It lands as new
    content and goes through the same funnel as anything else, so if the
    problem is still there it quarantines again — the funnel is the guarantee,
    and a pre-check here would be a second place for that rule to live and
    drift."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_skill(conn, skill_id)
        old = (
            await conn.execute(
                text(
                    "SELECT content_md FROM skill_versions"
                    " WHERE skill_id = :id AND version = :version"
                ),
                {"id": skill_id, "version": version},
            )
        ).first()
        if old is None:
            raise ApiError(404, "not_found", f"skill {skill_id} has no version {version}")
        content_md = str(old.content_md or "")
        parsed, scan = _parse_and_scan(content_md)
        await lock_parent(conn, "skills", skill_id)
        new_version = await next_version(conn, "skills", skill_id)
        version_id = str(uuid7())
        await conn.execute(
            text("UPDATE skills SET name = :name, updated_at = now() WHERE id = :id"),
            {"name": parsed.name, "id": skill_id},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions"
                " (id, workspace_id, skill_id, version, content_md, description,"
                " scan_status, scan_findings)"
                " VALUES (:id, :workspace_id, :skill_id, :version, :content_md,"
                " :description, :scan_status, CAST(:scan_findings AS jsonb))"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "skill_id": skill_id,
                "version": new_version,
                "content_md": content_md,
                "description": parsed.description,
                "scan_status": scan.status,
                "scan_findings": json.dumps([f.model_dump() for f in scan.findings]),
            },
        )
        await conn.execute(
            text(
                "UPDATE skills SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": skill_id},
        )
        row = await _fetch_skill(conn, skill_id)
    if row is None:
        raise ApiError(500, "internal", "skill restore failed")
    await _dispatch_skill_scan(deps, ctx.workspace_id, version_id)
    return _skill_out(row)


@skills_router.delete("/{skill_id}", status_code=204, response_class=Response)
async def delete_skill(skill_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Delete a skill and its version history.

    **Refuses (409) while an agent is using it.** Deleting cascades to
    `skill_versions` and through to `agent_skills`, and the crew harness raises
    on a pinned version it cannot find (`_resolve_skill_bodies`) — so before
    this guard, deleting an attached skill broke published agents at *run* time,
    with nothing at delete time to say so. This is the one behaviour change in
    the workstream; the alternative is a runtime failure the user cannot
    connect to what they did."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_skill(conn, skill_id)
        attached = await _attached_agent_count(conn, skill_id)
        if attached:
            plural = "agent" if attached == 1 else "agents"
            raise ApiError(
                409,
                "skill_attached",
                f"this skill is attached to {attached} {plural} — detach it first",
            )
        result = await conn.execute(
            text("DELETE FROM skills WHERE id = :id RETURNING id"), {"id": skill_id}
        )
        if result.first() is None:
            raise ApiError(404, "not_found", f"skill {skill_id} not found")
    return Response(status_code=204)
