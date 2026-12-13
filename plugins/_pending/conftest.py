"""Plugins waiting to join the workspace (see README.md) are not installed, so
a plain `pytest` skips them. Set `TAMTREE_PENDING_PLUGINS=1` to put each one's
source on the path and run its suite (pgvector and Milvus need Docker)."""

import os
import sys
from pathlib import Path

_HERE = Path(__file__).parent

if os.environ.get("TAMTREE_PENDING_PLUGINS"):
    for plugin in sorted(_HERE.glob("tamtree-*")):
        sys.path.insert(0, str(plugin))
    collect_ignore_glob: list[str] = []
else:
    collect_ignore_glob = ["*"]
