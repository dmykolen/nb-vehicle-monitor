# Автоматизований процес обробки відео

## Поточна архітектура

- Detector на локальному ПК і web UI на remote host напряму працюють з
  PostgreSQL `192.168.210.36:5432/nibulon`.
- Усі таблиці проєкту ізольовані в схемі `vehicle_monitor`; код встановлює її
  як єдиний PostgreSQL `search_path` через `VM_DB_SCHEMA`.
- SSH tunnel і окремий PostgreSQL container не використовуються.
- Web UI працює в Docker container `vehicle-monitor-webui-webui-1`.
- Remote `~/nb-vehicle-monitor/data` bind-mounted у container як `/app/data`,
  тому завантажені через rsync evidence одразу доступні UI.
- `upload_rsync.sh` передає лише `data/evidence/` і `data/logs/`; БД він не
  копіює, не замінює і не видаляє.

Локальний `.env` та remote `.env.webui` містять:

```dotenv
VM_DB_URL=postgresql://USER:PASSWORD@192.168.210.36:5432/nibulon
VM_DB_SCHEMA=vehicle_monitor
```

Файли з реальним паролем мають mode `0600` і не відстежуються Git.

## Щоденний запуск

```bash
./process_new_videos.sh
```

Одна команда:

1. робить preflight SSH/VPN, PostgreSQL, GPU `0,1`, показує стартові events та
   remote evidence;
2. спочатку завершує вже локальний backlog і перервані pending exports;
3. знаходить завершені cron-експорти в remote `~/download-video` (файл не
   відкритий процесом, старший за 15 хв і проходить `ffprobe`) та переносить їх
   у remote `~/video_elevator_road`;
4. перевіряє вільний диск і продовжує download `.mp4` через rsync;
5. автоматично ділить новий export без перекриття частин;
6. запускає/resume batch на GPU `0,1` із 8 CPU threads;
7. звіряє PostgreSQL `runs/events` і всі локальні evidence;
8. передає evidence/logs та checksum-перевіряє evidence цього export;
9. переносить remote raw у `~/video_elevator_road_processed`;
10. видаляє локальний raw/chunks лише після всіх перевірок;
11. показує фінальні counters і приріст.

Remote UI restart не потрібен: нові рядки одразу з'являються в PostgreSQL, а
зображення стають доступними після rsync.

Корисні варіанти:

```bash
./process_new_videos.sh --date 20260722  # перевірити конкретний день
./process_new_videos.sh --no-download    # використати вже завантажені файли
./process_new_videos.sh --no-upload      # DB пишеться; upload/delete відкладені
./process_new_videos.sh --keep-videos    # upload+verify без local cleanup
./process_new_videos.sh --check          # лише VPN/SSH/DB/GPU та counters
```

`--keep-videos` ставить для export marker `.kept`, тож він не запускається
повторно. Для пізнішого cleanup видаліть відповідний
`data/pipeline-state/*.kept` і запустіть pipeline без цієї опції.

Remote inbox/staging/archive та мінімальний вік завершеного cron-файлу можна
перевизначити через `REMOTE_INBOX_DIR`, `REMOTE_VIDEO_DIR`,
`REMOTE_PROCESSED_VIDEO_DIR` і `REMOTE_READY_AGE_MINUTES`; локальні шляхи —
через `VIDEO_DOWNLOAD_DIR` та `VM_PIPELINE_STATE_DIR`. До
checksum-підтвердження скрипт нічого локально не видаляє. Після успіху
видаляються лише явно перевірені raw export і `.mp4` у відповідному
`video_YYYYMMDD`; evidence/logs залишаються. Несподіваний файл або symlink у
chunk-директорії блокує весь cleanup.

Ручний split, якщо він потрібен окремо:

```bash
./split_long_video.sh video_06_07_08_rsync/cam_5019_20260722_060000__20260722_210000.mp4
```

## Web UI у Docker

Конфігурація знаходиться в `Dockerfile.webui` і `compose.webui.yaml`. Оновлення
вже скопійованого коду на remote host:

```bash
ssh mykolenko@192.168.210.36 -i /home/dima/CREDENTIALS/mykolenko.pem \
  'cd ~/nb-vehicle-monitor && \
   docker compose -p vehicle-monitor-webui -f compose.webui.yaml up -d --build --wait'
```

Container має read-only root filesystem, працює як UID/GID `1002:1002`, а
запис дозволений лише в mounted `data/` та тимчасовий `/tmp`.

## Діагностика

```bash
# UI container і mount
ssh mykolenko@192.168.210.36 -i /home/dima/CREDENTIALS/mykolenko.pem \
  'docker inspect vehicle-monitor-webui-webui-1 \
   --format "{{.State.Status}}/{{.State.Health.Status}} {{json .Mounts}}"'

# API
curl http://192.168.210.36:8077/api/stats

# Локальне пряме підключення detector без запуску обробки
uv run python scripts/pending_exports.py video_06_07_08_rsync
```

Перед видаленням попереднього isolated PostgreSQL створено recovery dump у
remote `~/nb-vehicle-monitor/data/backups/`.
