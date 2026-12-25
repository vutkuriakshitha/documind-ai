"""Server-Sent Events from work that runs in a thread."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable, Iterator

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from .context import MAX_WAITING, Site

log = logging.getLogger(__name__)


async def stream_events(site: Site, produce: Callable[[], Iterator[dict]], expected: type[Exception] | tuple = ()) -> StreamingResponse:
    """Send each event that `produce` yields as soon as it is ready. Exceptions of the `expected`
    kind carry a message for the person; anything else is logged and gets a general one."""
    if site.waiting >= MAX_WAITING:
        raise HTTPException(503, "DocuMind is very busy right now. Please try again in a few seconds.", headers={"Retry-After": "5"})
    loop, stopped = asyncio.get_running_loop(), threading.Event()
    queue: asyncio.Queue = asyncio.Queue()

    def emit(event: dict | None) -> None:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:  # the server is shutting down
            stopped.set()

    def work() -> None:
        try:
            for event in produce():
                if stopped.is_set():
                    return
                emit(event)
        except expected as exc:
            emit({"type": "error", "message": str(exc)})
        except Exception:
            log.exception("Streaming failed")
            emit({"type": "error", "message": "Something went wrong while answering. Please try again."})
        finally:
            emit(None)

    site.waiting += 1
    future = loop.run_in_executor(site.answering, work)

    def finished(_) -> None:
        site.waiting -= 1

    future.add_done_callback(finished)

    async def events():
        try:
            while (event := await queue.get()) is not None:
                yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"
        finally:
            stopped.set()

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
