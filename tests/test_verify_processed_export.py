import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.verify_processed_export import verify_sources
from vehicle_monitor.db import Run, TruckEvent, make_session_factory


class VerifyProcessedExportTests(unittest.TestCase):
    def test_finished_run_and_its_evidence_are_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = root / "evidence"
            evidence.mkdir()
            frame = evidence / "frame.jpg"
            crop = evidence / "crop.jpg"
            frame.write_bytes(b"frame")
            crop.write_bytes(b"crop")
            session_factory = make_session_factory(f"sqlite:///{root / 'events.db'}")
            source = "video_20260723/chunk.mp4"
            with session_factory() as session:
                session.add(Run(
                    source=source, device="0", finished_at=datetime.now(timezone.utc),
                    events=1,
                ))
                session.add(TruckEvent(
                    source=source, video_ts_s=1, frame_index=1, track_id=1,
                    class_id=7, class_name="truck", confidence=.9,
                    direction="ltr", frame_path=str(frame), crop_path=str(crop),
                ))
                session.commit()

            files, events = verify_sources(session_factory, [source], evidence)
            self.assertEqual(files, ["crop.jpg", "frame.jpg"])
            self.assertEqual(events, 1)

    def test_unfinished_latest_run_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = root / "evidence"
            evidence.mkdir()
            session_factory = make_session_factory(f"sqlite:///{root / 'events.db'}")
            source = "video_20260723/chunk.mp4"
            with session_factory() as session:
                session.add(Run(
                    source=source, device="0", finished_at=datetime.now(timezone.utc),
                    events=0,
                ))
                session.add(Run(source=source, device="0", events=0))
                session.commit()

            with self.assertRaisesRegex(RuntimeError, "latest run is not successful"):
                verify_sources(session_factory, [source], evidence)


if __name__ == "__main__":
    unittest.main()
