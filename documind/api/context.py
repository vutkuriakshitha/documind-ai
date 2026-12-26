"""What request handlers work with: the services, who is asking, and what they may touch."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from ..accounts import Accounts
from ..awake import KeepAwake
from ..chats import Chats
from ..jobs import Worker
from ..mail import Mailer
from ..pipeline import DocuMind
from ..store import ChunkRecord
from ..tools import Tools
from .web import RateLimiter

log = logging.getLogger(__name__)
ANSWER_THREADS = 8
MAX_WAITING = 40  # answers in progress or waiting; beyond this, asking again shortly is quicker for everybody


class Site:
    """The services behind the API, created when they are first needed."""

    def __init__(self, service: DocuMind | None = None):
        self._service, self._lock = service, threading.RLock()
        self.answering = ThreadPoolExecutor(ANSWER_THREADS, thread_name_prefix="answer")
        self.waiting = 0

    @property
    def service(self) -> DocuMind:
        with self._lock:
            if self._service is None:
                self._service = DocuMind()
            return self._service

    @cached_property
    def accounts(self) -> Accounts:
        with self._lock:
            return Accounts(self.service.db)

    @cached_property
    def chats(self) -> Chats:
        with self._lock:
            return Chats(self.service.db)

    @cached_property
    def tools(self) -> Tools:
        return Tools(self.service)

    @cached_property
    def limiter(self) -> RateLimiter:
        return RateLimiter(self.service.settings.client_ip_header)

    @cached_property
    def worker(self) -> Worker:
        return Worker(self.service)

    @cached_property
    def mailer(self) -> Mailer | None:
        settings = self.service.settings
        if not (settings.public_mode and settings.brevo_api_key):
            return None
        if not settings.site_url:
            log.warning("Email is off: set DOCUMIND_SITE_URL, which the links in emails start with")
            return None
        return Mailer(settings.brevo_api_key, settings.email_sender)

    @cached_property
    def keep_awake(self) -> KeepAwake | None:
        settings = self.service.settings
        if settings.awake_hours and settings.site_url:
            return KeepAwake(settings.site_url, settings.awake_hours)
        return None


@dataclass
class Context:
    site: Site
    request: Request
    user: dict | None
    workspace: str

    @property
    def service(self) -> DocuMind:
        return self.site.service

    @property
    def settings(self):
        return self.site.service.settings

    @property
    def visitor(self) -> str:
        """Who limits are counted for."""
        return self.user["id"] if self.user else self.site.limiter.client(self.request)

    def limit(self, action: str, limit: int, window: float, amount: int = 1, who: str | None = None) -> None:
        if self.settings.public_mode:
            self.site.limiter.check(who or self.visitor, action, limit, window, amount)

    def account(self, in_browser: bool = False) -> dict:
        """The signed-in person. With `in_browser`, an API key isn't enough, so a leaked key can't take over an account."""
        if self.user is None:
            raise HTTPException(401, "Log in to do this.")
        if in_browser and not self.user.get("session_id"):
            raise HTTPException(403, "This can only be done on the website, not with an API key.")
        return self.user

    def document(self, doc_id: str) -> dict:
        doc = self.service.get(doc_id, self.workspace)
        if doc is None:
            raise HTTPException(404, "Document not found")
        return doc

    def passage(self, chunk_id: str) -> tuple[ChunkRecord, dict]:
        found = self.service.get_chunk(chunk_id, self.workspace)
        if found is None:
            raise HTTPException(404, "Passage not found")
        return found


def _context(request: Request) -> Context:
    return Context(request.app.state.site, request, request.state.user, request.state.workspace)


Ctx = Annotated[Context, Depends(_context)]


def public_doc(doc: dict) -> dict:
    hidden = ("stored_path", "sha256", "workspace", "attempts", "lease_until", "embedder", "indexed_at")
    return {**{k: v for k, v in doc.items() if k not in hidden}, "stats": {k: v for k, v in doc["stats"].items() if k != "layout"}}


def public_chunk(chunk: ChunkRecord) -> dict:
    return {"id": chunk.id, "doc_id": chunk.doc_id, "idx": chunk.idx, "type": chunk.type, "text": chunk.text, "page": chunk.page,
            "section": chunk.section, "has_image": bool(chunk.figure_path)}
