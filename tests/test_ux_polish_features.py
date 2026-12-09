from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from bot_core.models import BridgeEvent, EventReplyTo, EventSegment, EventSender
from bot_core.web_admin.app import create_app


def _make_msg(
    text: str,
    *,
    sender_id: str = "u001",
    sender_name: str = "Tester",
    chat_id: str = "g_ux",
    msg_id: str = "",
    reply_to: EventReplyTo | None = None,
) -> BridgeEvent:
    return BridgeEvent(
        chat_id=chat_id,
        message_id=msg_id or f"m-{sender_id}-{hash(text)}",
        sender=EventSender(user_id=sender_id, nickname=sender_name),
        segments=[EventSegment(type="text", text=text)],
        reply_to=reply_to,
    )


def _capture_bridge(rt) -> list[str]:
    texts: list[str] = []

    async def fake_send_text(chat_id: str, text: str, **kwargs):
        texts.append(text)
        return {"ok": True}

    async def fake_send_image(chat_id: str, file_path: str, **kwargs):
        return {"ok": True}

    rt.bridge.send_text = fake_send_text  # type: ignore[method-assign]
    rt.bridge.send_image = fake_send_image  # type: ignore[method-assign]
    return texts


@pytest.mark.asyncio
async def test_remark_command_overwrites_without_hash_and_supports_pipe_keywords(isolated_runtime) -> None:
    rt = isolated_runtime
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    texts = _capture_bridge(rt)

    rec = rt.repo.create_record(
        content="纯图或语录",
        msg_id="m-target-1",
        sender="u001",
        sender_name="Alice",
        kind="text",
        remark="旧备注",
    )

    # 1. Update remark WITHOUT # prefix and with pipe-separated keywords (including whitespace & duplicates)
    res1 = await rt.router.handle_event(_make_msg(f"/备注 {rec.seq} 绷不住 | 名场面 | 绷不住", msg_id="m-rmk-1"))
    assert res1["handled"] is True
    assert res1["status"] == "updated"
    assert res1["remark"] == "绷不住|名场面"

    updated = rt.repo.get_record(rec.seq)
    assert updated is not None
    assert updated.remark == "绷不住|名场面"
    assert any("已更新" in t and "绷不住|名场面" in t for t in texts)

    # 2. Querying by second pipe keyword finds the record
    q_res = await rt.router.handle_event(_make_msg("/查询 名场面", msg_id="m-q-1"))
    assert q_res["handled"] is True
    assert q_res["seq"] == rec.seq

    # 3. Reply-to /备注 also overwrites directly without needing seq
    res_reply = await rt.router.handle_event(
        _make_msg(
            "/备注 新关键词A|新关键词B",
            msg_id="m-rmk-reply",
            reply_to=EventReplyTo(message_id="m-target-1", sender_id="u001"),
        )
    )
    assert res_reply["handled"] is True
    assert res_reply["remark"] == "新关键词A|新关键词B"
    assert rt.repo.get_record(rec.seq).remark == "新关键词A|新关键词B"

    # 4. Clearing remark via 清空
    res_clear = await rt.router.handle_event(_make_msg(f"/备注 #{rec.seq} 清空", msg_id="m-rmk-clear"))
    assert res_clear["handled"] is True
    assert res_clear["status"] == "cleared"
    assert rt.repo.get_record(rec.seq).remark == ""


@pytest.mark.asyncio
async def test_explicit_meme_unmatched_suggests_similar_templates(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    texts = _capture_bridge(rt)

    res = await rt.router.handle_event(_make_msg("/表情 摸一摸", msg_id="m-meme-miss"))
    assert res["handled"] is True
    assert res["status"] == "not_found"
    assert res.get("suggestions")
    assert "petpet" in res["suggestions"]
    assert any("你是不是想找" in t and "摸" in t for t in texts)


@pytest.mark.asyncio
async def test_unrecorded_member_and_nickname_recognized_in_random_meme(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    rt.config_mgr.config.governance.meme_quota_limit = 50
    _capture_bridge(rt)

    # Two brand-new group members with 0 DB records and non-numeric IDs
    await rt.router.handle_event(_make_msg("大家好", sender_id="wxid_alice_new", sender_name="冰川纱夜", msg_id="m-obs-1"))
    await rt.router.handle_event(_make_msg("你好呀", sender_id="wxid_bob_new", sender_name="冰川日菜", msg_id="m-obs-2"))

    # Use nicknames directly in /随机表情
    min_members, prefer_text = rt.meme_service.inspect_random_meme_inputs("冰川纱夜 冰川日菜")
    assert min_members == 2
    assert prefer_text is False

    res = await rt.router.handle_event(_make_msg("/随机表情 冰川纱夜 冰川日菜", sender_id="wxid_alice_new", msg_id="m-rm-nick"))
    assert res["handled"] is True
    tpl = rt.meme_service.get_template(res["meme_key"])
    assert tpl is not None
    assert rt.meme_service.template_member_capacity(tpl) >= 2


@pytest.mark.asyncio
async def test_configurable_aliases_random_pipe_replies_and_cooldown_notice(isolated_runtime) -> None:
    rt = isolated_runtime
    texts = _capture_bridge(rt)

    # Update commands via Web Admin settings API
    app = create_app(runtime=rt)
    client = TestClient(app)
    login_res = client.post("/api/auth/login", json={"password": rt.config_mgr.config.web_admin.admin_password})
    assert login_res.status_code == 200
    res_get = client.get("/api/settings")
    assert res_get.status_code == 200
    cfg = res_get.json()["config"]
    cfg["commands"]["remark_aliases"] = ["改个备注"]
    cfg["commands"]["replies"]["record_created"] = "收到啦 #{seq}|已入典 #{seq}"
    cfg["commands"]["replies"]["cooldown_notice"] = "慢一点再发哦"
    res_put = client.put("/api/settings", json={"config": cfg})
    assert res_put.status_code == 200

    # 1. Custom randomized record_created reply
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    rec_ev = _make_msg(
        "记录这个",
        sender_id="u002",
        sender_name="Bob",
        msg_id="m-rec-cfg",
        reply_to=EventReplyTo(message_id="m-orig-cfg", sender_id="u001", sender_nickname="Alice", text="名台词"),
    )
    res_rec = await rt.router.handle_event(rec_ev)
    assert res_rec["handled"] is True
    assert any(t.startswith("收到啦 #") or t.startswith("已入典 #") for t in texts)

    # 2. Custom remark alias
    seq = res_rec["seq"]
    res_rmk = await rt.router.handle_event(_make_msg(f"/改个备注 {seq} 关键词1|关键词2", msg_id="m-rmk-cfg"))
    assert res_rmk["handled"] is True
    assert rt.repo.get_record(seq).remark == "关键词1|关键词2"

    # 3. Cooldown notice when triggered in bridge mode
    rt.config_mgr.config.governance.group_cooldown_seconds = 10
    texts.clear()
    await rt.router.handle_event(_make_msg("/查额度", msg_id="m-cd-1"), source="bridge")
    res_cd = await rt.router.handle_event(_make_msg("/查额度", msg_id="m-cd-2"), source="bridge")
    assert res_cd["reason"] == "group_cooldown"
    assert "慢一点再发哦" in texts
