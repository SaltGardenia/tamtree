# Product loop (see CONTRIBUTING.md):
#   make bootstrap   one-time setup: deps + infra + migrations
#   make dev         api --reload + Vite dev server
#   make worker      both Temporal workers (second terminal; no hot reload)
#   make gates       every gate CI runs

COMPOSE := docker compose -f deploy/docker/docker-compose.dev.yml

.PHONY: help bootstrap infra infra-down code-exec code-exec-down dev worker worker-runs worker-system kill-workers provision-roles migration migration-heads migration-heads-check migrations-check edition-check internal-refs-check sql-composition-check sql-style-check workflow-determinism-check folder-size-check module-paths-check gates test lint ci coverage license-audit deps-audit ci-smoke perf-seed perf-check kernel-smoke conformance security-smoke clients clients-check studio-types studio-types-check schemas schemas-check proto plugins-recycle plugins-requirements-check journey eval-ask clean monitoring-sync monitoring-sync-check wheels public-wheels-check publish-check publish-wheels setup-compose setup-helm setup-ls setup-down shellcheck

# A bare `make` lists the targets rather than running the first one — nobody
# wants `make` to mean `make bootstrap` by accident. Every target's `## text`
# comment is its one-line description here.
.DEFAULT_GOAL := help

help: ## show this list of targets
	@echo "Usage: make <target>"
	@echo
	@awk 'BEGIN {FS = ":.*## "} /^[a-zA-Z0-9_-]+:.*## / {printf "  \033[36m%-28s\033[0m %s\n", $$1, $$2}' $(MAKEFILE_LIST)

# Plugin drain-and-recycle. Defaults to the single-container Compose shape
# (`deploy/docker/docker-compose.yml`, service `tamtree`). Three shapes exist
# now; the other two are one override each:
#
#   # production overlay — same service, both files, so the recycle
#   # inherits the prod limits and secrets instead of recreating the container
#   # on base defaults:
#   make plugins-recycle PLUGIN_SHAPE=prod
#
#   # six-service split:
#   make plugins-recycle \
#     PLUGIN_COMPOSE="docker compose -f deploy/docker/docker-compose.scale.yml" \
#     PLUGIN_SERVICES="api webhook worker-runs worker-system"
#
# Recycling never names Caddy, so the proxy keeps serving across the recreate —
# that is what makes the prod shape's recycle a rolling one rather than an
# outage.
PLUGIN_SHAPE ?= base
ifeq ($(PLUGIN_SHAPE),prod)
PLUGIN_COMPOSE ?= docker compose -f deploy/docker/docker-compose.yml -f deploy/docker/docker-compose.prod.yml
else
PLUGIN_COMPOSE ?= docker compose -f deploy/docker/docker-compose.yml
endif
PLUGIN_SERVICES ?= tamtree
PLUGIN_REQUIREMENTS := deploy/docker/third-party-plugins.txt

# Where the `tamtree` CLI runs during a recycle. This has to be wherever the
# database is reachable, and on every Compose shape that is *inside* a
# container: neither the base file nor the prod overlay publishes Postgres on
# the host, so a host-side CLI resolves TAMTREE_DATABASE_URL to the developer's
# own dev database — a different instance with a different plugin set, or no
# plugin_set_revisions table at all.
# Override for a bare-metal deployment where the app runs on the host:
#   make plugins-recycle PLUGIN_CLI="uv run tamtree"
PLUGIN_CLI ?= $(PLUGIN_COMPOSE) exec -T $(firstword $(PLUGIN_SERVICES)) tamtree

# Local dev runs the api/worker as the non-owner NOBYPASSRLS roles — the api as
# `tamtree_app`, the worker as `tamtree_engine` (+ `tamtree_threads` for its
# checkpointer pool) — exactly like Compose and prod, so Row-Level Security
# actually enforces on a bare-metal dev box, not only in the test suite. The owner `TAMTREE_DATABASE_URL` still runs migrations and
# bootstrap. `provision-roles` (idempotent) gives these roles a LOGIN from the
# passwords below; it is a prerequisite of `dev`/`worker` so they never fall
# back to the superuser. Export any of these in your shell to point elsewhere.
# Target-specific on purpose — they never reach `make test`, whose conftest owns
# its own testcontainer roles.
bootstrap dev provision-roles: export TAMTREE_DATABASE_URL_RUNTIME ?= postgresql+asyncpg://tamtree_app:tamtree_app@localhost:5432/tamtree
bootstrap worker worker-runs worker-system provision-roles: export TAMTREE_ENGINE_DATABASE_URL ?= postgresql+asyncpg://tamtree_engine:tamtree_engine@localhost:5432/tamtree
bootstrap worker worker-runs worker-system provision-roles: export TAMTREE_THREADS_DATABASE_URL ?= postgresql+asyncpg://tamtree_threads:tamtree_threads@localhost:5432/tamtree

