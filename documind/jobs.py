"""Background work: reading uploaded documents and cleaning up."""

from __future__ import annotations

import logging
import threading
import time

from .pipeline import DocuMind
from .store import LOCAL

log = logging.getLogger(__name__)
IDLE_CHECK = 900  # seconds; uploads wake the worker at once, so this only catches work left by another server
HOUSEKEEPING = 1800


def clean_up(service: DocuMind) -> None:
    """Delete what visitors without an account left behind, once it is older than the limit."""
    db, now = service.db, time.time()
    limit = now - service.settings.upload_ttl_hours * 3600
    guest = f"workspace != '{LOCAL}' AND workspace NOT IN (SELECT workspace FROM users)"
    for row in db.all(f"SELECT id, workspace FROM documents WHERE created_at < ? AND {guest}", (limit,)):
        service.delete(row["id"], row["workspace"])
    with db.tx() as t:
        old_chats = f"SELECT id FROM chats WHERE updated_at < ? AND {guest}"
        t.run(f"DELETE FROM messages WHERE chat_id IN ({old_chats})", (limit,))
        t.run(f"DELETE FROM chats WHERE updated_at < ? AND {guest}", (limit,))
        for table in ("hidden", "collections"):
            t.run(f"DELETE FROM {table} WHERE created_at < ? AND {guest}", (limit,))
        t.run("DELETE FROM sessions WHERE expires_at < ?", (now,))
    service.files.trim()


class Worker:
    """One thread that empties the queue. The queue itself is in the database, so documents survive
    a restart and several servers can work through it together."""

    def __init__(self, service: DocuMind):
        self.service = service
        self._wake, self._stopping = threading.Event(), False
        self._thread = threading.Thread(target=self._run, name="worker", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stopping = True
        self._wake.set()

    def _run(self) -> None:
        cleaned = 0.0
        while not self._stopping:
            self._wake.clear()
            try:
                while not self._stopping and self.service.process_next():
                    pass
                if time.monotonic() - cleaned > HOUSEKEEPING or not cleaned:
                    cleaned = time.monotonic()
                    clean_up(self.service)
            except Exception:
                if self._stopping:
                    return
                log.exception("Background work failed; trying again shortly")
                self._wake.wait(10)
                continue
            self._wake.wait(IDLE_CHECK)
