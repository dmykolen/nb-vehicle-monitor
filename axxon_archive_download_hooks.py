#!/usr/bin/env python3
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from pydantic import AnyHttpUrl, Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, CliPositionalArg, SettingsConfigDict

log = logging.getLogger("axxon")


class Settings(BaseSettings, cli_parse_args=True, cli_kebab_case=True, cli_implicit_flags=True):
    model_config = SettingsConfigDict(env_prefix="AXXON_", env_file=".env", extra="ignore")

    start: CliPositionalArg[datetime] = Field(
        description="Start time with timezone, e.g. 2026-06-22T09:04:52Z"
    )
    end: CliPositionalArg[datetime] = Field(
        description="End time with timezone, e.g. 2026-06-22T09:16:31Z"
    )
    base_url: AnyHttpUrl = "http://192.168.209.133"
    username: str = "foto"
    password: SecretStr = SecretStr("vfotov")
    camera_id: str = "5019"
    output: Path | None = None
    initial_poll_delay: float = Field(default=30.0, ge=0)
    poll_interval: float = Field(default=10.0, gt=0)
    wait_timeout: float = Field(default=0.0, ge=0)
    overwrite: bool = False
    probe: bool = True
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def validate_period(self) -> "Settings":
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("start and end must include a timezone")
        if self.end <= self.start:
            raise ValueError("end must be later than start")
        return self


def logged_headers(headers: httpx.Headers) -> dict[str, str]:
    result = dict(headers)
    if "authorization" in result:
        result["authorization"] = "<redacted>"
    return result


def log_request(request: httpx.Request) -> None:
    body = request.content.decode(errors="replace") if request.content else "<empty>"
    log.info(
        "HTTP request\n%s %s\nheaders=%s\nbody=%s",
        request.method,
        request.url,
        json.dumps(logged_headers(request.headers), indent=2, ensure_ascii=False),
        body,
    )


def log_response(response: httpx.Response) -> None:
    content_type = response.headers.get("content-type", "")
    body = "<streaming body omitted>"

    if "json" in content_type or content_type.startswith("text/"):
        response.read()
        try:
            body = json.dumps(response.json(), indent=2, ensure_ascii=False)
        except json.JSONDecodeError:
            body = response.text or "<empty>"

    log.info(
        "HTTP response\n%s %s -> %s\nheaders=%s\nbody=%s",
        response.request.method,
        response.request.url,
        response.status_code,
        json.dumps(dict(response.headers), indent=2, ensure_ascii=False),
        body,
    )


def utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


# def api_time(value: datetime) -> str:
#     return utc(value).strftime("%Y-%m-%dT%H:%M:%SZ")

def api_time(value: datetime) -> str:
    return (
        value.astimezone(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def output_path(settings: Settings) -> Path:
    if settings.output:
        return settings.output
    start, end = utc(settings.start), utc(settings.end)
    return Path(
        f"cam_{settings.camera_id}_{start:%Y%m%d_%H%M%S}__"
        f"{end:%Y%m%d_%H%M%S}.mp4"
    )


def create_task(client: httpx.Client, settings: Settings) -> str:
    response = client.post(
        "/createarchivetask",
        json={
            "CameraId": settings.camera_id,
            "From": api_time(settings.start),
            "To": api_time(settings.end),
            "Format": "mp4",
        },
    )
    response.raise_for_status()
    data = response.json()

    if error := data.get("ErrorMessage"):
        raise RuntimeError(f"Axxon task creation failed: {error}")
    if not (task_id := data.get("ArchiveTaskId")):
        raise RuntimeError("Axxon response has no ArchiveTaskId")
    return str(task_id)


def wait_for_download(
    client: httpx.Client,
    task_id: str,
    settings: Settings,
) -> str:
    log.info(
        "Task %s created; waiting %.0f seconds before first status request",
        task_id,
        settings.initial_poll_delay,
    )
    time.sleep(settings.initial_poll_delay)

    started = time.monotonic()

    while True:
        response = client.get(
            "/getarchivetaskstatus",
            params={"archivetaskid": task_id},
        )
        response.raise_for_status()
        data = response.json()

        state = str(data.get("State") or "Unknown")
        progress = data.get("Percents", 0)
        error = data.get("ErrorMessage")

        log.info(
            "Task %s: state=%s progress=%s%%",
            task_id,
            state,
            progress,
        )

        if state == "ReadyForDownload":
            url = data.get("Url")
            if not url:
                raise RuntimeError("Ready task has no download URL")
            return str(url)

        if state in {"Error", "Failed", "Cancelled", "Canceled"}:
            raise RuntimeError(f"Axxon export failed: {error or state}")

        if (
            settings.wait_timeout
            and time.monotonic() - started >= settings.wait_timeout
        ):
            raise TimeoutError(
                f"Task did not finish within {settings.wait_timeout:g} seconds"
            )

        time.sleep(settings.poll_interval)


def download(
    client: httpx.Client,
    url: str,
    destination: Path,
    overwrite: bool,
) -> None:
    if destination.exists() and not overwrite:
        raise FileExistsError(f"Output already exists: {destination}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(destination.suffix + ".part")
    partial.unlink(missing_ok=True)

    try:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length", 0))
            downloaded = 0
            next_percent = 10

            with partial.open("wb") as target:
                for chunk in response.iter_bytes(1024 * 1024):
                    target.write(chunk)
                    downloaded += len(chunk)

                    if total:
                        percent = downloaded * 100 // total
                        if percent >= next_percent:
                            log.info(
                                "Download: %d%% (%.1f/%.1f MiB)",
                                percent,
                                downloaded / 2**20,
                                total / 2**20,
                            )
                            next_percent = min(100, (percent // 10 + 1) * 10)
    except Exception:
        partial.unlink(missing_ok=True)
        raise

    partial.replace(destination)
    log.info("Saved: %s (%.1f MiB)", destination, destination.stat().st_size / 2**20)


def run(settings: Settings) -> None:
    destination = output_path(settings)

    log.info(
        "Camera=%s from=%s to=%s output=%s",
        settings.camera_id,
        api_time(settings.start),
        api_time(settings.end),
        destination,
    )

    with httpx.Client(
        base_url=str(settings.base_url).rstrip("/"),
        auth=httpx.BasicAuth(
            settings.username,
            settings.password.get_secret_value(),
        ),
        timeout=httpx.Timeout(60.0),
        follow_redirects=True,
        event_hooks={
            "request": [log_request],
            "response": [log_response],
        },
    ) as client:
        task_id = create_task(client, settings)
        log.info("Task ID: %s", task_id)
        url = wait_for_download(client, task_id, settings)
        download(client, url, destination, settings.overwrite)

    if settings.probe and shutil.which("ffprobe"):
        subprocess.run(["ffprobe", "-hide_banner", str(destination)], check=False)


def main() -> int:
    try:
        settings = Settings()
    except ValidationError as exc:
        print(exc, file=sys.stderr)
        return 2

    logging.basicConfig(
        level=getattr(logging, settings.log_level),
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    try:
        run(settings)
        return 0
    except KeyboardInterrupt:
        log.warning("Interrupted")
        return 130
    except (httpx.HTTPError, OSError, RuntimeError, TimeoutError) as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
