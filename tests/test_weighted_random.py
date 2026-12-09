"""Tests for Schema v3 persistent per-chat weighted anti-repeat random draw engine."""

from __future__ import annotations

import asyncio
import random
import sqlite3
from pathlib import Path

from bot_core import __version__
from bot_core.config import ConfigManager
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.services.meme_service import MemeService
from bot_core.storage.database import CURRENT_SCHEMA_VERSION, Database
from bot_core.storage.repositories import Repository


def _make_repo(tmp_path: Path) -> tuple[Database, Repository]:
    db = Database(tmp_path / "bot.db", backup_dir=tmp_path / "backups")
    return db, Repository(db)


def test_version_and_schema_v3_migration(tmp_path: Path) -> None:
    """Upgrading a legacy v0 DB preserves all 5 tables and migrates cleanly to Schema v3."""
    assert __version__ == "1.0.9"
    db_file = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_file))
    conn.execute(
        """
        CREATE TABLE records (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT DEFAULT '',
            msg_id TEXT DEFAULT '',
            sender TEXT DEFAULT '',
            sender_name TEXT DEFAULT '',
            group_id TEXT DEFAULT '',
            sent_at INTEGER DEFAULT 0,
            created_at TEXT DEFAULT '',
            kind TEXT DEFAULT 'text',
            file_path TEXT DEFAULT '',
            recorder TEXT DEFAULT '',
            recorder_name TEXT DEFAULT ''
        );
        """
    )
    conn.execute("INSERT INTO records (content, sender, group_id, kind) VALUES ('hello', 'u1', 'g1', 'text');")
    conn.commit()
    conn.close()

    db = Database(db_file, backup_dir=tmp_path / "backups")
    assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
    assert db.get_schema_version() >= 3
    repo = Repository(db)
    assert repo.get_record(1) is not None
    with db.read() as rconn:
        tbl = rconn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='draw_history';"
        ).fetchone()
        assert tbl is not None
    db.close()


def test_small_pool_cycles_all_unseen_before_repeat(tmp_path: Path) -> None:
    """When pool size <= avoid_recent, drawing N times visits all N unique items with 0 repeats."""
    db, repo = _make_repo(tmp_path)
    try:
        for i in range(1, 6):
            repo.create_record(content=f"quote-{i}", sender="u1", sender_name="User1", group_id="g1")

        seen: list[int] = []
        for _ in range(5):
            picked = repo.pick_random_quote_pool(chat_id="g1", avoid_recent=10, unseen_weight=4.0)
            assert picked is not None
            kind, obj = picked
            assert kind == "record"
            seen.append(obj.seq)  # type: ignore[union-attr]

        assert len(set(seen)) == 5

        # Pool of 2 must strictly alternate without back-to-back repeats
        candidates = [("record", "1"), ("record", "2")]
        alt = [
            repo.pick_weighted_candidate(candidates, chat_id="g_alt", avoid_recent=10, now_ts=1000.0 + idx)
            for idx in range(6)
        ]
        for prev, curr in zip(alt, alt[1:]):
            assert prev != curr
    finally:
        db.close()


def test_unseen_items_strongly_weighted_over_drawn_items(tmp_path: Path) -> None:
    """Outside the hard cooldown window, never-drawn items are strongly preferred over heavily drawn ones."""
    db, repo = _make_repo(tmp_path)
    try:
        random.seed(42)
        base_ts = 1_700_000_000.0
        unseen_wins = 0
        trials = 100
        for _ in range(trials):
            with db.transaction() as tx:
                tx.execute("DELETE FROM draw_history WHERE chat_id = 'g_trial';")
                tx.execute(
                    "INSERT INTO draw_history (chat_id, item_type, item_id, draw_count, last_drawn_ts) VALUES ('g_trial', 'record', '1', 10, ?);",
                    (base_ts,),
                )
            chosen = repo.pick_weighted_candidate(
                [("record", "1"), ("record", "2")],
                chat_id="g_trial",
                avoid_recent=0,
                unseen_weight=4.0,
                now_ts=base_ts + 60.0,
            )
            if chosen == ("record", "2"):
                unseen_wins += 1

        assert unseen_wins >= 85
    finally:
        db.close()


