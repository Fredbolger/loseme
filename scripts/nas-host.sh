#!/usr/bin/env bash
# Runs on the NAS, in the deploy directory (DEPLOY-002, DEPLOY-003). Copied
# there by scripts/deploy on MasterMind together with the Compose files;
# not meant to be run by hand, but it can be:
#
#   bash nas-host.sh deploy <tag> [--restore]
#
# Pulls the tag, stops the stack, backs up the metadata and Qdrant volumes
# into LOSEME_BACKUP_DIR from .env, default ./backups (named after the tag
# that was running; the newest LOSEME_KEEP_BACKUPS kept), optionally restores the newest backup taken while <tag> ran,
# writes LOSEME_TAG into .env, starts the stack and waits until
# GET /version reports the tag's version and commit.
set -euo pipefail
cd "$(dirname "$0")"

KEEP_BACKUPS=${LOSEME_KEEP_BACKUPS:-5}
WAIT_SECONDS=${LOSEME_DEPLOY_WAIT_SECONDS:-300}
POLL_SECONDS=${LOSEME_DEPLOY_POLL_SECONDS:-5}
VERSION_URL=${LOSEME_VERSION_URL:-http://localhost:8000/version}

die() { echo "nas-host: $*" >&2; exit 1; }

[ "${1:-}" = deploy ] || die "usage: nas-host.sh deploy <tag> [--restore]"
tag=${2:-}
[ -n "$tag" ] || die "usage: nas-host.sh deploy <tag> [--restore]"
restore=false
[ "${3:-}" = --restore ] && restore=true
[ -f .env ] || die "no .env in $PWD (see README, 'Deploying to the NAS')"
for env_file in .env .env.server .env.client; do
  [ -r "$env_file" ] || die "$PWD/$env_file is missing or not readable by $(id -un) (chown it to this user); nothing changed"
done

# The tag and project from .env, as Compose reads them.
env_value() { sed -n "s/^$1=//p" .env | tail -n 1; }
running=$(env_value LOSEME_TAG)
project=$(env_value COMPOSE_PROJECT_NAME)
project=${project:-loseme}
case "$(env_value LOSEME_REGISTRY)" in
  *://*) die "LOSEME_REGISTRY in $PWD/.env must not start with http:// or https:// (e.g. gitea.example.lan/owner/); nothing changed" ;;
esac
# Backups go to LOSEME_BACKUP_DIR from .env (e.g. a backup disk), else ./backups.
BACKUP_DIR=$(env_value LOSEME_BACKUP_DIR)
BACKUP_DIR=${BACKUP_DIR:-$PWD/backups}
volumes=(metadata qdrant_data)

compose() { docker compose -f docker-compose.server.yml -f docker-compose.client.yml "$@"; }

# --restore needs a backup taken while the target tag ran; check before
# changing anything.
restore_file=
if $restore; then
  restore_file=$(ls "$BACKUP_DIR" 2>/dev/null | grep -E -- "-${tag//./\\.}\.tar\.gz$" | sort | tail -n 1 || true)
  [ -n "$restore_file" ] || die "no backup taken while $tag was running in $BACKUP_DIR; nothing changed"
fi

echo "nas-host: pulling $tag"
LOSEME_TAG=$tag compose pull

echo "nas-host: stopping ${running:-the stack}"
compose down

mkdir -p "$BACKUP_DIR"
if [ -n "$running" ]; then
  backup="$(date -u +%Y%m%dT%H%M%SZ)-$running.tar.gz"
  echo "nas-host: backing up to backups/$backup"
  docker run --rm \
    -v "${project}_metadata:/backup/metadata:ro" \
    -v "${project}_qdrant_data:/backup/qdrant_data:ro" \
    -v "$BACKUP_DIR:/out" \
    alpine tar czf "/out/$backup" -C /backup "${volumes[@]}"
  # Keep the newest backups; names start with the UTC time, so they sort.
  { ls "$BACKUP_DIR" | grep -E '\.tar\.gz$' || true; } | sort | head -n -"$KEEP_BACKUPS" | while read -r old; do
    echo "nas-host: deleting old backup backups/$old"
    rm -f "$BACKUP_DIR/$old"
  done
else
  echo "nas-host: no tag was running, no backup"
fi

if $restore; then
  echo "nas-host: restoring backups/$restore_file"
  docker run --rm \
    -v "${project}_metadata:/restore/metadata" \
    -v "${project}_qdrant_data:/restore/qdrant_data" \
    -v "$BACKUP_DIR:/in:ro" \
    alpine sh -c "find /restore/metadata /restore/qdrant_data -mindepth 1 -delete && tar xzf '/in/$restore_file' -C /restore"
fi

if grep -q '^LOSEME_TAG=' .env; then
  sed -i "s/^LOSEME_TAG=.*/LOSEME_TAG=$tag/" .env
else
  echo "LOSEME_TAG=$tag" >> .env
fi

echo "nas-host: starting $tag"
compose up -d

version=${tag%-*}
commit=${tag##*-}
deadline=$((SECONDS + WAIT_SECONDS))
while :; do
  answer=$(curl -fsS "$VERSION_URL" 2>/dev/null || true)
  if printf '%s' "$answer" | grep -Eq "\"version\": *\"$version\"" &&
     printf '%s' "$answer" | grep -Eq "\"commit\": *\"$commit\""; then
    echo "nas-host: deployed $tag: $answer"
    exit 0
  fi
  [ "$SECONDS" -lt "$deadline" ] || break
  sleep "$POLL_SECONDS"
done

echo "nas-host: the server did not report $tag within ${WAIT_SECONDS}s (last answer: ${answer:-none})" >&2
echo "nas-host: last server log lines:" >&2
compose logs --tail 30 server >&2 || true
if [ -n "$running" ]; then
  echo "nas-host: to roll back: scripts/deploy nas $running --restore" >&2
fi
exit 1
