#!/usr/bin/env python3
"""Replay one role's boot without services and report what it loaded (MO4).

usage: uv run python scripts/mem_probe.py ROLE [--json]

ROLE is one of bare, registry, api, webhook, worker-runs, worker-system.

Each role runs its real boot path as far as it gets with nothing listening: the
app's lifespan for `api` and `webhook`, and `build_runtime_context` plus
`worker_activities` for each worker namespace (where `tamtree worker` stops to
connect to Temporal). `registry` is plugin discovery alone (`build_registry`),
which every role but the webhook runs. The database, Redis and Temporal addresses point at a
closed port and `TAMTREE_ENV=dev`, so the boot guards fail soft.

It prints peak RSS, the module count, modules per top-level package, and the
import chain that first loaded each heavy package. With `--json` it prints the
same as one JSON object, which is what `test_import_budget.py` reads. RSS is the
interpreter's on this machine, not the container's: compare roles and commits
with it, and size containers from MO12's in-container numbers.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import os
import resource
import secrets
import sys
import traceback
from typing import Any

ROLES = ("bare", "registry", "api", "webhook", "worker-runs", "worker-system")

#: Packages worth a first-import chain: the heavy ones, and the ones a role is
#: told not to load.
WATCH = frozenset(
    {
        "aiohttp",
        "alembic",
        "anthropic",
        "asyncpg",
        "boto3",
        "botocore",
        "fastapi",
        "fastembed",
        "google",
        "grpc",
        "httpx",
        "huggingface_hub",
        "jinja2",
        "langchain_core",
        "langgraph",
        "litellm",
        "mako",
        "mcp",
        "numpy",
        "onnxruntime",
        "openai",
        "opentelemetry",
        "pandas",
        "psycopg",
        "pydantic",
        "pygments",
        "redis",
        "requests",
        "rich",
        "sqlalchemy",
        "starlette",
        "temporalio",
        "tiktoken",
        "tokenizers",
        "uvicorn",
    }
)

#: Nothing listens on port 1, so every connect fails at once instead of timing out.
_CLOSED = "127.0.0.1:1"
_ENV = {
    "TAMTREE_ENV": "dev",
    "TAMTREE_DATABASE_URL": f"postgresql+asyncpg://probe:probe@{_CLOSED}/probe",
    "TAMTREE_REDIS_URL": f"redis://{_CLOSED}/0",
    "TAMTREE_TEMPORAL_ADDRESS": _CLOSED,
}


def _chain() -> list[str]:
    frames = [
        f"{frame.filename.split('site-packages/')[-1].split('/packages/')[-1]}:{frame.lineno}"
        for frame in traceback.extract_stack()[:-2]
        if "tamtree" in frame.filename and "mem_probe" not in frame.filename
    ]
    return frames[-6:]


async def _boot(role: str) -> str:
    if role == "bare":
        return "interpreter only"
    if role == "registry":
        from tamtree_server.platform.settings import Settings
        from tamtree_server.plugins.boot import build_registry

        build_registry(Settings())
        return "registry built"
    if role in ("api", "webhook"):
        import uvicorn  # noqa: F401  (`tamtree serve` imports it before the app)

        if role == "api":
            from tamtree_server.platform.app import app as target
            from tamtree_server.platform.app import lifespan
        else:  # its own module since MO8, as `tamtree webhook` serves it
            from tamtree_server.webhooks.app import webhook_app as target
            from tamtree_server.webhooks.app import webhook_lifespan as lifespan
        try:
            async with lifespan(target):
                return "lifespan entered"
        except Exception as exc:  # past the registry, anything may need a service
            return f"lifespan stopped early: {type(exc).__name__}: {exc}"[:300]
    from tamtree_engine import ALL_TASK_QUEUES, NAMESPACE_SYSTEM
    from tamtree_engine.temporal import run_worker, worker_activities  # noqa: F401
    from tamtree_server.audit.sink import record_plugin_inventory  # noqa: F401
    from tamtree_server.cli.runtime import build_runtime_context
    from tamtree_server.db import check_schema_revision, require_non_superuser  # noqa: F401
    from tamtree_server.plugins.plugin_set import record_plugin_set_boot  # noqa: F401

    namespace = NAMESPACE_SYSTEM if role == "worker-system" else None
    context = build_runtime_context(list(ALL_TASK_QUEUES), namespace)
    worker_activities(context)
    return "runtime context built (stops before the Temporal connect)"


def probe(role: str) -> dict[str, Any]:
    for name, value in _ENV.items():
        os.environ[name] = value
    os.environ["TAMTREE_ROOT_KEY"] = secrets.token_urlsafe(32)

    first_import: dict[str, list[str]] = {}
    original = builtins.__import__

    def _hook(
        name: str,
        globals: Any = None,
        locals: Any = None,
        fromlist: Any = (),
        level: int = 0,
    ) -> Any:
        top = name.split(".")[0] if level == 0 else ""
        if top in WATCH and top not in first_import and top not in sys.modules:
            first_import[top] = _chain()
        return original(name, globals, locals, fromlist, level)

    baseline = set(sys.modules)
    builtins.__import__ = _hook
    try:
        status = asyncio.run(_boot(role))
    finally:
        builtins.__import__ = original
    loaded = sorted(set(sys.modules) - baseline)
    by_package: dict[str, int] = {}
    for module in loaded:
        top = module.split(".")[0]
        by_package[top] = by_package.get(top, 0) + 1
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # ru_maxrss is bytes on macOS and kilobytes on Linux.
    peak_mb = peak / 2**20 if sys.platform == "darwin" else peak / 2**10
    return {
        "role": role,
        "status": status,
        "modules": len(sys.modules),
        "maxrss_mb": round(peak_mb, 1),
        "by_package": dict(sorted(by_package.items(), key=lambda kv: (-kv[1], kv[0]))),
        "first_import": dict(sorted(first_import.items())),
        "loaded": loaded,
    }


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ROLES:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    report = probe(argv[0])
    if "--json" in argv[1:]:
        print(json.dumps(report))
        return 0
    print(f"{report['role']}: {report['status']}")
    print(f"peak RSS {report['maxrss_mb']} MB, {report['modules']} modules")
    print("\nmodules by package (top 25):")
    for package, count in list(report["by_package"].items())[:25]:
        print(f"  {count:5}  {package}")
    print("\nfirst import of each watched package:")
    for package, chain in report["first_import"].items():
        print(f"  {package}: {' <- '.join(reversed(chain)) or '(outside tamtree)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
