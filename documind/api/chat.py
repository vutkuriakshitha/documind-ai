"""Questions, answers, document tools and saved chats."""

from __future__ import annotations

import re
from collections.abc import Iterator

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..chats import to_markdown
from ..tools import TOOLS, ToolError
from .context import Context, Ctx, public_chunk
from .streaming import stream_events

router = APIRouter(prefix="/api")


class Turn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=20000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    doc_ids: list[str] | None = Field(default=None, max_length=200, description="Only look in these documents")
    chat_id: str | None = Field(default=None, description="Continue this saved chat")
    history: list[Turn] = Field(default_factory=list, max_length=40, description="Earlier messages, when they aren't in a saved chat")
    top_k: int | None = Field(default=None, ge=1, le=20)
    save: bool | None = Field(default=None, description="Keep the answer in a saved chat. The website does; the API doesn't unless you ask.")
    written: bool = Field(default=True, description="Let a language model write the answer when the server has one, instead of quoting passages")


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    doc_ids: list[str] | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)


class ToolRequest(BaseModel):
    doc_ids: list[str] = Field(min_length=1, max_length=20)
    options: dict = Field(default_factory=dict, description='For example {"fields": ["total amount", "due date"]} for extract')
    chat_id: str | None = None
    save: bool | None = None


class ChatTitle(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class Rating(BaseModel):
    rating: int = Field(ge=-1, le=1)


# ------------------------------------------------------------------ answers
def _answer(ctx: Context, req: AskRequest, save: bool) -> Iterator[dict]:
    history = ctx.site.chats.history(ctx.workspace, req.chat_id) if req.chat_id else [t.model_dump() for t in req.history]
    written = req.written
    if written and ctx.service.generator.llm_available:
        try:
            ctx.limit("written", ctx.settings.written_answers_per_day, 86400)
        except HTTPException:
            written = False  # today's share is used up, so quote the documents instead
    for event in ctx.service.ask_stream(req.question, req.doc_ids, history, req.top_k, ctx.workspace, written):
        if event["type"] == "done":
            asked = [h["content"] for h in history if h["role"] == "user"] + [req.question]
            event = {**event, "follow_ups": ctx.service.follow_ups(event, asked, ctx.workspace)}
            if save:
                reply = {k: v for k, v in event.items() if k != "type"}
                event["chat_id"], event["message_id"] = ctx.site.chats.add(ctx.workspace, req.chat_id, req.question, reply)
        yield event


@router.post("/ask", summary="Ask a question", tags=["Answers"])
def ask(ctx: Ctx, req: AskRequest):
    ctx.limit("ask", ctx.settings.questions_per_minute, 60)
    final: dict = {}
    for final in _answer(ctx, req, save=bool(req.save or req.chat_id)):
        pass
    return {k: v for k, v in final.items() if k != "type"}


@router.post("/ask/stream", summary="Ask a question and stream the answer", tags=["Answers"])
async def ask_stream(ctx: Ctx, req: AskRequest):
    ctx.limit("ask", ctx.settings.questions_per_minute, 60)
    return await stream_events(ctx.site, lambda: _answer(ctx, req, save=req.save is not False))


@router.get("/suggestions", summary="Questions the documents can answer", tags=["Answers"])
def suggestions(ctx: Ctx, doc_id: str | None = None, limit: int = 4):
    return ctx.service.suggestions([doc_id] if doc_id else None, ctx.workspace, min(max(limit, 1), 12))


@router.post("/search", summary="Search passages", tags=["Answers"])
def search(ctx: Ctx, req: SearchRequest):
    ctx.limit("ask", ctx.settings.questions_per_minute, 60)
    names = ctx.service.doc_names(ctx.workspace)
    return [{"chunk": public_chunk(r.chunk), "filename": names.get(r.chunk.doc_id), "explanation": r.explain()}
            for r in ctx.service.search(req.query, req.top_k, req.doc_ids, ctx.workspace)]


# ------------------------------------------------------------------ tools
def _run_tool(ctx: Context, tool: str, req: ToolRequest, save: bool) -> Iterator[dict]:
    docs = {d["id"]: d for d in ctx.service.ready(ctx.workspace, req.doc_ids)}
    chosen = [docs[i] for i in dict.fromkeys(req.doc_ids) if i in docs]
    for event in ctx.site.tools.run(tool, chosen, req.options):
        if event["type"] == "result" and save:
            names = event["result"]["documents"]
            title = f"{event['result']['name']}: {', '.join(names[:3])}" + (f" and {len(names) - 3} more" if len(names) > 3 else "")
            event = {**event, "question": title}
            event["chat_id"], event["message_id"] = ctx.site.chats.add(ctx.workspace, req.chat_id, title, event["result"])
        yield event


def _known_tool(tool: str) -> None:
    if tool not in TOOLS:
        raise HTTPException(404, f"There is no such tool. Choose one of: {', '.join(TOOLS)}.")


@router.post("/tools/{tool}", summary="Run a document tool", tags=["Tools"])
def run_tool(ctx: Ctx, tool: str, req: ToolRequest):
    """Tools: brief, compare, extract, timeline, quiz, flashcards, privacy."""
    _known_tool(tool)
    ctx.limit("ask", ctx.settings.questions_per_minute, 60, 2)
    final: dict = {}
    try:
        for final in _run_tool(ctx, tool, req, save=bool(req.save or req.chat_id)):
            pass
    except ToolError as exc:
        raise HTTPException(400, str(exc)) from None
    return {**final["result"], **{k: final[k] for k in ("chat_id", "message_id") if k in final}}


@router.post("/tools/{tool}/stream", summary="Run a document tool and stream its progress", tags=["Tools"])
async def stream_tool(ctx: Ctx, tool: str, req: ToolRequest):
    _known_tool(tool)
    ctx.limit("ask", ctx.settings.questions_per_minute, 60, 2)
    return await stream_events(ctx.site, lambda: _run_tool(ctx, tool, req, save=req.save is not False), expected=ToolError)


# ------------------------------------------------------------------ saved chats
def _found(result):
    if not result:
        raise HTTPException(404, "Chat not found")
    return result


@router.get("/chats", summary="List saved chats", tags=["Chats"])
def list_chats(ctx: Ctx):
    return ctx.site.chats.list(ctx.workspace)


@router.get("/chats/{chat_id}", summary="Open a chat", tags=["Chats"])
def get_chat(ctx: Ctx, chat_id: str):
    return _found(ctx.site.chats.get(ctx.workspace, chat_id))


@router.patch("/chats/{chat_id}", summary="Rename a chat", tags=["Chats"])
def rename_chat(ctx: Ctx, chat_id: str, body: ChatTitle):
    _found(ctx.site.chats.rename(ctx.workspace, chat_id, body.title))
    return {"id": chat_id, "title": body.title}


@router.delete("/chats/{chat_id}", summary="Delete a chat", tags=["Chats"])
def delete_chat(ctx: Ctx, chat_id: str):
    _found(ctx.site.chats.delete(ctx.workspace, chat_id))
    return {"deleted": chat_id}


@router.get("/chats/{chat_id}/export", summary="Download a chat as Markdown", tags=["Chats"], response_class=Response)
def export_chat(ctx: Ctx, chat_id: str):
    chat = _found(ctx.site.chats.get(ctx.workspace, chat_id))
    name = re.sub(r"[^A-Za-z0-9]+", "-", chat["title"]).strip("-").lower()[:60] or "chat"
    return Response(to_markdown(chat), media_type="text/markdown; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}.md"'})


@router.post("/chats/{chat_id}/share", summary="Create or update a public link", tags=["Chats"])
def share_chat(ctx: Ctx, chat_id: str):
    if ctx.settings.public_mode:
        ctx.account()  # a link needs an owner who can turn it off again
    ctx.limit("share", 30, 3600)
    return {"token": _found(ctx.site.chats.share(ctx.workspace, chat_id))}


@router.delete("/chats/{chat_id}/share", summary="Remove the public link", tags=["Chats"])
def unshare_chat(ctx: Ctx, chat_id: str):
    _found(ctx.site.chats.unshare(ctx.workspace, chat_id))
    return {"unshared": chat_id}


@router.patch("/messages/{message_id}", summary="Rate an answer", tags=["Chats"])
def rate(ctx: Ctx, message_id: str, body: Rating):
    _found(ctx.site.chats.rate(ctx.workspace, message_id, body.rating))
    return {"id": message_id, "rating": body.rating}


@router.get("/shared/{token}", summary="Read a shared chat", tags=["Chats"])
def shared_chat(ctx: Ctx, token: str):
    return _found(ctx.site.chats.shared(token))
