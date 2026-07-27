#!/usr/bin/env bash

set -Eeuo pipefail

readonly SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
readonly DEST_DIR="${VIDEO_DOWNLOAD_DIR:-${SCRIPT_DIR}/video_06_07_08_rsync}"
readonly REMOTE_HOST="${REMOTE_HOST:-mykolenko@192.168.210.36}"
readonly REMOTE_VIDEO_DIR="${REMOTE_VIDEO_DIR:-video_elevator_road}"
readonly REMOTE_INBOX_DIR="${REMOTE_INBOX_DIR:-download-video}"
readonly REMOTE_READY_AGE_MINUTES="${REMOTE_READY_AGE_MINUTES:-15}"
readonly SSH_KEY="${SSH_KEY:-/home/dima/CREDENTIALS/mykolenko.pem}"

[[ -f "$SSH_KEY" ]] || { printf 'ERROR: SSH key not found: %s\n' "$SSH_KEY" >&2; exit 1; }
[[ "$REMOTE_READY_AGE_MINUTES" =~ ^[0-9]+$ ]] \
  || { printf 'ERROR: REMOTE_READY_AGE_MINUTES must be a non-negative integer\n' >&2; exit 1; }
mkdir -p -- "$DEST_DIR"

ssh -i "$SSH_KEY" -T -o BatchMode=yes -o ConnectTimeout=8 \
  -o ServerAliveInterval=30 -o ServerAliveCountMax=10 \
  "$REMOTE_HOST" bash -s -- \
  "$REMOTE_INBOX_DIR" "$REMOTE_VIDEO_DIR" "$REMOTE_READY_AGE_MINUTES" <<'REMOTE'
set -Eeuo pipefail

readonly inbox="$HOME/$1"
readonly archive="$HOME/$2"
readonly min_age_minutes="$3"

[[ -d "$inbox" ]] || { printf 'ERROR: remote inbox does not exist: %s\n' "$inbox" >&2; exit 1; }
command -v ffprobe >/dev/null || { printf 'ERROR: ffprobe is missing on remote host\n' >&2; exit 1; }
mkdir -p -- "$archive"

while IFS= read -r -d '' video; do
  if command -v fuser >/dev/null && fuser -s "$video"; then
    printf 'Skip active remote export: %s\n' "${video##*/}"
    continue
  fi
  if ! ffprobe -v error -show_entries format=duration -of csv=p=0 -- "$video" >/dev/null 2>&1; then
    printf 'Skip incomplete remote export: %s\n' "${video##*/}" >&2
    continue
  fi

  target="$archive/${video##*/}"
  if [[ -e "$target" ]]; then
    if [[ $(stat -c %s -- "$video") == $(stat -c %s -- "$target") ]]; then
      printf 'Remote export already staged: %s\n' "${video##*/}"
    else
      printf 'ERROR: conflicting remote export already exists: %s\n' "$target" >&2
      exit 1
    fi
    continue
  fi

  mv -- "$video" "$target"
  printf 'Staged completed remote export: %s\n' "${video##*/}"
done < <(find "$inbox" -maxdepth 1 -type f -name 'cam_*__*.mp4' \
  -mmin "+$min_age_minutes" -print0)
REMOTE

rsync --archive --human-readable --partial --partial-dir=.rsync-partial \
  --info=progress2,stats2 \
  -e "ssh -i ${SSH_KEY} -T -o BatchMode=yes -o ConnectTimeout=8 -o Compression=no -o ServerAliveInterval=30 -o ServerAliveCountMax=10" \
  "${REMOTE_HOST}:~/${REMOTE_VIDEO_DIR}/" "$DEST_DIR/"
