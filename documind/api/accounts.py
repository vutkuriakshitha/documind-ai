"""Signing up, logging in and managing an account."""

from __future__ import annotations

import json
import tempfile
import time
import zipfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..accounts import RESET_MINUTES
from ..chats import to_markdown
from .context import Context, Ctx, Site
from .web import SESSION_COOKIE, sign_in, sign_out

router = APIRouter(prefix="/api/account", tags=["Account"])
Password = Field(max_length=1000)
RESET_TEXT = """Somebody, hopefully you, asked to set a new password for your DocuMind account.

Open this link to choose one. It works once, for {minutes} minutes:
{link}

If it wasn't you, ignore this message. Your password stays as it is.
"""
RESET_HTML = """<div style="max-width:480px;margin:0 auto;padding:24px;font:16px/1.55 Manrope,'Segoe UI',Arial,sans-serif;color:#0b1f3a">
<p style="margin:0 0 24px;font-size:18px;font-weight:700">DocuMind</p>
<p style="margin:0 0 20px">Somebody, hopefully you, asked to set a new password for your DocuMind account.</p>
<p style="margin:0 0 20px"><a href="{link}" style="display:inline-block;padding:12px 22px;border-radius:10px;background:#1d4ed8;color:#ffffff;font-weight:700;text-decoration:none">Choose a new password</a></p>
<p style="margin:0 0 20px">The link works once, for {minutes} minutes. If the button doesn't work, copy this address into your browser:<br><span style="word-break:break-all;color:#475569">{link}</span></p>
<p style="margin:0;color:#475569">If it wasn't you, ignore this message. Your password stays as it is.</p>
</div>"""


class SignUp(BaseModel):
    name: str = Field(max_length=200)
    email: str = Field(max_length=300)
    password: str = Password


class LogIn(BaseModel):
    email: str = Field(max_length=300)
    password: str = Password


class Reset(BaseModel):
    email: str = Field(max_length=300)
    code: str = Field(max_length=100)
    password: str = Password


class Forgot(BaseModel):
    email: str = Field(max_length=300)


class ResetLink(BaseModel):
    token: str = Field(max_length=100, description="The part after # in the link")
    password: str = Password


class Profile(BaseModel):
    name: str = Field(max_length=200)
    email: str = Field(max_length=300)
    password: str = Field(default="", max_length=1000, description="Needed to change the email address")


class NewPassword(BaseModel):
    current: str = Password
    password: str = Password


class Confirm(BaseModel):
    password: str = Password


class KeyName(BaseModel):
    name: str = Field(default="", max_length=60)


def _limit_attempts(ctx: Context, email: str = "") -> None:
    """Slows down password guessing, from one address and against one account."""
    address = ctx.site.limiter.client(ctx.request)
    ctx.limit("attempt", 30, 900, who=address)
    if email:
        ctx.limit("attempt", 10, 900, who=f"{address} {email.strip().lower()}")
        ctx.limit("attempt", 60, 3600, who=email.strip().lower())


def _welcome(ctx: Context, user: dict, **more) -> JSONResponse:
    """Log this browser in, and bring along what was done in it before."""
    if ctx.settings.public_mode and not ctx.user and ctx.workspace != user["workspace"]:
        ctx.service.store.move_documents(ctx.workspace, user["workspace"])
        ctx.site.chats.move(ctx.workspace, user["workspace"])
    token = ctx.site.accounts.start_session(user, ctx.request.headers.get("user-agent", ""))
    response = JSONResponse({"user": ctx.site.accounts.public(user), **more})
    sign_in(ctx.request, response, token)
    return response


@router.get("", summary="Who is logged in, with limits and usage")
def me(ctx: Ctx):
    s, used = ctx.settings, ctx.service.store.usage(ctx.workspace)
    if not s.public_mode:
        limits = {"documents": None, "bytes": None, "hours": None}
    elif ctx.user:
        limits = {"documents": s.max_docs_per_account, "bytes": s.account_storage_mb * 1048576, "hours": None}
    else:
        limits = {"documents": s.max_docs_per_visitor, "bytes": None, "hours": s.upload_ttl_hours}
    return {"user": ctx.site.accounts.public(ctx.user) if ctx.user else None, "accounts": s.public_mode, "email": ctx.site.mailer is not None, "usage": used, "limits": limits}


@router.post("/signup", status_code=201, summary="Create an account")
def sign_up(ctx: Ctx, body: SignUp):
    if not ctx.settings.public_mode:
        raise HTTPException(403, "This is a personal installation, so it has no accounts.")
    _limit_attempts(ctx)
    ctx.limit("signup", 10, 86400, who=ctx.site.limiter.client(ctx.request))
    user, code = ctx.site.accounts.sign_up(body.email, body.name, body.password)
    response = _welcome(ctx, user, **({} if ctx.site.mailer else {"recovery_code": code}))
    response.status_code = 201
    return response


@router.post("/login", summary="Log in")
def log_in(ctx: Ctx, body: LogIn):
    _limit_attempts(ctx, body.email)
    return _welcome(ctx, ctx.site.accounts.log_in(body.email, body.password))


@router.post("/logout", summary="Log out")
def log_out(ctx: Ctx, request: Request):
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        ctx.site.accounts.log_out(token)
    response = JSONResponse({"logged_out": True})
    sign_out(request, response)
    return response


@router.post("/forgot", status_code=202, summary="Send a link that sets a new password")
def forgot(ctx: Ctx, body: Forgot):
    mailer, email = ctx.site.mailer, ctx.site.accounts.check_email(body.email)
    ctx.limit("forgot", 10, 3600, who=ctx.site.limiter.client(ctx.request))
    ctx.limit("forgot", 3, 3600, who=email)
    if mailer is None or not mailer.working:
        raise HTTPException(503, "Email can't be sent at the moment. Please try again later.")
    # The account is looked up in the background, so neither the answer nor its timing tells who has one.
    mailer.in_background(_send_reset_link, ctx.site, email)
    return {"sent": True, "minutes": RESET_MINUTES}


