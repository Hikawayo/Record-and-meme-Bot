"""Meme engine service: meme-generator-rs integration, offline mock mode, metadata-driven parser, and single-concurrency lock."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import random
import shlex
import time
import zipfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFont

from bot_core.config import ConfigManager
from bot_core.models import MemeOptionSpec, MemeTemplateInfo
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.storage.repositories import Repository

logger = logging.getLogger(__name__)


@dataclass
class ParsedMemeArgs:
    accounts: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)


def _build_mock_templates() -> list[MemeTemplateInfo]:
    """Built-in lightweight mock catalog for 100% offline debugging and A2UI dynamic form testing."""
    return [
        MemeTemplateInfo(
            key="petpet",
            keywords=["摸", "摸摸", "摸头", "petpet"],
            tags=["互动", "头像"],
            min_images=1,
            max_images=1,
            min_texts=0,
            max_texts=0,
            options=[
                MemeOptionSpec(name="circle", type="boolean", description="圆形裁剪头像", default=False),
                MemeOptionSpec(
                    name="speed",
                    type="float",
                    description="动作倍速",
                    default=1.0,
                    minimum=0.5,
                    maximum=2.5,
                ),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="hold_sign",
            keywords=["举牌", "举手牌", "hold_sign"],
            tags=["文字", "互动"],
            min_images=1,
            max_images=1,
            min_texts=1,
            max_texts=1,
            default_texts=["今天也要早点下班"],
            options=[
                MemeOptionSpec(
                    name="style",
                    type="string",
                    description="板面配色",
                    default="ceramic",
                    choices=["ceramic", "peach", "amber", "slate"],
                ),
                MemeOptionSpec(
                    name="font_scale",
                    type="integer",
                    description="字号倍率(%)",
                    default=100,
                    minimum=70,
                    maximum=150,
                ),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="quote_stamp",
            keywords=["入典", "典", "印章", "quote_stamp"],
            tags=["语录", "文字"],
            min_images=1,
            max_images=1,
            min_texts=1,
            max_texts=1,
            default_texts=["这句必须记下来"],
            options=[
                MemeOptionSpec(
                    name="stamp",
                    type="string",
                    description="印章文案",
                    default="典",
                    choices=["典", "急", "乐", "赢", "草"],
                ),
                MemeOptionSpec(name="monochrome", type="boolean", description="复古黑白滤镜", default=False),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="pair_hug",
            keywords=["贴贴", "抱抱", "hug"],
            tags=["双人", "互动"],
            min_images=2,
            max_images=2,
            min_texts=0,
            max_texts=1,
            default_texts=["贴贴"],
            options=[
                MemeOptionSpec(
                    name="direction",
                    type="string",
                    description="朝向",
                    default="left",
                    choices=["left", "right"],
                ),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="good_news",
            keywords=["喜报", "悲报", "good_news"],
            tags=["文字", "整活"],
            min_images=0,
            max_images=1,
            min_texts=1,
            max_texts=1,
            default_texts=["本周零故障"],
            options=[
                MemeOptionSpec(
                    name="variant",
                    type="string",
                    description="模板类型",
                    default="喜报",
                    choices=["喜报", "悲报"],
                ),
                MemeOptionSpec(
                    name="border_width",
                    type="integer",
                    description="边框粗细",
                    default=6,
                    minimum=2,
                    maximum=14,
                ),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="slap",
            keywords=["拍", "打", "巴掌", "slap"],
            tags=["双人", "互动"],
            min_images=2,
            max_images=2,
            min_texts=0,
            max_texts=1,
            default_texts=["清醒一点"],
            options=[
                MemeOptionSpec(name="mirror", type="boolean", description="左右镜像", default=False),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="caption_meme",
            keywords=["配文", "黑边图", "caption"],
            tags=["图文", "通用"],
            min_images=1,
            max_images=1,
            min_texts=1,
            max_texts=2,
            default_texts=["当场愣住", "甚至想笑"],
            options=[
                MemeOptionSpec(
                    name="position",
                    type="string",
                    description="字幕位置",
                    default="bottom",
                    choices=["top", "bottom"],
                ),
                MemeOptionSpec(
                    name="padding",
                    type="integer",
                    description="留白高度",
                    default=56,
                    minimum=32,
                    maximum=120,
                ),
            ],
            is_mock=True,
        ),
        MemeTemplateInfo(
            key="pixel_art",
            keywords=["像素化", "像素", "pixel"],
            tags=["滤镜", "头像"],
            min_images=1,
            max_images=1,
            min_texts=0,
            max_texts=0,
            options=[
                MemeOptionSpec(
                    name="block_size",
                    type="integer",
                    description="像素块尺寸",
                    default=12,
                    minimum=4,
                    maximum=32,
                ),
                MemeOptionSpec(name="keep_border", type="boolean", description="保留瓷器粗描边", default=True),
            ],
            is_mock=True,
        ),
    ]


class MemeService:
    """Interfaces with meme-generator-rs (or offline mock engine) under a single-concurrency render lock."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        repo: Repository,
        identity: IdentityService,
        media_store: MediaStore,
    ) -> None:
        self.config_mgr = config_mgr
        self.repo = repo
        self.identity = identity
        self.media_store = media_store
        self._render_lock = asyncio.Lock()
        self._templates: dict[str, MemeTemplateInfo] = {}
        self._recent_random: deque[str] = deque(maxlen=32)
        self.using_mock: bool = False
        self.engine_online: bool = False
        self.last_refresh_at: float = 0.0

    @property
    def preview_dir(self) -> Path:
        p = self.config_mgr.data_dir / "meme_previews"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def _disabled_set(self) -> set[str]:
        return set(self.config_mgr.config.meme_engine.disabled_memes)

    def _apply_enabled_flags(self) -> None:
        disabled = self._disabled_set()
        for key, tpl in self._templates.items():
            tpl.enabled = key not in disabled

    async def refresh_templates(self) -> list[MemeTemplateInfo]:
        """Load template metadata from local meme-generator-rs, falling back to mock when configured."""
        cfg = self.config_mgr.config.meme_engine
        if cfg.mock_mode == "always":
            self._load_mock_catalog()
            return self.list_templates()

        loaded = await self._fetch_from_rs_engine()
        if loaded:
            self._templates = {t.key: t for t in loaded}
            self.using_mock = False
            self.engine_online = True
            self.last_refresh_at = time.time()
            self._apply_enabled_flags()
            return self.list_templates()

        self.engine_online = False
        if cfg.mock_mode == "auto":
            self._load_mock_catalog()
        else:
            self._templates = {}
            self.using_mock = False
        return self.list_templates()

    def _load_mock_catalog(self) -> None:
        mocks = _build_mock_templates()
        self._templates = {t.key: t for t in mocks}
        self.using_mock = True
        self.last_refresh_at = time.time()
        self._apply_enabled_flags()

    async def _fetch_from_rs_engine(self) -> list[MemeTemplateInfo]:
        base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
        timeout = min(6.0, self.config_mgr.config.meme_engine.timeout_seconds)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                # Try meme-generator-rs v1 /meme/infos or /memes/infos first
                for bulk_path in ("/meme/infos", "/memes/infos"):
                    try:
                        resp = await client.get(f"{base}{bulk_path}")
                        if resp.is_success:
                            payload = resp.json()
                            if isinstance(payload, list):
                                return [self._parse_rs_info(item) for item in payload if isinstance(item, dict)]
                    except Exception:
                        continue

                # Fallback: GET /meme/keys or /memes/keys then fetch per-key info
                keys: list[str] = []
                for keys_path in ("/meme/keys", "/memes/keys"):
                    resp = await client.get(f"{base}{keys_path}")
                    if resp.is_success and isinstance(resp.json(), list):
                        keys = [str(k) for k in resp.json()]
                        break
                if not keys:
                    return []

                templates: list[MemeTemplateInfo] = []
                for key in keys:
                    for info_path in (f"/memes/{key}/info", f"/meme/infos/{key}"):
                        ir = await client.get(f"{base}{info_path}")
                        if ir.is_success and isinstance(ir.json(), dict):
                            templates.append(self._parse_rs_info(ir.json(), fallback_key=key))
                            break
                return templates
        except Exception as exc:
            logger.debug("meme-generator-rs unreachable at %s: %s", base, exc)
            return []

    @staticmethod
    def _parse_rs_info(raw: dict[str, Any], fallback_key: str = "") -> MemeTemplateInfo:
        key = str(raw.get("key") or fallback_key)
        params = raw.get("params_type") or raw.get("params") or {}
        raw_options = params.get("options") or raw.get("options") or []
        parsed_opts: list[MemeOptionSpec] = []
        for opt in raw_options:
            if not isinstance(opt, dict):
                continue
            otype = str(opt.get("type") or "string").lower()
            if otype in ("bool", "boolean"):
                norm_type = "boolean"
            elif otype in ("int", "integer"):
                norm_type = "integer"
            elif otype in ("float", "number"):
                norm_type = "float"
            else:
                norm_type = "string"
            parsed_opts.append(
                MemeOptionSpec(
                    name=str(opt.get("name") or ""),
                    type=norm_type,  # type: ignore[arg-type]
                    description=str(opt.get("description") or ""),
                    default=opt.get("default"),
                    choices=[str(c) for c in (opt.get("choices") or [])],
                    minimum=opt.get("minimum"),
                    maximum=opt.get("maximum"),
                    parser_flags=[str(f) for f in (opt.get("parser_flags") or [])],
                )
            )
        return MemeTemplateInfo(
            key=key,
            keywords=[str(k) for k in (raw.get("keywords") or [key])],
            tags=[str(t) for t in (raw.get("tags") or [])],
            min_images=int(params.get("min_images", 0)),
            max_images=int(params.get("max_images", 1)),
            min_texts=int(params.get("min_texts", 0)),
            max_texts=int(params.get("max_texts", 0)),
            default_texts=[str(t) for t in (params.get("default_texts") or [])],
            options=parsed_opts,
            is_mock=False,
        )

    def list_templates(self, *, only_enabled: bool = False) -> list[MemeTemplateInfo]:
        self._apply_enabled_flags()
        items = list(self._templates.values())
        if only_enabled:
            items = [t for t in items if t.enabled]
        return sorted(items, key=lambda t: t.key)

    def get_template(self, key: str) -> MemeTemplateInfo | None:
        self._apply_enabled_flags()
        return self._templates.get(key)

    def set_templates_enabled(self, keys: list[str], enabled: bool) -> list[str]:
        disabled = self._disabled_set()
        for k in keys:
            if k not in self._templates:
                continue
            if enabled:
                disabled.discard(k)
            else:
                disabled.add(k)
        new_list = sorted(disabled)
        self.config_mgr.update({"meme_engine": {"disabled_memes": new_list}}, backup=False)
        self._apply_enabled_flags()
        return new_list

    # ------------------------------------------------------------------
    # Template Matching (Spec Section 2.1: exact first, 1-char exact only)
    # ------------------------------------------------------------------

    def match_template(self, query: str, *, allow_disabled: bool = False) -> MemeTemplateInfo | None:
        q = (query or "").strip().lower()
        if not q:
            return None
        pool = self.list_templates(only_enabled=not allow_disabled)
        if not pool:
            return None

        # Pass 1: Exact key or keyword match
        for tpl in pool:
            if tpl.key.lower() == q or any(kw.lower() == q for kw in tpl.keywords):
                return tpl

        # Single-character query ONLY accepts exact match!
        if len(q) <= 1:
            return None

        # Pass 2: Relevance scoring (prefix > substring > tag)
        best: tuple[int, MemeTemplateInfo] | None = None
        for tpl in pool:
            score = 0
            if tpl.key.lower().startswith(q):
                score = max(score, 85)
            elif q in tpl.key.lower():
                score = max(score, 60)
            for kw in tpl.keywords:
                kl = kw.lower()
                if kl.startswith(q):
                    score = max(score, 90)
                elif q in kl:
                    score = max(score, 70)
                elif kl in q and len(kl) >= 2:
                    score = max(score, 50)
            for tag in tpl.tags:
                if q == tag.lower():
                    score = max(score, 40)
            if score > 0 and (best is None or score > best[0]):
                best = (score, tpl)
        return best[1] if best else None

    def pick_random_template(self) -> MemeTemplateInfo | None:
        enabled = self.list_templates(only_enabled=True)
        if not enabled:
            return None
        avoid_n = max(0, self.config_mgr.config.meme_engine.random_avoid_recent)
        recent = set(list(self._recent_random)[-avoid_n:]) if avoid_n > 0 else set()
        candidates = [t for t in enabled if t.key not in recent] or enabled
        chosen = random.choice(candidates)
        self._recent_random.append(chosen.key)
        return chosen

    # ------------------------------------------------------------------
    # Metadata-Driven Smart Argument Parser (Spec Section 2.1)
    # Pipeline: explicit key=val -> valid option/role whitelist & accounts -> remaining text
    # ------------------------------------------------------------------

    def parse_arguments(
        self,
        tpl: MemeTemplateInfo,
        raw_args: str,
        *,
        at_user_ids: list[str] | None = None,
    ) -> ParsedMemeArgs:
        result = ParsedMemeArgs()
        if at_user_ids:
            for uid in at_user_ids:
                if uid and uid not in result.accounts:
                    result.accounts.append(uid)

        tokens = self._safe_tokenize(raw_args)
        opt_by_key: dict[str, MemeOptionSpec] = {}
        choice_map: dict[str, tuple[MemeOptionSpec, str]] = {}
        bool_flags: dict[str, MemeOptionSpec] = {}

        for opt in tpl.options:
            opt_by_key[opt.name.lower()] = opt
            if opt.description:
                opt_by_key[opt.description.lower()] = opt
            for fl in opt.parser_flags:
                clean_fl = fl.lstrip("-").lower()
                opt_by_key[clean_fl] = opt
                if opt.type == "boolean":
                    bool_flags[clean_fl] = opt
            if opt.type == "boolean":
                bool_flags[opt.name.lower()] = opt
            for choice in opt.choices:
                choice_map[choice.lower()] = (opt, choice)

        remaining: list[str] = []

        for tok in tokens:
            # Step 1: Explicit option=value
            if "=" in tok and not tok.startswith("="):
                k_raw, v_raw = tok.split("=", 1)
                opt = opt_by_key.get(k_raw.strip().lstrip("-").lower())
                if opt is not None:
                    coerced = self._coerce_option_value(opt, v_raw.strip())
                    if coerced is not None:
                        result.options[opt.name] = coerced
                        continue

            low = tok.lstrip("-").lower()

            # Step 2a: Valid option choice / boolean whitelist
            if low in choice_map:
                opt, canonical_choice = choice_map[low]
                if opt.name not in result.options:
                    result.options[opt.name] = canonical_choice
                    continue
            if low in bool_flags and tok.startswith("--"):
                opt = bool_flags[low]
                result.options[opt.name] = True
                continue

            # Step 2b: Account recognition (supports multiple consecutive accounts up to max_images)
            clean_tok = tok.lstrip("@")
            if (
                tpl.max_images > 0
                and len(result.accounts) < tpl.max_images
                and self.identity.is_known_account(clean_tok)
                and not remaining
            ):
                result.accounts.append(clean_tok)
                continue

            # Step 3: Remaining text tokens
            remaining.append(tok)

        if remaining:
            joined = " ".join(remaining).strip()
            if tpl.max_texts > 1 and ("/" in joined or "|" in joined):
                sep = "|" if "|" in joined else "/"
                parts = [p.strip() for p in joined.split(sep) if p.strip()]
                result.texts = parts[: tpl.max_texts]
            else:
                result.texts = [joined]

        return result

    @staticmethod
    def _safe_tokenize(raw: str) -> list[str]:
        s = (raw or "").strip()
        if not s:
            return []
        try:
            return shlex.split(s)
        except ValueError:
            return s.split()

    @staticmethod
    def _coerce_option_value(opt: MemeOptionSpec, raw_val: str) -> Any:
        val_l = raw_val.lower()
        if opt.type == "boolean":
            if val_l in ("1", "true", "yes", "on", "是", "开"):
                return True
            if val_l in ("0", "false", "no", "off", "否", "关"):
                return False
            return None
        if opt.type == "integer":
            try:
                num = int(raw_val)
            except ValueError:
                return None
            if opt.minimum is not None and num < opt.minimum:
                num = int(opt.minimum)
            if opt.maximum is not None and num > opt.maximum:
                num = int(opt.maximum)
            return num
        if opt.type == "float":
            try:
                num_f = float(raw_val)
            except ValueError:
                return None
            if opt.minimum is not None and num_f < opt.minimum:
                num_f = float(opt.minimum)
            if opt.maximum is not None and num_f > opt.maximum:
                num_f = float(opt.maximum)
            return num_f
        # string
        if opt.choices:
            for c in opt.choices:
                if c.lower() == val_l:
                    return c
            return None
        return raw_val

    # ------------------------------------------------------------------
    # Rendering (with V1 Micro-Enhancement #1: autofill historical quote text)
    # ------------------------------------------------------------------

    def autofill_missing_texts(
        self,
        tpl: MemeTemplateInfo,
        texts: list[str],
        target_accounts: list[str],
    ) -> list[str]:
        """V1 micro-enhancement: if template expects text and user omitted it, pull random text quote from target account."""
        out = list(texts)
        needed = max(tpl.min_texts, 1 if (tpl.max_texts > 0 and not out and tpl.default_texts) else 0)
        if not self.config_mgr.config.meme_engine.autofill_quote_text or len(out) >= needed:
            return out

        for acct in target_accounts:
            if len(out) >= needed:
                break
            members = self.identity.get_group_members(acct)
            quote = self.repo.get_random_text_quote_for_accounts(members)
            if quote and quote.content.strip():
                out.append(quote.content.strip()[:60])

        # Fall back to template defaults if still short
        idx = 0
        while len(out) < tpl.min_texts:
            if idx < len(tpl.default_texts):
                out.append(tpl.default_texts[idx])
            else:
                out.append("...")
            idx += 1
        return out

    async def render_meme(
        self,
        key: str,
        *,
        accounts: list[str] | None = None,
        extra_images: list[bytes] | None = None,
        texts: list[str] | None = None,
        options: dict[str, Any] | None = None,
        fallback_sender: str = "",
    ) -> Path:
        """Render meme image via meme-generator-rs or mock engine under single-concurrency lock."""
        tpl = self.get_template(key)
        if not tpl:
            raise ValueError(f"未找到表情模板: {key}")

        accts = list(accounts or [])
        if not accts and tpl.min_images > 0 and fallback_sender and not extra_images:
            accts.append(fallback_sender)

        # Resolve images: explicit uploads first, then HD Lanczos avatars for equivalence groups
        image_payloads: list[tuple[str, bytes]] = []
        for idx, raw in enumerate(extra_images or []):
            image_payloads.append((f"img_{idx}.png", raw))

        for acct in accts:
            if len(image_payloads) >= max(1, tpl.max_images):
                break
            avatar_img = self.identity.load_avatar_image(acct, size=256)
            if avatar_img is None:
                avatar_img = self._make_fallback_avatar(acct, 256)
            buf = io.BytesIO()
            avatar_img.save(buf, format="PNG")
            image_payloads.append((f"{acct}.png", buf.getvalue()))

        # Ensure min_images satisfied (fill with fallback sender or generic avatar)
        while len(image_payloads) < tpl.min_images:
            acct = fallback_sender or f"user_{len(image_payloads) + 1}"
            avatar_img = self.identity.load_avatar_image(acct, size=256) or self._make_fallback_avatar(acct, 256)
            buf = io.BytesIO()
            avatar_img.save(buf, format="PNG")
            image_payloads.append((f"{acct}.png", buf.getvalue()))

        final_texts = self.autofill_missing_texts(
            tpl,
            list(texts or []),
            accts or ([fallback_sender] if fallback_sender else []),
        )
        final_opts = self._merge_default_options(tpl, options or {})

        async with self._render_lock:
            if self.using_mock or tpl.is_mock:
                return await asyncio.to_thread(
                    self._render_mock_meme_sync,
                    tpl,
                    image_payloads,
                    final_texts,
                    final_opts,
                )
            return await self._render_rs_meme(tpl, image_payloads, final_texts, final_opts)

    @staticmethod
    def _merge_default_options(tpl: MemeTemplateInfo, overrides: dict[str, Any]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for opt in tpl.options:
            if opt.default is not None:
                merged[opt.name] = opt.default
        merged.update(overrides)
        return merged

    async def _render_rs_meme(
        self,
        tpl: MemeTemplateInfo,
        image_payloads: list[tuple[str, bytes]],
        texts: list[str],
        options: dict[str, Any],
    ) -> Path:
        base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
        timeout = self.config_mgr.config.meme_engine.timeout_seconds
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            files = [("images", (name, data, "image/png")) for name, data in image_payloads]
            data_fields: list[tuple[str, str]] = [("texts", t) for t in texts]
            if options:
                data_fields.append(("args", json.dumps(options, ensure_ascii=False)))

            resp = await client.post(f"{base}/memes/{tpl.key}", files=files, data=data_fields)
            if not resp.is_success:
                raise RuntimeError(f"meme-generator-rs 渲染失败 ({resp.status_code}): {resp.text[:200]}")

            ctype = resp.headers.get("content-type", "")
            ext = ".gif" if "gif" in ctype else ".webp" if "webp" in ctype else ".png"
            out = self.media_store.make_temp_output_path(f"meme_{tpl.key}", ext)
            out.write_bytes(resp.content)
            return out

    @staticmethod
    def _make_fallback_avatar(label: str, size: int = 256) -> Image.Image:
        palette = [(0, 170, 187), (217, 130, 43), (53, 167, 124), (230, 80, 128), (94, 129, 172)]
        idx = int(hashlib.md5((label or "u").encode()).hexdigest()[:6], 16) % len(palette)
        img = Image.new("RGBA", (size, size), (*palette[idx], 255))
        draw = ImageDraw.Draw(img)
        ch = (label or "U").strip()[:1].upper()
        try:
            font = ImageFont.truetype("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", int(size * 0.45))
        except Exception:
            font = ImageFont.load_default()
        bbox = draw.textbbox((0, 0), ch, font=font)
        draw.text(
            ((size - (bbox[2] - bbox[0])) / 2, (size - (bbox[3] - bbox[1])) / 2 - bbox[1]),
            ch,
            fill=(255, 255, 255, 255),
            font=font,
        )
        return img

    def _load_font(self, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        for path in (
            self.config_mgr.config.card_renderer.font_path.strip(),
            "C:/Windows/Fonts/msyh.ttc",
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ):
            if path and Path(path).exists():
                try:
                    return ImageFont.truetype(path, size=size)
                except Exception:
                    pass
        return ImageFont.load_default()

    def _render_mock_meme_sync(
        self,
        tpl: MemeTemplateInfo,
        image_payloads: list[tuple[str, bytes]],
        texts: list[str],
        options: dict[str, Any],
    ) -> Path:
        """Render clean visual PNG for offline mock mode reflecting images, texts, and dynamic A2UI options."""
        w, h = 480, 420
        bg_map = {
            "ceramic": (247, 250, 249),
            "peach": (255, 249, 243),
            "amber": (253, 243, 227),
            "slate": (236, 239, 244),
        }
        style_key = str(options.get("style") or "ceramic")
        bg = bg_map.get(style_key, (247, 250, 249))
        border_col = (165, 213, 220)
        accent = (0, 170, 187)
        if tpl.key == "good_news":
            variant = str(options.get("variant") or "喜报")
            bg = (255, 244, 224) if variant == "喜报" else (234, 238, 244)
            accent = (201, 74, 74) if variant == "喜报" else (76, 86, 106)
            border_col = accent

        bw = int(options.get("border_width") or 4)
        canvas = Image.new("RGBA", (w, h), (*bg, 255))
        draw = ImageDraw.Draw(canvas)
        draw.rounded_rectangle((12, 12, w - 13, h - 13), radius=24, fill=(255, 255, 255, 255), outline=(*border_col, 255), width=bw)

        font_title = self._load_font(22)
        font_body = self._load_font(24)
        font_small = self._load_font(15)

        title_text = f"{tpl.keywords[0] if tpl.keywords else tpl.key}"
        if tpl.key == "good_news":
            title_text = str(options.get("variant") or "喜报")
        draw.text((30, 28), title_text, fill=(*accent, 255), font=font_title)

        # Place up to 2 avatars/images
        if image_payloads:
            count = min(2, len(image_payloads))
            img_size = 168 if count == 1 else 148
            total_w = count * img_size + (count - 1) * 28
            start_x = (w - total_w) // 2
            y_pos = 82
            for idx in range(count):
                _, raw = image_payloads[idx]
                im = Image.open(io.BytesIO(raw)).convert("RGBA").resize((img_size, img_size), Image.Resampling.LANCZOS)
                if options.get("monochrome"):
                    im = im.convert("L").convert("RGBA")
                if tpl.key == "pixel_art":
                    blk = max(4, int(options.get("block_size") or 12))
                    small = im.resize((max(4, img_size // blk), max(4, img_size // blk)), Image.Resampling.NEAREST)
                    im = small.resize((img_size, img_size), Image.Resampling.NEAREST)
                if options.get("mirror"):
                    im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
                if options.get("circle"):
                    mask = Image.new("L", (img_size, img_size), 0)
                    ImageDraw.Draw(mask).ellipse((0, 0, img_size - 1, img_size - 1), fill=255)
                    circ = Image.new("RGBA", (img_size, img_size), (0, 0, 0, 0))
                    circ.paste(im, (0, 0), mask)
                    im = circ
                canvas.paste(im, (start_x + idx * (img_size + 28), y_pos), im)

        # Optional stamp badge
        if tpl.key == "quote_stamp":
            stamp = str(options.get("stamp") or "典")
            draw.ellipse((w - 110, 28, w - 34, 104), fill=(201, 74, 74, 230))
            sb = draw.textbbox((0, 0), stamp, font=font_body)
            draw.text((w - 72 - (sb[2] - sb[0]) / 2, 66 - (sb[3] - sb[1]) / 2 - sb[1]), stamp, fill=(255, 255, 255, 255), font=font_body)

        # Render caption text(s)
        caption = " / ".join(texts) if texts else (tpl.default_texts[0] if tpl.default_texts else "")
        if caption:
            cap_y = 280 if image_payloads else 170
            draw.rounded_rectangle((36, cap_y, w - 36, cap_y + 68), radius=14, fill=(234, 243, 242, 255), outline=(*border_col, 255), width=2)
            trimmed = caption if len(caption) <= 24 else caption[:23] + "…"
            tb = draw.textbbox((0, 0), trimmed, font=font_body)
            draw.text(((w - (tb[2] - tb[0])) / 2, cap_y + 18), trimmed, fill=(31, 58, 64, 255), font=font_body)

        # Compact option summary footer
        if options:
            opt_line = "  ".join(f"{k}={v}" for k, v in list(options.items())[:3])
            draw.text((30, h - 42), opt_line[:52], fill=(107, 135, 141, 255), font=font_small)

        out = self.media_store.make_temp_output_path(f"mock_{tpl.key}", ".png")
        canvas.convert("RGB").save(out, format="PNG")
        return out

    # ------------------------------------------------------------------
    # Preview Image Caching & Batch Generation ZIP
    # ------------------------------------------------------------------

    async def get_or_build_preview(self, key: str, *, force_rebuild: bool = False) -> Path:
        tpl = self.get_template(key)
        if not tpl:
            raise ValueError(f"未找到表情模板: {key}")
        cache_path = self.preview_dir / f"{key}.png"
        max_age = self.config_mgr.config.meme_engine.preview_cache_hours * 3600
        if not force_rebuild and cache_path.exists() and (time.time() - cache_path.stat().st_mtime) < max_age:
            return cache_path

        if not self.using_mock and not tpl.is_mock:
            base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                    resp = await client.get(f"{base}/memes/{key}/preview")
                    if resp.is_success:
                        cache_path.write_bytes(resp.content)
                        return cache_path
            except Exception:
                pass

        rendered = await self.render_meme(
            key,
            accounts=["demo_a", "demo_b"][: max(1, tpl.min_images)],
            texts=tpl.default_texts[: max(1, tpl.min_texts)] if tpl.default_texts else [],
        )
        cache_path.write_bytes(rendered.read_bytes())
        return cache_path

    async def rebuild_all_previews(self) -> dict[str, int]:
        templates = self.list_templates()
        ok = 0
        failed = 0
        for tpl in templates:
            try:
                await self.get_or_build_preview(tpl.key, force_rebuild=True)
                ok += 1
            except Exception:
                failed += 1
        return {"total": len(templates), "rebuilt": ok, "failed": failed}

    async def batch_generate_zip(
        self,
        *,
        account: str = "",
        uploaded_images: list[tuple[str, bytes]] | None = None,
        meme_keys: list[str] | None = None,
        texts: list[str] | None = None,
    ) -> bytes:
        """Batch generate memes by account and/or uploaded images and return ZIP bytes."""
        selected_keys = meme_keys or [t.key for t in self.list_templates(only_enabled=True)]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            img_list = uploaded_images or []
            for key in selected_keys:
                tpl = self.get_template(key)
                if not tpl:
                    continue
                if img_list:
                    for idx, (fname, data) in enumerate(img_list, start=1):
                        try:
                            out = await self.render_meme(
                                key,
                                accounts=[account] if account else [],
                                extra_images=[data],
                                texts=texts or [],
                                fallback_sender=account,
                            )
                            stem = Path(fname).stem or f"img{idx}"
                            zf.write(out, arcname=f"{key}/{idx:02d}_{stem}{out.suffix}")
                        except Exception as exc:
                            logger.warning("Batch meme %s failed for %s: %s", key, fname, exc)
                else:
                    try:
                        out = await self.render_meme(
                            key,
                            accounts=[account] if account else [],
                            texts=texts or [],
                            fallback_sender=account,
                        )
                        zf.write(out, arcname=f"{key}{out.suffix}")
                    except Exception as exc:
                        logger.warning("Batch meme %s failed: %s", key, exc)
        return buf.getvalue()

    def get_status(self) -> dict[str, Any]:
        templates = self.list_templates()
        return {
            "base_url": self.config_mgr.config.meme_engine.base_url,
            "mock_mode": self.config_mgr.config.meme_engine.mock_mode,
            "using_mock": self.using_mock,
            "engine_online": self.engine_online,
            "total_templates": len(templates),
            "enabled_templates": len([t for t in templates if t.enabled]),
        }
