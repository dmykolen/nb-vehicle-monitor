import unittest

from vehicle_monitor.counter import LineCounter


def counter(**overrides):
    kwargs = {
        "line": (10, 0, 10, 20),
        "direction": "ltr",
        "min_hits": 2,
        "min_travel_px": 1,
        "cooldown_s": 6,
        "dedup_px": 2,
    }
    kwargs.update(overrides)
    return LineCounter(**kwargs)


class LineCounterTests(unittest.TestCase):
    def test_sparse_track_crosses_between_observations(self):
        subject = counter(min_travel_px=5)
        self.assertIsNone(subject.update(1, (0, 10), 0))
        event = subject.update(1, (30, 10), 1)
        self.assertIsNotNone(event)
        self.assertEqual(event.point, (10, 10))

    def test_wrong_direction_does_not_count(self):
        subject = counter(direction="ltr")
        subject.update(1, (20, 10), 0)
        self.assertIsNone(subject.update(1, (0, 10), 1))

    def test_stable_motion_only_track_counts(self):
        subject = counter(
            min_hits=2,
            motion_only_min_hits=4,
            motion_only_min_direction_ratio=0.8,
            motion_only_max_y_std_px=2,
            motion_only_max_gap_s=1,
            motion_only_max_width_px=5,
        )
        points = [(0, 10), (4, 10.5), (8, 10), (12, 10.5)]
        event = None
        for i, point in enumerate(points):
            event = subject.update(1, point, i * 0.2, 4, False) or event
        self.assertIsNotNone(event)

    def test_erratic_motion_only_track_is_rejected(self):
        subject = counter(
            min_hits=2,
            motion_only_min_hits=4,
            motion_only_min_direction_ratio=0.8,
            motion_only_max_y_std_px=2,
            motion_only_max_gap_s=1,
            motion_only_max_width_px=5,
        )
        for i, point in enumerate([(0, 2), (7, 18), (4, 1), (12, 19)]):
            event = subject.update(1, point, i * 0.2, 8, False)
        self.assertIsNone(event)

    def test_close_distinct_tracks_are_not_suppressed(self):
        subject = counter()
        subject.update(1, (0, 10), 0)
        self.assertIsNotNone(subject.update(1, (12, 10), 1))
        subject.update(2, (0, 10), 1.1)
        self.assertIsNotNone(subject.update(2, (12, 10), 1.5))

    def test_track_reborn_at_line_is_suppressed(self):
        subject = counter()
        subject.update(1, (0, 10), 0)
        self.assertIsNotNone(subject.update(1, (12, 10), 1))
        subject.update(2, (9, 10), 1.1)
        self.assertIsNone(subject.update(2, (12, 10), 1.5))

    def test_oversized_track_is_permanently_rejected(self):
        subject = counter(max_track_width_px=5)
        subject.update(1, (0, 10), 0, box_width=6)
        self.assertIsNone(subject.update(1, (12, 10), 1, box_width=4))

    def test_premature_large_vehicle_crossing_is_permanently_rejected(self):
        subject = counter(large_vehicle_min_hits=4)
        subject.update(1, (0, 10), 0, large_vehicle=True)
        self.assertIsNone(subject.update(1, (12, 10), 1, large_vehicle=True))
        self.assertIsNone(subject.update(1, (14, 10), 2, large_vehicle=True))
        self.assertIsNone(subject.update(1, (16, 10), 3, large_vehicle=True))


if __name__ == "__main__":
    unittest.main()
