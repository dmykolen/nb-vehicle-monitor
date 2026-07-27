#!/usr/bin/env bash

set -Eeuo pipefail

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly CONFIG_FILE="${VM_PIPELINE_ENV:-${SCRIPT_DIR}/.env}"
readonly LOCK_FILE="${SCRIPT_DIR}/.process-new-videos.lock"

DOWNLOAD=true
UPLOAD=true
KEEP_VIDEOS=false
CHECK_ONLY=false
ONLY_DATE=""
TEMP_FILES=()

usage() {
  cat <<'EOF'
Usage: ./process_new_videos.sh [OPTIONS]

Resumes local backlog first, downloads completed remote exports, splits and
processes them on GPUs 0 and 1, verifies PostgreSQL and evidence checksums on
the remote host, then removes verified local raw videos and chunks.

Options:
  --date YYYYMMDD  Process only a specific export day.
  --no-download    Process already downloaded files without downloading more.
  --no-upload      Do not upload; verified videos are retained locally.
  --keep-videos    Upload and verify, but retain local raw videos and chunks.
  --check          Check SSH/VPN, PostgreSQL, GPUs and show current counts only.
  -h, --help       Show this help.
EOF
}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

cleanup() {
  local status=$?
  for path in "${TEMP_FILES[@]}"; do
    [[ -n "$path" ]] && rm -f -- "$path"
  done
  if (( status != 0 )); then
    printf 'Workflow stopped safely; unverified raw videos and chunks were retained.\n' >&2
  fi
}
trap cleanup EXIT

while (( $# )); do
  case "$1" in
    --date) [[ $# -ge 2 ]] || die "--date requires YYYYMMDD"; ONLY_DATE=$2; shift ;;
    --no-download) DOWNLOAD=false ;;
    --no-upload) UPLOAD=false ;;
    --keep-videos) KEEP_VIDEOS=true ;;
    --check) CHECK_ONLY=true ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
  shift
done
[[ -z "$ONLY_DATE" || "$ONLY_DATE" =~ ^[0-9]{8}$ ]] || die "date must be YYYYMMDD"
[[ -f "$CONFIG_FILE" ]] || die "database configuration is missing: $CONFIG_FILE"
cd -- "$SCRIPT_DIR"

set -a
source "$CONFIG_FILE"
set +a

readonly VIDEO_DIR="${VIDEO_DOWNLOAD_DIR:-${SCRIPT_DIR}/video_06_07_08_rsync}"
readonly STATE_DIR="${VM_PIPELINE_STATE_DIR:-${SCRIPT_DIR}/data/pipeline-state}"
readonly REMOTE_HOST="${REMOTE_HOST:-mykolenko@192.168.210.36}"
readonly REMOTE_VIDEO_DIR="${REMOTE_VIDEO_DIR:-video_elevator_road}"
readonly REMOTE_INBOX_DIR="${REMOTE_INBOX_DIR:-download-video}"
readonly REMOTE_PROCESSED_VIDEO_DIR="${REMOTE_PROCESSED_VIDEO_DIR:-video_elevator_road_processed}"
readonly REMOTE_DATA_DIR="${REMOTE_DATA_DIR:-nb-vehicle-monitor/data}"
readonly SSH_KEY="${SSH_KEY:-/home/dima/CREDENTIALS/mykolenko.pem}"

for command in awk df dirname ffprobe find flock grep mktemp mv nvidia-smi rm \
               rsync sort ssh stat uv; do
  command -v "$command" >/dev/null || die "required command is not installed: $command"
done
for variable in VM_DB_URL VM_DB_SCHEMA; do
  [[ -n "${!variable:-}" ]] || die "$variable is not configured in $CONFIG_FILE"
