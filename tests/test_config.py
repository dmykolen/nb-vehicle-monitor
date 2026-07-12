import unittest

from vehicle_monitor.config import Settings


class SettingsTests(unittest.TestCase):
    def test_hires_profile_preserves_detection_floor_and_calibrates_scene(self):
        cfg = Settings(_cli_parse_args=False, conf=0.07).scaled_to(1920, 1080)
        self.assertEqual(cfg.conf, 0.07)
        self.assertEqual(cfg.imgsz, 1280)
        self.assertEqual(cfg.roi, (330, 178, 490, 74))
        self.assertEqual(cfg.line, (700, 190, 700, 250))
        self.assertEqual(cfg.dedup_px, 20)
        self.assertEqual(cfg.motion_only_min_hits, 8)
        self.assertEqual(cfg.max_track_width_px, 180)
        self.assertEqual(cfg.large_vehicle_min_hits, 6)

    def test_substream_profile_is_unchanged(self):
        cfg = Settings(_cli_parse_args=False)
        self.assertIs(cfg.scaled_to(704, 576), cfg)
        self.assertEqual(cfg.line, (280, 105, 280, 130))
        self.assertEqual(cfg.motion_only_min_hits, 0)
        self.assertEqual(cfg.max_track_width_px, 0)


if __name__ == "__main__":
    unittest.main()
