"""Review web UI: FastAPI backend for the single-file frontend (review.html).

Serves the events DB as JSON, evidence images as static files, and annotated
videos transcoded once to H.264 (browsers cannot play OpenCV's mp4v) via the
system ffmpeg into ``data/web/``.
"""

import csv
import io
import logging
import subprocess
from collections import defaultdict
from datetime import date as Date
from datetime import timezone
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import extract, func, select

from .config import Settings
from .db import TruckEvent, make_session_factory

log = logging.getLogger("vehicle_monitor.ui")
WEB_CACHE = Path("data/web")
CLASSES = ["truck", "car", "bus", "motorcycle", "other"]


class Review(BaseModel):
    review_status: str | None = None  # pending | confirmed | rejected
    true_label: str | None = None
    notes: str | None = None


def _serialize(e: TruckEvent) -> dict:
    def url(p: str) -> str | None:
        return f"/{p}" if p and Path(p).is_file() and not Path(p).is_absolute() else None

    effective_class_name = (e.true_label or "").strip() or e.class_name
    created_at = e.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return {
        "id": e.id, "created_at": created_at.isoformat().replace("+00:00", "Z"),
        "captured_at": e.captured_at.isoformat() if e.captured_at else None,
        "source": e.source,
        "video_ts_s": e.video_ts_s, "frame_index": e.frame_index,
        "track_id": e.track_id, "class_name": e.class_name,
        "effective_class_name": effective_class_name,
        "confidence": e.confidence, "direction": e.direction,
        "review_status": e.review_status, "true_label": e.true_label,
        "notes": e.notes, "frame_url": url(e.frame_path), "crop_url": url(e.crop_path),
    }


def _event_date():
    """Business date of an event: capture date when known, else processing date."""
    return func.date(func.coalesce(TruckEvent.captured_at, TruckEvent.created_at))


def _effective_class_name():
    """Reviewed class when set, otherwise the detector's original class."""
    return func.coalesce(func.nullif(func.trim(TruckEvent.true_label), ""), TruckEvent.class_name)


def _event_hour():
    """Hour-of-day of the capture (or processing) time."""
    return extract("hour", func.coalesce(TruckEvent.captured_at, TruckEvent.created_at))


def _range_filters(frm: str | None, to: str | None, class_name: str | None):
    """Analytics filters: inclusive date range on business date + class."""
    f = []
    if frm:
        f.append(_event_date() >= Date.fromisoformat(frm))
    if to:
        f.append(_event_date() <= Date.fromisoformat(to))
    if class_name:
        f.append(_effective_class_name() == class_name)
    return f


