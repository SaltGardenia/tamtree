"""The Studio API (`/api`) has a committed schema,
as `/v1` does (`test_openapi_v1_snapshot_is_committed`).

The frontend's types are generated from this file (`make studio-types` writes
both; `make studio-types-check` fails when either is stale). This test catches
a server change that was not regenerated without running the frontend
toolchain. Built without a database: no lifespan, so no plugin routes.
"""

import json
from pathlib import Path

from tamtree_server.platform.app import create_app

SNAPSHOT = Path(__file__).parent / "data" / "openapi_studio.json"


def test_openapi_studio_snapshot_is_committed() -> None:
    schema = create_app().openapi()
    schema["paths"] = {p: spec for p, spec in schema["paths"].items() if p.startswith("/api")}
    schema["info"] = {"title": "Tamtree Studio API", "version": schema["info"]["version"]}
    committed = json.loads(SNAPSHOT.read_text())
    assert json.loads(json.dumps(schema)) == committed, (
        "the Studio API changed: run `make studio-types`, review the diff, and fix any"
        " `*.contract.ts` the frontend typecheck then reports"
    )
