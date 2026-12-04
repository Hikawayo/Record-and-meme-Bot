"""Memes library tab REST endpoints including A2UI 1.0 dynamic forms and batch ZIP generation."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from bot_core.web_admin.a2ui_builder import build_batch_confirm_a2ui, build_meme_playground_a2ui

router = APIRouter(prefix="/api/memes", tags=["memes"])


class ToggleMemesRequest(BaseModel):
    keys: list[str]
    enabled: bool


class RenderMemeRequest(BaseModel):
    accounts: list[str] = []
    texts: list[str] = []
    options: dict[str, Any] = {}


@router.get("")
async def list_memes(request: Request, keyword: str = "", status: str = "all"):
    rt = request.app.state.runtime
    templates = rt.meme_service.list_templates()
    kw = keyword.strip().lower()
    out = []
    for t in templates:
        if status == "enabled" and not t.enabled:
            continue
        if status == "disabled" and t.enabled:
            continue
        if kw and kw not in t.key.lower() and not any(kw in k.lower() for k in t.keywords) and not any(kw in tg.lower() for tg in t.tags):
            continue
        d = t.model_dump()
        d["preview_url"] = f"/api/memes/{t.key}/preview"
        out.append(d)
    return {
        "items": out,
        "status": rt.meme_service.get_status(),
    }


@router.post("/refresh")
async def refresh_memes(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    await rt.meme_service.refresh_templates()
    return rt.meme_service.get_status()


@router.post("/toggle")
async def toggle_memes(request: Request, body: ToggleMemesRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    disabled = rt.meme_service.set_templates_enabled(body.keys, body.enabled)
    return {"disabled_memes": disabled}


@router.post("/previews/rebuild")
async def rebuild_all_previews(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return await rt.meme_service.rebuild_all_previews()


@router.get("/batch/a2ui")
async def get_batch_a2ui(request: Request, selected_count: int = 0):
    rt = request.app.state.runtime
    members = rt.identity.list_member_groups()
    return build_batch_confirm_a2ui(selected_count=selected_count, members=members)


@router.post("/batch/download")
async def batch_generate_download(
    request: Request,
    account: str = Form(""),
    keys_json: str = Form("[]"),
    caption: str = Form(""),
    files: list[UploadFile] = File(default=[]),
):
    rt = request.app.state.runtime
    try:
        keys = json.loads(keys_json) if keys_json else []
    except json.JSONDecodeError:
        keys = []
    uploaded: list[tuple[str, bytes]] = []
    for f in files:
        content = await f.read()
        if content:
            uploaded.append((f.filename or "upload.png", content))
    texts = [caption.strip()] if caption.strip() else []
    zip_bytes = await rt.meme_service.batch_generate_zip(
        account=account.strip(),
        uploaded_images=uploaded,
        meme_keys=[str(k) for k in keys] if isinstance(keys, list) and keys else None,
        texts=texts,
    )
    fname = f"memes_{account.strip() or 'batch'}.zip"
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/{key}/preview")
async def get_meme_preview(request: Request, key: str, rebuild: int = 0):
    rt = request.app.state.runtime
    tpl = rt.meme_service.get_template(key)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")
    path = await rt.meme_service.get_or_build_preview(key, force_rebuild=bool(rebuild))
    return FileResponse(path)


@router.get("/{key}/a2ui")
async def get_meme_a2ui_spec(request: Request, key: str):
    rt = request.app.state.runtime
    tpl = rt.meme_service.get_template(key)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")
    members = rt.identity.list_member_groups()
    return build_meme_playground_a2ui(tpl, members=members, preview_url=f"/api/memes/{key}/preview")


@router.post("/{key}/render")
async def render_meme_playground(request: Request, key: str, body: RenderMemeRequest):
    rt = request.app.state.runtime
    tpl = rt.meme_service.get_template(key)
    if not tpl:
        raise HTTPException(status_code=404, detail="模板不存在")
    try:
        out = await rt.meme_service.render_meme(
            key,
            accounts=[a for a in body.accounts if a],
            texts=[t for t in body.texts if t],
            options=body.options,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    rel = rt.media_store.to_portable_rel_path(out)
    return {
        "ok": True,
        "image_url": f"/api/media/file?path={rel}",
        "filename": out.name,
    }
