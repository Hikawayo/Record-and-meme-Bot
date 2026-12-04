"""Regression tests for Bridge protocol differences (A/B/C) and real meme-generator-rs HTTP protocol."""

from __future__ import annotations

import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, File, UploadFile
from fastapi.responses import JSONResponse, Response

from bot_core.models import BridgeEvent, OutboundAction
from tests.conftest import make_test_gif, make_test_png


def test_diff_a_accepts_file_and_merge_segments():
    """Diff A: BridgeEvent must accept file / merge / unknown segment types without ValidationError."""
    raw = {
        "event_id": "evt_rich_1",
        "event_type": "message",
        "timestamp": 1700000123,
        "chat_type": "group",
        "chat_id": "group_demo_01",
        "message_id": "msg_rich_1",
        "sender": {"user_id": "u001", "nickname": "Alice", "avatar_path": "", "extra_field": "ok"},
        "reply_to": None,
        "segments": [
            {"type": "file", "file_name": "report.pdf", "file_size": 10240},
            {"type": "merge", "title": "聊天记录", "items": [{"text": "hello"}]},
            {"type": "text", "text": "/查额度"},
        ],
    }
    evt = BridgeEvent.model_validate(raw)
    assert len(evt.segments) == 3
    assert evt.segments[0].type == "file"
    assert evt.segments[1].type == "merge"
    assert evt.plain_text() == "/查额度"


def test_diff_b_send_text_need_id_flag(isolated_runtime):
    """Diff B: need_id is sent on demand (e.g. quota auto-recall) or globally when configured."""
    rt = isolated_runtime
    rt.config_mgr.update(
        {"bridge": {"protocol": {"echo_field": "request_id", "need_id_field": "need_id", "always_send_need_id": False}}},
        backup=False,
    )

    normal = rt.bridge.build_outbound_envelope(
        OutboundAction(action="send_text", chat_id="g1", text="hi", echo="r1", need_id=False)
    )
    assert "need_id" not in normal["params"]

    with_id = rt.bridge.build_outbound_envelope(
        OutboundAction(action="send_text", chat_id="g1", text="warn", echo="r2", need_id=True)
    )
    assert with_id["params"]["need_id"] is True
    assert with_id["request_id"] == "r2"

    # Global override switch
    rt.config_mgr.update({"bridge": {"protocol": {"always_send_need_id": True}}}, backup=False)
    forced = rt.bridge.build_outbound_envelope(
        OutboundAction(action="send_text", chat_id="g1", text="hi2", echo="r3", need_id=False)
    )
    assert forced["params"]["need_id"] is True


