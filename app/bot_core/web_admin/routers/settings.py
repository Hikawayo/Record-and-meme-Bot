"""Settings tab REST endpoints: config editing, backup/restore, hot-reload, pause/resume, and avatar binding."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel

router = APIRouter(prefix="/api/settings", tags=["settings"])

MAX_AVATAR_BYTES = 10 * 1024 * 1024  # 10 MB


def _redacted_config_dump(cfg: Any) -> dict[str, Any]:
    data = cfg.model_dump()
    if isinstance(data.get("web_admin"), dict):
        data["web_admin"]["admin_password"] = ""
    return data


class ConfigUpdateRequest(BaseModel):
    config: dict[str, Any]


class RestoreBackupRequest(BaseModel):
    filename: str


class PauseRequest(BaseModel):
    paused: bool


@router.get("")
async def get_settings(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return {
        "config": _redacted_config_dump(rt.config_mgr.config),
        "backups": rt.config_mgr.list_backups(),
        "paused": rt.bridge.paused,
        "members": rt.identity.list_member_groups(),
    }


@router.put("")
async def update_settings(request: Request, body: ConfigUpdateRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    patch = dict(body.config)
    if isinstance(patch.get("web_admin"), dict):
        wa_patch = dict(patch["web_admin"])
        # Preserve existing admin_password unless explicitly changed to a non-empty value
        if not str(wa_patch.get("admin_password") or "").strip():
            wa_patch.pop("admin_password", None)
        patch["web_admin"] = wa_patch
    try:
        updated = rt.config_mgr.update(patch, backup=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"配置校验失败：{exc}") from exc
    await rt.meme_service.refresh_templates()
    return {
        "ok": True,
        "config": _redacted_config_dump(updated),
        "backups": rt.config_mgr.list_backups(),
    }


@router.post("/reload")
async def reload_config(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        cfg = rt.config_mgr.reload()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await rt.meme_service.refresh_templates()
    return {"ok": True, "config": _redacted_config_dump(cfg)}


@router.post("/backup")
async def create_config_backup(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    path = rt.config_mgr.create_backup(tag="manual")
    return {"ok": True, "filename": path.name, "backups": rt.config_mgr.list_backups()}


@router.post("/restore")
async def restore_config_backup(request: Request, body: RestoreBackupRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        cfg = rt.config_mgr.restore_backup(body.filename)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await rt.meme_service.refresh_templates()
    return {"ok": True, "config": _redacted_config_dump(cfg), "backups": rt.config_mgr.list_backups()}


@router.post("/service/pause")
async def set_service_pause(request: Request, body: PauseRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    rt.bridge.set_paused(body.paused)
    return {"ok": True, "paused": rt.bridge.paused}


@router.post("/service/restart-bridge")
async def restart_bridge_client(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    await rt.bridge.stop()
    await rt.bridge.start()
    return {"ok": True, "bridge": rt.bridge.get_telemetry()}


@router.get("/avatars")
async def list_member_avatars(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return {"members": rt.identity.list_member_groups()}


@router.post("/avatars")
async def upload_member_avatar(
    request: Request,
    account: str = Form(...),
    display_name: str = Form(""),
    wid: str = Form(""),
    target: str = Form("avatars"),
    file: UploadFile = File(...),
):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="请上传有效头像图片")
    if len(raw) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="头像文件过大（上限 10 MB）")
    try:
        saved = rt.identity.save_member_avatar(
            account=account,
            image_bytes=raw,
            filename=file.filename or "avatar.png",
            display_name=display_name,
            wid=wid,
            target="meme_avatars" if target == "meme_avatars" else "avatars",
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "saved": saved.name,
        "members": rt.identity.list_member_groups(),
    }
