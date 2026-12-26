"""Keeps a server on free hosting awake during set hours.

Free hosts put a web service to sleep after some minutes without visitors, and the next visitor then
waits about a minute or sees an error page. A small request to the site's own public address counts as
a visit. Outside the set hours the server may sleep, because the free hours of a month are limited."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timezone
from urllib.request import urlopen

log = logging.getLogger(__name__)
INTERVAL = 600  # seconds; Render sleeps after 15 minutes, so one failed request does no harm


def parse_hours(hours: str) -> tuple[time, time]:
    """ "00:30-20:30" as start and end."""
    try:
        start, end = (time.fromisoformat(part.strip()) for part in hours.split("-"))
    except ValueError:
        raise ValueError(f"Awake hours must look like 00:30-20:30, not {hours!r}") from None
    return start, end


class KeepAwake:
    def __init__(self, site_url: str, hours: str, interval: float = INTERVAL):
        self.url = site_url.rstrip("/") + "/api/health"
        self.start_time, self.end_time = parse_hours(hours)
        self.interval = interval
        self._stop = threading.Event()

    def is_time(self, now: datetime | None = None) -> bool:
        clock = (now or datetime.now(timezone.utc)).time()
        if self.start_time <= self.end_time:
            return self.start_time <= clock < self.end_time
        return clock >= self.start_time or clock < self.end_time  # the hours run past midnight

    def start(self) -> None:
        threading.Thread(target=self._run, name="keep-awake", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            if self.is_time():
                try:
                    with urlopen(self.url, timeout=30):
                        pass
                except OSError as exc:
                    log.warning("Couldn't reach %s to stay awake: %s", self.url, exc)