@pytest.mark.asyncio
async def test_diff_c_restart_upstream_carries_confirm_and_optional_exe_path(isolated_runtime):
    """Diff C: POST restart_upstream sends JSON body with confirm=true and optional exe_path."""
    rt = isolated_runtime
    received_bodies: list[dict] = []

    fake_ops = FastAPI()

    @fake_ops.post("/ops/restart-upstream")
    async def restart_upstream(payload: dict):
        received_bodies.append(payload)
        if not payload.get("confirm"):
            return JSONResponse({"ok": False, "error": "需要 confirm=true"}, status_code=400)
        return {"ok": True, "received": payload}

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(uvicorn.Config(fake_ops, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        for _ in range(40):
            if server.started:
                break
            time.sleep(0.05)

        rt.config_mgr.update(
            {
                "bridge": {
                    "ops_base_url": f"http://127.0.0.1:{port}",
                    "ops_endpoints": {
                        "restart_upstream": "/ops/restart-upstream",
                        "restart_upstream_confirm": True,
                        "restart_upstream_exe_path": "demo_upstream.exe",
                    },
                }
            },
            backup=False,
        )

        res = await rt.bridge.call_ops("restart_upstream")
        assert res["ok"] is True
        assert received_bodies[-1] == {"confirm": True, "exe_path": "demo_upstream.exe"}
    finally:
        server.should_exit = True
        th.join(timeout=5.0)


@pytest.mark.asyncio
async def test_meme_generator_rs_real_http_protocol(isolated_runtime):
    """Verify full meme-generator-rs HTTP protocol: /meme/version, /meme/infos, /image/upload/multipart, JSON /memes/{key}, /image/{id}."""
    rt = isolated_runtime
    store: dict[str, bytes] = {}
    recorded_generate_req: list[dict] = []

    fake_rs = FastAPI()

    @fake_rs.get("/meme/version")
    async def version():
        return "0.1.24"

    @fake_rs.get("/meme/infos")
    async def infos():
        return [
            {
                "key": "rs_petpet",
                "keywords": ["摸摸", "pet"],
                "tags": ["互动"],
                "shortcuts": [],
                "params": {
                    "min_images": 1,
                    "max_images": 1,
                    "min_texts": 0,
                    "max_texts": 1,
                    "default_texts": ["乖"],
                    "options": [
                        {
                            "type": "boolean",
                            "name": "circle",
                            "default": False,
                            "description": "圆形头像",
                            "parser_flags": {
                                "short": False,
                                "long": True,
                                "short_aliases": ["c"],
                                "long_aliases": ["圆", "circle"],
                            },
                        }
                    ],
                },
            }
        ]

    @fake_rs.post("/image/upload/multipart")
    async def upload_multipart(file: UploadFile = File(...)):
        data = await file.read()
        img_id = f"up_{len(store) + 1}"
        store[img_id] = data
        return {"image_id": img_id}

    @fake_rs.post("/memes/{key}")
    async def generate(key: str, payload: dict):
        recorded_generate_req.append({"key": key, "payload": payload})
        out_id = f"gen_{len(store) + 1}"
        store[out_id] = make_test_gif(100, 100)
        return {"image_id": out_id}

    @fake_rs.get("/memes/{key}/preview")
    async def preview(key: str):
        prev_id = f"prev_{key}"
        store[prev_id] = make_test_png(120, 120, seed=42)
        return {"image_id": prev_id}

    @fake_rs.get("/image/{img_id}")
    async def get_image(img_id: str):
        data = store[img_id]
        ctype = "image/gif" if data.startswith(b"GIF8") else "image/png"
        return Response(content=data, media_type=ctype)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server = uvicorn.Server(uvicorn.Config(fake_rs, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        for _ in range(40):
            if server.started:
                break
            time.sleep(0.05)

        rt.config_mgr.update(
            {
                "meme_engine": {
                    "backend": "auto",
                    "base_url": f"http://127.0.0.1:{port}",
                    "mock_mode": "never",
                }
            },
            backup=False,
        )

        templates = await rt.meme_service.refresh_templates()
        assert len(templates) == 1
        assert rt.meme_service.active_backend == "rs_http"
        assert rt.meme_service.engine_version == "0.1.24"
        assert "圆" in templates[0].options[0].parser_flags

        # Render via JSON + image_id protocol
        out_path = await rt.meme_service.render_meme(
            "rs_petpet",
            accounts=["u001"],
            texts=["测试"],
            options={"circle": True},
        )
        assert out_path.exists()
        assert out_path.suffix == ".gif"
        assert len(recorded_generate_req) == 1
        req = recorded_generate_req[0]
        assert req["key"] == "rs_petpet"
        assert len(req["payload"]["images"]) == 1
        assert req["payload"]["images"][0]["id"].startswith("up_")
        assert req["payload"]["options"]["circle"] is True

        # Preview JSON {image_id} -> /image/{id}
        prev_path = await rt.meme_service.get_or_build_preview("rs_petpet", force_rebuild=True)
        assert prev_path.exists()
        assert prev_path.suffix == ".png"
    finally:
        server.should_exit = True
        th.join(timeout=5.0)
