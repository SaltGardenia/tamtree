# syntax=docker/dockerfile:1
#  production image (role-via-command): one image for every role —
# `docker run tamtree:… api|webhook|worker|db upgrade|seed`. The studio SPA is
# built in and served by the api role (api service = server + frontend
# static, via TAMTREE_STATIC_DIR). Migrations are NOT run at boot; operators
# run `tamtree db upgrade` as a job/init container.
#
# Build from the repo root:
#   DOCKER_BUILDKIT=1 docker build -f deploy/docker/Dockerfile -t tamtree:dev.

# ---- Stage 1: studio SPA + embeddable widget (Vite) ------------------------
# Pinned to the BUILD platform, not the target: this stage emits static JS/CSS,
# which is identical whatever the image will run on. Without the pin a
# multi-arch build (release.yml builds amd64 + arm64) would run the whole
# pnpm+Vite pipeline a second time under QEMU for no different output — the
# single slowest thing in the build. The runtime stage stays target-native.
FROM --platform=$BUILDPLATFORM node:22-alpine AS frontend
WORKDIR /src
RUN corepack enable
# Manifests first so the pnpm store layer caches across source-only changes.
# --frozen-lockfile validates every workspace importer, so widget/e2e
# manifests must be present even though only the frontend + widget are built.
COPY package.json pnpm-workspace.yaml pnpm-lock.yaml ./
COPY packages/frontend/package.json packages/frontend/
COPY packages/widget/package.json packages/widget/
COPY e2e/package.json e2e/
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile --filter @tamtree/frontend --filter @tamtree/widget
COPY packages/frontend packages/frontend
COPY packages/widget packages/widget
RUN pnpm --filter @tamtree/frontend build
# The embed bundle: served at GET /widget.js by the api role.
RUN pnpm --filter @tamtree/widget build

# ---- Stage 2: Python venv (uv workspace, every member) ---------------------
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS python-builder
WORKDIR /app
# --no-editable: workspace members are built into site-packages so the venv
# is self-contained (the runtime stage copies only /app/.venv).
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Manifests first (same layer-caching idea as the frontend stage): resolve and
# install third-party deps before the Tamtree sources invalidate the layer.
COPY pyproject.toml uv.lock ./
COPY packages/engine/pyproject.toml packages/engine/
COPY packages/kernel/pyproject.toml packages/kernel/
COPY packages/exec/pyproject.toml packages/exec/
COPY packages/server/pyproject.toml packages/server/
COPY packages/ai/pyproject.toml packages/ai/
COPY packages/guardrails/pyproject.toml packages/guardrails/
COPY packages/evals/pyproject.toml packages/evals/
COPY packages/nodes/pyproject.toml packages/nodes/
COPY packages/runner/pyproject.toml packages/runner/
COPY packages/plugin-sdk/pyproject.toml packages/plugin-sdk/
COPY packages/runtime-proto/pyproject.toml packages/runtime-proto/
# `uv sync --frozen` resolves the whole workspace, so **every** member in the
# root `[tool.uv.workspace] members` list must be present on disk — including
# the ones this image never installs. Missing one fails the build outright
# ("Distribution not found at: file:///app/packages/<name>"), which is how
# authoring/testkit going uncopied broke the image build. Manifest-only is
# enough for members whose code the image does not ship.
COPY packages/authoring/pyproject.toml packages/authoring/
COPY packages/testkit/pyproject.toml packages/testkit/
COPY plugins/tamtree-embeddings-fastembed/pyproject.toml plugins/tamtree-embeddings-fastembed/
COPY plugins/tamtree-vectorstore-qdrant/pyproject.toml plugins/tamtree-vectorstore-qdrant/
COPY plugins/tamtree-vectorstore-opensearch/pyproject.toml plugins/tamtree-vectorstore-opensearch/
COPY plugins/tamtree-connector-minio/pyproject.toml plugins/tamtree-connector-minio/
COPY plugins/tamtree-social-publish/pyproject.toml plugins/tamtree-social-publish/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --no-install-workspace
COPY packages/engine packages/engine
COPY packages/kernel packages/kernel
COPY packages/exec packages/exec
COPY packages/server packages/server
COPY packages/ai packages/ai
COPY packages/guardrails packages/guardrails
COPY packages/evals packages/evals
COPY packages/nodes packages/nodes
COPY packages/runner packages/runner
COPY packages/plugin-sdk packages/plugin-sdk
# The runtime contract: the wire the app and the code executor talk over.
COPY packages/runtime-proto packages/runtime-proto
# First-party plugins the root project requests as `tamtree-server` extras
# (root pyproject.toml) — the only plugins/ members whose code the image ships.
COPY plugins/tamtree-social-publish plugins/tamtree-social-publish
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---- Stage 2b: third-party plugins (build-time only) ---------------
# Plugin install is a build-time action and this is the only place it happens:
# a plugin runs in-process with the kernel, so the set of loadable code has to
# be part of the artifact that gets reviewed, signed and rolled back. There is
# no runtime install/upload API and no production plugin directory — the
# dev-only `TAMTREE_DEV_PLUGINS_DIR` is refused at a prod boot for the same
# reason. Installing here rather than in the workspace sync above keeps a
# vendored plugin out of `uv.lock` and leaves the sync layer cacheable.
#
# The file is empty by default, so a stock image ships no third-party code.
# Being installed is necessary but not sufficient: every plugin must also be
# named in `TAMTREE_PLUGINS_ALLOWED` or the boot refuses it.
#
# The file is **generated** from the declared plugin set
# (`tamtree plugin export-requirements`) rather than hand-edited. This stage is
# unchanged by that — it consumes the same path; only the file's provenance
# moved. `make plugins-recycle` runs the export, this build, and the rollout
# wait as one step.
COPY deploy/docker/third-party-plugins.txt ./third-party-plugins.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /app/.venv/bin/python --requirement third-party-plugins.txt

