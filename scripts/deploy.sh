#!/usr/bin/env bash
# Deploy the site to a VM behind a Cloudflare Tunnel: pull bookmarks down, build,
# push site + photos, restart. See docs/deployment.md.
#   npm run deploy                 everything
#   npm run deploy -- --no-photos  skip the photo sync (site and bookmarks only)
#
# Reads from the instance .env: DEPLOY_SSH_TARGET (e.g. root@host), PUBLIC_ORIGIN
# (e.g. https://rent.example.com), AUTH_USERNAME, AUTH_PASSWORD, CLOUDFLARE_TUNNEL_TOKEN.
# Only the last four are copied to the VM.
# Re-runnable: rsync only sends what changed and resumes partial photo uploads.
set -euo pipefail
cd "$(dirname "$0")/.."
INSTANCE_DIR=$(cd "${RENT_OPEN_INSTANCE_DIR:-.}" && pwd)
ENV_FILE="$INSTANCE_DIR/.env"
DATA_DIR="$INSTANCE_DIR/data"

REMOTE_DIR=/opt/rent-open
SYNC_PHOTOS=1
for arg in "$@"; do
  case "$arg" in
    --no-photos) SYNC_PHOTOS=0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

env_value() { # read one key from the instance .env without sourcing the whole file
  local line
  line=$(grep -E "^$1=" "$ENV_FILE" | tail -1) || { echo "$1 missing in $ENV_FILE" >&2; exit 1; }
  line=${line#*=}
  line=${line%\"}; line=${line#\"}; line=${line%\'}; line=${line#\'}
  printf '%s' "$line"
}

TARGET=$(env_value DEPLOY_SSH_TARGET)
REMOTE_KEYS=(PUBLIC_ORIGIN AUTH_USERNAME AUTH_PASSWORD CLOUDFLARE_TUNNEL_TOKEN)
for key in "${REMOTE_KEYS[@]}"; do
  value=$(env_value "$key")
  [[ -n "$value" ]] || { echo "$key is empty in .env" >&2; exit 1; }
  [[ "$value" != *"'"* && "$value" != *$'\n'* ]] || { echo "$key must not contain a single quote" >&2; exit 1; }
done

step() { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"; }
SSH=(ssh -o BatchMode=yes -o ConnectTimeout=15 "$TARGET")
# -rlt (not -a): no owner/group/permission copying, so files land root-owned with the VM's
# default modes (644/755); works with both GNU rsync and macOS openrsync.
RSYNC=(rsync -rltz --partial -e "ssh -o BatchMode=yes")

step "prepare $REMOTE_DIR"
"${SSH[@]}" "set -e; mkdir -p $REMOTE_DIR/site $REMOTE_DIR/photos $REMOTE_DIR/data $REMOTE_DIR/server;
  chmod 700 $REMOTE_DIR; chown 1000:1000 $REMOTE_DIR/data; chmod 700 $REMOTE_DIR/data"

# Bookmarks are edited on the live site, so the VM copy is the original: pull it down
# Only the very first deploy pushes the local copy up.
if "${SSH[@]}" "test -f $REMOTE_DIR/data/bookmarks.json"; then
  step "pull bookmarks"
  mkdir -p "$DATA_DIR"
  rsync -t -e "ssh -o BatchMode=yes" "$TARGET:$REMOTE_DIR/data/bookmarks.json" "$DATA_DIR/bookmarks.json"
else
  step "first deploy: push local bookmarks"
  mkdir -p "$DATA_DIR"
  [[ -f "$DATA_DIR/bookmarks.json" ]] || printf '{"version":1,"categories":[],"items":{}}\n' > "$DATA_DIR/bookmarks.json"
  "${RSYNC[@]}" "$DATA_DIR/bookmarks.json" "$TARGET:$REMOTE_DIR/data/bookmarks.json"
  "${SSH[@]}" "chown 1000:1000 $REMOTE_DIR/data/bookmarks.json && chmod 600 $REMOTE_DIR/data/bookmarks.json"
fi

step "build"
export RENT_OPEN_INSTANCE_DIR="$INSTANCE_DIR"
npm run build >/dev/null

step "push site"
"${RSYNC[@]}" --delete-after --delay-updates dist/ "$TARGET:$REMOTE_DIR/site/"

if [[ $SYNC_PHOTOS == 1 ]]; then
  step "push photos (incremental)"
  "${RSYNC[@]}" --delete "$DATA_DIR/listing-photos/" "$TARGET:$REMOTE_DIR/photos/"
fi

step "push server and compose"
"${RSYNC[@]}" server/server.mjs server/Dockerfile "$TARGET:$REMOTE_DIR/server/"
"${RSYNC[@]}" deploy/compose.yml "$TARGET:$REMOTE_DIR/compose.yml"

step "write remote .env (${#REMOTE_KEYS[@]} keys, mode 600)"
{
  for key in "${REMOTE_KEYS[@]}"; do
    printf "%s='%s'\n" "$key" "$(env_value "$key")"
  done
} | "${SSH[@]}" "umask 077; cat > $REMOTE_DIR/.env.tmp && mv $REMOTE_DIR/.env.tmp $REMOTE_DIR/.env"

step "restart containers"
"${SSH[@]}" "cd $REMOTE_DIR && docker compose up -d --build --remove-orphans --wait --wait-timeout 90 >/dev/null 2>&1 || (docker compose ps; exit 1)"

step "check"
"${SSH[@]}" "set -e
  login=\$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18027/login)
  root=\$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18027/)
  api=\$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:18027/api/bookmarks)
  echo \"  /login \$login (want 200), / \$root (want 303), /api/bookmarks \$api (want 401)\"
  [ \"\$login\" = 200 ] && [ \"\$root\" = 303 ] && [ \"\$api\" = 401 ]"
step "done: $(env_value PUBLIC_ORIGIN)"
