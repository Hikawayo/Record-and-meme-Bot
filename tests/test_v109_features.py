"""Tests for Section 3.3 features: quote-meme linkage, /随机 fallback, /今日一典, storage audit & archive."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient

from bot_core.models import BridgeEvent, EventSegment, EventSender
from bot_core.web_admin.app import create_app
from tests.conftest import make_test_png


def test_quote_meme_linkage_daily_quote_random_fallback_and_image_leaderboard(isolated_runtime):
    """Test /<meme> #<seq>, /今日一典 determinism, /随机 member/keyword fallback, and /排行榜 图片."""
    rt = isolated_runtime
    rt.config_mgr.update({"governance": {"meme_quota_limit": 10}}, backup=False)

    # Seed two text records
    r1 = rt.repo.create_record(
        content="今天也要认真练习吉他",
        sender="u001",
        sender_name="Alice",
        group_id="g1",
        recorder="u002",
        recorder_name="Bob",
        kind="text",
    )
    rt.repo.create_record(
        content="薯条真是太好吃了",
        sender="u002",
        sender_name="Bob",
        group_id="g1",
        recorder="u001",
        recorder_name="Alice",
        kind="text",
    )
    rt.identity.rebuild_index()

    async def _run():
        await rt.start()
        try:
            # 1. /<meme> #<seq> links record sender + content into meme engine
            ev_meme = BridgeEvent(
                event_id="e_f1",
                message_id="m_f1",
                chat_id="g1",
                sender=EventSender(user_id="u003", nickname="Carol"),
                segments=[EventSegment(type="text", text=f"/表情 摸 #{r1.seq}")],
            )
            res_m = await rt.router.handle_event(ev_meme, source="bridge")
            assert res_m["handled"] is True
            assert res_m["command"] == "meme"

            # Non-existent #999 refunds quota cleanly
            before_rem = rt.governance.get_meme_quota("u003").remaining
            ev_bad = BridgeEvent(
                event_id="e_f2",
                message_id="m_f2",
                chat_id="g1",
                sender=EventSender(user_id="u003", nickname="Carol"),
                segments=[EventSegment(type="text", text="/表情 摸 #999")],
            )
            res_bad = await rt.router.handle_event(ev_bad, source="bridge")
            assert res_bad["status"] == "quote_not_found"
            assert rt.governance.get_meme_quota("u003").remaining == before_rem

            # 2. /今日一典 deterministic for same day + group
            ev_d1 = BridgeEvent(
                event_id="e_d1",
                message_id="m_d1",
                chat_id="g1",
                sender=EventSender(user_id="u001", nickname="Alice"),
                segments=[EventSegment(type="text", text="/今日一典")],
            )
            ev_d2 = BridgeEvent(
                event_id="e_d2",
                message_id="m_d2",
                chat_id="g1",
                sender=EventSender(user_id="u002", nickname="Bob"),
                segments=[EventSegment(type="text", text="/今日一典")],
            )
            rd1 = await rt.router.handle_event(ev_d1, source="bridge")
            rd2 = await rt.router.handle_event(ev_d2, source="bridge")
            assert rd1["command"] == "daily_quote"
            assert rd1["seq"] == rd2["seq"]

            # 3. /随机 <member> and /随机 <keyword> graceful fallback (isolated from custom pool)
            rt.collection_service.create_collection(name="custom_secret", kind="custom")
            ev_rm = BridgeEvent(
                event_id="e_rm",
                message_id="m_rm",
                chat_id="g1",
                sender=EventSender(user_id="u002", nickname="Bob"),
                segments=[EventSegment(type="text", text="/随机 u001")],
            )
            r_rm = await rt.router.handle_event(ev_rm, source="bridge")
            assert r_rm["command"] == "random_member_fallback"
            assert r_rm["seq"] == r1.seq

            ev_rk = BridgeEvent(
                event_id="e_rk",
                message_id="m_rk",
                chat_id="g1",
                sender=EventSender(user_id="u002", nickname="Bob"),
                segments=[EventSegment(type="text", text="/随机 薯条")],
            )
            r_rk = await rt.router.handle_event(ev_rk, source="bridge")
            assert r_rk["command"] == "random_keyword_fallback"

            # 4. /排行榜 图片 renders leaderboard image card
            ev_lb = BridgeEvent(
                event_id="e_lb",
                message_id="m_lb",
                chat_id="g1",
                sender=EventSender(user_id="u002", nickname="Bob"),
                segments=[EventSegment(type="text", text="/排行榜 图片 5")],
            )
            r_lb = await rt.router.handle_event(ev_lb, source="bridge")
            assert r_lb["command"] == "leaderboard"
            assert r_lb["format"] == "image"
        finally:
            await rt.stop()

    asyncio.run(_run())


def test_storage_audit_cleanup_hot_backup_and_archive_api(isolated_runtime):
    """Verify storage audit/cleanup, manual DB hot backup, and records archive endpoints."""
    rt = isolated_runtime
    rt.repo.create_record(content="测试群史语录", sender="u001", sender_name="Alice", group_id="g1", recorder="u002")

    # Plant an orphan file inside data/images/
    orphan_file = rt.media_store.images_dir / "orphan_unreferenced.png"
    orphan_file.write_bytes(make_test_png(64, 64, seed=9))

    app = create_app(rt.project_root, runtime=rt)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # Archive endpoint
        arch = client.get("/api/records/archive?period=all")
        assert arch.status_code == 200
        assert arch.json()["total_records"] == 1

        # Manual DB hot backup
        bk = client.post("/api/health/db-backup")
        assert bk.status_code == 200
        assert bk.json()["ok"] is True

        # Storage audit detects orphan file and backup
        audit = client.get("/api/health/storage-audit")
        assert audit.status_code == 200
        data = audit.json()
        assert data["orphan_count"] == 1
        assert len(data["db_backups"]) >= 1

        # Cleanup removes orphan file
        clean = client.post("/api/health/storage-cleanup", json={"clean_orphans": True, "clean_thumbnails": True})
        assert clean.status_code == 200
        assert clean.json()["removed_orphans"] == 1
        assert not orphan_file.exists()
