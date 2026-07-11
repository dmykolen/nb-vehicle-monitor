"""Configuration via pydantic-settings.

Source priority (highest wins): CLI args > environment variables > .env > defaults.
Env vars use the ``VM_`` prefix, e.g. ``VM_SOURCE=rtsp://...``; CLI flags are
kebab-case, e.g. ``--vid-stride 3``. Run with ``--help`` for the full list.

All pixel coordinates/thresholds are calibrated for the camera's 704x576
substream (``REF_SIZE``); at runtime they are scaled to the actual frame size,
so the 1920x1080 main-stream exports work with the same config.
"""

from datetime import datetime
from pathlib import Path
from typing import Literal

import torch
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REF_SIZE = (704, 576)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VM_",
        env_file=".env",
        cli_parse_args=True,
        cli_kebab_case=True,
        cli_implicit_flags=True,
        extra="ignore",
        protected_namespaces=(),
    )

    # --- input -----------------------------------------------------------
    source: str = Field("short_check_video.mp4", description="Video file path or rtsp:// URL")
    capture_start: datetime | None = Field(
        None,
        description="Real-world time of the video's first frame (local). If unset, "
        "inferred from a cam_<id>_YYYYMMDD_HHMMSS__... filename (UTC) or from "
        "file mtime minus duration",
    )
    night_luma: float = Field(
        30.0,
        description="Skip processing while the road band is darker than this mean "
        "luma (0..255); 0 disables night skipping",
    )

    # --- detection -------------------------------------------------------
    model: str = Field("yolo11x.pt", description="Ultralytics weights (COCO-pretrained)")
    device: str = Field("auto", description="'auto', 'cpu', 'cuda:0' or GPU index like '0'")
    cpu_threads: int = Field(
        4,
        description="Cap torch/opencv CPU threads per process. Prevents all-core "
        "thrash that freezes the desktop when several instances run at once",
    )
    roi: tuple[int, int, int, int] = Field(
        (120, 95, 300, 38),
        description="x,y,w,h band around the monitored road; only this crop is analysed "
        "(zoom for tiny trucks + keeps other roads out of the count)",
    )
    imgsz: int = Field(1280, description="Inference size for the ROI band (~4.3x zoom)")
    conf: float = Field(0.05, description="Detection floor; low on purpose — counting has its own guards")
    iou: float = Field(0.5, description="NMS IoU threshold")
    classes: list[int] = Field(
        [2, 3, 5, 7],
        description="COCO class ids to keep (2=car, 3=motorcycle, 5=bus, 7=truck) — "
        "everything moving left-to-right gets logged with its class name",
    )
    vid_stride: int = Field(1, description="Process every Nth frame; 1 = all 12 fps")
    augment: bool = Field(False, description="Test-time augmentation: denser detections, ~2x slower")
    motion: bool = Field(
        True,
        description="Fuse frame-difference candidates into the tracker: the camera is "
        "static, so motion catches trucks YOLO cannot see (dusk, blur)",
    )
    motion_min_area: int = Field(100, description="Min moving-blob area (px^2) in the ROI band")
    enhance: bool = Field(True, description="CLAHE contrast boost of the band before YOLO")
    auto_hires: bool = Field(
        True,
        description="On the 1920x1080 main-stream, auto-tune the detection profile "
        "(recalibrated ROI/line, native imgsz, no CLAHE). Off = keep configured params",
    )
    fast: bool = Field(
        False,
        description="Trade accuracy for ~2x speed on hi-res long videos: smaller imgsz "
        "and skip every other frame. May miss briefly-visible vehicles",
    )
    tracker: str = Field(
        "bytetrack_grain.yaml",
        description="Ultralytics tracker config; bundled file or your own path",
    )

    # --- counting --------------------------------------------------------
    line: tuple[int, int, int, int] = Field(
        (280, 105, 280, 130),
        description="Counting line x1,y1,x2,y2 in full-frame coords, across the tree-free "
        "stretch of the upper road, right before the fork to our own elevator",
    )
    direction: Literal["ltr", "rtl"] = Field(
        "ltr", description="Counted crossing direction (ltr = left-to-right, red arrow)"
    )
    min_hits: int = Field(8, description="Track must be seen on this many processed frames")
    min_travel_px: int = Field(40, description="Net movement along direction before counting")
    min_box_area: int = Field(80, description="Ignore boxes smaller than this (px^2), noise guard")
    cooldown_s: float = Field(
        6.0, description="Suppress line-born re-identified tracks re-counting for this long"
    )
    dedup_px: int = Field(20, description="Crossing-point radius used with cooldown_s")

    # --- persistence -----------------------------------------------------
    db_url: str = Field("sqlite:///data/events.db", description="SQLAlchemy database URL")
    evidence_dir: Path = Field(Path("data/evidence"), description="Where evidence JPEGs go")

    # --- output ----------------------------------------------------------
    show: bool = Field(False, description="Show live annotated window (needs display)")
    web_port: int = Field(8077, description="Port for the review web UI (vehicle-monitor-review)")
    log_file: Path | None = Field(
        None, description="Also append logs to this file (batch writes one per video)"
    )
    save_video: Path | None = Field(
        None, description="Write annotated video here for visual validation"
    )
    log_level: str = Field("INFO", description="Logging level")

    def resolved_device(self) -> str:
        if self.device != "auto":
            return self.device
        return "0" if torch.cuda.is_available() else "cpu"

    def scaled_to(self, w: int, h: int) -> "Settings":
        """Copy with pixel coords/thresholds scaled from REF_SIZE to w x h.

        On the high-res main-stream (``auto_hires``), also switch to a plain
        YOLO profile: at ~2.7x the pixels a truck is directly detectable, so
        motion+CLAHE only add wind-blown-tree false positives, and native imgsz
        is both cleaner and faster than upscaling.
        """
        if (w, h) == REF_SIZE:
            return self
        sx, sy = w / REF_SIZE[0], h / REF_SIZE[1]
        rx, ry, rw, rh = self.roi
        x1, y1, x2, y2 = self.line
        update = {
            "roi": (round(rx * sx), round(ry * sy), round(rw * sx), round(rh * sy)),
            "line": (round(x1 * sx), round(y1 * sy), round(x2 * sx), round(y2 * sy)),
            "min_travel_px": round(self.min_travel_px * sx),
            "dedup_px": round(self.dedup_px * sx),
            "min_box_area": round(self.min_box_area * sx * sy),
            "motion_min_area": round(self.motion_min_area * sx * sy),
        }
        if self.auto_hires and sx >= 1.8:
            # The 16:9 main-stream is a different framing, not a uniform squish
            # of the 5:4 substream: past x~780 the far road is hidden behind
            # foreground trees, so linear-scaled coords put the line in an
            # occlusion zone (this, not motion itself, caused the earlier false
            # counts). ROI/line are recalibrated to the clean detection band.
            # 8 fps + occlusion fragment YOLO tracks, so motion stays on for
            # continuity but with a high blob-area floor: a truck is a big blob,
            # wind-in-trees is small, and min_travel+direction reject the rest
            # (verified 0 false counts on empty windy segments). enhance off:
            # 1080p has enough detail without CLAHE. min_hits/min_travel are
            # lower than the linear scale because visible track spans are short.
            update |= {
                "enhance": False, "conf": max(self.conf, 0.30), "imgsz": 960,
                "roi": (330, 178, 490, 74), "line": (620, 190, 620, 250),
                "min_hits": 4, "min_travel_px": 40, "motion_min_area": 1500,
            }
            if self.fast:  # ~2x faster, may miss briefly-visible vehicles
                update |= {"imgsz": 640, "vid_stride": max(self.vid_stride, 2)}
        return self.model_copy(update=update)
