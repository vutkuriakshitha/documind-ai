"""The website's pages and static files."""

from __future__ import annotations

import hashlib
import re
from html import escape
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .context import Ctx

FRONTEND_DIR = Path(__file__).resolve().parent.parent.parent / "frontend"
PAGES = {
    "/": "index.html", "/app": "app.html", "/login": "login.html", "/signup": "signup.html", "/reset": "reset.html", "/new-password": "new-password.html", "/account": "account.html",
    "/developers": "developers.html", "/privacy": "privacy.html", "/terms": "terms.html",
}
LISTED = ("/", "/app", "/signup", "/developers", "/privacy", "/terms")  # for search engines


def _build(name: str) -> str:
    """A page with its shared parts filled in: <!-- part: nav --> becomes parts/nav.html."""
    html = (FRONTEND_DIR / "pages" / name).read_text("utf-8")
    return re.sub(r"<!-- part: ([a-z]+) -->", lambda m: (FRONTEND_DIR / "parts" / f"{m[1]}.html").read_text("utf-8").strip(), html)


def _site_address(request: Request) -> str:
    host = request.headers.get("host", "")
    if not re.fullmatch(r"[A-Za-z0-9.:\[\]-]+", host):  # it ends up in the page, so nothing but an address may pass
        host = "localhost"
    return f"{'https' if request.state.secure else 'http'}://{host}"


def add_pages(app: FastAPI) -> None:
    app.mount("/static", CachedStaticFiles(directory=FRONTEND_DIR), name="static")
    built = {name: _build(name) for name in {*PAGES.values(), "reset-code.html", "shared.html", "404.html"}}

    def send(request: Request, name: str, status: int = 200, html: str | None = None) -> Response:
        html = (html or built[name]).replace("{{site}}", _site_address(request))
        tag = f'"{hashlib.sha256(html.encode()).hexdigest()[:20]}"'
        headers = {"Cache-Control": "no-cache", "ETag": tag}
        if status == 200 and request.headers.get("if-none-match") == tag:
            return Response(status_code=304, headers=headers)
        return HTMLResponse(html, status, headers)

    for route, name in PAGES.items():
        def page(request: Request, name: str = name):
            if name == "reset.html" and not app.state.site.mailer:
                name = "reset-code.html"
            return send(request, name)
        app.add_api_route(route, page, methods=["GET", "HEAD"], include_in_schema=False)

    @app.get("/s/{token}", include_in_schema=False)
    def shared(ctx: Ctx, token: str):
        chat = ctx.site.chats.shared(token)
        if chat is None:
            return send(ctx.request, "404.html", 404)
        # The title is filled in here because link previews don't run scripts.
        return send(ctx.request, "shared.html", html=built["shared.html"].replace("{{title}}", escape(chat["title"], quote=True)))

    @app.get("/robots.txt", include_in_schema=False)
    def robots(request: Request):
        return PlainTextResponse(f"User-agent: *\nDisallow: /api/\nDisallow: /s/\nDisallow: /account\n\nSitemap: {_site_address(request)}/sitemap.xml\n")

    @app.get("/sitemap.xml", include_in_schema=False)
    def sitemap(request: Request):
        urls = "".join(f"<url><loc>{_site_address(request)}{path}</loc></url>" for path in LISTED)
        return Response(f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>', media_type="application/xml")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return Response((FRONTEND_DIR / "img" / "favicon.svg").read_bytes(), media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})

    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        if request.url.path.startswith(("/api/", "/static/")):
            from fastapi.exception_handlers import http_exception_handler
            return await http_exception_handler(request, exc)
        return send(request, "404.html", 404)


class CachedStaticFiles(StaticFiles):
    """Fonts and pictures are cached for a week; code is revalidated so that updates show at once."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        long_lived = str(full_path).endswith((".woff2", ".webp", ".png"))
        response.headers["Cache-Control"] = "public, max-age=604800" if long_lived else "no-cache"
        return response
