"""Postgres `IdempotencyStore` — durable tool dedup."""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tamtree_server.db.tenant import set_tenant

__all__ = ["PostgresIdempotencyStore"]


class PostgresIdempotencyStore:
    """Default idempotency backend; keys are scoped by workspace prefix."""

    def __init__(self, engine: AsyncEngine, *, workspace_id: str) -> None:
        self._engine = engine
        self._workspace_id = workspace_id

    async def get(self, key: str) -> dict[str, Any] | None:
        async with self._engine.connect() as conn:
            await set_tenant(conn, self._workspace_id)
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT result_json FROM idempotency_keys"
                            " WHERE workspace_id = :workspace_id AND key = :key"
                            " AND expires_at > now()"
                        ),
                        {"workspace_id": self._workspace_id, "key": key},
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        result = row["result_json"]
        return dict(result) if isinstance(result, dict) else None

    async def put(self, key: str, result: dict[str, Any], ttl_s: int) -> None:
        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_s)
        async with self._engine.begin() as conn:
            await set_tenant(conn, self._workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO idempotency_keys (workspace_id, key, result_json, expires_at)"
                    " VALUES (:workspace_id, :key, CAST(:result AS jsonb), :expires_at)"
                    " ON CONFLICT (workspace_id, key) DO UPDATE"
                    " SET result_json = EXCLUDED.result_json, expires_at = EXCLUDED.expires_at"
                ),
                {
                    "workspace_id": self._workspace_id,
                    "key": key,
                    "result": _json_dumps(result),
                    "expires_at": expires_at,
                },
            )


def _without_nul(value: Any) -> Any:
    """`value` with every NUL character removed from its strings and keys.
    Postgres `jsonb` refuses `\\u0000`, and a tool result can carry one from
    any page or API it read; the cached copy loses only that character."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_without_nul(key): _without_nul(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    return value


def _json_dumps(value: dict[str, Any]) -> str:
    import json

    return json.dumps(_without_nul(value))
