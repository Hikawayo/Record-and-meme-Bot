"""Tests for legacy 5-table SQLite compatibility, pre-migration backup, and lossless migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from bot_core.storage.database import CURRENT_SCHEMA_VERSION, Database
from bot_core.storage.repositories import Repository


def _build_legacy_v0_db(db_path: Path) -> None:
    """Create a legacy v0 SQLite database with the exact 5 original tables (no hit_count column)."""
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE records (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT,
            msg_id TEXT,
            sender TEXT,
            sender_name TEXT,
            group_id TEXT,
            sent_at INTEGER,
            created_at TEXT,
            kind TEXT,
            file_path TEXT,
            recorder TEXT,
            recorder_name TEXT,
            no_card INTEGER
        );
        CREATE TABLE collections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT,
            name TEXT,
            account TEXT,
            display TEXT,
            created_at TEXT,
            source TEXT,
            creator TEXT
        );
        CREATE TABLE collection_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coll_id INTEGER,
            seq INTEGER,
            file_path TEXT,
            kind TEXT,
            created_at TEXT,
            added_by TEXT
        );
        CREATE TABLE collection_aliases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            coll_id INTEGER,
            alias TEXT,
            created_by TEXT,
            created_at TEXT
        );
        CREATE TABLE image_hashes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            seq INTEGER,
            sha256 TEXT,
            phash TEXT,
            dhash TEXT,
            width INTEGER,
            height INTEGER,
            file_size INTEGER,
            is_animated INTEGER,
            file_path TEXT,
            created_at TEXT
        );

        INSERT INTO records (seq, content, msg_id, sender, sender_name, group_id, sent_at, created_at, kind, file_path, recorder, recorder_name, no_card)
        VALUES (10, '老库历史语录测试', 'legacy_m1', 'a00123', 'Alice', 'g1', 1700000000123, '2025-05-01 12:30:00', 'text', '', 'u002', 'Bob', 0);

        INSERT INTO collections (id, kind, name, account, display, created_at, source, creator)
        VALUES (1, 'custom', 'demo_collection', '', '示例合集', '2025-05-01 12:31:00', 'legacy', 'u002');

        INSERT INTO collection_aliases (id, coll_id, alias, created_by, created_at)
        VALUES (1, 1, 'demo_alias', 'u002', '2025-05-01 12:32:00');
        """
    )
    conn.commit()
    conn.close()


def test_legacy_v0_backup_and_lossless_migration(tmp_path: Path):
    db_path = tmp_path / "legacy_bot.db"
    backup_dir = tmp_path / "backups"
    _build_legacy_v0_db(db_path)

    # First open triggers pre-migration online backup + lossless v0 -> v1 migration
    db = Database(db_path, backup_dir=backup_dir)
    try:
        assert db.get_schema_version() == CURRENT_SCHEMA_VERSION
        assert db.last_backup_path is not None
        assert db.last_backup_path.exists()

        repo = Repository(db)
        rec = repo.get_record(10)
        assert rec is not None
        assert rec.content == "老库历史语录测试"
        assert rec.sent_at == 1700000000123
        assert rec.created_at == "2025-05-01 12:30:00"
        assert rec.hit_count == 1
        assert rec.no_card == 0

        coll = repo.find_collection_by_name_or_alias("demo_alias")
        assert coll is not None
        assert coll.name == "demo_collection"
        assert coll.kind == "custom"
    finally:
        db.close()

    # Re-opening must be idempotent and NOT re-trigger migration backup
    db2 = Database(db_path, backup_dir=backup_dir)
    try:
        assert db2.get_schema_version() == CURRENT_SCHEMA_VERSION
        assert db2.last_backup_path is None
    finally:
        db2.close()