bootstrap: ## deps + infra + migrations + runtime roles + dev fixtures
	# --inexact keeps the out-of-lock TAMTREE_DEV_PLUGINS_DIR editables installed;
	# an exact sync strips them and a running stack races to put them back.
	uv sync --all-extras --inexact
	pnpm install
	$(MAKE) infra
	uv run tamtree db upgrade
	uv run tamtree db provision-roles
	uv run tamtree seed --dev

provision-roles: ## give the non-owner runtime roles a LOGIN so api/worker connect as them
	uv run tamtree db provision-roles

# The revision id is a Unix timestamp — seconds since the epoch, which carries
# no timezone to get wrong on someone else's machine. Two branches writing "the
# next" migration collide neither on the id nor on the filename. They can still
# both hang off the same parent — `tamtree db upgrade` catches that and tells
# you which `down_revision` to re-point. Needs no database; `env.py` only
# connects on upgrade/downgrade.
migration: ## new migration: make migration m="short_slug"
	@test -n "$(m)" || { echo 'usage: make migration m="short_slug"'; exit 1; }
	cd packages/server && uv run alembic revision \
		--rev-id "$$(date +%s)" -m "$(m)"
	$(MAKE) --no-print-directory migration-heads

# The boot preflight reads the packaged heads from a generated constant so
# no role imports alembic. `make migration` regenerates it; run this after a
# rebase that re-points a revision.
migration-heads: ## regenerate tamtree_server/db/_heads.py from the migration scripts
	uv run python scripts/gen_migration_heads.py

migration-heads-check: migration-heads ## fail if the committed db/_heads.py is stale
	git diff --exit-code packages/server/tamtree_server/db/_heads.py

infra: ## start Postgres+pgvector, Redis, Temporal (+UI), MailPit
	$(COMPOSE) up -d --wait postgres redis temporal temporal-ui mailpit
	$(COMPOSE) up temporal-namespaces

infra-down: ## stop the dev infra containers (keeps volumes)
	$(COMPOSE) --profile code-exec down

code-exec: ## build + start the code executor; then set TAMTREE_CODE_EXECUTOR_URL=localhost:50061 and restart api/workers
	$(COMPOSE) --profile code-exec up -d --build --wait code-exec
	@echo "code executor on localhost:50061 — set TAMTREE_CODE_EXECUTOR_URL=localhost:50061 in .env, then restart make dev + make worker"

code-exec-down: ## stop the code executor (code steps then fail until TAMTREE_CODE_EXECUTOR_URL is unset)
	$(COMPOSE) --profile code-exec stop code-exec

dev: provision-roles ## run the API (hot reload) and the Vite dev server (proxies /api)
	@for port in 8000 5173; do \
		pids="$$(lsof -ti tcp:$$port 2>/dev/null || true)"; \
		if [ -n "$$pids" ]; then \
			echo "Killing existing process(es) on port $$port: $$pids"; \
			kill -9 $$pids; \
		fi; \
	done; \
	trap 'kill 0' EXIT; \
	TAMTREE_ALLOW_OPEN_SIGNUP=$${TAMTREE_ALLOW_OPEN_SIGNUP:-true} uv run tamtree api --reload & \
	pnpm --filter @tamtree/frontend dev & \
	wait

# Both workers, because half the product lives on the second one. The runs
# worker serves flow/crew execution; the `tamtree-system` worker serves the
# batch side — KB ingest, eval fan-out, skill scans, the scheduled housekeeping
# ticks, and the workflow Composer, whose `ComposerWorkflow` starts on
# tamtree-system/tq-crew. Running only the first is indistinguishable from a
# hang: the workflow is created and then waits for a poller that never comes.
# Mirrors the two worker services the supervisor starts (`_all_services`).
worker: provision-roles ## restart both Temporal workers — runs + tamtree-system (no hot reload)
	@$(MAKE) --no-print-directory kill-workers
	@trap 'kill 0' EXIT; \
	uv run tamtree worker & \
	uv run tamtree worker --namespace tamtree-system & \
	wait

