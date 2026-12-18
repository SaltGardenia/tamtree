"""Literal text inside a SQL `LIKE`/`ILIKE` pattern.

A search box sends what the person typed, and `%` or `_` in it must match
themselves, not every string. Postgres escapes with a backslash by default,
so the pattern works with or without an explicit `ESCAPE '\\'`."""

__all__ = ["like_contains", "like_escape"]


def like_escape(value: str) -> str:
    """`value` with the `LIKE` wildcards and the escape character escaped."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def like_contains(value: str) -> str:
    """A pattern that matches any text containing `value` literally."""
    return f"%{like_escape(value)}%"
