"""SQLite database manager with legacy 5-table compatibility and lossless migration."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

CURRENT_SCHEMA_VERSION = 4

LEGACY_TABLES = ("records", "collections", "collection_items", "collection_aliases", "image_hashes")


def now_created_at() -> str:
    """Return timestamp formatted strictly as YYYY-MM-DD HH:MM:SS."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def now_sent_at_ms() -> int:
    """Return 13-digit millisecond epoch timestamp."""
    return int(time.time() * 1000)


class Database:
    """Thread-safe SQLite WAL manager supporting lossless legacy migrations."""

    def __init__(self, db_path: Path, backup_dir: Path | None = None) -> None:
        self.db_path = db_path.resolve()
        self.backup_dir = (backup_dir or (self.db_path.parent / "backups")).resolve()
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.last_backup_path: Path | None = None
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute statements atomically inside a single SQLite IMMEDIATE transaction."""
        with self._lock:
            conn = self.conn
            in_tx = conn.in_transaction
            if not in_tx:
                conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                if not in_tx:
                    conn.execute("COMMIT;")
            except Exception:
                if not in_tx and conn.in_transaction:
                    conn.execute("ROLLBACK;")
                raise

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            yield self.conn

    def _existing_tables(self, conn: sqlite3.Connection) -> set[str]:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table';").fetchall()
        return {row["name"] for row in rows}

    def _table_columns(self, conn: sqlite3.Connection, table: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
        return {row["name"] for row in rows}

    def backup_database(self, tag: str = "migration") -> Path:
        """Create a consistent online backup of the SQLite database."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = self.backup_dir / f"bot_{tag}_{ts}.db"
        with self._lock:
            src = self.conn
            dst_conn = sqlite3.connect(str(dest))
            try:
                src.backup(dst_conn)
            finally:
                dst_conn.close()
        self.last_backup_path = dest
        # Retain latest 15 DB backups
        backups = sorted(self.backup_dir.glob("bot_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in backups[15:]:
            stale.unlink(missing_ok=True)
        logger.info("Database backed up to %s", dest)
        return dest

    def initialize(self) -> None:
        """Create fresh schema or run lossless incremental migrations on legacy DBs."""
        with self._lock:
            existed_before = self.db_path.exists() and self.db_path.stat().st_size > 0
            conn = self.conn
            tables = self._existing_tables(conn)
            has_legacy_tables = bool(tables.intersection(LEGACY_TABLES))
            user_version = int(conn.execute("PRAGMA user_version;").fetchone()[0])

            if existed_before and has_legacy_tables and user_version < CURRENT_SCHEMA_VERSION:
                self.backup_database(tag=f"pre_v{user_version}_to_v{CURRENT_SCHEMA_VERSION}")

            with self.transaction() as tx:
                self._ensure_base_tables(tx)
                if user_version < 1:
                    self._migrate_to_v1(tx)
                    tx.execute("PRAGMA user_version = 1;")
                if user_version < 2:
                    self._migrate_to_v2(tx)
                    tx.execute("PRAGMA user_version = 2;")
                if user_version < 3:
                    self._migrate_to_v3(tx)
                    tx.execute("PRAGMA user_version = 3;")
                if user_version < 4:
                    self._migrate_to_v4(tx)
                    tx.execute("PRAGMA user_version = 4;")

    def _ensure_base_tables(self, conn: sqlite3.Connection) -> None:
        """Ensure all 5 legacy-compatible tables and auxiliary metadata tables exist."""
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS records (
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
                recorder_name TEXT DEFAULT '',
                no_card INTEGER DEFAULT 0,
                hit_count INTEGER NOT NULL DEFAULT 1,
                remark TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL DEFAULT 'custom',
                name TEXT NOT NULL,
                account TEXT DEFAULT '',
                display TEXT DEFAULT '',
                created_at TEXT DEFAULT '',
                source TEXT DEFAULT '',
                creator TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collection_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                coll_id INTEGER NOT NULL,
                seq INTEGER DEFAULT 0,
                file_path TEXT DEFAULT '',
                kind TEXT DEFAULT 'image',
                created_at TEXT DEFAULT '',
                added_by TEXT DEFAULT '',
                content TEXT DEFAULT '',
                sender TEXT DEFAULT '',
                sender_name TEXT DEFAULT '',
                sent_at INTEGER DEFAULT 0
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collection_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                coll_id INTEGER NOT NULL,
                alias TEXT NOT NULL,
                created_by TEXT DEFAULT '',
                created_at TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS image_hashes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seq INTEGER NOT NULL,
                sha256 TEXT DEFAULT '',
                phash TEXT DEFAULT '',
                dhash TEXT DEFAULT '',
                width INTEGER DEFAULT 0,
                height INTEGER DEFAULT 0,
                file_size INTEGER DEFAULT 0,
                is_animated INTEGER DEFAULT 0,
                file_path TEXT DEFAULT '',
                created_at TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS group_meta (
                group_id TEXT PRIMARY KEY,
                remark TEXT DEFAULT '',
                updated_at TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS draw_history (
                chat_id TEXT NOT NULL DEFAULT '',
                item_type TEXT NOT NULL,
                item_id TEXT NOT NULL,
                draw_count INTEGER NOT NULL DEFAULT 0,
                last_drawn_ts REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, item_type, item_id)
            );
            """
        )

    def _migrate_to_v1(self, conn: sqlite3.Connection) -> None:
        """Idempotent lossless incremental migration from v0 legacy DB to v1."""
        record_cols = self._table_columns(conn, "records")
        if "hit_count" not in record_cols:
            conn.execute("ALTER TABLE records ADD COLUMN hit_count INTEGER NOT NULL DEFAULT 1;")
            logger.info("Added lossless column records.hit_count")

        # Defensive checks for any very old schemas missing optional columns
        if "no_card" not in record_cols:
            conn.execute("ALTER TABLE records ADD COLUMN no_card INTEGER DEFAULT 0;")

        # Add performance indexes (never alters existing table data)
        indexes = [
            "CREATE INDEX IF NOT EXISTS idx_records_group_id ON records(group_id);",
            "CREATE INDEX IF NOT EXISTS idx_records_sender ON records(sender);",
            "CREATE INDEX IF NOT EXISTS idx_records_msg_id ON records(msg_id);",
            "CREATE INDEX IF NOT EXISTS idx_records_kind ON records(kind);",
            "CREATE INDEX IF NOT EXISTS idx_collections_kind_name ON collections(kind, name);",
            "CREATE INDEX IF NOT EXISTS idx_collections_account ON collections(account);",
            "CREATE INDEX IF NOT EXISTS idx_coll_items_coll_id ON collection_items(coll_id);",
            "CREATE INDEX IF NOT EXISTS idx_coll_items_seq ON collection_items(seq);",
            "CREATE INDEX IF NOT EXISTS idx_coll_aliases_alias ON collection_aliases(alias);",
            "CREATE INDEX IF NOT EXISTS idx_coll_aliases_coll_id ON collection_aliases(coll_id);",
            "CREATE INDEX IF NOT EXISTS idx_image_hashes_seq ON image_hashes(seq);",
            "CREATE INDEX IF NOT EXISTS idx_image_hashes_sha256 ON image_hashes(sha256);",
        ]
        for sql in indexes:
            conn.execute(sql)

    def _migrate_to_v2(self, conn: sqlite3.Connection) -> None:
        """Idempotent lossless migration v1 -> v2: extend collection_items for standalone text quotes."""
        ci_cols = self._table_columns(conn, "collection_items")
        if "content" not in ci_cols:
            conn.execute("ALTER TABLE collection_items ADD COLUMN content TEXT DEFAULT '';")
        if "sender" not in ci_cols:
            conn.execute("ALTER TABLE collection_items ADD COLUMN sender TEXT DEFAULT '';")
        if "sender_name" not in ci_cols:
            conn.execute("ALTER TABLE collection_items ADD COLUMN sender_name TEXT DEFAULT '';")
        if "sent_at" not in ci_cols:
            conn.execute("ALTER TABLE collection_items ADD COLUMN sent_at INTEGER DEFAULT 0;")

    def _migrate_to_v3(self, conn: sqlite3.Connection) -> None:
        """Idempotent lossless migration v2 -> v3: add draw_history index for weighted anti-repeat draws."""
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_draw_history_chat_ts ON draw_history(chat_id, last_drawn_ts DESC);"
        )

    def _migrate_to_v4(self, conn: sqlite3.Connection) -> None:
        """Idempotent lossless migration v3 -> v4: add records.remark for searchable image/quote remarks."""
        record_cols = self._table_columns(conn, "records")
        if "remark" not in record_cols:
            conn.execute("ALTER TABLE records ADD COLUMN remark TEXT DEFAULT '';")
            logger.info("Added lossless column records.remark")

    def get_schema_version(self) -> int:
        with self.read() as conn:
            return int(conn.execute("PRAGMA user_version;").fetchone()[0])
