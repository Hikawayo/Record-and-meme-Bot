"""Governance layer: permissions, dedup window, quiet hours, stale skip, quotas, and auto-recall."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bot_core.config import ConfigManager
from bot_core.models import BridgeEvent
from bot_core.services.bridge_client import BridgeClient
from bot_core.services.identity_service import IdentityService

logger = logging.getLogger(__name__)


@dataclass
class QuotaStatus:
    allowed: bool
    limit: int
    used: int
    remaining: int
    reset_in_seconds: int
    reset_at_str: str


class GovernanceService:
    """Enforces access control, anti-spam pacing, quiet hours, and sliding-window meme quotas."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        identity: IdentityService,
        bridge: BridgeClient,
    ) -> None:
        self.config_mgr = config_mgr
        self.identity = identity
        self.bridge = bridge
        self._seen_msg_ids: deque[str] = deque()
        self._seen_msg_set: set[str] = set()
        self._group_last_active: dict[str, float] = {}
        self._group_last_cooldown_notice: dict[str, float] = {}
        self._group_last_quiet_notice: dict[str, float] = {}
        self._meme_usage: dict[str, deque[float]] = {}

    def is_admin(self, user_id: str) -> bool:
        if not user_id:
            return False
        for admin in self.config_mgr.config.governance.admin_accounts:
            if self.identity.are_equivalent(user_id, admin):
                return True
        return False

    def is_group_allowed_for_collections(self, group_id: str) -> bool:
        wl = self.config_mgr.config.governance.collection_group_whitelist
        if not wl:
            return True
        return group_id in wl

    def check_and_mark_dedup(self, msg_id: str) -> bool:
        """Return True if msg_id is NEW (not duplicate); False if already seen."""
        if not msg_id:
            return True
        if msg_id in self._seen_msg_set:
            return False
        max_len = max(100, self.config_mgr.config.governance.dedup_window_size)
        self._seen_msg_ids.append(msg_id)
        self._seen_msg_set.add(msg_id)
        while len(self._seen_msg_ids) > max_len:
            old = self._seen_msg_ids.popleft()
            self._seen_msg_set.discard(old)
        return True

    def is_quiet_hours(self, now: datetime | None = None) -> bool:
        gov = self.config_mgr.config.governance
        start_s = gov.quiet_hours_start.strip()
        end_s = gov.quiet_hours_end.strip()
        if not start_s or not end_s:
            return False
        try:
            sh, sm = (int(x) for x in start_s.split(":"))
            eh, em = (int(x) for x in end_s.split(":"))
        except ValueError:
            return False
        cur = now or datetime.now()
        cur_m = cur.hour * 60 + cur.minute
        start_m = sh * 60 + sm
        end_m = eh * 60 + em
        if start_m == end_m:
            return False
        if start_m < end_m:
            return start_m <= cur_m < end_m
        # Overnight range (e.g. 23:30 -> 07:30)
        return cur_m >= start_m or cur_m < end_m

    def is_stale_message(self, event: BridgeEvent, now_ts: float | None = None) -> bool:
        max_age = self.config_mgr.config.governance.max_message_age_seconds
        if max_age <= 0 or event.timestamp <= 0:
            return False
        event_sec = event.timestamp_ms() / 1000.0
        now_val = now_ts if now_ts is not None else time.time()
        return (now_val - event_sec) > max_age

    def check_group_cooldown(self, group_id: str) -> bool:
        cooldown = self.config_mgr.config.governance.group_cooldown_seconds
        if cooldown <= 0 or not group_id:
            return True
        now = time.monotonic()
        last = self._group_last_active.get(group_id, 0.0)
        if last > 0 and (now - last) < cooldown:
            return False
        self._group_last_active[group_id] = now
        return True

    def should_send_cooldown_notice(self, group_id: str) -> bool:
        if not group_id:
            return False
        cooldown = max(1.0, float(self.config_mgr.config.governance.group_cooldown_seconds or 1.0))
        now = time.monotonic()
        last = self._group_last_cooldown_notice.get(group_id, 0.0)
        if last > 0 and (now - last) < max(cooldown, 3.0):
            return False
        self._group_last_cooldown_notice[group_id] = now
        return True

    def should_send_quiet_notice(self, group_id: str) -> bool:
        if not group_id:
            return False
        now = time.monotonic()
        last = self._group_last_quiet_notice.get(group_id, 0.0)
        if last > 0 and (now - last) < 60.0:
            return False
        self._group_last_quiet_notice[group_id] = now
        return True

    def _prune_user_quota(self, key: str, now: float) -> deque[float]:
        window = max(10, self.config_mgr.config.governance.meme_quota_window_seconds)
        dq = self._meme_usage.setdefault(key, deque())
        cutoff = now - window
        while dq and dq[0] <= cutoff:
            dq.popleft()
        return dq

    def get_meme_quota(self, user_id: str, now: float | None = None) -> QuotaStatus:
        gov = self.config_mgr.config.governance
        limit = max(1, gov.meme_quota_limit)
        window = max(10, gov.meme_quota_window_seconds)
        now_val = now if now is not None else time.time()
        key = self.identity.resolve_canonical(user_id) or user_id
        dq = self._prune_user_quota(key, now_val)
        used = len(dq)
        remaining = max(0, limit - used)
        if dq:
            reset_ts = dq[0] + window
            reset_in = max(0, int(reset_ts - now_val))
            reset_str = datetime.fromtimestamp(reset_ts).strftime("%H:%M:%S")
        else:
            reset_in = 0
            reset_str = "当前已满额"
        return QuotaStatus(
            allowed=remaining > 0,
            limit=limit,
            used=used,
            remaining=remaining,
            reset_in_seconds=reset_in,
            reset_at_str=reset_str,
        )

    def reserve_meme_quota(self, user_id: str, now: float | None = None) -> tuple[QuotaStatus, float | None]:
        """Atomically pre-deduct one meme quota slot before async rendering to prevent race bypass."""
        now_val = now if now is not None else time.time()
        status = self.get_meme_quota(user_id, now=now_val)
        if not status.allowed:
            return status, None
        key = self.identity.resolve_canonical(user_id) or user_id
        dq = self._meme_usage.setdefault(key, deque())
        # Ensure unique token even if two requests arrive within the same timestamp tick
        token = now_val
        while dq and token <= dq[-1]:
            token = dq[-1] + 1e-6
        dq.append(token)
        return self.get_meme_quota(user_id, now=now_val), token

    def refund_meme_quota(self, user_id: str, token: float | None) -> None:
        """Roll back a previously reserved quota slot if rendering fails."""
        if token is None:
            return
        key = self.identity.resolve_canonical(user_id) or user_id
        dq = self._meme_usage.get(key)
        if not dq:
            return
        try:
            dq.remove(token)
        except ValueError:
            pass

    def consume_meme_quota(self, user_id: str, now: float | None = None) -> QuotaStatus:
        status, _ = self.reserve_meme_quota(user_id, now=now)
        return status

    async def send_quota_warning_with_auto_recall(
        self,
        chat_id: str,
        user_id: str,
        status: QuotaStatus,
        *,
        source: str = "bridge",
    ) -> str:
        """Send quota exceeded notice and automatically recall it after configured delay."""
        display = self.identity.get_display_name(user_id)
        notice = (
            f"@{display} 表情额度已用完（{status.used}/{status.limit}），"
            f"预计 {status.reset_in_seconds} 秒后（{status.reset_at_str}）恢复，本提示将自动撤回。"
        )
        msg_id = await self.bridge.send_text(
            chat_id,
            notice,
            need_id=True,
            source=source,
            meta={"auto_recall": True},
        )
        delay = max(0, self.config_mgr.config.governance.quota_warn_recall_seconds)
        if msg_id:
            asyncio.create_task(self._delayed_recall(chat_id, msg_id, delay, source))
        return msg_id

    async def _delayed_recall(self, chat_id: str, message_id: str, delay: float, source: str) -> None:
        if delay > 0:
            await asyncio.sleep(delay)
        try:
            await self.bridge.recall(chat_id, message_id, source=source)
        except Exception:
            logger.exception("Auto-recall failed for message %s", message_id)

    def get_quota_summary(self) -> list[dict[str, Any]]:
        now_val = time.time()
        summary = []
        for canonical in sorted(self._meme_usage.keys()):
            st = self.get_meme_quota(canonical, now=now_val)
            if st.used > 0:
                summary.append(
                    {
                        "account": canonical,
                        "display_name": self.identity.get_display_name(canonical),
                        "used": st.used,
                        "limit": st.limit,
                        "remaining": st.remaining,
                        "reset_in_seconds": st.reset_in_seconds,
                        "reset_at": st.reset_at_str,
                    }
                )
        return summary
