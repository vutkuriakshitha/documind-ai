"""Documents, collections and the source viewer."""

from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ..ingestion import UnsupportedFileType
from ..pipeline import DuplicateDocument
from ..viewer import PageNotFound
from .context import Context, Ctx, public_chunk, public_doc

router = APIRouter(prefix="/api", tags=["Documents"])
FOR_A_DAY = {"Cache-Control": "private, max-age=86400"}


class PastedText(BaseModel):
    title: str = Field(default="", max_length=120)
    text: str = Field(min_length=1, max_length=400_000)
    collection_id: str | None = None


class DocumentChange(BaseModel):
    collection_id: str | None = Field(description="The collection to put the document in, or null for none")


class CollectionName(BaseModel):
    name: str = Field(min_length=1, max_length=60)


class LocateRequest(BaseModel):
    claim: str = Field(default="", max_length=4000)


def _own_collection(ctx: Context, collection_id: str | None) -> str | None:
    if collection_id and not any(c["id"] == collection_id for c in ctx.service.store.collections(ctx.workspace)):
        raise HTTPException(404, "Collection not found")
    return collection_id or None


def _add(ctx: Context, filename: str, data: bytes, collection_id: str | None) -> dict:
    s, limits = ctx.settings, {}
    if s.public_mode:
        limits = {"max_docs": s.max_docs_per_account, "max_bytes": s.account_storage_mb * 1048576} if ctx.user else {"max_docs": s.max_docs_per_visitor}
    return ctx.service.add_file(filename, data, ctx.workspace, collection_id=collection_id, **limits)


@router.post("/documents", status_code=202, summary="Upload documents")
async def upload(ctx: Ctx, files: list[UploadFile] = File(...), collection_id: str | None = Form(default=None)):
    ctx.limit("upload", ctx.settings.uploads_per_hour, 3600, len(files))
    collection_id = await asyncio.to_thread(_own_collection, ctx, collection_id)
    accepted, rejected = [], []
    for f in files:
        data = await f.read(ctx.settings.max_upload_mb * 1024 * 1024 + 1)
        try:
            accepted.append(public_doc(await asyncio.to_thread(_add, ctx, f.filename or "upload", data, collection_id)) | {"sample": False})
        except DuplicateDocument as dup:
            rejected.append({"filename": f.filename, "error": str(dup), "existing_id": dup.existing["id"]})
        except (UnsupportedFileType, ValueError) as exc:
            rejected.append({"filename": f.filename, "error": str(exc)})
    ctx.site.worker.wake()
    if not accepted and rejected:
        raise HTTPException(status_code=400, detail={"message": "No files were accepted", "rejected": rejected})
    return {"accepted": accepted, "rejected": rejected}


@router.post("/documents/text", status_code=202, summary="Add pasted text as a document")
def add_text(ctx: Ctx, body: PastedText):
    ctx.limit("upload", ctx.settings.uploads_per_hour, 3600)
    title = re.sub(r'[\\/:*?"<>|]+', " ", body.title or body.text.strip().split("\n")[0][:60])
    name = " ".join(title.split()).strip(" .#") or "Pasted text"
    try:
        doc = _add(ctx, f"{name}.txt", body.text.encode("utf-8", "ignore"), _own_collection(ctx, body.collection_id))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except DuplicateDocument as dup:
        raise HTTPException(409, str(dup)) from None
    ctx.site.worker.wake()
    return public_doc(doc) | {"sample": False}


@router.get("/documents", summary="List documents")
def list_documents(ctx: Ctx):
    return [public_doc(d) for d in ctx.service.visible(ctx.workspace)]


@router.post("/documents/restore-samples", summary="Bring back removed samples")
def restore_samples(ctx: Ctx):
    return {"restored": ctx.service.store.unhide_documents(ctx.workspace)}


@router.get("/documents/{doc_id}", summary="Get one document")
def get_document(ctx: Ctx, doc_id: str):
    return public_doc(ctx.document(doc_id))


@router.patch("/documents/{doc_id}", summary="Move a document to a collection")
def change_document(ctx: Ctx, doc_id: str, body: DocumentChange):
    if ctx.document(doc_id)["sample"]:
        raise HTTPException(403, "Sample documents can't be moved")
    ctx.service.store.update_document(doc_id, collection_id=_own_collection(ctx, body.collection_id))
    return public_doc(ctx.document(doc_id))


