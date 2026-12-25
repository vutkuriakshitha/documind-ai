"""FastAPI application: REST + Server-Sent Events API, the landing page and the web app."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.datastructures import MutableHeaders

from . import __version__
from .ingestion import SUPPORTED_EXTENSIONS, UnsupportedFileType
from .pipeline import DocuMind, DuplicateDocument
from .store import LOCAL
from .viewer import PageNotFound

log = logging.getLogger(__name__)
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
COOKIE = "documind_workspace"
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'self'"
    ),
}


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=20000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    doc_ids: list[str] | None = None
    history: list[Turn] = Field(default_factory=list, max_length=40)
    top_k: int | None = Field(default=None, ge=1, le=20)


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    doc_ids: list[str] | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)


class LocateRequest(BaseModel):
    claim: str = Field(default="", max_length=4000)


# The interactive API reference loads Swagger UI from its CDN.
DOCS_POLICY = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
               "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com")


class WorkspaceMiddleware:
    """Gives each browser a private workspace in public mode, and adds security headers."""

    def __init__(self, app, get_service):
        self.app, self.get_service = app, get_service

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        workspace, is_new = LOCAL, False
        if self.get_service().settings.public_mode:
            headers = dict(scope["headers"])
            cookie = SimpleCookie(headers.get(b"cookie", b"").decode("latin-1")).get(COOKIE)
            if cookie and re.fullmatch(r"[0-9a-f]{32}", cookie.value):
                workspace = cookie.value
            else:
                workspace, is_new = uuid.uuid4().hex, True
            secure = headers.get(b"x-forwarded-proto", scope["scheme"].encode()) == b"https"
        scope.setdefault("state", {})["workspace"] = workspace

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                if scope["path"] == "/docs":
                    out["Content-Security-Policy"] = DOCS_POLICY
                if scope["path"].startswith("/static/"):  # fonts and images keep, code is checked for updates
                    lasting = scope["path"].endswith((".woff2", ".webp"))
                    out["Cache-Control"] = "public, max-age=604800" if lasting else "no-cache"
                for k, v in SECURITY_HEADERS.items():
                    out.setdefault(k, v)
                if is_new and not scope["path"].startswith("/static"):
                    out.append("Set-Cookie", f"{COOKIE}={workspace}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax" + ("; Secure" if secure else ""))
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RateLimiter:
    """Sliding-window limit per client address."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, str], deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, request: Request, action: str, limit: int, window: float, amount: int = 1) -> None:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        client = forwarded or (request.client.host if request.client else "unknown")
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 5000:
                self._hits.clear()
            hits = self._hits[(client, action)]
            while hits and hits[0] < now - window:
                hits.popleft()
            if len(hits) + amount > limit:
                wait = max(1, round(window - (now - hits[0]))) if hits else round(window)
                raise HTTPException(429, f"Too many requests. Please try again in {wait} seconds.", headers={"Retry-After": str(wait)})
            hits.extend([now] * amount)


