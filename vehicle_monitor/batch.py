"""Batch processing: run one isolated ``vehicle-monitor`` subprocess per file,
scheduled across GPUs, resume-safe.

Why subprocesses instead of multiprocessing workers: each file gets a fresh
process whose RAM/VRAM is fully reclaimed when it exits, a stuck file can be
killed without touching the others, and there is no shared CUDA/pickle state.
Every child is niced and thread-capped so two GPUs' worth of work cannot peg
all CPU cores and freeze the desktop.

A scheduler keeps at most one running child per device; whenever a device goes
idle it grabs the next file, so a long file (the 12-hour day export) on one GPU
does not stall the many 30-minute files on the other. Files that already have a
finished ``runs`` row are skipped, so the batch resumes after interruption and
picks up newly downloaded files on re-launch.
"""

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import cv2
from pydantic import Field
from sqlalchemy import func, select

from .app import infer_capture_start, setup_logging
from .config import Settings
from .db import Run, make_session_factory

log = logging.getLogger("vehicle_monitor.batch")


class BatchSettings(Settings):
    source_dir: Path = Field(Path("video_06_07_08_rsync"), description="Folder with videos")
    pattern: str = Field("*.mp4", description="Glob pattern inside source-dir")
    devices: list[int] = Field([0], description="Physical GPU indices, e.g. --devices [0,1]")
    reprocess: bool = Field(False, description="Also process files that already finished")
    stagger_s: float = Field(4.0, description="Delay between launching children (CUDA init)")
    log_dir: Path = Field(Path("data/logs"), description="Batch log + one log file per video")


def probe(path: Path) -> tuple[float, float] | None:
    """(fps, frame_count) if the file opens and decodes, else None."""
    cap = cv2.VideoCapture(str(path))
    ok = cap.isOpened() and cap.read()[0]
    fps, frames = cap.get(cv2.CAP_PROP_FPS), cap.get(cv2.CAP_PROP_FRAME_COUNT)
    cap.release()
    return (fps, frames) if ok and fps > 0 and frames > 0 else None


def _env_value(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (list, tuple)):
        return json.dumps(list(v))
    return str(v)


def child_env(cfg: BatchSettings, source: str, device: int) -> dict[str, str]:
    """Environment for one child: all Settings as VM_* + GPU pin + thread caps.

    The GPU is pinned via the real device index passed to Ultralytics (VM_DEVICE),
    NOT via CUDA_VISIBLE_DEVICES: Ultralytics' select_device() overwrites
    CUDA_VISIBLE_DEVICES from its ``device`` argument, so masking + device=0
    silently lands every child on physical GPU 0. Passing device=<index>
    directly routes each child to its own GPU.
    """
    env = dict(os.environ)
    for name in Settings.model_fields:
        if name in ("source", "device", "capture_start", "save_video", "log_file"):
            continue  # per-file / set explicitly below / not forwarded
        if (val := _env_value(getattr(cfg, name))) is not None:
            env[f"VM_{name.upper()}"] = val
    env["VM_SOURCE"] = source
    env["VM_DEVICE"] = str(device)
    env["VM_LOG_FILE"] = str(cfg.log_dir / f"{Path(source).stem}.log")
    n = str(cfg.cpu_threads)
    env |= {"OMP_NUM_THREADS": n, "OPENBLAS_NUM_THREADS": n, "MKL_NUM_THREADS": n,
            "NUMEXPR_NUM_THREADS": n, "OPENCV_FFMPEG_CAPTURE_OPTIONS": f"threads;{n}"}
    return env


def launch(cfg: BatchSettings, source: str, device: int) -> subprocess.Popen:
    log.info("gpu%d ▶ %s", device, Path(source).name)
    return subprocess.Popen(
        [sys.executable, "-m", "vehicle_monitor.app"],
        env=child_env(cfg, source, device),
        preexec_fn=lambda: os.nice(10),  # keep the desktop responsive
    )


def main() -> None:
    cfg = BatchSettings()
    cfg.log_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(cfg.model_copy(update={"log_file": cfg.log_dir / "batch.log"}))

    session_factory = make_session_factory(cfg.db_url, cfg.db_schema)
    with session_factory() as s:
        latest: dict[str, bool] = {}
        for source, finished_at in s.execute(
            select(Run.source, Run.finished_at).order_by(Run.id)
        ):
            latest[source] = finished_at is not None
        done = {source for source, finished in latest.items() if finished}

    tasks, skipped, broken, hours = [], 0, 0, 0.0
    for f in sorted(cfg.source_dir.glob(cfg.pattern)):
        if str(f) in done and not cfg.reprocess:
            skipped += 1
            continue
        if (p := probe(f)) is None:
            broken += 1
            log.warning("unreadable (still downloading?), skipping: %s", f)
            continue
        fps, frames = p
        hours += frames / fps / 3600
        tasks.append((infer_capture_start(str(f), fps, frames), str(f)))
    tasks.sort(key=lambda t: (t[0] is None, t[0]))  # chronological
    pending = [src for _, src in tasks]

    log.info("queue: %d files (%.1f h) | already done: %d | unreadable: %d | gpus: %s | threads/proc: %d",
             len(pending), hours, skipped, broken, cfg.devices, cfg.cpu_threads)
    if not pending:
        return

    running: dict[int, subprocess.Popen] = {}
    failed: list[str] = []
    last_launch = 0.0
    try:
        while pending or running:
            for device in cfg.devices:
                proc = running.get(device)
                if proc and proc.poll() is not None:
                    if proc.returncode:
                        log.warning("gpu%d child exited with code %d", device, proc.returncode)
                        failed.append(f"gpu{device}: exit {proc.returncode}")
                    del running[device]
                if device not in running and pending and time.monotonic() - last_launch >= cfg.stagger_s:
                    running[device] = launch(cfg, pending.pop(0), device)
                    last_launch = time.monotonic()
            time.sleep(1.0)
    except KeyboardInterrupt:
        log.warning("interrupted; terminating %d child(ren)", len(running))
        for proc in running.values():
            proc.terminate()
        for proc in running.values():
            proc.wait()
        raise

    with session_factory() as s:
        finished = s.scalar(select(func.count(func.distinct(Run.source)))
                            .where(Run.finished_at.is_not(None)))
    log.info("batch done; %d source(s) finished in db", finished)
    if failed:
        raise RuntimeError(f"{len(failed)} batch child process(es) failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
