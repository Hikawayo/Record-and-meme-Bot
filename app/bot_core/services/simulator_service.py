"""Offline virtual group chat simulator with outbound WS interception and live WebSocket broadcast."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from bot_core.config import ConfigManager
from bot_core.models import BridgeEvent, EventReplyTo, EventSegment, EventSender, OutboundAction
from bot_core.services.bridge_client import BridgeClient
from bot_core.services.command_router import CommandRouter
from bot_core.services.media_store import MediaStore


@dataclass
class SimMessage:
    id: str
    direction: str  # "in" | "out" | "system"
    chat_id: str
    sender_id: str
    sender_name: str
    timestamp_ms: int
    kind: str  # "text" | "image"
    text: str = ""
    image_url: str = ""
    file_path: str = ""
    reply_to_id: str = ""
    reply_preview: str = ""
    at_users: list[dict[str, str]] = field(default_factory=list)
    recalled: bool = False
    throttle_notice_ms: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


DEFAULT_SIM_MEMBERS = [
    {"user_id": "u001", "nickname": "Alice", "role": "member"},
    {"user_id": "u002", "nickname": "Bob", "role": "member"},
    {"user_id": "u003", "nickname": "Charlie", "role": "member"},
    {"user_id": "u004", "nickname": "Admin", "role": "admin"},
]


class SimulatorService:
    """Offline group chat simulator intercepting outbound WS frames for 100% offline development."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        bridge: BridgeClient,
        router: CommandRouter,
        media_store: MediaStore,
    ) -> None:
        self.config_mgr = config_mgr
        self.bridge = bridge
        self.router = router
        self.media_store = media_store
        self.default_group_id = "group_demo_01"
        self.members: list[dict[str, str]] = [dict(m) for m in DEFAULT_SIM_MEMBERS]
        self._messages: deque[SimMessage] = deque(maxlen=200)
        self._msg_index: dict[str, SimMessage] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

        # Register as outbound interceptor on BridgeClient
        self.bridge.set_simulator_interceptor(self._intercept_outbound)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    async def _broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def _to_preview_url(self, file_path: str) -> str:
        if not file_path:
            return ""
        p = Path(file_path)
        data_dir = self.config_mgr.data_dir.resolve()
        try:
            rel = p.resolve().relative_to(data_dir).as_posix()
            return f"/api/media/file?path={rel}"
        except ValueError:
            return ""

    async def _intercept_outbound(
        self,
        action: OutboundAction,
        source: str,
        throttle_wait_sec: float,
    ) -> str:
        now_ms = int(time.time() * 1000)
        if action.action == "recall":
            target = self._msg_index.get(action.message_id)
            if target:
                target.recalled = True
            await self._broadcast(
                {
                    "type": "recall",
                    "message_id": action.message_id,
                    "timestamp_ms": now_ms,
                }
            )
            return action.message_id

        msg_id = f"bot_{uuid.uuid4().hex[:10]}"
        sim_msg = SimMessage(
            id=msg_id,
            direction="out",
            chat_id=action.chat_id or self.default_group_id,
            sender_id="bot",
            sender_name="RecordBot" if source != "dry_run" else "RecordBot [Dry-Run]",
            timestamp_ms=now_ms,
            kind="image" if action.action == "send_image" else "text",
            text=action.text,
            file_path=action.file_path,
            image_url=self._to_preview_url(action.file_path) if action.action == "send_image" else "",
            throttle_notice_ms=int(throttle_wait_sec * 1000),
            meta=action.meta,
        )
        self._append_message(sim_msg)
        await self._broadcast({"type": "message", "message": asdict(sim_msg)})
        return msg_id

    def _append_message(self, msg: SimMessage) -> None:
        self._messages.append(msg)
        self._msg_index[msg.id] = msg
        # Prune stale index entries
        if len(self._msg_index) > 300:
            active_ids = {m.id for m in self._messages}
            for k in list(self._msg_index.keys()):
                if k not in active_ids:
                    self._msg_index.pop(k, None)

    def get_state(self) -> dict[str, Any]:
        return {
            "group_id": self.default_group_id,
            "members": self.members,
            "messages": [asdict(m) for m in self._messages],
            "min_send_interval_ms": self.config_mgr.config.bridge.min_send_interval_ms,
            "next_send_wait_ms": self.bridge.next_send_wait_ms(),
        }

    def clear_history(self) -> None:
        self._messages.clear()
        self._msg_index.clear()

    async def send_virtual_message(
        self,
        *,
        sender_id: str,
        sender_name: str = "",
        chat_id: str = "",
        text: str = "",
        image_bytes: bytes | None = None,
        image_filename: str = "",
        at_user_ids: list[str] | None = None,
        reply_to_id: str = "",
    ) -> dict[str, Any]:
        gid = chat_id.strip() or self.default_group_id
        member = next((m for m in self.members if m["user_id"] == sender_id), None)
        nick = sender_name or (member["nickname"] if member else sender_id)
        now_ms = int(time.time() * 1000)
        msg_id = f"sim_{uuid.uuid4().hex[:10]}"

        segments: list[EventSegment] = []
        at_objs: list[dict[str, str]] = []
        for uid in at_user_ids or []:
            m = next((x for x in self.members if x["user_id"] == uid), None)
            anick = m["nickname"] if m else uid
            segments.append(EventSegment(type="at", user_id=uid, nickname=anick))
            at_objs.append({"user_id": uid, "nickname": anick})

        saved_path = ""
        if image_bytes:
            staged = await self.media_store.stage_source_to_temp(
                raw_bytes=image_bytes,
                filename_hint=image_filename or "sim.png",
            )
            saved_path = str(staged.resolve())
            segments.append(EventSegment(type="image", file_path=saved_path))

        if text.strip():
            segments.append(EventSegment(type="text", text=text))

        reply_obj: EventReplyTo | None = None
        reply_preview = ""
        if reply_to_id and reply_to_id in self._msg_index:
            ref = self._msg_index[reply_to_id]
            reply_obj = EventReplyTo(
                message_id=ref.id,
                sender_id=ref.sender_id,
                sender_nickname=ref.sender_name,
                text=ref.text,
                image_path=ref.file_path if ref.kind == "image" else "",
                sent_at=ref.timestamp_ms,
            )
            reply_preview = f"{ref.sender_name}: {ref.text[:28] if ref.text else '[图片]'}"

        sim_in = SimMessage(
            id=msg_id,
            direction="in",
            chat_id=gid,
            sender_id=sender_id,
            sender_name=nick,
            timestamp_ms=now_ms,
            kind="image" if saved_path else "text",
            text=text,
            file_path=saved_path,
            image_url=self._to_preview_url(saved_path) if saved_path else "",
            reply_to_id=reply_to_id,
            reply_preview=reply_preview,
            at_users=at_objs,
        )
        self._append_message(sim_in)
        await self._broadcast({"type": "message", "message": asdict(sim_in)})

        event = BridgeEvent(
            event_id=f"evt_{uuid.uuid4().hex[:10]}",
            event_type="message",
            timestamp=now_ms,
            chat_type="group",
            chat_id=gid,
            message_id=msg_id,
            sender=EventSender(user_id=sender_id, nickname=nick, avatar_path=""),
            reply_to=reply_obj,
            segments=segments,
        )
        dispatch_result = await self.router.handle_event(event, source="simulator")
        return {"message": asdict(sim_in), "dispatch": dispatch_result}

    async def replay_raw_event_json(self, raw_payload: dict[str, Any]) -> dict[str, Any]:
        """Accept a standard BridgeEvent JSON object, echo it in timeline, and run full router pipeline."""
        event = BridgeEvent.model_validate(raw_payload)
        if not event.message_id:
            event.message_id = f"replay_{uuid.uuid4().hex[:8]}"
        if not event.event_id:
            event.event_id = f"evt_{uuid.uuid4().hex[:8]}"
        if not event.chat_id:
            event.chat_id = self.default_group_id

        imgs = event.image_segments()
        first_img = imgs[0].file_path if imgs else ""
        sim_in = SimMessage(
            id=event.message_id,
            direction="in",
            chat_id=event.chat_id,
            sender_id=event.sender.user_id or "replay_user",
            sender_name=event.sender.nickname or event.sender.user_id or "JSON 回放",
            timestamp_ms=event.timestamp_ms() or int(time.time() * 1000),
            kind="image" if first_img else "text",
            text=event.plain_text() or "[JSON 事件回放]",
            file_path=first_img,
            image_url=self._to_preview_url(first_img) if first_img else "",
            reply_to_id=event.reply_to.message_id if event.reply_to else "",
            reply_preview=(
                f"{event.reply_to.sender_nickname or event.reply_to.sender_id}: "
                f"{event.reply_to.text[:28] if event.reply_to.text else '[引用]'}"
            )
            if event.reply_to
            else "",
            meta={"replayed_json": True},
        )
        self._append_message(sim_in)
        await self._broadcast({"type": "message", "message": asdict(sim_in)})

        dispatch_result = await self.router.handle_event(event, source="simulator")
        return {"message": asdict(sim_in), "dispatch": dispatch_result}
