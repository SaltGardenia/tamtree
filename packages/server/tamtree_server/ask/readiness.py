"""Is Ask ready to answer? Asked when Ask opens, so a workspace with no
working model gets a "Pick a model" card instead of a failed run.

Read from rows only: no credential is decrypted and no provider is called,
so it is cheap enough to ask on every open. Two kinds of evidence:

- **configuration**: the model Ask would use (its own pin, its tier's first
  member, else the workspace default, as `PostgresModelResolver.resolve_route`
  picks) exists, is a chat model, and has the credential the model layer
  requires (`tamtree_ai.providers.model_types.missing_credential`: a Bedrock
  model needs its own key or role; a deleted credential counts as none);
- **experience**: a provider refusal cannot be seen from rows, so the
  person's latest Ask turn failing with a model-setup code since the profile
  last changed counts as "not working" until a turn succeeds or the profile
  is edited.

Moderation (`guardrail_model_profile`) never blocks Ask, which runs without
it, but a judge that cannot run is reported, not skipped in silence.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

#: Run error codes that mean "the model setup is wrong", not "this turn
#: went wrong". Matches what Ask's error card sends to Models.
MODEL_SETUP_CODES = (
    "workflow.model_request_rejected",
    "resource.model_access_denied",
    "resource.model_not_found",
)

ChatStatus = Literal["ok", "no_model", "missing_profile", "missing_credential", "failing"]
ModerationStatus = Literal["ok", "off", "missing_profile", "missing_credential"]


class ModelChoice(BaseModel):
    name: str
    provider: str
    model: str


class ChatReadiness(BaseModel):
    status: ChatStatus
    #: The profile Ask would use, when one resolves.
    profile: str | None = None
    #: Why it is not ready, in words for the person.
    message: str | None = None


class ModerationReadiness(BaseModel):
    status: ModerationStatus
    profile: str | None = None
    message: str | None = None


class AskReadiness(BaseModel):
    ready: bool
    chat: ChatReadiness
    moderation: ModerationReadiness
    #: Chat models that could be used now, for a one-click pick (Ask's own
    #: `model_profile`, which any member may set for themselves).
    choices: list[ModelChoice]


_PROFILE_COLUMNS = (
    "p.name, p.provider, p.model, p.modality, p.updated_at, p.credential_id,"
    " c.id AS credential_row, c.type AS credential_type"
)
_PROFILE_FROM = " FROM model_profiles p LEFT JOIN credentials c ON c.id = p.credential_id"


def credential_problem(row: Any) -> str | None:
    """Why a profile row cannot be called, from the row alone."""
    if row.credential_id is not None and row.credential_row is None:
        return f"The key {row.name} used was deleted. Choose another key or model."
    if row.provider == "bedrock" and row.credential_row is None:
        return f"{row.name} has no AWS access key or AWS role, so Bedrock refuses it."
    return None


async def _profile(conn: AsyncConnection, name: str) -> Any:
    return (
        await conn.execute(
            text(f"SELECT {_PROFILE_COLUMNS}{_PROFILE_FROM} WHERE p.name = :n"), {"n": name}
        )
    ).first()


async def _ask_profile(conn: AsyncConnection, assistant: Any) -> tuple[Any, str | None]:
    """The profile row Ask's lead would call, and the name it asked for
    when that name does not resolve."""
    if assistant.model_profile:
        return await _profile(conn, assistant.model_profile), assistant.model_profile
    if assistant.model_tier:
        head = (
            await conn.execute(
                text(
                    f"SELECT {_PROFILE_COLUMNS} FROM model_collections mc"
                    " JOIN model_collection_members m ON m.collection_id = mc.id"
                    " JOIN model_profiles p ON p.id = m.profile_id"
                    " LEFT JOIN credentials c ON c.id = p.credential_id"
                    " WHERE mc.slug = :slug ORDER BY m.position LIMIT 1"
                ),
                {"slug": assistant.model_tier},
            )
        ).first()
        if head is not None:
            return head, None
    default = (
        await conn.execute(
            text(
                f"SELECT {_PROFILE_COLUMNS}{_PROFILE_FROM} WHERE p.is_default"
                " ORDER BY p.created_at, p.id LIMIT 1"
            )
        )
    ).first()
    return default, None


async def _last_turn_failure(conn: AsyncConnection, flow_id: str, since: Any) -> str | None:
    """The message of the person's latest Ask turn, if it failed on the model
    setup after `since` (the profile's last edit)."""
    row = (
        await conn.execute(
            text(
                "SELECT status, error->>'code' AS code, error->>'message' AS message"
                " FROM runs WHERE flow_id = :flow AND status IN ('succeeded', 'failed')"
                " AND created_at > :since ORDER BY created_at DESC LIMIT 1"
            ),
            {"flow": flow_id, "since": since},
        )
    ).first()
    if row is None or row.status != "failed" or row.code not in MODEL_SETUP_CODES:
        return None
    return str(row.message or "The model provider refused the request.")


async def _chat(conn: AsyncConnection, assistant: Any) -> ChatReadiness:
    row, missing = await _ask_profile(conn, assistant)
    if row is None and missing:
        return ChatReadiness(
            status="missing_profile",
            profile=missing,
            message=f"Ask is set to use {missing}, which no longer exists.",
        )
    if row is None:
        return ChatReadiness(status="no_model", message="This workspace has no default model yet.")
    if row.modality != "chat":
        return ChatReadiness(
            status="missing_profile",
            profile=row.name,
            message=f"{row.name} is not a chat model, so Ask cannot talk with it.",
        )
    problem = credential_problem(row)
    if problem is not None:
        return ChatReadiness(status="missing_credential", profile=row.name, message=problem)
    failure = await _last_turn_failure(conn, str(assistant.flow_id), row.updated_at)
    if failure is not None:
        return ChatReadiness(status="failing", profile=row.name, message=failure)
    return ChatReadiness(status="ok", profile=row.name)


async def moderation_readiness(conn: AsyncConnection, workspace_id: str) -> ModerationReadiness:
    """Whether the moderation judge (`guardrail_model_profile`) can run.
    Shared with the Trust page's warning."""
    name = (
        await conn.execute(
            text("SELECT settings->>'guardrail_model_profile' FROM workspaces WHERE id = :ws"),
            {"ws": workspace_id},
        )
    ).scalar_one_or_none()
    if not name:
        return ModerationReadiness(status="off", message="No moderation model is set.")
    row = await _profile(conn, str(name))
    if row is None:
        return ModerationReadiness(
            status="missing_profile",
            profile=str(name),
            message=f"Moderation is set to use {name}, which no longer exists, so it is skipped.",
        )
    problem = credential_problem(row)
    if problem is not None:
        return ModerationReadiness(
            status="missing_credential",
            profile=row.name,
            message=f"{problem} Moderation is skipped until it is fixed.",
        )
    return ModerationReadiness(status="ok", profile=row.name)


async def _choices(conn: AsyncConnection, exclude: str | None) -> list[ModelChoice]:
    rows = (
        await conn.execute(
            text(
                f"SELECT {_PROFILE_COLUMNS}{_PROFILE_FROM} WHERE p.modality = 'chat'"
                " ORDER BY p.is_default DESC, p.name"
            )
        )
    ).all()
    return [
        ModelChoice(name=r.name, provider=r.provider, model=r.model)
        for r in rows
        if r.name != exclude and r.credential_row is not None and credential_problem(r) is None
    ]


async def ask_readiness(conn: AsyncConnection, workspace_id: str, assistant: Any) -> AskReadiness:
    chat = await _chat(conn, assistant)
    moderation = await moderation_readiness(conn, workspace_id)
    choices = [] if chat.status == "ok" else await _choices(conn, chat.profile)
    return AskReadiness(
        ready=chat.status == "ok", chat=chat, moderation=moderation, choices=choices
    )
