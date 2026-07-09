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

Point = tuple[float, float]


@dataclass
class _Track:
    birth: Point
    birth_side: float
    last_t: float
    hits: int = 1
    counted: bool = False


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
    ) -> None:
        self.p1 = (float(line[0]), float(line[1]))
        self.p2 = (float(line[2]), float(line[3]))
        self.sign = 1.0 if direction == "ltr" else -1.0
        self.min_hits = min_hits
        self.min_travel_px = min_travel_px
        self.cooldown_s = cooldown_s
        self.dedup_px = dedup_px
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

    def update(self, track_id: int, center: Point, t: float) -> Crossing | None:
        """Feed one tracked box center; returns a Crossing when it should be counted."""
        tr = self._tracks.get(track_id)
        if tr is None:
            self._tracks[track_id] = _Track(
                birth=center, birth_side=self._side(center), last_t=t
            )
            return None

        tr.hits += 1
        tr.last_t = t
        if tr.birth_side == 0.0:  # born exactly on the line: resolve side now
            tr.birth_side = self._side(center)
            return None

        if tr.counted or tr.hits < self.min_hits:
            return None
        # net displacement in the target direction since birth: rules out the
        # wrong-direction flow, parked/queued trucks and detector jitter
        if self.sign * (center[0] - tr.birth[0]) < self.min_travel_px:
            return None
        # born on one side, now on the other?
        if tr.birth_side * self._side(center) >= 0:
            return None
        # near the actual segment (not its infinite extension over other roads)
        if not self._near_segment(center, self.dedup_px):
            return None
        if self._is_reborn_duplicate(tr, center, t):
            return None

        tr.counted = True
        crossing = Crossing(track_id, center, t)
        self._recent.append(crossing)
        return crossing

    # Two distinct vehicles cannot physically cross the same spot of this road
    # within a couple of seconds (~50 px vehicle length at ~30 px/s); anything
    # faster is a parallel/duplicate track of the same vehicle.
    MIN_HEADWAY_S = 3.0

    def _is_reborn_duplicate(self, tr: _Track, center: Point, t: float) -> bool:
        self._recent = [c for c in self._recent if t - c.t <= self.cooldown_s]
        born_near_line = (
            abs(tr.birth[0] - center[0]) < self.dedup_px * 2
        )  # track appeared next to the crossing point, not far up the road
        for c in self._recent:
            if abs(c.point[1] - center[1]) >= self.dedup_px:
                continue  # different lane/road height: not the same vehicle
            if t - c.t < self.MIN_HEADWAY_S or born_near_line:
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
