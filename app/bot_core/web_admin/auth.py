"""Role-based session authentication (guest read-only vs admin full access)."""

from __future__ import annotations

import hmac
import secrets
import time
from collections import deque
from typing import Any

from fastapi import HTTPException, Request, Response

from bot_core.config import ConfigManager

SESSION_COOKIE = "rmb_admin_session"


class AuthManager:
    """Lightweight in-memory HttpOnly cookie session store for Web Admin."""

    def __init__(self, config_mgr: ConfigManager) -> None:
        self.config_mgr = config_mgr
        self._sessions: dict[str, float] = {}
        self._rate_buckets: dict[tuple[str, str], deque[float]] = {}

    def verify_password(self, password: str) -> bool:
        expected = self.config_mgr.config.web_admin.admin_password or ""
        if not expected:
            return True
        return hmac.compare_digest(password, expected)

    def create_session(self, response: Response) -> str:
        token = secrets.token_urlsafe(32)
        ttl_sec = max(3600, self.config_mgr.config.web_admin.session_ttl_hours * 3600)
        self._sessions[token] = time.time() + ttl_sec
        response.set_cookie(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="lax",
            max_age=ttl_sec,
            path="/",
        )
        return token

    def clear_session(self, request: Request, response: Response) -> None:
        token = request.cookies.get(SESSION_COOKIE, "")
        if token:
            self._sessions.pop(token, None)
        response.delete_cookie(key=SESSION_COOKIE, path="/")

    @staticmethod
    def is_loopback_request(request: Request) -> bool:
        """Return True only when the TCP peer is direct local loopback (not proxied from LAN)."""
        if request.headers.get("x-forwarded-for") or request.headers.get("x-real-ip"):
            return False
        client = getattr(request, "client", None)
        host = getattr(client, "host", "") if client else ""
        return host in ("127.0.0.1", "::1", "localhost")

    def is_admin(self, request: Request) -> bool:
        if self.config_mgr.config.web_admin.auto_admin_on_loopback and self.is_loopback_request(request):
            return True
        token = request.cookies.get(SESSION_COOKIE, "")
        if not token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()
        if not token:
            return False
        exp = self._sessions.get(token)
        if exp is None:
            return False
        if time.time() > exp:
            self._sessions.pop(token, None)
            return False
        return True

    def require_admin(self, request: Request) -> None:
        if not self.is_admin(request):
            raise HTTPException(status_code=403, detail="需要管理员权限")

    def can_edit_remark(self, request: Request) -> bool:
        return self.is_admin(request) or bool(self.config_mgr.config.web_admin.allow_guest_edit_remark)

    def require_remark_edit_permission(self, request: Request) -> None:
        if self.is_admin(request):
            return
        if not self.config_mgr.config.web_admin.allow_guest_edit_remark:
            raise HTTPException(status_code=403, detail="当前未开启访客编辑备注权限，需要管理员权限")
        self.check_guest_rate_limit(request, "record_remark_edit", limit=20, window_seconds=60)

    @staticmethod
    def client_ip(request: Request) -> str:
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            return xff.split(",")[0].strip()
        xri = request.headers.get("x-real-ip", "").strip()
        if xri:
            return xri
        client = getattr(request, "client", None)
        return getattr(client, "host", "") if client else "unknown"

    def check_guest_rate_limit(
        self,
        request: Request,
        bucket: str,
        *,
        limit: int,
        window_seconds: int = 60,
    ) -> None:
        """Enforce per-IP sliding-window rate limit for non-admin guest calls."""
        if self.is_admin(request):
            return
        now = time.monotonic()
        key = (bucket, self.client_ip(request))
        dq = self._rate_buckets.setdefault(key, deque())
        cutoff = now - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            raise HTTPException(status_code=429, detail="请求过于频繁，请稍后再试")
        dq.append(now)

    def can_use_debug_quick_admin(self, request: Request) -> bool:
        cfg = self.config_mgr.config
        return bool(
            cfg.app.debug_mode
            and cfg.web_admin.allow_debug_quick_admin
            and self.is_loopback_request(request)
        )

    def status_payload(self, request: Request) -> dict[str, Any]:
        cfg = self.config_mgr.config
        is_loopback = self.is_loopback_request(request)
        auto_admin = cfg.web_admin.auto_admin_on_loopback and is_loopback
        admin = self.is_admin(request)
        return {
            "role": "admin" if admin else "guest",
            "is_admin": admin,
            "is_loopback": is_loopback,
            "auto_admin_loopback": auto_admin,
            "allow_guest_edit_remark": bool(cfg.web_admin.allow_guest_edit_remark),
            "debug_mode": cfg.app.debug_mode,
            "allow_debug_quick_admin": self.can_use_debug_quick_admin(request),
        }
