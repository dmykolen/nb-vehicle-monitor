#!/bin/bash

DEST_DIR='/home/dima/python-proj/Nibulon/vehicle_monitor_app_2/video_06_07_08_rsync'

# mkdir -p ~/python-proj/Nibulon/vehicle_monitor_app_2/video_06_07_08

rsync -a \
  --partial \
  --append-verify \
  --info=progress2 \
  -e "ssh \
      -i /home/dima/CREDENTIALS/mykolenko.pem \
      -T \
      -o Compression=no \
      -o ServerAliveInterval=30 \
      -o ServerAliveCountMax=10" \
  mykolenko@192.168.210.36:~/video_elevator_road/ "$DEST_DIR"