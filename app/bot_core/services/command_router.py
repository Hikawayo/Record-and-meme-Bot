"""Unified command router implementing all 13 V1 chat commands with recent-message context cache."""

from __future__ import annotations

import asyncio
import logging
import random
import re
from collections import OrderedDict
from datetime import date
from typing import Any

from bot_core.config import ConfigManager
from bot_core.models import BridgeEvent, CollectionItemModel, RecordModel
from bot_core.services.bridge_client import BridgeClient
from bot_core.services.card_renderer import CardRenderer
from bot_core.services.collection_service import CollectionService
from bot_core.services.governance import GovernanceService
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.services.meme_service import MemeService
from bot_core.storage.database import now_sent_at_ms
from bot_core.storage.repositories import Repository, normalize_remark

logger = logging.getLogger(__name__)


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


class CommandRouter:
    """Dispatches standard BridgeEvents across all V1 commands with configurable aliases and replies."""

    def __init__(
        self,
        *,
        config_mgr: ConfigManager,
        repo: Repository,
        identity: IdentityService,
        media_store: MediaStore,
        card_renderer: CardRenderer,
        meme_service: MemeService,
        collection_service: CollectionService,
        governance: GovernanceService,
        bridge: BridgeClient,
    ) -> None:
        self.config_mgr = config_mgr
        self.repo = repo
        self.identity = identity
        self.media_store = media_store
        self.card_renderer = card_renderer
        self.meme_service = meme_service
        self.collection_service = collection_service
        self.governance = governance
        self.bridge = bridge
        self._recent_messages: OrderedDict[str, BridgeEvent] = OrderedDict()
        self._recent_images_by_name: OrderedDict[str, BridgeEvent] = OrderedDict()
        self._max_recent = 5000
        self._pending_recall_tasks: set[asyncio.Task[Any]] = set()

    def cancel_pending_recalls(self) -> None:
        for task in list(self._pending_recall_tasks):
            if not task.done():
                task.cancel()
        self._pending_recall_tasks.clear()

    def cache_message(self, event: BridgeEvent) -> None:
        if event.message_id:
            self._recent_messages[event.message_id] = event
            self._recent_messages.move_to_end(event.message_id)
            while len(self._recent_messages) > self._max_recent:
                self._recent_messages.popitem(last=False)

        # Also index image segments by basename so reply_to placeholders like "[图片] XXX.png" can recover the image
        for seg in event.image_segments():
            raw_fp = (seg.file_path or "").replace("\\", "/")
            fname = raw_fp.rsplit("/", 1)[-1].strip().lower() if raw_fp else ""
            if fname:
                self._recent_images_by_name[fname] = event
                self._recent_images_by_name.move_to_end(fname)
                while len(self._recent_images_by_name) > self._max_recent:
                    self._recent_images_by_name.popitem(last=False)

    def get_cached_message(self, msg_id: str) -> BridgeEvent | None:
        return self._recent_messages.get(msg_id)

    @staticmethod
    def _alias_set(aliases: list[str]) -> set[str]:
        return {a.strip().lower() for a in aliases if a and a.strip()}

    @staticmethod
    def _render_reply(template_str: str, **kwargs: Any) -> str:
        raw = (template_str or "").strip()
        if not raw:
            return ""
        variants = [v.strip() for v in raw.replace("｜", "|").split("|") if v.strip()]
        if not variants:
            return ""
        chosen = random.choice(variants)
        try:
            return chosen.format_map(_SafeFormatDict(kwargs))
        except Exception:
            return chosen

    def _strip_prefix(self, text: str) -> tuple[bool, str]:
        stripped = text.strip()
        for p in self.config_mgr.config.commands.prefixes:
            if p and stripped.startswith(p):
                return True, stripped[len(p) :].strip()
        return False, stripped

    async def handle_event(self, event: BridgeEvent, *, source: str = "bridge") -> dict[str, Any]:
        """Entry point for both real Bridge WS events and offline Simulator events."""
        if event.event_type != "message":
            return {"handled": False, "reason": "non_message"}

        # Cache every incoming message and observe active participants so new members/nicknames resolve
        self.cache_message(event)
        if event.sender.user_id:
            self.identity.observe_member(event.sender.user_id, event.sender.nickname)
        for seg in event.at_segments():
            if seg.user_id:
                self.identity.observe_member(seg.user_id, seg.nickname)

        # Governance pre-checks
        if not self.governance.check_and_mark_dedup(event.message_id):
            return {"handled": False, "reason": "duplicate_msg_id"}
        if source != "simulator" and self.governance.is_stale_message(event):
            return {"handled": False, "reason": "stale_message"}

        raw_text = event.plain_text()
        if not raw_text:
            return {"handled": False, "reason": "empty_text"}

        cmds_cfg = self.config_mgr.config.commands
        replies_cfg = cmds_cfg.replies

        # 1. Reply-based record command (no prefix needed, matches configurable synonyms)
        if event.reply_to is not None:
            record_match = self._match_record_synonym(raw_text)
            if record_match is not None:
                if source != "simulator" and self.governance.is_quiet_hours():
                    if self.governance.should_send_quiet_notice(event.chat_id):
                        q_msg = self._render_reply(replies_cfg.quiet_hours_notice)
                        if q_msg:
                            await self.bridge.send_text(event.chat_id, q_msg, source=source)
                    return {"handled": False, "reason": "quiet_hours"}
                if source != "simulator" and not self.governance.check_group_cooldown(event.chat_id):
                    if self.governance.should_send_cooldown_notice(event.chat_id):
                        c_msg = self._render_reply(replies_cfg.cooldown_notice)
                        if c_msg:
                            await self.bridge.send_text(event.chat_id, c_msg, source=source)
                    return {"handled": False, "reason": "group_cooldown"}
                pure_image, remark = record_match
                return await self._cmd_record(event, pure_image=pure_image, remark=remark, source=source)

        has_prefix, body = self._strip_prefix(raw_text)
        if not has_prefix or not body:
            if source != "simulator" and self.governance.is_quiet_hours():
                return {"handled": False, "reason": "quiet_hours"}
            return {"handled": False, "reason": "no_prefix"}

        parts = body.split(maxsplit=1)
        cmd = parts[0]
        cmd_lower = cmd.lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

        custom_aliases = self._alias_set(cmds_cfg.custom_pool_aliases)
        add_coll_aliases = self._alias_set(cmds_cfg.add_collection_aliases)
        query_aliases = self._alias_set(cmds_cfg.query_aliases)
        remark_aliases = self._alias_set(cmds_cfg.remark_aliases)
        delete_aliases = self._alias_set(cmds_cfg.delete_aliases)
        random_aliases = self._alias_set(cmds_cfg.random_aliases)
        daily_aliases = self._alias_set(cmds_cfg.daily_quote_aliases)
        lb_aliases = self._alias_set(cmds_cfg.leaderboard_aliases)
        help_aliases = self._alias_set(cmds_cfg.help_aliases)
        quota_aliases = self._alias_set(cmds_cfg.quota_aliases)
        meme_list_aliases = self._alias_set(cmds_cfg.meme_list_aliases)
        random_meme_aliases = self._alias_set(cmds_cfg.random_meme_aliases)
        explicit_meme_aliases = self._alias_set(cmds_cfg.explicit_meme_aliases)

        known_builtin = (
            cmd_lower in add_coll_aliases
            or cmd_lower in query_aliases
            or cmd_lower in remark_aliases
            or cmd_lower in delete_aliases
            or cmd_lower in random_aliases
            or cmd_lower in daily_aliases
            or cmd_lower in lb_aliases
            or cmd_lower in help_aliases
            or cmd_lower in quota_aliases
            or cmd_lower in meme_list_aliases
            or cmd_lower in random_meme_aliases
            or cmd_lower in explicit_meme_aliases
            or (cmd_lower in custom_aliases and not rest)
        )
        if (
            not known_builtin
            and self.meme_service.match_template(cmd, exact_only=True) is None
            and self.meme_service.match_shortcut(cmd) is None
        ):
            if source != "simulator" and self.governance.is_quiet_hours():
                return {"handled": False, "reason": "quiet_hours"}
            return {"handled": False, "reason": "unmatched_direct_meme_silent"}

        if source != "simulator" and self.governance.is_quiet_hours():
            if self.governance.should_send_quiet_notice(event.chat_id):
                q_msg = self._render_reply(replies_cfg.quiet_hours_notice)
                if q_msg:
                    await self.bridge.send_text(event.chat_id, q_msg, source=source)
            return {"handled": False, "reason": "quiet_hours"}

        if source != "simulator" and not self.governance.check_group_cooldown(event.chat_id):
            if self.governance.should_send_cooldown_notice(event.chat_id):
                c_msg = self._render_reply(replies_cfg.cooldown_notice)
                if c_msg:
                    await self.bridge.send_text(event.chat_id, c_msg, source=source)
            return {"handled": False, "reason": "group_cooldown"}

        # 2. /添加合集 <名称或账号> (requires reply_to)
        if cmd_lower in add_coll_aliases:
            return await self._cmd_add_collection(event, rest, source=source)

        # 3. /查询 <序号或关键词> [带头] [原图]
        if cmd_lower in query_aliases:
            return await self._cmd_query(event, rest, source=source)

        # 3b. /备注 [序号] <关键词1|关键词2> (overwrites remark)
        if cmd_lower in remark_aliases:
            return await self._cmd_remark(event, rest, source=source)

        # 4. /删除 <序号> (admin only)
        if cmd_lower in delete_aliases:
            return await self._cmd_delete(event, rest, source=source)

        # 5. /随机图片, /随机照片, and configured custom_pool_aliases (HARD ISOLATION: custom pool ONLY)
        if cmd_lower in custom_aliases and not rest:
            return await self._cmd_random_custom_pool(event, source=source)

        # 6. /随机 or /随机 <合集名/账号/关键词> & /今日一典
        if cmd_lower in random_aliases:
            if not rest:
                return await self._cmd_random_quote_pool(event, source=source)
            return await self._cmd_random_collection(event, rest, source=source)

        if cmd_lower in daily_aliases:
            return await self._cmd_daily_quote(event, source=source)

        # 7. /排行榜 [条数]
        if cmd_lower in lb_aliases:
            return await self._cmd_leaderboard(event, rest, source=source)

        # 8. /help
        if cmd_lower in help_aliases:
            return await self._cmd_help(event, source=source)

        # 9. /查余额 / /查额度 / /查限额
        if cmd_lower in quota_aliases:
            return await self._cmd_quota(event, source=source)

        # 10. /表情列表 / /表情list
        if cmd_lower in meme_list_aliases:
            return await self._cmd_meme_list(event, source=source)

        # 11. /随机表情 [账号...] [文字]
        if cmd_lower in random_meme_aliases:
            return await self._cmd_random_meme(event, rest, source=source)

        # 12. /表情 <词> [账号...] [文字]
        if cmd_lower in explicit_meme_aliases:
            return await self._cmd_explicit_meme(event, rest, source=source)

        # 13. Direct /<表情词> [账号...] [文字] (silent if unmatched!)
        return await self._cmd_direct_meme(event, cmd, rest, source=source)

    def _match_record_synonym(self, text: str) -> tuple[bool, str] | None:
        """Return None if not a record command; otherwise (pure_image, remark).

        Requires whitespace or a recognized separator/pure-image token right after the
        synonym so casual replies like "记录这个干嘛" never false-trigger.
        """
        cmds = self.config_mgr.config.commands
        clean = text.strip()
        # Allow optional prefix before synonym as well
        for p in cmds.prefixes:
            if p and clean.startswith(p):
                clean = clean[len(p) :].strip()
                break
        pure_kw = cmds.pure_image_keyword.strip()
        sep_chars = "|｜,，、;；/"
        kw_esc = re.escape(pure_kw) if pure_kw else ""
        pure_pat = (
            re.compile(
                rf"(?:\[{kw_esc}\]|\({kw_esc}\)|（{kw_esc}）|「{kw_esc}」|【{kw_esc}】)"
                rf"|(?:(?:^|(?<=[\s{sep_chars}])){kw_esc}(?=$|[\s{sep_chars}]))"
            )
            if pure_kw
            else None
        )
        for syn in sorted((s.strip() for s in cmds.record_synonyms if s.strip()), key=len, reverse=True):
            if clean == syn:
                return (False, "")
            if clean.startswith(syn):
                rest_raw = clean[len(syn) :]
                if not rest_raw:
                    return (False, "")
                starts_with_boundary = rest_raw[0].isspace() or rest_raw[0] in sep_chars
                starts_with_pure = bool(pure_pat and pure_pat.match(rest_raw))
                if not starts_with_boundary and not starts_with_pure:
                    continue
                tail = rest_raw.strip()
                if not tail:
                    return (False, "")
                if pure_pat and pure_pat.search(tail):
                    rem = pure_pat.sub("", tail)
                    rem = re.sub(rf"\s*([{sep_chars}])\s*(?:\1\s*)+", r"\1", rem)
                    rem = re.sub(rf"^\s*[{sep_chars}]+\s*", "", rem)
                    rem = re.sub(rf"\s*[{sep_chars}]+\s*$", "", rem)
                    rem = re.sub(r"[ \t]{2,}", " ", rem).strip()
                    return (True, rem)
                tail = re.sub(rf"^\s*[{sep_chars}]+\s*", "", tail).strip()
                return (False, tail)
        return None

    _IMAGE_PLACEHOLDER_INLINE_RE = re.compile(
        r"\[(?:图片|image|img)\]\s*([^\s\[\]]+\.(?:png|jpe?g|gif|webp|bmp|jfif|heic|heif|avif|tiff?|ico|svg))",
        re.IGNORECASE,
    )
    _IMAGE_PLACEHOLDER_FULL_RE = re.compile(
        r"^\[(?:图片|image|img)\]\s*"
        r"(.+\.(?:png|jpe?g|gif|webp|bmp|jfif|heic|heif|avif|tiff?|ico|svg)"
        r"|(?:[^\s\[\]]*[/\\])?[0-9a-f]{8,}(?:-[0-9a-f]{4,}){0,4})$",
        re.IGNORECASE,
    )

    @classmethod
    def _strip_image_placeholders(cls, text: str) -> tuple[str, str]:
        """Strip Bridge image placeholders like '[图片] XXX.png' from anywhere in text.

        Returns ``(cleaned_text, first_filename)``.
        """
        s = (text or "").strip()
        if not s:
            return "", ""

        matches = list(cls._IMAGE_PLACEHOLDER_INLINE_RE.finditer(s))
        if matches:
            first_candidate = matches[0].group(1).strip().replace("\\", "/")
            first_fname = first_candidate.rsplit("/", 1)[-1].strip()
            cleaned = cls._IMAGE_PLACEHOLDER_INLINE_RE.sub("", s)
            cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
            cleaned = "\n".join(line.strip() for line in cleaned.splitlines()).strip()
            return cleaned, first_fname

        m_full = cls._IMAGE_PLACEHOLDER_FULL_RE.match(s)
        if m_full:
            candidate = m_full.group(1).strip().replace("\\", "/")
            fname = candidate.rsplit("/", 1)[-1].strip()
            return "", fname

        return s, ""

    @classmethod
    def _extract_image_placeholder_filename(cls, text: str) -> str:
        """Detect Bridge image text placeholders such as '[图片] 7E90....png' and extract the filename."""
        _, fname = cls._strip_image_placeholders(text)
        return fname

    def _resolve_quoted_payload(self, event: BridgeEvent) -> dict[str, Any]:
        """Combine event.reply_to with cached original message to recover image/text/sender/sent_at."""
        assert event.reply_to is not None
        rep = event.reply_to
        cached = self.get_cached_message(rep.message_id) if rep.message_id else None

        # Check extra fields that some Bridge versions attach directly on reply_to
        rep_extra = rep.model_extra or {}
        img_path = rep.image_path or str(rep_extra.get("file_path") or "")
        img_url = rep.image_url or str(rep_extra.get("url") or "")
        if not img_path and not img_url and isinstance(rep_extra.get("segments"), list):
            for seg in rep_extra["segments"]:
                if isinstance(seg, dict) and seg.get("type") == "image":
                    img_path = str(seg.get("file_path") or "")
                    img_url = str(seg.get("url") or "")
                    if img_path or img_url:
                        break

        text, placeholder_fname = self._strip_image_placeholders(rep.text)
        if cached is None and placeholder_fname:
            cached = self._recent_images_by_name.get(placeholder_fname.lower())

        sender_id = rep.sender_id or (cached.sender.user_id if cached else "")
        sender_name = rep.sender_nickname or (cached.sender.nickname if cached else "")
        if not sender_name and sender_id:
            sender_name = self.identity.get_display_name(sender_id)
        sent_at = rep.sent_at or (cached.timestamp_ms() if cached else 0) or event.timestamp_ms() or now_sent_at_ms()

        if cached is not None:
            imgs = cached.image_segments()
            if imgs and not img_path and not img_url:
                img_path = imgs[0].file_path
                img_url = imgs[0].url
            if not text:
                text = cached.plain_text()

        # Last-chance lookup in local media_store if placeholder filename already exists locally
        if not img_path and not img_url and placeholder_fname:
            resolved_local = self.media_store.resolve_path(placeholder_fname)
            if resolved_local and resolved_local.exists():
                img_path = str(resolved_local)

        return {
            "message_id": rep.message_id,
            "sender_id": sender_id,
            "sender_name": sender_name,
            "sent_at": sent_at,
            "image_path": img_path,
            "image_url": img_url,
            "text": text,
            "is_image_placeholder": bool(placeholder_fname),
        }

    # ------------------------------------------------------------------
    # Command Handlers
    # ------------------------------------------------------------------

    async def _cmd_record(
        self,
        event: BridgeEvent,
        *,
        pure_image: bool,
        remark: str = "",
        source: str,
    ) -> dict[str, Any]:
        quoted = self._resolve_quoted_payload(event)
        no_card = 1 if pure_image else 0
        clean_remark = (remark or "").strip()

        if quoted["image_path"] or quoted["image_url"]:
            try:
                res = await self.media_store.ingest_record_image(
                    file_path=quoted["image_path"],
                    url=quoted["image_url"],
                    msg_id=quoted["message_id"],
                    sender=quoted["sender_id"],
                    sender_name=quoted["sender_name"],
                    group_id=event.chat_id,
                    sent_at=quoted["sent_at"],
                    recorder=event.sender.user_id,
                    recorder_name=event.sender.nickname,
                    no_card=no_card,
                    content=quoted["text"],
                    remark=clean_remark,
                )
            except Exception as exc:
                await self.bridge.send_text(event.chat_id, f"记录图片失败：{exc}", source=source)
                return {"handled": True, "command": "record", "error": str(exc)}

            self.identity.rebuild_index()
            replies_cfg = self.config_mgr.config.commands.replies
            merged_remark = (res.record.remark if res.record else clean_remark).strip()
            remark_hint = f"（备注：{merged_remark}）" if clean_remark and merged_remark else ""
            pure_upgrade_hint = "（已切换为纯图片模式，后续默认直出原图）" if res.pure_image_upgraded else ""
            if res.status == "duplicate_exact":
                msg = (
                    self._render_reply(
                        replies_cfg.record_image_duplicate,
                        seq=res.seq,
                        hits=res.hit_count,
                        remark=merged_remark,
                        remark_hint=remark_hint,
                    )
                    + pure_upgrade_hint
                )
            elif res.status == "hd_replaced":
                msg = (
                    self._render_reply(
                        replies_cfg.record_image_hd,
                        seq=res.seq,
                        hits=res.hit_count,
                        remark=merged_remark,
                        remark_hint=remark_hint,
                    )
                    + pure_upgrade_hint
                )
            elif res.status == "similar_warning":
                msg = f"疑似与 #{res.similar_seq} 相似，未重复入库；可发 /查询 {res.similar_seq} 查看。"
            else:
                suffix = "（纯图片模式，后续默认直出原图）" if pure_image else ""
                sim_hint = f"（提示：疑似与 #{res.similar_seq} 相似）" if res.similar_seq else ""
                base_msg = self._render_reply(
                    replies_cfg.record_created,
                    seq=res.seq,
                    remark=merged_remark,
                    remark_hint=remark_hint,
                )
                msg = f"{base_msg}{suffix}{sim_hint}"
            await self.bridge.send_text(event.chat_id, msg, source=source)
            if res.status in ("created", "hd_replaced"):
                rec_obj = res.record or self.repo.get_record(res.seq)
                if rec_obj is not None:
                    await self._send_record_preview_with_auto_recall(event.chat_id, rec_obj, source=source)
            return {"handled": True, "command": "record", "status": res.status, "seq": res.seq}

        # Never silently save an unresolved "[图片] filename.png" placeholder as a text quote!
        if quoted.get("is_image_placeholder"):
            await self.bridge.send_text(
                event.chat_id,
                "未获取到被引用图片的本地文件（可能是机器人启动前的历史图片或图片未下载成功），请重新发送该图片后再引用记录。",
                source=source,
            )
            return {"handled": True, "command": "record", "status": "image_missing"}

        # Pure text quote
        content = (quoted["text"] or "").strip()
        if not content:
            await self.bridge.send_text(event.chat_id, "未获取到被引用消息的文本或图片内容。", source=source)
            return {"handled": True, "command": "record", "status": "empty"}

        replies_cfg = self.config_mgr.config.commands.replies
        if quoted["message_id"]:
            existing = self.repo.find_record_by_msg_id(quoted["message_id"])
            if existing is not None:
                hits = self.repo.increment_hit_count(existing.seq)
                if clean_remark:
                    existing = self.repo.append_remark(existing.seq, clean_remark) or existing
                remark_hint = f"（备注：{existing.remark}）" if clean_remark and existing.remark else ""
                dup_msg = self._render_reply(
                    replies_cfg.record_duplicate,
                    seq=existing.seq,
                    hits=hits,
                    remark=existing.remark,
                    remark_hint=remark_hint,
                )
                await self.bridge.send_text(event.chat_id, dup_msg, source=source)
                return {"handled": True, "command": "record", "status": "duplicate_msg", "seq": existing.seq}

        rec = self.repo.create_record(
            content=content,
            msg_id=quoted["message_id"],
            sender=quoted["sender_id"],
            sender_name=quoted["sender_name"],
            group_id=event.chat_id,
            sent_at=quoted["sent_at"],
            kind="text",
            file_path="",
            recorder=event.sender.user_id,
            recorder_name=event.sender.nickname,
            no_card=0,
            remark=clean_remark,
        )
        self.identity.rebuild_index()
        remark_hint = f"（备注：{rec.remark}）" if rec.remark else ""
        created_msg = self._render_reply(
            replies_cfg.record_created,
            seq=rec.seq,
            remark=rec.remark,
            remark_hint=remark_hint,
        )
        await self.bridge.send_text(event.chat_id, created_msg, source=source)
        await self._send_record_preview_with_auto_recall(event.chat_id, rec, source=source)
        return {"handled": True, "command": "record", "status": "created", "seq": rec.seq}

    async def _send_record_output(
        self,
        chat_id: str,
        rec: RecordModel,
        *,
        force_card: bool = False,
        original: bool = False,
        source: str = "bridge",
        need_id: bool = False,
        extra_meta: dict[str, Any] | None = None,
    ) -> str:
        """Render and send a single image (never text+image spam to respect 6000ms pacing)."""
        meta: dict[str, Any] = {"seq": rec.seq}
        if extra_meta:
            meta.update(extra_meta)
        if rec.kind == "image" and rec.no_card == 1 and not force_card:
            img_path = await self.media_store.ensure_sendable_image_async(rec.file_path, original=original)
            if img_path and img_path.exists():
                return await self.bridge.send_image(
                    chat_id, str(img_path), need_id=need_id, source=source, meta=meta
                )
        card_path = await self.card_renderer.render_quote_card(
            rec, original_image=original, fit_outbound=not original
        )
        if original or self.config_mgr.config.media.outbound_compress_mode == "dynamic":
            final_path = card_path
        else:
            final_path = await self.media_store.fit_outbound_image_async(card_path, exempt=False)
        return await self.bridge.send_image(
            chat_id, str(final_path), need_id=need_id, source=source, meta=meta
        )

    async def _send_record_preview_with_auto_recall(
        self,
        chat_id: str,
        rec: RecordModel,
        *,
        source: str = "bridge",
    ) -> str:
        cmds = self.config_mgr.config.commands
        if not cmds.record_preview_enabled:
            return ""
        delay = max(0, int(cmds.record_preview_recall_seconds or 0))
        try:
            msg_id = await self._send_record_output(
                chat_id,
                rec,
                source=source,
                need_id=(delay > 0),
                extra_meta={"record_preview": True, "auto_recall": delay > 0},
            )
        except Exception:
            logger.exception("Failed to send record preview image for #%s", rec.seq)
            return ""
        if msg_id and delay > 0:
            task = asyncio.create_task(self._delayed_recall_preview(chat_id, msg_id, delay, source))
            self._pending_recall_tasks.add(task)
            task.add_done_callback(self._pending_recall_tasks.discard)
        return msg_id

    async def _delayed_recall_preview(
        self,
        chat_id: str,
        message_id: str,
        delay: float,
        source: str,
    ) -> None:
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            await self.bridge.recall(chat_id, message_id, source=source)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Auto-recall failed for record preview message %s", message_id)

    async def _cmd_query(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        tokens = rest.split()
        force_card = False
        original = False
        query_tokens: list[str] = []
        for tok in tokens:
            if tok == "带头":
                force_card = True
            elif tok == "原图":
                original = True
            else:
                query_tokens.append(tok)

        query = " ".join(query_tokens).strip()
        if not query:
            await self.bridge.send_text(event.chat_id, "用法：/查询 <序号或关键词> [带头] [原图]", source=source)
            return {"handled": True, "command": "query", "status": "invalid"}

        # Numeric seq lookup
        if re.fullmatch(r"#?\d+", query):
            seq = int(query.lstrip("#"))
            rec = self.repo.get_record(seq)
            if not rec:
                await self.bridge.send_text(event.chat_id, f"未找到记录 #{seq}。", source=source)
                return {"handled": True, "command": "query", "status": "not_found"}
            await self._send_record_output(
                event.chat_id, rec, force_card=force_card, original=original, source=source
            )
            return {"handled": True, "command": "query", "seq": rec.seq}

        # Keyword / member lookup: randomly pick one matching record with day-based anti-repeat
        resolved_acct = self.identity.resolve_account_token(query)
        sender_accounts = self.identity.get_group_members(resolved_acct) if resolved_acct else None
        chosen, match_count = self.repo.pick_random_record_for_query(
            query,
            sender_accounts=sender_accounts,
            **self._random_draw_kwargs(event.chat_id),
        )
        if not chosen:
            not_found_msg = self._render_reply(
                self.config_mgr.config.commands.replies.query_not_found,
                query=query,
            )
            await self.bridge.send_text(event.chat_id, not_found_msg, source=source)
            return {"handled": True, "command": "query", "status": "not_found"}

        await self._send_record_output(
            event.chat_id, chosen, force_card=force_card, original=original, source=source
        )
        return {"handled": True, "command": "query", "seq": chosen.seq, "match_count": match_count}

    async def _cmd_remark(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        """Overwrite record remark: /备注 <序号> <关键词1|关键词2> (or reply to a recorded message)."""
        clean_rest = (rest or "").strip()
        seq: int | None = None
        new_remark_raw = ""

        seq_match = re.match(r"^#?(\d+)(?:\s+(.*))?$", clean_rest, re.DOTALL)
        if seq_match:
            seq = int(seq_match.group(1))
            new_remark_raw = (seq_match.group(2) or "").strip()
        elif event.reply_to is not None and event.reply_to.message_id:
            linked = self.repo.find_record_by_msg_id(event.reply_to.message_id)
            if linked is not None:
                seq = linked.seq
                new_remark_raw = clean_rest

        if seq is None or not new_remark_raw:
            await self.bridge.send_text(
                event.chat_id,
                "用法：/备注 <序号> <备注关键词（多个用 | 隔开）>；发送「清空」可清除备注。",
                source=source,
            )
            return {"handled": True, "command": "remark", "status": "invalid"}

        rec = self.repo.get_record(seq)
        if rec is None:
            await self.bridge.send_text(event.chat_id, f"未找到记录 #{seq}。", source=source)
            return {"handled": True, "command": "remark", "status": "not_found"}

        replies_cfg = self.config_mgr.config.commands.replies
        if new_remark_raw in ("清空", "清除", "none", "-"):
            updated = self.repo.set_remark(seq, "")
            msg = self._render_reply(replies_cfg.remark_cleared, seq=seq)
            await self.bridge.send_text(event.chat_id, msg, source=source)
            return {"handled": True, "command": "remark", "status": "cleared", "seq": seq, "remark": updated.remark if updated else ""}

        normalized = normalize_remark(new_remark_raw)
        updated = self.repo.set_remark(seq, normalized)
        final_remark = updated.remark if updated else normalized
        msg = self._render_reply(replies_cfg.remark_updated, seq=seq, remark=final_remark)
        await self.bridge.send_text(event.chat_id, msg, source=source)
        return {"handled": True, "command": "remark", "status": "updated", "seq": seq, "remark": final_remark}

    async def _cmd_delete(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        if not self.governance.is_admin(event.sender.user_id):
            await self.bridge.send_text(event.chat_id, "仅管理员可执行删除操作。", source=source)
            return {"handled": True, "command": "delete", "status": "forbidden"}
        clean = rest.strip().lstrip("#")
        if not clean.isdigit():
            await self.bridge.send_text(event.chat_id, "用法：/删除 <序号>", source=source)
            return {"handled": True, "command": "delete", "status": "invalid"}
        seq = int(clean)
        rec = self.repo.get_record(seq)
        if not rec:
            await self.bridge.send_text(event.chat_id, f"记录 #{seq} 不存在。", source=source)
            return {"handled": True, "command": "delete", "status": "not_found"}
        orphans = self.repo.delete_records_cascade([seq])
        for fp in orphans:
            self.media_store.delete_file_safely(fp)
        await self.bridge.send_text(event.chat_id, f"已删除记录 #{seq} 并级联清理关联索引。", source=source)
        return {"handled": True, "command": "delete", "seq": seq}

    async def _send_collection_item_output(
        self,
        chat_id: str,
        item: CollectionItemModel,
        *,
        source: str = "bridge",
    ) -> None:
        coll = self.repo.get_collection(item.coll_id)
        is_custom_exempt = bool(
            coll is not None
            and coll.kind == "custom"
            and self.config_mgr.config.media.exempt_custom_collections
        )
        if item.seq > 0:
            rec = self.repo.get_record(item.seq)
            if rec:
                await self._send_record_output(chat_id, rec, original=is_custom_exempt, source=source)
                return
        if item.kind == "image" and item.file_path:
            img_path = await self.media_store.ensure_sendable_image_async(item.file_path, exempt=is_custom_exempt)
            if img_path and img_path.exists():
                await self.bridge.send_image(chat_id, str(img_path), source=source, meta={"coll_id": item.coll_id})
                return
        pseudo = RecordModel(
            seq=0,
            content=item.content,
            sender=item.sender,
            sender_name=item.sender_name or "合集语录",
            sent_at=item.sent_at,
            created_at=item.created_at,
            kind=item.kind,
            file_path=item.file_path,
        )
        card = await self.card_renderer.render_quote_card(pseudo, fit_outbound=not is_custom_exempt)
        if is_custom_exempt or self.config_mgr.config.media.outbound_compress_mode == "dynamic":
            final_card = card
        else:
            final_card = await self.media_store.fit_outbound_image_async(card, exempt=False)
        await self.bridge.send_image(chat_id, str(final_card), source=source, meta={"coll_id": item.coll_id})

    def _random_draw_kwargs(self, chat_id: str) -> dict[str, Any]:
        cmd_cfg = self.config_mgr.config.commands
        return {
            "chat_id": chat_id,
            "avoid_recent": cmd_cfg.random_avoid_recent_window,
            "avoid_recent_days": cmd_cfg.random_avoid_recent_days,
            "unseen_weight": cmd_cfg.random_unseen_weight,
            "staleness_days": cmd_cfg.random_staleness_days,
        }

    async def _cmd_random_quote_pool(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        """HARD ISOLATION: /随机 draws strictly from records + person collections."""
        picked = self.collection_service.random_quote_pool(**self._random_draw_kwargs(event.chat_id))
        if not picked:
            await self.bridge.send_text(event.chat_id, "语录池暂无内容。", source=source)
            return {"handled": True, "command": "random_quote", "status": "empty"}
        kind, obj = picked
        if kind == "record" and isinstance(obj, RecordModel):
            await self._send_record_output(event.chat_id, obj, source=source)
            return {"handled": True, "command": "random_quote", "seq": obj.seq}
        assert isinstance(obj, CollectionItemModel)
        await self._send_collection_item_output(event.chat_id, obj, source=source)
        return {"handled": True, "command": "random_quote", "item_id": obj.id}

    async def _cmd_daily_quote(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        """Deterministic daily quote per (date + group_id) from records pool."""
        day_str = date.today().isoformat()
        rec = self.repo.pick_daily_quote(event.chat_id or "global", day_str)
        if not rec:
            await self.bridge.send_text(event.chat_id, "语录池暂无内容。", source=source)
            return {"handled": True, "command": "daily_quote", "status": "empty"}
        await self._send_record_output(event.chat_id, rec, source=source)
        return {"handled": True, "command": "daily_quote", "seq": rec.seq, "day": day_str}

    async def _cmd_random_collection(self, event: BridgeEvent, target: str, *, source: str) -> dict[str, Any]:
        clean_target = target.strip()
        draw_kw = self._random_draw_kwargs(event.chat_id)
        if self.governance.is_group_allowed_for_collections(event.chat_id):
            found = self.collection_service.random_from_collection(clean_target, **draw_kw)
            if found:
                coll, item = found
                if not item:
                    await self.bridge.send_text(
                        event.chat_id, f"合集「{coll.display or coll.name}」暂无条目。", source=source
                    )
                    return {"handled": True, "command": "random_collection", "status": "empty"}
                await self._send_collection_item_output(event.chat_id, item, source=source)
                return {"handled": True, "command": "random_collection", "coll_id": coll.id, "item_id": item.id}

        # Graceful fallback (strictly within records quote pool, never custom pool):
        # 1) Known member equivalence group -> random record by member
        if self.identity.is_known_account(clean_target):
            members = self.identity.get_group_members(clean_target)
            rec = self.repo.pick_random_record_for_accounts(members, **draw_kw)
            if rec:
                await self._send_record_output(event.chat_id, rec, source=source)
                return {"handled": True, "command": "random_member_fallback", "seq": rec.seq}

        # 2) Keyword search across records
        rec_kw = self.repo.pick_random_record_by_keyword(clean_target, **draw_kw)
        if rec_kw:
            await self._send_record_output(event.chat_id, rec_kw, source=source)
            return {"handled": True, "command": "random_keyword_fallback", "seq": rec_kw.seq}

        await self.bridge.send_text(event.chat_id, f"未找到与「{clean_target}」匹配的合集或语录。", source=source)
        return {"handled": True, "command": "random_collection", "status": "not_found"}

    async def _cmd_random_custom_pool(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        """HARD ISOLATION: /随机图片 & custom_pool_aliases draw strictly from custom collections."""
        if not self.governance.is_group_allowed_for_collections(event.chat_id):
            await self.bridge.send_text(event.chat_id, "当前群未开启合集功能。", source=source)
            return {"handled": True, "command": "random_custom", "status": "forbidden"}
        item = self.collection_service.random_custom_pool(**self._random_draw_kwargs(event.chat_id))
        if not item:
            await self.bridge.send_text(event.chat_id, "自定义合集池暂无图片。", source=source)
            return {"handled": True, "command": "random_custom", "status": "empty"}
        await self._send_collection_item_output(event.chat_id, item, source=source)
        return {"handled": True, "command": "random_custom", "coll_id": item.coll_id, "item_id": item.id}

    async def _cmd_add_collection(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        if not self.governance.is_group_allowed_for_collections(event.chat_id):
            await self.bridge.send_text(event.chat_id, "当前群未开启合集功能。", source=source)
            return {"handled": True, "command": "add_collection", "status": "forbidden"}
        if event.reply_to is None:
            await self.bridge.send_text(event.chat_id, "请引用一条消息后发送：/添加合集 <名称或账号>", source=source)
            return {"handled": True, "command": "add_collection", "status": "no_reply"}
        target = rest.strip()
        if not target:
            await self.bridge.send_text(event.chat_id, "用法：引用消息 + /添加合集 <名称或账号>", source=source)
            return {"handled": True, "command": "add_collection", "status": "invalid"}

        quoted = self._resolve_quoted_payload(event)
        kind = "image" if (quoted["image_path"] or quoted["image_url"]) else "text"
        if kind == "text":
            if quoted.get("is_image_placeholder"):
                await self.bridge.send_text(
                    event.chat_id,
                    "未能获取到原图文件（仅检测到图片占位符），请等待原图加载完成后再收录。",
                    source=source,
                )
                return {"handled": True, "command": "add_collection", "status": "image_placeholder_missing"}
            if not (quoted["text"] or "").strip():
                await self.bridge.send_text(event.chat_id, "被引用消息无可收集内容。", source=source)
                return {"handled": True, "command": "add_collection", "status": "empty"}
        try:
            res = await self.collection_service.add_quoted_message_to_collection(
                target=target,
                kind=kind,
                file_path=quoted["image_path"],
                url=quoted["image_url"],
                added_by=event.sender.user_id,
                content=(quoted["text"] or "").strip() if kind == "text" else "",
                sender=quoted["sender_id"],
                sender_name=quoted["sender_name"],
                sent_at=quoted["sent_at"],
            )
        except Exception as exc:
            await self.bridge.send_text(event.chat_id, f"添加合集失败：{exc}", source=source)
            return {"handled": True, "command": "add_collection", "error": str(exc)}

        tag = "人物合集" if res.collection.kind == "person" else "自定义合集"
        prefix = "已新建并加入" if res.created_new_collection else "已加入"
        await self.bridge.send_text(
            event.chat_id,
            f"{prefix}{tag}「{res.collection.display or res.collection.name}」（当前共 {res.collection.item_count} 项）。",
            source=source,
        )
        return {"handled": True, "command": "add_collection", "coll_id": res.collection.id}

    async def _cmd_leaderboard(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        default_limit = self.config_mgr.config.commands.leaderboard_default_limit
        limit = default_limit
        as_image = False
        for tok in rest.split():
            if tok in ("图片", "图", "image", "img"):
                as_image = True
            elif tok.isdigit():
                limit = max(1, min(30, int(tok)))

        raw = self.repo.get_leaderboard_data(limit=limit)

        # Merge counts by equivalence group via identity_service
        def _merge(rows: list[dict[str, Any]], acct_key: str) -> list[tuple[str, str, int]]:
            agg: dict[str, dict[str, Any]] = {}
            for r in rows:
                acct = str(r[acct_key] or "")
                canonical = self.identity.resolve_canonical(acct) or acct
                entry = agg.setdefault(
                    canonical,
                    {"name": self.identity.get_display_name(canonical, fallback=r["name"] or canonical), "cnt": 0},
                )
                entry["cnt"] += int(r["cnt"])
            ranked = sorted(agg.items(), key=lambda kv: kv[1]["cnt"], reverse=True)[:limit]
            return [(k, v["name"], v["cnt"]) for k, v in ranked]

        top_recorded = _merge(raw["recorded"], "sender")
        top_recorders = _merge(raw["recorders"], "recorder")

        lines = [f"【语录排行榜 Top {limit}】", "▸ 被记录最多："]
        if top_recorded:
            for i, (acct, name, cnt) in enumerate(top_recorded, 1):
                lines.append(f"  {i}. {name} ({acct}) — {cnt} 条")
        else:
            lines.append("  暂无数据")

        lines.append("▸ 记录别人最多：")
        if top_recorders:
            for i, (acct, name, cnt) in enumerate(top_recorders, 1):
                lines.append(f"  {i}. {name} ({acct}) — {cnt} 条")
        else:
            lines.append("  暂无数据")

        if self.config_mgr.config.commands.leaderboard_show_hits and raw["top_hits"]:
            lines.append("▸ 热门含典量：")
            for r in raw["top_hits"][: min(5, limit)]:
                snippet = (r["content"][:16] + "…") if len(r["content"] or "") > 16 else (r["content"] or "[图片]")
                lines.append(f"  #{r['seq']} {r['sender_name'] or r['sender']} · {snippet}（x{r['hit_count']}）")

        if as_image:
            card_path = await self.card_renderer.render_leaderboard_card(
                title=f"语录排行榜 Top {limit}",
                top_recorded=top_recorded,
                top_recorders=top_recorders,
                top_hits=raw["top_hits"][: min(5, limit)] if self.config_mgr.config.commands.leaderboard_show_hits else [],
            )
            final_card = await self.media_store.fit_outbound_image_async(card_path, exempt=False)
            await self.bridge.send_image(event.chat_id, str(final_card), source=source, meta={"leaderboard": True})
            return {"handled": True, "command": "leaderboard", "format": "image"}

        await self.bridge.send_text(event.chat_id, "\n".join(lines), source=source)
        return {"handled": True, "command": "leaderboard", "format": "text"}

    async def _cmd_help(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        card_path = await self.card_renderer.render_help_card()
        await self.bridge.send_image(event.chat_id, str(card_path), source=source, meta={"help": True})
        return {"handled": True, "command": "help"}

    async def _cmd_quota(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        st = self.governance.get_meme_quota(event.sender.user_id)
        name = event.sender.nickname or self.identity.get_display_name(event.sender.user_id)
        msg = f"@{name} 当前表情剩余额度：{st.remaining}/{st.limit}（下次恢复：{st.reset_at_str}）。"
        await self.bridge.send_text(event.chat_id, msg, source=source)
        return {"handled": True, "command": "quota", "remaining": st.remaining}

    async def _cmd_meme_list(self, event: BridgeEvent, *, source: str) -> dict[str, Any]:
        templates = self.meme_service.list_templates(only_enabled=True)
        if not templates:
            await self.bridge.send_text(event.chat_id, "当前暂无可用表情模板。", source=source)
            return {"handled": True, "command": "meme_list", "count": 0}
        names = [t.keywords[0] if t.keywords else t.key for t in templates]
        text = f"可用表情模板（共 {len(names)} 个）：\n" + "、".join(names[:80])
        if len(names) > 80:
            text += f" 等（完整列表可在 Web 后台查看）"
        await self.bridge.send_text(event.chat_id, text, source=source)
        return {"handled": True, "command": "meme_list", "count": len(names)}

    async def _execute_meme(
        self,
        event: BridgeEvent,
        tpl_key: str,
        raw_args: str,
        *,
        source: str,
        direct: bool = False,
    ) -> dict[str, Any]:
        tpl = self.meme_service.get_template(tpl_key)
        if not tpl or not tpl.enabled:
            return {"handled": False, "reason": "meme_unavailable"}

        # Optional quote linkage: e.g. /举牌 #42 or /入典 #42 injects record sender avatar + text/image
        linked_record: RecordModel | None = None
        cleaned_args = raw_args
        seq_match = re.search(r"(?:^|\s)#(\d+)(?=\s|$)", raw_args)
        if seq_match:
            linked_seq = int(seq_match.group(1))
            linked_record = self.repo.get_record(linked_seq)
            if linked_record is None:
                await self.bridge.send_text(event.chat_id, f"未找到语录 #{linked_seq}。", source=source)
                return {"handled": True, "command": "meme", "status": "quote_not_found"}
            cleaned_args = (raw_args[: seq_match.start()] + " " + raw_args[seq_match.end() :]).strip()

        at_ids = [seg.user_id for seg in event.at_segments() if seg.user_id]
        parsed = self.meme_service.parse_arguments(tpl, cleaned_args, at_user_ids=at_ids)

        # Direct /<word> guard: if a 0-text template receives extra unparsed chat text, stay silent to avoid false triggers
        if direct and tpl.max_texts <= 0 and parsed.ignored_texts:
            return {"handled": False, "reason": "direct_meme_unexpected_text_silent"}

        quota, quota_token = self.governance.reserve_meme_quota(event.sender.user_id)
        if quota_token is None:
            await self.governance.send_quota_warning_with_auto_recall(
                event.chat_id,
                event.sender.user_id,
                quota,
                source=source,
            )
            return {"handled": True, "command": "meme", "status": "quota_exceeded"}

        # Optional image attached in current message or reply_to
        extra_images: list[bytes] = []
        for seg in event.image_segments():
            resolved = self.media_store.resolve_path(seg.file_path) if seg.file_path else None
            if resolved and resolved.exists():
                extra_images.append(resolved.read_bytes())

        if linked_record is not None:
            if linked_record.sender and linked_record.sender not in parsed.accounts:
                parsed.accounts = [linked_record.sender, *parsed.accounts]
            if tpl.max_texts > 0 and linked_record.kind == "text" and linked_record.content.strip() and not parsed.texts:
                parsed.texts = [linked_record.content.strip()]
            elif linked_record.kind == "image" and linked_record.file_path and not extra_images:
                resolved_rec = self.media_store.resolve_path(linked_record.file_path)
                if resolved_rec and resolved_rec.exists():
                    extra_images.append(resolved_rec.read_bytes())

        try:
            out_path = await self.meme_service.render_meme(
                tpl.key,
                accounts=parsed.accounts,
                extra_images=extra_images,
                texts=parsed.texts,
                options=parsed.options,
                fallback_sender=event.sender.user_id,
                chat_id=event.chat_id,
            )
        except Exception as exc:
            self.governance.refund_meme_quota(event.sender.user_id, quota_token)
            await self.bridge.send_text(event.chat_id, f"生成表情失败：{exc}", source=source)
            return {"handled": True, "command": "meme", "error": str(exc)}
        is_mirage_tpl = self.config_mgr.config.media.preserve_mirage_tank and (
            "mirage" in tpl.key.lower()
            or any(("幻影坦克" in kw or "灰幻" in kw) for kw in tpl.keywords)
        )
        final_meme = await self.media_store.fit_outbound_image_async(out_path, exempt=is_mirage_tpl)
        await self.bridge.send_image(event.chat_id, str(final_meme), source=source, meta={"meme": tpl.key})
        return {"handled": True, "command": "meme", "meme_key": tpl.key}

    async def _cmd_random_meme(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        cleaned_rest = rest
        linked_sender = ""
        has_linked_text = False
        extra_img_count = sum(
            1
            for seg in event.image_segments()
            if seg.file_path and (p := self.media_store.resolve_path(seg.file_path)) and p.exists()
        )

        seq_match = re.search(r"(?:^|\s)#(\d+)(?=\s|$)", rest)
        if seq_match:
            linked_seq = int(seq_match.group(1))
            linked_record = self.repo.get_record(linked_seq)
            if linked_record is None:
                await self.bridge.send_text(event.chat_id, f"未找到语录 #{linked_seq}。", source=source)
                return {"handled": True, "command": "random_meme", "status": "quote_not_found"}
            cleaned_rest = (rest[: seq_match.start()] + " " + rest[seq_match.end() :]).strip()
            linked_sender = linked_record.sender or ""
            if linked_record.kind == "text" and linked_record.content.strip():
                has_linked_text = True
            elif linked_record.kind == "image" and linked_record.file_path and extra_img_count == 0:
                resolved_rec = self.media_store.resolve_path(linked_record.file_path)
                if resolved_rec and resolved_rec.exists():
                    extra_img_count = 1

        at_ids = [seg.user_id for seg in event.at_segments() if seg.user_id]
        min_members, prefer_text = self.meme_service.inspect_random_meme_inputs(
            cleaned_rest,
            at_user_ids=at_ids,
            extra_image_count=extra_img_count,
            linked_sender=linked_sender,
            has_linked_text=has_linked_text,
        )
        tpl = self.meme_service.pick_random_template(
            chat_id=event.chat_id,
            min_members=min_members,
            prefer_text=prefer_text,
        )
        replies_cfg = self.config_mgr.config.commands.replies
        if not tpl:
            if min_members > 0:
                max_cap = self.meme_service.max_enabled_member_capacity()
                if max_cap > 0:
                    no_cap_msg = self._render_reply(
                        replies_cfg.random_meme_no_capacity,
                        min_members=min_members,
                        max_cap=max_cap,
                    )
                    await self.bridge.send_text(event.chat_id, no_cap_msg, source=source)
                    return {"handled": True, "command": "random_meme", "status": "no_matching_capacity"}
            await self.bridge.send_text(event.chat_id, "暂无可用表情模板。", source=source)
            return {"handled": True, "command": "random_meme", "status": "empty"}
        res = await self._execute_meme(event, tpl.key, rest, source=source)
        if res.get("meme_key"):
            meme_name = tpl.keywords[0] if tpl.keywords else tpl.key
            picked_msg = self._render_reply(replies_cfg.random_meme_picked, meme_name=meme_name)
            if picked_msg:
                await self.bridge.send_text(event.chat_id, picked_msg, source=source)
        return res

    async def _cmd_explicit_meme(self, event: BridgeEvent, rest: str, *, source: str) -> dict[str, Any]:
        parts = rest.split(maxsplit=1)
        if not parts:
            await self.bridge.send_text(event.chat_id, "用法：/表情 <词> [账号...] [文字]", source=source)
            return {"handled": True, "command": "meme", "status": "invalid"}
        word = parts[0]
        args = parts[1] if len(parts) > 1 else ""
        tpl = self.meme_service.match_template(word)
        if not tpl:
            replies_cfg = self.config_mgr.config.commands.replies
            suggestions = self.meme_service.suggest_templates(word, limit=3)
            if suggestions:
                sug_text = "、".join(s.keywords[0] if s.keywords else s.key for s in suggestions)
                msg = self._render_reply(replies_cfg.meme_not_found_suggest, word=word, suggestions=sug_text)
            else:
                msg = self._render_reply(replies_cfg.meme_not_found, word=word)
            await self.bridge.send_text(event.chat_id, msg, source=source)
            return {"handled": True, "command": "meme", "status": "not_found", "suggestions": [s.key for s in suggestions]}
        return await self._execute_meme(event, tpl.key, args, source=source)

    async def _cmd_direct_meme(self, event: BridgeEvent, word: str, rest: str, *, source: str) -> dict[str, Any]:
        """Direct /<meme_word> invocation: strictly exact-match & silent when unmatched to avoid chat noise."""
        tpl = self.meme_service.match_template(word, exact_only=True)
        effective_rest = rest
        if not tpl:
            sc_match = self.meme_service.match_shortcut(word)
            if not sc_match:
                return {"handled": False, "reason": "unmatched_direct_meme_silent"}
            tpl, sc_args = sc_match
            sc_prefix = " ".join(sc_args).strip()
            effective_rest = f"{sc_prefix} {rest}".strip() if sc_prefix else rest
        return await self._execute_meme(event, tpl.key, effective_rest, source=source, direct=True)
