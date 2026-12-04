"""Quote card & help card renderer with adaptive width, fallback initials, animated GIF/WebP support, and single-concurrency lock."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageSequence

from bot_core.config import ConfigManager
from bot_core.models import RecordModel
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore

logger = logging.getLogger(__name__)

# Ceramic Teal warm-tinted palette (zero #000, zero cold gray)
BG_BASE = (247, 250, 249, 255)
BG_PAPER = (255, 255, 255, 255)
BG_SECTION = (234, 243, 242, 255)
BORDER_CERAMIC = (165, 213, 220, 255)
INK_DEEP = (31, 58, 64, 255)
INK_BODY = (53, 83, 89, 255)
INK_MUTED = (107, 135, 141, 255)
BRAND = (0, 170, 187, 255)
WARM_ACCENT = (217, 130, 43, 255)

AVATAR_PALETTE = [
    (0, 170, 187),
    (217, 130, 43),
    (53, 167, 124),
    (94, 129, 172),
    (230, 80, 128),
    (131, 108, 169),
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
    """Renders quote cards (text / static image / animated GIF-WebP) and /help cards under a single-concurrency lock."""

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
        return fallback

    def _make_rounded_avatar(self, account: str, sender_name: str, size: int) -> Image.Image:
        img = self.identity.load_avatar_image(account, size=size)
        if img is None:
            # Fallback geometric initial-letter avatar
            seed = int(hashlib.md5((account or sender_name or "user").encode()).hexdigest()[:8], 16)
            color = AVATAR_PALETTE[seed % len(AVATAR_PALETTE)]
            img = Image.new("RGBA", (size, size), (*color, 255))
            draw = ImageDraw.Draw(img)
            initial = (sender_name or account or "?").strip()[:1].upper()
            font = self._load_font(int(size * 0.46))
            bbox = draw.textbbox((0, 0), initial, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            draw.text(((size - tw) / 2, (size - th) / 2 - bbox[1]), initial, fill=(255, 255, 255, 255), font=font)

        # Rounded-square mask
        mask = Image.new("L", (size, size), 0)
        mdraw = ImageDraw.Draw(mask)
        radius = max(10, int(size * 0.22))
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
    ) -> Path:
        """Render a quote card (pure text, static image, or animated GIF/WebP) under single-concurrency lock."""
        async with self._render_lock:
            return await asyncio.to_thread(self._render_quote_card_sync, record, original_image)

    def _render_quote_card_sync(self, record: RecordModel, original_image: bool = False) -> Path:
        cfg = self.config_mgr.config.card_renderer
        avatar_size = cfg.avatar_size
        pad = 28
        gap = 18
        bubble_pad_x = 22
        bubble_pad_y = 18

        font_name = self._load_font(22)
        font_meta = self._load_font(15)
        font_body = self._load_font(22)
        font_badge = self._load_font(14)

        display_name = record.sender_name or self.identity.get_display_name(record.sender) or record.sender or "匿名成员"
        norm_acct = self.identity.resolve_canonical(record.sender) or record.sender
        time_str = self._format_sent_at(record.sent_at, record.created_at)
        meta_line = f"@{norm_acct}  ·  {time_str}" if norm_acct else time_str
        seq_label = f"#{record.seq}" if record.seq > 0 else "合集"

        probe_img = Image.new("RGBA", (10, 10))
        probe_draw = ImageDraw.Draw(probe_img)

        name_w = probe_draw.textbbox((0, 0), display_name, font=font_name)[2]
        meta_w = probe_draw.textbbox((0, 0), meta_line, font=font_meta)[2]
        badge_w = probe_draw.textbbox((0, 0), seq_label, font=font_badge)[2] + 24

        max_content_w = cfg.max_width - pad * 2 - avatar_size - gap - bubble_pad_x * 2
        min_content_w = cfg.min_width - pad * 2 - avatar_size - gap - bubble_pad_x * 2

        embedded_path = self.media_store.resolve_path(record.file_path) if record.kind == "image" else None
        embedded_img: Image.Image | None = None
        is_animated = False
        frames: list[Image.Image] = []
        durations: list[int] = []

        if embedded_path and embedded_path.exists():
            raw_img = Image.open(embedded_path)
            is_animated = getattr(raw_img, "is_animated", False) and getattr(raw_img, "n_frames", 1) > 1
            if is_animated:
                max_frames = max(2, cfg.max_animated_frames)
                raw_frames = list(ImageSequence.Iterator(raw_img))
                step = max(1, len(raw_frames) // max_frames)
                for idx in range(0, len(raw_frames), step):
                    fr = raw_frames[idx].convert("RGBA")
                    dur = int(fr.info.get("duration") or raw_img.info.get("duration") or 80) * step
                    frames.append(fr)
                    durations.append(max(30, dur))
                embedded_img = frames[0]
            else:
                embedded_img = ImageOps.exif_transpose(raw_img.convert("RGBA"))
            raw_img.close()

        # Compute adaptive width & bubble content dimensions
        text_lines: list[str] = []
        line_h = 32
        img_target_w = 0
        img_target_h = 0

        if embedded_img is not None:
            ew, eh = embedded_img.size
            max_img_w = max_content_w if not original_image else min(960, max(max_content_w, ew))
            max_img_h = 620 if not original_image else 960
            scale = min(1.0, max_img_w / max(1, ew), max_img_h / max(1, eh))
            img_target_w = max(1, int(ew * scale))
            img_target_h = max(1, int(eh * scale))
            bubble_inner_w = max(min_content_w, img_target_w)
            bubble_inner_h = img_target_h
        else:
            content_text = record.content or "(空内容)"
            text_lines = self._wrap_text(probe_draw, content_text, font_body, max_content_w)
            widest_line = max(
                (probe_draw.textbbox((0, 0), ln, font=font_body)[2] for ln in text_lines),
                default=120,
            )
            bubble_inner_w = max(min_content_w, min(max_content_w, widest_line + 10))
            bubble_inner_h = max(line_h, len(text_lines) * line_h)

        header_needed_w = max(name_w + badge_w + 16, meta_w)
        right_col_w = max(header_needed_w, bubble_inner_w + bubble_pad_x * 2)
        canvas_w = pad * 2 + avatar_size + gap + right_col_w
        header_h = 56
        bubble_h = bubble_inner_h + bubble_pad_y * 2
        canvas_h = pad * 2 + max(avatar_size, header_h + 10 + bubble_h)

        def _build_base_canvas() -> Image.Image:
            canvas = Image.new("RGBA", (canvas_w, canvas_h), BG_BASE)
            draw = ImageDraw.Draw(canvas)

            # Outer Ceramic container border
            draw.rounded_rectangle(
                (10, 10, canvas_w - 11, canvas_h - 11),
                radius=24,
                fill=BG_PAPER,
                outline=BORDER_CERAMIC,
                width=3,
            )

            # Avatar
            avatar = self._make_rounded_avatar(record.sender, display_name, avatar_size)
            canvas.paste(avatar, (pad, pad), avatar)

            # Header text
            rx = pad + avatar_size + gap
            draw.text((rx, pad + 2), display_name, fill=INK_DEEP, font=font_name)

            # Seq badge chip
            bx1 = canvas_w - pad - badge_w
            by1 = pad + 2
            bx2 = canvas_w - pad
            by2 = by1 + 26
            draw.rounded_rectangle((bx1, by1, bx2, by2), radius=10, fill=BG_SECTION, outline=BORDER_CERAMIC, width=2)
            bt_w = draw.textbbox((0, 0), seq_label, font=font_badge)[2]
            draw.text((bx1 + (badge_w - bt_w) / 2, by1 + 4), seq_label, fill=BRAND, font=font_badge)

            draw.text((rx, pad + 32), meta_line, fill=INK_MUTED, font=font_meta)

            # Speech bubble
            bub_x1 = rx
            bub_y1 = pad + header_h + 8
            bub_x2 = rx + bubble_inner_w + bubble_pad_x * 2
            bub_y2 = bub_y1 + bubble_h
            draw.rounded_rectangle(
                (bub_x1, bub_y1, bub_x2, bub_y2),
                radius=18,
                fill=BG_SECTION,
                outline=BORDER_CERAMIC,
                width=2,
            )

            if embedded_img is None:
                ty = bub_y1 + bubble_pad_y
                for ln in text_lines:
                    draw.text((bub_x1 + bubble_pad_x, ty), ln, fill=INK_BODY, font=font_body)
                    ty += line_h

            return canvas

        base_canvas = _build_base_canvas()
        rx = pad + avatar_size + gap
        img_x = rx + bubble_pad_x
        img_y = pad + header_h + 8 + bubble_pad_y

        if is_animated and frames:
            out_frames: list[Image.Image] = []
            for fr in frames:
                scaled = fr.resize((img_target_w, img_target_h), Image.Resampling.LANCZOS)
                comp = base_canvas.copy()
                comp.paste(scaled, (img_x, img_y), scaled)
                out_frames.append(comp.convert("P", palette=Image.Palette.ADAPTIVE))
            out_path = self.media_store.make_temp_output_path("card_anim", ".gif")
            out_frames[0].save(
                out_path,
                format="GIF",
                save_all=True,
                append_images=out_frames[1:],
                duration=durations,
                loop=0,
                optimize=False,
            )
            return out_path

        if embedded_img is not None:
            scaled = embedded_img.resize((img_target_w, img_target_h), Image.Resampling.LANCZOS)
            base_canvas.paste(scaled, (img_x, img_y), scaled)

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
            ("引用记录", f"引用消息 + {synonyms}（可加「{cmds.pure_image_keyword}」只发原图）"),
            ("查询语录", f"{prefix}查询 <序号/关键词> [带头] [原图]"),
            ("随机语录", f"{prefix}随机  |  {prefix}随机 <合集名或账号>"),
            ("随机合集图", f"{custom_aliases}（仅抽 custom 合集）"),
            ("添加合集", f"引用消息 + {prefix}添加合集 <名称或账号>"),
            ("排行榜", f"{prefix}排行榜 [条数]"),
            ("生成表情", f"{prefix}表情 <词> [账号...] [文字]  或  {prefix}<表情词>"),
            ("随机/列表", f"{prefix}随机表情 [账号...] [文字]  |  {prefix}表情列表"),
            ("额度/管理", f"{prefix}查额度  |  {prefix}删除 <序号>（管理员）"),
        ]

        w = 780
        row_h = 46
        h = 128 + len(rows) * row_h + 26
        canvas = Image.new("RGBA", (w, h), BG_BASE)
        draw = ImageDraw.Draw(canvas)

        draw.rounded_rectangle((12, 12, w - 13, h - 13), radius=28, fill=BG_PAPER, outline=BORDER_CERAMIC, width=3)

        font_title = self._load_font(26)
        font_key = self._load_font(18)
        font_desc = self._load_font(17)

        draw.text((34, 34), "Record-and-meme-Bot 指令速查", fill=INK_DEEP, font=font_title)
        draw.line((34, 82, w - 34, 82), fill=BORDER_CERAMIC, width=2)

        y = 100
        for label, desc in rows:
            draw.rounded_rectangle((34, y, 168, y + 34), radius=12, fill=BG_SECTION, outline=BORDER_CERAMIC, width=2)
            draw.text((46, y + 6), label, fill=BRAND, font=font_key)
            draw.text((186, y + 7), desc, fill=INK_BODY, font=font_desc)
            y += row_h

        out_path = self.media_store.make_temp_output_path("help", ".png")
        canvas.convert("RGB").save(out_path, format="PNG")
        return out_path
