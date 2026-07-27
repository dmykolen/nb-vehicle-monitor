#!/usr/bin/env python3
"""Delete only a validated raw export and its flat directory of video chunks."""

import argparse
import re
from pathlib import Path

RAW_RE = re.compile(
    r"^cam_[^_]+_(?P<day>\d{8})_\d{6}__\d{8}_\d{6}\.mp4$"
)
CHUNK_RE = re.compile(r"^cam_[^_]+_\d{8}_\d{6}__\d{8}_\d{6}\.mp4$")


def delete_verified_videos(
    raw: Path,
    chunk_dir: Path,
    download_dir: Path,
    state_dir: Path,
    marker: Path,
    project_dir: Path,
) -> int:
    match = RAW_RE.fullmatch(raw.name)
    if match is None:
        raise RuntimeError(f"unexpected raw export filename: {raw.name}")
    if raw.is_symlink() or chunk_dir.is_symlink() or marker.is_symlink():
        raise RuntimeError("refusing to delete symlinked pipeline paths")
    if not raw.is_file() or not chunk_dir.is_dir() or not marker.is_file():
        raise RuntimeError("raw export, chunk directory or pending marker is missing")

    raw_resolved = raw.resolve()
    chunk_resolved = chunk_dir.resolve()
    marker_resolved = marker.resolve()
    if raw_resolved.parent != download_dir.resolve():
        raise RuntimeError(f"raw export is outside download directory: {raw_resolved}")
    if chunk_resolved.parent != project_dir.resolve():
        raise RuntimeError(f"chunk directory is outside project directory: {chunk_resolved}")
    if chunk_resolved.name != f"video_{match['day']}":
        raise RuntimeError(f"raw export and chunk directory dates differ: {chunk_resolved}")
    if marker_resolved.parent != state_dir.resolve():
        raise RuntimeError(f"pending marker is outside state directory: {marker_resolved}")
    if marker.read_text(encoding="utf-8").strip() != str(raw):
        raise RuntimeError(f"pending marker does not match raw export: {marker}")

    entries = sorted(chunk_dir.iterdir())
    if not entries:
        raise RuntimeError(f"chunk directory is empty: {chunk_dir}")
    for entry in entries:
        if entry.is_symlink() or not entry.is_file() or not CHUNK_RE.fullmatch(entry.name):
            raise RuntimeError(
                f"chunk directory contains unexpected entry; nothing was deleted: {entry}"
            )

    for entry in entries:
        entry.unlink()
    chunk_dir.rmdir()
    raw.unlink()
    marker.unlink()
    return len(entries)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--chunk-dir", type=Path, required=True)
    parser.add_argument("--download-dir", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--marker", type=Path, required=True)
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    args = parser.parse_args()
    deleted = delete_verified_videos(
        args.raw, args.chunk_dir, args.download_dir, args.state_dir,
        args.marker, args.project_dir,
    )
    print(f"Deleted verified local raw export and {deleted} chunks: {args.raw.name}")


if __name__ == "__main__":
    main()
