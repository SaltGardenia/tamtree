#!/usr/bin/env sh
# Install and start Tamtree from the latest release, with Docker Compose.
#
#   curl -fsSL https://raw.githubusercontent.com/tamtree-ai/tamtree/main/deploy/install.sh | sh
#   curl -fsSL https://raw.githubusercontent.com/tamtree-ai/tamtree/main/deploy/install.sh | sh -s -- --local-ai
#
# It does the README's quick start for you: downloads the release bundle into
# ./tamtree, writes deploy/docker/.env with two fresh secrets (only if there is
# no .env yet, so your keys are never replaced), and runs
# `docker compose up -d --wait`. Running it again upgrades in place.
#
# Options:
#   --local-ai        also run Ollama, so you can use AI models with no API key
#   --version vX.Y.Z  install that release instead of the latest
#   --dir PATH        where to put the `tamtree` folder (default: here)
#   --port N          publish the app on host port N (default: 8000); webhooks
#                     follow on N+1, so two installs can share a box
#   --no-start        download and configure, but don't start anything
#   -h, --help        show this help
set -eu

repo="tamtree-ai/tamtree"
version="latest"
parent="."
local_ai=0
start=1
port=""

say() { printf '%s\n' "$*"; }
usage() {
  cat <<'USAGE'
Install and start Tamtree from the latest release, with Docker Compose.

  install.sh [--local-ai] [--version vX.Y.Z] [--dir PATH] [--port N] [--no-start]

  --local-ai        also run Ollama, so you can use AI models with no API key
  --version vX.Y.Z  install that release instead of the latest
  --dir PATH        where to put the `tamtree` folder (default: here)
  --port N          publish the app on host port N (default: 8000); webhooks on N+1
  --no-start        download and configure, but don't start anything
USAGE
}
fail() { printf 'tamtree install: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --local-ai) local_ai=1 ;;
    --version) [ $# -ge 2 ] || fail "--version needs a value"; version="$2"; shift ;;
    --dir) [ $# -ge 2 ] || fail "--dir needs a value"; parent="$2"; shift ;;
    --port)
      [ $# -ge 2 ] || fail "--port needs a value"
      case "$2" in
        '' | *[!0-9]*) fail "--port needs a number, got: $2" ;;
        # A leading zero reads as octal in some shells, so refuse it here rather
        # than let the comparison below disagree with itself.
        0?*) fail "--port needs a number without leading zeros, got: $2" ;;
      esac
      # The webhook port is N+1, so N must leave room for it.
      if [ "$2" -lt 1 ] || [ "$2" -gt 65534 ]; then
        fail "--port must be between 1 and 65534"
      fi
      port="$2"
      shift
      ;;
    --no-start) start=0 ;;
    -h | --help) usage; exit 0 ;;
    *) fail "unknown option: $1 (try --help)" ;;
  esac
  shift
done

for tool in curl tar openssl docker; do
  command -v "$tool" >/dev/null 2>&1 || fail "$tool is required but was not found"
done
docker compose version >/dev/null 2>&1 \
  || fail "Docker Compose v2 is required ('docker compose version' failed)"
if [ "$start" -eq 1 ]; then
  docker info >/dev/null 2>&1 || fail "Docker is installed but not running; start it and try again"
fi

case "$version" in
  latest) url="https://github.com/$repo/releases/latest/download/tamtree-docker.tar.gz" ;;
  v*) url="https://github.com/$repo/releases/download/$version/tamtree-docker.tar.gz" ;;
  *) url="https://github.com/$repo/releases/download/v$version/tamtree-docker.tar.gz" ;;
esac

mkdir -p "$parent"
cd "$parent"
say "Downloading Tamtree ($version) into $(pwd)/tamtree ..."
curl -fsSL "$url" | tar xz || fail "could not download $url"
cd tamtree/deploy/docker

if [ -f .env ]; then
  say "Keeping your existing .env (your secrets are unchanged)."
else
  umask 077
  printf 'TAMTREE_ROOT_KEY=%s\nTAMTREE_JWT_SECRET=%s\n' \
    "$(openssl rand -base64 32)" "$(openssl rand -base64 32)" > .env
  say "Created .env with two new secrets. Keep it safe: TAMTREE_ROOT_KEY encrypts"
  say "every credential you store, and they can't be recovered without it."
fi

# Only fill in what is not already there, so an existing .env keeps its ports.
if [ -n "$port" ]; then
  grep -q '^TAMTREE_HTTP_PORT=' .env \
    || printf 'TAMTREE_HTTP_PORT=%s\n' "$port" >> .env
  grep -q '^TAMTREE_WEBHOOK_PORT=' .env \
    || printf 'TAMTREE_WEBHOOK_PORT=%s\n' "$((port + 1))" >> .env
  grep -q '^TAMTREE_PUBLIC_URL=' .env \
    || printf 'TAMTREE_PUBLIC_URL=http://localhost:%s\n' "$port" >> .env
fi

# Report the port the compose file will actually publish: --port only fills in
# what .env leaves unset, so an existing value wins over the flag.
env_http_port=$(sed -n 's/^TAMTREE_HTTP_PORT=//p' .env | tail -1)
http_port=${env_http_port:-8000}

if [ "$local_ai" -eq 1 ] && ! grep -q '^COMPOSE_PROFILES=' .env; then
  printf 'COMPOSE_PROFILES=local-ai\n' >> .env
  say "Turned on the bundled Ollama (COMPOSE_PROFILES=local-ai in .env)."
fi

if [ "$start" -eq 0 ]; then
  say ""
  say "Ready. To start: cd $(pwd) && docker compose up -d --wait"
  exit 0
fi

say "Starting Tamtree. The first start pulls the images and takes a minute or two ..."
docker compose up -d --wait

say ""
say "Tamtree is running."
say "  1. Create your account: http://localhost:$http_port/register"
say "  2. Add a model under Set up -> Models (or skip: workflows without AI steps need none)."
say "  3. Install a template from Library -> Templates and click Plan run."
say ""
say "Stop: cd $(pwd) && docker compose down   (your data is kept)"
say "Docs: https://docs.tamtree.io/"