@router.delete("/documents/{doc_id}", summary="Delete a document")
def delete_document(ctx: Ctx, doc_id: str):
    if not ctx.service.delete(doc_id, ctx.workspace):
        raise HTTPException(404, "Document not found")
    return {"deleted": doc_id}


@router.post("/documents/{doc_id}/reprocess", status_code=202, summary="Read a document again")
def reprocess(ctx: Ctx, doc_id: str):
    doc = ctx.document(doc_id)
    if doc["sample"]:
        raise HTTPException(403, "Sample documents are read-only")
    ctx.limit("upload", ctx.settings.uploads_per_hour, 3600)
    if doc["status"] in ("ready", "failed"):
        ctx.service.store.requeue(doc_id)
        ctx.site.worker.wake()
    return public_doc(ctx.document(doc_id))


@router.get("/documents/{doc_id}/chunks", summary="List a document's passages")
def get_chunks(ctx: Ctx, doc_id: str):
    return [public_chunk(c) for c in ctx.service.get_chunks(ctx.document(doc_id))]


@router.get("/documents/{doc_id}/file", summary="Download the original file")
def get_file(ctx: Ctx, doc_id: str):
    doc = ctx.document(doc_id)
    try:
        return FileResponse(ctx.service.file_path(doc), filename=doc["filename"])
    except FileNotFoundError:
        raise HTTPException(404, "Document not found") from None


# ------------------------------------------------------------------ collections
@router.get("/collections", summary="List collections")
def collections(ctx: Ctx):
    return ctx.service.store.collections(ctx.workspace)


@router.post("/collections", status_code=201, summary="Create a collection")
def add_collection(ctx: Ctx, body: CollectionName):
    if len(ctx.service.store.collections(ctx.workspace)) >= 30:
        raise HTTPException(400, "You can have up to 30 collections.")
    return ctx.service.store.add_collection(ctx.workspace, body.name.strip() or "Collection")


@router.patch("/collections/{collection_id}", summary="Rename a collection")
def rename_collection(ctx: Ctx, collection_id: str, body: CollectionName):
    if not ctx.service.store.rename_collection(ctx.workspace, collection_id, body.name.strip() or "Collection"):
        raise HTTPException(404, "Collection not found")
    return {"id": collection_id, "name": body.name.strip()}


@router.delete("/collections/{collection_id}", summary="Delete a collection and keep its documents")
def delete_collection(ctx: Ctx, collection_id: str):
    if not ctx.service.store.delete_collection(ctx.workspace, collection_id):
        raise HTTPException(404, "Collection not found")
    return {"deleted": collection_id}


# ------------------------------------------------------------------ source viewer
@router.get("/documents/{doc_id}/view", summary="Page sizes or text blocks for the source viewer")
def view(ctx: Ctx, doc_id: str):
    return ctx.service.view(ctx.document(doc_id))


@router.get("/documents/{doc_id}/pages/{page}.webp", summary="A page as an image", response_class=Response)
def page_image(ctx: Ctx, doc_id: str, page: int):
    try:
        path = ctx.service.page_image(ctx.document(doc_id), page)
    except PageNotFound:
        raise HTTPException(404, "Page not found") from None
    return FileResponse(path, media_type="image/webp", headers=FOR_A_DAY)


@router.get("/chunks/{chunk_id}/image", summary="A figure's image", response_class=Response)
def chunk_image(ctx: Ctx, chunk_id: str):
    try:
        path = ctx.service.figure_path(*ctx.passage(chunk_id))
    except FileNotFoundError:
        path = None
    if path is None:
        raise HTTPException(404, "No image for this passage")
    return FileResponse(path, headers=FOR_A_DAY)  # PNG or JPEG, by its name


@router.post("/chunks/{chunk_id}/locate", summary="Where a passage is, and the words that support a claim")
def locate(ctx: Ctx, chunk_id: str, body: LocateRequest):
    chunk, doc = ctx.passage(chunk_id)
    return ctx.service.locate(chunk, doc, body.claim)
