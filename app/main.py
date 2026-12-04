"""Main entry point for Record-and-meme-Bot (bot-core + Web Admin)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import uvicorn

APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from bot_core.config import ConfigManager  # noqa: E402
from bot_core.web_admin.app import create_app  # noqa: E402


def main() -> None:
    cfg_mgr = ConfigManager(PROJECT_ROOT)
    cfg = cfg_mgr.config
    logging.basicConfig(
        level=getattr(logging, cfg.app.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    app = create_app(PROJECT_ROOT)
    uvicorn.run(
        app,
        host=cfg.web_admin.host,
        port=cfg.web_admin.port,
        log_level=cfg.app.log_level.lower(),
    )


if __name__ == "__main__":
    main()
