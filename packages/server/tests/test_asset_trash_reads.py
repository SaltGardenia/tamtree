"""Every read of the asset library leaves trashed rows out.

A trashed row handed to a reader is wrong data at best; handed to the dedupe
lookup, it becomes a new run's output that the trash purge then deletes. So a
`FROM assets` in the code that reads the library must carry the trash clause —
`deleted_at`, the shared `LIVE` constant, or `asset_filter_sql`'s `{where}` —
or say why not with a `trash-aware:` comment just above it.
"""

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_FILES = [
    "engine/tamtree_engine/assets.py",
    "server/tamtree_server/workspace_assets/service.py",
    "server/tamtree_server/workspace_assets/api.py",
    "server/tamtree_server/models/budgets_api.py",
    "server/tamtree_server/workspaces/privacy_api.py",
]
_READ = re.compile(r"\bFROM assets\b|\bJOIN assets\b|\bUPDATE assets\b")
# `RETENTION_CANDIDATES` embeds `LIVE`.
_MARKERS = ("deleted_at", "LIVE", "{where}", "trash-aware:", "RETENTION_CANDIDATES")
# How many lines around a match may carry the marker: a statement is split
# over several string literals.
_WINDOW = 4


@pytest.mark.parametrize("relative", _FILES)
def test_asset_reads_skip_trash(relative: str) -> None:
    lines = (_ROOT / relative).read_text().splitlines()
    bare = []
    for number, line in enumerate(lines):
        if not _READ.search(line):
            continue
        around = "\n".join(lines[max(0, number - _WINDOW) : number + _WINDOW + 1])
        if not any(marker in around for marker in _MARKERS):
            bare.append(f"{relative}:{number + 1}: {line.strip()}")
    assert not bare, "asset reads without the trash clause:\n" + "\n".join(bare)
