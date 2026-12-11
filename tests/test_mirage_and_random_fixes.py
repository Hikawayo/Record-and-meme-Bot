from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from PIL import Image

from bot_core.services.meme_service import MemeTemplateInfo


def _inject_png_gamma(png_bytes: bytes, gamma: float) -> bytes:
    """Insert a valid PNG gAMA chunk right after IHDR."""
    sig = png_bytes[:8]
    ihdr_len = struct.unpack(">I", png_bytes[8:12])[0]
    ihdr_end = 8 + 4 + 4 + ihdr_len + 4
    gamma_val = int(round(gamma * 100000))
    chunk_data = struct.pack(">I", gamma_val)
    chunk_type = b"gAMA"
    crc = zlib.crc32(chunk_type + chunk_data) & 0xFFFFFFFF
    gama_chunk = struct.pack(">I", len(chunk_data)) + chunk_type + chunk_data + struct.pack(">I", crc)
    return sig + png_bytes[8:ihdr_end] + gama_chunk + png_bytes[ihdr_end:]


def test_mirage_tank_exempted_while_normal_images_still_compressed(isolated_runtime, tmp_path: Path) -> None:
    rt = isolated_runtime
    rt.config_mgr.config.media.outbound_compress_mode = "fixed"
    rt.config_mgr.config.media.outbound_max_width = 320
    rt.config_mgr.config.media.outbound_max_height = 360
    rt.config_mgr.config.media.preserve_mirage_tank = True

    # 1. Normal opaque large PNG -> MUST be compressed to <= 320x360
    opaque_path = tmp_path / "normal_opaque.png"
    Image.new("RGB", (800, 800), (120, 180, 210)).save(opaque_path, format="PNG")
    out_opaque = rt.media_store.fit_outbound_image(opaque_path)
    assert out_opaque != opaque_path.resolve()
    with Image.open(out_opaque) as im:
        assert im.width <= 320 and im.height <= 360

    # 2. Normal transparent cutout sticker (only 0 and 255 alpha) -> MUST still be compressed
    sticker_path = tmp_path / "normal_sticker.png"
    sticker = Image.new("RGBA", (800, 800), (0, 0, 0, 0))
    for y in range(200, 600):
        for x in range(200, 600):
            sticker.putpixel((x, y), (255, 100, 100, 255))
    sticker.save(sticker_path, format="PNG")
    out_sticker = rt.media_store.fit_outbound_image(sticker_path)
    assert out_sticker != sticker_path.resolve()
    with Image.open(out_sticker) as im:
        assert im.width <= 320 and im.height <= 360

    # 3. Semi-transparent RGBA Mirage Tank -> MUST be exempted (original file returned untouched)
    mirage_path = tmp_path / "mirage_semi.png"
    mirage = Image.new("RGBA", (800, 800), (180, 180, 180, 128))
    mirage.save(mirage_path, format="PNG")
    out_mirage = rt.media_store.fit_outbound_image(mirage_path)
    assert out_mirage == mirage_path.resolve()

    # 4. Checkerboard binary-alpha Mirage Tank -> MUST be exempted
    checker_path = tmp_path / "mirage_checker.png"
    checker = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    px = checker.load()
    for y in range(600):
        for x in range(600):
            px[x, y] = (240, 240, 240, 255) if ((x + y) % 2 == 0) else (0, 0, 0, 0)
    checker.save(checker_path, format="PNG")
    out_checker = rt.media_store.fit_outbound_image(checker_path)
    assert out_checker == checker_path.resolve()

    # 5. Extreme PNG gAMA chunk Mirage Tank -> MUST be exempted
    gama_base = tmp_path / "gama_base.png"
    Image.new("RGB", (700, 700), (90, 90, 90)).save(gama_base, format="PNG")
    gama_path = tmp_path / "mirage_gama.png"
    gama_path.write_bytes(_inject_png_gamma(gama_base.read_bytes(), 0.02))
    out_gama = rt.media_store.fit_outbound_image(gama_path)
    assert out_gama == gama_path.resolve()


