"""Main loop: ROI band -> hybrid YOLO+motion tracking -> line counter -> SQLite.

Only a configurable band around the monitored road (``roi``) is analysed,
upscaled via ``imgsz``: that keeps the other roads out of the count and makes
the ~30 px distant trucks detectable. Detection is hybrid (see ``hybrid.py``):
YOLO for classes and daylight boxes, frame-difference motion for recall in
dusk/blur, both fused by Ultralytics' BYTETracker. This module decides *when a
crossing counts* and persists the event.
"""

import logging
import time
from datetime import datetime
from pathlib import Path

import cv2
import torch
from ultralytics.utils.plotting import save_one_box

from .config import Settings
from .counter import LineCounter
from .db import TruckEvent, make_session_factory
from .hybrid import HybridTracker

log = logging.getLogger("vehicle_monitor")

GREEN, RED = (60, 220, 60), (0, 0, 255)


def is_stream(source: str) -> bool:
    return source.startswith(("rtsp://", "rtmp://", "http://", "https://"))


def resolve_tracker(name: str) -> str:
    """Allow bundled tracker configs by bare filename, else pass through."""
    bundled = Path(__file__).parent / name
    return str(bundled) if bundled.is_file() else name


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


def save_evidence(frame, cfg: Settings, boxes, total, box_xyxy, ts, track_id):
    """Write annotated full frame + tight crop; returns their paths."""
    stem = f"{ts:%Y%m%d_%H%M%S}_id{track_id}_{ts.microsecond // 1000:03d}"
    cfg.evidence_dir.mkdir(parents=True, exist_ok=True)
    frame_path = cfg.evidence_dir / f"{stem}_frame.jpg"
    crop_path = cfg.evidence_dir / f"{stem}_crop.jpg"
    cv2.imwrite(str(frame_path),
                annotate(frame, cfg, boxes, total, counted=track_id))
    save_one_box(box_xyxy, frame.copy(), file=crop_path, gain=1.8, pad=20, BGR=True)
    return str(frame_path), str(crop_path)


def run(cfg: Settings) -> int:
    device = cfg.resolved_device()
    log.info("source=%s model=%s device=%s roi=%s line=%s dir=%s",
             cfg.source, cfg.model, device, cfg.roi, cfg.line, cfg.direction)

    hybrid = HybridTracker(cfg, resolve_tracker(cfg.tracker), device)
    counter = LineCounter(cfg.line, cfg.direction, cfg.min_hits,
                          cfg.min_travel_px, cfg.cooldown_s, cfg.dedup_px)
    session_factory = make_session_factory(cfg.db_url)
    rx, ry, rw, rh = cfg.roi
    offset = torch.tensor([rx, ry, rx, ry], dtype=torch.float32)

    cap = cv2.VideoCapture(cfg.source)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open source: {cfg.source}")
    streaming = is_stream(cfg.source)
    fps = cap.get(cv2.CAP_PROP_FPS)
    fps = fps if 0 < fps < 1000 else 12.0  # camera 5019 default
    t0 = time.monotonic()
    writer: cv2.VideoWriter | None = None
    frame_idx, processed, total = -1, 0, 0

    while True:
        if not cap.grab():
            break
        frame_idx += 1
        if frame_idx % cfg.vid_stride:
            continue
        ok, frame = cap.retrieve()
        if not ok:
            break
        processed += 1
        # source timestamp: frame-accurate for files, wall-clock for streams
        video_ts = frame_idx / fps if not streaming else time.monotonic() - t0

        band = frame[ry:ry + rh, rx:rx + rw]
        boxes = []  # full-frame coords, for annotation
        for tr in hybrid.process(band):
            xyxy = torch.tensor(tr.xyxy) + offset
            x1, y1, x2, y2 = xyxy.tolist()
            if (x2 - x1) * (y2 - y1) < cfg.min_box_area:
                continue  # sub-truck-sized speck: compression noise, birds
            boxes.append((round(x1), round(y1), round(x2), round(y2),
                          tr.track_id, tr.class_name, tr.confidence))

            crossing = counter.update(
                tr.track_id, ((x1 + x2) / 2, (y1 + y2) / 2), video_ts)
            if crossing is None:
                continue
            total += 1
            now = datetime.now().astimezone()
            frame_path, crop_path = save_evidence(
                frame, cfg, boxes, total, xyxy, now, tr.track_id)
            with session_factory() as session:
                session.add(TruckEvent(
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
                session.commit()
            log.info("COUNT #%d: %s conf=%.2f track=%d at %.1fs -> %s",
                     total, tr.class_name, tr.confidence, tr.track_id, video_ts, crop_path)

        if processed % 300 == 0:
            counter.drop_stale(video_ts)
        if processed % 3600 == 0:
            log.info("processed %.1f min, %d counted so far", video_ts / 60, total)

        if cfg.save_video or cfg.show:
            annotated = annotate(frame, cfg, boxes, total)
            if cfg.save_video:
                if writer is None:
                    cfg.save_video.parent.mkdir(parents=True, exist_ok=True)
                    h, w = annotated.shape[:2]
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
    log.info("finished: %d truck(s) counted towards competitor elevator", total)
    return total


def main() -> None:
    cfg = Settings()
    logging.basicConfig(
        level=cfg.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler("app.log"),
        ],
    )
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
