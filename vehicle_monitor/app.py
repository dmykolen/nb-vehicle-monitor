"""Main loop: ROI band -> hybrid YOLO+motion tracking -> line counter -> database.

Only a configurable band around the monitored road (``roi``) is analysed,
upscaled via ``imgsz``: that keeps the other roads out of the count and makes
the ~30 px distant trucks detectable. Detection is hybrid (see ``hybrid.py``):
YOLO for classes and daylight boxes, frame-difference motion for recall in
dusk/blur, both fused by Ultralytics' BYTETracker. This module decides *when a
crossing counts*, skips night footage, and persists events with the real
capture time.
"""

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import torch
from sqlalchemy import select
from ultralytics.utils.plotting import save_one_box

from .config import REF_SIZE, Settings
from .counter import LineCounter
from .db import Run, TruckEvent, make_session_factory
from .hybrid import HybridTracker

log = logging.getLogger("vehicle_monitor")

GREEN, RED = (60, 220, 60), (0, 0, 255)
CAM_NAME_RE = re.compile(r"_(\d{8})_(\d{6})__")  # cam_5019_20260701_040000__... (UTC)
NIGHT_PROBE_S = 1.0  # how often to re-check brightness while in night mode
NIGHT_ON_PROBES = 5  # consecutive dark probes before night mode engages


def is_stream(source: str) -> bool:
    return source.startswith(("rtsp://", "rtmp://", "http://", "https://"))


def resolve_tracker(name: str) -> str:
    """Allow bundled tracker configs by bare filename, else pass through."""
    bundled = Path(__file__).parent / name
    return str(bundled) if bundled.is_file() else name


def setup_logging(cfg: Settings, prefix: str = "") -> None:
    """Console logging, plus an optional append-mode file handler."""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if cfg.log_file:
        cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(cfg.log_file, mode="a"))
    logging.basicConfig(
        level=cfg.log_level.upper(), force=True,
        format=f"%(asctime)s %(levelname)s {prefix}%(name)s: %(message)s",
        handlers=handlers,
    )


def limit_cpu_threads(n: int) -> None:
    """Cap CPU parallelism so several instances don't peg every core.

    Uncapped, torch (16) + opencv (32) + the HEVC decoder spawn ~100 threads
    per process; two processes on a 32-core box thrash the scheduler and the
    desktop stops responding. ``vid_stride``-heavy GPU work is unaffected.
    """
    cv2.setNumThreads(n)
    torch.set_num_threads(n)


def clear_source(session_factory, source: str) -> int:
    """Delete prior events + evidence files for a source (idempotent re-runs)."""
    with session_factory() as s:
        rows = list(s.scalars(select(TruckEvent).where(TruckEvent.source == source)))
        for e in rows:
            for p in (e.frame_path, e.crop_path):
                Path(p).unlink(missing_ok=True)
            s.delete(e)
        s.commit()
    return len(rows)