@pytest.mark.asyncio
async def test_rs_meme_code_560_text_too_long_truncates_and_retries(isolated_runtime) -> None:
    rt = isolated_runtime
    tpl = MemeTemplateInfo(
        key="tight_box",
        keywords=["测试超长"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["默认"],
    )
    seen_texts: list[list[str]] = []
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"fake_png_payload"

    async def fake_post(self_client, url: str, **kwargs):
        if url.endswith("/memes/tight_box"):
            texts = list((kwargs.get("json") or {}).get("texts") or [])
            seen_texts.append(texts)
            if texts and len(texts[0]) > 10:
                payload = {
                    "code": 560,
                    "message": f"Text is too long: {texts[0]}",
                    "data": {"text": texts[0]},
                }
                return httpx.Response(500, text=json.dumps(payload, ensure_ascii=False))
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        raise AssertionError(f"Unexpected POST url: {url}")

    with patch.object(httpx.AsyncClient, "post", new=fake_post):
        out = await rt.meme_service._render_rs_meme(
            tpl,
            image_payloads=[],
            texts=["这是一段非常非常长会触发560报错的测试语录文本"],
            options={},
        )

    assert out.exists()
    assert out.read_bytes() == png_bytes
    assert len(seen_texts) >= 2
    assert len(seen_texts[-1][0]) <= 10
    assert seen_texts[-1][0].endswith("…")


@pytest.mark.asyncio
async def test_day_based_anti_repeat_and_query_random_and_autofill(isolated_runtime) -> None:
    rt = isolated_runtime
    rt.config_mgr.config.commands.random_avoid_recent_days = 3.0
    rt.config_mgr.config.commands.random_avoid_recent_window = 10

    # 1. Verify day-based cooldown in pick_weighted_candidate
    candidates = [("record", str(i)) for i in range(1, 6)]
    t0 = 1_700_000_000.0
    drawn_day0: list[tuple[str, str]] = []
    # Even with avoid_recent=1 (tiny count window), avoid_recent_days=3.0 prevents any repeat within 3 days
    for step in range(5):
        picked = rt.repo.pick_weighted_candidate(
            candidates,
            chat_id="g_days",
            avoid_recent=1,
            avoid_recent_days=3.0,
            now_ts=t0 + step * 60.0,
        )
        assert picked is not None
        drawn_day0.append(picked)
    assert len(set(drawn_day0)) == 5

    # 6th draw within 3 days falls back gracefully to oldest-drawn item rather than failing
    picked_6 = rt.repo.pick_weighted_candidate(
        candidates,
        chat_id="g_days",
        avoid_recent=4,
        avoid_recent_days=3.0,
        now_ts=t0 + 600.0,
    )
    assert picked_6 == drawn_day0[0]

    # 2. Seed 4 quotes for one member and test `/查询 <群友>` cycles randomly without repeating recent
    seqs = []
    for idx in range(4):
        rec = rt.repo.create_record(
            content=f"测试语录第{idx + 1}条",
            sender="u100",
            sender_name="阿明",
            recorder="admin001",
            recorder_name="管理员",
            kind="text",
        )
        seqs.append(rec.seq)
    rt.identity.rebuild_index()

    await rt.start()
    try:
        queried_seqs: list[int] = []
        for _ in range(4):
            res = await rt.simulator.send_virtual_message(
                sender_id="u200",
                sender_name="路人",
                text="/查询 阿明",
            )
            queried_seqs.append(int(res["dispatch"]["seq"]))
    finally:
        await rt.stop()
    assert set(queried_seqs) == set(seqs), f"Expected all 4 quotes without repeat, got {queried_seqs}"

    # 3. Autofill quote text for memes uses anti-repeat draw_history (no repeat across 4 draws)
    tpl = MemeTemplateInfo(
        key="quote_fill_test",
        keywords=["填词"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["默认"],
    )
    filled_texts = []
    for _ in range(4):
        texts = rt.meme_service.autofill_missing_texts(tpl, [], ["u100"], chat_id="g_autofill")
        assert len(texts) == 1
        filled_texts.append(texts[0])
    assert len(set(filled_texts)) == 4, f"Expected 4 distinct autofilled quotes, got {filled_texts}"


def test_miragetank_rs_rgb_checkerboard_high_contrast_detected(isolated_runtime, tmp_path: Path) -> None:
    """Reproduce meme-emoji miragetank.rs on white-bg B&W inputs where alpha semi_ratio == 0."""
    rt = isolated_runtime
    rt.config_mgr.config.media.outbound_compress_mode = "fixed"
    rt.config_mgr.config.media.outbound_max_width = 320
    rt.config_mgr.config.media.outbound_max_height = 360
    rt.config_mgr.config.media.preserve_mirage_tank = True

    out = Image.new("RGBA", (500, 500))
    px = out.load()
    for y in range(500):
        for x in range(500):
            inside = 150 <= x < 350 and 150 <= y < 350
            if (x + y) % 2 == 0:
                px[x, y] = (255, 255, 255, 255 if inside else 0)
            else:
                px[x, y] = (0, 0, 0, 255 if inside else 0)
    mirage_rs_path = tmp_path / "miragetank_rs_bw.png"
    out.save(mirage_rs_path, format="PNG")
    assert rt.media_store.fit_outbound_image(mirage_rs_path) == mirage_rs_path.resolve()


@pytest.mark.asyncio
async def test_multi_image_and_multi_text_universal_autofill(isolated_runtime) -> None:
    rt = isolated_runtime
    # Seed 3 distinct members and 3 distinct quotes
    rt.repo.create_record(content="语录甲", sender="u101", sender_name="成员甲", recorder="admin001", kind="text")
    rt.repo.create_record(content="语录乙", sender="u102", sender_name="成员乙", recorder="admin001", kind="text")
    rt.repo.create_record(content="语录丙", sender="u103", sender_name="成员丙", recorder="admin001", kind="text")
    rt.identity.rebuild_index()

    tpl_dual = MemeTemplateInfo(
        key="miragetank",
        keywords=["幻影坦克"],
        min_images=2,
        max_images=2,
        min_texts=0,
        max_texts=0,
        is_mock=True,
    )
    rt.meme_service._templates["miragetank"] = tpl_dual

    captured_names: list[list[str]] = []
    orig_mock = rt.meme_service._render_mock_meme_sync

    def spy_mock(tpl, image_payloads, texts, options):
        captured_names.append([name for name, _ in image_payloads])
        return orig_mock(tpl, image_payloads, texts, options)

    with patch.object(rt.meme_service, "_render_mock_meme_sync", side_effect=spy_mock):
        # 1. No args -> slot 1 = fallback_sender (成员甲), slot 2 = random distinct member (!= 成员甲)
        await rt.meme_service.render_meme("miragetank", accounts=[], fallback_sender="u101", chat_id="g_dual")
        assert len(captured_names[-1]) == 2
        assert captured_names[-1][0] == "成员甲"
        assert captured_names[-1][1] != "成员甲"

        # 2. Explicit 2 accounts -> exact order [成员乙, 成员丙]
        await rt.meme_service.render_meme(
            "miragetank",
            accounts=["u102", "u103"],
            fallback_sender="u101",
            chat_id="g_dual",
        )
        assert captured_names[-1] == ["成员乙", "成员丙"]

    # 3. Multi-text template (min_texts=3) fills 3 distinct quotes without repeating within the same meme
    tpl_multi_text = MemeTemplateInfo(
        key="three_lines",
        keywords=["三连"],
        min_images=0,
        max_images=0,
        min_texts=3,
        max_texts=3,
        default_texts=["默认1", "默认2", "默认3"],
    )
    filled = rt.meme_service.autofill_missing_texts(tpl_multi_text, [], ["u101"], chat_id="g_multi_text")
    assert len(filled) == 3
    assert len(set(filled)) == 3
    assert set(filled) == {"语录甲", "语录乙", "语录丙"}


def test_optional_text_preserves_engine_name_and_name_slots_use_member_name(isolated_runtime):
    """min_texts=0 templates must not be force-filled with quotes, and known name slots must use member display name."""
    rt = isolated_runtime
    rt.repo.create_record(content="语录一", sender="u201", sender_name="成员甲", group_id="g_name", kind="text")
    rt.repo.create_record(content="语录二", sender="u202", sender_name="成员乙", group_id="g_name", kind="text")
    rt.identity.rebuild_index()

    # 1. Optional-text template with default_texts (min_texts=0, max_texts=1) stays empty so engine uses images[0].name / default
    tpl_opt = MemeTemplateInfo(
        key="police",
        keywords=["出警"],
        min_images=1,
        max_images=1,
        min_texts=0,
        max_texts=1,
        default_texts=["平安名すみれ"],
    )
    assert rt.meme_service.autofill_missing_texts(tpl_opt, [], ["u201"], chat_id="g_name") == []

    # 2. certificate (min_texts=3): slot 0 is member display name, slots 1..2 are distinct quotes
    tpl_cert = MemeTemplateInfo(
        key="certificate",
        keywords=["奖状", "证书"],
        min_images=0,
        max_images=0,
        min_texts=3,
        max_texts=4,
        default_texts=["小王", "优秀学生", "一年一班"],
    )
    cert_texts = rt.meme_service.autofill_missing_texts(tpl_cert, [], ["u201"], chat_id="g_name")
    assert len(cert_texts) == 3
    assert cert_texts[0] == "成员甲"
    assert set(cert_texts[1:]) == {"语录一", "语录二"}

    # 3. admission_letter (min_texts=1): slot 0 is member display name
    tpl_adm = MemeTemplateInfo(
        key="admission_letter",
        keywords=["录取通知书"],
        min_images=0,
        max_images=0,
        min_texts=1,
        max_texts=1,
        default_texts=["KaedeharaLu"],
    )
    assert rt.meme_service.autofill_missing_texts(tpl_adm, [], ["u202"], chat_id="g_name") == ["成员乙"]
