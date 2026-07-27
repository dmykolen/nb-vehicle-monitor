"""Persistence: one row per confirmed crossing + one per processed file."""

import re
from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, create_engine, event, inspect, make_url, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class TruckEvent(Base):
    __tablename__ = "truck_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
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
    __table_args__ = (
        Index(
            "ix_truck_events_captured_at_desc",
            captured_at.desc().nulls_last(),
        ).ddl_if(dialect="postgresql"),
        Index(
            "ix_truck_events_review_status_captured_at_desc",
            review_status,
            captured_at.desc().nulls_last(),
        ).ddl_if(dialect="postgresql"),
        Index("ix_truck_events_captured_at", captured_at).ddl_if(dialect="sqlite"),
        Index(
            "ix_truck_events_review_status_captured_at",
            review_status,
            captured_at,
        ).ddl_if(dialect="sqlite"),
        Index("ix_truck_events_source", source),
    )

    def __repr__(self) -> str:
        return (
            f"TruckEvent(id={self.id}, t={self.video_ts_s:.1f}s, track={self.track_id}, "
            f"{self.class_name} conf={self.confidence:.2f})"
        )


class Run(Base):
    """One processed source file: lets the batch runner resume after restarts."""

    __tablename__ = "runs"
    __table_args__ = (
        Index(
            "ix_runs_finished_source",
            "source",
            postgresql_where=text("finished_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str]
    device: Mapped[str]
    capture_start: Mapped[datetime | None] = mapped_column(default=None)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc)
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    events: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(default=None)


def _migrate(engine) -> None:
    """Add columns introduced after the first deployments."""
    insp = inspect(engine)
    existing = {c["name"] for c in insp.get_columns("truck_events")}
    captured_type = (
        "TIMESTAMP WITHOUT TIME ZONE"
        if engine.dialect.name == "postgresql"
        else "DATETIME"
    )
    wanted = {"captured_at": captured_type, "source": "VARCHAR"}
    with engine.begin() as conn:
        for name, ddl in wanted.items():
            if name not in existing:
                conn.execute(text(f"ALTER TABLE truck_events ADD COLUMN {name} {ddl}"))
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            index.create(engine, checkfirst=True)


def make_engine(db_url: str, db_schema: str | None = None) -> Engine:
    url = make_url(db_url)
    sqlite = url.get_backend_name() == "sqlite"
    postgres = url.get_backend_name() == "postgresql"
    if sqlite:
        db_schema = None
    elif db_schema and not postgres:
        raise ValueError("db_schema is supported only for PostgreSQL")
    if db_schema and not re.fullmatch(r"[a-z_][a-z0-9_]*", db_schema):
        raise ValueError("db_schema must be a lowercase PostgreSQL identifier")
    if url.drivername == "postgresql":
        url = url.set(drivername="postgresql+psycopg")
    if sqlite and url.database and url.database != ":memory:":
        from pathlib import Path

        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"timeout": 30} if sqlite else {"connect_timeout": 10}
    if db_schema:
        connect_args["options"] = f"-csearch_path={db_schema}"
    engine = create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=not sqlite,
    )

    if sqlite:
        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()
    elif db_schema:
        @event.listens_for(engine, "connect")
        def _verify_schema(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("SELECT current_schema()")
            current = cur.fetchone()[0]
            cur.close()
            if current != db_schema:
                raise RuntimeError(
                    f"PostgreSQL current_schema is {current!r}, expected {db_schema!r}"
                )

    return engine


def make_session_factory(db_url: str, db_schema: str | None = None) -> sessionmaker:
    engine = make_engine(db_url, db_schema)

    Base.metadata.create_all(engine)
    _migrate(engine)
    return sessionmaker(engine, expire_on_commit=False)
