"""Chat Bridge client: bidirectional WebSocket data channel + HTTP ops control."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx
import websockets

from bot_core.config import ConfigManager
from bot_core.models import BridgeEvent, OutboundAction

logger = logging.getLogger(__name__)


def _extract_dot_path(data: dict[str, Any], path: str) -> Any:
    cur: Any = data
    for key in path.split("."):
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


@dataclass
class _QueuedSend:
    action: OutboundAction
    future: asyncio.Future[str]
    source: str  # "bridge" | "simulator"


class BridgeClient:
    """Decoupled protocol bridge client with configurable WS envelope mapping and 6000ms pacing."""

    def __init__(self, config_mgr: ConfigManager) -> None:
        self.config_mgr = config_mgr
        self._event_handler: Callable[[BridgeEvent], Awaitable[None]] | None = None
        self._sim_interceptor: Callable[[OutboundAction, str, float], Awaitable[str]] | None = None
        self._ws: Any = None
        self._ws_task: asyncio.Task[None] | None = None
        self._sender_task: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[_QueuedSend] = asyncio.Queue()
        self._pending_receipts: dict[str, asyncio.Future[str]] = {}
        self._running = False
        self._paused = False

        # Observable runtime telemetry
        self.ws_connected = False
        self.last_connected_at: float = 0.0
        self.last_error: str = ""
        self.reconnect_attempts: int = 0
        self.last_send_ts: float = 0.0
        self.total_events_received: int = 0
        self.total_actions_sent: int = 0

    def set_event_handler(self, handler: Callable[[BridgeEvent], Awaitable[None]]) -> None:
        self._event_handler = handler

    def set_simulator_interceptor(
        self, interceptor: Callable[[OutboundAction, str, float], Awaitable[str]] | None
    ) -> None:
        self._sim_interceptor = interceptor

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    @property
    def queue_size(self) -> int:
        return self._queue.qsize()

    def next_send_wait_ms(self) -> int:
        interval_sec = self.config_mgr.config.bridge.min_send_interval_ms / 1000.0
        elapsed = time.monotonic() - self.last_send_ts if self.last_send_ts > 0 else interval_sec
        remaining = max(0.0, interval_sec - elapsed)
        return int(remaining * 1000)

    def build_outbound_envelope(self, action: OutboundAction) -> dict[str, Any]:
        """Serialize OutboundAction using configurable [bridge.protocol] field mappings."""
        proto = self.config_mgr.config.bridge.protocol
        action_name_map = {
            "send_text": proto.action_send_text,
            "send_image": proto.action_send_image,
            "recall": proto.action_recall,
        }
        payload: dict[str, Any] = {}
        if action.chat_id:
            payload["chat_id"] = action.chat_id
        if action.action == "send_text":
            payload["text"] = action.text
            if proto.need_id_field and (action.need_id or proto.always_send_need_id):
                payload[proto.need_id_field] = True
        elif action.action == "send_image":
            payload["file_path"] = action.file_path
            if proto.need_id_field and (action.need_id or proto.always_send_need_id):
                payload[proto.need_id_field] = True
        elif action.action == "recall":
            payload["message_id"] = action.message_id

        envelope: dict[str, Any] = {
            proto.action_field: action_name_map[action.action],
        }
        if proto.echo_field and action.echo:
            envelope[proto.echo_field] = action.echo
        if proto.params_field:
            envelope[proto.params_field] = payload
        else:
            envelope.update(payload)
        return envelope

    def parse_receipt_message_id(self, frame: dict[str, Any]) -> str:
        proto = self.config_mgr.config.bridge.protocol
        for path in proto.receipt_message_id_paths:
            val = _extract_dot_path(frame, path)
            if val is not None and str(val).strip():
                return str(val).strip()
        return ""

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._sender_task = asyncio.create_task(self._sender_loop(), name="bridge-sender-loop")
        if self.config_mgr.config.bridge.enabled:
            self._ws_task = asyncio.create_task(self._ws_receive_loop(), name="bridge-ws-loop")

    async def stop(self) -> None:
        self._running = False
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        for task in (self._ws_task, self._sender_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._ws_task = None
        self._sender_task = None
        self.ws_connected = False
        # Resolve any pending receipt/queue futures so callers never hang on shutdown
        for fut in list(self._pending_receipts.values()):
            if not fut.done():
                fut.set_result("")
        self._pending_receipts.clear()
        while not self._queue.empty():
            try:
                queued = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if not queued.future.done():
                queued.future.set_result("")
            self._queue.task_done()

    async def enqueue_action(self, action: OutboundAction, *, source: str = "bridge") -> str:
        """Enqueue an outbound send_text / send_image / recall and wait for message_id receipt."""
        if not action.echo:
            action.echo = f"echo_{uuid.uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        await self._queue.put(_QueuedSend(action=action, future=fut, source=source))
        return await fut

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        need_id: bool = False,
        source: str = "bridge",
        meta: dict[str, Any] | None = None,
    ) -> str:
        return await self.enqueue_action(
            OutboundAction(action="send_text", chat_id=chat_id, text=text, need_id=need_id, meta=meta or {}),
            source=source,
        )

    async def send_image(
        self,
        chat_id: str,
        file_path: str,
        *,
        need_id: bool = False,
        source: str = "bridge",
        meta: dict[str, Any] | None = None,
    ) -> str:
        return await self.enqueue_action(
            OutboundAction(
                action="send_image", chat_id=chat_id, file_path=file_path, need_id=need_id, meta=meta or {}
            ),
            source=source,
        )

    async def recall(self, chat_id: str, message_id: str, *, source: str = "bridge") -> str:
        return await self.enqueue_action(
            OutboundAction(action="recall", chat_id=chat_id, message_id=message_id),
            source=source,
        )

    async def _sender_loop(self) -> None:
        while self._running:
            item = await self._queue.get()
            try:
                interval_sec = max(0.0, self.config_mgr.config.bridge.min_send_interval_ms / 1000.0)
                # Recall does not trigger chat spam rate-limits; text/image obey global 6000ms floor
                wait_applied = 0.0
                if item.action.action != "recall" and self.last_send_ts > 0:
                    elapsed = time.monotonic() - self.last_send_ts
                    if elapsed < interval_sec:
                        wait_applied = interval_sec - elapsed
                        # In simulator debug mode, still honor or report throttle transparently
                        if item.source != "simulator":
                            await asyncio.sleep(wait_applied)

                msg_id = await self._dispatch_single(item, wait_applied)
                if item.action.action != "recall":
                    self.last_send_ts = time.monotonic()
                self.total_actions_sent += 1
                if not item.future.done():
                    item.future.set_result(msg_id)
            except Exception as exc:
                logger.exception("Failed to dispatch outbound action %s", item.action.action)
                if not item.future.done():
                    item.future.set_result("")
                self.last_error = str(exc)
            finally:
                self._queue.task_done()

    async def _dispatch_single(self, item: _QueuedSend, throttle_wait_sec: float) -> str:
        # Simulator mode intercepts outbound frames cleanly without needing a live Bridge WS
        if item.source == "simulator" and self._sim_interceptor is not None:
            return await self._sim_interceptor(item.action, item.source, throttle_wait_sec)

        if self.config_mgr.config.app.dry_run:
            logger.info("[DRY-RUN] Suppressed outbound %s -> %s", item.action.action, item.action.chat_id)
            if self._sim_interceptor is not None:
                return await self._sim_interceptor(item.action, "dry_run", throttle_wait_sec)
            return f"dry_{uuid.uuid4().hex[:8]}"

        if self._ws is None or not self.ws_connected:
            logger.warning("Bridge WS disconnected; dropping outbound %s", item.action.action)
            return ""

        envelope = self.build_outbound_envelope(item.action)
        proto = self.config_mgr.config.bridge.protocol
        expect_receipt = bool(item.action.need_id or proto.always_send_need_id)
        if not expect_receipt:
            await self._ws.send(json.dumps(envelope, ensure_ascii=False))
            return ""
        loop = asyncio.get_running_loop()
        receipt_fut: asyncio.Future[str] = loop.create_future()
        self._pending_receipts[item.action.echo] = receipt_fut
        try:
            await self._ws.send(json.dumps(envelope, ensure_ascii=False))
            try:
                return await asyncio.wait_for(receipt_fut, timeout=5.0)
            except asyncio.TimeoutError:
                return ""
        finally:
            self._pending_receipts.pop(item.action.echo, None)

    async def _ws_receive_loop(self) -> None:
        backoff = self.config_mgr.config.bridge.reconnect_min_seconds
        while self._running:
            cfg = self.config_mgr.config.bridge
            if not cfg.enabled:
                await asyncio.sleep(2.0)
                continue
            try:
                async with websockets.connect(cfg.ws_url, ping_interval=20, ping_timeout=20) as ws:
                    self._ws = ws
                    self.ws_connected = True
                    self.last_connected_at = time.time()
                    self.last_error = ""
                    self.reconnect_attempts = 0
                    backoff = cfg.reconnect_min_seconds
                    logger.info("Connected to Chat Bridge WS: %s", cfg.ws_url)

                    async for raw in ws:
                        await self._handle_raw_ws_frame(raw)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.ws_connected = False
                self._ws = None
                self.reconnect_attempts += 1
                self.last_error = str(exc)
                logger.debug("Bridge WS unavailable (%s); retry in %.1fs", exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(cfg.reconnect_max_seconds, backoff * 2.0)
        self.ws_connected = False
        self._ws = None

    async def _handle_raw_ws_frame(self, raw: str | bytes) -> None:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="ignore")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(data, dict):
            return

        # 1. Check if this is an outbound receipt matching a pending echo
        echo_field = self.config_mgr.config.bridge.protocol.echo_field
        echo_val = str(data.get(echo_field) or "")
        if echo_val and echo_val in self._pending_receipts:
            fut = self._pending_receipts[echo_val]
            if not fut.done():
                fut.set_result(self.parse_receipt_message_id(data))
            return

        # 2. Otherwise treat as standard inbound BridgeEvent
        if data.get("event_type", "message") != "message":
            return
        self.total_events_received += 1
        if self._paused:
            return
        try:
            event = BridgeEvent.model_validate(data)
        except Exception:
            logger.warning("Failed to parse inbound BridgeEvent: %s", raw[:200])
            return
        if self._event_handler is not None:
            asyncio.create_task(self._event_handler(event))

    # ------------------------------------------------------------------
    # HTTP Ops Endpoints (5 configurable endpoints: status/health/reload/reconnect/restart_upstream)
    # ------------------------------------------------------------------

    def build_ops_request_body(
        self, operation: str, extra_body: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        endpoints = self.config_mgr.config.bridge.ops_endpoints
        payload: dict[str, Any] = {}
        if operation == "restart_upstream":
            payload["confirm"] = bool(endpoints.restart_upstream_confirm)
            if endpoints.restart_upstream_exe_path.strip():
                payload["exe_path"] = endpoints.restart_upstream_exe_path.strip()
        if extra_body:
            for k, v in extra_body.items():
                if v is not None and v != "":
                    payload[k] = v
        return payload or None

    async def call_ops(self, operation: str, extra_body: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = self.config_mgr.config.bridge
        endpoints = cfg.ops_endpoints
        path_map = {
            "status": ("GET", endpoints.status),
            "health": ("GET", endpoints.health),
            "reload": ("POST", endpoints.reload),
            "reconnect": ("POST", endpoints.reconnect),
            "restart_upstream": ("POST", endpoints.restart_upstream),
        }
        if operation not in path_map:
            raise ValueError(f"Unsupported bridge ops operation: {operation}")
        method, path = path_map[operation]
        url = f"{cfg.ops_base_url.rstrip('/')}/{path.lstrip('/')}"
        json_body = self.build_ops_request_body(operation, extra_body) if method == "POST" else None
        try:
            async with httpx.AsyncClient(timeout=cfg.ops_timeout_seconds, trust_env=False) as client:
                resp = await client.request(method, url, json=json_body)
                try:
                    body = resp.json()
                except Exception:
                    body = {"text": resp.text}
                return {
                    "ok": resp.is_success,
                    "operation": operation,
                    "url": url,
                    "status_code": resp.status_code,
                    "data": body,
                }
        except Exception as exc:
            return {
                "ok": False,
                "operation": operation,
                "url": url,
                "status_code": 0,
                "error": str(exc),
            }

    def get_telemetry(self) -> dict[str, Any]:
        return {
            "enabled": self.config_mgr.config.bridge.enabled,
            "ws_url": self.config_mgr.config.bridge.ws_url,
            "ops_base_url": self.config_mgr.config.bridge.ops_base_url,
            "ws_connected": self.ws_connected,
            "paused": self._paused,
            "dry_run": self.config_mgr.config.app.dry_run,
            "queue_size": self.queue_size,
            "min_send_interval_ms": self.config_mgr.config.bridge.min_send_interval_ms,
            "next_send_wait_ms": self.next_send_wait_ms(),
            "reconnect_attempts": self.reconnect_attempts,
            "last_error": self.last_error,
            "total_events_received": self.total_events_received,
            "total_actions_sent": self.total_actions_sent,
        }
