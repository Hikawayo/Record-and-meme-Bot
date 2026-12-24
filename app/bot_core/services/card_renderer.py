"""Quote card & help card renderer with clean minimalist chat-bubble styling, animated GIF/WebP support, and single-concurrency lock."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageSequence

from bot_core.config import ConfigManager
from bot_core.models import RecordModel
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore

logger = logging.getLogger(__name__)

# Minimalist native desktop chat palette for quote cards (independent of Web Admin Ceramic UI)
CHAT_BG = (242, 242, 242, 255)
BUBBLE_BG = (255, 255, 255, 255)
BUBBLE_BORDER = (232, 232, 232, 255)
TEXT_PRIMARY = (26, 26, 26, 255)
TEXT_META = (112, 112, 112, 255)
HELP_ACCENT = (54, 118, 168, 255)
HELP_CHIP_BG = (235, 242, 248, 255)

AVATAR_PALETTE = [
    (74, 144, 226),
    (80, 178, 138),
    (224, 136, 68),
    (168, 110, 196),
    (218, 98, 126),
    (96, 132, 168),
]

CANDIDATE_FONTS = [
    # Windows CJK fonts
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    # Linux CJK fonts
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    # macOS CJK fonts
    "/System/Library/Fonts/PingFang.ttc",
]


class CardRenderer:
    """Renders minimalist chat-bubble quote cards (text / image / animated GIF) and /help cards under a single-concurrency lock."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        identity: IdentityService,
        media_store: MediaStore,
    ) -> None:
        self.config_mgr = config_mgr
        self.identity = identity
        self.media_store = media_store
        self._render_lock = asyncio.Lock()

    def _resolve_font_path(self) -> str | None:
        custom = self.config_mgr.config.card_renderer.font_path.strip()
        if custom and Path(custom).exists():
            return custom
        for candidate in CANDIDATE_FONTS:
            if Path(candidate).exists():
                return candidate
        return None

    def _load_font(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        fp = self._resolve_font_path()
        if fp:
            try:
                return ImageFont.truetype(fp, size=size)
            except Exception:
                pass
        return ImageFont.load_default()

    @staticmethod
    def _format_sent_at(sent_at_ms: int, fallback: str = "") -> str:
        if sent_at_ms and sent_at_ms > 0:
            sec = sent_at_ms / 1000.0 if sent_at_ms >= 10_000_000_000 else float(sent_at_ms)
            try:
                return datetime.fromtimestamp(sec).strftime("%Y-%m-%d %H:%M")
            except (OSError, ValueError):
                pass
        if fallback:
            return fallback[:16]
        return ""

    def _format_display_account(self, raw_account: str) -> str:
        """Apply configured identity.rules stem extraction without adding any '@' symbol."""
        raw = (raw_account or "").strip()
        if not raw:
            return ""
        stem = self.identity.normalize_stem(raw)
        return stem or self.identity.resolve_canonical(raw) or raw

    def _make_rounded_avatar(self, account: str, sender_name: str, size: int) -> Image.Image:
        img = self.identity.load_avatar_image(account, size=size)
        if img is None:
            seed = int(hashlib.md5((account or sender_name or "user").encode()).hexdigest()[:8], 16)
            color = AVATAR_PALETTE[seed % len(AVATAR_PALETTE)]
            img = Image.new("RGBA", (size, size), (*color, 255))
            draw = ImageDraw.Draw(img)
            initial = (sender_name or account or "?").strip()[:1].upper()
            font = self._load_font(int(size * 0.46))
            bbox = draw.textbbox((0, 0), initial, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.text(((size - tw) / 2, (size - th) / 2 - bbox[1]), initial, fill=(255, 255, 255, 255), font=font)

        # Clean square-rounded avatar like desktop chat apps
        mask = Image.new("L", (size, size), 0)
        mdraw = ImageDraw.Draw(mask)
        radius = max(8, int(size * 0.16))
        mdraw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
        out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        out.paste(img, (0, 0), mask)
        return out

    @staticmethod
    def _wrap_text(
        draw: ImageDraw.ImageDraw,
        text: str,
        font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
        max_width: int,
    ) -> list[str]:
        lines: list[str] = []
        for para in (text or "").splitlines() or [""]:
            if not para:
                lines.append("")
                continue
            cur = ""
            for ch in para:
                trial = cur + ch
                bbox = draw.textbbox((0, 0), trial, font=font)
                if (bbox[2] - bbox[0]) <= max_width or not cur:
                    cur = trial
                else:
                    lines.append(cur)
                    cur = ch
            if cur:
                lines.append(cur)
        return lines or [""]

    async def render_quote_card(
        self,
        record: RecordModel,
        *,
        original_image: bool = False,
        fit_outbound: bool = False,
    ) -> Path:
        """Render a clean chat-bubble quote card under single-concurrency lock."""
        async with self._render_lock:
            return await asyncio.to_thread(self._render_quote_card_sync, record, original_image, fit_outbound)

    def _render_quote_card_sync(
        self,
        record: RecordModel,
        original_image: bool = False,
        fit_outbound: bool = False,
    ) -> Path:
        cfg = self.config_mgr.config.card_renderer
        avatar_size = min(64, max(48, cfg.avatar_size))
        pad_x = 18
        pad_y = 16
        gap = 14
        bubble_pad_x = 18
        bubble_pad_y = 14

        font_header = self._load_font(16)
        font_body = self._load_font(22)

        display_name = record.sender_name or self.identity.get_display_name(record.sender) or record.sender or "匿名成员"
        display_acct = self._format_display_account(record.sender)
        time_str = self._format_sent_at(record.sent_at, record.created_at)

        # Single clean header line: "姓名 账号 YYYY-MM-DD HH:MM"
        header_parts = [p for p in (display_name, display_acct, time_str) if p]
        header_line = " ".join(header_parts)

        probe_img = Image.new("RGBA", (10, 10))
        probe_draw = ImageDraw.Draw(probe_img)
        h_bbox = probe_draw.textbbox((0, 0), header_line, font=font_header)
        header_w = h_bbox[2] - h_bbox[0]
        header_h = max(22, (h_bbox[3] - h_bbox[1]) + 4)

        max_content_w = max(260, cfg.max_width - pad_x * 2 - avatar_size - gap - bubble_pad_x * 2)

        # Resolve embedded image whenever kind=='image' OR file_path is non-empty
        embedded_path = None
        if record.kind == "image" or record.file_path:
            embedded_path = self.media_store.resolve_path(record.file_path)
            if embedded_path is None and record.kind == "image":
                logger.warning("Quote card #%s image file not found: %r", record.seq, record.file_path)

        embedded_img: Image.Image | None = None
        is_animated = False
        frames: list[Image.Image] = []
        durations: list[int] = []

        if embedded_path and embedded_path.exists():
            try:
                raw_img = Image.open(embedded_path)
                is_animated = getattr(raw_img, "is_animated", False) and getattr(raw_img, "n_frames", 1) > 1
                if is_animated:
                    n_frames = getattr(raw_img, "n_frames", 1)
                    max_frames = max(2, cfg.max_animated_frames)
                    step = max(1, n_frames // max_frames)
                    for idx in range(0, n_frames, step):
                        raw_img.seek(idx)
                        fr = raw_img.convert("RGBA").copy()
                        dur = int(raw_img.info.get("duration") or 80) * step
                        frames.append(fr)
                        durations.append(max(30, dur))
                    embedded_img = frames[0]
                else:
                    embedded_img = ImageOps.exif_transpose(raw_img.convert("RGBA"))
                raw_img.close()
            except Exception:
                logger.exception("Failed to open image for quote card #%s: %s", record.seq, embedded_path)
                embedded_img = None

        text_lines: list[str] = []
        line_h = 31
        img_target_w = 0
        img_target_h = 0

        media_cfg = self.config_mgr.config.media
        use_dynamic_single_pass = (
            fit_outbound and not original_image and media_cfg.outbound_compress_mode == "dynamic"
        )
        embedded_detail_score = 0.5

        if embedded_img is not None:
            ew, eh = embedded_img.size
            if use_dynamic_single_pass:
                embedded_detail_score = self.media_store.compute_detail_score(embedded_img)
                img_target_w, img_target_h, _ = self.media_store.compute_dynamic_target_size(
                    ew, eh, embedded_detail_score
                )
            else:
                max_img_w = max(80, cfg.image_max_width) if not original_image else min(960, max(cfg.image_max_width, ew))
                max_img_h = max(80, cfg.image_max_height) if not original_image else min(960, max(cfg.image_max_height, eh))
                scale = min(1.0, max_img_w / max(1, ew), max_img_h / max(1, eh))
                img_target_w = max(1, int(ew * scale))
                img_target_h = max(1, int(eh * scale))
            # Image & GIF messages sit directly below the header without a speech bubble box
            bubble_w = img_target_w
            bubble_h = img_target_h
        else:
            content_text = record.content or ("[图片]" if record.kind == "image" else "(空内容)")
            text_lines = self._wrap_text(probe_draw, content_text, font_body, max_content_w)
            widest_line = max(
                (probe_draw.textbbox((0, 0), ln, font=font_body)[2] for ln in text_lines),
                default=80,
            )
            bubble_w = min(max_content_w + bubble_pad_x * 2, widest_line + bubble_pad_x * 2 + 4)
            bubble_h = max(line_h, len(text_lines) * line_h) + bubble_pad_y * 2

        right_col_w = max(header_w + 8, bubble_w)
        canvas_w = pad_x * 2 + avatar_size + gap + right_col_w
        header_gap = 8
        canvas_h = pad_y * 2 + max(avatar_size, header_h + header_gap + bubble_h)

        def _build_base_canvas() -> Image.Image:
            canvas = Image.new("RGBA", (canvas_w, canvas_h), CHAT_BG)
            draw = ImageDraw.Draw(canvas)

            # Avatar on top-left
            avatar = self._make_rounded_avatar(record.sender, display_name, avatar_size)
            canvas.paste(avatar, (pad_x, pad_y), avatar)

            # Single-line metadata header: "Name Account YYYY-MM-DD HH:MM"
            rx = pad_x + avatar_size + gap
            draw.text((rx, pad_y), header_line, fill=TEXT_META, font=font_header)

            # Only pure-text quotes get a white speech bubble; image/GIF quotes sit directly on the chat canvas
            if embedded_img is None:
                bub_x1 = rx
                bub_y1 = pad_y + header_h + header_gap
                bub_x2 = rx + bubble_w
                bub_y2 = bub_y1 + bubble_h
                draw.rounded_rectangle(
                    (bub_x1, bub_y1, bub_x2, bub_y2),
                    radius=8,
                    fill=BUBBLE_BG,
                    outline=BUBBLE_BORDER,
                    width=1,
                )
                ty = bub_y1 + bubble_pad_y
                for ln in text_lines:
                    draw.text((bub_x1 + bubble_pad_x, ty), ln, fill=TEXT_PRIMARY, font=font_body)
                    ty += line_h

            return canvas

        base_canvas = _build_base_canvas()
        rx = pad_x + avatar_size + gap
        img_x = rx
        img_y = pad_y + header_h + header_gap

        def _make_media_mask(tw: int, th: int, radius: int = 6) -> Image.Image:
            mask = Image.new("L", (tw, th), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, tw - 1, th - 1), radius=radius, fill=255)
            return mask

        def _resize_crisp(src: Image.Image, tw: int, th: int) -> Image.Image:
            return src.resize((tw, th), Image.Resampling.LANCZOS)

        if is_animated and frames:
            media_mask = _make_media_mask(img_target_w, img_target_h)
            # Determine optional single-pass outbound dimensions so animated cards are never quantized twice
            out_w, out_h = canvas_w, canvas_h
            out_scale = 1.0
            if fit_outbound and not original_image and not use_dynamic_single_pass:
                max_ow = int(media_cfg.outbound_max_width or 0)
                max_oh = int(media_cfg.outbound_max_height or 0)
                sw = (max_ow / canvas_w) if (max_ow > 0 and canvas_w > max_ow) else 1.0
                sh = (max_oh / canvas_h) if (max_oh > 0 and canvas_h > max_oh) else 1.0
                out_scale = min(sw, sh)
                if out_scale < 1.0:
                    out_w = max(1, int(round(canvas_w * out_scale)))
                    out_h = max(1, int(round(canvas_h * out_scale)))

            comp_frames: list[Image.Image] = []
            for fr in frames:
                scaled = _resize_crisp(fr, img_target_w, img_target_h)
                comp = base_canvas.copy()
                # Combine image alpha with subtle rounded-corner mask
                alpha = scaled.getchannel("A")
                combined_mask = Image.composite(alpha, Image.new("L", (img_target_w, img_target_h), 0), media_mask)
                comp.paste(scaled, (img_x, img_y), combined_mask)
                rgb = comp.convert("RGB")
                if out_scale < 1.0:
                    rgb = rgb.resize((out_w, out_h), Image.Resampling.LANCZOS)
                comp_frames.append(rgb)

            if cfg.animated_format == "webp":
                # 24-bit TrueColor animated WebP: zero 256-color palette banding
                out_path = self.media_store.make_temp_output_path("card_anim", ".webp")
                comp_frames[0].save(
                    out_path,
                    format="WEBP",
                    save_all=True,
                    append_images=comp_frames[1:],
                    duration=durations,
                    loop=0,
                    quality=88,
                    method=4,
                )
                return out_path

            # High-fidelity GIF: per-frame Octree 256-color quantization with Floyd-Steinberg dithering
            # preserves vivid colors instead of muddy single-palette median-cut discoloration
            gif_frames = [
                f.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.FLOYDSTEINBERG)
                for f in comp_frames
            ]
            out_path = self.media_store.make_temp_output_path("card_anim", ".gif")
            gif_frames[0].save(
                out_path,
                format="GIF",
                save_all=True,
                append_images=gif_frames[1:],
                duration=durations,
                loop=0,
                disposal=2,
                optimize=False,
            )
            return out_path

        if embedded_img is not None:
            media_mask = _make_media_mask(img_target_w, img_target_h)
            scaled = _resize_crisp(embedded_img, img_target_w, img_target_h)
            alpha = scaled.getchannel("A")
            combined_mask = Image.composite(alpha, Image.new("L", (img_target_w, img_target_h), 0), media_mask)
            base_canvas.paste(scaled, (img_x, img_y), combined_mask)

        if use_dynamic_single_pass:
            # Quote cards always contain crisp header/text; ensure >= 0.50 detail_score for 4:4:4 JPEG clarity
            raw_bytes, ext = self.media_store.encode_best_opaque_bytes(
                base_canvas, detail_score=max(embedded_detail_score, 0.50)
            )
            out_path = self.media_store.make_temp_output_path("card", ext)
            out_path.write_bytes(raw_bytes)
            return out_path

        out_path = self.media_store.make_temp_output_path("card", ".png")
        base_canvas.convert("RGB").save(out_path, format="PNG")
        return out_path

    async def render_help_card(self) -> Path:
        async with self._render_lock:
            return await asyncio.to_thread(self._render_help_card_sync)

    def _render_help_card_sync(self) -> Path:
        cmds = self.config_mgr.config.commands
        prefix = cmds.prefixes[0] if cmds.prefixes else "/"
        synonyms = " / ".join(cmds.record_synonyms[:4])
        custom_aliases = " / ".join(f"{prefix}{a}" for a in cmds.custom_pool_aliases[:4])

        rows = [
            ("引用记录", f"引用消息 + {synonyms} [备注]（可加「{cmds.pure_image_keyword}」）"),
            ("修改备注", f"{prefix}备注 <序号> <关键词1|关键词2>（覆盖更新，也可引用发送）"),
            ("查询语录", f"{prefix}查询 <序号/关键词/昵称> [带头] [原图]"),
            ("随机语录", f"{prefix}随机  |  {prefix}随机 <合集/成员/关键词>  |  {prefix}今日一典"),
            ("随机合集图", f"{custom_aliases}（仅抽 custom 合集）"),
            ("添加合集", f"引用消息 + {prefix}添加合集 <名称或账号>"),
            ("排行榜", f"{prefix}排行榜 [图片] [条数]"),
            ("生成表情", f"{prefix}<表情词> [#序号] [账号...] [文字]  或  {prefix}表情 <词>"),
            ("随机/列表", f"{prefix}随机表情 [账号...] [文字]  |  {prefix}表情列表"),
            ("额度/管理", f"{prefix}查额度  |  {prefix}删除 <序号>（管理员）"),
        ]

        w = 760
        row_h = 44
        h = 112 + len(rows) * row_h + 24
        canvas = Image.new("RGBA", (w, h), CHAT_BG)
        draw = ImageDraw.Draw(canvas)

        draw.rounded_rectangle((12, 12, w - 13, h - 13), radius=12, fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=1)

        font_title = self._load_font(24)
        font_key = self._load_font(17)
        font_desc = self._load_font(16)

        draw.text((30, 28), "指令速查", fill=TEXT_PRIMARY, font=font_title)
        draw.line((30, 72, w - 30, 72), fill=BUBBLE_BORDER, width=1)

        y = 90
        for label, desc in rows:
            draw.rounded_rectangle((30, y, 158, y + 32), radius=6, fill=HELP_CHIP_BG)
            draw.text((42, y + 5), label, fill=HELP_ACCENT, font=font_key)
            draw.text((174, y + 6), desc, fill=TEXT_PRIMARY, font=font_desc)
            y += row_h

        out_path = self.media_store.make_temp_output_path("help", ".png")
        canvas.convert("RGB").save(out_path, format="PNG")
        return out_path

    async def render_leaderboard_card(
        self,
        *,
        title: str,
        top_recorded: list[tuple[str, str, int]],
        top_recorders: list[tuple[str, str, int]],
        top_hits: list[dict[str, object]],
    ) -> Path:
        async with self._render_lock:
            return await asyncio.to_thread(
                self._render_leaderboard_card_sync,
                title,
                top_recorded,
                top_recorders,
                top_hits,
            )

    def _render_leaderboard_card_sync(
        self,
        title: str,
        top_recorded: list[tuple[str, str, int]],
        top_recorders: list[tuple[str, str, int]],
        top_hits: list[dict[str, object]],
    ) -> Path:
        w = 720
        row_h = 34
        sections = [
            ("被记录最多", [f"{i}. {name} ({acct}) — {cnt} 条" for i, (acct, name, cnt) in enumerate(top_recorded, 1)] or ["暂无数据"]),
            ("记录别人最多", [f"{i}. {name} ({acct}) — {cnt} 条" for i, (acct, name, cnt) in enumerate(top_recorders, 1)] or ["暂无数据"]),
        ]
        if top_hits:
            hit_lines = []
            for r in top_hits:
                raw_c = str(r.get("content") or "")
                snip = (raw_c[:20] + "…") if len(raw_c) > 20 else (raw_c or "[图片]")
                hit_lines.append(f"#{r.get('seq')} {r.get('sender_name') or r.get('sender')} · {snip}（x{r.get('hit_count')}）")
            sections.append(("热门含典量", hit_lines))

        total_rows = sum(len(lines) + 1 for _, lines in sections)
        h = 104 + total_rows * row_h + 28
        canvas = Image.new("RGBA", (w, h), CHAT_BG)
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((12, 12, w - 13, h - 13), radius=12, fill=BUBBLE_BG, outline=BUBBLE_BORDER, width=1)

        font_title = self._load_font(23)
        font_sec = self._load_font(17)
        font_row = self._load_font(16)

        draw.text((28, 26), title, fill=TEXT_PRIMARY, font=font_title)
        draw.line((28, 68, w - 28, 68), fill=BUBBLE_BORDER, width=1)

        y = 84
        for sec_title, lines in sections:
            draw.rounded_rectangle((28, y, 168, y + 28), radius=6, fill=HELP_CHIP_BG)
            draw.text((40, y + 4), sec_title, fill=HELP_ACCENT, font=font_sec)
            y += row_h
            for ln in lines:
                draw.text((38, y + 3), ln, fill=TEXT_PRIMARY, font=font_row)
                y += row_h

        out_path = self.media_store.make_temp_output_path("leaderboard", ".png")
        canvas.convert("RGB").save(out_path, format="PNG")
        return out_path
