"""Opaque keyset cursors over `(key, id)`.

A list ordered by a timestamp pages on the timestamp *and* the row id, because
the timestamp alone is not unique. The cursor is the last row's pair,
base64-encoded so clients treat it as opaque. Lifted from `guardrails_api`
when the flows list became the second user.

A key that can be missing (a run still going has no duration) sorts **last in
both directions**, and the cursor says so: its key is `null` once paging has
reached those rows. `after_predicate` is the one place that rule is written.
"""

import base64
import binascii
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import Query

from tamtree_server.platform.api_errors import ApiError

__all__ = [
    "Keyset",
    "PageLimit",
    "after_predicate",
    "decode_cursor",
    "decode_numeric_cursor",
    "decode_text_cursor",
    "encode_cursor",
    "encode_numeric_cursor",
    "encode_text_cursor",
    "keyset",
]


#: An opt-in page size for a list endpoint: absent, the whole list.
PageLimit = Annotated[int | None, Query(ge=1, le=500)]


def encode_cursor(stamp: datetime, row_id: str) -> str:
    return base64.urlsafe_b64encode(f"{stamp.isoformat()}|{row_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    """The `(timestamp, id)` a cursor names; 422 if it is not one."""
    try:
        stamp, _, row_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
        return datetime.fromisoformat(stamp), str(uuid.UUID(row_id))
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error


def encode_text_cursor(key: str, row_id: str) -> str:
    """A cursor over `(text, id)`, for lists ordered by a name."""
    return base64.urlsafe_b64encode(json.dumps([key, row_id]).encode()).decode()


def decode_text_cursor(cursor: str) -> tuple[str, str]:
    """The `(text, id)` a text cursor names; 422 if it is not one."""
    try:
        key, row_id = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if not isinstance(key, str):
            raise ValueError("cursor key is not text")
        return key, str(uuid.UUID(str(row_id)))
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error


def encode_numeric_cursor(key: Decimal | int | float | None, *rest: str) -> str:
    """A cursor over `(number or null, *rest)`. The number travels as text so
    a `numeric` column's last digit survives the trip."""
    value = None if key is None else str(key)
    return base64.urlsafe_b64encode(json.dumps([value, *rest]).encode()).decode()


def decode_numeric_cursor(cursor: str, parts: int = 2) -> tuple[Decimal | None, list[str]]:
    """The `(number or null, *rest)` a numeric cursor names, `rest` being the
    `parts - 1` text values after it; 422 if it is not one."""
    try:
        decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
        if not isinstance(decoded, list) or len(decoded) != parts:
            raise ValueError("cursor has the wrong shape")
        key, *rest = decoded
        if key is not None and not isinstance(key, str):
            raise ValueError("cursor key is not a number")
        if not all(isinstance(part, str) for part in rest):
            raise ValueError("cursor part is not text")
        number = None if key is None else Decimal(key)
        if number is not None and not number.is_finite():
            raise ValueError("cursor key is not finite")
        return number, rest
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError, InvalidOperation) as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error


def after_predicate(
    key: str,
    tail: Sequence[tuple[str, str]],
    *,
    key_param: str,
    key_is_null: bool,
    descending: bool,
) -> str:
    """ "After the cursor" in `ORDER BY key <dir> NULLS LAST, *tail <dir>`.

    `tail` pairs each tiebreak column with the bound value it is compared to.
    A row comparison involving a null is null, never true, so the null rows
    are named explicitly: before the cursor reaches them every one of them is
    still ahead; once it has, only the nulls past its tiebreak are."""
    op = "<" if descending else ">"
    columns = ", ".join(column for column, _ in tail)
    values = ", ".join(value for _, value in tail)
    if key_is_null:
        return f"({key} IS NULL AND ({columns}) {op} ({values}))"
    return f"({key} IS NULL OR ({key}, {columns}) {op} ({key_param}, {values}))"


@dataclass(frozen=True)
class Keyset:
    """One list query's keyset paging: append `where` to its filters and
    `order` after them, bind `params`, then `page` the rows it returns.

    Without `limit` the order is the same and every row comes back, so an
    endpoint can make paging opt-in without changing its unpaged answer."""

    key: str
    row_id: str
    descending: bool
    limit: int | None
    text_key: bool
    where: str
    order: str
    params: dict[str, Any]
    numeric_key: bool = False

    def page(
        self, rows: Sequence[Any], key_attr: str, id_attr: str = "id"
    ) -> tuple[list[Any], str | None]:
        """The rows to send and the cursor for the next page (`None` at the end)."""
        rows = list(rows)
        if self.limit is None or len(rows) <= self.limit:
            return rows, None
        rows = rows[: self.limit]
        last = rows[-1]
        key, row_id = getattr(last, key_attr), str(getattr(last, id_attr))
        if self.numeric_key:
            return rows, encode_numeric_cursor(key, row_id)
        if self.text_key:
            return rows, encode_text_cursor(key, row_id)
        return rows, encode_cursor(key, row_id)


def keyset(
    cursor: str | None,
    limit: int | None,
    *,
    key: str,
    row_id: str,
    descending: bool,
    text_key: bool = False,
    numeric_key: bool = False,
) -> Keyset:
    """Paging over `ORDER BY key, row_id` (both SQL expressions), in one
    direction. `key` is a timestamp column unless `text_key` or `numeric_key`.

    A `numeric_key` may be null: those rows sort last in either direction
    (`NULLS LAST`), and the cursor carries the null once paging reaches them."""
    params: dict[str, Any] = {}
    where = ""
    direction = "DESC" if descending else "ASC"
    if numeric_key:
        if cursor is not None:
            number, (after_id,) = decode_numeric_cursor(cursor)
            where = " AND " + after_predicate(
                key,
                [(row_id, "CAST(:ks_id AS uuid)")],
                key_param="CAST(:ks_key AS numeric)",
                key_is_null=number is None,
                descending=descending,
            )
            params.update(ks_id=_uuid_part(after_id))
            if number is not None:
                params["ks_key"] = number
        order = f" ORDER BY {key} {direction} NULLS LAST, {row_id} {direction}"
    else:
        if cursor is not None:
            at, after_id = decode_text_cursor(cursor) if text_key else decode_cursor(cursor)
            op = "<" if descending else ">"
            where = f" AND ({key}, {row_id}) {op} (:ks_key, CAST(:ks_id AS uuid))"
            params.update(ks_key=at, ks_id=after_id)
        order = f" ORDER BY {key} {direction}, {row_id} {direction}"
    if limit is not None:
        order += " LIMIT :ks_limit"
        params["ks_limit"] = limit + 1  # one extra row says whether there is more
    return Keyset(key, row_id, descending, limit, text_key, where, order, params, numeric_key)


def _uuid_part(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error
