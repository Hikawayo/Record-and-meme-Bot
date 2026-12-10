"""FastAPI application factory assembling all routers, auth, lifecycle, and prebuilt SPA static assets."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bot_core import __version__
from bot_core.runtime import BotRuntime
from bot_core.web_admin.auth import AuthManager
from bot_core.web_admin.routers import collections, health, media, memes, records, settings, simulator

audit_logger = logging.getLogger("bot_core.web_admin.audit")
MUTATING_HTTP_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


class LoginRequest(BaseModel):
    password: str = ""
    quick_debug: bool = False


def create_app(
    project_root: Path | None = None,
    *,
    config_path: Path | None = None,
    runtime: BotRuntime | None = None,
) -> FastAPI:
    root = (project_root or Path(__file__).resolve().parents[3]).resolve()
    rt = runtime or BotRuntime(root, config_path=config_path)
    auth = AuthManager(rt.config_mgr)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await rt.start()
        try:
            yield
        finally:
            await rt.stop()

    app = FastAPI(
        title="Record-and-meme-Bot",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.runtime = rt
    app.state.auth = auth

    @app.middleware("http")
    async def audit_mutating_requests(request: Request, call_next):
        if not request.url.path.startswith("/api/") or request.method not in MUTATING_HTTP_METHODS:
            return await call_next(request)
        start = time.perf_counter()
        role = "admin" if auth.is_admin(request) else "guest"
        ip = auth.client_ip(request)
        try:
            response = await call_next(request)
        except Exception:
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            audit_logger.warning(
                "[AUDIT] role=%s ip=%s method=%s path=%s status=500 duration_ms=%.1f",
                role,
                ip,
                request.method,
                request.url.path,
                elapsed_ms,
            )
            raise
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        log_fn = audit_logger.warning if response.status_code >= 400 else audit_logger.info
        log_fn(
            "[AUDIT] role=%s ip=%s method=%s path=%s status=%d duration_ms=%.1f",
            role,
            ip,
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response

    # Auth endpoints
    @app.get("/api/auth/status")
    async def auth_status(request: Request):
        return auth.status_payload(request)

    @app.post("/api/auth/login")
    async def auth_login(request: Request, response: Response, body: LoginRequest):
        if body.quick_debug:
            if not auth.can_use_debug_quick_admin(request):
                raise HTTPException(status_code=403, detail="调试快捷登录仅允许本机回环访问且需开启调试模式")
            auth.create_session(response)
            return {"ok": True, "role": "admin", "is_admin": True}
        if not auth.verify_password(body.password):
            raise HTTPException(status_code=401, detail="管理员口令错误")
        auth.create_session(response)
        return {"ok": True, "role": "admin", "is_admin": True}

    @app.post("/api/auth/logout")
    async def auth_logout(request: Request, response: Response):
        auth.clear_session(request, response)
        return {"ok": True, "role": "guest", "is_admin": False}

    # Register domain routers
    app.include_router(records.router)
    app.include_router(memes.router)
    app.include_router(collections.router)
    app.include_router(health.router)
    app.include_router(settings.router)
    app.include_router(simulator.router)
    app.include_router(media.router)

    # Prebuilt static frontend serving (app/web_dist/)
    web_dist = root / "app" / "web_dist"
    assets_dir = web_dist / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    async def spa_fallback(full_path: str):
        if full_path.startswith("api/") or full_path.startswith("ws/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        if web_dist.exists():
            candidate = (web_dist / full_path).resolve()
            try:
                candidate.relative_to(web_dist.resolve())
                if candidate.is_file():
                    return FileResponse(candidate)
            except ValueError:
                pass
            index_file = web_dist / "index.html"
            if index_file.exists():
                return FileResponse(index_file)
        return JSONResponse(
            {
                "service": "Record-and-meme-Bot",
                "version": __version__,
                "message": "Frontend static bundle (app/web_dist) not built yet. Run `cd web && npm run build`.",
            }
        )

    return app
