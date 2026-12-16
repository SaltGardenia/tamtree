# CLAUDE.md

Guidance for Claude Code sessions in this repository.

## What this repo is

The **Tamtree product codebase**, the community edition.

- **The code wins on behavior.** The public description of how the parts fit
  together is the docs site's architecture page (docs.tamtree.io/architecture/,
  `docs/architecture.md` in the docs repo). A change in how the parts fit
  together updates that page.
- The docs site (docs.tamtree.io) is built from a separate repository the
  maintainers keep; a pull request here names the page a behavior change affects.
  No `docs/` folder remains here: the knowledge HTTP contract is
  `schemas/knowledge-http.yaml` (Apache-2.0). The docs build generates its
  `reference/` pages from this repo (`scripts/gen_docs_reference.py`), so a
  change here can break the docs build: renaming a "Learn more" slug, a Protocol
  member or a CLI flag shows up in that repo's CI (nightly against `main`).
- **`CHANGELOG.md` is for users.** Add an entry under `[Unreleased]` for every
  user-facing change, written for someone running Tamtree: what changed and
  what they need to do. No internal ticket or review codes.

## Gates (`main` is always green)

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
uv run lint-imports                                      # import-layer rules
pnpm lint && pnpm typecheck && pnpm test && pnpm build   # when JS is touched
make schemas-check && make clients-check                 # when contracts move
make studio-types-check                                  # when a Studio (/api) route or model moves
```

**CI runs the fast gates on every pull request and every push to `main`**
(lint, types, tests, migration history, licences, dependency audit, wheels,
generated clients and schemas). `make ci` runs the same gates locally, so run
it before opening a PR. The Docker smokes are not run on PRs: `make ci-smoke`
runs the Compose, prod-overlay and restore smokes and trivy locally
(`make infra-down` first); run it before a PR that touches the image or
`deploy/`. The image build, kind/Helm and OpenTofu run only from Actions → ci →
Run workflow.

Run `schemas-check`/`clients-check` whenever a `FlowDefinition` field, a `/v1`
schema or an API route changes. The generated clients and the OpenAPI snapshot
are committed artifacts, so a stale one fails CI.

**When** these run: see Running tests, below.

## Commit conventions

- Message format: `type(scope): summary`.
- **Do not add `Co-Authored-By`, `Generated with`, or any other AI-attribution
  trailers to commit messages or PR bodies.**

## Security invariants (do not skip)

Past security defects sat at the **seam between two individually correct
features**, and each feature had been reviewed only against its own design.

**Standing rule.** When a feature lets tenant data choose a **response header,
a tool, or a destination**, its review must name the **origin** the result is
served from and the **channel** the data came in on. Write both down in the
PR. If you cannot name them, the review is not done.

Invariants. Do not weaken these without a new, recorded decision:

- **Webhook replies are sandboxed.** `/webhook/*` shares the studio origin, so
  every authored reply gets `Content-Security-Policy: sandbox; default-src
  'none'` + `nosniff`, and cookie/CSP/CORS/`Refresh` headers are dropped
  (`webhook.py` `FORCED_RESPONSE_HEADERS`). Any *new* route that returns
  tenant-chosen content types or headers on the studio origin needs the same
  treatment and a test for it.
- **Bundled data services are never published on every interface.** Docker's
  published ports bypass the host firewall, so every Compose file, the dev
  stack included, binds them to `127.0.0.1` (Qdrant and Ollama in
  `docker-compose.yml`, every service in `docker-compose.dev.yml`). A new
  bundled service gets no `ports:`, or a loopback one.
- **Dependencies stay audited.** `make deps-audit` (weekly in
  `.github/workflows/deps-audit.yml`) fails on any known advisory not accepted
  in `security/audit-ignore.toml`, and every acceptance carries a reason and an
  expiry ≤ 90 days. Never accept on "probably unreachable". Name the code path
  you checked. Bump within the major first. A major bump of a transitive
  dependency is its own decision, not a lockfile side effect
  (`uv lock -P 'pkg>=fix,<next-major'`).
- **Externally triggered runs are an untrusted channel.** Only `schedule`,
  `eval` and `api` with no end user are trusted (`untrusted_trigger`, an
  allow-list: a new trigger type is untrusted until added). An agent/crew step
  in any other run gates side-effecting tools. Per-tool `allow_autonomous` is
  the opt-out.
- **"Read-only" is not "sends nothing".** A tool whose arguments leave the
  workspace sets `ToolSpec.egress` (MCP tools always count). After an untrusted
  read, or on an untrusted channel, an egress call parks unless its URL was seen
  verbatim in content the model did not write.
- **Self-host is single-tenant, so sign-up closes after the first account**
  (`TAMTREE_ALLOW_OPEN_SIGNUP` opts in), and `declare:plugins` requires an
  instance operator.

## Release safety (do not skip)

- **The two-release rule.** A migration works with the previous release's
  code: a release may add, and the release after may remove. A drop,
  rename, retype or `SET NOT NULL` carries a `# two-release:` comment saying
  why the previous release no longer reads it. The migrate job runs
  pre-upgrade, so old pods meet the new schema for the whole rollout.
- **An index on a hot table is `CONCURRENTLY`**, inside
  `op.get_context().autocommit_block()`. `test_migrations_linear.py` lints
  both rules for every migration after `1795300000`.

## Keeping rules in one place (do not skip)

- **A cross-cutting rule is enforced by a test, not a comment.** If a
  docstring says "every caller must", the same change adds a guard test
  that fails when a caller does not.
- **Before adding a helper to an API module, search for it.** If the same
  five lines exist in another module, lift them to a shared module in the
  same change.

## Local development

`make bootstrap` once, then two terminals (see CONTRIBUTING.md):

- `make dev` — the API (hot reload, :8000) and the Vite dev server (:5173).
- `make worker` — both Temporal workers: `runs` (flow and crew execution) and
  `tamtree-system` (knowledge ingest, evals, skill scans, Composer). They do
  **not** hot-reload: rerun `make worker` after changing code they execute,
  or runs keep using the old code. Without a worker, runs stay queued.
  `make worker-runs` / `make worker-system` start just one; `make kill-workers`
  stops them.

Infra (Postgres+pgvector, Redis, Temporal, MailPit) runs in
`deploy/docker/docker-compose.dev.yml` (`make infra`, `make infra-down`); the
product runs from source.

## Running tests

The full gates are slow (the frontend suite alone is thousands of tests), so
do not re-run them after every edit.

- While you work, run only the narrowest tests that prove a change
  (`uv run pytest packages/server/tests/test_app_runtime_api.py -k release`,
  `pnpm --filter @tamtree/frontend test src/pages/agents/AgentsPage`).
  The cheap static checks (`ruff`, `mypy`, `pnpm lint`, `pnpm typecheck`) can
  run any time.
- Once the change is complete, run the gates above (`make ci`) before opening
  the PR. A change that could break behavior broadly (a migration, a `/v1`
  contract or generated client, the workflow executor, shared base types, auth,
  or renaming or deleting a public symbol) runs its tests before more work is
  built on it.
- Anything you did not run goes in the PR description under **Tests not yet
  run**, and its commit body says `tests deferred`.
