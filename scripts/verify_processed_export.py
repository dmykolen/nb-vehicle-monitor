#!/usr/bin/env python3
"""Verify completed runs and build a checksum manifest for their evidence."""

import argparse
import os
from pathlib import Path

from sqlalchemy import select

from vehicle_monitor.db import Run, TruckEvent, make_session_factory


def verify_sources(
    session_factory,
    sources: list[str],
    evidence_dir: Path,
) -> tuple[list[str], int]:
    evidence_root = evidence_dir.resolve()
    evidence_files: set[str] = set()
    event_total = 0

    with session_factory() as session:
        for source in sources:
            run = session.scalar(
                select(Run).where(Run.source == source).order_by(Run.id.desc()).limit(1)
            )
            if run is None:
                raise RuntimeError(f"no runs row for {source}")
            if run.finished_at is None or run.error:
                raise RuntimeError(f"latest run is not successful for {source}")

            events = list(session.scalars(
                select(TruckEvent).where(TruckEvent.source == source)
            ))
            if len(events) != run.events:
                raise RuntimeError(
                    f"event count mismatch for {source}: run={run.events}, rows={len(events)}"
                )
            event_total += len(events)

            for event in events:
                for stored_path in (event.frame_path, event.crop_path):
                    path = Path(stored_path)
                    absolute = (path if path.is_absolute() else Path.cwd() / path).resolve()
                    try:
                        relative = absolute.relative_to(evidence_root)
                    except ValueError as error:
                        raise RuntimeError(
                            f"evidence path is outside {evidence_root}: {stored_path}"
                        ) from error
                    if not absolute.is_file() or absolute.stat().st_size == 0:
                        raise RuntimeError(f"missing or empty local evidence: {stored_path}")
                    evidence_files.add(relative.as_posix())

    return sorted(evidence_files), event_total


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", action="append", required=True)
    parser.add_argument("--evidence-list", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, default=Path("data/evidence"))
    parser.add_argument("--db-url", default=os.environ.get("VM_DB_URL"))
    parser.add_argument("--db-schema", default=os.environ.get("VM_DB_SCHEMA"))
    args = parser.parse_args()
    if not args.db_url:
        parser.error("set VM_DB_URL or pass --db-url")

    session_factory = make_session_factory(args.db_url, args.db_schema)
    files, events = verify_sources(session_factory, args.source, args.evidence_dir)
    args.evidence_list.write_text(
        "".join(f"{path}\n" for path in files), encoding="utf-8"
    )
    print(
        f"Verified PostgreSQL and local evidence: {len(args.source)} chunks, "
        f"{events} events, {len(files)} evidence files."
    )


if __name__ == "__main__":
    main()
