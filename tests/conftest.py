"""Shared pytest fixtures for Record-and-meme-Bot test suite."""

from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_DIR = REPO_ROOT / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from bot_core.runtime import BotRuntime  # noqa: E402


def make_test_png(width: int = 160, height: int = 160, seed: int = 1) -> bytes:
    """Create a deterministic structured PNG so pHash/dHash have rich gradients."""
    img = Image.new("RGB", (width, height), (240, 245, 246))
    draw = ImageDraw.Draw(img)
    r = (seed * 53) % 200 + 30
    g = (seed * 97) % 200 + 30
    b = (seed * 149) % 200 + 30
    draw.rectangle((0, 0, width // 2, height // 2), fill=(r, g, b))
    draw.ellipse((width // 4, height // 4, width * 3 // 4, height * 3 // 4), fill=(255 - r, g, 255 - b))
    draw.line((0, height, width, 0), fill=(31, 58, 64), width=max(2, width // 24))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def make_test_gif(width: int = 120, height: int = 120) -> bytes:
    """Create a 3-frame animated GIF."""
    frames = []
    colors = [(0, 170, 187), (217, 130, 43), (230, 80, 128)]
    for idx, col in enumerate(colors):
        im = Image.new("RGB", (width, height), (247, 250, 249))
        draw = ImageDraw.Draw(im)
        draw.ellipse((12 + idx * 14, 20, 72 + idx * 14, 80), fill=col)
        frames.append(im)
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=80, loop=0)
    return buf.getvalue()


@pytest.fixture
def isolated_runtime(tmp_path: Path):
    """Create an isolated BotRuntime backed by tmp_path with mock meme engine and zero send delay."""
    example_src = REPO_ROOT / "config.example.toml"
    (tmp_path / "config.example.toml").write_text(example_src.read_text(encoding="utf-8"), encoding="utf-8")
    rt = BotRuntime(tmp_path)
    rt.config_mgr.update(
        {
            "bridge": {"enabled": False, "min_send_interval_ms": 0},
            "meme_engine": {"mock_mode": "always"},
            "governance": {
                "admin_accounts": ["u004"],
                "meme_quota_limit": 2,
                "meme_quota_window_seconds": 300,
                "quota_warn_recall_seconds": 0,
                "group_cooldown_seconds": 0,
            },
        },
        backup=False,
    )
    yield rt
    rt.db.close()
