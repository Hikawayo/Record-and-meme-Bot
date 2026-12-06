"""Health tab REST endpoints & Bridge HTTP ops control proxy."""

from __future__ import annotations

from typing import Any

import asyncio

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import BaseModel

from bot_core import __version__

router = APIRouter(prefix="/api/health", tags=["health"])


@router.get("/ping")
async def health_ping(request: Request):
    """Lightweight unauthenticated liveness endpoint used by update.bat health verification."""
    rt = request.app.state.runtime
    return {
        "status": "ok",
        "version": __version__,
        "uptime_seconds": rt.uptime_seconds(),
    }


@router.get("")
async def get_health_overview(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return {
        "version": __version__,
        "uptime_seconds": rt.uptime_seconds(),
        "schema_version": rt.db.get_schema_version(),
        "bridge": rt.bridge.get_telemetry(),
        "meme_engine": rt.meme_service.get_status(),
        "quotas": rt.governance.get_quota_summary(),
        "quiet_hours_active": rt.governance.is_quiet_hours(),
        "stats": rt.repo.get_stats(),
    }


@router.post("/bridge-ops/{operation}")
async def proxy_bridge_ops(
    request: Request,
    operation: str,
    body: dict[str, Any] | None = Body(default=None),
):
    """Proxy all 5 configurable Bridge HTTP ops controls: status/health/reload/reconnect/restart_upstream."""
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    try:
        return await rt.bridge.call_ops(operation, extra_body=body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class StorageCleanupRequest(BaseModel):
    clean_orphans: bool = False
    clean_thumbnails: bool = False


@router.get("/storage-audit")
async def get_storage_audit(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return await rt.media_store.audit_storage_async()


@router.post("/storage-cleanup")
async def run_storage_cleanup(request: Request, body: StorageCleanupRequest):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    return await rt.media_store.cleanup_storage_async(
        clean_orphans=body.clean_orphans,
        clean_thumbnails=body.clean_thumbnails,
    )


@router.post("/db-backup")
async def trigger_db_backup(request: Request):
    request.app.state.auth.require_admin(request)
    rt = request.app.state.runtime
    dest = await asyncio.to_thread(rt.db.backup_database, "manual")
    return {"ok": True, "filename": dest.name, "size": dest.stat().st_size}
