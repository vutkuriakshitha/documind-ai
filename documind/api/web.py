"""What every request goes through: who is asking, limits, and security headers."""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections import defaultdict, deque
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from ..accounts import API_KEY_PREFIX, SESSION_DAYS
from ..store import LOCAL

GUEST_COOKIE = "documind_workspace"
SESSION_COOKIE = "documind_session"
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Strict-Transport-Security": "max-age=31536000",
    "Permissions-Policy": "camera=(), geolocation=(), payment=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; font-src 'self'; "
        "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    ),
}
# The interactive API reference loads Swagger UI from its CDN.
DOCS_POLICY = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
               "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com")


class IdentityMiddleware:
    """Works out who is asking, and puts the answer in the request's state:

    - `user`: the account, from a session cookie or an API key, or None for a guest
    - `workspace`: whose documents and chats the request may touch
    """

    def __init__(self, app, get_service, get_accounts):
        self.app, self.get_service, self.get_accounts = app, get_service, get_accounts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        path = scope["path"]
        secure = headers.get("x-forwarded-proto", scope["scheme"]).split(",")[0] == "https"
        user, workspace, new_guest, error = None, LOCAL, None, None

        if self.get_service().settings.public_mode and not path.startswith("/static/"):
            cookies = SimpleCookie(headers.get("cookie", ""))
            key = headers.get("authorization", "").removeprefix("Bearer ").strip()
            session = cookies.get(SESSION_COOKIE)
            if key.startswith(API_KEY_PREFIX):
                user = await run_in_threadpool(self.get_accounts().user_for_api_key, key)
                if user is None:
                    error = JSONResponse({"detail": "This API key isn't valid. Create a new one in your account."}, 401)
            else:
                # Browsers name the page a request comes from. Changes are only accepted from our own pages.
                origin = headers.get("origin")
                if scope["method"] not in ("GET", "HEAD", "OPTIONS") and origin and urlsplit(origin).netloc != headers.get("host"):
                    error = JSONResponse({"detail": "This request came from another website."}, 403)
                elif session and session.value:
                    user = await run_in_threadpool(self.get_accounts().user_for_session, session.value)
            if user:
                workspace = user["workspace"]
            else:
                guest = cookies.get(GUEST_COOKIE)
                if guest and re.fullmatch(r"[0-9a-f]{32}", guest.value):
                    workspace = guest.value
                else:
                    workspace = new_guest = uuid.uuid4().hex
        scope.setdefault("state", {}).update(user=user, workspace=workspace, secure=secure)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                if path == "/docs":
                    out["Content-Security-Policy"] = DOCS_POLICY
                for name, value in SECURITY_HEADERS.items():
                    if name != "Strict-Transport-Security" or secure:
                        out.setdefault(name, value)
                # Only the workspace needs the cookie, so reading a public page doesn't set one.
                if new_guest and (path == "/app" or path.startswith("/api/")) and path != "/api/health":
                    out.append("Set-Cookie", _cookie(GUEST_COOKIE, new_guest, 30 * 86400, secure))
            await send(message)

        await (error or self.app)(scope, receive, send_with_headers)


def _cookie(name: str, value: str, max_age: int, secure: bool) -> str:
    return f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")


def sign_in(request: Request, response, token: str) -> None:
    response.headers.append("Set-Cookie", _cookie(SESSION_COOKIE, token, SESSION_DAYS * 86400, request.state.secure))
    response.headers.append("Set-Cookie", _cookie(GUEST_COOKIE, "", 0, request.state.secure))


def sign_out(request: Request, response) -> None:
    response.headers.append("Set-Cookie", _cookie(SESSION_COOKIE, "", 0, request.state.secure))


class RateLimiter:
    """Sliding-window limits. Each server counts for itself, which is enough to stop abuse."""

    def __init__(self, ip_header: str) -> None:
        self.ip_header = ip_header
        self._hits: dict[tuple[str, str], deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def client(self, request: Request) -> str:
        address = request.headers.get(self.ip_header, "").split(",")[0].strip()
        return address or (request.client.host if request.client else "unknown")

    def check(self, who: str, action: str, limit: int, window: float, amount: int = 1) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 5000:
                self._hits = defaultdict(deque, {k: v for k, v in self._hits.items() if v and v[-1] > now - 3600})
            hits = self._hits[(who, action)]
            while hits and hits[0] < now - window:
                hits.popleft()
            if len(hits) + amount > limit:
                wait = max(1, round(window - (now - hits[0]))) if hits else round(window)
                again = f"{wait} seconds" if wait < 120 else f"{round(wait / 60)} minutes"
                raise HTTPException(429, f"Too many requests. Please try again in {again}.", headers={"Retry-After": str(wait)})
            hits.extend([now] * amount)
