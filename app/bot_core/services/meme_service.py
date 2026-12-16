"""Meme engine service: meme-generator-rs integration, offline mock mode, metadata-driven parser, and single-concurrency lock."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import io
import json
import logging
import random
import re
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
from bot_core.models import MemeOptionSpec, MemeShortcutSpec, MemeTemplateInfo
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.storage.repositories import Repository

logger = logging.getLogger(__name__)


@dataclass
class ParsedMemeArgs:
    accounts: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)
    ignored_texts: list[str] = field(default_factory=list)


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
    """Interfaces with meme-generator-rs HTTP (primary), Python HTTP, optional in-process, or mock engine."""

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
        self.active_backend: str = "mock"  # "rs_http" | "py_http" | "inprocess" | "mock"
        self.engine_version: str = ""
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
        """Load template metadata from configured/detected backend, falling back to mock when allowed."""
        cfg = self.config_mgr.config.meme_engine
        if cfg.mock_mode == "always":
            self._load_mock_catalog()
            return self.list_templates()

        backend_pref = cfg.backend
        loaded: list[MemeTemplateInfo] = []
        detected = ""

        if backend_pref == "inprocess":
            loaded = await asyncio.to_thread(self._fetch_inprocess_templates)
            if loaded:
                detected = "inprocess"
        else:
            loaded, detected = await self._fetch_from_http_engine(backend_pref)

        if loaded:
            self._templates = {t.key: t for t in loaded}
            self.using_mock = False
            self.engine_online = True
            self.active_backend = detected or "rs_http"
            self.last_refresh_at = time.time()
            self._apply_enabled_flags()
            return self.list_templates()

        self.engine_online = False
        self.engine_version = ""
        if cfg.mock_mode == "auto":
            self._load_mock_catalog()
        else:
            self._templates = {}
            self.using_mock = False
            self.active_backend = "offline"
        return self.list_templates()

    def _load_mock_catalog(self) -> None:
        mocks = _build_mock_templates()
        self._templates = {t.key: t for t in mocks}
        self.using_mock = True
        self.active_backend = "mock"
        self.last_refresh_at = time.time()
        self._apply_enabled_flags()

    async def _fetch_from_http_engine(self, backend_pref: str) -> tuple[list[MemeTemplateInfo], str]:
        base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
        timeout = min(8.0, self.config_mgr.config.meme_engine.timeout_seconds)
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
                is_rs = backend_pref == "rs_http"
                if backend_pref == "auto":
                    try:
                        ver = await client.get(f"{base}/meme/version")
                        if ver.is_success and ver.text.strip():
                            is_rs = True
                            self.engine_version = ver.text.strip().strip('"')
                    except Exception:
                        pass

                # 1. Rust meme-generator-rs bulk endpoint: GET /meme/infos
                if is_rs or backend_pref == "auto":
                    try:
                        resp = await client.get(f"{base}/meme/infos")
                        if resp.is_success:
                            payload = resp.json()
                            if isinstance(payload, list):
                                return (
                                    [self._parse_rs_info(item) for item in payload if isinstance(item, dict)],
                                    "rs_http",
                                )
                    except Exception:
                        if backend_pref == "rs_http":
                            return [], ""

                # 2. Fallback / Python meme-generator HTTP: GET /memes/keys + /memes/{key}/info
                keys: list[str] = []
                detected = "rs_http" if is_rs else "py_http"
                key_paths = ("/meme/keys", "/memes/keys") if is_rs else ("/memes/keys", "/meme/keys")
                for keys_path in key_paths:
                    try:
                        resp = await client.get(f"{base}{keys_path}")
                        if resp.is_success and isinstance(resp.json(), list):
                            keys = [str(k) for k in resp.json()]
                            if keys_path == "/meme/keys":
                                detected = "rs_http"
                            break
                    except Exception:
                        continue
                if not keys:
                    return [], ""

                templates: list[MemeTemplateInfo] = []
                for key in keys:
                    try:
                        ir = await client.get(f"{base}/memes/{key}/info")
                        if ir.is_success and isinstance(ir.json(), dict):
                            templates.append(self._parse_rs_info(ir.json(), fallback_key=key))
                    except Exception:
                        continue
                return templates, detected
        except Exception as exc:
            logger.debug("Meme HTTP engine unreachable at %s: %s", base, exc)
            return [], ""

    def _fetch_inprocess_templates(self) -> list[MemeTemplateInfo]:
        """Optional in-process adapter if meme_generator is installed in the same Python venv."""
        try:
            import meme_generator  # type: ignore[import-not-found]
        except ImportError:
            logger.warning("backend='inprocess' requested but meme_generator is not installed")
            return []

        raw_memes = []
        if hasattr(meme_generator, "get_memes"):
            raw_memes = list(meme_generator.get_memes())
        templates: list[MemeTemplateInfo] = []
        for m in raw_memes:
            try:
                if hasattr(m, "info"):
                    info_obj = m.info() if callable(m.info) else m.info
                    if hasattr(info_obj, "model_dump"):
                        raw_dict = info_obj.model_dump()
                    elif isinstance(info_obj, dict):
                        raw_dict = info_obj
                    else:
                        raw_dict = {
                            "key": getattr(info_obj, "key", getattr(m, "key", "")),
                            "keywords": list(getattr(info_obj, "keywords", [])),
                            "tags": list(getattr(info_obj, "tags", [])),
                            "params": {
                                "min_images": getattr(getattr(info_obj, "params", None), "min_images", 0),
                                "max_images": getattr(getattr(info_obj, "params", None), "max_images", 0),
                                "min_texts": getattr(getattr(info_obj, "params", None), "min_texts", 0),
                                "max_texts": getattr(getattr(info_obj, "params", None), "max_texts", 0),
                                "default_texts": list(getattr(getattr(info_obj, "params", None), "default_texts", [])),
                                "options": [],
                            },
                        }
                else:
                    pt = getattr(m, "params_type", None)
                    raw_dict = {
                        "key": getattr(m, "key", ""),
                        "keywords": list(getattr(m, "keywords", [])),
                        "tags": list(getattr(m, "tags", [])),
                        "params": {
                            "min_images": getattr(pt, "min_images", 0),
                            "max_images": getattr(pt, "max_images", 0),
                            "min_texts": getattr(pt, "min_texts", 0),
                            "max_texts": getattr(pt, "max_texts", 0),
                            "default_texts": list(getattr(pt, "default_texts", [])),
                            "options": [],
                        },
                    }
                if raw_dict.get("key"):
                    templates.append(self._parse_rs_info(raw_dict))
            except Exception:
                continue
        return templates

    @staticmethod
    def _extract_parser_flags(raw_pf: Any, opt_name: str) -> list[str]:
        flags: list[str] = []
        if isinstance(raw_pf, dict):
            if raw_pf.get("long") and opt_name:
                flags.append(opt_name)
            for sa in raw_pf.get("short_aliases") or []:
                if sa:
                    flags.append(str(sa))
            for la in raw_pf.get("long_aliases") or []:
                if la:
                    flags.append(str(la))
        elif isinstance(raw_pf, list):
            flags.extend(str(f) for f in raw_pf if f)
        return flags

    @classmethod
    def _parse_rs_info(cls, raw: dict[str, Any], fallback_key: str = "") -> MemeTemplateInfo:
        key = str(raw.get("key") or fallback_key)
        params = raw.get("params") or raw.get("params_type") or {}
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
            opt_name = str(opt.get("name") or "")
            parsed_opts.append(
                MemeOptionSpec(
                    name=opt_name,
                    type=norm_type,  # type: ignore[arg-type]
                    description=str(opt.get("description") or ""),
                    default=opt.get("default"),
                    choices=[str(c) for c in (opt.get("choices") or [])],
                    minimum=opt.get("minimum"),
                    maximum=opt.get("maximum"),
                    parser_flags=cls._extract_parser_flags(opt.get("parser_flags"), opt_name),
                )
            )
        parsed_shortcuts: list[MemeShortcutSpec] = []
        for sc in raw.get("shortcuts") or []:
            if not isinstance(sc, dict):
                continue
            sc_key = str(sc.get("key") or "").strip()
            if not sc_key:
                continue
            parsed_shortcuts.append(
                MemeShortcutSpec(
                    key=sc_key,
                    args=[str(a) for a in (sc.get("args") or [])],
                    humanized=str(sc.get("humanized") or ""),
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
            shortcuts=parsed_shortcuts,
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

    def match_template(
        self,
        query: str,
        *,
        allow_disabled: bool = False,
        exact_only: bool = False,
    ) -> MemeTemplateInfo | None:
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

        # Direct /<word> mode and single-character queries ONLY accept exact match!
        if exact_only or len(q) <= 1:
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

    @staticmethod
    def _match_single_shortcut(sc: MemeShortcutSpec, text: str) -> list[str] | None:
        q = (text or "").strip()
        if not q:
            return None
        ql = q.lower()
        if sc.key.lower() == ql or (sc.humanized and sc.humanized.lower() == ql):
            return list(sc.args)
        if any(ch in sc.key for ch in r".*+?[]()|\^$"):
            try:
                m = re.fullmatch(sc.key, q, re.IGNORECASE)
            except re.error:
                return None
            if m:
                gd = {k: (v or "") for k, v in m.groupdict().items()}
                expanded: list[str] = []
                for arg in sc.args:
                    try:
                        expanded.append(arg.format_map(gd) if gd else arg)
                    except Exception:
                        expanded.append(arg)
                return expanded
        return None

    def match_shortcut(
        self,
        query: str,
        *,
        allow_disabled: bool = False,
    ) -> tuple[MemeTemplateInfo, list[str]] | None:
        q = (query or "").strip()
        if not q:
            return None
        pool = self.list_templates(only_enabled=not allow_disabled)
        for tpl in pool:
            for sc in tpl.shortcuts:
                args = self._match_single_shortcut(sc, q)
                if args is not None:
                    return tpl, args
        return None

    def _expand_leading_shortcut(self, tpl: MemeTemplateInfo, raw_args: str) -> list[str]:
        tokens = self._safe_tokenize(raw_args)
        if not tokens or not tpl.shortcuts:
            return tokens
        first = tokens[0]
        for sc in tpl.shortcuts:
            sc_args = self._match_single_shortcut(sc, first)
            if sc_args is not None:
                return [*sc_args, *tokens[1:]]
        return tokens

    def _resolve_character_alias(
        self,
        tpl: MemeTemplateInfo,
        token: str,
        char_aliases: dict[str, str],
    ) -> str | None:
        if not token or not char_aliases:
            return None
        low = token.strip().lower()
        if not low:
            return None
        if low in char_aliases:
            return char_aliases[low]
        prefixes = sorted(
            {p.strip().lower() for p in [tpl.key, *tpl.keywords] if p and p.strip()},
            key=len,
            reverse=True,
        )
        for pref in prefixes:
            if low.startswith(pref) and len(low) > len(pref):
                sub = low[len(pref) :].strip()
                if sub in char_aliases:
                    return char_aliases[sub]
        return None

    def suggest_templates(
        self,
        query: str,
        *,
        limit: int = 3,
        allow_disabled: bool = False,
    ) -> list[MemeTemplateInfo]:
        """Return closest matching templates when an explicit /表情 lookup misses."""
        q = (query or "").strip().lower()
        if not q:
            return []
        pool = self.list_templates(only_enabled=not allow_disabled)
        if not pool:
            return []

        q_chars = set(q)
        scored: list[tuple[float, MemeTemplateInfo]] = []
        for tpl in pool:
            best_score = 0.0
            candidates = [tpl.key, *tpl.keywords]
            for cand in candidates:
                cl = (cand or "").strip().lower()
                if not cl:
                    continue
                ratio = difflib.SequenceMatcher(None, q, cl).ratio()
                shared = len(q_chars & set(cl))
                char_overlap = shared / max(len(q_chars), len(set(cl)), 1)
                sub_bonus = 0.25 if (q in cl or cl in q) else 0.0
                score = max(ratio, char_overlap * 0.85) + sub_bonus
                if score > best_score:
                    best_score = score
            if best_score >= 0.3:
                scored.append((best_score, tpl))
        scored.sort(key=lambda item: (-item[0], item[1].key))
        return [tpl for _, tpl in scored[: max(1, limit)]]

    @classmethod
    def template_member_capacity(cls, tpl: MemeTemplateInfo) -> int:
        """Return max number of member slots (avatar images or name text slots) a template supports."""
        avatar_slots = max(0, tpl.max_images)
        name_slots = len(cls._get_name_text_slots(tpl))
        return max(avatar_slots, name_slots)

    def max_enabled_member_capacity(self) -> int:
        enabled = self.list_templates(only_enabled=True)
        return max((self.template_member_capacity(t) for t in enabled), default=0)

    def inspect_random_meme_inputs(
        self,
        raw_args: str,
        *,
        at_user_ids: list[str] | None = None,
        extra_image_count: int = 0,
        linked_sender: str = "",
        has_linked_text: bool = False,
    ) -> tuple[int, bool]:
        """Estimate required member slots and whether custom/linked text is present before picking a random template."""
        accounts: list[str] = []
        if at_user_ids:
            for uid in at_user_ids:
                if uid and uid not in accounts:
                    accounts.append(uid)

        has_extra_text = has_linked_text
        seen_text = False
        for tok in self._safe_tokenize(raw_args):
            if "=" in tok and not tok.startswith("="):
                continue
            if tok.startswith("--"):
                continue
            resolved_acct = self.identity.resolve_account_token(tok)
            if not seen_text and resolved_acct:
                accounts.append(resolved_acct)
                continue
            seen_text = True
            has_extra_text = True

        if linked_sender and linked_sender not in accounts:
            accounts.insert(0, linked_sender)

        min_members = len(accounts) + max(0, extra_image_count)
        return min_members, has_extra_text

    def pick_random_template(
        self,
        *,
        chat_id: str = "",
        min_members: int = 0,
        prefer_text: bool = False,
    ) -> MemeTemplateInfo | None:
        enabled = self.list_templates(only_enabled=True)
        if not enabled:
            return None
        pool = enabled
        if min_members > 0:
            pool = [t for t in pool if self.template_member_capacity(t) >= min_members]
            if not pool:
                return None
        if prefer_text:
            text_pool = [t for t in pool if t.max_texts > 0]
            if text_pool:
                pool = text_pool

        cfg = self.config_mgr.config
        avoid_n = max(0, cfg.meme_engine.random_avoid_recent)
        picked = self.repo.pick_weighted_candidate(
            [("meme_template", t.key) for t in pool],
            chat_id=chat_id,
            avoid_recent=avoid_n,
            avoid_recent_days=cfg.commands.random_avoid_recent_days,
            unseen_weight=cfg.commands.random_unseen_weight,
            staleness_days=cfg.commands.random_staleness_days,
        )
        if not picked:
            return None
        by_key = {t.key: t for t in pool}
        chosen = by_key.get(picked[1]) or pool[0]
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

        tokens = self._expand_leading_shortcut(tpl, raw_args)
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

        char_opt = opt_by_key.get("character")
        raw_aliases = self.config_mgr.config.meme_engine.character_aliases or {}
        char_aliases = {
            str(k).strip().lower(): str(v).strip()
            for k, v in raw_aliases.items()
            if k and str(k).strip() and v and str(v).strip()
        }

        remaining: list[str] = []
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]

            # Step 1: Explicit option=value
            if "=" in tok and not tok.startswith("="):
                k_raw, v_raw = tok.split("=", 1)
                opt = opt_by_key.get(k_raw.strip().lstrip("-").lower())
                if opt is not None:
                    coerced = self._coerce_option_value(opt, v_raw.strip())
                    if coerced is not None:
                        result.options[opt.name] = coerced
                        idx += 1
                        continue

            low = tok.lstrip("-").lower()

            # Step 1b: Explicit --option value (from shortcuts or CLI flags)
            if tok.startswith("-") and low in opt_by_key and idx + 1 < len(tokens):
                opt = opt_by_key[low]
                if opt.type != "boolean":
                    coerced = self._coerce_option_value(opt, tokens[idx + 1].strip())
                    if coerced is not None:
                        result.options[opt.name] = coerced
                        idx += 2
                        continue

            # Step 2a: Valid option choice / boolean whitelist
            if low in choice_map:
                opt, canonical_choice = choice_map[low]
                if opt.name not in result.options:
                    result.options[opt.name] = canonical_choice
                    idx += 1
                    continue
            if low in bool_flags and tok.startswith("--"):
                opt = bool_flags[low]
                result.options[opt.name] = True
                idx += 1
                continue

            # Step 2a-bis: Configurable character alias lookup (e.g. 初音未来->miku, 冰川纱夜->纱夜)
            if (
                not remaining
                and char_opt is not None
                and char_opt.name not in result.options
                and char_aliases
            ):
                mapped_char = self._resolve_character_alias(tpl, tok, char_aliases)
                if mapped_char is not None:
                    coerced_char = self._coerce_option_value(char_opt, mapped_char)
                    if coerced_char is not None:
                        result.options[char_opt.name] = coerced_char
                        idx += 1
                        continue

            # Step 2b: Account recognition (supports avatars, name text slots, and quote-autofill templates)
            resolved_acct = self.identity.resolve_account_token(tok)
            account_cap = max(self.template_member_capacity(tpl), 1 if tpl.min_texts > 0 else 0)
            if (
                account_cap > 0
                and len(result.accounts) < account_cap
                and resolved_acct
                and not remaining
            ):
                result.accounts.append(resolved_acct)
                idx += 1
                continue

            # Step 3: Remaining text tokens
            remaining.append(tok)
            idx += 1

        if remaining:
            joined = " ".join(remaining).strip()
            if tpl.max_texts <= 0:
                if joined:
                    result.ignored_texts = [joined]
            elif tpl.max_texts > 1 and ("/" in joined or "|" in joined):
                sep = "|" if "|" in joined else "/"
                parts = [p.strip() for p in joined.split(sep) if p.strip()]
                result.texts = parts[: tpl.max_texts]
            elif joined:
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

    def _pick_random_distinct_member_account(
        self,
        *,
        exclude_canonicals: set[str],
        chat_id: str = "",
    ) -> str | None:
        """Pick an anti-repeat random group member outside already-selected equivalence groups."""
        groups = self.identity.list_member_groups()
        with_avatar = [
            g["canonical"]
            for g in groups
            if g.get("canonical") and g["canonical"] not in exclude_canonicals and g.get("has_avatar")
        ]
        pool = with_avatar or [
            g["canonical"]
            for g in groups
            if g.get("canonical") and g["canonical"] not in exclude_canonicals
        ]
        if not pool:
            return None
        cfg = self.config_mgr.config
        picked = self.repo.pick_weighted_candidate(
            [("meme_member", c) for c in pool],
            chat_id=chat_id,
            avoid_recent=min(cfg.commands.random_avoid_recent_window, max(0, len(pool) - 1)),
            avoid_recent_days=cfg.commands.random_avoid_recent_days,
            unseen_weight=cfg.commands.random_unseen_weight,
            staleness_days=cfg.commands.random_staleness_days,
        )
        return picked[1] if picked else random.choice(pool)

    # Required-text templates (min_texts >= 1) whose specific text slot indices expect a member name rather than a quote
    _NAME_TEXT_SLOTS: dict[str, frozenset[int]] = {
        "certificate": frozenset({0}),
        "admission_letter": frozenset({0}),
        "fanatic": frozenset({0}),
        "jinhsi": frozenset({0}),
        "atri_pillow": frozenset({0}),
        "bully_me": frozenset({0}),
    }

    @classmethod
    def _get_name_text_slots(cls, tpl: MemeTemplateInfo) -> set[int]:
        slots = set(cls._NAME_TEXT_SLOTS.get(tpl.key, frozenset()))
        for opt in tpl.options:
            if opt.name.lower() == "name" and "第一段文字" in (opt.description or ""):
                slots.add(0)
        return slots

    def autofill_missing_texts(
        self,
        tpl: MemeTemplateInfo,
        texts: list[str],
        target_accounts: list[str],
        *,
        chat_id: str = "",
    ) -> list[str]:
        """Fill missing required text slots (min_texts >= 1) with member names (for name slots) or distinct anti-repeat quotes.

        Templates with min_texts == 0 are left untouched so the meme engine can apply its native
        images[0].name or built-in default text.
        """
        if tpl.max_texts <= 0:
            return []
        out = list(texts)[: tpl.max_texts]
        needed = tpl.min_texts
        cfg = self.config_mgr.config
        if not cfg.meme_engine.autofill_quote_text or len(out) >= needed:
            return out[: tpl.max_texts]

        name_slots = self._get_name_text_slots(tpl)
        used_seqs: set[int] = set()
        exhausted_accounts: set[str] = set()
        acct_cursor = 0
        name_cursor = 0
        global_exhausted = False

        while len(out) < needed:
            slot_idx = len(out)
            if slot_idx in name_slots:
                if target_accounts:
                    acct = target_accounts[name_cursor % len(target_accounts)]
                    name_cursor += 1
                    disp = self.identity.get_display_name(acct, fallback=acct)
                    if disp:
                        out.append(disp)
                        continue
                fallback_name = tpl.default_texts[slot_idx] if slot_idx < len(tpl.default_texts) else "..."
                out.append(fallback_name)
                continue

            picked_text = ""
            # Pass 1: cycle through target accounts for distinct quotes
            if target_accounts:
                while len(exhausted_accounts) < len(target_accounts):
                    acct = target_accounts[acct_cursor % len(target_accounts)]
                    acct_cursor += 1
                    if acct in exhausted_accounts:
                        continue
                    members = self.identity.get_group_members(acct)
                    quote = self.repo.get_random_text_quote_for_accounts(
                        members,
                        chat_id=chat_id,
                        avoid_recent=cfg.commands.random_avoid_recent_window,
                        avoid_recent_days=cfg.commands.random_avoid_recent_days,
                        unseen_weight=cfg.commands.random_unseen_weight,
                        staleness_days=cfg.commands.random_staleness_days,
                        exclude_seqs=used_seqs,
                    )
                    if quote and quote.content.strip():
                        used_seqs.add(quote.seq)
                        picked_text = quote.content.strip()[:60]
                        break
                    exhausted_accounts.add(acct)

            # Pass 2: fall back to global group text quote pool
            if not picked_text and not global_exhausted:
                quote = self.repo.get_random_text_quote(
                    chat_id=chat_id,
                    avoid_recent=cfg.commands.random_avoid_recent_window,
                    avoid_recent_days=cfg.commands.random_avoid_recent_days,
                    unseen_weight=cfg.commands.random_unseen_weight,
                    staleness_days=cfg.commands.random_staleness_days,
                    exclude_seqs=used_seqs,
                )
                if quote and quote.content.strip():
                    used_seqs.add(quote.seq)
                    picked_text = quote.content.strip()[:60]
                else:
                    global_exhausted = True

            if picked_text:
                out.append(picked_text)
            elif slot_idx < len(tpl.default_texts):
                out.append(tpl.default_texts[slot_idx])
            else:
                out.append("...")

        return out[: tpl.max_texts]

    async def render_meme(
        self,
        key: str,
        *,
        accounts: list[str] | None = None,
        extra_images: list[bytes] | None = None,
        texts: list[str] | None = None,
        options: dict[str, Any] | None = None,
        fallback_sender: str = "",
        chat_id: str = "",
    ) -> Path:
        """Render meme image via meme-generator-rs or mock engine under single-concurrency lock."""
        tpl = self.get_template(key)
        if not tpl:
            raise ValueError(f"未找到表情模板: {key}")

        accts = list(accounts or [])
        if not accts and tpl.min_images > 0 and fallback_sender and not extra_images:
            accts.append(fallback_sender)

        # Resolve images: explicit uploads first, then HD Lanczos avatars for equivalence groups
        # Each tuple stores (display_name, png_bytes) so meme-generator-rs receives real member names
        image_payloads: list[tuple[str, bytes]] = []
        for idx, raw in enumerate(extra_images or []):
            if len(image_payloads) >= tpl.max_images:
                break
            image_payloads.append((f"image_{idx + 1}", raw))

        for acct in accts:
            if len(image_payloads) >= tpl.max_images:
                break
            avatar_img = await asyncio.to_thread(self.identity.load_avatar_image, acct, 256)
            if avatar_img is None:
                avatar_img = self._make_fallback_avatar(acct, 256)
            buf = io.BytesIO()
            avatar_img.save(buf, format="PNG")
            disp = self.identity.get_display_name(acct, fallback=acct)
            image_payloads.append((disp, buf.getvalue()))

        # Ensure min_images satisfied:
        # - Slot 1 (if not already provided) uses fallback_sender;
        # - Remaining slots pick distinct random group members (never cloning the same person when others exist).
        effective_accounts = list(accts)
        used_canonicals = {self.identity.resolve_canonical(a) for a in effective_accounts if a}
        while len(image_payloads) < tpl.min_images:
            acct = ""
            if not image_payloads and fallback_sender:
                acct = fallback_sender
            else:
                picked_member = self._pick_random_distinct_member_account(
                    exclude_canonicals=used_canonicals,
                    chat_id=chat_id,
                )
                if picked_member:
                    acct = picked_member
                elif fallback_sender and self.identity.resolve_canonical(fallback_sender) not in used_canonicals:
                    acct = fallback_sender
                else:
                    acct = fallback_sender or f"user_{len(image_payloads) + 1}"
            used_canonicals.add(self.identity.resolve_canonical(acct))
            if acct not in effective_accounts:
                effective_accounts.append(acct)
            avatar_img = (await asyncio.to_thread(self.identity.load_avatar_image, acct, 256)) or self._make_fallback_avatar(acct, 256)
            buf = io.BytesIO()
            avatar_img.save(buf, format="PNG")
            disp = self.identity.get_display_name(acct, fallback=acct)
            image_payloads.append((disp, buf.getvalue()))

        final_texts = self.autofill_missing_texts(
            tpl,
            list(texts or []),
            effective_accounts or ([fallback_sender] if fallback_sender else []),
            chat_id=chat_id,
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
            if self.active_backend == "inprocess":
                return await asyncio.to_thread(
                    self._render_inprocess_sync,
                    tpl,
                    image_payloads,
                    final_texts,
                    final_opts,
                )
            if self.active_backend == "py_http":
                return await self._render_py_http_meme(tpl, image_payloads, final_texts, final_opts)
            return await self._render_rs_meme(tpl, image_payloads, final_texts, final_opts)

    @staticmethod
    def _merge_default_options(tpl: MemeTemplateInfo, overrides: dict[str, Any]) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for opt in tpl.options:
            if opt.default is not None:
                merged[opt.name] = opt.default
        for k, v in overrides.items():
            if v is not None:
                merged[k] = v
        return merged

    @staticmethod
    def _parse_text_too_long_error(resp_text: str) -> tuple[bool, str]:
        """Detect meme-generator-rs code 560 (Text is too long) and return (is_too_long, offending_text)."""
        raw = resp_text or ""
        try:
            payload = json.loads(raw)
        except Exception:
            payload = None
        if isinstance(payload, dict):
            code = payload.get("code")
            msg = str(payload.get("message") or payload.get("detail") or "")
            data = payload.get("data")
            offending = str(data.get("text") or "") if isinstance(data, dict) else ""
            if code == 560 or "text is too long" in msg.lower() or "文字过长" in msg:
                return True, offending
        low = raw.lower()
        if "text is too long" in low or "文字过长" in raw:
            return True, ""
        return False, ""

    @staticmethod
    def _shorten_text_for_retry(text: str) -> str | None:
        """Progressively shorten an overlong meme text while keeping readability."""
        core = text.rstrip("…").rstrip(".")
        if not core:
            core = text
        n = len(core)
        if n <= 1:
            return None
        next_len = max(1, min(n - 1, int(n * 0.7)))
        if next_len >= 4:
            return core[: next_len - 1] + "…"
        return core[:next_len]

    @classmethod
    def _truncate_texts_for_retry(cls, current_texts: list[str], offending: str = "") -> list[str] | None:
        """Return a new text list with the offending (or longest) entry shortened, or None if impossible."""
        if not current_texts:
            return None
        target_idx = -1
        if offending:
            for i, t in enumerate(current_texts):
                if t == offending:
                    target_idx = i
                    break
        if target_idx < 0:
            target_idx = max(range(len(current_texts)), key=lambda i: len(current_texts[i]))
        shortened = cls._shorten_text_for_retry(current_texts[target_idx])
        if shortened is None or shortened == current_texts[target_idx]:
            return None
        updated = list(current_texts)
        updated[target_idx] = shortened
        return updated

    @staticmethod
    def _detect_ext(data: bytes, content_type: str = "") -> str:
        ct = (content_type or "").lower()
        if "gif" in ct or data.startswith((b"GIF87a", b"GIF89a")):
            return ".gif"
        if "webp" in ct or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            return ".webp"
        if "jpeg" in ct or "jpg" in ct or data.startswith(b"\xff\xd8\xff"):
            return ".jpg"
        return ".png"

    async def _render_rs_meme(
        self,
        tpl: MemeTemplateInfo,
        image_payloads: list[tuple[str, bytes]],
        texts: list[str],
        options: dict[str, Any],
    ) -> Path:
        """Render via official meme-generator-rs HTTP API:
        1) POST /image/upload/multipart -> {image_id}
        2) POST /memes/{key} JSON {images:[{name,id}], texts, options} -> {image_id}
        3) GET /image/{image_id} -> binary image bytes
        """
        base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
        timeout = self.config_mgr.config.meme_engine.timeout_seconds
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            uploaded_refs: list[dict[str, str]] = []
            for idx, (disp_name, data) in enumerate(image_payloads):
                up = await client.post(
                    f"{base}/image/upload/multipart",
                    files={"file": (f"img_{idx}.png", data, "image/png")},
                )
                if not up.is_success:
                    raise RuntimeError(f"meme-generator-rs 上传图片失败 ({up.status_code}): {up.text[:200]}")
                img_id = str(up.json().get("image_id") or "")
                if not img_id:
                    raise RuntimeError("meme-generator-rs 上传图片未返回 image_id")
                uploaded_refs.append({"name": disp_name or f"user_{idx + 1}", "id": img_id})

            attempt_texts = list(texts)
            resp: httpx.Response | None = None
            for _attempt in range(9):
                req_json = {
                    "images": uploaded_refs,
                    "texts": attempt_texts,
                    "options": options,
                }
                resp = await client.post(f"{base}/memes/{tpl.key}", json=req_json)
                if resp.is_success:
                    break
                is_too_long, offending = self._parse_text_too_long_error(resp.text)
                if not is_too_long:
                    break
                next_texts = self._truncate_texts_for_retry(attempt_texts, offending)
                if next_texts is None:
                    break
                logger.info(
                    "meme-generator-rs %s text too long; retrying with shortened text (%s -> %s)",
                    tpl.key,
                    attempt_texts,
                    next_texts,
                )
                attempt_texts = next_texts
            assert resp is not None
            if not resp.is_success:
                raise RuntimeError(f"meme-generator-rs 渲染失败 ({resp.status_code}): {resp.text[:200]}")

            ctype = resp.headers.get("content-type", "")
            if "application/json" in ctype.lower():
                result_id = str(resp.json().get("image_id") or "")
                if not result_id:
                    raise RuntimeError(f"meme-generator-rs 渲染响应缺少 image_id: {resp.text[:200]}")
                img_resp = await client.get(f"{base}/image/{result_id}")
                if not img_resp.is_success:
                    raise RuntimeError(f"meme-generator-rs 获取渲染图失败 ({img_resp.status_code})")
                img_bytes = img_resp.content
                img_ctype = img_resp.headers.get("content-type", "")
            else:
                img_bytes = resp.content
                img_ctype = ctype

            ext = self._detect_ext(img_bytes, img_ctype)
            out = self.media_store.make_temp_output_path(f"meme_{tpl.key}", ext)
            out.write_bytes(img_bytes)
            return out

    async def _render_py_http_meme(
        self,
        tpl: MemeTemplateInfo,
        image_payloads: list[tuple[str, bytes]],
        texts: list[str],
        options: dict[str, Any],
    ) -> Path:
        """Render via legacy Python meme-generator FastAPI server (POST /memes/{key}/ multipart)."""
        base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
        timeout = self.config_mgr.config.meme_engine.timeout_seconds
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            attempt_texts = list(texts)
            resp: httpx.Response | None = None
            for _attempt in range(9):
                files = [("images", (f"img_{i}.png", data, "image/png")) for i, (_, data) in enumerate(image_payloads)]
                data_fields: list[tuple[str, str]] = [("texts", t) for t in attempt_texts]
                if options:
                    data_fields.append(("args", json.dumps(options, ensure_ascii=False)))
                resp = await client.post(f"{base}/memes/{tpl.key}/", files=files, data=data_fields, follow_redirects=True)
                if resp.is_success:
                    break
                is_too_long, offending = self._parse_text_too_long_error(resp.text)
                if not is_too_long:
                    break
                next_texts = self._truncate_texts_for_retry(attempt_texts, offending)
                if next_texts is None:
                    break
                attempt_texts = next_texts
            assert resp is not None
            if not resp.is_success:
                raise RuntimeError(f"meme-generator (Python HTTP) 渲染失败 ({resp.status_code}): {resp.text[:200]}")

            img_bytes = resp.content
            ext = self._detect_ext(img_bytes, resp.headers.get("content-type", ""))
            out = self.media_store.make_temp_output_path(f"meme_{tpl.key}", ext)
            out.write_bytes(img_bytes)
            return out

    def _render_inprocess_sync(
        self,
        tpl: MemeTemplateInfo,
        image_payloads: list[tuple[str, bytes]],
        texts: list[str],
        options: dict[str, Any],
    ) -> Path:
        """Optional in-process call if meme_generator is installed directly in the current Python venv."""
        import meme_generator  # type: ignore[import-not-found]

        meme = meme_generator.get_meme(tpl.key)
        if meme is None:
            raise RuntimeError(f"进程内未找到表情模板: {tpl.key}")

        if hasattr(meme, "generate"):
            # meme_generator_py (Rust Python bindings)
            rs_images = [meme_generator.Image(name=n, data=d) for n, d in image_payloads]
            raw = meme.generate(rs_images, texts, options)
        else:
            # Legacy Python meme_generator callable
            raw_res = meme(images=[d for _, d in image_payloads], texts=texts, args=options)
            raw = raw_res.getvalue() if hasattr(raw_res, "getvalue") else bytes(raw_res)

        ext = self._detect_ext(raw)
        out = self.media_store.make_temp_output_path(f"meme_{tpl.key}", ext)
        out.write_bytes(raw)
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

        max_age = self.config_mgr.config.meme_engine.preview_cache_hours * 3600
        if not force_rebuild:
            for ext in (".gif", ".webp", ".png", ".jpg"):
                candidate = self.preview_dir / f"{key}{ext}"
                if candidate.exists() and (time.time() - candidate.stat().st_mtime) < max_age:
                    return candidate

        if not self.using_mock and not tpl.is_mock and self.active_backend in ("rs_http", "py_http"):
            base = self.config_mgr.config.meme_engine.base_url.rstrip("/")
            try:
                async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
                    resp = await client.get(f"{base}/memes/{key}/preview")
                    if resp.is_success:
                        ctype = resp.headers.get("content-type", "")
                        if "application/json" in ctype.lower():
                            img_id = str(resp.json().get("image_id") or "")
                            if img_id:
                                img_resp = await client.get(f"{base}/image/{img_id}")
                                if img_resp.is_success:
                                    img_bytes = img_resp.content
                                    ext = self._detect_ext(img_bytes, img_resp.headers.get("content-type", ""))
                                    out = self.preview_dir / f"{key}{ext}"
                                    out.write_bytes(img_bytes)
                                    return out
                        else:
                            img_bytes = resp.content
                            ext = self._detect_ext(img_bytes, ctype)
                            out = self.preview_dir / f"{key}{ext}"
                            out.write_bytes(img_bytes)
                            return out
            except Exception:
                pass

        rendered = await self.render_meme(
            key,
            accounts=["demo_a", "demo_b"][: max(1, tpl.min_images)],
            texts=tpl.default_texts[: max(1, tpl.min_texts)] if tpl.default_texts else [],
        )
        out = self.preview_dir / f"{key}{rendered.suffix or '.png'}"
        out.write_bytes(rendered.read_bytes())
        return out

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
            "backend": self.config_mgr.config.meme_engine.backend,
            "active_backend": self.active_backend,
            "engine_version": self.engine_version,
            "base_url": self.config_mgr.config.meme_engine.base_url,
            "mock_mode": self.config_mgr.config.meme_engine.mock_mode,
            "using_mock": self.using_mock,
            "engine_online": self.engine_online,
            "total_templates": len(templates),
            "enabled_templates": len([t for t in templates if t.enabled]),
        }
