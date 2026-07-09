"""SQLite persistence: one row per confirmed crossing + one per processed file.

The engine runs in WAL mode with a generous busy timeout so two app instances
(one per GPU) can write to the same database concurrently.
"""

from datetime import datetime, timezone

from sqlalchemy import create_engine, event, inspect, make_url, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class TruckEvent(Base):
    __tablename__ = "truck_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(timezone.utc)
    )  # when the app registered the event (UTC)
    captured_at: Mapped[datetime | None] = mapped_column(default=None)
    # ^ when it actually happened on camera (local Kyiv time); None if unknown
    source: Mapped[str | None] = mapped_column(default=None)  # video file / stream
    video_ts_s: Mapped[float]  # seconds from the start of the source video/stream
    frame_index: Mapped[int]
    track_id: Mapped[int]
    class_id: Mapped[int]
    class_name: Mapped[str]
    confidence: Mapped[float]
    direction: Mapped[str]
    frame_path: Mapped[str]  # annotated full frame (evidence)
    crop_path: Mapped[str]  # tight crop of the vehicle (evidence)
    review_status: Mapped[str] = mapped_column(default="pending")  # pending|confirmed|rejected
    true_label: Mapped[str | None] = mapped_column(default=None)  # set by human review
    notes: Mapped[str | None] = mapped_column(default=None)

    def __repr__(self) -> str:
        return (
            f"TruckEvent(id={self.id}, t={self.video_ts_s:.1f}s, track={self.track_id}, "
            f"{self.class_name} conf={self.confidence:.2f})"
        )


class Run(Base):
    """One processed source file: lets the batch runner resume after restarts."""

    __tablename__ = "runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str]
    device: Mapped[str]
    capture_start: Mapped[datetime | None] = mapped_column(default=None)
    started_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(timezone.utc)
    )
    finished_at: Mapped[datetime | None] = mapped_column(default=None)
    events: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(default=None)


def _migrate(engine) -> None:
    """Add columns introduced after the first deployments (SQLite ALTER ADD)."""
    insp = inspect(engine)
    existing = {c["name"] for c in insp.get_columns("truck_events")}
    wanted = {"captured_at": "DATETIME", "source": "VARCHAR"}
    with engine.begin() as conn:
        for name, ddl in wanted.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE truck_events ADD COLUMN {name} {ddl}"))


def make_session_factory(db_url: str) -> sessionmaker:
    url = make_url(db_url)
    if url.database:  # ensure parent dir exists for sqlite files
        from pathlib import Path

        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(db_url, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    Base.metadata.create_all(engine)
    _migrate(engine)
    return sessionmaker(engine, expire_on_commit=False)
