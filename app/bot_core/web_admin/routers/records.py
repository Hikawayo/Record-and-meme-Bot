"""Records tab REST endpoints."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/records", tags=["records"])
audit_logger = logging.getLogger("bot_core.web_admin.audit")


class BatchDeleteRequest(BaseModel):
    seqs: list[int]


class NoCardUpdateRequest(BaseModel):
    no_card: int


class RecordRemarkUpdateRequest(BaseModel):
    remark: str = ""


class GroupRemarkRequest(BaseModel):
    group_id: str
    remark: str


@router.get("")
async def list_records(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(24, ge=1, le=100),
    group_id: str = "",
    keyword: str = "",
    kind: str = "",
):
    rt = request.app.state.runtime
    sender_accounts = None
    if keyword.strip() and rt.identity.is_known_account(keyword.strip()):
        sender_accounts = rt.identity.get_group_members(keyword.strip())
    items, total = rt.repo.list_records(
        page=page,
        page_size=page_size,
        group_id=group_id.strip(),
        keyword=keyword.strip(),
        kind=kind.strip(),
        sender_accounts=sender_accounts,
    )
    remarks = rt.repo.list_group_remarks()
    enriched = []
    for rec in items:
        d = rec.model_dump()
        d["group_remark"] = remarks.get(rec.group_id, "")
        d["thumb_url"] = f"/api/media/record/{rec.seq}?thumb=1" if rec.kind == "image" else ""
        d["original_url"] = f"/api/media/record/{rec.seq}" if rec.kind == "image" else ""
        d["avatar_url"] = f"/api/media/avatar/{rec.sender}" if rec.sender else ""
        enriched.append(d)
    return {
        "items": enriched,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/stats")
async def get_stats(request: Request):
    rt = request.app.state.runtime
    return rt.repo.get_stats()


@router.get("/archive")
async def get_records_archive(request: Request, period: str = "all"):
    rt = request.app.state.runtime
    return rt.repo.get_archive_summary(period=period)


@router.get("/{seq}")
async def get_record_detail(request: Request, seq: int):
    rt = request.app.state.runtime
    rec = rt.repo.get_record(seq)
    if not rec:
        raise HTTPException(status_code=404, detail="记录不存在")
    h = rt.repo.get_image_hash_by_seq(seq)
    remarks = rt.repo.list_group_remarks()
    d = rec.model_dump()
    d["group_remark"] = remarks.get(rec.group_id, "")
    d["image_hash"] = h.model_dump() if h else None
    d["thumb_url"] = f"/api/media/record/{rec.seq}?thumb=1" if rec.kind == "image" else ""
    d["original_url"] = f"/api/media/record/{rec.seq}" if rec.kind == "image" else ""
    d["card_preview_url"] = f"/api/media/record-card/{rec.seq}"
    return d


@router.patch("/{seq}/no-card")
async def toggle_no_card(request: Request, seq: int, body: NoCardUpdateRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    updated = rt.repo.set_no_card(seq, body.no_card)
    if not updated:
        raise HTTPException(status_code=404, detail="记录不存在")
    return updated.model_dump()


@router.patch("/{seq}/remark")
async def update_record_remark(request: Request, seq: int, body: RecordRemarkUpdateRequest):
    auth = request.app.state.auth
    auth.require_remark_edit_permission(request)
    rt = request.app.state.runtime
    existing = rt.repo.get_record(seq)
    if not existing:
        raise HTTPException(status_code=404, detail="记录不存在")
    old_remark = existing.remark
    updated = rt.repo.set_remark(seq, body.remark)
    if not updated:
        raise HTTPException(status_code=404, detail="记录不存在")
    role = "admin" if auth.is_admin(request) else "guest"
    audit_logger.info(
        "[AUDIT] remark_updated role=%s ip=%s seq=#%d old=%r new=%r",
        role,
        auth.client_ip(request),
        seq,
        old_remark,
        updated.remark,
    )
    return updated.model_dump()


@router.delete("/{seq}")
async def delete_record(request: Request, seq: int):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    if not rt.repo.get_record(seq):
        raise HTTPException(status_code=404, detail="记录不存在")
    orphans = rt.repo.delete_records_cascade([seq])
    for fp in orphans:
        rt.media_store.delete_file_safely(fp)
    return {"deleted": [seq], "cleaned_files": len(orphans)}


@router.post("/batch-delete")
async def batch_delete_records(request: Request, body: BatchDeleteRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    orphans = rt.repo.delete_records_cascade(body.seqs)
    for fp in orphans:
        rt.media_store.delete_file_safely(fp)
    return {"deleted": body.seqs, "cleaned_files": len(orphans)}


@router.put("/group-remark")
async def set_group_remark(request: Request, body: GroupRemarkRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    if not body.group_id.strip():
        raise HTTPException(status_code=400, detail="group_id 不能为空")
    rt.repo.upsert_group_remark(body.group_id.strip(), body.remark.strip())
    return {"ok": True, "group_id": body.group_id.strip(), "remark": body.remark.strip()}


@router.post("/backfill-hashes")
async def backfill_hashes(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return await rt.media_store.backfill_missing_hashes_async()
