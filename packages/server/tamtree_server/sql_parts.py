"""SQL parts for statements whose shape depends on the request.

Every value is bound as `:name`. Only identifiers the code chooses are put into
the text. The SQL composition check (`scripts/check_sql_composition.py`) trusts
what these helpers return, as long as the arguments it lists for them are fixed
in code, so each helper checks its identifiers against a set the caller passes
as a constant. `tests/test_sql_parts.py` shows that no value reaches the text.
"""

import re
from collections.abc import Collection, Mapping

__all__ = ["set_clause"]

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]*")


def set_clause(
    values: Mapping[str, object], columns: Collection[str], *, jsonb: Collection[str] = ()
) -> str:
    """`col = :col, ...` for each key of `values`, for an `UPDATE ... SET`.

    Bind `values` itself as the statement's parameters. Each key must be one of
    `columns`, a constant of the caller's, or this raises `ValueError`: the keys
    go into the text, so they can only ever be names the code chose. A key in
    `jsonb` is cast, as `col = CAST(:col AS jsonb)`."""
    if not values:
        raise ValueError("set_clause needs at least one column")
    unknown = sorted(key for key in values if key not in columns or not _IDENTIFIER.fullmatch(key))
    if unknown:
        raise ValueError(f"not an updatable column: {', '.join(unknown)}")
    return ", ".join(
        f"{key} = CAST(:{key} AS jsonb)" if key in jsonb else f"{key} = :{key}" for key in values
    )