# ---- Stage 3: runtime -------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
RUN useradd --system --user-group --home-dir /app --shell /usr/sbin/nologin tamtree \
    && mkdir -p /app \
    && chown tamtree:tamtree /app
WORKDIR /app

# Deno runs JavaScript Code nodes (signed off at). Pinned to an
# exact version and verified against its published checksum — never `latest`,
# never `curl | sh`: a runtime upgrade is a sandbox change, so it has to be a
# reviewable diff gated on the security suite. Bump the version and both sums
# together.
ARG DENO_VERSION=2.9.3
ARG DENO_SHA256_AMD64=8101865641cbede56f08ad19c0a67a87df84bce127fee0d3e3e1f7467717ffa6
ARG DENO_SHA256_ARM64=753937db98a4b56cbbbd26e8f00eb4b789191a229afec93f74bcfa4e79bc2c8b
ARG TARGETARCH
RUN set -eux; \
    apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends ca-certificates curl unzip; \
    case "$TARGETARCH" in \
      amd64) target=x86_64-unknown-linux-gnu; sha="$DENO_SHA256_AMD64" ;; \
      arm64) target=aarch64-unknown-linux-gnu; sha="$DENO_SHA256_ARM64" ;; \
      *) echo "unsupported TARGETARCH: $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    curl -fsSL -o /tmp/deno.zip \
      "https://github.com/denoland/deno/releases/download/v${DENO_VERSION}/deno-${target}.zip"; \
    echo "${sha}  /tmp/deno.zip" | sha256sum -c -; \
    unzip -q /tmp/deno.zip -d /usr/local/bin; \
    chmod 0755 /usr/local/bin/deno; \
    rm /tmp/deno.zip; \
    apt-get purge -y curl unzip && apt-get autoremove -y && rm -rf /var/lib/apt/lists/*; \
    deno --version
# The module cache is written by the package installer (phase 3) only, never
# by a run: user code gets --allow-read on its own scratch dir and nothing else.
ENV DENO_DIR=/app/deno-cache
RUN mkdir -p /app/deno-cache && chown tamtree:tamtree /app/deno-cache

COPY --from=python-builder --chown=tamtree:tamtree /app/.venv /app/.venv
COPY --from=frontend --chown=tamtree:tamtree /src/packages/frontend/dist /app/static
# The widget bundle: served at GET /widget.js for customer embeds.
COPY --from=frontend --chown=tamtree:tamtree \
    /src/packages/widget/dist/tamtree-widget.iife.js /app/widget/tamtree-widget.iife.js
# The gallery + `seed --dev` corpus: a --no-editable install can't
# resolve examples/ relative to the package, so ship it and point at it.
COPY --chown=tamtree:tamtree examples /app/examples
ENV PATH="/app/.venv/bin:$PATH" \
    TAMTREE_STATIC_DIR=/app/static \
    TAMTREE_WIDGET_BUNDLE=/app/widget/tamtree-widget.iife.js \
    TAMTREE_EXAMPLES_DIR=/app/examples
# The Compose object store (`file:///data/objects`) is a named volume, and
# Docker seeds a volume's ownership from the image directory at that path — or
# creates it **root-owned** when the path is absent from the image. The app runs
# as non-root, so without this every run that writes an object dies on
# `PermissionError: [Errno 13] ... '/data/objects/ws'`. Creating it here, owned
# by the runtime user, is what makes the shipped file:// store writable.
RUN mkdir -p /data/objects && chown -R tamtree:tamtree /data
# The Code-node package cache, a named volume shared with `code-exec` (which
# mounts it read-only). Pre-created for the same reason as /data/objects: a
# named volume takes its ownership from the image on first use.
RUN mkdir -p /var/lib/tamtree/packages && chown tamtree:tamtree /var/lib/tamtree/packages
USER tamtree
EXPOSE 8000
# Meaningful for the api role only (the worker serves no HTTP); compose/Helm
# override or drop it for other roles. Python one-liner instead
# of curl so the slim image gains no extra packages.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 CMD \
    ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]
ENTRYPOINT ["tamtree"]
CMD ["api", "--host", "0.0.0.0", "--port", "8000"]
