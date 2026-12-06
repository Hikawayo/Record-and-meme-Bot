"""End-to-end Web Admin API tests covering all 5 tabs, A2UI 1.0 forms, ZIP exports, and Simulator."""

from __future__ import annotations

import io
import zipfile

from fastapi.testclient import TestClient

from bot_core.storage.database import CURRENT_SCHEMA_VERSION
from bot_core.web_admin.app import create_app
from tests.conftest import make_test_png


def test_web_admin_all_five_tabs_and_simulator_e2e(isolated_runtime):
    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Authenticate as admin via debug quick login
        assert client.post("/api/auth/login", json={"quick_debug": True}).status_code == 200

        # 1. Simulator: send text, quote-record it, replay raw BridgeEvent JSON
        r_msg = client.post(
            "/api/simulator/send",
            data={"sender_id": "u001", "text": "端到端测试语录内容"},
        )
        assert r_msg.status_code == 200
        orig_id = r_msg.json()["message"]["id"]

        r_rec = client.post(
            "/api/simulator/send",
            data={"sender_id": "u002", "text": "记录这个", "reply_to_id": orig_id},
        )
        assert r_rec.status_code == 200
        assert r_rec.json()["dispatch"]["seq"] == 1

        r_replay = client.post(
            "/api/simulator/replay-json",
            json={
                "payload": {
                    "event_id": "evt_r1",
                    "event_type": "message",
                    "timestamp": 1700000100,
                    "chat_type": "group",
                    "chat_id": "group_demo_01",
                    "message_id": "msg_r1",
                    "sender": {"user_id": "u002", "nickname": "Bob", "avatar_path": ""},
                    "reply_to": None,
                    "segments": [{"type": "text", "text": "/排行榜 5"}],
                }
            },
        )
        assert r_replay.status_code == 200
        assert r_replay.json()["dispatch"]["command"] == "leaderboard"

        # 2. Records tab: list, detail, card preview, group remark
        recs = client.get("/api/records").json()
        assert recs["total"] == 1
        assert client.get("/api/records/1").status_code == 200
        assert client.get("/api/media/record-card/1").status_code == 200
        assert (
            client.put("/api/records/group-remark", json={"group_id": "group_demo_01", "remark": "测试群"}).status_code
            == 200
        )

        # 3. Memes tab: A2UI 1.0 schema, live render, toggle disable/enable, batch ZIP download
        a2ui_resp = client.get("/api/memes/quote_stamp/a2ui")
        assert a2ui_resp.status_code == 200
        spec = a2ui_resp.json()
        assert spec["surfaceId"] == "meme_playground_quote_stamp"

        render_resp = client.post(
            "/api/memes/quote_stamp/render",
            json={"accounts": ["u001"], "texts": [], "options": {"stamp": "典", "monochrome": True}},
        )
        assert render_resp.status_code == 200
        img_url = render_resp.json()["image_url"]
        assert client.get(img_url).status_code == 200

        assert client.post("/api/memes/toggle", json={"keys": ["pixel_art"], "enabled": False}).status_code == 200
        assert client.post("/api/memes/toggle", json={"keys": ["pixel_art"], "enabled": True}).status_code == 200

        zip_resp = client.post(
            "/api/memes/batch/download",
            data={"account": "u001", "keys_json": '["petpet", "good_news"]', "caption": "测试批量"},
        )
        assert zip_resp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
            assert len(zf.namelist()) == 2

        # 4. Collections tab: create, drag-and-drop upload, link record, alias CRUD, ZIP download
        coll = client.post(
            "/api/collections",
            json={"name": "demo_album", "kind": "custom", "display": "示例相册"},
        ).json()
        cid = coll["id"]
        up = client.post(
            f"/api/collections/{cid}/items/upload",
            files=[("files", ("pic1.png", make_test_png(140, 140, seed=5), "image/png"))],
        )
        assert up.status_code == 200
        assert client.post(f"/api/collections/{cid}/aliases", json={"alias": "demo_short"}).status_code == 200
        assert client.post(f"/api/collections/{cid}/items/record", json={"seq": 1}).status_code == 200

        coll_zip = client.get(f"/api/collections/{cid}/download")
        assert coll_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(coll_zip.content)) as zf:
            assert len(zf.namelist()) == 2

        # 5. Settings tab: avatar upload, backup/restore, pause/resume
        av = client.post(
            "/api/settings/avatars",
            data={"account": "u001", "display_name": "Alice", "wid": "wid_100", "target": "avatars"},
            files={"file": ("alice.png", make_test_png(256, 256, seed=12), "image/png")},
        )
        assert av.status_code == 200
        assert client.get("/api/media/avatar/u001").status_code == 200

        bk = client.post("/api/settings/backup").json()
        assert bk["ok"] is True
        assert client.post("/api/settings/restore", json={"filename": bk["filename"]}).status_code == 200
        assert client.post("/api/settings/service/pause", json={"paused": True}).json()["paused"] is True
        assert client.post("/api/settings/service/pause", json={"paused": False}).json()["paused"] is False

        # 6. Health tab: overview & Bridge ops endpoint response format
        health = client.get("/api/health").json()
        assert health["schema_version"] == CURRENT_SCHEMA_VERSION
        assert "bridge" in health and "meme_engine" in health


def test_real_uvicorn_tcp_login_and_memes(isolated_runtime):
    """Verify real TCP HTTP behavior with Uvicorn (no TestClient shortcuts)."""
    import socket
    import threading
    import time

    import httpx
    import uvicorn

    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                r = httpx.get(f"{base}/api/health/ping", timeout=1.0)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.05)

        with httpx.Client(base_url=base, timeout=5.0) as client:
            st = client.get("/api/auth/status")
            assert st.status_code == 200
            assert st.json()["allow_debug_quick_admin"] is True

            memes = client.get("/api/memes", params={"keyword": "", "status": "all"})
            assert memes.status_code == 200
            mbody = memes.json()
            assert len(mbody["items"]) >= 8
            assert any(t["key"] == "hold_sign" for t in mbody["items"])

            login = client.post("/api/auth/login", json={"quick_debug": True})
            assert login.status_code == 200
            assert login.json()["is_admin"] is True

            st2 = client.get("/api/auth/status")
            assert st2.status_code == 200
            assert st2.json()["is_admin"] is True
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