def create_app(service: DocuMind | None = None) -> FastAPI:
    state: dict = {"service": service}
    create_lock = threading.Lock()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest")
    limiter = RateLimiter()

    def svc() -> DocuMind:
        with create_lock:
            if state["service"] is None:
                state["service"] = DocuMind()
        return state["service"]

    def workspace(request: Request) -> str:
        return request.scope["state"]["workspace"]

    def require_doc(request: Request, doc_id: str) -> dict:
        doc = svc().get(doc_id, workspace(request))
        if doc is None:
            raise HTTPException(404, "Document not found")
        return doc

    def require_chunk(request: Request, chunk_id: str):
        found = svc().get_chunk(chunk_id, workspace(request))
        if found is None:
            raise HTTPException(404, "Passage not found")
        return found

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        s = svc()
        s.missing_samples()
        for doc in reversed(s.store.list_documents()):
            if doc["status"] == "queued":
                executor.submit(s.process, doc["id"])

        async def housekeeping():
            while True:
                await asyncio.sleep(1800)
                await asyncio.to_thread(s.purge_expired)

        task = asyncio.create_task(housekeeping())
        yield
        task.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="DocuMind AI", version=__version__, lifespan=lifespan, redoc_url=None,
                  description="Multimodal RAG system for document intelligence")
    app.add_middleware(WorkspaceMiddleware, get_service=svc)

    # ------------------------------------------------------------------ system
    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__, **svc().status(), "supported_extensions": sorted(SUPPORTED_EXTENSIONS)}

    # ------------------------------------------------------------------ documents
    @app.post("/api/documents", status_code=202)
    async def upload(request: Request, files: list[UploadFile] = File(...)):
        s = svc()
        if s.settings.public_mode:
            limiter.check(request, "upload", s.settings.uploads_per_hour, 3600, len(files))
        accepted, rejected = [], []
        for f in files:
            data = await f.read(s.settings.max_upload_mb * 1024 * 1024 + 1)
            try:
                doc = await asyncio.to_thread(s.add_file, f.filename or "upload", data, workspace(request))
            except DuplicateDocument as dup:
                rejected.append({"filename": f.filename, "error": str(dup), "existing_id": dup.existing["id"]})
                continue
            except (UnsupportedFileType, ValueError) as exc:
                rejected.append({"filename": f.filename, "error": str(exc)})
                continue
            executor.submit(s.process, doc["id"])
            accepted.append(public_doc(s.get(doc["id"], workspace(request)) or doc))
        if not accepted and rejected:
            raise HTTPException(status_code=400, detail={"message": "No files were accepted", "rejected": rejected})
        return {"accepted": accepted, "rejected": rejected}

    @app.get("/api/documents")
    def list_documents(request: Request):
        return [public_doc(d) for d in svc().visible(workspace(request))]

    @app.post("/api/documents/restore-samples")
    def restore_samples(request: Request):
        return {"restored": svc().store.unhide_documents(workspace(request))}

    @app.get("/api/documents/{doc_id}")
    def get_document(request: Request, doc_id: str):
        return public_doc(require_doc(request, doc_id))

    @app.get("/api/documents/{doc_id}/chunks")
    def get_chunks(request: Request, doc_id: str):
        return [public_chunk(c) for c in svc().store.get_chunks(require_doc(request, doc_id)["id"])]

    @app.get("/api/documents/{doc_id}/file")
    def get_file(request: Request, doc_id: str):
        doc = require_doc(request, doc_id)
        path = svc().file_path(doc)
        if not path.exists():
            raise HTTPException(404, "Document not found")
        return FileResponse(path, filename=doc["filename"])

    @app.get("/api/documents/{doc_id}/view")
    def view(request: Request, doc_id: str):
        """Page sizes (PDF, images) or flowing blocks (DOCX, PPTX, text) for the source viewer."""
        return svc().view(require_doc(request, doc_id))

    @app.get("/api/documents/{doc_id}/pages/{page}.webp")
    def page_image(request: Request, doc_id: str, page: int):
        try:
            path = svc().page_image(require_doc(request, doc_id), page)
        except PageNotFound:
            raise HTTPException(404, "Page not found") from None
        return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/documents/{doc_id}/reprocess", status_code=202)
    def reprocess(request: Request, doc_id: str):
        doc = require_doc(request, doc_id)
        if doc["sample"]:
            raise HTTPException(403, "Sample documents are read-only")
        if doc["status"] in ("ready", "failed"):
            svc().store.update_document(doc_id, status="queued")
            executor.submit(svc().process, doc_id)
        return public_doc(require_doc(request, doc_id))

    @app.delete("/api/documents/{doc_id}")
    def delete_document(request: Request, doc_id: str):
        if not svc().delete(doc_id, workspace(request)):
            raise HTTPException(404, "Document not found")
        return {"deleted": doc_id}

    # ------------------------------------------------------------------ passages
    @app.get("/api/chunks/{chunk_id}/image")
    def chunk_image(request: Request, chunk_id: str):
        path = svc().figure_path(require_chunk(request, chunk_id)[0])
        if path is None or not path.exists():
            raise HTTPException(404, "No image for this passage")
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/chunks/{chunk_id}/locate")
    def locate(request: Request, chunk_id: str, body: LocateRequest):
        """Where a cited passage sits on its page, and the exact words that support `claim`."""
        chunk, doc = require_chunk(request, chunk_id)
        return svc().locate(chunk, doc, body.claim)

    # ------------------------------------------------------------------ retrieval and answers
    @app.get("/api/suggestions")
    def suggestions(request: Request, doc_id: str | None = None, limit: int = 4):
        return svc().suggestions([doc_id] if doc_id else None, workspace(request), min(max(limit, 1), 12))

    @app.post("/api/search")
    def search(request: Request, req: SearchRequest):
        s = svc()
        names = s.doc_names(workspace(request))
        return [{"chunk": public_chunk(r.chunk), "filename": names.get(r.chunk.doc_id), "explanation": r.explain()}
                for r in s.search(req.query, req.top_k, req.doc_ids, workspace(request))]

    def limit_questions(request: Request) -> None:
        if svc().settings.public_mode:
            limiter.check(request, "ask", svc().settings.questions_per_minute, 60)

    @app.post("/api/ask")
    def ask(request: Request, req: AskRequest):
        limit_questions(request)
        return svc().ask(req.question, req.doc_ids, [t.model_dump() for t in req.history], req.top_k, workspace(request))

    @app.post("/api/ask/stream")
    async def ask_stream(request: Request, req: AskRequest):
        limit_questions(request)
        ws = workspace(request)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stopped = threading.Event()

        def emit(event) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, event)
            except RuntimeError:  # the server is shutting down
                stopped.set()

        def produce():
            try:
                for event in svc().ask_stream(req.question, req.doc_ids, [t.model_dump() for t in req.history], req.top_k, ws):
                    if stopped.is_set():
                        return
                    emit(event)
            except Exception:
                log.exception("Streaming answer failed")
                emit({"type": "error", "message": "Something went wrong while answering. Please try again."})
            finally:
                emit(None)

        threading.Thread(target=produce, daemon=True).start()

        async def events():
            try:
                while (event := await queue.get()) is not None:
                    yield f"event: {event['type']}\ndata: {json.dumps(event, default=str)}\n\n"
            finally:
                stopped.set()

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ pages
    if FRONTEND_DIR.exists():
        app.mount("/static", CachedStaticFiles(directory=FRONTEND_DIR), name="static")
        for route, name in (("/", "index.html"), ("/app", "app.html")):
            app.add_api_route(route, _page(FRONTEND_DIR / name), methods=["GET", "HEAD"], include_in_schema=False)

        @app.get("/favicon.ico", include_in_schema=False)
        def favicon():
            return FileResponse(FRONTEND_DIR / "img" / "favicon.svg", media_type="image/svg+xml")

    return app


def _page(path: Path):
    def page():
        return FileResponse(path, media_type="text/html", headers={"Cache-Control": "no-cache"})
    return page


class CachedStaticFiles(StaticFiles):
    """Fonts and pictures are cached for a week; code is revalidated so that updates show at once."""

    def file_response(self, full_path, *args, **kwargs):
        response = super().file_response(full_path, *args, **kwargs)
        long_lived = str(full_path).endswith((".woff2", ".webp", ".png"))
        response.headers["Cache-Control"] = "public, max-age=604800" if long_lived else "no-cache"
        return response


def public_doc(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if k not in ("stored_path", "sha256", "workspace")}


def public_chunk(chunk) -> dict:
    return {"id": chunk.id, "doc_id": chunk.doc_id, "idx": chunk.idx, "type": chunk.type, "text": chunk.text, "page": chunk.page,
            "section": chunk.section, "has_image": bool(chunk.figure_path)}
