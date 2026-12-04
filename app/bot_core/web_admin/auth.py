"""Role-based session authentication (guest read-only vs admin full access)."""

from __future__ import annotations

import hmac
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request, Response

from bot_core.config import ConfigManager

SESSION_COOKIE = "rmb_admin_session"


class AuthManager:
    """Lightweight in-memory HttpOnly cookie session store for Web Admin."""

    def __init__(self, config_mgr: ConfigManager) -> None:
        self.config_mgr = config_mgr
        self._sessions: dict[str, float] = {}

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

    def is_admin(self, request: Request) -> bool:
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

    def status_payload(self, request: Request) -> dict[str, Any]:
        cfg = self.config_mgr.config
        return {
            "role": "admin" if self.is_admin(request) else "guest",
            "is_admin": self.is_admin(request),
            "debug_mode": cfg.app.debug_mode,
            "allow_debug_quick_admin": cfg.app.debug_mode and cfg.web_admin.allow_debug_quick_admin,
        }
