#!/usr/bin/env python3
"""Safely import human-review fields from a truck-events CSV into SQLite."""

from __future__ import annotations

import argparse
import csv
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

REVIEW_COLUMNS = ("review_status", "true_label", "notes")
TEXT_COLUMNS = (
    "created_at",
    "captured_at",
    "source",
    "class_name",
    "direction",
    "frame_path",
    "crop_path",
)
INTEGER_COLUMNS = ("frame_index", "track_id", "class_id")
FLOAT_COLUMNS = ("video_ts_s", "confidence")
REQUIRED_COLUMNS = ("id", *TEXT_COLUMNS, *INTEGER_COLUMNS, *FLOAT_COLUMNS, *REVIEW_COLUMNS)
ALLOWED_REVIEW_STATUSES = {"pending", "confirmed", "rejected"}


@dataclass(frozen=True)
class Counts:
    total: int
    not_pending: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv_path", type=Path, help="Reviewed truck-events CSV file")
    parser.add_argument(
        "--database",
        type=Path,
        default=Path("data/events.db"),
        help="SQLite database path (default: data/events.db)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and report changes without writing to the database",
    )
    return parser.parse_args()


def read_reviews(csv_path: Path) -> list[dict[str, str]]:
    with csv_path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        fieldnames = set(reader.fieldnames or ())
        missing_columns = set(REQUIRED_COLUMNS) - fieldnames
        if missing_columns:
            raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing_columns))}")
        rows = list(reader)

    if not rows:
        raise ValueError("CSV contains no review rows")
    if any(not row["id"].strip() for row in rows):
        raise ValueError("CSV contains an empty id")
    if any(row["review_status"] not in ALLOWED_REVIEW_STATUSES for row in rows):
        raise ValueError(f"review_status must be one of: {', '.join(sorted(ALLOWED_REVIEW_STATUSES))}")

    try:
        ids = [int(row["id"]) for row in rows]
    except ValueError as error:
        raise ValueError("CSV contains a non-integer id") from error
    if len(ids) != len(set(ids)):
        raise ValueError("CSV contains duplicate ids")
    return rows


def count_rows(connection: sqlite3.Connection) -> Counts:
    total = connection.execute("SELECT COUNT(*) FROM truck_events").fetchone()[0]
    not_pending = connection.execute(
        "SELECT COUNT(*) FROM truck_events WHERE review_status != 'pending'"
    ).fetchone()[0]
    return Counts(total=total, not_pending=not_pending)


def database_rows(connection: sqlite3.Connection, ids: Iterable[int]) -> dict[int, sqlite3.Row]:
    ids = list(ids)
    placeholders = ",".join("?" for _ in ids)
    rows = connection.execute(
        f"SELECT * FROM truck_events WHERE id IN ({placeholders})", ids
    ).fetchall()
    return {row["id"]: row for row in rows}


def values_match(column: str, database_value: object, csv_value: str) -> bool:
    if column in TEXT_COLUMNS:
        return str(database_value or "") == csv_value
    if column in INTEGER_COLUMNS:
        return int(database_value) == int(csv_value)
    if column in FLOAT_COLUMNS:
        return float(database_value) == float(csv_value)
    raise ValueError(f"Unsupported comparison column: {column}")


def validate_immutable_fields(reviews: list[dict[str, str]], rows: dict[int, sqlite3.Row]) -> None:
    mismatches: list[str] = []
    for review in reviews:
        event = rows[int(review["id"])]
        for column in (*TEXT_COLUMNS, *INTEGER_COLUMNS, *FLOAT_COLUMNS):
            if not values_match(column, event[column], review[column]):
                mismatches.append(f"id={review['id']} column={column}")
    if mismatches:
        preview = "; ".join(mismatches[:10])
        raise ValueError(f"CSV does not match immutable database fields ({preview})")


def review_values_differ(event: sqlite3.Row, review: dict[str, str]) -> bool:
    return any((event[column] or "") != review[column] for column in REVIEW_COLUMNS)


def main() -> None:
    args = parse_args()
    reviews = read_reviews(args.csv_path)
    ids = [int(review["id"]) for review in reviews]

    with sqlite3.connect(args.database) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 30000")
        connection.execute("BEGIN IMMEDIATE")
        try:
            before = count_rows(connection)
            existing_rows = database_rows(connection, ids)
            missing_ids = sorted(set(ids) - set(existing_rows))
            if missing_ids:
                raise ValueError(f"CSV ids not found in truck_events: {missing_ids[:10]}")
            validate_immutable_fields(reviews, existing_rows)

            changed_reviews = [
                review for review in reviews if review_values_differ(existing_rows[int(review["id"])], review)
            ]
            connection.executemany(
                "UPDATE truck_events SET review_status = ?, true_label = ?, notes = ? WHERE id = ?",
                [tuple(review[column] for column in REVIEW_COLUMNS) + (int(review["id"]),) for review in changed_reviews],
            )

            verified_rows = database_rows(connection, ids)
            mismatches = [
                review["id"]
                for review in reviews
                if review_values_differ(verified_rows[int(review["id"])], review)
            ]
            if mismatches:
                raise RuntimeError(f"Post-update review verification failed for ids: {mismatches[:10]}")
            after = count_rows(connection)
            if after.total != before.total:
                raise RuntimeError("truck_events row count changed; transaction rolled back")

            if args.dry_run:
                connection.rollback()
            else:
                connection.commit()
        except Exception:
            connection.rollback()
            raise

    mode = "Dry run; no rows changed" if args.dry_run else "Import committed"
    print(mode)
    print(f"CSV target rows: {len(reviews)}")
    print(f"Rows updated: {len(changed_reviews)}")
    print(f"Total rows: {before.total} -> {after.total}")
    print(f"Status != pending: {before.not_pending} -> {after.not_pending}")


if __name__ == "__main__":
    main()
