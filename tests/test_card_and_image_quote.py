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

