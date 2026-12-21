"""Each role loads what its own work needs, and nothing it cannot use.

Every role replays its real boot path in a fresh interpreter through
`scripts/mem_probe.py` (the app lifespan for api and webhook; the runtime
context and activity list for each worker namespace), and each module a role
must not load is one test. A module still expected there until a later task
lands is `xfail(strict=True)` naming that task, so the row turns green when the
work does, and fails if a later change brings the module back.

No worker loads litellm at boot: it loads on a worker's first model
call, through `model_types.build_router`, and stays for the process's life.
`fastapi`/`starlette` are still on no worker's list: litellm imports them
itself (`litellm/integrations/custom_guardrail.py`), so a worker that has made
a model call carries them anyway. Nor are `mcp.server`/`uvicorn`, a finding:
the `mcp` package's own `__init__` imports `mcp.server` (and through
FastMCP, uvicorn), so the MCP *client* the crew tools use brings them. That is
~10 MB, not worth deferring the client for. What MO7 removed is ours: `/v1`
and auth.
"""

import functools
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

_PROBE = Path(__file__).resolve().parents[3] / "scripts" / "mem_probe.py"


def _pending(task: str) -> pytest.MarkDecorator:
    return pytest.mark.xfail(strict=True, reason=f"still loaded until {task} lands")


_API = ["alembic", "mako", "boto3", "psycopg"]
_WORKER = [
    "alembic",
    "mako",
    "boto3",
    "tamtree_server.v1.api",
    "tamtree_server.auth.session",
    "litellm",
]

#: (role, module that must not load, the task that removes it or None if gone).
_BUDGET: list[tuple[str, str, str | None]] = [
    *[("api", module, None) for module in _API],
    ("api", "tamtree_engine.activities", "MO10"),
    *[("webhook", module, None) for module in _API],
    # `tamtree_engine/__init__.py` imports `activities` itself, so any role
    # touching the engine package carries it until MO10 makes those exports lazy.
    ("webhook", "tamtree_engine.activities", "MO10"),
    *[
        ("webhook", module, None)
        for module in (
            "litellm",
            "openai",
            "mcp",
            "tamtree_server.v1.api",
            "tamtree_server.flows.studio",
            "tamtree_server.platform.app",
            "tamtree_nodes",
        )
    ],
    # Discovery imports `tamtree_ai.nodes` and `.rerankers` for their manifests;
    # the Router behind them loads on a step's first call.
    ("registry", "litellm", None),
    *[(role, module, None) for role in ("worker-runs", "worker-system") for module in _WORKER],
    # The crew runner loads its harness on the first crew segment, not at boot,
    # and the system namespace runs no crew segments (MO11 keeps it that way).
    *[
        ("worker-system", module, None)
        for module in (
            "psycopg",
            "langgraph",
            "tamtree_ai.crew.harness",
            "tamtree_ai.crew.checkpointer",
        )
    ],
]


@functools.cache
def _loaded(role: str) -> frozenset[str]:
    # A scratch cwd, so a developer's `.env` cannot change what boots.
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(
            [sys.executable, str(_PROBE), role, "--json"],
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=180,
        )
    assert result.returncode == 0, result.stderr[-2000:]
    report: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    assert "stopped early" not in report["status"], report["status"]
    return frozenset(report["loaded"])


@pytest.mark.parametrize(
    ("role", "module"),
    [
        pytest.param(role, module, id=f"{role}-{module}", marks=[_pending(task)] if task else [])
        for role, module, task in _BUDGET
    ],
)
def test_role_does_not_load(role: str, module: str) -> None:
    assert module not in _loaded(role)


@pytest.mark.parametrize("role", ["registry", "api", "webhook", "worker-runs", "worker-system"])
def test_the_probe_reaches_the_role_itself(role: str) -> None:
    """Guards the guard: a probe that died at its first import would pass every
    row above. Each role must at least have loaded its own entry point."""
    expected = {
        "registry": "tamtree_ai.nodes",
        "api": "tamtree_server.platform.app",
        "webhook": "tamtree_server.webhooks.app",
    }.get(role, "tamtree_engine.temporal")
    assert expected in _loaded(role)
