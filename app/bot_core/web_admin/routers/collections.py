"""Collections tab REST endpoints."""

from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from bot_core.web_admin.http_utils import build_content_disposition

router = APIRouter(prefix="/api/collections", tags=["collections"])

MAX_UPLOAD_FILES = 50
MAX_UPLOAD_FILE_BYTES = 20 * 1024 * 1024  # 20 MB
GUEST_ZIP_LIMIT_PER_MIN = 5


class CreateCollectionRequest(BaseModel):
    name: str
    kind: str = "custom"
    account: str = ""
    display: str = ""


class AddRecordToCollectionRequest(BaseModel):
    seq: int


class AliasRequest(BaseModel):
    alias: str


@router.get("")
async def list_collections(request: Request, kind: str = ""):
    rt = request.app.state.runtime
    colls = rt.collection_service.list_collections(kind=kind)
    return {"items": [c.model_dump() for c in colls]}


@router.post("")
async def create_collection(request: Request, body: CreateCollectionRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        coll = rt.collection_service.create_collection(
            name=body.name,
            kind=body.kind,
            account=body.account,
            display=body.display,
            source="web_admin",
            creator="admin",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return coll.model_dump()


@router.delete("/{coll_id}")
async def delete_collection(request: Request, coll_id: int):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    ok = rt.collection_service.delete_collection(coll_id)
    if not ok:
        raise HTTPException(status_code=404, detail="合集不存在")
    return {"ok": True}


@router.get("/{coll_id}/items")
async def list_collection_items(request: Request, coll_id: int):
    rt = request.app.state.runtime
    coll = rt.collection_service.get_collection(coll_id)
    if not coll:
        raise HTTPException(status_code=404, detail="合集不存在")
    items = rt.repo.list_collection_items(coll_id)
    enriched = []
    for it in items:
        d = it.model_dump()
        d["thumb_url"] = f"/api/media/collection-item/{it.id}?thumb=1" if it.kind == "image" else ""
        d["original_url"] = f"/api/media/collection-item/{it.id}" if it.kind == "image" else ""
        enriched.append(d)
    return {"collection": coll.model_dump(), "items": enriched}


@router.post("/{coll_id}/items/record")
async def add_record_item(request: Request, coll_id: int, body: AddRecordToCollectionRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        item = rt.collection_service.add_record_to_collection(coll_id, body.seq, added_by="admin")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return item.model_dump()


@router.post("/{coll_id}/items/upload")
async def upload_collection_images(
    request: Request,
    coll_id: int,
    files: list[UploadFile] = File(...),
):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(status_code=400, detail=f"单次最多上传 {MAX_UPLOAD_FILES} 个文件")
    payloads: list[tuple[str, bytes]] = []
    for f in files:
        raw = await f.read()
        if len(raw) > MAX_UPLOAD_FILE_BYTES:
            raise HTTPException(status_code=413, detail="单个文件不能超过 20 MB")
        if raw:
            payloads.append((f.filename or "upload.png", raw))
    if not payloads:
        raise HTTPException(status_code=400, detail="未接收到有效图片文件")
    try:
        items = await rt.collection_service.upload_files_to_collection(coll_id, payloads, added_by="admin")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"added": [i.model_dump() for i in items]}


@router.delete("/{coll_id}/items/{item_id}")
async def remove_collection_item(request: Request, coll_id: int, item_id: int):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    rt.collection_service.remove_item(item_id)
    return {"ok": True}


@router.post("/{coll_id}/aliases")
async def add_alias(request: Request, coll_id: int, body: AliasRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        coll = rt.collection_service.add_alias(coll_id, body.alias, created_by="admin")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return coll.model_dump()


@router.delete("/{coll_id}/aliases/{alias}")
async def delete_alias(request: Request, coll_id: int, alias: str):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        coll = rt.collection_service.remove_alias(coll_id, alias)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return coll.model_dump()


@router.get("/{coll_id}/download")
async def download_collection_zip(request: Request, coll_id: int):
    request.app.state.auth.check_guest_rate_limit(
        request, "collection_zip", limit=GUEST_ZIP_LIMIT_PER_MIN, window_seconds=60
    )
    rt = request.app.state.runtime
    try:
        fname, data = rt.collection_service.build_collection_zip_bytes(coll_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": build_content_disposition(fname, fallback=f"collection_{coll_id}.zip")},
    )
