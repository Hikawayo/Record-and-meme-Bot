"""Tests for Section 3.2 performance, stability, and Windows script robustness."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from PIL import Image

from bot_core.models import OutboundAction
from tests.conftest import make_test_gif, make_test_png


def test_animated_quote_card_single_pass_outbound_fit(isolated_runtime):
    """Animated GIF quote card rendered with fit_outbound=True should already fit outbound limits."""
    rt = isolated_runtime
    rt.config_mgr.update({"media": {"outbound_compress_mode": "fixed", "outbound_max_width": 260, "outbound_max_height": 280}}, backup=False)

    async def _run():
        gif_bytes = make_test_gif(400, 400)
        ing = await rt.media_store.ingest_record_image(
            raw_bytes=gif_bytes,
            filename_hint="anim.gif",
            sender="u001",
            sender_name="Alice",
            group_id="g1",
            recorder="u002",
        )
        assert ing.record is not None
        card_path = await rt.card_renderer.render_quote_card(ing.record, fit_outbound=True)
        with Image.open(card_path) as im:
            assert im.width <= 260
            assert im.height <= 280
            assert getattr(im, "is_animated", False)
        # Subsequent fit_outbound_image must be a zero-copy no-op returning the exact same path
        after = await rt.media_store.fit_outbound_image_async(card_path, exempt=False)
        assert after == card_path.resolve()

    asyncio.run(_run())


def test_media_store_async_wrappers(isolated_runtime):
    """Async Pillow helpers run off-thread and return expected values."""
    rt = isolated_runtime

    async def _run():
        png = make_test_png(480, 480, seed=7)
        tmp = rt.media_store.temp_dir / "async_probe.png"
        tmp.write_bytes(png)
        info = await rt.media_store.inspect_file_async(tmp)
        assert info.width == 480 and info.height == 480

        ing = await rt.media_store.ingest_record_image(
            raw_bytes=png, filename_hint="p.png", sender="u001", group_id="g1"
        )
        thumb = await rt.media_store.get_thumbnail_path_async(ing.file_path)
        assert thumb is not None and thumb.exists()

        bf = await rt.media_store.backfill_missing_hashes_async()
        assert bf["total"] == 0

    asyncio.run(_run())


def test_bridge_client_skips_receipt_wait_and_cleans_futures_on_stop(isolated_runtime):
    """BridgeClient skips 5s receipt wait when need_id=False and resolves pending futures on stop()."""
    rt = isolated_runtime

    class _DummyWS:
        def __init__(self):
            self.sent: list[str] = []

        async def send(self, payload: str):
            self.sent.append(payload)

        async def close(self):
            pass

    async def _run():
        ws = _DummyWS()
        rt.bridge._ws = ws
        rt.bridge.ws_connected = True
        await rt.bridge.start()
        try:
            # need_id=False should return immediately without blocking 5s for receipt
            res = await asyncio.wait_for(
                rt.bridge.send_text("g1", "hello fast", need_id=False, source="bridge"),
                timeout=1.0,
            )
            assert res == ""
            assert len(ws.sent) == 1

            # Simulate a pending receipt future and ensure stop() cleans it up cleanly
            loop = asyncio.get_running_loop()
            pending = loop.create_future()
            rt.bridge._pending_receipts["echo_pending"] = pending
        finally:
            await rt.bridge.stop()

        assert pending.done()
        assert pending.result() == ""
        assert len(rt.bridge._pending_receipts) == 0

    asyncio.run(_run())


def test_windows_batch_scripts_port_regex_scoped_to_web_admin():
    """start.bat and update.bat must not match port=... from a different TOML section."""
    repo_root = Path(__file__).resolve().parent.parent
    pattern = r"(?ms)\[web_admin\][^\[]*?port\s*=\s*(\d+)"
    for name in ("scripts/start.bat", "scripts/update.bat"):
        text = (repo_root / name).read_text(encoding="utf-8")
        assert r"\[web_admin\][^\[]*?port\s*=\s*(\d+)" in text

    # Verify regex behavior against a TOML where [web_admin] omits port and another section has port
    sample = "[web_admin]\nhost = '127.0.0.1'\n[other]\nport = 9999\n"
    assert re.search(pattern, sample) is None
    sample_ok = "[web_admin]\nhost = '127.0.0.1'\nport = 8123\n[other]\nport = 9999\n"
    m = re.search(pattern, sample_ok)
    assert m is not None and m.group(1) == "8123"
