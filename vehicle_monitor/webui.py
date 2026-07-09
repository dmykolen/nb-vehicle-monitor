"""Review web UI: FastAPI backend for the single-file frontend (review.html).

Serves the events DB as JSON, evidence images as static files, and annotated
videos transcoded once to H.264 (browsers cannot play OpenCV's mp4v) via the
system ffmpeg into ``data/web/``.
"""

import logging
import subprocess
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import func, select

from .config import Settings
from .db import TruckEvent, make_session_factory

log = logging.getLogger("ui")
WEB_CACHE = Path("data/web")
CLASSES = ["truck", "car", "bus", "motorcycle", "other"]


class Review(BaseModel):
    review_status: str | None = None  # pending | confirmed | rejected
    true_label: str | None = None
    notes: str | None = None


def _serialize(e: TruckEvent) -> dict:
    def url(p: str) -> str | None:
        return f"/{p}" if p and Path(p).is_file() and not Path(p).is_absolute() else None

    return {
        "id": e.id, "created_at": e.created_at.isoformat() + "Z",
        "captured_at": e.captured_at.isoformat() if e.captured_at else None,
        "source": e.source,
        "video_ts_s": e.video_ts_s, "frame_index": e.frame_index,
        "track_id": e.track_id, "class_name": e.class_name,
        "confidence": e.confidence, "direction": e.direction,
        "review_status": e.review_status, "true_label": e.true_label,
        "notes": e.notes, "frame_url": url(e.frame_path), "crop_url": url(e.crop_path),
    }


def _event_date():
    """Business date of an event: capture date when known, else processing date."""
    return func.date(func.coalesce(TruckEvent.captured_at, TruckEvent.created_at))


def _codec(path: Path) -> str:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    return r.stdout.strip()


def _browser_video(src: Path) -> Path | None:
    """Return an H.264 copy of src (transcoding once into the cache)."""
    if _codec(src) == "h264" and src.parts[0] == "data":
        return src
    WEB_CACHE.mkdir(parents=True, exist_ok=True)
    out = WEB_CACHE / f"{src.parent.name}__{src.name}"
    if not out.is_file() or out.stat().st_mtime < src.stat().st_mtime:
        log.info("transcoding %s for browser playback", src)
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", str(out)])
        if r.returncode:
            return None
    return out


def create_app(cfg: Settings) -> FastAPI:
    app = FastAPI(title="vehicle-monitor review")
    session_factory = make_session_factory(cfg.db_url)

    @app.get("/api/events")
    def events(date: str | None = None, status: str | None = None):
        q = select(TruckEvent).order_by(
            func.coalesce(TruckEvent.captured_at, TruckEvent.created_at).desc())
        if date:
            q = q.where(_event_date() == date)
        if status:
            q = q.where(TruckEvent.review_status == status)
        with session_factory() as s:
            return [_serialize(e) for e in s.scalars(q)]

    @app.get("/api/stats")
    def stats():
        with session_factory() as s:
            by_status = dict(s.execute(
                select(TruckEvent.review_status, func.count()).group_by(TruckEvent.review_status)).all())
            by_date = dict(s.execute(
                select(_event_date(), func.count())
                .group_by(_event_date()).order_by(_event_date())).all())
            by_class = dict(s.execute(
                select(TruckEvent.class_name, func.count()).group_by(TruckEvent.class_name)).all())
        return {"total": sum(by_status.values()), "by_status": by_status,
                "by_date": by_date, "by_class": by_class, "classes": CLASSES}

    @app.patch("/api/events/{event_id}")
    def review(event_id: int, r: Review):
        with session_factory() as s:
            e = s.get(TruckEvent, event_id)
            if e is None:
                raise HTTPException(404)
            for field, value in r.model_dump(exclude_none=True).items():
                setattr(e, field, value)
            s.commit()
            return _serialize(e)

    @app.get("/api/videos")
    def videos():
        out = []
        for src in sorted([*Path().glob("*.mp4"), *Path("data").glob("*.mp4")]):
            if src.stat().st_size > 60e6:
                continue  # raw 30-min source, not a review artifact
            playable = _browser_video(src)
            if playable:
                out.append({"name": str(src), "url": f"/{playable.as_posix()}"})
        return out

    @app.get("/")
    def index():
        return FileResponse(Path(__file__).parent / "review.html")

    if Path("data").is_dir():
        app.mount("/data", StaticFiles(directory="data"), name="data")
    return app


def main() -> None:
    cfg = Settings()
    logging.basicConfig(level=cfg.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(cfg), host="127.0.0.1", port=cfg.web_port, log_level="warning")


if __name__ == "__main__":
    main()