worker-runs: provision-roles ## just the runs-namespace worker (flow + crew execution)
	@$(MAKE) --no-print-directory kill-workers
	uv run tamtree worker

worker-system: provision-roles ## just the tamtree-system worker (KB ingest, evals, scans, Composer)
	uv run tamtree worker --namespace tamtree-system

kill-workers: ## stop any running Temporal workers
	@pids="$$(pgrep -f '[t]amtree worker' || true)"; \
	if [ -n "$$pids" ]; then \
		echo "Killing existing worker(s): $$pids"; \
		kill $$pids 2>/dev/null || true; \
		sleep 1; \
	fi

gates: lint test ## every gate CI runs (lint + test)

kernel-smoke: ## release gate: boot API + worker with zero plugins
	UV_PROJECT_ENVIRONMENT=.venv-kernel uv sync --package tamtree-server
	UV_PROJECT_ENVIRONMENT=.venv-kernel uv run --no-sync python scripts/kernel_smoke.py

# The driver (`GrpcWorkspaceRuntime`) against the real App Runtime image,
# through `ToolRuntimeContract` — the suite the runtime repo can no longer run,
# since it installs nothing of this product but `tamtree-exec`. Setting the
# image is what turns the suite on, and once on it fails rather than skips: a
# missing image, or one whose `tamtree-exec` is not this checkout's, is red.
CONFORMANCE_IMAGE ?= tamtree-runtime-agent:dev
conformance: ## the driver x ToolRuntimeContract against the App Runtime image (CONFORMANCE_IMAGE)
	TAMTREE_CONFORMANCE_IMAGE=$(CONFORMANCE_IMAGE) uv run pytest -n 0 -q packages/kernel/tests/contracts/test_runtime_image_conformance.py

