#!/bin/bash


FILE=/home/dima/python-proj/Nibulon/vehicle_monitor_app_2/video_06_07_08_rsync/cam_5019_20260714_060000__20260714_210000.mp4
N=10

DEST_DIR=./video_20260714

if [ ! -d "$DEST_DIR" ]; then
  mkdir -p "$DEST_DIR"
fi

base=$(basename "$FILE" .mp4)
start=${base#cam_5019_}; start=${start%%__*}
startsec=$(date -u -d "${start:0:4}-${start:4:2}-${start:6:2} ${start:9:2}:${start:11:2}:${start:13:2}" +%s)
dur=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$FILE"); dur=${dur%.*}
seg=$(( (dur + N - 1) / N ))
for i in $(seq 0 $((N-1))); do
  off=$(( i * seg ))
  s=$(date -u -d "@$(( startsec + off ))" +%Y%m%d_%H%M%S)
  e=$(date -u -d "@$(( startsec + off + seg ))" +%Y%m%d_%H%M%S)
  ffmpeg -v error -ss "$off" -t "$seg" -i "$FILE" -c copy "$DEST_DIR/cam_5019_${s}__${e}.mp4"
done
