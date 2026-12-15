# `packages/server` (`tamtree_server`)

The FastAPI application: REST/SSE API, the DB layer (SQLAlchemy + Alembic),
auth/session/RLS multi-tenancy, plugin/extension boot, and the `tamtree` CLI.
It's the flesh around the engine's kernel — it implements every `Protocol`
declared in `packages/engine/tamtree_engine/stores.py` (a Postgres-backed
`RunStore`, an S3/local `ObjectStore`, and so on) and exposes them over HTTP.
By far the largest package: ~183 files (including 72 Alembic migrations),
~49,300 source lines.

## What's here

- `app.py` (582 lines) — builds the FastAPI app, mounts routers, CORS/
  header enforcement.
- `v1.py` (1,639 lines) — the core `/v1` router: flows, runs, SSE streaming.
- `cli/` — the `tamtree` console-script, one module per command group
  (`db`, `serve`, `worker`, `runs`, `templates`, `apps`, `develop`, `evals`,
  `plugins`, …); `cli/__init__.py` holds the parser and `main`.
- `db/` — engine, bootstrap, RLS wiring.
- `migrations/versions/` — 72 Alembic migrations, `0001`→`0072`. See
  <https://docs.tamtree.io/contributing/deep-dives/data-model/>.
- 34 `*_api.py` router modules — one per resource area (agents, assets,
  budgets, credentials, evals, guardrails, knowledge, memories, models,
  oauth, observability, personas, plugins, policies, privacy, routing_rules,
  skills, sync, templates, tools, vectorstores, widgets, workspace, …), each
  exporting an `APIRouter`.

## Contracts

`app.py`'s FastAPI factory; `v1.router` (prefix `/v1`, header-auth only, no
cookies — this is the surface `https://docs.tamtree.io/developer-guide/connect/api/` and the generated clients
describe); the 34 `*_router` objects; `tamtree_server.cli:run`, the
`project.scripts` entry point behind the `tamtree` command.

## Depends on / depended on by

Depends on `tamtree-engine` and `tamtree-kernel` unconditionally; `tamtree-ai`,
`tamtree-nodes`, `tamtree-evals` are imported lazily behind
`ModuleNotFoundError` guards — several routers (`models_api`, `skills_api`,
`tools_api`, `evals_api`, `sync_api`, `templates_api`) only mount if those
optional packages are installed (the "kernel-only boot,", exercised by
`make kernel-smoke`). Depended on by nothing else in the monorepo — it's the
top of the dependency graph; only the generated `clients/` SDKs and
`packages/frontend` talk to it, and only over HTTP.

## Start here

`app.py`'s module-level `try/except ModuleNotFoundError` imports, so the
optional-dependency boundary is visible before anything else. One invariant
worth knowing going in: only the worker (engine-side) writes run-status
transitions; the API only reads them (single-writer invariant) — a
router that writes `runs.status` directly is a bug, not a shortcut.
