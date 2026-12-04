"""Virtual group chat simulator REST & WebSocket endpoints."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

router = APIRouter(tags=["simulator"])


class ReplayJsonRequest(BaseModel):
    payload: dict[str, Any]


def _ensure_debug_admin(request: Request) -> None:
    request.app.state.auth.require_admin(request)
    if not request.app.state.runtime.config_mgr.config.app.debug_mode:
        raise HTTPException(status_code=403, detail="当前未开启调试模式 (app.debug_mode)")


@router.get("/api/simulator/state")
async def get_simulator_state(request: Request):
    _ensure_debug_admin(request)
    return request.app.state.runtime.simulator.get_state()


@router.post("/api/simulator/send")
async def send_simulator_message(
    request: Request,
    sender_id: str = Form(...),
    sender_name: str = Form(""),
    chat_id: str = Form("group_demo_01"),
    text: str = Form(""),
    at_user_ids_json: str = Form("[]"),
    reply_to_id: str = Form(""),
    image: UploadFile | None = File(default=None),
):
    _ensure_debug_admin(request)
    try:
        at_ids = json.loads(at_user_ids_json) if at_user_ids_json else []
    except json.JSONDecodeError:
        at_ids = []

    img_bytes: bytes | None = None
    img_name = ""
    if image is not None:
        raw = await image.read()
        if raw:
            img_bytes = raw
            img_name = image.filename or "sim.png"

    try:
        return await request.app.state.runtime.simulator.send_virtual_message(
            sender_id=sender_id,
            sender_name=sender_name,
            chat_id=chat_id,
            text=text,
            image_bytes=img_bytes,
            image_filename=img_name,
            at_user_ids=[str(u) for u in at_ids] if isinstance(at_ids, list) else [],
            reply_to_id=reply_to_id,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/simulator/replay-json")
async def replay_bridge_json(request: Request, body: ReplayJsonRequest):
    _ensure_debug_admin(request)
    try:
        return await request.app.state.runtime.simulator.replay_raw_event_json(body.payload)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"事件 JSON 校验失败：{exc}") from exc


@router.post("/api/simulator/clear")
async def clear_simulator(request: Request):
    _ensure_debug_admin(request)
    request.app.state.runtime.simulator.clear_history()
    return {"ok": True}


@router.websocket("/ws/simulator")
async def simulator_ws(websocket: WebSocket):
    rt = websocket.app.state.runtime
    if not rt.config_mgr.config.app.debug_mode or not websocket.app.state.auth.is_admin(websocket):
        await websocket.close(code=4403)
        return
    await websocket.accept()
    q = rt.simulator.subscribe()
    try:
        await websocket.send_json({"type": "snapshot", "state": rt.simulator.get_state()})
        while True:
            try:
                msg = await asyncio.wait_for(q.get(), timeout=25.0)
                await websocket.send_json(msg)
            except asyncio.TimeoutError:
                await websocket.send_json(
                    {
                        "type": "heartbeat",
                        "next_send_wait_ms": rt.bridge.next_send_wait_ms(),
                    }
                )
    except WebSocketDisconnect:
        pass
    finally:
        rt.simulator.unsubscribe(q)