def test_per_chat_isolation_and_persistence_across_restart(tmp_path: Path) -> None:
    """Draw history is isolated per chat_id and survives SQLite reopen."""
    db_file = tmp_path / "persist.db"
    db1 = Database(db_file, backup_dir=tmp_path / "backups")
    repo1 = Repository(db1)
    for i in range(1, 4):
        repo1.create_record(content=f"q{i}", sender="u1", sender_name="U1", group_id="g1")

    first = repo1.pick_random_quote_pool(chat_id="chat_A", avoid_recent=10)
    second = repo1.pick_random_quote_pool(chat_id="chat_A", avoid_recent=10)
    assert first is not None and second is not None
    assert first[1].seq != second[1].seq  # type: ignore[union-attr]

    # chat_B has independent history (all 3 unseen)
    count_b, _ = repo1.get_draw_stats("chat_B", "record", str(first[1].seq))  # type: ignore[union-attr]
    assert count_b == 0
    db1.close()

    # Reopen DB and verify 3rd draw in chat_A MUST pick the remaining unseen 3rd record
    db2 = Database(db_file, backup_dir=tmp_path / "backups")
    repo2 = Repository(db2)
    third = repo2.pick_random_quote_pool(chat_id="chat_A", avoid_recent=10)
    assert third is not None
    assert {first[1].seq, second[1].seq, third[1].seq} == {1, 2, 3}  # type: ignore[union-attr]
    db2.close()


def test_dual_pool_isolation_and_cascade_cleanup(tmp_path: Path) -> None:
    """Weighted random preserves hard dual-pool isolation and cleans up draw_history on delete."""
    db, repo = _make_repo(tmp_path)
    try:
        r1 = repo.create_record(content="only-quote", sender="u1", sender_name="U1", group_id="g1")
        custom_coll = repo.create_collection(kind="custom", name="表情图", display="表情图")
        c_item = repo.add_collection_item(coll_id=custom_coll.id, kind="image", file_path="uploads/a.png")

        for _ in range(5):
            q = repo.pick_random_quote_pool(chat_id="g1")
            assert q is not None and q[0] == "record" and q[1].seq == r1.seq  # type: ignore[union-attr]
            c = repo.pick_random_custom_pool(chat_id="g1")
            assert c is not None and c.id == c_item.id

        assert repo.get_draw_stats("g1", "record", str(r1.seq))[0] == 5
        assert repo.get_draw_stats("g1", "collection_item", str(c_item.id))[0] == 5

        repo.delete_records_cascade([r1.seq])
        assert repo.get_draw_stats("g1", "record", str(r1.seq))[0] == 0

        repo.delete_collection(custom_coll.id)
        assert repo.get_draw_stats("g1", "collection_item", str(c_item.id))[0] == 0
    finally:
        db.close()


def test_meme_template_weighted_anti_repeat(tmp_path: Path) -> None:
    """MemeService.pick_random_template persists per-chat anti-repeat in draw_history."""
    cfg_mgr = ConfigManager(tmp_path / "config.toml")
    cfg_mgr.config.meme_engine.mock_mode = "always"
    cfg_mgr.config.meme_engine.random_avoid_recent = 4
    db, repo = _make_repo(tmp_path)
    try:
        media = MediaStore(tmp_path / "media", cfg_mgr, repo)
        identity = IdentityService(cfg_mgr, repo)
        meme_svc = MemeService(cfg_mgr, repo, identity, media)
        asyncio.run(meme_svc.refresh_templates())
        enabled = meme_svc.list_templates(only_enabled=True)
        assert len(enabled) >= 4

        picked_keys = [meme_svc.pick_random_template(chat_id="g_meme").key for _ in range(4)]  # type: ignore[union-attr]
        assert len(set(picked_keys)) == 4
        for k in picked_keys:
            assert repo.get_draw_stats("g_meme", "meme_template", k)[0] == 1
    finally:
        db.close()


def test_random_meme_command_announces_template_name(isolated_runtime, monkeypatch) -> None:
    """/随机表情 sends the generated meme image and follows up with '随机到了这个：<表情名>'."""
    from bot_core.models import BridgeEvent, EventSegment, EventSender

    rt = isolated_runtime
    rt.config_mgr.config.meme_engine.mock_mode = "always"
    asyncio.run(rt.meme_service.refresh_templates())
    captured: list[tuple[str, str]] = []

    async def _fake_send_image(chat_id: str, file_path: str, **kwargs):
        captured.append(("send_image", file_path))
        return "img_id"

    async def _fake_send_text(chat_id: str, text: str, **kwargs):
        captured.append(("send_text", text))
        return "txt_id"

    monkeypatch.setattr(rt.bridge, "send_image", _fake_send_image)
    monkeypatch.setattr(rt.bridge, "send_text", _fake_send_text)

    ev = BridgeEvent(
        event_type="message",
        message_id="m_rand_meme_1",
        chat_id="g_rand",
        sender=EventSender(user_id="u001", nickname="Tester"),
        segments=[EventSegment(type="text", text="/随机表情")],
    )
    res = asyncio.run(rt.router.handle_event(ev, source="simulator"))
    assert res["handled"] is True
    assert res.get("meme_key")
    tpl = rt.meme_service.get_template(res["meme_key"])
    assert tpl is not None
    expected_name = tpl.keywords[0] if tpl.keywords else tpl.key

    assert len(captured) == 2
    assert captured[0][0] == "send_image"
    assert captured[1] == ("send_text", f"随机到了这个：{expected_name}")
