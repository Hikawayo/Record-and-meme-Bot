"""Tests for clean chat-bubble quote cards, normalized account display, and quoted image recovery."""

from __future__ import annotations

import pytest
from PIL import Image

from bot_core.models import BridgeEvent, EventReplyTo, EventSegment, EventSender, RecordModel
from tests.conftest import make_test_png


def test_identity_strips_leading_letter_before_digits_and_two_letter_prefix(isolated_runtime):
    rt = isolated_runtime
    assert rt.identity.normalize_stem("a0012345") == "0012345"
    assert rt.identity.normalize_stem("A30074828") == "30074828"
    assert rt.identity.normalize_stem("abc123456") == "bc123456"
    assert rt.identity.normalize_stem("bc123456") == "bc123456"


@pytest.mark.asyncio
async def test_image_quote_recovery_by_filename_and_placeholder_guard(isolated_runtime):
    rt = isolated_runtime
    await rt.start()
    try:
        # Stage an image into data/temp to mimic a Bridge-downloaded image
        src_img = rt.media_store.temp_dir / "AA11BB22-SAMPLE.png"
        src_img.write_bytes(make_test_png(320, 240, seed=15))

        # 1. Original image message arrives and is cached
        orig = BridgeEvent(
            event_id="e_img_1",
            timestamp=1700000100,
            chat_id="g1",
            message_id="orig_msg_1",
            sender=EventSender(user_id="abc123456", nickname="DemoUser"),
            segments=[EventSegment(type="image", file_path=str(src_img))],
        )
        await rt.router.handle_event(orig, source="simulator")

        # 2. Reply references it ONLY via placeholder text "[图片] AA11BB22-SAMPLE.png" with mismatched message_id
        reply_ok = BridgeEvent(
            event_id="e_rep_1",
            timestamp=1700000105,
            chat_id="g1",
            message_id="rep_msg_1",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="different_id_from_bridge",
                sender_id="abc123456",
                sender_nickname="DemoUser",
                text="[图片] AA11BB22-SAMPLE.png",
            ),
            segments=[EventSegment(type="text", text="记录这个")],
        )
        res_ok = await rt.router.handle_event(reply_ok, source="simulator")
        assert res_ok["status"] == "created"
        rec = rt.repo.get_record(res_ok["seq"])
        assert rec is not None
        assert rec.kind == "image"
        assert rec.file_path.startswith("images/")

        # Render quote card for the image record and ensure embedded image is drawn (height >= 240)
        card_path = await rt.card_renderer.render_quote_card(rec)
        with Image.open(card_path) as im:
            assert im.height >= 240

        # 3. Reply referencing an unresolvable "[图片] MISSING.png" must NOT be saved as a text quote
        before_total = rt.repo.get_stats()["total_records"]
        reply_missing = BridgeEvent(
            event_id="e_rep_2",
            timestamp=1700000110,
            chat_id="g1",
            message_id="rep_msg_2",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="unknown_old_msg",
                sender_id="abc123456",
                sender_nickname="DemoUser",
                text="[图片] MISSING-9999.png",
            ),
            segments=[EventSegment(type="text", text="记录这个")],
        )
        res_missing = await rt.router.handle_event(reply_missing, source="simulator")
        assert res_missing["status"] == "image_missing"
        assert rt.repo.get_stats()["total_records"] == before_total
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_media_store_bare_filename_relocation_and_clean_card_render(isolated_runtime):
    rt = isolated_runtime
    # Legacy DB record with bare filename stored inside data/images/
    bare_file = rt.media_store.images_dir / "BARE_LEGACY.png"
    bare_file.write_bytes(make_test_png(280, 220, seed=21))

    resolved = rt.media_store.resolve_path("BARE_LEGACY.png")
    assert resolved is not None and resolved.resolve() == bare_file.resolve()

    rec = RecordModel(
        seq=99,
        content="[图片] BARE_LEGACY.png",
        sender="a30074828",
        sender_name="测试群友",
        sent_at=1764587460000,
        kind="image",
        file_path="BARE_LEGACY.png",
    )
    card_path = await rt.card_renderer.render_quote_card(rec)
    with Image.open(card_path) as im:
        assert im.height >= 220


