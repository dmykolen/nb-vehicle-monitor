#!/usr/bin/env python3
"""List new or interrupted archive exports that still require finalization."""

import argparse
import re
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from vehicle_monitor.db import TruckEvent, make_session_factory

NAME_RE = re.compile(r"^cam_[^_]+_\d{8}_\d{6}__(\d{8})_(\d{6})\.mp4$")
KYIV = ZoneInfo("Europe/Kyiv")


def export_end(path: Path) -> datetime | None:
    match = NAME_RE.match(path.name)
    if not match:
        return None
    utc = datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S").replace(
        tzinfo=timezone.utc
    )
    return utc.astimezone(KYIV).replace(tzinfo=None)


def select_pending_exports(
    source_dir: Path,
    latest: datetime | None,
    only_date: str | None = None,
) -> list[Path]:
    selected = []
    for path in sorted(source_dir.glob("cam_*__*.mp4")):
        end = export_end(path)
        if end is None:
            continue
        day = path.name.split("_")[2]
        if only_date and day != only_date:
            continue
        existing_parts = sorted(Path(f"video_{day}").glob("cam_*__*.mp4"))
        # Existing chunks require finalization even when batch already finished:
        # PostgreSQL/evidence/upload/archive/cleanup may still be pending.
        if existing_parts or only_date or latest is None or end > latest:
            selected.append(path)
    return selected


def marked_exports(state_dir: Path, only_date: str | None = None) -> list[Path]:
    selected = []
    for marker in sorted(state_dir.glob("*.pending")):
        path = Path(marker.read_text(encoding="utf-8").strip())
        if not path.is_file():
            raise RuntimeError(f"pending marker points to a missing raw export: {marker}")
        parts = path.name.split("_")
        if len(parts) < 4 or (only_date and parts[2] != only_date):
            continue
        selected.append(path)
    return selected


def kept_exports(state_dir: Path) -> set[Path]:
    selected = set()
    for marker in sorted(state_dir.glob("*.kept")):
        path = Path(marker.read_text(encoding="utf-8").strip())
        if not path.is_file():
            raise RuntimeError(f"kept marker points to a missing raw export: {marker}")
        selected.add(path)
    return selected


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("--db-url", default=os.environ.get("VM_DB_URL"))
    parser.add_argument("--db-schema", default=os.environ.get("VM_DB_SCHEMA"))
    parser.add_argument("--date", help="process only YYYYMMDD regardless of DB maximum")
    parser.add_argument("--state-dir", type=Path, help="include persistent pending markers")
    args = parser.parse_args()
    if not args.db_url:
        parser.error("set VM_DB_URL or pass --db-url")

    session_factory = make_session_factory(args.db_url, args.db_schema)
    with session_factory() as session:
        latest = session.scalar(select(func.max(TruckEvent.captured_at)))
    if latest and latest.tzinfo:
        latest = latest.astimezone(KYIV).replace(tzinfo=None)

    selected = select_pending_exports(args.source_dir, latest, args.date)
    if args.state_dir:
        pending = set(marked_exports(args.state_dir, args.date))
        kept = kept_exports(args.state_dir)
        if conflict := pending & kept:
            raise RuntimeError(f"exports are both pending and kept: {sorted(conflict)}")
        selected.extend(pending)
        selected = [path for path in selected if path not in kept]
    selected = sorted(set(selected))

    print(f"Latest captured event: {latest or 'none'}", file=sys.stderr)
    for path in selected:
        print(path)


if __name__ == "__main__":
    main()