security-smoke: ## release gate: fire the Code-node hostile payloads at a running instance
	uv run python scripts/security_smoke.py --base-url $${TAMTREE_BASE_URL:-http://localhost:8000}

clients: ## regenerate the typed client SDKs (Python + TS) from the /v1 OpenAPI schema
	bash scripts/gen_clients.sh

clients-check: clients ## fail if the committed clients/ are stale (CI determinism gate)
	git diff --exit-code clients/

eval-ask: ## run the Ask behaviour evals against your own Ask (real model calls; needs make dev + make worker)
	uv run tamtree seed --dev --ask-evals
	uv run python scripts/eval_ask.py $(EVAL_ASK_ARGS)

studio-types: ## regenerate the Studio API (/api) schema snapshot and frontend types (lib/studio-api.gen.ts)
	bash scripts/gen_studio_types.sh

studio-types-check: studio-types ## fail if the committed Studio API schema or frontend types are stale (CI determinism gate)
	git diff --exit-code packages/server/tests/data/openapi_studio.json packages/frontend/src/lib/api/studio-api.gen.ts

PROTO_PKG = packages/runtime-proto
proto: ## regenerate the runtime contract's committed stubs from its .proto
	uv run python -m grpc_tools.protoc -I $(PROTO_PKG)/proto \
		--python_out=$(PROTO_PKG)/src --pyi_out=$(PROTO_PKG)/src --grpc_python_out=$(PROTO_PKG)/src \
		$(PROTO_PKG)/proto/tamtree/runtime/v1/runtime.proto
	uv run pytest -q -n 0 $(PROTO_PKG)/tests

schemas: ## regenerate JSON Schema for every resource kind into schemas/
	uv run python scripts/gen_schemas.py

schemas-check: schemas ## fail if the committed schemas/ are stale (CI determinism gate)
	git diff --exit-code schemas/

plugins-recycle: ## install the declared plugin set into running processes (self-host)
	@echo "== 1/4 render the build input from the declared plugin set =========="
	$(PLUGIN_CLI) plugin export-requirements > $(PLUGIN_REQUIREMENTS)
	@echo "== 2/4 build the image ============================================="
	$(PLUGIN_COMPOSE) build $(PLUGIN_SERVICES)
	@echo "== 3/4 recreate app services ($(PLUGIN_SERVICES)) =================="
	@echo "   Postgres, Redis, Temporal and MinIO are deliberately NOT touched:"
	@echo "   --no-deps is what keeps a rolling recycle from becoming a restart"
	@echo "   of everything. In-flight runs survive because Temporal activities"
	@echo "   are at-least-once with retries, workflows resume from history, the"
	@echo "   crew harness resumes from its last durable checkpoint, and the API"
	@echo "   sits behind the load balancer."
	@echo "   Caveat, measured: on a SINGLE-container shape there is one replica,"
	@echo "   so expect ~1s of 502 while it restarts. Zero-downtime needs more"
	@echo "   than one app replica (scale overlay / k8s), not more flags."
	$(PLUGIN_COMPOSE) up -d --force-recreate --no-deps $(PLUGIN_SERVICES)
	@echo "== 4/4 wait for every component to report the declared set ========="
	$(PLUGIN_CLI) plugin rollout --wait --timeout $${TAMTREE_RECYCLE_TIMEOUT:-180}

plugins-requirements-check: ## fail if the committed requirements file disagrees with the declared plugin set (needs a DB)
	$(PLUGIN_CLI) plugin export-requirements > /tmp/tamtree-declared-plugins.txt
	diff -u $(PLUGIN_REQUIREMENTS) /tmp/tamtree-declared-plugins.txt

monitoring-sync: ## mirror the canonical alert rules into the chart (Helm cannot read outside its directory)
	cp deploy/monitoring/alerts/tamtree.rules.yml deploy/helm/tamtree/files/alerts/tamtree.rules.yml

monitoring-sync-check: ## fail if the chart's copy of the alert rules has drifted
	diff -u deploy/monitoring/alerts/tamtree.rules.yml deploy/helm/tamtree/files/alerts/tamtree.rules.yml

journey: ## e2e journey: build → run → inspect (needs infra + `make dev` + `make worker`)
	pnpm --filter @tamtree/e2e journey

lint: ## ruff + mypy + import-linter + migration history + pnpm lint/typecheck
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy
	uv run lint-imports
	$(MAKE) --no-print-directory private-imports-check
	$(MAKE) --no-print-directory node-names-check
	$(MAKE) --no-print-directory migrations-check
	$(MAKE) --no-print-directory edition-check
	$(MAKE) --no-print-directory internal-refs-check
	$(MAKE) --no-print-directory sql-composition-check
	$(MAKE) --no-print-directory sql-style-check
	$(MAKE) --no-print-directory workflow-determinism-check
	$(MAKE) --no-print-directory folder-size-check
	$(MAKE) --no-print-directory module-paths-check
	pnpm lint
	pnpm typecheck

# Same check CI runs, so a re-parented migration is caught before the push
# rather than on the PR. Needs an up-to-date origin/main to compare against.
migrations-check: ## fail if this branch edits a migration already on origin/main
	python3 scripts/check_migrations_append_only.py

# A leading underscore stays private: a helper several modules share is lifted
# to a shared module under a public name. Ruff does not see imports inside one
# package, so this reads the source itself.
private-imports-check: ## no private name imported from another module
	python3 scripts/check_private_imports.py

# A node type name is stored in every saved flow that uses it: a literal,
# unique, and the one the registry keys on.
node-names-check: ## node type names are literal, unique and registered
	python3 scripts/check_node_names.py

# Extensions and hosted deployments live in other repositories and the core
# never names them, so this tree builds, tests and ships on its own.
edition-check: ## the core names no extension and no hosted deployment
	python3 scripts/check_edition_boundary.py

# Shipped and CI shell scripts: the installer runs as a user's first command, so
# a quoting mistake there is a broken install. shellcheck ships on the GitHub
# Ubuntu runners; locally install it (e.g. `apt install shellcheck`).
shellcheck: ## shellcheck every shell script in the repository
	shellcheck $$(git ls-files '*.sh')

# Published text says things in plain language: no spec section, task,
# decision or review codes that a reader of this repository cannot look up.
internal-refs-check: ## published text cites no internal codes
	python3 scripts/check_internal_refs.py

# Values reach SQL as bound parameters, never pasted into the text. Reads the
# source with `ast`, so it needs no database and fails before any test runs.
sql-composition-check: ## no value that is not fixed in code is put into text() SQL
	python3 scripts/check_sql_composition.py

# One way to write SQL: CAST(:x AS type), adjacent literals rather than triple
# quotes, upper-case keywords, constants named after their table. The rules are
# in CONTRIBUTING.md ("Writing SQL").
sql-style-check: ## SQL in Python source follows the written style
	python3 scripts/check_sql_style.py

# Temporal replays workflow code, so it must not read the clock, draw a random
# number or do I/O itself. Caught here, from the source, not at replay time.
workflow-determinism-check: ## workflow code makes no non-deterministic call
	python3 scripts/check_workflow_determinism.py

# The flat folders and the oversized files may only shrink: new code goes in a
# subfolder or another module. Caps are in scripts/folder_size_allow.txt.
folder-size-check: ## no listed folder gains files; no source file grows past its line cap
	python3 scripts/check_folder_size.py

# Entry points, uvicorn app paths and mock.patch targets name modules in
# strings, which no import check sees. A module move must keep them right.
module-paths-check: ## every tamtree_* module path written as a string exists
	python3 scripts/check_module_paths.py

test: ## pytest + the JS test suites
	uv run pytest
	pnpm test

# GitHub Actions runs nothing on push (to save minutes), so these are the gates
# now: `make ci` before pushing, `make ci-smoke` before a deploy that touches
# the image or deploy/. Helm (kind), OpenTofu and the live smoke are left to the
# manual GitHub workflows: Actions -> ci / live-smoke -> Run workflow.
COV_GATES := engine:90 kernel:85 ai:85 guardrails:85 evals:85 server:80 nodes:80 runner:80

ci: ## every CI gate that needs no Docker: lint, per-package coverage, JS build, licenses, kernel/wheels, generated files
	$(MAKE) --no-print-directory lint
	$(MAKE) --no-print-directory shellcheck
	$(MAKE) --no-print-directory coverage
	pnpm test
	pnpm build
	pnpm --filter @tamtree/widget size
	pnpm --filter @tamtree/frontend size
	$(MAKE) --no-print-directory license-audit
	$(MAKE) --no-print-directory kernel-smoke
	$(MAKE) --no-print-directory public-wheels-check
	$(MAKE) --no-print-directory clients-check
	$(MAKE) --no-print-directory studio-types-check
	$(MAKE) --no-print-directory schemas-check
	$(MAKE) --no-print-directory migration-heads-check
	$(MAKE) --no-print-directory monitoring-sync-check

coverage: ## pytest per package with the COV_GATES coverage floors (runs them all, then fails if any did)
	@failed=""; for gate in $(COV_GATES); do \
	  pkg=$${gate%%:*}; floor=$${gate##*:}; \
	  echo "== pytest $$pkg (cov >= $$floor%)"; \
	  uv run pytest packages/$$pkg --cov=tamtree_$$pkg --cov-report=term-missing:skip-covered \
	    --cov-fail-under=$$floor || failed="$$failed $$pkg"; \
	done; \
	if [ -n "$$failed" ]; then echo "== coverage FAILED:$$failed"; exit 1; fi

license-audit: ## licence allowlist + license boundary (FSL core, Apache-2.0 perimeter) + n8n package ban
	uv run pip-licenses --from=mixed --format=json --output-file=/tmp/tamtree-py-licenses.json
	pnpm licenses list --json > /tmp/tamtree-js-licenses.json
	uv run python scripts/audit_licenses.py /tmp/tamtree-py-licenses.json /tmp/tamtree-js-licenses.json
	! grep -riE '"n8n|n8n-nodes|@n8n/' pyproject.toml uv.lock pnpm-lock.yaml package.json packages/*/pyproject.toml packages/*/package.json

deps-audit: ## known-vulnerability gate: pip-audit on uv.lock + pnpm audit --prod (high+); accepted advisories in security/audit-ignore.toml (needs network)
	uv run --no-project --python 3.12 python scripts/deps_audit.py

perf-seed: ## build the tamtree_perf scratch DB with a synthetic multi-tenant dataset (PERF_SCALE=0.1 for a quick one)
	uv run python scripts/perf_seed.py --scale $(or $(PERF_SCALE),1.0)

perf-check: ## plan-shape check of the hot queries on the perf-seed data (PERF_STRICT=1 fails on known issues too)
	uv run python scripts/perf_check.py $(if $(PERF_STRICT),--strict,)

# The prod and restore smokes need POSTGRES_PASSWORD, as CI sets it job-wide (ci.yml):
# prod refuses the default, and without it secrets/init.sh writes `tamtree` into
# secrets/*.txt before Compose stops, files it then never overwrites. `?=` lets
# a value from the environment win.
ci-smoke: export POSTGRES_PASSWORD ?= ci-postgres-password-0123456789abcdef
ci-smoke: ## the Docker smokes: build tamtree:ci, base + prod Compose, restore, trivy if installed (run `make infra-down` first)
	docker build -f deploy/docker/Dockerfile -t tamtree:ci .
	TAMTREE_IMAGE=tamtree:ci scripts/compose_smoke.sh base
	TAMTREE_IMAGE=tamtree:ci scripts/compose_smoke.sh prod
	TAMTREE_IMAGE=tamtree:ci scripts/restore_smoke.sh
	cd deploy/docker && COMPOSE_FILE=docker-compose.yml:docker-compose.prod.yml DOMAIN=localhost \
	  TAMTREE_PUBLIC_URL=https://localhost RESTIC_REPOSITORY=/var/backups/repo \
	  docker compose --profile backup down -v >/dev/null 2>&1 || true
	@if command -v trivy >/dev/null; then \
	  trivy image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed --pkg-types os,library tamtree:ci; \
	else echo "== trivy not installed (brew install trivy); image scan skipped"; fi

# Run a release tag as its own isolated local stack (deploy/quick-setup/README.md,
# and "Quick setup from a release tag" in deploy/helm/README.md).
# Each tag gets its own Compose project or namespace (tt-<slug>) and port block
# from 18000, so several tags run at once beside `make dev`. ARGS passes flags
# through, e.g. ARGS="--profile local-ai --rebuild".
SETUP_USAGE = { echo "usage: make $@ TAG=<git tag, e.g. v0.1.0> [ARGS=...]"; exit 2; }

setup-compose: ## run release TAG=<tag> with Docker Compose as an isolated stack (ports from 18000; ARGS=--profile …)
	@test -n "$(TAG)" || $(SETUP_USAGE)
	deploy/quick-setup/compose.sh "$(TAG)" $(ARGS)

setup-helm: ## run release TAG=<tag> with its Helm chart in namespace tt-<slug> on docker-desktop (ARGS=--context …)
	@test -n "$(TAG)" || $(SETUP_USAGE)
	deploy/quick-setup/helm.sh "$(TAG)" $(ARGS)

setup-ls: ## list the quick-setup stacks with their URLs and live status
	@deploy/quick-setup/ls.sh

setup-down: ## stop TAG=<tag>'s quick-setup stack, data kept (ARGS=--purge deletes it; --compose/--helm picks one)
	@test -n "$(TAG)" || $(SETUP_USAGE)
	deploy/quick-setup/down.sh "$(TAG)" $(ARGS)

clean: ## stop the dev infra and delete its volumes (destroys local data)
	$(COMPOSE) down -v

# ─────────────────────────────────────────────────────────────────────────────
# Publishing to PyPI.
#
# Kernel code is never published. What is: `tamtree-exec`, the execution
# core the App Runtime agent installs rather than reimplementing — that is what
# makes "byte-identical output through either driver" a property of the code —
# and `tamtree-plugin-sdk`.
#
# `wheels` deliberately builds into a directory of its own rather than the
# workspace-wide `dist/`: this repo has eleven `tamtree-*` packages, and
# `uv publish dist/*` on a directory holding all of them would claim eleven
# names at once, with no undo. The gate reads the directory, not the intent.
#
# This list is the same decision as `PUBLISHABLE` in scripts/check_publish.py,
# and a test asserts the two agree.
PUBLIC_PACKAGES = tamtree-plugin-sdk tamtree-exec

wheels: ## build the publishable wheel(s) into dist/public
	rm -rf dist/public
	$(foreach pkg,$(PUBLIC_PACKAGES),uv build --package $(pkg) --out-dir dist/public &&) true

public-wheels-check: wheels ## only the public wheels, in a fresh venv — full surface, no kernel, the example plugin's contract tests
	uv run --no-project python scripts/check_public_wheels.py

# PUBLISH_URL is the only knob, and it is deliberately the only one: the gate
# derives the index it *reads* from the URL the upload *writes* to. An earlier
# version took them separately, so a TestPyPI rehearsal was gated by asking
# PyPI — the gate passed and TestPyPI rejected the upload as a duplicate.
PUBLISH_URL ?= https://upload.pypi.org/legacy/

publish-check: ## the gate: right package, installable, right version, not already on the target index
	uv run python scripts/check_publish.py --check-index --publish-url $(PUBLISH_URL)

# Not run by `make gates`, and not run by CI: uploading is a human act with a
# credential, and this target is the last thing that happens before it. It
# refuses to be the thing that surprises anyone — the gate runs first, every
# time, and `uv publish` reads its token from UV_PUBLISH_TOKEN.
publish-wheels: wheels publish-check ## build, gate, then upload dist/public (needs UV_PUBLISH_TOKEN)
	uv publish --publish-url $(PUBLISH_URL) \
	  --check-url $$(uv run --no-project python scripts/check_publish.py --check-url-for $(PUBLISH_URL)) \
	  dist/public/*
