import unittest

from vehicle_monitor.hybrid import _overlap


class HybridHelpersTests(unittest.TestCase):
    def test_overlap_uses_smaller_box_for_trail_widened_motion(self):
        self.assertEqual(_overlap((0, 0, 20, 10), (5, 2, 10, 8)), 1.0)

    def test_disjoint_boxes_do_not_overlap(self):
        self.assertEqual(_overlap((0, 0, 2, 2), (3, 3, 5, 5)), 0.0)


if __name__ == "__main__":
    unittest.main()
