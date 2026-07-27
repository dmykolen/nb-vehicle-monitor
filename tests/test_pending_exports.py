import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from scripts.pending_exports import kept_exports, marked_exports, select_pending_exports


class PendingExportsTests(unittest.TestCase):
    def test_multiple_accumulated_exports_are_selected_in_order(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "downloads"
            source.mkdir()
            names = [
                "cam_5019_20260723_060000__20260723_210000.mp4",
                "cam_5019_20260724_060000__20260724_210000.mp4",
            ]
            for name in names:
                (source / name).touch()
            previous = Path.cwd()
            os.chdir(root)
            try:
                selected = select_pending_exports(
                    source, datetime(2026, 7, 22, 20, 55)
                )
            finally:
                os.chdir(previous)
            self.assertEqual([path.name for path in selected], names)

    def test_interrupted_chunks_resume_even_when_db_max_is_newer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "downloads"
            source.mkdir()
            raw = source / "cam_5019_20260723_060000__20260723_210000.mp4"
            raw.touch()
            chunks = root / "video_20260723"
            chunks.mkdir()
            finished = chunks / "cam_5019_20260723_060000__20260723_120000.mp4"
            unfinished = chunks / "cam_5019_20260723_120000__20260723_210000.mp4"
            finished.touch()
            unfinished.touch()
            previous = Path.cwd()
            os.chdir(root)
            try:
                selected = select_pending_exports(
                    source,
                    datetime(2026, 7, 25),
                )
            finally:
                os.chdir(previous)
            self.assertEqual(selected, [raw])

    def test_completed_chunks_are_selected_for_upload_and_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "downloads"
            source.mkdir()
            raw = source / "cam_5019_20260722_060000__20260722_210000.mp4"
            raw.touch()
            chunks = root / "video_20260722"
            chunks.mkdir()
            (chunks / "cam_5019_20260722_060000__20260722_210000.mp4").touch()
            previous = Path.cwd()
            os.chdir(root)
            try:
                selected = select_pending_exports(source, datetime(2026, 7, 25))
            finally:
                os.chdir(previous)
            self.assertEqual(selected, [raw])

    def test_pending_marker_forces_post_batch_finalization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "cam_5019_20260723_060000__20260723_210000.mp4"
            raw.touch()
            state = root / "state"
            state.mkdir()
            (state / "export.pending").write_text(f"{raw}\n", encoding="utf-8")
            self.assertEqual(marked_exports(state), [raw])

    def test_missing_raw_from_pending_marker_stops_planning(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "export.pending").write_text(
                "/missing/cam_5019_20260723_060000__20260723_210000.mp4\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(RuntimeError, "missing raw export"):
                marked_exports(state)

    def test_kept_marker_excludes_intentionally_retained_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = root / "cam_5019_20260723_060000__20260723_210000.mp4"
            raw.touch()
            (root / "export.kept").write_text(f"{raw}\n", encoding="utf-8")
            self.assertEqual(kept_exports(root), {raw})


if __name__ == "__main__":
    unittest.main()
