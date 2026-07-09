"""Hybrid detection: YOLO (class, confirmation) + motion (recall) -> ByteTrack.

The camera is static and a distant grain truck is a ~25 px smear that the
COCO-pretrained model often cannot see at all (dusk light, HEVC blur) — but it
always *moves*. Frame differencing supplies candidate boxes with near-perfect
recall on a static scene; YOLO supplies class names and confident boxes when
lighting allows; Ultralytics' BYTETracker fuses both streams into stable ids.

Each returned track carries the best YOLO class seen during its life; if YOLO
never recognised it, the class falls back to a width heuristic ("truck" vs
"car" — a grain truck is 2x wider than a car at this range) with confidence 0
so heuristic events are distinguishable in the DB.
"""

from collections import deque
from dataclasses import dataclass

import cv2
import numpy as np
import torch
from ultralytics import YOLO
from ultralytics.engine.results import Boxes
from ultralytics.trackers.byte_tracker import BYTETracker
from ultralytics.utils import IterableSimpleNamespace, YAML

MOTION_CLS = -1.0
MOTION_PSEUDO_CONF = 0.5


@dataclass
class Tracked:
    track_id: int
    xyxy: tuple[float, float, float, float]  # band coords
    class_id: int  # COCO id, or -1 when only the size heuristic applies
    class_name: str
    confidence: float  # best YOLO conf for this track; 0.0 = size heuristic


def _overlap(a, b) -> float:
    """Intersection over the smaller box: robust when one box contains the other
    (a motion blob is trail-widened, so plain IoU underestimates the overlap)."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / smaller if smaller > 0 else 0.0


class HybridTracker:
    def __init__(self, cfg, tracker_yaml: str, device: str, sx: float = 1.0) -> None:
        self.cfg = cfg
        self.device = device
        self.sx = sx  # frame-width scale vs the 704px reference calibration
        self.model = YOLO(cfg.model)
        self.names = self.model.names
        self._tracker_args = IterableSimpleNamespace(**YAML.load(tracker_yaml))
        self.tracker = BYTETracker(self._tracker_args)
        self.clahe = cv2.createCLAHE(2.5, (8, 8))
        self._grays: deque[np.ndarray] = deque(maxlen=4)  # ~0.25 s lag at 12 fps
        self._cls_by_track: dict[int, tuple[float, int]] = {}  # tid -> (conf, cls)

    def reset(self) -> None:
        """Drop all track state (used across skipped night gaps).

        A fresh BYTETracker instance keeps the global id sequence running, so
        post-gap ids never clash with pre-gap ones in the counter.
        """
        self.tracker = BYTETracker(self._tracker_args)
        self._grays.clear()

    def _enhance(self, band: np.ndarray) -> np.ndarray:
        """CLAHE on lightness: recovers low-contrast dusk frames for YOLO."""
        lab = cv2.cvtColor(band, cv2.COLOR_BGR2LAB)
        lab[:, :, 0] = self.clahe.apply(lab[:, :, 0])
        return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)

    def _motion_boxes(self, band: np.ndarray) -> list[list[float]]:
        """Frame-difference blobs: anything that moved in the (static) band.

        A long uniform trailer only differs at its leading/trailing edges
        (grey sliding over grey), so the mask is closed with a wide horizontal
        kernel to fuse both edges into one blob per vehicle.
        """
        gray = cv2.GaussianBlur(cv2.cvtColor(band, cv2.COLOR_BGR2GRAY), (5, 5), 0)
        self._grays.append(gray)
        if len(self._grays) < self._grays.maxlen:
            return []
        mask = (cv2.absdiff(gray, self._grays[0]) > 20).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 31), np.uint8))
        mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        boxes = []
        s = self.sx
        for x, y, w, h, area in stats[1:]:
            if area < self.cfg.motion_min_area or w > 110 * s or h > 40 * s or w < 8 * s:
                continue  # too small = noise/leaves, too big = lighting change
            boxes.append([float(x), float(y), float(x + w), float(y + h)])
        return boxes

    def process(self, band: np.ndarray) -> list[Tracked]:
        """One frame in, currently-tracked vehicles out (band coordinates)."""
        result = self.model.predict(
            self._enhance(band) if self.cfg.enhance else band,
            classes=self.cfg.classes, conf=self.cfg.conf, iou=self.cfg.iou,
            imgsz=self.cfg.imgsz, augment=self.cfg.augment,
            device=self.device, verbose=False,
        )[0]
        dets = result.boxes.data.cpu().tolist()  # [x1,y1,x2,y2,conf,cls]

        if self.cfg.motion:
            yolo_boxes = [d[:4] for d in dets]
            for mb in self._motion_boxes(band):
                if any(_overlap(mb, yb) > 0.4 for yb in yolo_boxes):
                    continue  # YOLO already saw it, its box/class is better
                dets.append([*mb, MOTION_PSEUDO_CONF, MOTION_CLS])

        data = torch.tensor(dets, dtype=torch.float32) if dets else torch.zeros((0, 6))
        rows = self.tracker.update(Boxes(data, band.shape[:2]))

        out = []
        for x1, y1, x2, y2, tid, conf, cls, _ in rows:
            tid = int(tid)
            if cls != MOTION_CLS and conf >= self._cls_by_track.get(tid, (0, 0))[0]:
                self._cls_by_track[tid] = (float(conf), int(cls))
            best_conf, best_cls = self._cls_by_track.get(tid, (0.0, -1))
            if best_cls >= 0:
                name = self.names[best_cls]
            else:  # never YOLO-confirmed: classify by width at this camera range
                name = "truck" if (x2 - x1) >= 28 * self.sx else "car"
            out.append(Tracked(tid, (float(x1), float(y1), float(x2), float(y2)),
                               best_cls, name, best_conf))
        if len(self._cls_by_track) > 10000:  # bound memory on long runs
            self._cls_by_track = dict(sorted(self._cls_by_track.items())[-5000:])
        return out
