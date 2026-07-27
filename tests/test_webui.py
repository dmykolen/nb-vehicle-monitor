import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from vehicle_monitor.config import Settings
from vehicle_monitor.db import TruckEvent, make_session_factory
from vehicle_monitor.webui import create_app


class WebUiDatabaseTests(unittest.TestCase):
    def test_filtered_analytics_use_portable_dates_and_hours(self):
        with tempfile.TemporaryDirectory() as directory:
            db_url = f"sqlite:///{Path(directory) / 'events.db'}"
            session_factory = make_session_factory(db_url)
            with session_factory() as session:
                session.add(TruckEvent(
                    created_at=datetime.now(timezone.utc),
                    captured_at=datetime(2026, 7, 23, 9, 15),
                    source="test.mp4", video_ts_s=1, frame_index=1, track_id=1,
                    class_id=7, class_name="truck", confidence=.9,
                    direction="ltr", frame_path="", crop_path="",
                ))
                session.commit()

            client = TestClient(create_app(Settings(_cli_parse_args=False, db_url=db_url)))
            self.assertEqual(client.get("/api/stats?date=2026-07-23").json()["total"], 1)
            analytics = client.get(
                "/api/analytics?from=2026-07-23&to=2026-07-23"
            ).json()
            self.assertEqual(analytics["by_day"], {"2026-07-23": 1})
            self.assertEqual(analytics["by_hour"], {"09": 1})

    def test_events_are_paginated_newest_first(self):
        with tempfile.TemporaryDirectory() as directory:
            db_url = f"sqlite:///{Path(directory) / 'events.db'}"
            session_factory = make_session_factory(db_url)
            with session_factory() as session:
                for event_id in range(3):
                    session.add(TruckEvent(
                        created_at=datetime.now(timezone.utc),
                        captured_at=datetime(2026, 7, 23, 9, event_id),
                        source=f"test-{event_id}.mp4", video_ts_s=event_id,
                        frame_index=event_id, track_id=event_id,
                        class_id=7, class_name="truck", confidence=.9,
                        direction="ltr", frame_path="", crop_path="",
                    ))
                session.commit()

            client = TestClient(create_app(Settings(_cli_parse_args=False, db_url=db_url)))
            first = client.get("/api/events?limit=2").json()
            second = client.get("/api/events?limit=2&offset=2").json()
            self.assertEqual([event["source"] for event in first], ["test-2.mp4", "test-1.mp4"])
            self.assertEqual([event["source"] for event in second], ["test-0.mp4"])


if __name__ == "__main__":
    unittest.main()
