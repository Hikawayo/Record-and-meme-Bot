"""Regression tests for v1.0.9 high-priority bug fixes (Section 3.1)."""

from __future__ import annotations

import asyncio
import io
import zipfile

from fastapi.testclient import TestClient
from PIL import Image

from bot_core.models import BridgeEvent, EventReplyTo, EventSegment, EventSender
from bot_core.web_admin.app import create_app
from tests.conftest import make_test_png


def test_chinese_collection_and_meme_zip_download_rfc5987(isolated_runtime):
    """Chinese collection names and account names must export ZIP with RFC 5987 headers (no 500 crash)."""
    rt = isolated_runtime
    app = create_app(rt.project_root, runtime=rt)

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        coll = client.post(
            "/api/collections",
            json={"name": "冰川姐妹合照集", "kind": "custom", "display": "冰川姐妹合照集"},
        ).json()
        cid = coll["id"]
        up = client.post(
            f"/api/collections/{cid}/items/upload",
            files=[("files", ("pic.png", make_test_png(120, 120, seed=3), "image/png"))],
        )
        assert up.status_code == 200

        dl = client.get(f"/api/collections/{cid}/download")
        assert dl.status_code == 200
        cd = dl.headers["content-disposition"]
        assert "filename*=" in cd and "UTF-8''" in cd
        cd.encode("latin-1")  # Must be strictly latin-1 encodable
        with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
            assert len(zf.namelist()) == 1

        # Chinese account name in batch meme ZIP
        mzip = client.post(
            "/api/memes/batch/download",
            data={"account": "测试成员", "keys_json": '["petpet"]', "caption": "你好"},
        )
        assert mzip.status_code == 200
        mcd = mzip.headers["content-disposition"]
        assert "filename*=" in mcd and "UTF-8''" in mcd
        mcd.encode("latin-1")


def test_add_collection_plain_text_and_placeholder_filter(isolated_runtime):
    """/添加合集 must store standalone plain text content/sender and reject unresolved image placeholders."""
    rt = isolated_runtime

    async def _run():
        await rt.start()
        try:
            await _body()
        finally:
            await rt.stop()

    async def _body():
        # 1. Plain text quote added directly to collection
        ev_text = BridgeEvent(
            event_id="e_col_1",
            message_id="m_col_1",
            chat_id="g_col",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="m_orig_txt",
                sender_id="u001",
                sender_nickname="Alice",
                text="这是一条未入语录库的纯文本名言",
                sent_at=1700000001000,
            ),
            segments=[EventSegment(type="text", text="/添加合集 金句集")],
        )
        res = await rt.router.handle_event(ev_text, source="bridge")
        assert res["handled"] is True
        coll = rt.collection_service.find_collection("金句集")
        assert coll is not None
        items = rt.repo.list_collection_items(coll.id)
        assert len(items) == 1
        assert items[0].kind == "text"
        assert items[0].content == "这是一条未入语录库的纯文本名言"
        assert items[0].sender == "u001"
        assert items[0].sender_name == "Alice"

        # 2. Unresolved image placeholder must be rejected instead of stored as text
        ev_ph = BridgeEvent(
            event_id="e_col_2",
            message_id="m_col_2",
            chat_id="g_col",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="m_orig_img_missing",
                sender_id="u001",
                sender_nickname="Alice",
                text="[图片] missing_file_999.png",
            ),
            segments=[EventSegment(type="text", text="/添加合集 金句集")],
        )
        res_ph = await rt.router.handle_event(ev_ph, source="bridge")
        assert res_ph["status"] == "image_placeholder_missing"
        assert len(rt.repo.list_collection_items(coll.id)) == 1

    asyncio.run(_run())