@pytest.mark.asyncio
async def test_card_independent_max_width_height_and_animated_gif_webp(isolated_runtime):
    from tests.conftest import make_test_gif

    rt = isolated_runtime
    rt.config_mgr.update(
        {"card_renderer": {"image_max_width": 250, "image_max_height": 260, "animated_format": "gif"}},
        backup=False,
    )

    # Tall narrow image (200x1000) must be constrained by image_max_height=260
    tall = rt.media_store.images_dir / "tall.png"
    tall.write_bytes(make_test_png(200, 1000, seed=31))
    rec_tall = RecordModel(
        seq=101, sender="a0012345", sender_name="测试", sent_at=1764587460000, kind="image", file_path="images/tall.png"
    )
    tall_card = await rt.card_renderer.render_quote_card(rec_tall)
    with Image.open(tall_card) as im:
        # Card height = top/bottom pad + header + bubble frame + scaled img (<= 260)
        assert im.height <= 360

    # Animated GIF -> stays animated in GIF mode
    anim = rt.media_store.images_dir / "anim.gif"
    anim.write_bytes(make_test_gif(160, 160))
    rec_anim = RecordModel(
        seq=102, sender="abc123456", sender_name="测试", sent_at=1764587460000, kind="image", file_path="images/anim.gif"
    )
    gif_card = await rt.card_renderer.render_quote_card(rec_anim)
    assert gif_card.suffix == ".gif"
    with Image.open(gif_card) as im:
        assert getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) >= 2

    # Animated GIF -> 24-bit TrueColor animated WebP when configured
    rt.config_mgr.update({"card_renderer": {"animated_format": "webp"}}, backup=False)
    webp_card = await rt.card_renderer.render_quote_card(rec_anim)
    assert webp_card.suffix == ".webp"
    with Image.open(webp_card) as im:
        assert getattr(im, "is_animated", False) and getattr(im, "n_frames", 1) >= 2


@pytest.mark.asyncio
async def test_outbound_whole_image_compression_and_exemptions(isolated_runtime):
    """Outbound max W/H compresses ENTIRE quote cards & memes while exempting /help and custom collections."""
    rt = isolated_runtime
    rt.config_mgr.update(
        {
            "media": {
                "outbound_compress_mode": "fixed",
                "outbound_max_width": 250,
                "outbound_max_height": 260,
                "exempt_custom_collections": True,
            },
            "card_renderer": {"image_max_width": 560, "image_max_height": 640},
        },
        backup=False,
    )
    await rt.start()
    try:
        # 1. Entire quote card (avatar + header + embedded 600x400 image) must fit inside <= 250x260
        img_file = rt.media_store.images_dir / "wide_shot.png"
        img_file.write_bytes(make_test_png(600, 400, seed=55))
        rec = rt.repo.create_record(
            sender="a0012345", sender_name="群友", kind="image", file_path="images/wide_shot.png"
        )
        await rt.simulator.send_virtual_message(sender_id="u002", text=f"/查询 {rec.seq}")
        bot_msgs = [m for m in rt.simulator.get_state()["messages"] if m["direction"] == "out" and m["kind"] == "image"]
        assert bot_msgs
        with Image.open(bot_msgs[-1]["file_path"]) as im:
            assert im.width <= 250 and im.height <= 260

        # 2. /help card MUST be exempt (stays full 760px width)
        await rt.simulator.send_virtual_message(sender_id="u002", text="/help")
        help_msgs = [m for m in rt.simulator.get_state()["messages"] if m["direction"] == "out" and m["kind"] == "image"]
        with Image.open(help_msgs[-1]["file_path"]) as im:
            assert im.width > 500

        # 3. Custom collection image is EXEMPT when exempt_custom_collections=True
        coll = rt.collection_service.create_collection(name="demo_hd", kind="custom")
        rel = await rt.media_store.save_collection_image(
            coll.id, raw_bytes=make_test_png(640, 480, seed=66), filename_hint="hd.png"
        )
        rt.repo.add_collection_item(coll_id=coll.id, seq=0, file_path=rel, kind="image")
        await rt.simulator.send_virtual_message(sender_id="u002", text="/随机图片")
        c_msgs = [m for m in rt.simulator.get_state()["messages"] if m["direction"] == "out" and m["kind"] == "image"]
        with Image.open(c_msgs[-1]["file_path"]) as im:
            assert im.width == 640 and im.height == 480

        # 4. Generated meme is compressed to <= 250x260
        await rt.simulator.send_virtual_message(sender_id="u002", text="/摸 u001")
        m_msgs = [m for m in rt.simulator.get_state()["messages"] if m["direction"] == "out" and m["kind"] == "image"]
        with Image.open(m_msgs[-1]["file_path"]) as im:
            assert im.width <= 250 and im.height <= 260
    finally:
        await rt.stop()


