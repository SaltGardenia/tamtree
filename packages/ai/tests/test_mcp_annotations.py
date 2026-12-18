"""MCP annotation capture + Trap A tolerant comparison.

Pure-function tests, deliberately synchronous (no `app_engine` / event loop
needed): `tool_snapshot`'s annotation normalization and `_snapshots_equal`'s
one documented tolerance are both plain dict logic. DB-level sync behavior
(a real `sync_mcp_server` run against Postgres) is covered separately in
`packages/server/tests/test_mcp_sync.py`, which has the DB fixtures.
"""

from __future__ import annotations

from tamtree_ai.tools.mcp_client import tool_snapshot
from tamtree_ai.tools.mcp_sync import _snapshots_equal

# -- tool_snapshot annotations -------------------------------------------------


def test_tool_snapshot_captures_known_boolean_hints() -> None:
    from mcp.types import Tool, ToolAnnotations

    tool = Tool(
        name="list_files",
        inputSchema={},
        annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False),
    )
    snapshot = tool_snapshot(tool)
    assert snapshot["annotations"] == {"readOnlyHint": True, "destructiveHint": False}


def test_tool_snapshot_drops_unset_hints_and_unknown_fields() -> None:
    from mcp.types import Tool, ToolAnnotations

    # `ToolAnnotations` also carries `title`, and unset hints dump as `None` —
    # neither is a known boolean hint and both must be dropped, not coerced.
    tool = Tool(name="x", inputSchema={}, annotations=ToolAnnotations(readOnlyHint=True))
    assert tool_snapshot(tool)["annotations"] == {"readOnlyHint": True}


def test_tool_snapshot_no_annotations_is_empty_dict() -> None:
    from mcp.types import Tool

    assert tool_snapshot(Tool(name="x", inputSchema={}))["annotations"] == {}


def test_tool_snapshot_malformed_annotations_do_not_crash_or_leak() -> None:
    """A hostile/broken server's raw annotations must never reach the stored
    dict: non-bool values, unknown keys, and `null` are all dropped."""
    fake = type(
        "Tool",
        (),
        {
            "name": "x",
            "description": "",
            "inputSchema": {},
            "annotations": {
                "readOnlyHint": "yes",  # not a bool
                "destructiveHint": None,  # explicit null
                "idempotentHint": True,  # valid
                "somethingElse": True,  # unknown key
            },
        },
    )()
    assert tool_snapshot(fake)["annotations"] == {"idempotentHint": True}


def test_tool_snapshot_annotations_not_a_dict_or_model_is_empty() -> None:
    fake = type("Tool", (), {"name": "x", "inputSchema": {}, "annotations": "garbage"})()
    assert tool_snapshot(fake)["annotations"] == {}


# -- _snapshots_equal: Trap A tolerance ----------------------------------------

_BASE = {"name": "echo", "description": "Echo", "inputSchema": {}}


def test_old_shape_snapshot_with_empty_fresh_annotations_is_equal() -> None:
    """No `annotations` key at all (pre-migration shape) must compare equal to
    a fresh snapshot whose annotations came back empty — the backfill target."""
    stored = dict(_BASE)  # no "annotations" key
    fresh = {**_BASE, "annotations": {}}
    assert _snapshots_equal(stored, fresh) is True


def test_old_shape_snapshot_with_real_fresh_annotations_is_a_mismatch() -> None:
    """The tolerance only covers "missing means empty" — a server that starts
    declaring real annotations must still trigger review."""
    stored = dict(_BASE)  # no "annotations" key
    fresh = {**_BASE, "annotations": {"readOnlyHint": True}}
    assert _snapshots_equal(stored, fresh) is False


def test_stored_empty_dict_vs_fresh_real_annotations_is_a_mismatch() -> None:
    """A stored `{}` is not the same tolerance case as a missing key — it is
    already the new shape, so a real change must still be caught."""
    stored = {**_BASE, "annotations": {}}
    fresh = {**_BASE, "annotations": {"readOnlyHint": True}}
    assert _snapshots_equal(stored, fresh) is False


def test_identical_new_shape_snapshots_are_equal() -> None:
    stored = {**_BASE, "annotations": {"readOnlyHint": True}}
    fresh = {**_BASE, "annotations": {"readOnlyHint": True}}
    assert _snapshots_equal(stored, fresh) is True


def test_genuine_non_annotation_change_is_still_a_mismatch() -> None:
    stored = dict(_BASE)
    fresh = {**_BASE, "description": "Echo v2", "annotations": {}}
    assert _snapshots_equal(stored, fresh) is False
