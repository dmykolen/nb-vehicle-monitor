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
MOTION_PSEUDO_CONF = 0.21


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
        # tid -> cls -> [sum(confidence**2), max_confidence].  A weighted vote
        # is more robust than letting one class-flipped frame label a whole track.
        self._cls_by_track: dict[int, dict[int, list[float]]] = {}

    def reset(self) -> None:
        """Drop tracker, motion, and class state across skipped night gaps."""
        self.tracker = BYTETracker(self._tracker_args)
        self._grays.clear()
        self._cls_by_track.clear()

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
        # Keep detector evidence separate from the confidence passed to the
        # tracker.  A motion match may boost a weak YOLO box for association,
        # but it must not turn 0.06 of class evidence into a fake 0.21.
        evidence = [(float(d[4]), int(d[5])) for d in dets]

        if self.cfg.motion:
            for mb in self._motion_boxes(band):
                overlaps = [_overlap(mb, d[:4]) for d in dets]
                if overlaps and max(overlaps) > 0.4:
                    # Preserve the tighter YOLO geometry/class, but let the
                    # motion observation keep a weak real detection associated.
                    i = max(range(len(overlaps)), key=overlaps.__getitem__)
                    dets[i][4] = max(dets[i][4], MOTION_PSEUDO_CONF)
                else:
                    dets.append([*mb, MOTION_PSEUDO_CONF, MOTION_CLS])
                    evidence.append((0.0, -1))

        data = torch.tensor(dets, dtype=torch.float32) if dets else torch.zeros((0, 6))
        rows = self.tracker.update(Boxes(data, band.shape[:2]))

        out = []
        for x1, y1, x2, y2, tid, conf, cls, idx in rows:
            tid = int(tid)
            observed_conf, observed_cls = evidence[int(idx)]
            if observed_cls >= 0:
                score = self._cls_by_track.setdefault(tid, {}).setdefault(
                    observed_cls, [0.0, 0.0]
                )
                score[0] += observed_conf**2
                score[1] = max(score[1], observed_conf)
            class_evidence = self._cls_by_track.get(tid, {})
            if class_evidence:
                best_cls, (_, best_conf) = max(
                    class_evidence.items(), key=lambda item: item[1][0]
                )
                name = self.names[best_cls]
            else:  # never YOLO-confirmed: classify by width at this camera range
                best_cls, best_conf = -1, 0.0
                name = "truck" if (x2 - x1) >= 28 * self.sx else "car"
            # At the calibrated 1080p counting band, a complete truck/bus is
            # never this narrow.  COCO occasionally labels a 30-50 px car as
            # truck for one or two frames; geometry is more reliable there.
            if self.sx >= 1.8 and name in {"truck", "bus"} and (x2 - x1) < 22 * self.sx:
                best_cls = 2
                name = self.names[best_cls]
                best_conf = class_evidence.get(best_cls, [0.0, 0.0])[1]
            out.append(Tracked(tid, (float(x1), float(y1), float(x2), float(y2)),
                               best_cls, name, best_conf))
        if len(self._cls_by_track) > 10000:  # bound memory on long runs
            self._cls_by_track = dict(sorted(self._cls_by_track.items())[-5000:])
        return out
