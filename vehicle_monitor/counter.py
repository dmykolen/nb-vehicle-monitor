"""Directional line-crossing counter with duplicate suppression.

Ultralytics ships ``solutions.ObjectCounter``, but it only accumulates totals;
we need a per-crossing event (track id, box, timestamp) to persist evidence,
so this small counter re-implements just the crossing test on top of the
track ids that Ultralytics' built-in ByteTrack already provides.

A track is counted when it was born on one side of the line and is now on the
other (not a frame-to-frame step test, so a crossing that happens before the
track becomes eligible is still caught later).

Duplicate guards:
- each track id is counted at most once (``counted`` flag);
- a track must be seen ``min_hits`` times and travel ``min_travel_px`` in the
  target direction — parked/queued trucks and detector flicker never qualify;
- if ByteTrack loses a truck near the line and re-identifies it as a *new*
  track, that new track is born next to the crossing point; such line-born
  tracks are suppressed for ``cooldown_s`` after a count within ``dedup_px``.
  A genuine convoy follower is born far from the line, so it still counts.
"""

from dataclasses import dataclass
from math import sqrt

Point = tuple[float, float]


@dataclass
class _Track:
    birth: Point
    birth_side: float
    last_t: float
    last: Point
    hits: int = 1
    counted: bool = False
    path_x: float = 0.0
    y_mean: float = 0.0
    y_m2: float = 0.0
    max_gap_s: float = 0.0
    max_width: float = 0.0
    yolo_confirmed: bool = False
    invalid: bool = False


@dataclass
class Crossing:
    track_id: int
    point: Point
    t: float


