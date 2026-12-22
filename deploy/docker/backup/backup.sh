#!/bin/sh
# Nightly backup: dump both databases, then restic the dumps and the
# object store to an encrypted, deduplicated, off-box repository.
#
# Run by supercronic on BACKUP_CRON, or by hand:
#   docker compose --profile backup run --rm backup backup.sh
#
# Exits non-zero and loudly on any failure. A backup job that fails quietly is
# worse than no backup job, because it also removes the reason to worry.
set -eu

: "${RESTIC_REPOSITORY:?set RESTIC_REPOSITORY (e.g. s3:https://s3.example.com/tamtree-backups)}"
: "${RESTIC_PASSWORD_FILE:?set RESTIC_PASSWORD_FILE — the repository encryption key}"

STAGING="${BACKUP_STAGING:-/var/backups/tamtree}"
OBJECTS_DIR="${BACKUP_OBJECTS_DIR:-/data/objects}"
KEEP_DAILY="${BACKUP_KEEP_DAILY:-7}"
KEEP_WEEKLY="${BACKUP_KEEP_WEEKLY:-4}"
KEEP_MONTHLY="${BACKUP_KEEP_MONTHLY:-6}"
LAST_SUCCESS="${BACKUP_LAST_SUCCESS:-/var/backups/tamtree/last_success}"

log() { echo "[backup $(date -u +%Y-%m-%dT%H:%M:%SZ)] $*"; }
fail() { echo "[backup ERROR] $*" >&2; exit 1; }

# Same `*_FILE` indirection the application uses: the compose overlay
# hands this container a mounted file, not a value, so that `docker inspect` on
# a container holding every credential in the deployment shows paths. restic
# reads RESTIC_PASSWORD_FILE natively; this is the half restic does not do.
read_secret_file() {
  var="$1"
  eval "current=\${$var:-}"
  eval "path=\${${var}_FILE:-}"
  if [ -z "${current}" ] && [ -n "${path}" ]; then
    [ -r "${path}" ] || fail "${var}_FILE is set but ${path} is not readable"
    eval "export ${var}=\"$(cat "${path}")\""
  fi
}

read_secret_file TAMTREE_DATABASE_URL

# The OWNER connection, deliberately. Migration 0048 creates the `threads`
# schema owned by tamtree_threads with no grant to the app or engine roles, so a
# dump taken as the app role SUCCEEDS and silently omits every conversation.
# That is the failure that stays invisible until a restore, so the URL is
# asserted rather than assumed.
: "${TAMTREE_DATABASE_URL:?set TAMTREE_DATABASE_URL — the OWNER connection, not a runtime role}"
case "${TAMTREE_DATABASE_URL}" in
  *tamtree_app:*|*tamtree_engine:*|*tamtree_threads:*)
    fail "TAMTREE_DATABASE_URL points at a runtime role. Dump as the owner or you
      will silently lose the threads schema (conversation state)." ;;
esac

# SQLAlchemy-style URLs carry a driver suffix that libpq does not understand.
pg_url() { echo "$1" | sed 's|postgresql+asyncpg://|postgresql://|; s|postgres+asyncpg://|postgresql://|'; }

APP_URL="$(pg_url "${TAMTREE_DATABASE_URL}")"
# Temporal keeps its own databases on the same server in this shape. Losing them
# loses in-flight workflow state — the app database alone does not restore a
# working system.
TEMPORAL_DB="${BACKUP_TEMPORAL_DB:-temporal}"
TEMPORAL_URL="$(echo "${APP_URL}" | sed "s|/[^/?]*\(?.*\)\{0,1\}$|/${TEMPORAL_DB}|")"

mkdir -p "${STAGING}"
rm -f "${STAGING}"/*.dump

log "dumping the app database"
# -Fc: the custom format, so pg_restore can be selective and parallel later.
pg_dump -Fc --no-password --file="${STAGING}/app.dump" "${APP_URL}" \
  || fail "app database dump failed"

log "dumping the Temporal database"
pg_dump -Fc --no-password --file="${STAGING}/temporal.dump" "${TEMPORAL_URL}" \
  || log "WARNING: Temporal dump failed — continuing with the app dump only. \
Restoring without it loses in-flight workflow state; investigate before relying on this snapshot."

# Assert coverage rather than trusting it. Both of these have been silently
# missing from a dump before, and neither is visible until a restore.
log "verifying dump coverage"
pg_restore --list "${STAGING}/app.dump" > "${STAGING}/app.toc" || fail "unreadable app dump"
grep -q 'SCHEMA - threads' "${STAGING}/app.toc" \
  || fail "the app dump contains no 'threads' schema — conversation state is missing.
      This means the dump ran as a role that cannot see it (see the owner check above)."
grep -q 'plugin_set_revisions' "${STAGING}/app.toc" \
  || fail "the app dump contains no plugin_set_revisions — the record of which plugin
      set this instance was asked to run would not survive a restore."
rm -f "${STAGING}/app.toc"

if [ ! -d "${OBJECTS_DIR}" ]; then
  log "NOTE: ${OBJECTS_DIR} is absent — assuming an s3:// object store, which your
      provider backs up (versioning/replication). Only the dumps are in this snapshot."
  OBJECTS_ARG=""
else
  OBJECTS_ARG="${OBJECTS_DIR}"
fi

# init is idempotent-ish: it fails when the repo exists, which is the normal case.
restic snapshots >/dev/null 2>&1 || {
  log "initialising the restic repository"
  restic init || fail "restic init failed"
}

log "backing up dumps${OBJECTS_ARG:+ and objects}"
# --host keeps snapshots from this deployment grouped when several share a repo.
# OBJECTS_ARG is empty when the objects live in s3, and restic would read an
# empty argument as a bogus path, so the unquoted expansion is deliberate: it
# either vanishes or arrives as one path.
# shellcheck disable=SC2086
restic backup --host "${BACKUP_HOST:-tamtree}" --tag tamtree \
  "${STAGING}" ${OBJECTS_ARG} || fail "restic backup failed"

log "pruning to ${KEEP_DAILY}d/${KEEP_WEEKLY}w/${KEEP_MONTHLY}m"
restic forget --host "${BACKUP_HOST:-tamtree}" \
  --keep-daily "${KEEP_DAILY}" \
  --keep-weekly "${KEEP_WEEKLY}" \
  --keep-monthly "${KEEP_MONTHLY}" \
  --prune || fail "restic forget/prune failed"

# The freshness marker the alert reads. Written last, so its mtime means "a
# backup completed", not "a backup started".
date -u +%Y-%m-%dT%H:%M:%SZ > "${LAST_SUCCESS}"
log "done — marker at ${LAST_SUCCESS}"
