"""Tests for Scheme B adaptive dynamic compression, single-pass quote cards, and opaque volume optimization."""

from __future__ import annotations

import math

import pytest
from PIL import Image, ImageDraw

from bot_core.models import RecordModel


def _make_dense_text_image(w: int, h: int) -> Image.Image:
    """Create a realistic non-repeating high-detail screenshot pattern (varied lines & subtle bg gradient)."""
    img = Image.new("RGB", (w, h), (248, 249, 250))
    d = ImageDraw.Draw(img)
    for row_idx, y in enumerate(range(20, h - 20, 26)):
        bg = (250 - (row_idx % 7), 251 - (row_idx % 5), 253 - (row_idx % 9))
        d.rectangle((24, y, w - 24, y + 20), fill=bg, outline=(215, 220, 228))
        for col_idx, x in enumerate(range(32, w - 36, 11)):
            c = 20 + ((row_idx * 17 + col_idx * 13) % 55)
            shift = (row_idx + col_idx) % 4
            d.line((x, y + 3 + shift, x + 5, y + 15 - shift), fill=(c, c + 4, c + 10), width=2)
            d.line((x + 5, y + 4, x + 1, y + 14), fill=(c + 12, c + 10, c + 8), width=1)
    return img


def _make_flat_sticker(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h), (255, 250, 240))
    d = ImageDraw.Draw(img)
    d.ellipse((w // 4, h // 4, w * 3 // 4, h * 3 // 4), fill=(255, 210, 180), outline=(40, 40, 45), width=4)
    return img


def _make_rich_gradient(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            r = int(125 + 90 * math.sin(x / 120.0))
            g = int(140 + 80 * math.cos((x + y) / 160.0))
            b = int(170 + 70 * math.sin((y - x * 0.5) / 140.0))
            px[x, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
    return img


def test_dynamic_detail_score_distinguishes_text_vs_flat_and_tall_images(isolated_runtime):
    ms = isolated_runtime.media_store
    dense_792 = _make_dense_text_image(792, 992)
    tall_700 = _make_dense_text_image(700, 1680)
    flat_480 = _make_flat_sticker(480, 480)

    s_dense = ms.compute_detail_score(dense_792)
    s_tall = ms.compute_detail_score(tall_700)
    s_flat = ms.compute_detail_score(flat_480)

    assert s_dense >= 0.55
    assert s_tall >= 0.55
    assert s_flat <= 0.35


def test_dynamic_compression_preserves_tall_readability_and_optimizes_opaque_volume(isolated_runtime, tmp_path):
    rt = isolated_runtime
    ms = rt.media_store
    assert rt.config_mgr.config.media.outbound_compress_mode == "dynamic"

    # 1. Tall dense-text screenshot (700x1680) MUST NOT be crushed to <= 233px width like old 480x560
    tall_path = tmp_path / "tall_dense.png"
    _make_dense_text_image(700, 1680).save(tall_path, format="PNG")
    out_tall = ms.fit_outbound_image(tall_path)
    with Image.open(out_tall) as im:
        assert im.width >= 420, f"Expected readable width >= 420px, got {im.width}px"
        assert im.height <= 2200
    assert out_tall.stat().st_size <= tall_path.stat().st_size

    # 2. Large rich gradient 1024x1024 PNG should shrink drastically via JPEG optimization
    rich_path = tmp_path / "rich_1024.png"
    _make_rich_gradient(1024, 1024).save(rich_path, format="PNG")
    out_rich = ms.fit_outbound_image(rich_path)
    with Image.open(out_rich) as im:
        assert im.width < 600 and im.height < 600
    assert out_rich.suffix == ".jpg"
    assert out_rich.stat().st_size < rich_path.stat().st_size * 0.25

    # 3. Anti-bloat guard: ultra-tiny flat 400x260 PNG must never grow larger in bytes
    tiny_path = tmp_path / "tiny_flat.png"
    _make_flat_sticker(400, 260).save(tiny_path, format="PNG", optimize=True)
    out_tiny = ms.fit_outbound_image(tiny_path)
    assert out_tiny.stat().st_size <= tiny_path.stat().st_size

    # 4. Transparent PNG must remain PNG with alpha preserved
    alpha_path = tmp_path / "alpha_circle.png"
    a_img = Image.new("RGBA", (600, 600), (0, 0, 0, 0))
    ImageDraw.Draw(a_img).ellipse((60, 60, 540, 540), fill=(64, 178, 164, 255))
    a_img.save(alpha_path, format="PNG")
    out_alpha = ms.fit_outbound_image(alpha_path)
    assert out_alpha.suffix == ".png"
    with Image.open(out_alpha) as im:
        assert im.width < 600
        rgba = im.convert("RGBA")
        assert rgba.getpixel((0, 0))[3] == 0
        assert rgba.getpixel((im.width // 2, im.height // 2))[3] == 255


@pytest.mark.asyncio
async def test_quote_card_792x992_single_pass_dynamic_compression(isolated_runtime):
    rt = isolated_runtime
    src_path = rt.media_store.images_dir / "dense_792x992.png"
    _make_dense_text_image(792, 992).save(src_path, format="PNG")
    rec = RecordModel(
        seq=501,
        sender="hina0320",
        sender_name="冰川日菜",
        sent_at=1764587460000,
        kind="image",
        file_path="images/dense_792x992.png",
    )

    card_path = await rt.card_renderer.render_quote_card(rec, original_image=False, fit_outbound=True)
    with Image.open(card_path) as im:
        # Must stay significantly wider & sharper than the old 480x560 double-compressed card
        assert im.width > 500
        assert im.height > 580
        # Compare against unoptimized PNG of the same rendered card to confirm volume optimization
        from io import BytesIO
        buf = BytesIO()
        im.convert("RGB").save(buf, format="PNG", optimize=True)
        assert card_path.stat().st_size <= len(buf.getvalue())
