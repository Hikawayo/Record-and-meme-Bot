"""Tests for Record Remark (记录这个 [备注]), search, migration v3->v4, and Web Admin remark editing."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bot_core.models import BridgeEvent, EventReplyTo, EventSegment, EventSender, OutboundAction
from bot_core.storage.database import CURRENT_SCHEMA_VERSION, Database
from bot_core.web_admin.app import create_app
from tests.conftest import make_test_png


def _make_reply_event(
    text: str,
    *,
    cmd_msg_id: str = "",
    reply_msg_id: str = "m-orig-1",
    reply_text: str = "",
    reply_image_path: str = "",
    sender_id: str = "u001",
    sender_name: str = "UserA",
    recorder_id: str = "u002",
    recorder_name: str = "UserB",
) -> BridgeEvent:
    return BridgeEvent(
        chat_id="g100",
        message_id=cmd_msg_id or f"m-cmd-{reply_msg_id}-{text}",
        sender=EventSender(user_id=recorder_id, nickname=recorder_name),
        segments=[EventSegment(type="text", text=text)],
        reply_to=EventReplyTo(
            message_id=reply_msg_id,
            sender_id=sender_id,
            sender_nickname=sender_name,
            text=reply_text,
            image_path=reply_image_path,
        ),
    )


def test_match_record_synonym_remark_and_anti_false_trigger(isolated_runtime):
    router = isolated_runtime.router
    alt_syn = isolated_runtime.config_mgr.config.commands.record_synonyms[1]

    assert router._match_record_synonym("记录这个") == (False, "")
    assert router._match_record_synonym("/记录这个") == (False, "")
    assert router._match_record_synonym("记录这个   ") == (False, "")
    # Anti-false-trigger: no whitespace after synonym must NOT match
    assert router._match_record_synonym("记录这个干嘛") is None
    assert router._match_record_synonym(f"{alt_syn}干嘛") is None

    # Normal remark
    assert router._match_record_synonym("记录这个 绷不住了") == (False, "绷不住了")
    assert router._match_record_synonym("/记录这个 绷不住了 笑死") == (False, "绷不住了 笑死")
    assert router._match_record_synonym(f"{alt_syn} 名场面") == (False, "名场面")

    # Pure image flag combinations
    assert router._match_record_synonym("记录这个 纯图片") == (True, "")
    assert router._match_record_synonym("记录这个 纯图片 绷不住了") == (True, "绷不住了")
    assert router._match_record_synonym("记录这个 绷不住了 纯图片") == (True, "绷不住了")
    assert router._match_record_synonym("记录这个 纯图片 绷不住了 笑死") == (True, "绷不住了 笑死")
    assert router._match_record_synonym("记录这个 绷不住了 笑死 纯图片") == (True, "绷不住了 笑死")
    # Keyword attached without space is treated as remark, not pure_image flag
    assert router._match_record_synonym("记录这个 纯图片表情包") == (False, "纯图片表情包")
    assert router._match_record_synonym("记下这个纯图片表情包") is None

    # Flexible combinations of remark + pure_image flag (middle, pipe/comma/slash, brackets, glued to synonym)
    assert router._match_record_synonym("记下这个 绷不住了 纯图片 笑死") == (True, "绷不住了 笑死")
    assert router._match_record_synonym("记下这个 绷不住了|纯图片") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个 纯图片|绷不住了") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个 备注1|纯图片|备注2") == (True, "备注1|备注2")
    assert router._match_record_synonym("记下这个 绷不住了，纯图片") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个 绷不住了/纯图片") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个 绷不住了（纯图片）") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个 [纯图片] 绷不住了") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个纯图片") == (True, "")
    assert router._match_record_synonym("记下这个纯图片 绷不住了") == (True, "绷不住了")
    assert router._match_record_synonym("记下这个纯图片|绷不住了") == (True, "绷不住了")


@pytest.mark.asyncio
async def test_record_image_with_remark_query_and_duplicate_append(isolated_runtime, tmp_path: Path):
    rt = isolated_runtime
    sent_texts: list[str] = []

    async def _capture(action: OutboundAction, _source: str, _wait: float) -> str:
        if action.action == "send_text":
            sent_texts.append(action.text)
        return "sim-msg-id"

    rt.bridge.set_simulator_interceptor(_capture)
    await rt.start()
    try:
        img1 = tmp_path / "meme1.png"
        img1.write_bytes(make_test_png(seed=11))
        img2 = tmp_path / "meme2.png"
        from PIL import Image, ImageDraw
        import io
        im2 = Image.new("RGB", (180, 140), (20, 30, 50))
        d2 = ImageDraw.Draw(im2)
        for y in range(0, 140, 14):
            d2.rectangle((0, y, 180, y + 6), fill=(250, 210, 40) if (y // 14) % 2 == 0 else (30, 180, 220))
        buf2 = io.BytesIO()
        im2.save(buf2, format="PNG")
        img2.write_bytes(buf2.getvalue())

        # 1. Record image with remark
        ev1 = _make_reply_event(
            "记录这个 绷不住了",
            reply_msg_id="m-img-1",
            reply_text="[图片] hidden_filename_xyz.png",
            reply_image_path=str(img1),
        )
        res1 = await rt.router.handle_event(ev1, source="simulator")
        assert res1["handled"] is True
        assert res1["status"] == "created"
        seq1 = res1["seq"]
        rec1 = rt.repo.get_record(seq1)
        assert rec1 is not None
        assert rec1.kind == "image"
        assert rec1.no_card == 0
        assert rec1.remark == "绷不住了"
        assert "（备注：绷不住了）" in sent_texts[-1]

        # 2. Query by remark finds the image; legacy image content placeholder is still NOT matched
        found = rt.repo.search_records_for_query("绷不住")
        assert [r.seq for r in found] == [seq1]
        assert rt.repo.search_records_for_query("hidden_filename_xyz") == []

        picked, total_hits = rt.repo.pick_random_record_for_query("绷不住")
        assert picked is not None and picked.seq == seq1 and total_hits == 1
        assert rt.repo.pick_random_record_by_keyword("绷不住").seq == seq1

        # 3. Re-record same exact image with a new remark -> hit_count++ and remark appended (deduplicated)
        ev1_dup = _make_reply_event("记录这个 笑死", reply_msg_id="m-img-1b", reply_image_path=str(img1))
        res1_dup = await rt.router.handle_event(ev1_dup, source="simulator")
        assert res1_dup["status"] == "duplicate_exact"
        rec1_after = rt.repo.get_record(seq1)
        assert rec1_after is not None
        assert rec1_after.hit_count == 2
        assert rec1_after.remark == "绷不住了 笑死"
        assert "（备注：绷不住了 笑死）" in sent_texts[-1]

        # Re-recording with same remark should not duplicate the token
        ev1_dup2 = _make_reply_event("记录这个 笑死", reply_msg_id="m-img-1c", reply_image_path=str(img1))
        await rt.router.handle_event(ev1_dup2, source="simulator")
        assert rt.repo.get_record(seq1).remark == "绷不住了 笑死"

        # 4. Record pure image with remark
        ev2 = _make_reply_event("记录这个 纯图片 经典表情", reply_msg_id="m-img-2", reply_image_path=str(img2))
        res2 = await rt.router.handle_event(ev2, source="simulator")
        rec2 = rt.repo.get_record(res2["seq"])
        assert rec2 is not None
        assert rec2.no_card == 1
        assert rec2.remark == "经典表情"
        assert "纯图片模式" in sent_texts[-1]
        assert "（备注：经典表情）" in sent_texts[-1]
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_record_text_with_remark_and_duplicate_append(isolated_runtime):
    rt = isolated_runtime
    sent_texts: list[str] = []

    async def _capture(action: OutboundAction, _source: str, _wait: float) -> str:
        if action.action == "send_text":
            sent_texts.append(action.text)
        return "sim-msg-id"

    rt.bridge.set_simulator_interceptor(_capture)
    await rt.start()
    try:
        ev = _make_reply_event("记录这个 深夜破防", reply_msg_id="m-txt-1", reply_text="我真的服了")
        res = await rt.router.handle_event(ev, source="simulator")
        assert res["status"] == "created"
        seq = res["seq"]
        rec = rt.repo.get_record(seq)
        assert rec is not None and rec.remark == "深夜破防"
        assert "（备注：深夜破防）" in sent_texts[-1]

        # Duplicate msg_id with new remark appends remark
        ev_dup = _make_reply_event("记录这个 名言", reply_msg_id="m-txt-1", reply_text="我真的服了")
        res_dup = await rt.router.handle_event(ev_dup, source="simulator")
        assert res_dup["status"] == "duplicate_msg"
        assert rt.repo.get_record(seq).remark == "深夜破防 名言"
    finally:
        await rt.stop()


def test_lossless_migration_v3_to_v4_adds_remark_column(tmp_path: Path):
    db_path = tmp_path / "legacy_v3.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE records (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT DEFAULT '',
            msg_id TEXT DEFAULT '',
            sender TEXT DEFAULT '',
            sender_name TEXT DEFAULT '',
            group_id TEXT DEFAULT '',
            sent_at INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '',
            kind TEXT DEFAULT 'text',
            file_path TEXT DEFAULT '',
            recorder TEXT DEFAULT '',
            recorder_name TEXT DEFAULT '',
            no_card INTEGER DEFAULT 0,
            hit_count INTEGER NOT NULL DEFAULT 1
        );
        """
    )
    conn.execute("INSERT INTO records (content, sender, kind) VALUES ('old quote', 'u001', 'text');")
    conn.execute("PRAGMA user_version = 3;")
    conn.commit()
    conn.close()

    db = Database(db_path)
    try:
        assert db.get_schema_version() == CURRENT_SCHEMA_VERSION == 4
        with db.read() as rconn:
            row = rconn.execute("SELECT content, remark FROM records WHERE seq = 1;").fetchone()
            assert row["content"] == "old quote"
            assert row["remark"] == ""
    finally:
        db.close()


