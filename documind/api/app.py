"""The FastAPI application: REST and Server-Sent Events API, and the website."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware

from .. import __version__
from ..accounts import AccountError
from ..ingestion import SUPPORTED_EXTENSIONS
from ..pipeline import DocuMind
from . import accounts, chat, documents
from .context import Ctx, Site
from .pages import FRONTEND_DIR, add_pages
from .web import IdentityMiddleware

log = logging.getLogger(__name__)
DESCRIPTION = """Ask questions about your documents and get answers that cite the exact page and passage.

Create an API key in your account and send it as `Authorization: Bearer dm_...`. Without a key, requests work in a
temporary guest workspace that is tied to a cookie."""


def create_app(service: DocuMind | None = None) -> FastAPI:
    site = Site(service)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        site.service.missing_samples()
        site.accounts, site.chats  # creates their tables before the first request  # noqa: B018
        site.worker.start()
        if site.keep_awake:
            site.keep_awake.start()
        if site.mailer:
            site.mailer.in_background(site.mailer.check)
        yield
        if site.keep_awake:
            site.keep_awake.stop()
        if site.mailer:
            site.mailer.close()
        site.worker.stop()
        site.answering.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="DocuMind AI", version=__version__, lifespan=lifespan, redoc_url=None, description=DESCRIPTION)
    app.state.site = site
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(IdentityMiddleware, get_service=lambda: site.service, get_accounts=lambda: site.accounts)

    @app.exception_handler(AccountError)
    async def account_error(request: Request, exc: AccountError):
        return JSONResponse({"detail": str(exc), "field": exc.field}, 400)

    @app.get("/api/health", tags=["System"], summary="Server status")
    def health(ctx: Ctx):
        return {"status": "ok", "version": __version__, **ctx.service.status(), "supported_extensions": sorted(SUPPORTED_EXTENSIONS)}

    for module in (documents, chat, accounts):
        app.include_router(module.router)
    if FRONTEND_DIR.exists():
        add_pages(app)
    return app