def test_loopback_auto_admin_vs_lan_guest(isolated_runtime):
    """127.0.0.1 direct requests auto-admin; LAN IPs (or proxied X-Forwarded-For) remain guest read-only."""
    from types import SimpleNamespace
    from bot_core.web_admin.auth import AuthManager

    auth = AuthManager(isolated_runtime.config_mgr)

    req_local = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={}, cookies={})
    req_ipv6_local = SimpleNamespace(client=SimpleNamespace(host="::1"), headers={}, cookies={})
    req_lan = SimpleNamespace(client=SimpleNamespace(host="192.168.1.88"), headers={}, cookies={})
    req_proxied = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "192.168.1.88"},
        cookies={},
    )

    assert auth.is_admin(req_local) is True
    assert auth.is_admin(req_ipv6_local) is True
    assert auth.is_admin(req_lan) is False
    assert auth.is_admin(req_proxied) is False


def test_outbound_compression_preserves_alpha_transparency_for_png_and_gif(isolated_runtime, tmp_path):
    """Transparent circular PNGs and animated GIFs must stay transparent (never black background) after outbound compression."""
    from PIL import Image, ImageDraw

    rt = isolated_runtime
    rt.config_mgr.config.media.outbound_compress_mode = "fixed"
    rt.config_mgr.config.media.outbound_max_width = 200
    rt.config_mgr.config.media.outbound_max_height = 200

    # 1. Static transparent circular PNG (400x400)
    png_path = tmp_path / "circle_static.png"
    img = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((40, 40, 360, 360), fill=(255, 100, 80, 255))
    img.save(png_path, format="PNG")

    out_png = rt.media_store.fit_outbound_image(png_path)
    with Image.open(out_png) as res:
        assert res.width == 200 and res.height == 200
        rgba = res.convert("RGBA")
        # Corner must remain fully transparent, center must remain opaque coral
        assert rgba.getpixel((0, 0))[3] == 0
        assert rgba.getpixel((100, 100))[3] == 255

    # 2. Animated transparent circular GIF (400x400, 3 frames)
    gif_path = tmp_path / "circle_anim.gif"
    gif_frames = []
    for color in ((255, 80, 80, 255), (80, 220, 120, 255), (80, 140, 255, 255)):
        fr = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
        ImageDraw.Draw(fr).ellipse((40, 40, 360, 360), fill=color)
        p = fr.quantize(colors=255, method=Image.Quantize.FASTOCTREE)
        mask = fr.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        p.paste(255, mask=mask)
        p.info["transparency"] = 255
        gif_frames.append(p)
    gif_frames[0].save(
        gif_path,
        format="GIF",
        save_all=True,
        append_images=gif_frames[1:],
        duration=80,
        loop=0,
        transparency=255,
        disposal=2,
    )

    out_gif = rt.media_store.fit_outbound_image(gif_path)
    with Image.open(out_gif) as res:
        assert getattr(res, "n_frames", 1) == 3
        assert res.width == 200 and res.height == 200
        for idx in range(3):
            res.seek(idx)
            rgba = res.convert("RGBA")
            # Corner outside circle MUST be transparent (alpha == 0), never opaque black
            assert rgba.getpixel((0, 0))[3] == 0
            # Center inside circle MUST be opaque
            assert rgba.getpixel((100, 100))[3] == 255
            # Palette entry at transparency index 255 MUST be white fallback (never black)
            if res.mode == "P":
                pal = res.getpalette()
                assert pal is not None and pal[255 * 3 : 255 * 3 + 3] == [255, 255, 255]


def test_strip_image_placeholders_variants():
    from bot_core.services.command_router import CommandRouter

    assert CommandRouter._strip_image_placeholders(
        "[图片] B1D35566-572B-4881-BA0F-ABA7D951C5C9.png"
    ) == ("", "B1D35566-572B-4881-BA0F-ABA7D951C5C9.png")

    assert CommandRouter._strip_image_placeholders(
        "给文字备注文字不亚于 [图片] B1D35566-572B-4881-BA0F-ABA7D951C5C9.png"
    ) == ("给文字备注文字不亚于", "B1D35566-572B-4881-BA0F-ABA7D951C5C9.png")

    assert CommandRouter._strip_image_placeholders(
        "[image] foo.webp 后面还有文字"
    ) == ("后面还有文字", "foo.webp")

    assert CommandRouter._strip_image_placeholders(
        "前文 [图片] a.png 中间 [img] C:\\tmp\\b.jpg 后文"
    ) == ("前文 中间 后文", "a.png")

    assert CommandRouter._strip_image_placeholders("普通文字内容") == ("普通文字内容", "")
    # User-typed text starting with [图片] must NOT be swallowed as a placeholder
    assert CommandRouter._strip_image_placeholders("[图片] 我觉得不行") == ("[图片] 我觉得不行", "")
    assert CommandRouter._strip_image_placeholders("[image] hello world") == ("[image] hello world", "")
    # Filenames with spaces or extensionless hex/UUID hashes still match the tightened fallback
    assert CommandRouter._strip_image_placeholders("[图片] my photo 1.png") == ("", "my photo 1.png")
    assert CommandRouter._strip_image_placeholders(
        "[图片] B1D35566-572B-4881-BA0F-ABA7D951C5C9"
    ) == ("", "B1D35566-572B-4881-BA0F-ABA7D951C5C9")