def test_web_admin_patch_remark_and_search(isolated_runtime, caplog):
    rt = isolated_runtime
    rec = rt.repo.create_record(
        content="[图片] old.png",
        sender="u001",
        sender_name="UserA",
        group_id="g100",
        kind="image",
        file_path="images/old.png",
    )
    app = create_app(runtime=rt)
    client = TestClient(app)

    # Default config allows guest remark editing and exposes the flag in /api/auth/status
    st_default = client.get("/api/auth/status")
    assert st_default.status_code == 200
    assert st_default.json()["allow_guest_edit_remark"] is True

    with caplog.at_level("INFO", logger="bot_core.web_admin.audit"):
        # Guest can edit remark when switch is enabled, and audit logs are recorded
        r_guest = client.patch(f"/api/records/{rec.seq}/remark", json={"remark": "访客补充备注"})
        assert r_guest.status_code == 200
        assert r_guest.json()["remark"] == "访客补充备注"

        # Disable guest remark editing -> guest PATCH must fail with 403 and still be audited
        rt.config_mgr.config.web_admin.allow_guest_edit_remark = False
        st_off = client.get("/api/auth/status")
        assert st_off.json()["allow_guest_edit_remark"] is False
        resp_unauth = client.patch(f"/api/records/{rec.seq}/remark", json={"remark": "无权修改"})
        assert resp_unauth.status_code == 403

        # Login as admin
        admin_pwd = rt.config_mgr.config.web_admin.admin_password
        login = client.post("/api/auth/login", json={"password": admin_pwd})
        assert login.status_code == 200

        # Admin can still edit remark even when guest editing is disabled
        r_add = client.patch(f"/api/records/{rec.seq}/remark", json={"remark": "补录表情包"})
        assert r_add.status_code == 200
        assert r_add.json()["remark"] == "补录表情包"

        # Search via Web API matches remark
        r_list = client.get("/api/records", params={"keyword": "补录表情包"})
        assert r_list.status_code == 200
        assert [it["seq"] for it in r_list.json()["items"]] == [rec.seq]

        # Edit remark
        r_edit = client.patch(f"/api/records/{rec.seq}/remark", json={"remark": "修正后的备注"})
        assert r_edit.status_code == 200
        assert r_edit.json()["remark"] == "修正后的备注"

        # Delete / clear remark
        r_del = client.patch(f"/api/records/{rec.seq}/remark", json={"remark": ""})
        assert r_del.status_code == 200
        assert r_del.json()["remark"] == ""
        assert rt.repo.get_record(rec.seq).remark == ""

    audit_text = "\n".join(r.getMessage() for r in caplog.records)
    assert f"[AUDIT] remark_updated role=guest" in audit_text
    assert f"seq=#{rec.seq} old='' new='访客补充备注'" in audit_text
    assert f"[AUDIT] role=guest" in audit_text and f"method=PATCH path=/api/records/{rec.seq}/remark status=403" in audit_text
    assert f"[AUDIT] remark_updated role=admin" in audit_text
    assert f"method=PATCH path=/api/records/{rec.seq}/remark status=200" in audit_text


