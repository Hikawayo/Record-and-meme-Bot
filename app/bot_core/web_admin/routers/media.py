"""Safe media serving endpoints strictly confined to data_dir with thumbnail & card preview support."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response

router = APIRouter(prefix="/api/media", tags=["media"])


ALLOWED_MEDIA_ROOTS = ("images", "coll_uploads", "avatars", "meme_avatars", "temp", "thumbnails", "meme_previews")


def _safe_data_file(data_dir: Path, rel_path: str) -> Path:
    root = data_dir.resolve()
    clean = rel_path.replace("\\", "/").lstrip("/")
    first_seg = clean.split("/", 1)[0] if clean else ""
    if first_seg not in ALLOWED_MEDIA_ROOTS:
        raise HTTPException(status_code=403, detail="仅允许访问媒体目录文件")
    target = (root / clean).resolve()
    try:
        target.relative_to((root / first_seg).resolve())
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="非法路径访问") from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return target


@router.get("/file")
async def serve_data_file(request: Request, path: str = Query(...)):
    rt = request.app.state.runtime
    target = _safe_data_file(rt.config_mgr.data_dir, path)
    return FileResponse(target)


@router.get("/record/{seq}")
async def serve_record_media(request: Request, seq: int, thumb: int = 0):
    rt = request.app.state.runtime
    rec = rt.repo.get_record(seq)
    if not rec or not rec.file_path:
        raise HTTPException(status_code=404, detail="图片不存在")
    target = (
        await rt.media_store.get_thumbnail_path_async(rec.file_path)
        if thumb
        else rt.media_store.resolve_path(rec.file_path)
    )
    if not target or not target.exists():
        raise HTTPException(status_code=404, detail="图片文件缺失")
    return FileResponse(target)


@router.get("/record-card/{seq}")
async def serve_record_card(request: Request, seq: int):
    rt = request.app.state.runtime
    rec = rt.repo.get_record(seq)
    if not rec:
        raise HTTPException(status_code=404, detail="记录不存在")
    card = await rt.card_renderer.render_quote_card(rec)
    return FileResponse(card)


@router.get("/collection-item/{item_id}")
async def serve_collection_item(request: Request, item_id: int, thumb: int = 0):
    rt = request.app.state.runtime
    item = rt.repo.get_collection_item(item_id)
    if not item or not item.file_path:
        raise HTTPException(status_code=404, detail="合集图片不存在")
    target = (
        await rt.media_store.get_thumbnail_path_async(item.file_path)
        if thumb
        else rt.media_store.resolve_path(item.file_path)
    )
    if not target or not target.exists():
        raise HTTPException(status_code=404, detail="文件缺失")
    return FileResponse(target)


@router.get("/avatar/{account}")
async def serve_avatar(request: Request, account: str):
    rt = request.app.state.runtime
    path = rt.identity.find_best_avatar_path(account)
    if not path or not path.exists():
        return Response(status_code=404)
    return FileResponse(path)
