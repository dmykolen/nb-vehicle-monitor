1. download .mp4 file(s) from remote host via download_rsync.sh
2. Check in data/events.db max captured_at data and if i have files in video_06_07_08_rsync, which was recorded after max(captured_at) (by name) - then continue to next step, else exit.
3, split with corrrections: edit filename and DEST_DIR in `split_long_video.sh`, then run it.
4. process videos of 1 day `uv run vehicle-monitor-batch --source-dir video_20260711 --devices 0,1 --cpu-threads 8`
5. upload to remote server results of processing: ./upload_rsync.sh