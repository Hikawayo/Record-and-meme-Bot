"""Application runtime container assembling all bot-core services and lifecycle tasks."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from bot_core.config import ConfigManager
from bot_core.services.bridge_client import BridgeClient
from bot_core.services.card_renderer import CardRenderer
from bot_core.services.collection_service import CollectionService
from bot_core.services.command_router import CommandRouter
from bot_core.services.governance import GovernanceService
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.services.meme_service import MemeService
from bot_core.services.simulator_service import SimulatorService
from bot_core.storage.database import Database
from bot_core.storage.repositories import Repository

logger = logging.getLogger(__name__)


class BotRuntime:
    """Owns the full lifecycle of bot-core services."""

    def __init__(self, project_root: Path, config_path: Path | None = None) -> None:
        self.project_root = project_root.resolve()
        self.started_at = time.time()
        self.config_mgr = ConfigManager(self.project_root, config_path=config_path)
        self.config_mgr.ensure_runtime_dirs()

        self.db = Database(self.config_mgr.db_path, backup_dir=self.config_mgr.backup_dir)
        self.repo = Repository(self.db)
        self.identity = IdentityService(self.config_mgr, self.repo)
        self.media_store = MediaStore(self.config_mgr, self.db, self.repo, identity=self.identity)
        self.bridge = BridgeClient(self.config_mgr)
        self.governance = GovernanceService(self.config_mgr, self.identity, self.bridge)
        self.card_renderer = CardRenderer(self.config_mgr, self.identity, self.media_store)
        self.meme_service = MemeService(self.config_mgr, self.repo, self.identity, self.media_store)
        self.collection_service = CollectionService(self.repo, self.identity, self.media_store)
        self.router = CommandRouter(
            config_mgr=self.config_mgr,
            repo=self.repo,
            identity=self.identity,
            media_store=self.media_store,
            card_renderer=self.card_renderer,
            meme_service=self.meme_service,
            collection_service=self.collection_service,
            governance=self.governance,
            bridge=self.bridge,
        )
        self.simulator = SimulatorService(
            self.config_mgr,
            self.bridge,
            self.router,
            self.media_store,
        )

        self.bridge.set_event_handler(self._on_bridge_event)
        self.config_mgr.register_reload_callback(self._on_config_reload)
        self._cleanup_task: asyncio.Task[None] | None = None
        self._last_auto_backup_ts: float = self._detect_latest_scheduled_backup_mtime()

    def _detect_latest_scheduled_backup_mtime(self) -> float:
        if not self.db.backup_dir.exists():
            return 0.0
        backups = list(self.db.backup_dir.glob("bot_scheduled_*.db"))
        if not backups:
            return 0.0
        return max(p.stat().st_mtime for p in backups)

    async def _on_bridge_event(self, event) -> None:
        await self.router.handle_event(event, source="bridge")

    def _on_config_reload(self, _cfg) -> None:
        self.identity.rebuild_index()

    async def start(self) -> None:
        await self.meme_service.refresh_templates()
        await self.bridge.start()
        self._cleanup_task = asyncio.create_task(self._temp_cleanup_loop(), name="temp-cleanup-loop")
        logger.info("BotRuntime started (data_dir=%s)", self.config_mgr.data_dir)

    async def stop(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None
        self.router.cancel_pending_recalls()
        await self.bridge.stop()
        self.db.close()
        logger.info("BotRuntime stopped")

    async def _temp_cleanup_loop(self) -> None:
        while True:
            try:
                removed = self.media_store.cleanup_expired_temp()
                if removed:
                    logger.info("Cleaned %d expired temp files", removed)
            except Exception:
                logger.exception("Error during periodic temp cleanup")
            try:
                interval_h = int(self.config_mgr.config.app.auto_backup_interval_hours or 0)
                if interval_h > 0:
                    now_ts = time.time()
                    if (now_ts - self._last_auto_backup_ts) >= interval_h * 3600:
                        await asyncio.to_thread(self.db.backup_database, "scheduled")
                        self._last_auto_backup_ts = now_ts
            except Exception:
                logger.exception("Error during scheduled SQLite hot backup")
            await asyncio.sleep(1800)

    def uptime_seconds(self) -> int:
        return max(0, int(time.time() - self.started_at))
