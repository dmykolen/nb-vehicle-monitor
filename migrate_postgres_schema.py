#!/usr/bin/env python3
"""Copy vehicle-monitor tables between PostgreSQL schemas and verify every row."""

import argparse
import os
from datetime import datetime, timezone

from sqlalchemy import func, insert, select, text

from vehicle_monitor.db import Base, Run, TruckEvent, make_engine


def normalized(rows: list[dict]) -> list[dict]:
    for row in rows:
        for key, value in row.items():
            if isinstance(value, datetime) and value.tzinfo:
                row[key] = value.astimezone(timezone.utc)
    return rows


def read_rows(engine, model) -> list[dict]:
    with engine.connect() as connection:
        return normalized([
            dict(row) for row in connection.execute(
                select(model.__table__).order_by(model.id)
            ).mappings()
        ])


def reset_sequence(connection, schema: str, table: str) -> None:
    connection.execute(text(
        f"SELECT setval(pg_get_serial_sequence('{schema}.{table}', 'id'), "
        f"COALESCE((SELECT MAX(id) FROM {schema}.{table}), 1), true)"
    ))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-url", default=os.environ.get("VM_SOURCE_DB_URL"))
    parser.add_argument("--source-schema", default=os.environ.get("VM_SOURCE_DB_SCHEMA", "public"))
    parser.add_argument("--target-url", default=os.environ.get("VM_DB_URL"))
    parser.add_argument("--target-schema", default=os.environ.get("VM_DB_SCHEMA"))
    args = parser.parse_args()
    if not args.source_url or not args.target_url or not args.target_schema:
        parser.error("source URL, target URL, and target schema are required")

    source = make_engine(args.source_url, args.source_schema)
    target = make_engine(args.target_url, args.target_schema)
    source_events = read_rows(source, TruckEvent)
    source_runs = read_rows(source, Run)
    Base.metadata.create_all(target)

    with target.begin() as connection:
        target_count = connection.scalar(select(func.count()).select_from(TruckEvent))
        target_run_count = connection.scalar(select(func.count()).select_from(Run))
        if target_count or target_run_count:
            if (target_count, target_run_count) != (len(source_events), len(source_runs)):
                raise SystemExit(
                    f"target is not empty and counts differ: events={target_count}, "
                    f"runs={target_run_count}"
                )
        else:
            connection.execute(insert(TruckEvent), source_events)
            connection.execute(insert(Run), source_runs)
            reset_sequence(connection, args.target_schema, "truck_events")
            reset_sequence(connection, args.target_schema, "runs")

    target_events = read_rows(target, TruckEvent)
    target_runs = read_rows(target, Run)
    if source_events != target_events or source_runs != target_runs:
        raise SystemExit("row-by-row verification failed")
    reviewed = sum(row["review_status"] != "pending" for row in target_events)
    print(
        f"Migration verified row by row: events={len(target_events)}, "
        f"runs={len(target_runs)}, reviewed={reviewed}"
    )


if __name__ == "__main__":
    main()
