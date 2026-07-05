"""SQLite persistence: one row per confirmed truck crossing."""

from datetime import datetime, timezone

from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class TruckEvent(Base):
    __tablename__ = "truck_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(timezone.utc)
    )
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


def make_session_factory(db_url: str) -> sessionmaker:
    url = make_url(db_url)
    if url.database:  # ensure parent dir exists for sqlite files
        from pathlib import Path

        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(db_url)
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)
