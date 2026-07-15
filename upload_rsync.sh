#!/usr/bin/env bash
# One-way synchronization of the review data to the server.

set -Eeuo pipefail

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly DATA_DIR="${DATA_DIR:-${SCRIPT_DIR}/data}"
readonly LOCAL_DB="${LOCAL_DB:-${DATA_DIR}/events.db}"
readonly REMOTE_HOST="${REMOTE_HOST:-mykolenko@192.168.210.36}"
readonly REMOTE_DATA_DIR="${REMOTE_DATA_DIR:-nb-vehicle-monitor/data}"
readonly REMOTE_TARGET="${REMOTE_HOST}:~/${REMOTE_DATA_DIR}"
readonly SSH_KEY="${SSH_KEY:-/home/dima/CREDENTIALS/mykolenko.pem}"
readonly LOG_DIR="${SYNC_LOG_DIR:-${SCRIPT_DIR}/.sync-logs}"
readonly LOCK_FILE="${SCRIPT_DIR}/.sync-data.lock"

DELETE_REMOTE=false
DRY_RUN=false
VERIFY=false
SNAPSHOT=""
RUN_LOG=""

usage() {
  cat <<'EOF'
Usage: ./upload_rsync.sh [OPTIONS]

Synchronizes data/evidence/, data/events.db, and data/logs/ to
mykolenko@192.168.210.36:~/nb-vehicle-monitor/data.

Options:
  --delete   Remove remote evidence/log files that were removed locally.
  --dry-run  Show what would change without modifying the remote server.
  --verify   After a successful upload, checksum all transferred data.
  -h, --help Show this help.

Configuration can be overridden with environment variables:
  REMOTE_HOST, REMOTE_DATA_DIR, SSH_KEY, DATA_DIR, LOCAL_DB, SYNC_LOG_DIR.
EOF
}

log() {
  local message="[$(date '+%F %T')] $*"
  printf '%s\n' "$message"
  [[ -n "$RUN_LOG" ]] && printf '%s\n' "$message" >> "$RUN_LOG"
}

die() {
  log "ERROR: $*"
  exit 1
}

cleanup() {
  local status=$?
  [[ -n "$SNAPSHOT" ]] && rm -f -- "$SNAPSHOT"
  (( status == 0 )) || log "Synchronization stopped (exit code ${status}). Re-run this command to resume partial transfers."
}

trap cleanup EXIT

while (( $# )); do
  case "$1" in
    --delete) DELETE_REMOTE=true ;;
    --dry-run) DRY_RUN=true ;;
    --verify) VERIFY=true ;;
    -h|--help) usage; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
  shift
done

for command in rsync ssh sqlite3 flock; do
  command -v "$command" >/dev/null || die "Required command is not installed: ${command}"
done

[[ -f "$SSH_KEY" ]] || die "SSH key does not exist: ${SSH_KEY}"
[[ -f "$LOCAL_DB" ]] || die "Database does not exist: ${LOCAL_DB}"
[[ -d "${DATA_DIR}/evidence" ]] || die "Directory does not exist: ${DATA_DIR}/evidence"
[[ -d "${DATA_DIR}/logs" ]] || die "Directory does not exist: ${DATA_DIR}/logs"

mkdir -p -- "$LOG_DIR"
RUN_LOG="${LOG_DIR}/upload-$(date '+%F_%H-%M-%S').log"

exec 9>"$LOCK_FILE"
flock -n 9 || die "Another upload_rsync.sh process is already running."

readonly -a SSH_COMMAND=(
  ssh
  -i "$SSH_KEY"
  -o BatchMode=yes
  -o Compression=no
  -o ConnectTimeout=15
  -o ServerAliveInterval=30
  -o ServerAliveCountMax=10
  -o StrictHostKeyChecking=accept-new
  -T
)

RSYNC_OPTIONS=(
  --archive
  --human-readable
  --partial
  --partial-dir=.rsync-partial
  --timeout=120
  --info=progress2,stats2
  -e "${SSH_COMMAND[*]}"
)

if "$DELETE_REMOTE"; then
  RSYNC_OPTIONS+=(--delete-delay)
fi

if "$DRY_RUN"; then
  RSYNC_OPTIONS+=(--dry-run)
fi

create_database_snapshot() {
  SNAPSHOT="$(mktemp "${DATA_DIR}/.events.db.sync.XXXXXX")"
  chmod 600 -- "$SNAPSHOT"
  log "Creating a consistent SQLite snapshot of ${LOCAL_DB}"
  sqlite3 "$LOCAL_DB" ".backup '$SNAPSHOT'"
}

prepare_remote_directories() {
  "$DRY_RUN" && return
  log "Checking remote directories on ${REMOTE_HOST}"
  "${SSH_COMMAND[@]}" "$REMOTE_HOST" \
    "mkdir -p -- \"\$HOME/${REMOTE_DATA_DIR}/evidence\" \"\$HOME/${REMOTE_DATA_DIR}/logs\""
}

sync_path() {
  local source=$1
  local destination=$2

  log "Syncing ${source} -> ${destination}"
  rsync "${RSYNC_OPTIONS[@]}" "$source" "$destination" 2>&1 | tee -a "$RUN_LOG"
}

verify_path() {
  local source=$1
  local destination=$2
  local differences

  differences="$(mktemp)"
  rsync --archive --checksum --dry-run --itemize-changes --out-format='%i %n%L' \
    -e "${SSH_COMMAND[*]}" "$source" "$destination" >"$differences"
  if [[ -s "$differences" ]]; then
    tee -a "$RUN_LOG" < "$differences"
    rm -f -- "$differences"
    die "Checksum verification failed for ${destination}"
  fi
  rm -f -- "$differences"
}

log "Starting synchronization to ${REMOTE_TARGET}"
"$DRY_RUN" && log "Dry-run: no files will be changed on the server."
"$DELETE_REMOTE" && log "Remote files absent locally will be deleted after a successful transfer."

create_database_snapshot
prepare_remote_directories

sync_path "${DATA_DIR}/evidence/" "${REMOTE_TARGET}/evidence/"
sync_path "$SNAPSHOT" "${REMOTE_TARGET}/events.db"
sync_path "${DATA_DIR}/logs/" "${REMOTE_TARGET}/logs/"

if "$VERIFY" && ! "$DRY_RUN"; then
  log "Verifying remote checksums (this can take time for evidence)."
  verify_path "${DATA_DIR}/evidence/" "${REMOTE_TARGET}/evidence/"
  verify_path "$SNAPSHOT" "${REMOTE_TARGET}/events.db"
  verify_path "${DATA_DIR}/logs/" "${REMOTE_TARGET}/logs/"
fi

log "Synchronization completed successfully. Log: ${RUN_LOG}"