done
[[ -f "$SSH_KEY" ]] || die "SSH key not found: $SSH_KEY"
for remote_dir in "$REMOTE_VIDEO_DIR" "$REMOTE_INBOX_DIR" \
                  "$REMOTE_PROCESSED_VIDEO_DIR" "$REMOTE_DATA_DIR"; do
  [[ "$remote_dir" =~ ^[A-Za-z0-9._/-]+$ && "$remote_dir" != /* \
     && "/$remote_dir/" != *"/../"* ]] || die "unsafe remote directory: $remote_dir"
done
mkdir -p -- "$VIDEO_DIR" "$STATE_DIR"

exec 9>"$LOCK_FILE"
flock -n 9 || die "another processing workflow is already running"

readonly -a SSH_COMMAND=(
  ssh -i "$SSH_KEY" -T -o BatchMode=yes -o ConnectTimeout=8
  -o ServerAliveInterval=30 -o ServerAliveCountMax=10
)

if ! "${SSH_COMMAND[@]}" "$REMOTE_HOST" true 2>/dev/null; then
  die "cannot reach $REMOTE_HOST over SSH. Enable VPN, then verify the host and SSH key"
fi

gpu_indexes=$(nvidia-smi --query-gpu=index --format=csv,noheader 2>/dev/null) \
  || die "nvidia-smi failed; GPUs are not ready"
for gpu in 0 1; do
  grep -qx "$gpu" <<<"$gpu_indexes" || die "required GPU $gpu is unavailable"
done

db_event_count() {
  uv run python - <<'PY'
import os
from sqlalchemy import text
from vehicle_monitor.db import make_engine

engine = make_engine(os.environ["VM_DB_URL"], os.environ["VM_DB_SCHEMA"])
with engine.connect() as connection:
    print(connection.scalar(text("SELECT count(*) FROM truck_events")))
PY
}

remote_evidence_count() {
  "${SSH_COMMAND[@]}" "$REMOTE_HOST" bash -s -- "$REMOTE_DATA_DIR" <<'REMOTE'
set -Eeuo pipefail
evidence_dir="$HOME/$1/evidence"
[[ -d "$evidence_dir" ]] \
  || { printf 'remote evidence directory does not exist: %s\n' "$evidence_dir" >&2; exit 1; }
find "$evidence_dir" -maxdepth 1 -type f -printf 'x\n' | wc -l
REMOTE
}

snapshot() {
  local label=$1
  local events evidence
  events=$(db_event_count) || die "cannot connect to PostgreSQL; check VPN and VM_DB_URL"
  evidence=$(remote_evidence_count) || die "cannot count remote evidence over SSH"
  [[ "$events" =~ ^[0-9]+$ && "$evidence" =~ ^[0-9]+$ ]] \
    || die "invalid pipeline statistics response"
  printf '%s: PostgreSQL events=%s, remote evidence=%s\n' "$label" "$events" "$evidence"
  SNAPSHOT_EVENTS=$events
  SNAPSHOT_EVIDENCE=$evidence
}

snapshot "START"
readonly START_EVENTS=$SNAPSHOT_EVENTS
readonly START_EVIDENCE=$SNAPSHOT_EVIDENCE
if "$CHECK_ONLY"; then
  printf 'Preflight OK: SSH/VPN, PostgreSQL and GPUs 0,1 are available.\n'
  exit 0
fi

ensure_split_space() {
  local export_file=$1
  local available required size
  size=$(stat -c %s -- "$export_file")
  available=$(df -PB1 -- "$SCRIPT_DIR" | awk 'NR==2 {print $4}')
  required=$(( size + 2 * 1024 * 1024 * 1024 ))
  (( available >= required )) || die \
    "not enough disk space to split $(basename -- "$export_file"): need $required bytes, available $available"
}

ensure_download_space() {
  local available required_bytes=0 name size local_size partial_size remaining remote_listing
  local -A remote_files=()
  remote_listing=$("${SSH_COMMAND[@]}" "$REMOTE_HOST" \
    "find \"\$HOME/${REMOTE_VIDEO_DIR}\" \"\$HOME/${REMOTE_INBOX_DIR}\" \
     -maxdepth 1 -type f -name 'cam_*__*.mp4' -printf '%f\\t%s\\n' 2>/dev/null") \
    || die "cannot inspect pending remote downloads"
  while IFS=$'\t' read -r name size; do
    [[ -n "$name" && "$size" =~ ^[0-9]+$ ]] || continue
    remote_files[$name]=$size
  done <<<"$remote_listing"

  for name in "${!remote_files[@]}"; do
    size=${remote_files[$name]}
    local_size=0
    partial_size=0
    [[ -f "$VIDEO_DIR/$name" ]] && local_size=$(stat -c %s -- "$VIDEO_DIR/$name")
    (( local_size == size )) && continue
    [[ -f "$VIDEO_DIR/.rsync-partial/$name" ]] \
      && partial_size=$(stat -c %s -- "$VIDEO_DIR/.rsync-partial/$name")
    remaining=$(( size - partial_size ))
    (( remaining > 0 )) && required_bytes=$(( required_bytes + remaining ))
  done

  available=$(df -PB1 -- "$SCRIPT_DIR" | awk 'NR==2 {print $4}')
  required_bytes=$(( required_bytes + 2 * 1024 * 1024 * 1024 ))
  (( available >= required_bytes )) || die \
    "not enough disk space for pending downloads: need $required_bytes bytes including reserve, available $available"
}

collect_exports() {
  local planner_output
  local -a planner=(
    uv run python scripts/pending_exports.py "$VIDEO_DIR" --state-dir "$STATE_DIR"
  )
  [[ -n "$ONLY_DATE" ]] && planner+=(--date "$ONLY_DATE")
  planner_output=$("${planner[@]}") \
    || die "failed to determine pending exports; no video was processed or deleted"
  exports=()
  [[ -z "$planner_output" ]] || mapfile -t exports <<<"$planner_output"
}

archive_remote_export() {
  local export_file=$1
  local filename size
  filename=$(basename -- "$export_file")
  size=$(stat -c %s -- "$export_file")
  "${SSH_COMMAND[@]}" "$REMOTE_HOST" bash -s -- \
    "$REMOTE_VIDEO_DIR" "$REMOTE_PROCESSED_VIDEO_DIR" "$filename" "$size" <<'REMOTE'
set -Eeuo pipefail
source_file="$HOME/$1/$3"
archive_dir="$HOME/$2"
archived_file="$archive_dir/$3"
expected_size="$4"
mkdir -p -- "$archive_dir"
if [[ -f "$source_file" ]]; then
  [[ $(stat -c %s -- "$source_file") == "$expected_size" ]] \
    || { printf 'remote raw size mismatch: %s\n' "$source_file" >&2; exit 1; }
  [[ ! -e "$archived_file" ]] \
    || { printf 'remote processed archive already contains: %s\n' "$archived_file" >&2; exit 1; }
  mv -- "$source_file" "$archived_file"
elif [[ -f "$archived_file" ]]; then
  [[ $(stat -c %s -- "$archived_file") == "$expected_size" ]] \
    || { printf 'archived remote raw size mismatch: %s\n' "$archived_file" >&2; exit 1; }
else
  printf 'Remote raw is missing from both staging and processed archive: %s\n' "$3" >&2
  exit 1
fi
REMOTE
}

process_export() {
  local export_file=$1 day output_dir marker kept_marker manifest valid_chunks
  local -a parts=() verify_command=()
  local filename
  filename=$(basename -- "$export_file")
  [[ "$filename" =~ ^cam_[^_]+_([0-9]{8})_[0-9]{6}__[0-9]{8}_[0-9]{6}\.mp4$ ]] \
    || die "unexpected raw export filename: $filename"
  day=${BASH_REMATCH[1]}
  output_dir="video_${day}"
  marker="$STATE_DIR/${filename%.mp4}.pending"
  kept_marker="$STATE_DIR/${filename%.mp4}.kept"
  [[ -f "$marker" ]] || printf '%s\n' "$export_file" >"$marker"

  valid_chunks=0
  if compgen -G "${output_dir}/cam_*__*.mp4" >/dev/null; then
    mapfile -d '' -t parts < <(
      find "$output_dir" -maxdepth 1 -type f -name 'cam_*__*.mp4' -print0 | sort -z
    )
    if (( ${#parts[@]} == 10 )); then
      valid_chunks=1
      for part in "${parts[@]}"; do
        ffprobe -v error -- "$part" >/dev/null 2>&1 || { valid_chunks=0; break; }
      done
    fi
  fi
  if (( valid_chunks )); then
    printf 'Reuse existing segments in %s; batch will resume unfinished files.\n' "$output_dir"
  else
    ensure_split_space "$export_file"
    "${SCRIPT_DIR}/split_long_video.sh" "$export_file" --dest-dir "$output_dir"
  fi
  mapfile -d '' -t parts < <(
    find "$output_dir" -maxdepth 1 -type f -name 'cam_*__*.mp4' -print0 | sort -z
  )
  (( ${#parts[@]} > 0 )) || die "no chunks found after split: $output_dir"

  uv run vehicle-monitor-batch \
    --source-dir "$output_dir" \
    --devices '[0,1]' \
    --cpu-threads 8

  manifest=$(mktemp "${STATE_DIR}/evidence.XXXXXX")
  TEMP_FILES+=("$manifest")
  verify_command=(
    uv run python scripts/verify_processed_export.py
    --evidence-list "$manifest"
    --evidence-dir "${VM_EVIDENCE_DIR:-data/evidence}"
  )
  for part in "${parts[@]}"; do
    verify_command+=(--source "$part")
  done
  "${verify_command[@]}"

  if ! "$UPLOAD"; then
    printf 'Upload disabled; verified local videos are retained and marked pending.\n'
    return
  fi
  "${SCRIPT_DIR}/upload_rsync.sh" --verify-files-from "$manifest"
  archive_remote_export "$export_file"

  if "$KEEP_VIDEOS"; then
    mv -- "$marker" "$kept_marker"
    printf 'Remote upload verified; --keep-videos retains local raw and chunks.\n'
  else
    uv run python scripts/delete_verified_videos.py \
      --raw "$export_file" \
      --chunk-dir "$output_dir" \
      --download-dir "$VIDEO_DIR" \
      --state-dir "$STATE_DIR" \
      --marker "$marker" \
      --project-dir "$SCRIPT_DIR"
  fi
}

process_local_backlog() {
  local heading=$1 export_file
  printf '%s\n' "$heading"
  collect_exports
  if (( ${#exports[@]} == 0 )); then
    printf 'No local archive exports require processing.\n'
    return
  fi
  printf 'Pending local exports: %d\n' "${#exports[@]}"
  for export_file in "${exports[@]}"; do
    process_export "$export_file"
  done
}

# Free space from interrupted/local work before downloading another large export.
process_local_backlog "Checking already downloaded backlog..."
if "$DOWNLOAD"; then
  ensure_download_space
  "${SCRIPT_DIR}/download_rsync.sh"
  process_local_backlog "Checking newly downloaded exports..."
fi

snapshot "END"
printf 'GROWTH: PostgreSQL events=%+d, remote evidence=%+d\n' \
  "$(( SNAPSHOT_EVENTS - START_EVENTS ))" \
  "$(( SNAPSHOT_EVIDENCE - START_EVIDENCE ))"
printf 'Workflow completed. PostgreSQL and the remote UI are current.\n'
