#!/usr/bin/env sh
# Codespaces "Try Tamtree": download the latest release and point it at the
# Codespace's forwarded address. postStartCommand starts it.
set -eu

sh "$(dirname "$0")/../../deploy/install.sh" --dir "$HOME/try" --no-start

env_file="$HOME/try/tamtree/deploy/docker/.env"
if [ -n "${CODESPACE_NAME:-}" ] && ! grep -q '^TAMTREE_PUBLIC_URL=' "$env_file"; then
  domain=${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}
  printf 'TAMTREE_PUBLIC_URL=https://%s-8000.%s\n' "$CODESPACE_NAME" "$domain" >> "$env_file"
fi
