"""End-to-end tests for metadata-driven meme parser, all 13 commands, quota auto-recall, and Web Admin API."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from bot_core.models import OutboundAction
from bot_core.web_admin.app import create_app
from tests.conftest import make_test_gif, make_test_png


@pytest.mark.asyncio
async def test_meme_metadata_parser_and_autofill_quote_enhancement(isolated_runtime):
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()

    # Seed an identity and historical pure-text quote for u001
    rt.repo.create_record(content="今天绝不加班！", sender="u001", sender_name="Alice", kind="text")
    rt.identity.rebuild_index()

    # Exact match vs 1-char exact-only rule
    assert rt.meme_service.match_template("摸") is not None
    assert rt.meme_service.match_template("举") is None  # 1-char non-exact must NOT fuzzy-match
    assert rt.meme_service.match_template("举牌") is not None
    assert rt.meme_service.match_template("不存在的词xyz") is None

    # Metadata-driven parser: explicit key=val -> choice whitelist -> multi accounts -> remaining text
    tpl = rt.meme_service.get_template("quote_stamp")
    assert tpl is not None
    parsed = rt.meme_service.parse_arguments(tpl, "monochrome=true 急 u001 这句太典了 哈哈哈")
    assert parsed.options["monochrome"] is True
    assert parsed.options["stamp"] == "急"
    assert parsed.accounts == ["u001"]
    assert parsed.texts == ["这句太典了 哈哈哈"]

    # Multi-account parsing for 2-image template
    hug = rt.meme_service.get_template("pair_hug")
    assert hug is not None
    parsed_hug = rt.meme_service.parse_arguments(hug, "u001 u002 right 贴贴成功")
    assert parsed_hug.accounts == ["u001", "u002"]
    assert parsed_hug.options["direction"] == "right"
    assert parsed_hug.texts == ["贴贴成功"]

    # V1 micro-enhancement #1: missing caption auto-fills from target account's historical pure-text quote
    filled = rt.meme_service.autofill_missing_texts(tpl, [], ["u001"])
    assert filled == ["今天绝不加班！"]


@pytest.mark.asyncio
async def test_full_command_suite_and_quota_auto_recall(isolated_runtime):
    rt = isolated_runtime
    await rt.start()
    try:
        # 1. Alice sends a text message; Bob quotes it with synonym "记录这个"
        m1 = await rt.simulator.send_virtual_message(sender_id="u001", text="这就是传说中的名台词")
        r1 = await rt.simulator.send_virtual_message(
            sender_id="u002", text="记录这个", reply_to_id=m1["message"]["id"]
        )
        assert r1["dispatch"]["command"] == "record"
        assert r1["dispatch"]["seq"] == 1

        # 2. Alice sends an animated GIF; Bob records it with "纯图片" -> no_card=1
        m_gif = await rt.simulator.send_virtual_message(
            sender_id="u001", text="", image_bytes=make_test_gif(), image_filename="dance.gif"
        )
        r_gif = await rt.simulator.send_virtual_message(
            sender_id="u002", text="记下这张 纯图片", reply_to_id=m_gif["message"]["id"]
        )
        # Note: default synonyms include 记下这个 / 记录这张; verify 记录这张 纯图片 works
        r_gif2 = await rt.simulator.send_virtual_message(
            sender_id="u002", text="记录这张 纯图片", reply_to_id=m_gif["message"]["id"]
        )
        assert r_gif2["dispatch"]["status"] == "created"
        gif_seq = r_gif2["dispatch"]["seq"]
        gif_rec = rt.repo.get_record(gif_seq)
        assert gif_rec is not None and gif_rec.no_card == 1

        # 3. /查询 with 原图 带头 in arbitrary order overrides no_card and renders animated quote card!
        q_res = await rt.simulator.send_virtual_message(sender_id="u002", text=f"/查询 原图 {gif_seq} 带头")
        assert q_res["dispatch"]["command"] == "query"
        assert q_res["dispatch"]["seq"] == gif_seq

        # 4. /查询 by text keyword matches text quote, NOT image content
        q_kw = await rt.simulator.send_virtual_message(sender_id="u002", text="/查询 名台词")
        assert q_kw["dispatch"]["seq"] == 1

        # 5. /添加合集 (does NOT allocate a records.seq)
        before_count = rt.repo.get_stats()["total_records"]
        m_img = await rt.simulator.send_virtual_message(
            sender_id="u001", text="", image_bytes=make_test_png(140, 140, seed=9), image_filename="c.png"
        )
        add_c = await rt.simulator.send_virtual_message(
            sender_id="u002", text="/添加合集 demo_album", reply_to_id=m_img["message"]["id"]
        )
        assert add_c["dispatch"]["command"] == "add_collection"
        assert rt.repo.get_stats()["total_records"] == before_count

        # 6. /随机图片 draws from custom pool; /随机 draws from quote pool
        rc = await rt.simulator.send_virtual_message(sender_id="u002", text="/随机图片")
        assert rc["dispatch"]["command"] == "random_custom"
        rq = await rt.simulator.send_virtual_message(sender_id="u002", text="/随机")
        assert rq["dispatch"]["command"] == "random_quote"

        # 7. /排行榜 & /help & /表情列表 & /查额度
        lb = await rt.simulator.send_virtual_message(sender_id="u002", text="/排行榜 5")
        assert lb["dispatch"]["command"] == "leaderboard"
        hp = await rt.simulator.send_virtual_message(sender_id="u002", text="/help")
        assert hp["dispatch"]["command"] == "help"
        ml = await rt.simulator.send_virtual_message(sender_id="u002", text="/表情列表")
        assert ml["dispatch"]["command"] == "meme_list"
        qt = await rt.simulator.send_virtual_message(sender_id="u002", text="/查额度")
        assert qt["dispatch"]["remaining"] == 2

        # 8. Unmatched direct /xxxx must stay silent!
        silent = await rt.simulator.send_virtual_message(sender_id="u002", text="/根本不是表情词")
        assert silent["dispatch"]["handled"] is False

        # 9. Quota limit = 2: 2 memes succeed, 3rd triggers quota warning + auto-recall!
        mm1 = await rt.simulator.send_virtual_message(sender_id="u002", text="/摸 u001")
        assert mm1["dispatch"]["meme_key"] == "petpet"
        mm2 = await rt.simulator.send_virtual_message(sender_id="u002", text="/随机表情 u001")
        assert mm2["dispatch"]["command"] == "meme"
        mm3 = await rt.simulator.send_virtual_message(sender_id="u002", text="/表情 举牌 u001 测试")
        assert mm3["dispatch"]["status"] == "quota_exceeded"
        await asyncio.sleep(0.05)  # allow delayed recall task (0s delay) to fire
        sim_msgs = rt.simulator.get_state()["messages"]
        assert any(m["recalled"] for m in sim_msgs)

        # 10. Non-admin /删除 is forbidden; admin (u004) /删除 succeeds!
        del_forbid = await rt.simulator.send_virtual_message(sender_id="u002", text="/删除 1")
        assert del_forbid["dispatch"]["status"] == "forbidden"
        del_ok = await rt.simulator.send_virtual_message(sender_id="u004", text="/删除 1")
        assert del_ok["dispatch"]["seq"] == 1
        assert rt.repo.get_record(1) is None
    finally:
        await rt.stop()


def test_bridge_protocol_envelope_mapping_and_web_api_security(isolated_runtime):
    rt = isolated_runtime
    # Verify configurable envelope mapping
    rt.config_mgr.update(
        {
            "bridge": {
                "protocol": {
                    "action_field": "op",
                    "params_field": "payload",
                    "action_send_text": "msg.text",
                }
            }
        },
        backup=False,
    )
    env = rt.bridge.build_outbound_envelope(
        OutboundAction(action="send_text", chat_id="g1", text="hi", echo="e1")
    )
    assert env == {"op": "msg.text", "echo": "e1", "payload": {"chat_id": "g1", "text": "hi"}}

    # Verify Web Admin role auth & media path confinement
    app = create_app(rt.project_root, runtime=rt)
    with TestClient(app) as client:
        # Guest can access first 3 read-only APIs and /api/health/ping
        assert client.get("/api/health/ping").status_code == 200
        assert client.get("/api/records").status_code == 200
        assert client.get("/api/memes").status_code == 200
        assert client.get("/api/collections").status_code == 200

        # Guest is blocked from admin tabs & write APIs
        assert client.get("/api/health").status_code == 403
        assert client.get("/api/settings").status_code == 403
        assert client.delete("/api/records/1").status_code == 403

        # Media endpoint must strictly reject config.toml / bot.db
        assert client.get("/api/media/file", params={"path": "config.toml"}).status_code == 403
        assert client.get("/api/media/file", params={"path": "bot.db"}).status_code == 403

        # Admin login unlocks health, settings, A2UI playground, and simulator
        login = client.post("/api/auth/login", json={"password": rt.config_mgr.config.web_admin.admin_password})
        assert login.status_code == 200
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/settings").status_code == 200
        a2ui = client.get("/api/memes/hold_sign/a2ui")
        assert a2ui.status_code == 200
        body = a2ui.json()
        assert body["version"] == "1.0"
        assert body["rootId"] == "root_row"
        assert "dataModel" in body and "components" in body


@pytest.mark.asyncio
async def test_zero_text_meme_guard_and_direct_exact_only_matching(isolated_runtime):
    rt = isolated_runtime
    await rt.start()
    try:
        petpet = rt.meme_service.get_template("petpet")
        assert petpet is not None and petpet.max_texts == 0

        # 1. Zero-text template must never populate texts (prevents meme-generator-rs code 551)
        parsed = rt.meme_service.parse_arguments(petpet, "u001 这是一段多余闲聊文字")
        assert parsed.accounts == ["u001"]
        assert parsed.texts == []
        assert parsed.ignored_texts == ["这是一段多余闲聊文字"]
        assert rt.meme_service.autofill_missing_texts(petpet, ["误传文字"], ["u001"]) == []

        # 2. Direct /<word> must NOT fuzzy-match substring keywords (e.g. /举牌测试)
        fuzzy_direct = await rt.simulator.send_virtual_message(sender_id="u002", text="/举牌测试 哈哈")
        assert fuzzy_direct["dispatch"]["handled"] is False

        # 3. Direct /<0-text meme> with trailing unparsed chat text must stay silent (no error broadcast, no quota spent)
        quota_before = rt.governance.get_meme_quota("u002").remaining
        false_chat = await rt.simulator.send_virtual_message(
            sender_id="u002",
            text="/摸 明天几点开会呀",
            image_bytes=make_test_png(64, 64, seed=4),
            image_filename="reply.png",
        )
        assert false_chat["dispatch"]["handled"] is False
        assert false_chat["dispatch"]["reason"] == "direct_meme_unexpected_text_silent"
        assert rt.governance.get_meme_quota("u002").remaining == quota_before

        # 4. Explicit /表情 摸 u001 多余文字 succeeds cleanly with empty texts
        explicit_ok = await rt.simulator.send_virtual_message(sender_id="u002", text="/表情 摸 u001 多余文字")
        assert explicit_ok["dispatch"]["command"] == "meme"
        assert explicit_ok["dispatch"]["meme_key"] == "petpet"
    finally:
        await rt.stop()