def infer_capture_start(source: str, fps: float, frames: float) -> datetime | None:
    """Real-world time of the first frame, best effort, in local time.

    Priority: explicit config > UTC timestamp in an Axxon-export filename >
    file mtime minus duration (camera segments get their mtime when closed).
    """
    p = Path(source)
    if m := CAM_NAME_RE.search(p.name):
        utc = datetime.strptime(f"{m[1]}{m[2]}", "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        return utc.astimezone().replace(tzinfo=None)
    if p.is_file() and fps > 0 and frames > 0:
        end = datetime.fromtimestamp(p.stat().st_mtime)
        return end - timedelta(seconds=frames / fps)
    return None


def annotate(frame, cfg: Settings, boxes, total: int, counted=None):
    """Full-frame view: ROI band, counting line, tracked boxes, running total.

    ``boxes`` rows are (x1, y1, x2, y2, tid, class_name, conf). ``counted``
    marks the vehicle being counted right now: it gets a thick red outline and
    a large class-name label, so the evidence is self-explanatory.
    """
    rx, ry, rw, rh = cfg.roi
    out = frame.copy()
    cv2.rectangle(out, (rx, ry), (rx + rw, ry + rh), (200, 200, 0), 1)
    cv2.line(out, cfg.line[:2], cfg.line[2:], RED, 2)
    for x1, y1, x2, y2, tid, name, conf in boxes:
        if counted is not None and tid == counted:
            cv2.rectangle(out, (x1 - 2, y1 - 2), (x2 + 2, y2 + 2), RED, 2)
            cv2.putText(out, f"COUNTED: {name} {conf:.2f}",
                        (max(x1 - 60, 5), max(y1 - 12, 20)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, RED, 2)
        else:
            cv2.rectangle(out, (x1, y1), (x2, y2), GREEN, 1)
            cv2.putText(out, f"{tid} {name} {conf:.2f}", (x1, y1 - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.4, GREEN, 1)
    cv2.putText(out, f"count: {total}", (10, 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.9, RED, 2)
    return out


def save_evidence(frame, cfg: Settings, boxes, total, box_xyxy, stamp: datetime,
                  source_stem: str, track_id: int):
    """Write annotated full frame + tight crop; returns their paths.

    The name embeds the source file and the capture timestamp, so parallel
    app instances can never collide.
    """
    stem = f"{source_stem}_{stamp:%Y%m%d_%H%M%S}_{stamp.microsecond // 1000:03d}_id{track_id}"
    cfg.evidence_dir.mkdir(parents=True, exist_ok=True)
    frame_path = cfg.evidence_dir / f"{stem}_frame.jpg"
    crop_path = cfg.evidence_dir / f"{stem}_crop.jpg"
    cv2.imwrite(str(frame_path),
                annotate(frame, cfg, boxes, total, counted=track_id))
    save_one_box(box_xyxy, frame.copy(), file=crop_path, gain=1.8, pad=20, BGR=True)
    return str(frame_path), str(crop_path)


def run(cfg: Settings) -> int:
    limit_cpu_threads(cfg.cpu_threads)
    device = cfg.resolved_device()
    session_factory = make_session_factory(cfg.db_url, cfg.db_schema)
    if not is_stream(cfg.source):
        if removed := clear_source(session_factory, cfg.source):
            log.info("re-run: cleared %d prior event(s) for %s", removed, cfg.source)

    cap = cv2.VideoCapture(cfg.source)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open source: {cfg.source}")
    streaming = is_stream(cfg.source)
    fps = cap.get(cv2.CAP_PROP_FPS)
    fps = fps if 0 < fps < 1000 else 12.0  # camera 5019 default
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or REF_SIZE[0]
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or REF_SIZE[1]
    n_frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)

    capture_start = cfg.capture_start
    if capture_start is None and not streaming:
        capture_start = infer_capture_start(cfg.source, fps, n_frames)
    cfg = cfg.scaled_to(w, h)
    log.info("source=%s %dx%d@%.0ffps device=%s roi=%s line=%s capture_start=%s",
             cfg.source, w, h, fps, device, cfg.roi, cfg.line, capture_start)

    hybrid = HybridTracker(cfg, resolve_tracker(cfg.tracker), device, sx=w / REF_SIZE[0])
    counter = LineCounter(cfg.line, cfg.direction, cfg.min_hits,
                          cfg.min_travel_px, cfg.cooldown_s, cfg.dedup_px,
                          cfg.motion_only_min_hits,
                          cfg.motion_only_min_direction_ratio,
                          cfg.motion_only_max_y_std_px,
                          cfg.motion_only_max_gap_s,
                          cfg.motion_only_max_width_px,
                          cfg.max_track_width_px,
                          cfg.large_vehicle_min_hits)
    rx, ry, rw, rh = cfg.roi
    offset = torch.tensor([rx, ry, rx, ry], dtype=torch.float32)
    source_stem = Path(cfg.source).stem if not streaming else "stream"

    with session_factory() as s:
        run_row = Run(source=cfg.source, device=device,
                      capture_start=capture_start)
        s.add(run_row)
        s.commit()
        run_id = run_row.id

    t0 = time.monotonic()
    writer: cv2.VideoWriter | None = None
    frame_idx, processed, total = -1, 0, 0
    night = False
    dark_probes = 0
    probe_every = max(int(fps * NIGHT_PROBE_S), 1)

    while True:
        if not cap.grab():
            break
        frame_idx += 1
        if frame_idx % cfg.vid_stride:
            continue
        if night and frame_idx % probe_every:
            continue  # decode-only fast-forward between brightness probes
        ok, frame = cap.retrieve()
        if not ok:
            break
        # source timestamp: frame-accurate for files, wall-clock for streams
        video_ts = frame_idx / fps if not streaming else time.monotonic() - t0
        band = frame[ry:ry + rh, rx:rx + rw]

        if cfg.night_luma > 0:
            luma = float(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY).mean())
            if luma < cfg.night_luma:
                dark_probes += 1
                if not night and dark_probes >= NIGHT_ON_PROBES:
                    night = True
                    hybrid.reset()
                    counter.reset()
                    log.info("night at %.1f min (luma %.0f): skipping", video_ts / 60, luma)
                if night:
                    continue
            else:
                dark_probes = 0
                if night:
                    night = False
                    log.info("daylight at %.1f min (luma %.0f): resuming", video_ts / 60, luma)

        processed += 1
        boxes = []  # full-frame coords, for annotation
        for tr in hybrid.process(band):
            xyxy = torch.tensor(tr.xyxy) + offset
            x1, y1, x2, y2 = xyxy.tolist()
            if (x2 - x1) * (y2 - y1) < cfg.min_box_area:
                continue  # sub-truck-sized speck: compression noise, birds
            boxes.append((round(x1), round(y1), round(x2), round(y2),
                          tr.track_id, tr.class_name, tr.confidence))

            crossing = counter.update(
                tr.track_id,
                ((x1 + x2) / 2, (y1 + y2) / 2),
                video_ts,
                box_width=x2 - x1,
                # Below 0.10, YOLO is useful class evidence but not sufficient
                # to bypass the stricter motion-trajectory quality gate.
                yolo_confirmed=tr.confidence >= max(cfg.conf, 0.10),
                large_vehicle=tr.class_name in {"truck", "bus"},
            )
            if crossing is None:
                continue
            total += 1
            captured = (capture_start + timedelta(seconds=video_ts)
                        if capture_start else None)
            stamp = captured or datetime.now()
            frame_path, crop_path = save_evidence(
                frame, cfg, boxes, total, xyxy, stamp, source_stem, tr.track_id)
            with session_factory() as s:
                s.add(TruckEvent(
                    captured_at=captured,
                    source=cfg.source,
                    video_ts_s=round(video_ts, 2),
                    frame_index=frame_idx,
                    track_id=tr.track_id,
                    class_id=tr.class_id,
                    class_name=tr.class_name,
                    confidence=round(tr.confidence, 3),
                    direction=cfg.direction,
                    frame_path=frame_path,
                    crop_path=crop_path,
                ))
                s.commit()
            log.info("COUNT #%d: %s conf=%.2f track=%d at %s (%.1fs) -> %s",
                     total, tr.class_name, tr.confidence, tr.track_id,
                     captured or "?", video_ts, crop_path)

        if processed % 300 == 0:
            counter.drop_stale(video_ts)
        if processed % 3600 == 0:
            log.info("%s: %.1f min in, %d counted, %.1fx realtime",
                     source_stem, video_ts / 60, total,
                     video_ts / max(time.monotonic() - t0, 1e-6))

        if cfg.save_video or cfg.show:
            annotated = annotate(frame, cfg, boxes, total)
            if cfg.save_video:
                if writer is None:
                    cfg.save_video.parent.mkdir(parents=True, exist_ok=True)
                    writer = cv2.VideoWriter(str(cfg.save_video),
                                             cv2.VideoWriter_fourcc(*"mp4v"),
                                             max(fps / cfg.vid_stride, 1), (w, h))
                writer.write(annotated)
            if cfg.show:
                cv2.imshow("vehicle-monitor", annotated)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break

    cap.release()
    if writer is not None:
        writer.release()
    cv2.destroyAllWindows()
    with session_factory() as s:
        row = s.get(Run, run_id)
        row.finished_at = datetime.now(timezone.utc)
        row.events = total
        s.commit()
    log.info("finished %s: %d counted in %.1f min wall time",
             cfg.source, total, (time.monotonic() - t0) / 60)
    return total


def main() -> None:
    cfg = Settings()
    setup_logging(cfg)
    log.debug("vehicle_monitor starting: %s", cfg.model_dump_json(indent=2, ensure_ascii=False))
    if not is_stream(cfg.source):
        run(cfg)
        return
    # RTSP: reconnect with backoff on dropped connections
    while True:
        try:
            run(cfg)
            log.warning("stream ended, reconnecting in 5s")
        except KeyboardInterrupt:
            raise
        except Exception:
            log.exception("stream error, reconnecting in 5s")
        time.sleep(5)


if __name__ == "__main__":
    main()