def test_group_cooldown_and_meme_quota_race_and_rollback(isolated_runtime, monkeypatch):
    """Group cooldown blocks rapid second bridge command; meme quota reserves atomically and refunds on error."""
    rt = isolated_runtime
    rt.config_mgr.update(
        {"governance": {"group_cooldown_seconds": 10, "meme_quota_limit": 1, "meme_quota_window_seconds": 300}},
        backup=False,
    )

    async def _run():
        await rt.start()
        try:
            await _body()
        finally:
            await rt.stop()

    async def _body():
        # 1. Group cooldown on bridge commands
        ev1 = BridgeEvent(
            event_id="e_cd_1",
            message_id="m_cd_1",
            chat_id="g_cd",
            sender=EventSender(user_id="u001", nickname="Alice"),
            segments=[EventSegment(type="text", text="/查余额")],
        )
        ev2 = BridgeEvent(
            event_id="e_cd_2",
            message_id="m_cd_2",
            chat_id="g_cd",
            sender=EventSender(user_id="u002", nickname="Bob"),
            segments=[EventSegment(type="text", text="/查余额")],
        )
        r1 = await rt.router.handle_event(ev1, source="bridge")
        r2 = await rt.router.handle_event(ev2, source="bridge")
        assert r1["handled"] is True
        assert r2["handled"] is False
        assert r2["reason"] == "group_cooldown"

        # Disable cooldown for concurrency/refund tests
        rt.config_mgr.update({"governance": {"group_cooldown_seconds": 0}}, backup=False)

        # 2. Concurrent meme requests with limit=1: only 1 succeeds, second hits quota_exceeded
        orig_render = rt.meme_service.render_meme

        async def _slow_render(*args, **kwargs):
            await asyncio.sleep(0.05)
            return await orig_render(*args, **kwargs)

        monkeypatch.setattr(rt.meme_service, "render_meme", _slow_render)
        m1 = BridgeEvent(
            event_id="e_mq_1",
            message_id="m_mq_1",
            chat_id="g_mq",
            sender=EventSender(user_id="u003", nickname="Carol"),
            segments=[EventSegment(type="text", text="/表情 摸 u001")],
        )
        m2 = BridgeEvent(
            event_id="e_mq_2",
            message_id="m_mq_2",
            chat_id="g_mq",
            sender=EventSender(user_id="u003", nickname="Carol"),
            segments=[EventSegment(type="text", text="/表情 摸 u001")],
        )
        res_a, res_b = await asyncio.gather(
            rt.router.handle_event(m1, source="bridge"),
            rt.router.handle_event(m2, source="bridge"),
        )
        statuses = {res_a.get("status", "ok"), res_b.get("status", "ok")}
        assert statuses == {"ok", "quota_exceeded"}

        # 3. Render error must refund reserved quota immediately
        async def _boom_render(*args, **kwargs):
            raise RuntimeError("mock render crash")

        monkeypatch.setattr(rt.meme_service, "render_meme", _boom_render)
        m3 = BridgeEvent(
            event_id="e_mq_3",
            message_id="m_mq_3",
            chat_id="g_mq",
            sender=EventSender(user_id="u004", nickname="Dave"),
            segments=[EventSegment(type="text", text="/表情 摸 u001")],
        )
        r_err = await rt.router.handle_event(m3, source="bridge")
        assert "error" in r_err
        assert rt.governance.get_meme_quota("u004").remaining == 1

    asyncio.run(_run())


def test_avatar_upload_cleans_stale_heterogeneous_extension(isolated_runtime):
    """Uploading a smaller .jpg avatar replaces an older larger .png avatar cleanly."""
    rt = isolated_runtime
    big_png = make_test_png(300, 300, seed=1)

    # Create a smaller JPEG avatar
    img = Image.new("RGB", (128, 128), (120, 180, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    small_jpg = buf.getvalue()

    p1 = rt.identity.save_member_avatar(account="u099", image_bytes=big_png, filename="old.png", target="avatars")
    assert p1.suffix == ".png"
    assert rt.identity.find_best_avatar_path("u099") == p1

    p2 = rt.identity.save_member_avatar(account="u099", image_bytes=small_jpg, filename="new.jpg", target="avatars")
    assert p2.suffix == ".jpg"
    assert not p1.exists()
    assert rt.identity.find_best_avatar_path("u099") == p2