@pytest.mark.asyncio
async def test_mixed_text_and_image_quote_strips_placeholder_and_recovers_image(isolated_runtime):
    rt = isolated_runtime
    await rt.start()
    try:
        src_img = rt.media_store.temp_dir / "B1D35566-572B-4881-BA0F-ABA7D951C5C9.png"
        src_img.write_bytes(make_test_png(300, 220, seed=77))

        # Original mixed text + image message arrives and is indexed in _recent_images_by_name
        orig = BridgeEvent(
            event_id="e_mixed_1",
            timestamp=1700000200,
            chat_id="g1",
            message_id="orig_mixed_1",
            sender=EventSender(user_id="abc123456", nickname="DemoUser"),
            segments=[
                EventSegment(type="text", text="给文字备注文字不亚于"),
                EventSegment(type="image", file_path=str(src_img)),
            ],
        )
        await rt.router.handle_event(orig, source="simulator")

        # Reply references it with mismatched message_id and trailing "[图片] xxx.png" placeholder
        reply_mixed = BridgeEvent(
            event_id="e_mixed_rep_1",
            timestamp=1700000205,
            chat_id="g1",
            message_id="rep_mixed_1",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="mismatched_bridge_id",
                sender_id="abc123456",
                sender_nickname="DemoUser",
                text="给文字备注文字不亚于 [图片] B1D35566-572B-4881-BA0F-ABA7D951C5C9.png",
            ),
            segments=[EventSegment(type="text", text="记录这个")],
        )
        res = await rt.router.handle_event(reply_mixed, source="simulator")
        assert res["status"] == "created"
        rec = rt.repo.get_record(res["seq"])
        assert rec is not None
        assert rec.kind == "image"
        assert rec.file_path.startswith("images/")
        assert rec.content == "给文字备注文字不亚于"
        assert "[图片]" not in rec.content
        assert "B1D35566-572B-4881-BA0F-ABA7D951C5C9.png" not in rec.content
    finally:
        await rt.stop()


@pytest.mark.asyncio
async def test_manual_bracket_text_not_swallowed_and_missing_image_card_fallback(isolated_runtime, monkeypatch):
    rt = isolated_runtime
    await rt.start()
    try:
        # 1. User manually types "[图片] 我觉得不行" -> must record as normal text, not image_missing
        ev = BridgeEvent(
            event_id="e_manual_1",
            timestamp=1700000300,
            chat_id="g1",
            message_id="rep_manual_1",
            sender=EventSender(user_id="u002", nickname="Bob"),
            reply_to=EventReplyTo(
                message_id="orig_manual_1",
                sender_id="abc123456",
                sender_nickname="DemoUser",
                text="[图片] 我觉得不行",
            ),
            segments=[EventSegment(type="text", text="记录这个")],
        )
        res = await rt.router.handle_event(ev, source="simulator")
        assert res["status"] == "created"
        rec = rt.repo.get_record(res["seq"])
        assert rec is not None
        assert rec.kind == "text"
        assert rec.content == "[图片] 我觉得不行"

        # 2. Missing image file with empty content falls back to "[图片]" instead of "(空内容)"
        captured: list[str] = []
        orig_wrap = rt.card_renderer._wrap_text

        def _spy_wrap(draw, text, font, max_w):
            captured.append(text)
            return orig_wrap(draw, text, font, max_w)

        monkeypatch.setattr(rt.card_renderer, "_wrap_text", _spy_wrap)
        missing_rec = RecordModel(
            seq=999,
            content="",
            sender="abc123456",
            sender_name="DemoUser",
            sent_at=1764587460000,
            kind="image",
            file_path="images/does_not_exist.png",
        )
        card_path = await rt.card_renderer.render_quote_card(missing_rec)
        assert card_path.exists()
        assert captured == ["[图片]"]
    finally:
        await rt.stop()