class LineCounter:
    def __init__(
        self,
        line: tuple[int, int, int, int],
        direction: str,  # "ltr" | "rtl"
        min_hits: int,
        min_travel_px: int,
        cooldown_s: float,
        dedup_px: int,
        motion_only_min_hits: int = 0,
        motion_only_min_direction_ratio: float = 0.8,
        motion_only_max_y_std_px: float = 3.0,
        motion_only_max_gap_s: float = 1.5,
        motion_only_max_width_px: int = 70,
        max_track_width_px: int = 0,
        large_vehicle_min_hits: int = 0,
    ) -> None:
        self.p1 = (float(line[0]), float(line[1]))
        self.p2 = (float(line[2]), float(line[3]))
        self.sign = 1.0 if direction == "ltr" else -1.0
        self.min_hits = min_hits
        self.min_travel_px = min_travel_px
        self.cooldown_s = cooldown_s
        self.dedup_px = dedup_px
        self.motion_only_min_hits = motion_only_min_hits
        self.motion_only_min_direction_ratio = motion_only_min_direction_ratio
        self.motion_only_max_y_std_px = motion_only_max_y_std_px
        self.motion_only_max_gap_s = motion_only_max_gap_s
        self.motion_only_max_width_px = motion_only_max_width_px
        self.max_track_width_px = max_track_width_px
        self.large_vehicle_min_hits = large_vehicle_min_hits
        self._tracks: dict[int, _Track] = {}
        self._recent: list[Crossing] = []

    def _side(self, p: Point) -> float:
        """Signed side of the line through p1->p2 for point p."""
        (x1, y1), (x2, y2) = self.p1, self.p2
        return (x2 - x1) * (p[1] - y1) - (y2 - y1) * (p[0] - x1)

    def _near_segment(self, p: Point, margin: float) -> bool:
        """Is p within margin of the line *segment* (not its extension)?"""
        (x1, y1), (x2, y2) = self.p1, self.p2
        dx, dy = x2 - x1, y2 - y1
        u = ((p[0] - x1) * dx + (p[1] - y1) * dy) / (dx * dx + dy * dy)
        u = max(0.0, min(1.0, u))
        qx, qy = x1 + u * dx, y1 + u * dy
        return (p[0] - qx) ** 2 + (p[1] - qy) ** 2 <= margin * margin

    def update(
        self,
        track_id: int,
        center: Point,
        t: float,
        box_width: float = 0.0,
        yolo_confirmed: bool = True,
        large_vehicle: bool = False,
    ) -> Crossing | None:
        """Feed one tracked box center; returns a Crossing when it should be counted."""
        tr = self._tracks.get(track_id)
        if tr is None:
            self._tracks[track_id] = _Track(
                birth=center,
                birth_side=self._side(center),
                last_t=t,
                last=center,
                y_mean=center[1],
                max_width=box_width,
                yolo_confirmed=yolo_confirmed,
            )
            return None

        tr.hits += 1
        tr.path_x += abs(center[0] - tr.last[0])
        tr.max_gap_s = max(tr.max_gap_s, t - tr.last_t)
        tr.last = center
        tr.last_t = t
        delta_y = center[1] - tr.y_mean
        tr.y_mean += delta_y / tr.hits
        tr.y_m2 += delta_y * (center[1] - tr.y_mean)
        tr.max_width = max(tr.max_width, box_width)
        tr.yolo_confirmed |= yolo_confirmed
        tr.invalid |= bool(self.max_track_width_px and tr.max_width > self.max_track_width_px)
        if tr.birth_side == 0.0:  # born exactly on the line: resolve side now
            tr.birth_side = self._side(center)
            return None

        if tr.counted or tr.invalid or tr.hits < self.min_hits:
            return None
        # net displacement in the target direction since birth: rules out the
        # wrong-direction flow, parked/queued trucks and detector jitter
        if self.sign * (center[0] - tr.birth[0]) < self.min_travel_px:
            return None
        # born on one side, now on the other?
        if tr.birth_side * self._side(center) >= 0:
            return None
        # Interpolate the actual crossing point.  Checking only the current
        # center loses fast vehicles that jump from one side to well past the
        # line between sparse detections.
        crossing_point = self._crossing_point(tr, center)
        if crossing_point is None:
            return None
        if (
            large_vehicle
            and self.large_vehicle_min_hits
            and tr.hits < self.large_vehicle_min_hits
        ):
            tr.invalid = True
            return None
        if not tr.yolo_confirmed and not self._motion_track_is_stable(tr, center):
            return None
        if self._is_reborn_duplicate(tr, crossing_point, t):
            return None

        tr.counted = True
        crossing = Crossing(track_id, crossing_point, t)
        self._recent.append(crossing)
        return crossing

    def _crossing_point(self, tr: _Track, center: Point) -> Point | None:
        current_side = self._side(center)
        ratio = tr.birth_side / (tr.birth_side - current_side)
        point = (
            tr.birth[0] + ratio * (center[0] - tr.birth[0]),
            tr.birth[1] + ratio * (center[1] - tr.birth[1]),
        )
        return point if self._near_segment(point, self.dedup_px) else None

    def _motion_track_is_stable(self, tr: _Track, center: Point) -> bool:
        if not self.motion_only_min_hits:
            return True
        net_x = self.sign * (center[0] - tr.birth[0])
        direction_ratio = net_x / tr.path_x if tr.path_x else 0.0
        y_std = sqrt(tr.y_m2 / tr.hits)
        return (
            tr.hits >= self.motion_only_min_hits
            and direction_ratio >= self.motion_only_min_direction_ratio
            and y_std <= self.motion_only_max_y_std_px
            and tr.max_gap_s <= self.motion_only_max_gap_s
            and tr.max_width <= self.motion_only_max_width_px
        )

    def _is_reborn_duplicate(self, tr: _Track, center: Point, t: float) -> bool:
        self._recent = [c for c in self._recent if t - c.t <= self.cooldown_s]
        born_near_line = (
            abs(tr.birth[0] - center[0]) < self.dedup_px * 2
        )  # track appeared next to the crossing point, not far up the road
        for c in self._recent:
            if abs(c.point[1] - center[1]) >= self.dedup_px:
                continue  # different lane/road height: not the same vehicle
            if born_near_line:
                return True
        return False

    def reset(self) -> None:
        """Drop all track state (used across skipped night gaps)."""
        self._tracks.clear()
        self._recent.clear()

    def drop_stale(self, now: float, max_age_s: float = 120.0) -> None:
        """Forget tracks not updated for a while (bounded memory on long runs).

        ByteTrack ids never repeat, so forgetting a dead id cannot cause a
        double count; short occlusions are unaffected because the id survives
        in the tracker and here until ``max_age_s``.
        """
        self._tracks = {
            i: tr for i, tr in self._tracks.items() if now - tr.last_t <= max_age_s
        }