def _event_filters(
    date: str | None = None,
    status: str | None = None,
    class_name: str | None = None,
    exclude: str | None = None,
):
    filters = []
    if date and exclude != "date":
        filters.append(_event_date() == Date.fromisoformat(date))
    if status and exclude != "status":
        filters.append(TruckEvent.review_status == status)
    if class_name and exclude != "class_name":
        filters.append(_effective_class_name() == class_name)
    return filters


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
    session_factory = make_session_factory(cfg.db_url, cfg.db_schema)

    @app.get("/api/events")
    def events(
        date: str | None = None,
        status: str | None = None,
        class_name: str | None = None,
        limit: int = Query(120, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ):
        q = (
            select(TruckEvent)
            .where(*_event_filters(date, status, class_name))
            .order_by(
                TruckEvent.captured_at.desc().nulls_last(),
                TruckEvent.created_at.desc(),
            )
            .offset(offset)
            .limit(limit)
        )
        with session_factory() as s:
            return [_serialize(e) for e in s.scalars(q)]

    @app.get("/api/stats")
    def stats(
        date: str | None = None,
        status: str | None = None,
        class_name: str | None = None,
    ):
        with session_factory() as s:
            effective_class = _effective_class_name()
            by_status = dict(s.execute(
                select(TruckEvent.review_status, func.count())
                .where(*_event_filters(date, status, class_name, "status"))
                .group_by(TruckEvent.review_status)).all())
            by_date = {str(k): n for k, n in s.execute(
                select(_event_date(), func.count())
                .where(*_event_filters(date, status, class_name, "date"))
                .group_by(_event_date()).order_by(_event_date())).all()}
            by_class = dict(s.execute(
                select(effective_class, func.count())
                .where(*_event_filters(date, status, class_name, "class_name"))
                .group_by(effective_class)).all())
            total = s.scalar(
                select(func.count()).select_from(TruckEvent)
                .where(*_event_filters(date, status, class_name))
            ) or 0
        return {"total": total, "by_status": by_status,
                "by_date": by_date, "by_class": by_class, "classes": CLASSES}

    @app.get("/api/analytics")
    def analytics(
        frm: str | None = Query(None, alias="from"),
        to: str | None = None,
        class_name: str | None = None,
    ):
        filt = _range_filters(frm, to, class_name)
        with session_factory() as s:
            def grouped(expr):
                return dict(s.execute(
                    select(expr, func.count()).where(*filt)
                    .group_by(expr).order_by(expr)).all())
            by_day = {str(k): n for k, n in grouped(_event_date()).items()}
            by_hour = {f"{int(k):02d}": n for k, n in grouped(_event_hour()).items()}
            by_class = grouped(_effective_class_name())
            by_status = grouped(TruckEvent.review_status)
        total = sum(by_status.values())
        peak_hour = max(by_hour, key=by_hour.get) if by_hour else None
        return {
            "by_day": by_day, "by_hour": by_hour, "by_class": by_class,
            "by_status": by_status, "total": total,
            "trucks": by_class.get("truck", 0), "days": len(by_day),
            "avg_per_day": round(total / len(by_day), 1) if by_day else 0,
            "peak_hour": peak_hour, "classes": CLASSES,
        }

    @app.get("/api/export.csv")
    def export_csv(
        frm: str | None = Query(None, alias="from"),
        to: str | None = None,
        status: str | None = None,
        class_name: str | None = None,
    ):
        filt = _range_filters(frm, to, class_name)
        if status:
            filt.append(TruckEvent.review_status == status)
        with session_factory() as s:
            rows = list(s.scalars(
                select(TruckEvent).where(*filt)
                .order_by(func.coalesce(TruckEvent.captured_at, TruckEvent.created_at))))
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "captured_at", "processed_at", "source", "class_detected",
                    "class_final", "confidence", "direction", "review_status",
                    "true_label", "notes", "frame_path", "crop_path"])
        for e in rows:
            final = (e.true_label or "").strip() or e.class_name
            w.writerow([e.id, e.captured_at.isoformat(sep=" ") if e.captured_at else "",
                        e.created_at.isoformat(sep=" "), e.source, e.class_name, final,
                        e.confidence, e.direction, e.review_status, e.true_label or "",
                        (e.notes or "").replace("\n", " "), e.frame_path, e.crop_path])
        return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=events.csv"})

    @app.get("/api/summary.csv")
    def summary_csv(
        frm: str | None = Query(None, alias="from"),
        to: str | None = None,
        class_name: str | None = None,
    ):
        filt = _range_filters(frm, to, class_name)
        day = _event_date()
        effective_class = _effective_class_name()
        with session_factory() as s:
            cls_rows = s.execute(select(day, effective_class, func.count())
                                 .where(*filt).group_by(day, effective_class)).all()
            st_rows = s.execute(select(day, TruckEvent.review_status, func.count())
                                .where(*filt).group_by(day, TruckEvent.review_status)).all()
        days: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for d, cls, n in cls_rows:
            days[d][cls] += n
            days[d]["total"] += n
        for d, st, n in st_rows:
            days[d][st] += n
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["date", "total", "truck", "car", "bus", "motorcycle", "other",
                    "confirmed", "rejected", "pending"])
        for d in sorted(days):
            r = days[d]
            w.writerow([d, r["total"], *(r.get(k, 0) for k in
                        ("truck", "car", "bus", "motorcycle", "other",
                         "confirmed", "rejected", "pending"))])
        return Response(buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": "attachment; filename=daily_summary.csv"})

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
    uvicorn.run(create_app(cfg), host="0.0.0.0", port=cfg.web_port, log_level="info")


if __name__ == "__main__":
    main()