def _send_reset_link(site: Site, email: str) -> None:
    found = site.accounts.start_reset(email)
    if found is None:
        return
    address, token = found
    # The secret follows a #, which browsers keep to themselves, so it never appears in a server's log.
    link = f"{site.service.settings.site_url.rstrip('/')}/new-password#{token}"
    # No name in the message: anyone can sign up with somebody else's address and put an advert there.
    site.mailer.send(address, "Set a new DocuMind password", RESET_TEXT.format(link=link, minutes=RESET_MINUTES), RESET_HTML.format(link=link, minutes=RESET_MINUTES))


@router.post("/new-password", summary="Set a new password with the link from the email")
def new_password(ctx: Ctx, body: ResetLink):
    _limit_attempts(ctx)
    return _welcome(ctx, ctx.site.accounts.finish_reset(body.token, body.password))


@router.post("/reset", summary="Set a new password with a recovery code, on sites without email")
def reset(ctx: Ctx, body: Reset):
    if ctx.site.mailer:
        raise HTTPException(410, "Recovery codes are no longer used here. Ask for a link by email instead.")
    _limit_attempts(ctx, body.email)
    user, code = ctx.site.accounts.reset_password(body.email, body.code, body.password)
    return _welcome(ctx, user, recovery_code=code)


@router.patch("", summary="Change name or email address")
def update(ctx: Ctx, body: Profile):
    user = ctx.account(in_browser=True)
    _limit_attempts(ctx, user["email"])
    ctx.site.accounts.update_profile(user, body.name, body.email, body.password)
    return {"saved": True}


@router.post("/password", summary="Change the password")
def change_password(ctx: Ctx, body: NewPassword):
    user = ctx.account(in_browser=True)
    _limit_attempts(ctx, user["email"])
    ctx.site.accounts.change_password(user, body.current, body.password)
    return {"saved": True}


@router.post("/recovery", summary="Replace the recovery code, on sites without email")
def new_recovery_code(ctx: Ctx, body: Confirm):
    if ctx.site.mailer:
        raise HTTPException(410, "Recovery codes are no longer used here. Forgotten passwords are reset by email.")
    user = ctx.account(in_browser=True)
    _limit_attempts(ctx, user["email"])
    return {"recovery_code": ctx.site.accounts.new_recovery_code(user, body.password)}


@router.delete("", summary="Delete the account and everything in it")
def delete_account(ctx: Ctx, body: Confirm):
    user = ctx.account(in_browser=True)
    _limit_attempts(ctx, user["email"])
    ctx.site.accounts.confirm_password(user, body.password)
    ctx.service.delete_workspace(user["workspace"])
    ctx.site.chats.delete_workspace(user["workspace"])
    ctx.site.accounts.delete(user)
    response = JSONResponse({"deleted": True})
    sign_out(ctx.request, response)
    return response


# ------------------------------------------------------------------ devices and API keys
@router.get("/sessions", summary="Devices that are logged in")
def sessions(ctx: Ctx):
    return ctx.site.accounts.sessions(ctx.account(in_browser=True))


@router.delete("/sessions", summary="Log out every other device")
def end_other_sessions(ctx: Ctx):
    return {"ended": ctx.site.accounts.end_other_sessions(ctx.account(in_browser=True))}


@router.delete("/sessions/{session_id}", summary="Log out one device")
def end_session(ctx: Ctx, session_id: str):
    if not ctx.site.accounts.end_session(ctx.account(in_browser=True), session_id):
        raise HTTPException(404, "This device is already logged out")
    return {"ended": 1}


@router.get("/keys", summary="List API keys")
def api_keys(ctx: Ctx):
    return ctx.site.accounts.api_keys(ctx.account(in_browser=True))


@router.post("/keys", status_code=201, summary="Create an API key")
def add_api_key(ctx: Ctx, body: KeyName):
    return ctx.site.accounts.add_api_key(ctx.account(in_browser=True), body.name)


@router.delete("/keys/{key_id}", summary="Delete an API key")
def delete_api_key(ctx: Ctx, key_id: str):
    if not ctx.site.accounts.delete_api_key(ctx.account(in_browser=True), key_id):
        raise HTTPException(404, "API key not found")
    return {"deleted": key_id}


# ------------------------------------------------------------------ taking your data with you
@router.get("/export", summary="Download everything as a ZIP file")
def export(ctx: Ctx):
    user = ctx.account(in_browser=True)
    ctx.limit("export", 5, 3600)
    out = tempfile.TemporaryFile()  # on disk, because an account can hold more than fits in memory
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        docs = ctx.service.store.list_documents(user["workspace"])
        z.writestr("account.json", json.dumps({**ctx.site.accounts.public(user), "exported_at": time.time(), "documents": [
            {k: d[k] for k in ("filename", "title", "file_type", "size_bytes", "num_pages", "created_at")} for d in docs]}, indent=2))
        used: set[str] = set()
        for d in docs:
            name = d["filename"] if d["filename"] not in used else f"{d['id']}-{d['filename']}"
            used.add(name)
            try:
                z.write(ctx.service.file_path(d), f"documents/{name}")
            except FileNotFoundError:
                continue
        for c in ctx.site.chats.list(user["workspace"]):
            z.writestr(f"chats/{c['id']}.md", to_markdown(ctx.site.chats.get(user["workspace"], c["id"])))
    out.seek(0)

    def pieces():
        with out:
            while piece := out.read(65536):
                yield piece

    return StreamingResponse(pieces(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="documind-export.zip"'})
