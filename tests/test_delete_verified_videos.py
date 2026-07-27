import tempfile
import unittest
from pathlib import Path

from scripts.delete_verified_videos import delete_verified_videos


class DeleteVerifiedVideosTests(unittest.TestCase):
    def fixture(self, root: Path):
        downloads = root / "downloads"
        state = root / "state"
        downloads.mkdir()
        state.mkdir()
        raw = downloads / "cam_5019_20260723_060000__20260723_210000.mp4"
        raw.write_bytes(b"raw")
        chunks = root / "video_20260723"
        chunks.mkdir()
        for start, end in (("060000", "120000"), ("120000", "210000")):
            (chunks / f"cam_5019_20260723_{start}__20260723_{end}.mp4").write_bytes(b"chunk")
        marker = state / "cam_5019_20260723_060000__20260723_210000.pending"
        marker.write_text(f"{raw}\n", encoding="utf-8")
        return downloads, state, raw, chunks, marker

    def test_only_expected_video_files_are_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads, state, raw, chunks, marker = self.fixture(root)
            deleted = delete_verified_videos(
                raw, chunks, downloads, state, marker, root
            )
            self.assertEqual(deleted, 2)
            self.assertFalse(raw.exists())
            self.assertFalse(chunks.exists())
            self.assertFalse(marker.exists())

    def test_unexpected_chunk_entry_blocks_all_deletion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads, state, raw, chunks, marker = self.fixture(root)
            unexpected = chunks / "notes.txt"
            unexpected.write_text("keep", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "nothing was deleted"):
                delete_verified_videos(raw, chunks, downloads, state, marker, root)
            self.assertTrue(raw.exists())
            self.assertTrue(marker.exists())
            self.assertEqual(len(list(chunks.iterdir())), 3)


if __name__ == "__main__":
    unittest.main()
