#!/usr/bin/env bash

set -Eeuo pipefail

SEGMENTS=10
DEST_DIR=""
FILE=""
FORCE=false
WORK_DIR=""

usage() {
  cat <<'EOF'
Usage: ./split_long_video.sh FILE [--segments N] [--dest-dir DIR] [--force]

Splits cam_<id>_YYYYMMDD_HHMMSS__*.mp4 without re-encoding. The default
destination is video_YYYYMMDD. Valid existing segments are skipped.
EOF
}

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
cleanup() { [[ -z "$WORK_DIR" ]] || rm -rf -- "$WORK_DIR"; }
trap cleanup EXIT

while (( $# )); do
  case "$1" in
    --segments) [[ $# -ge 2 ]] || die "--segments requires a value"; SEGMENTS=$2; shift ;;
    --dest-dir) [[ $# -ge 2 ]] || die "--dest-dir requires a value"; DEST_DIR=$2; shift ;;
    --force) FORCE=true ;;
    -h|--help) usage; exit 0 ;;
    -*) die "unknown option: $1" ;;
    *) [[ -z "$FILE" ]] || die "only one input file is allowed"; FILE=$1 ;;
  esac
  shift
done

[[ -n "$FILE" ]] || { usage >&2; exit 2; }
[[ -f "$FILE" ]] || die "file does not exist: $FILE"
[[ "$SEGMENTS" =~ ^[1-9][0-9]*$ ]] || die "segments must be a positive integer"
for command in awk date ffmpeg ffprobe find sort; do
  command -v "$command" >/dev/null || die "required command is not installed: $command"
done

base=$(basename -- "$FILE" .mp4)
[[ "$base" =~ ^(cam_[^_]+)_([0-9]{8})_([0-9]{6})__ ]] \
  || die "expected cam_<id>_YYYYMMDD_HHMMSS__*.mp4 filename"
camera=${BASH_REMATCH[1]}
day=${BASH_REMATCH[2]}
start="${BASH_REMATCH[2]}_${BASH_REMATCH[3]}"
DEST_DIR=${DEST_DIR:-"video_${day}"}
mkdir -p -- "$DEST_DIR"

start_epoch=$(date -u -d "${start:0:4}-${start:4:2}-${start:6:2} ${start:9:2}:${start:11:2}:${start:13:2}" +%s)
duration_raw=$(ffprobe -v error -show_entries format=duration -of csv=p=0 -- "$FILE")
duration=${duration_raw%.*}
[[ "$duration" =~ ^[1-9][0-9]*$ ]] || die "cannot determine video duration: $FILE"
segment_seconds=$(( (duration + SEGMENTS - 1) / SEGMENTS ))

WORK_DIR=$(mktemp -d "${DEST_DIR}/.split.XXXXXX")
ffmpeg -nostdin -v error -i "$FILE" -map 0 -c copy -f segment \
  -segment_time "$segment_seconds" -reset_timestamps 1 \
  "${WORK_DIR}/segment_%03d.mp4"

elapsed_ms=0
mapfile -t parts < <(find "$WORK_DIR" -maxdepth 1 -type f -name 'segment_*.mp4' | sort)
for i in "${!parts[@]}"; do
  part=${parts[$i]}
  part_duration=$(ffprobe -v error -show_entries format=duration -of csv=p=0 -- "$part")
  part_ms=$(LC_ALL=C awk -v seconds="$part_duration" 'BEGIN { printf "%.0f", seconds * 1000 }')
  (( part_ms > 0 )) || die "invalid generated segment: $part"
  start_offset=$(( (elapsed_ms + 500) / 1000 ))
  elapsed_ms=$(( elapsed_ms + part_ms ))
  end_offset=$(( (elapsed_ms + 500) / 1000 ))
  segment_start=$(date -u -d "@$(( start_epoch + start_offset ))" +%Y%m%d_%H%M%S)
  segment_end=$(date -u -d "@$(( start_epoch + end_offset ))" +%Y%m%d_%H%M%S)
  output="${DEST_DIR}/${camera}_${segment_start}__${segment_end}.mp4"
  if ! "$FORCE" && [[ -f "$output" ]] && ffprobe -v error "$output" >/dev/null 2>&1; then
    printf 'skip: %s\n' "$output"
    continue
  fi
  printf 'segment %d/%d: %s\n' "$(( i + 1 ))" "${#parts[@]}" "$output"
  mv -f -- "$part" "$output"
done