@pytest.mark.asyncio
async def test_record_sends_preview_image_and_auto_recalls(isolated_runtime, monkeypatch):
    import asyncio as _asyncio

    rt = isolated_runtime
    assert rt.config_mgr.config.commands.record_preview_enabled is True
    assert rt.config_mgr.config.commands.record_preview_recall_seconds == 110

    actions: list[OutboundAction] = []
    slept_delays: list[float] = []
    real_sleep = _asyncio.sleep

    async def _fast_sleep(delay: float):
        if delay >= 300:
            await real_sleep(delay)
            return
        slept_delays.append(delay)
        await real_sleep(0)

    async def _capture(action: OutboundAction, _source: str, _wait: float) -> str:
        actions.append(action)
        if action.action == "send_image":
            return "preview-msg-001"
        return "text-msg-001"

    monkeypatch.setattr("bot_core.services.command_router.asyncio.sleep", _fast_sleep)
    rt.bridge.set_simulator_interceptor(_capture)
    await rt.start()
    try:
        ev = _make_reply_event("记录这个", reply_msg_id="m-preview-1", reply_text="记成啥样我看看")
        res = await rt.router.handle_event(ev, source="simulator")
        assert res["status"] == "created"

        # Allow the scheduled recall task to finish
        for _ in range(5):
            await real_sleep(0)

        assert [a.action for a in actions] == ["send_text", "send_image", "recall"]
        assert actions[1].need_id is True
        assert actions[1].meta.get("record_preview") is True
        assert actions[1].meta.get("auto_recall") is True
        assert actions[2].message_id == "preview-msg-001"
        assert slept_delays == [110]

        # Duplicate recording should NOT send another preview image
        actions.clear()
        ev_dup = _make_reply_event("记录这个", cmd_msg_id="m-cmd-preview-dup", reply_msg_id="m-preview-1", reply_text="记成啥样我看看")
        res_dup = await rt.router.handle_event(ev_dup, source="simulator")
        assert res_dup["status"] == "duplicate_msg"
        assert [a.action for a in actions] == ["send_text"]

        # Disabling record_preview_enabled suppresses preview image
        actions.clear()
        rt.config_mgr.config.commands.record_preview_enabled = False
        ev2 = _make_reply_event("记录这个", reply_msg_id="m-preview-2", reply_text="关闭预览时不发图")
        res2 = await rt.router.handle_event(ev2, source="simulator")
        assert res2["status"] == "created"
        assert [a.action for a in actions] == ["send_text"]
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_duplicate_record_with_pure_image_flag_upgrades_no_card(isolated_runtime, tmp_path: Path):
    rt = isolated_runtime
    rt.config_mgr.config.commands.record_preview_enabled = False
    sent_texts: list[str] = []

    async def _capture(action: OutboundAction, _source: str, _wait: float) -> str:
        if action.action == "send_text":
            sent_texts.append(action.text)
        return "sim-msg-id"

    rt.bridge.set_simulator_interceptor(_capture)
    await rt.start()
    try:
        img = tmp_path / "upgrade_pure.png"
        img.write_bytes(make_test_png(seed=77))

        # 1. First record without pure_image flag -> no_card == 0
        ev1 = _make_reply_event(
            "记录这个",
            cmd_msg_id="m-cmd-pure-1",
            reply_msg_id="m-orig-pure-1",
            reply_image_path=str(img),
        )
        res1 = await rt.router.handle_event(ev1, source="simulator")
        assert res1["status"] == "created"
        seq = res1["seq"]
        assert rt.repo.get_record(seq).no_card == 0

        # 2. Second record of the same image WITH pure_image flag -> upgrades no_card to 1
        ev2 = _make_reply_event(
            "记录这个 纯图片",
            cmd_msg_id="m-cmd-pure-2",
            reply_msg_id="m-orig-pure-1",
            reply_image_path=str(img),
        )
        res2 = await rt.router.handle_event(ev2, source="simulator")
        assert res2["status"] == "duplicate_exact"
        assert res2["seq"] == seq
        assert rt.repo.get_record(seq).no_card == 1
        assert "已切换为纯图片模式" in sent_texts[-1]

        # 3. Third record WITH pure_image flag when already pure -> stays 1 without duplicate upgrade notice
        ev3 = _make_reply_event(
            "记录这个 纯图片",
            cmd_msg_id="m-cmd-pure-3",
            reply_msg_id="m-orig-pure-1",
            reply_image_path=str(img),
        )
        res3 = await rt.router.handle_event(ev3, source="simulator")
        assert res3["status"] == "duplicate_exact"
        assert rt.repo.get_record(seq).no_card == 1
        assert "已切换为纯图片模式" not in sent_texts[-1]
    finally:
        await rt.stop()
