from __future__ import annotations

import pytest

from bot_core.models import BridgeEvent, EventSegment, EventSender
from bot_core.services.meme_service import MemeTemplateInfo


def _make_event(text: str, *, sender_id: str = "u001", at_ids: list[str] | None = None) -> BridgeEvent:
    segs: list[EventSegment] = [EventSegment(type="text", text=text)]
    for uid in at_ids or []:
        segs.append(EventSegment(type="at", user_id=uid))
    return BridgeEvent(
        chat_id="g_random_filter",
        sender=EventSender(user_id=sender_id, nickname="Tester"),
        segments=segs,
    )


def _seed_members(rt, members: list[tuple[str, str]]) -> None:
    for uid, name in members:
        rt.repo.create_record(content=f"{name}的语录", sender=uid, sender_name=name, kind="text")
    rt.identity.rebuild_index()


def _install_bridge_capture(rt) -> tuple[list[str], list[str]]:
    sent_texts: list[str] = []
    sent_images: list[str] = []

    async def fake_send_text(chat_id: str, text: str, **kwargs):
        sent_texts.append(text)
        return {"ok": True}

    async def fake_send_image(chat_id: str, file_path: str, **kwargs):
        sent_images.append(file_path)
        return {"ok": True}

    rt.bridge.send_text = fake_send_text  # type: ignore[method-assign]
    rt.bridge.send_image = fake_send_image  # type: ignore[method-assign]
    return sent_texts, sent_images


@pytest.mark.asyncio
async def test_random_meme_two_accounts_only_picks_multi_member_templates(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    rt.config_mgr.config.governance.meme_quota_limit = 100
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    _seed_members(rt, [("u001", "Alice"), ("u002", "Bob")])
    _install_bridge_capture(rt)

    picked_keys: set[str] = set()
    for _ in range(15):
        ev = _make_event("/随机表情 u001 u002")
        res = await rt.router.handle_event(ev)
        assert res["handled"] is True
        key = res.get("meme_key")
        assert key, f"Expected a meme_key, got {res}"
        tpl = rt.meme_service.get_template(key)
        assert tpl is not None
        assert rt.meme_service.template_member_capacity(tpl) >= 2
        picked_keys.add(key)

    # Built-in mock templates with capacity >= 2 are pair_hug and slap
    assert picked_keys.issubset({"pair_hug", "slap"})
    assert len(picked_keys) >= 1


@pytest.mark.asyncio
async def test_random_meme_at_mentions_count_toward_member_capacity(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    rt.config_mgr.config.governance.meme_quota_limit = 50
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    _seed_members(rt, [("u001", "Alice"), ("u002", "Bob")])
    _install_bridge_capture(rt)

    for _ in range(10):
        ev = _make_event("/随机表情", at_ids=["u001", "u002"])
        res = await rt.router.handle_event(ev)
        assert res["handled"] is True
        tpl = rt.meme_service.get_template(res["meme_key"])
        assert tpl is not None
        assert rt.meme_service.template_member_capacity(tpl) >= 2


@pytest.mark.asyncio
async def test_random_meme_exceeding_max_capacity_returns_clear_hint(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    rt.config_mgr.config.governance.group_cooldown_seconds = 0
    _seed_members(rt, [("u001", "Alice"), ("u002", "Bob"), ("u003", "Carol")])
    sent_texts, _ = _install_bridge_capture(rt)

    ev = _make_event("/随机表情 u001 u002 u003")
    res = await rt.router.handle_event(ev)

    assert res["handled"] is True
    assert res["status"] == "no_matching_capacity"
    assert any("至少 3 人" in t and "最高支持 2 人" in t for t in sent_texts)


@pytest.mark.asyncio
async def test_random_meme_single_account_includes_name_slot_template_and_excludes_zero_capacity(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    _seed_members(rt, [("u001", "Alice")])

    cert_tpl = MemeTemplateInfo(
        key="certificate",
        keywords=["奖状"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=2,
        default_texts=["某人", "优秀奖"],
    )
    pure_quote_tpl = MemeTemplateInfo(
        key="pure_quote",
        keywords=["纯语录"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["默认文案"],
    )
    rt.meme_service._templates = {"certificate": cert_tpl, "pure_quote": pure_quote_tpl}

    assert rt.meme_service.template_member_capacity(cert_tpl) == 1
    assert rt.meme_service.template_member_capacity(pure_quote_tpl) == 0

    for _ in range(10):
        chosen = rt.meme_service.pick_random_template(chat_id="g_test", min_members=1)
        assert chosen is not None
        assert chosen.key == "certificate"

    seen: set[str] = set()
    for _ in range(20):
        chosen = rt.meme_service.pick_random_template(chat_id="g_test", min_members=0)
        assert chosen is not None
        seen.add(chosen.key)
    assert seen == {"certificate", "pure_quote"}


@pytest.mark.asyncio
async def test_random_meme_prefers_text_template_when_custom_text_supplied(isolated_runtime) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    _seed_members(rt, [("u001", "Alice"), ("u002", "Bob")])

    no_text_pair = MemeTemplateInfo(
        key="pair_silent",
        keywords=["双人无字"],
        min_images=2,
        max_images=2,
        min_texts=0,
        max_texts=0,
    )
    with_text_pair = MemeTemplateInfo(
        key="pair_caption",
        keywords=["双人有字"],
        min_images=2,
        max_images=2,
        min_texts=0,
        max_texts=1,
    )
    rt.meme_service._templates = {"pair_silent": no_text_pair, "pair_caption": with_text_pair}

    min_members, prefer_text = rt.meme_service.inspect_random_meme_inputs("u001 u002 哈哈")
    assert min_members == 2
    assert prefer_text is True

    for _ in range(10):
        chosen = rt.meme_service.pick_random_template(
            chat_id="g_text_pref",
            min_members=min_members,
            prefer_text=prefer_text,
        )
        assert chosen is not None
        assert chosen.key == "pair_caption"


@pytest.mark.asyncio
async def test_zero_image_name_slot_template_parses_account_and_renders_display_name(isolated_runtime, tmp_path) -> None:
    rt = isolated_runtime
    await rt.meme_service.refresh_templates()
    _seed_members(rt, [("u001", "Alice")])

    cert_tpl = MemeTemplateInfo(
        key="certificate",
        keywords=["奖状"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["某人"],
    )
    rt.meme_service._templates["certificate"] = cert_tpl

    parsed = rt.meme_service.parse_arguments(cert_tpl, "u001")
    assert parsed.accounts == ["u001"]
    assert parsed.texts == []

    captured: dict[str, object] = {}

    def fake_mock_render(tpl, image_payloads, texts, options):
        captured["image_count"] = len(image_payloads)
        captured["texts"] = list(texts)
        out = tmp_path / "cert_test.png"
        out.write_bytes(b"\x89PNG\r\n\x1a\n")
        return out

    orig_mock = rt.meme_service._render_mock_meme_sync
    rt.meme_service._render_mock_meme_sync = fake_mock_render  # type: ignore[method-assign]
    try:
        await rt.meme_service.render_meme("certificate", accounts=parsed.accounts, texts=parsed.texts, chat_id="g_cert")
    finally:
        rt.meme_service._render_mock_meme_sync = orig_mock  # type: ignore[method-assign]

    assert captured["image_count"] == 0
    assert captured["texts"] == ["Alice"]
