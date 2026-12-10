"""Transactional data-access layer for all 5 legacy-compatible tables and group metadata."""

from __future__ import annotations

import hashlib
import random
import sqlite3
import time
from typing import Any

from bot_core.models import (
    CollectionItemModel,
    CollectionModel,
    ImageHashModel,
    RecordModel,
)
from bot_core.storage.database import Database, now_created_at


def normalize_remark(raw: str) -> str:
    """Normalize pipe-separated remark keywords while preserving multi-word phrases inside each keyword."""
    s = (raw or "").strip()
    if not s:
        return ""
    if "|" not in s and "｜" not in s:
        return s
    parts: list[str] = []
    seen: set[str] = set()
    for part in s.replace("｜", "|").split("|"):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            parts.append(cleaned)
    return "|".join(parts)


def _row_to_record(row: sqlite3.Row) -> RecordModel:
    keys = row.keys()
    return RecordModel(
        seq=int(row["seq"]),
        content=row["content"] or "",
        msg_id=row["msg_id"] or "",
        sender=row["sender"] or "",
        sender_name=row["sender_name"] or "",
        group_id=row["group_id"] or "",
        sent_at=int(row["sent_at"] or 0),
        created_at=row["created_at"] or "",
        kind="image" if row["kind"] == "image" else "text",
        file_path=row["file_path"] or "",
        recorder=row["recorder"] or "",
        recorder_name=row["recorder_name"] or "",
        no_card=1 if int(row["no_card"] or 0) else 0,
        hit_count=int(row["hit_count"] or 1) if "hit_count" in keys else 1,
        remark=(row["remark"] or "") if "remark" in keys else "",
    )


def _row_to_image_hash(row: sqlite3.Row) -> ImageHashModel:
    return ImageHashModel(
        id=int(row["id"]),
        seq=int(row["seq"]),
        sha256=row["sha256"] or "",
        phash=row["phash"] or "",
        dhash=row["dhash"] or "",
        width=int(row["width"] or 0),
        height=int(row["height"] or 0),
        file_size=int(row["file_size"] or 0),
        is_animated=1 if int(row["is_animated"] or 0) else 0,
        file_path=row["file_path"] or "",
        created_at=row["created_at"] or "",
    )


class Repository:
    """Unified transactional repository over the legacy-compatible SQLite database."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------
    # Records
    # ------------------------------------------------------------------

    def create_record(
        self,
        *,
        content: str = "",
        msg_id: str = "",
        sender: str = "",
        sender_name: str = "",
        group_id: str = "",
        sent_at: int = 0,
        kind: str = "text",
        file_path: str = "",
        recorder: str = "",
        recorder_name: str = "",
        no_card: int = 0,
        remark: str = "",
        created_at: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> RecordModel:
        ts = created_at or now_created_at()
        kind_val = "image" if kind == "image" else "text"
        no_card_val = 1 if no_card else 0
        remark_val = normalize_remark(remark)

        def _insert(c: sqlite3.Connection) -> RecordModel:
            cur = c.execute(
                """
                INSERT INTO records (
                    content, msg_id, sender, sender_name, group_id,
                    sent_at, created_at, kind, file_path,
                    recorder, recorder_name, no_card, hit_count, remark
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?);
                """,
                (
                    content,
                    msg_id,
                    sender,
                    sender_name,
                    group_id,
                    int(sent_at),
                    ts,
                    kind_val,
                    file_path,
                    recorder,
                    recorder_name,
                    no_card_val,
                    remark_val,
                ),
            )
            seq = int(cur.lastrowid)
            row = c.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            return _row_to_record(row)

        if conn is not None:
            return _insert(conn)
        with self.db.transaction() as tx:
            return _insert(tx)

    def get_record(self, seq: int) -> RecordModel | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            return _row_to_record(row) if row else None

    def find_record_by_msg_id(self, msg_id: str) -> RecordModel | None:
        if not msg_id:
            return None
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM records WHERE msg_id = ? LIMIT 1;", (msg_id,)).fetchone()
            return _row_to_record(row) if row else None

    def increment_hit_count(self, seq: int, conn: sqlite3.Connection | None = None) -> int:
        def _upd(c: sqlite3.Connection) -> int:
            c.execute("UPDATE records SET hit_count = COALESCE(hit_count, 1) + 1 WHERE seq = ?;", (seq,))
            row = c.execute("SELECT hit_count FROM records WHERE seq = ?;", (seq,)).fetchone()
            return int(row["hit_count"]) if row else 1

        if conn is not None:
            return _upd(conn)
        with self.db.transaction() as tx:
            return _upd(tx)

    def set_no_card(self, seq: int, no_card: int) -> RecordModel | None:
        val = 1 if no_card else 0
        with self.db.transaction() as tx:
            tx.execute("UPDATE records SET no_card = ? WHERE seq = ?;", (val, seq))
            row = tx.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            return _row_to_record(row) if row else None

    def set_remark(self, seq: int, remark: str) -> RecordModel | None:
        val = normalize_remark(remark)
        with self.db.transaction() as tx:
            tx.execute("UPDATE records SET remark = ? WHERE seq = ?;", (val, seq))
            row = tx.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            return _row_to_record(row) if row else None

    def append_remark(
        self,
        seq: int,
        remark: str,
        conn: sqlite3.Connection | None = None,
    ) -> RecordModel | None:
        new_val = normalize_remark(remark)

        def _upd(c: sqlite3.Connection) -> RecordModel | None:
            row = c.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            if not row:
                return None
            if not new_val:
                return _row_to_record(row)
            existing = normalize_remark(row["remark"] or "")
            if not existing:
                merged = new_val
            elif "|" in existing or "|" in new_val:
                merged = normalize_remark(f"{existing}|{new_val}")
            elif new_val == existing or f" {new_val} " in f" {existing} ":
                merged = existing
            else:
                merged = f"{existing} {new_val}"
            if merged != existing:
                c.execute("UPDATE records SET remark = ? WHERE seq = ?;", (merged, seq))
                row = c.execute("SELECT * FROM records WHERE seq = ?;", (seq,)).fetchone()
            return _row_to_record(row) if row else None

        if conn is not None:
            return _upd(conn)
        with self.db.transaction() as tx:
            return _upd(tx)

    def list_records(
        self,
        *,
        page: int = 1,
        page_size: int = 24,
        group_id: str = "",
        keyword: str = "",
        kind: str = "",
        sender_accounts: list[str] | None = None,
    ) -> tuple[list[RecordModel], int]:
        where: list[str] = []
        params: list[Any] = []
        if group_id:
            where.append("group_id = ?")
            params.append(group_id)
        if kind in ("text", "image"):
            where.append("kind = ?")
            params.append(kind)
        if keyword:
            like = f"%{keyword}%"
            # Keyword matches sender_name, sender, text content (NOT image content!), or remark
            if sender_accounts:
                placeholders = ",".join("?" for _ in sender_accounts)
                where.append(
                    f"(sender_name LIKE ? OR LOWER(sender) IN ({placeholders}) OR (kind = 'text' AND content LIKE ?) OR remark LIKE ?)"
                )
                params.append(like)
                params.extend(acc.lower() for acc in sender_accounts)
                params.append(like)
                params.append(like)
            else:
                where.append("(sender_name LIKE ? OR sender LIKE ? OR (kind = 'text' AND content LIKE ?) OR remark LIKE ?)")
                params.extend([like, like, like, like])
        elif sender_accounts:
            placeholders = ",".join("?" for _ in sender_accounts)
            where.append(f"LOWER(sender) IN ({placeholders})")
            params.extend(acc.lower() for acc in sender_accounts)

        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        offset = max(0, (page - 1) * page_size)

        with self.db.read() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM records {where_sql};", params).fetchone()[0])
            rows = conn.execute(
                f"SELECT * FROM records {where_sql} ORDER BY seq DESC LIMIT ? OFFSET ?;",
                [*params, page_size, offset],
            ).fetchall()
            return [_row_to_record(r) for r in rows], total

    def search_records_for_query(
        self,
        keyword: str,
        *,
        sender_accounts: list[str] | None = None,
        limit: int = 20,
    ) -> list[RecordModel]:
        """Search records per V1 spec: match sender name/account; text content ONLY for kind='text'."""
        like = f"%{keyword}%"
        params: list[Any] = [like]
        conds = ["sender_name LIKE ?"]
        if sender_accounts:
            placeholders = ",".join("?" for _ in sender_accounts)
            conds.append(f"LOWER(sender) IN ({placeholders})")
            params.extend(a.lower() for a in sender_accounts)
        else:
            conds.append("LOWER(sender) LIKE ?")
            params.append(like.lower())
        conds.append("(kind = 'text' AND content LIKE ?)")
        params.append(like)
        conds.append("remark LIKE ?")
        params.append(like)

        sql = f"SELECT * FROM records WHERE {' OR '.join(conds)} ORDER BY seq DESC LIMIT ?;"
        params.append(limit)
        with self.db.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_record(r) for r in rows]

    def delete_records_cascade(self, seqs: list[int]) -> list[str]:
        """Atomically delete records and cascade-remove collection_items & image_hashes.

        Returns list of file paths that are no longer referenced anywhere in DB.
        """
        unique_seqs = sorted({int(s) for s in seqs if int(s) > 0})
        if not unique_seqs:
            return []

        placeholders = ",".join("?" for _ in unique_seqs)
        with self.db.transaction() as tx:
            rows = tx.execute(
                f"SELECT seq, file_path FROM records WHERE seq IN ({placeholders});",
                unique_seqs,
            ).fetchall()
            candidate_paths = {r["file_path"] for r in rows if r["file_path"]}

            hash_rows = tx.execute(
                f"SELECT file_path FROM image_hashes WHERE seq IN ({placeholders});",
                unique_seqs,
            ).fetchall()
            candidate_paths.update(r["file_path"] for r in hash_rows if r["file_path"])

            ci_rows = tx.execute(
                f"SELECT id FROM collection_items WHERE seq IN ({placeholders});",
                unique_seqs,
            ).fetchall()
            ci_ids = [str(r["id"]) for r in ci_rows]
            tx.execute(f"DELETE FROM collection_items WHERE seq IN ({placeholders});", unique_seqs)
            tx.execute(f"DELETE FROM image_hashes WHERE seq IN ({placeholders});", unique_seqs)
            tx.execute(f"DELETE FROM records WHERE seq IN ({placeholders});", unique_seqs)
            tx.execute(
                f"DELETE FROM draw_history WHERE item_type = 'record' AND item_id IN ({placeholders});",
                [str(s) for s in unique_seqs],
            )
            if ci_ids:
                ci_ph = ",".join("?" for _ in ci_ids)
                tx.execute(
                    f"DELETE FROM draw_history WHERE item_type IN ('collection_item', 'person_item') AND item_id IN ({ci_ph});",
                    ci_ids,
                )

            orphans: list[str] = []
            for fp in candidate_paths:
                ref_rec = tx.execute("SELECT 1 FROM records WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                ref_ci = tx.execute("SELECT 1 FROM collection_items WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                if not ref_rec and not ref_ci:
                    orphans.append(fp)
            return orphans

    def pick_random_record_for_query(
        self,
        keyword: str,
        *,
        sender_accounts: list[str] | None = None,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> tuple[RecordModel | None, int]:
        """Pick a weighted anti-repeat random quote matching /查询 rules (sender/accounts + text content)."""
        kw = (keyword or "").strip()
        if not kw and not sender_accounts:
            return None, 0
        like = f"%{kw}%"
        params: list[Any] = [like]
        conds = ["sender_name LIKE ?"]
        if sender_accounts:
            placeholders = ",".join("?" for _ in sender_accounts)
            conds.append(f"LOWER(sender) IN ({placeholders})")
            params.extend(a.lower() for a in sender_accounts)
        else:
            conds.append("LOWER(sender) LIKE ?")
            params.append(like.lower())
        conds.append("(kind = 'text' AND content LIKE ?)")
        params.append(like)
        conds.append("remark LIKE ?")
        params.append(like)

        sql = f"SELECT seq FROM records WHERE {' OR '.join(conds)};"
        with self.db.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        if not rows:
            return None, 0
        candidates = [("record", str(int(r["seq"]))) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None, len(rows)
        return self.get_record(int(picked[1])), len(rows)

    def pick_random_record_for_accounts(
        self,
        accounts: list[str],
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> RecordModel | None:
        """Pick a weighted anti-repeat random quote record belonging to an equivalence group."""
        if not accounts:
            return None
        placeholders = ",".join("?" for _ in accounts)
        with self.db.read() as conn:
            rows = conn.execute(
                f"SELECT seq FROM records WHERE LOWER(sender) IN ({placeholders});",
                [a.lower() for a in accounts],
            ).fetchall()
        candidates = [("record", str(int(r["seq"]))) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_record(int(picked[1]))

    def pick_random_record_by_keyword(
        self,
        keyword: str,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> RecordModel | None:
        """Pick a weighted anti-repeat random quote record matching content, sender_name, or sender."""
        kw = (keyword or "").strip()
        if not kw:
            return None
        like = f"%{kw}%"
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT seq FROM records WHERE (kind = 'text' AND content LIKE ?) OR remark LIKE ? OR sender_name LIKE ? OR sender LIKE ?;",
                (like, like, like, like),
            ).fetchall()
        candidates = [("record", str(int(r["seq"]))) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_record(int(picked[1]))

    def pick_daily_quote(self, chat_id: str, day_str: str) -> RecordModel | None:
        """Deterministic daily quote seeded by (day_str + chat_id) across records table."""
        with self.db.read() as conn:
            rows = conn.execute("SELECT seq FROM records ORDER BY seq ASC;").fetchall()
            if not rows:
                return None
            digest = hashlib.sha256(f"{day_str}:{chat_id}".encode("utf-8")).digest()
            idx = int.from_bytes(digest[:8], "big") % len(rows)
            chosen_seq = int(rows[idx]["seq"])
            row = conn.execute("SELECT * FROM records WHERE seq = ?;", (chosen_seq,)).fetchone()
            return _row_to_record(row) if row else None

    def list_referenced_file_paths(self) -> set[str]:
        """Return all non-empty file_path values referenced by records or collection_items."""
        paths: set[str] = set()
        with self.db.read() as conn:
            for row in conn.execute("SELECT file_path FROM records WHERE file_path != '';").fetchall():
                paths.add(str(row["file_path"]))
            for row in conn.execute("SELECT file_path FROM collection_items WHERE file_path != '';").fetchall():
                paths.add(str(row["file_path"]))
        return paths

    def get_archive_summary(self, period: str = "all") -> dict[str, Any]:
        """Build lightweight monthly/yearly/all-time group memory archive metrics."""
        clean_period = (period or "all").strip()
        where = ""
        params: list[Any] = []
        if clean_period and clean_period != "all":
            where = "WHERE created_at LIKE ?"
            params.append(f"{clean_period}%")

        with self.db.read() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM records {where};", params).fetchone()[0])
            text_cnt = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM records {where + ' AND' if where else 'WHERE'} kind = 'text';",
                    params,
                ).fetchone()[0]
            )
            img_cnt = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM records {where + ' AND' if where else 'WHERE'} kind = 'image';",
                    params,
                ).fetchone()[0]
            )
            total_hits = int(
                conn.execute(
                    f"SELECT COALESCE(SUM(COALESCE(hit_count, 1)), 0) FROM records {where};",
                    params,
                ).fetchone()[0]
            )
            recorded_rows = conn.execute(
                f"""
                SELECT sender, MAX(sender_name) AS name, COUNT(*) AS cnt
                FROM records
                {where + ' AND' if where else 'WHERE'} sender != ''
                GROUP BY LOWER(sender)
                ORDER BY cnt DESC
                LIMIT 10;
                """,
                params,
            ).fetchall()
            recorder_rows = conn.execute(
                f"""
                SELECT recorder, MAX(recorder_name) AS name, COUNT(*) AS cnt
                FROM records
                {where + ' AND' if where else 'WHERE'} recorder != ''
                GROUP BY LOWER(recorder)
                ORDER BY cnt DESC
                LIMIT 10;
                """,
                params,
            ).fetchall()
            top_hits_rows = conn.execute(
                f"""
                SELECT seq, sender, sender_name, kind, content, created_at, COALESCE(hit_count, 1) AS hit_count
                FROM records
                {where}
                ORDER BY hit_count DESC, seq DESC
                LIMIT 5;
                """,
                params,
            ).fetchall()
            month_rows = conn.execute(
                """
                SELECT SUBSTR(created_at, 1, 7) AS month, COUNT(*) AS cnt,
                       COALESCE(SUM(COALESCE(hit_count, 1)), 0) AS hits
                FROM records
                WHERE LENGTH(created_at) >= 7
                GROUP BY month
                ORDER BY month DESC
                LIMIT 12;
                """
            ).fetchall()
            return {
                "period": clean_period or "all",
                "total_records": total,
                "text_records": text_cnt,
                "image_records": img_cnt,
                "total_hits": total_hits,
                "top_recorded": [dict(r) for r in recorded_rows],
                "top_recorders": [dict(r) for r in recorder_rows],
                "top_hits": [dict(r) for r in top_hits_rows],
                "monthly_trend": [dict(r) for r in month_rows],
                "available_months": [str(r["month"]) for r in month_rows],
            }

    def get_random_text_quote_for_accounts(
        self,
        accounts: list[str],
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
        exclude_seqs: set[int] | None = None,
    ) -> RecordModel | None:
        """Pick a weighted anti-repeat pure-text quote for equivalence group (tracks draw_history)."""
        if not accounts:
            return None
        placeholders = ",".join("?" for _ in accounts)
        with self.db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT seq FROM records
                WHERE kind = 'text' AND TRIM(content) != '' AND LOWER(sender) IN ({placeholders});
                """,
                [a.lower() for a in accounts],
            ).fetchall()
        excluded = exclude_seqs or set()
        candidates = [("record", str(int(r["seq"]))) for r in rows if int(r["seq"]) not in excluded]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_record(int(picked[1]))

    def get_random_text_quote(
        self,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
        exclude_seqs: set[int] | None = None,
    ) -> RecordModel | None:
        """Pick a weighted anti-repeat pure-text quote across all records (tracks draw_history)."""
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT seq FROM records WHERE kind = 'text' AND TRIM(content) != '';"
            ).fetchall()
        excluded = exclude_seqs or set()
        candidates = [("record", str(int(r["seq"]))) for r in rows if int(r["seq"]) not in excluded]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_record(int(picked[1]))

    def get_all_distinct_accounts(self) -> list[tuple[str, str]]:
        """Return (account, latest_name) pairs from records and collections for identity index."""
        result: list[tuple[str, str]] = []
        with self.db.read() as conn:
            for row in conn.execute(
                "SELECT sender, sender_name FROM records WHERE sender != '' ORDER BY seq DESC;"
            ).fetchall():
                result.append((row["sender"], row["sender_name"] or ""))
            for row in conn.execute(
                "SELECT recorder, recorder_name FROM records WHERE recorder != '' ORDER BY seq DESC;"
            ).fetchall():
                result.append((row["recorder"], row["recorder_name"] or ""))
            for row in conn.execute(
                "SELECT account, display FROM collections WHERE account != '';"
            ).fetchall():
                result.append((row["account"], row["display"] or ""))
        return result

    def get_leaderboard_data(self, limit: int = 10) -> dict[str, list[dict[str, Any]]]:
        with self.db.read() as conn:
            recorded_rows = conn.execute(
                """
                SELECT sender, MAX(sender_name) AS name, COUNT(*) AS cnt
                FROM records
                WHERE sender != ''
                GROUP BY LOWER(sender)
                ORDER BY cnt DESC;
                """
            ).fetchall()
            recorder_rows = conn.execute(
                """
                SELECT recorder, MAX(recorder_name) AS name, COUNT(*) AS cnt
                FROM records
                WHERE recorder != ''
                GROUP BY LOWER(recorder)
                ORDER BY cnt DESC;
                """
            ).fetchall()
            hit_rows = conn.execute(
                """
                SELECT seq, sender, sender_name, kind, content, COALESCE(hit_count, 1) AS hit_count
                FROM records
                WHERE COALESCE(hit_count, 1) > 1
                ORDER BY hit_count DESC, seq DESC
                LIMIT ?;
                """,
                (limit,),
            ).fetchall()
            return {
                "recorded": [dict(r) for r in recorded_rows],
                "recorders": [dict(r) for r in recorder_rows],
                "top_hits": [dict(r) for r in hit_rows],
            }

    def get_stats(self) -> dict[str, Any]:
        with self.db.read() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM records;").fetchone()[0])
            text_cnt = int(conn.execute("SELECT COUNT(*) FROM records WHERE kind = 'text';").fetchone()[0])
            img_cnt = int(conn.execute("SELECT COUNT(*) FROM records WHERE kind = 'image';").fetchone()[0])
            total_hits = int(conn.execute("SELECT COALESCE(SUM(COALESCE(hit_count, 1)), 0) FROM records;").fetchone()[0])
            person_colls = int(conn.execute("SELECT COUNT(*) FROM collections WHERE kind = 'person';").fetchone()[0])
            custom_colls = int(conn.execute("SELECT COUNT(*) FROM collections WHERE kind = 'custom';").fetchone()[0])
            groups = conn.execute(
                """
                SELECT r.group_id, COUNT(*) AS cnt, COALESCE(g.remark, '') AS remark
                FROM records r
                LEFT JOIN group_meta g ON g.group_id = r.group_id
                GROUP BY r.group_id
                ORDER BY cnt DESC;
                """
            ).fetchall()
            return {
                "total_records": total,
                "text_records": text_cnt,
                "image_records": img_cnt,
                "total_hits": total_hits,
                "person_collections": person_colls,
                "custom_collections": custom_colls,
                "groups": [dict(g) for g in groups],
            }

    # ------------------------------------------------------------------
    # Group remarks (auxiliary metadata)
    # ------------------------------------------------------------------

    def list_group_remarks(self) -> dict[str, str]:
        with self.db.read() as conn:
            rows = conn.execute("SELECT group_id, remark FROM group_meta;").fetchall()
            return {r["group_id"]: r["remark"] or "" for r in rows}

    def upsert_group_remark(self, group_id: str, remark: str) -> None:
        with self.db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO group_meta (group_id, remark, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET remark = excluded.remark, updated_at = excluded.updated_at;
                """,
                (group_id, remark, now_created_at()),
            )

    # ------------------------------------------------------------------
    # Image hashes
    # ------------------------------------------------------------------

    def get_image_hash_by_sha256(
        self,
        sha256: str,
        *,
        sender_accounts: list[str] | None = None,
    ) -> ImageHashModel | None:
        if not sha256:
            return None
        with self.db.read() as conn:
            if sender_accounts is not None:
                clean_accts = [a.lower() for a in sender_accounts if a and a.strip()]
                if not clean_accts:
                    return None
                placeholders = ",".join("?" for _ in clean_accts)
                row = conn.execute(
                    f"""
                    SELECT h.* FROM image_hashes h
                    JOIN records r ON r.seq = h.seq
                    WHERE h.sha256 = ? AND LOWER(r.sender) IN ({placeholders})
                    ORDER BY h.seq ASC LIMIT 1;
                    """,
                    [sha256, *clean_accts],
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM image_hashes WHERE sha256 = ? ORDER BY seq ASC LIMIT 1;",
                    (sha256,),
                ).fetchone()
            return _row_to_image_hash(row) if row else None

    def get_image_hash_by_seq(self, seq: int) -> ImageHashModel | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM image_hashes WHERE seq = ? LIMIT 1;", (seq,)).fetchone()
            return _row_to_image_hash(row) if row else None

    def list_all_image_hashes(
        self,
        *,
        sender_accounts: list[str] | None = None,
    ) -> list[ImageHashModel]:
        with self.db.read() as conn:
            if sender_accounts is not None:
                clean_accts = [a.lower() for a in sender_accounts if a and a.strip()]
                if not clean_accts:
                    return []
                placeholders = ",".join("?" for _ in clean_accts)
                rows = conn.execute(
                    f"""
                    SELECT h.* FROM image_hashes h
                    JOIN records r ON r.seq = h.seq
                    WHERE LOWER(r.sender) IN ({placeholders})
                    ORDER BY h.seq ASC;
                    """,
                    clean_accts,
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM image_hashes ORDER BY seq ASC;").fetchall()
            return [_row_to_image_hash(r) for r in rows]

    def upsert_image_hash(self, item: ImageHashModel, conn: sqlite3.Connection | None = None) -> None:
        ts = item.created_at or now_created_at()

        def _write(c: sqlite3.Connection) -> None:
            existing = c.execute("SELECT id FROM image_hashes WHERE seq = ? LIMIT 1;", (item.seq,)).fetchone()
            if existing:
                c.execute(
                    """
                    UPDATE image_hashes
                    SET sha256 = ?, phash = ?, dhash = ?, width = ?, height = ?,
                        file_size = ?, is_animated = ?, file_path = ?, created_at = ?
                    WHERE id = ?;
                    """,
                    (
                        item.sha256,
                        item.phash,
                        item.dhash,
                        item.width,
                        item.height,
                        item.file_size,
                        1 if item.is_animated else 0,
                        item.file_path,
                        ts,
                        int(existing["id"]),
                    ),
                )
            else:
                c.execute(
                    """
                    INSERT INTO image_hashes (
                        seq, sha256, phash, dhash, width, height,
                        file_size, is_animated, file_path, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        item.seq,
                        item.sha256,
                        item.phash,
                        item.dhash,
                        item.width,
                        item.height,
                        item.file_size,
                        1 if item.is_animated else 0,
                        item.file_path,
                        ts,
                    ),
                )

        if conn is not None:
            _write(conn)
            return
        with self.db.transaction() as tx:
            _write(tx)

    def list_unhashed_image_records(self) -> list[RecordModel]:
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT r.* FROM records r
                LEFT JOIN image_hashes h ON h.seq = r.seq
                WHERE r.kind = 'image' AND r.file_path != '' AND h.id IS NULL
                ORDER BY r.seq ASC;
                """
            ).fetchall()
            return [_row_to_record(r) for r in rows]

    # ------------------------------------------------------------------
    # Collections & Hard-Isolated Random Pools
    # ------------------------------------------------------------------

    def list_collections(self, kind: str = "") -> list[CollectionModel]:
        with self.db.read() as conn:
            where = "WHERE c.kind = ?" if kind in ("person", "custom") else ""
            params = [kind] if kind in ("person", "custom") else []
            rows = conn.execute(
                f"""
                SELECT c.*, COUNT(ci.id) AS item_count
                FROM collections c
                LEFT JOIN collection_items ci ON ci.coll_id = c.id
                {where}
                GROUP BY c.id
                ORDER BY c.kind ASC, c.id DESC;
                """,
                params,
            ).fetchall()
            alias_rows = conn.execute("SELECT coll_id, alias FROM collection_aliases ORDER BY id ASC;").fetchall()
            aliases_map: dict[int, list[str]] = {}
            for a in alias_rows:
                aliases_map.setdefault(int(a["coll_id"]), []).append(a["alias"])

            result: list[CollectionModel] = []
            for r in rows:
                cid = int(r["id"])
                result.append(
                    CollectionModel(
                        id=cid,
                        kind="person" if r["kind"] == "person" else "custom",
                        name=r["name"],
                        account=r["account"] or "",
                        display=r["display"] or "",
                        created_at=r["created_at"] or "",
                        source=r["source"] or "",
                        creator=r["creator"] or "",
                        item_count=int(r["item_count"] or 0),
                        aliases=aliases_map.get(cid, []),
                    )
                )
            return result

    def get_collection(self, coll_id: int) -> CollectionModel | None:
        for coll in self.list_collections():
            if coll.id == coll_id:
                return coll
        return None

    def find_collection_by_name_or_alias(self, query: str) -> CollectionModel | None:
        q = query.strip().lower()
        if not q:
            return None
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT id FROM collections
                WHERE LOWER(name) = ? OR LOWER(display) = ?
                LIMIT 1;
                """,
                (q, q),
            ).fetchone()
            if row:
                return self.get_collection(int(row["id"]))
            arow = conn.execute(
                "SELECT coll_id FROM collection_aliases WHERE LOWER(alias) = ? LIMIT 1;",
                (q,),
            ).fetchone()
            if arow:
                return self.get_collection(int(arow["coll_id"]))
        return None

    def find_person_collection_by_accounts(self, accounts: list[str]) -> CollectionModel | None:
        if not accounts:
            return None
        placeholders = ",".join("?" for _ in accounts)
        with self.db.read() as conn:
            row = conn.execute(
                f"""
                SELECT id FROM collections
                WHERE kind = 'person' AND (LOWER(account) IN ({placeholders}) OR LOWER(name) IN ({placeholders}))
                LIMIT 1;
                """,
                [*[a.lower() for a in accounts], *[a.lower() for a in accounts]],
            ).fetchone()
            if row:
                return self.get_collection(int(row["id"]))
        return None

    def create_collection(
        self,
        *,
        kind: str,
        name: str,
        account: str = "",
        display: str = "",
        source: str = "command",
        creator: str = "",
    ) -> CollectionModel:
        kind_val = "person" if kind == "person" else "custom"
        with self.db.transaction() as tx:
            cur = tx.execute(
                """
                INSERT INTO collections (kind, name, account, display, created_at, source, creator)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (kind_val, name, account, display or name, now_created_at(), source, creator),
            )
            cid = int(cur.lastrowid)
        coll = self.get_collection(cid)
        assert coll is not None
        return coll

    def delete_collection(self, coll_id: int) -> list[str]:
        """Delete a collection and its items/aliases; return orphaned upload file paths."""
        with self.db.transaction() as tx:
            rows = tx.execute(
                "SELECT id, file_path, seq FROM collection_items WHERE coll_id = ?;",
                (coll_id,),
            ).fetchall()
            candidate_paths = {r["file_path"] for r in rows if int(r["seq"] or 0) == 0 and r["file_path"]}
            ci_ids = [str(r["id"]) for r in rows]
            if ci_ids:
                ci_ph = ",".join("?" for _ in ci_ids)
                tx.execute(
                    f"DELETE FROM draw_history WHERE item_type IN ('collection_item', 'person_item') AND item_id IN ({ci_ph});",
                    ci_ids,
                )
            tx.execute("DELETE FROM collection_items WHERE coll_id = ?;", (coll_id,))
            tx.execute("DELETE FROM collection_aliases WHERE coll_id = ?;", (coll_id,))
            tx.execute("DELETE FROM collections WHERE id = ?;", (coll_id,))

            orphans: list[str] = []
            for fp in candidate_paths:
                ref_rec = tx.execute("SELECT 1 FROM records WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                ref_ci = tx.execute("SELECT 1 FROM collection_items WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                if not ref_rec and not ref_ci:
                    orphans.append(fp)
            return orphans

    def add_collection_item(
        self,
        *,
        coll_id: int,
        seq: int = 0,
        file_path: str = "",
        kind: str = "image",
        added_by: str = "",
        content: str = "",
        sender: str = "",
        sender_name: str = "",
        sent_at: int = 0,
    ) -> CollectionItemModel:
        kind_val = "text" if kind == "text" else "image"
        with self.db.transaction() as tx:
            cur = tx.execute(
                """
                INSERT INTO collection_items (
                    coll_id, seq, file_path, kind, created_at, added_by,
                    content, sender, sender_name, sent_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    coll_id,
                    int(seq),
                    file_path,
                    kind_val,
                    now_created_at(),
                    added_by,
                    content,
                    sender,
                    sender_name,
                    int(sent_at or 0),
                ),
            )
            item_id = int(cur.lastrowid)
        item = self.get_collection_item(item_id)
        assert item is not None
        return item

    def get_collection_item(self, item_id: int) -> CollectionItemModel | None:
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT ci.id, ci.coll_id, ci.seq, ci.file_path, ci.kind, ci.created_at, ci.added_by,
                       COALESCE(NULLIF(r.content, ''), ci.content, '') AS content,
                       COALESCE(NULLIF(r.sender, ''), ci.sender, '') AS sender,
                       COALESCE(NULLIF(r.sender_name, ''), ci.sender_name, '') AS sender_name,
                       CASE WHEN COALESCE(r.sent_at, 0) > 0 THEN r.sent_at ELSE COALESCE(ci.sent_at, 0) END AS sent_at,
                       COALESCE(r.no_card, 0) AS no_card
                FROM collection_items ci
                LEFT JOIN records r ON ci.seq > 0 AND r.seq = ci.seq
                WHERE ci.id = ?;
                """,
                (item_id,),
            ).fetchone()
            if not row:
                return None
            return self._row_to_collection_item(row)

    def list_collection_items(self, coll_id: int) -> list[CollectionItemModel]:
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT ci.id, ci.coll_id, ci.seq, ci.file_path, ci.kind, ci.created_at, ci.added_by,
                       COALESCE(NULLIF(r.content, ''), ci.content, '') AS content,
                       COALESCE(NULLIF(r.sender, ''), ci.sender, '') AS sender,
                       COALESCE(NULLIF(r.sender_name, ''), ci.sender_name, '') AS sender_name,
                       CASE WHEN COALESCE(r.sent_at, 0) > 0 THEN r.sent_at ELSE COALESCE(ci.sent_at, 0) END AS sent_at,
                       COALESCE(r.no_card, 0) AS no_card
                FROM collection_items ci
                LEFT JOIN records r ON ci.seq > 0 AND r.seq = ci.seq
                WHERE ci.coll_id = ?
                ORDER BY ci.id DESC;
                """,
                (coll_id,),
            ).fetchall()
            return [self._row_to_collection_item(r) for r in rows]

    def remove_collection_item(self, item_id: int) -> str | None:
        with self.db.transaction() as tx:
            row = tx.execute("SELECT seq, file_path FROM collection_items WHERE id = ?;", (item_id,)).fetchone()
            if not row:
                return None
            fp = row["file_path"] or ""
            seq = int(row["seq"] or 0)
            tx.execute("DELETE FROM collection_items WHERE id = ?;", (item_id,))
            if seq == 0 and fp:
                ref_rec = tx.execute("SELECT 1 FROM records WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                ref_ci = tx.execute("SELECT 1 FROM collection_items WHERE file_path = ? LIMIT 1;", (fp,)).fetchone()
                if not ref_rec and not ref_ci:
                    return fp
            return None

    def add_collection_alias(self, coll_id: int, alias: str, created_by: str = "") -> None:
        clean = alias.strip()
        if not clean:
            raise ValueError("Alias cannot be empty")
        with self.db.transaction() as tx:
            existing = tx.execute(
                "SELECT id FROM collection_aliases WHERE LOWER(alias) = LOWER(?);",
                (clean,),
            ).fetchone()
            if existing:
                raise ValueError(f"别名已存在: {clean}")
            tx.execute(
                """
                INSERT INTO collection_aliases (coll_id, alias, created_by, created_at)
                VALUES (?, ?, ?, ?);
                """,
                (coll_id, clean, created_by, now_created_at()),
            )

    def remove_collection_alias(self, coll_id: int, alias: str) -> None:
        with self.db.transaction() as tx:
            tx.execute(
                "DELETE FROM collection_aliases WHERE coll_id = ? AND LOWER(alias) = LOWER(?);",
                (coll_id, alias.strip()),
            )

    # WEIGHTED ANTI-REPEAT DRAW ENGINE & HARD-ISOLATED RANDOM POOLS (Spec Section 2.1)

    def pick_weighted_candidate(
        self,
        candidates: list[tuple[str, str]],
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
        now_ts: float | None = None,
    ) -> tuple[str, str] | None:
        """Pick one candidate using per-chat day-based & count-based cooldown + unseen/staleness weighting.

        - Items drawn within the last `avoid_recent_days` days are excluded first whenever
          any older or never-drawn candidate exists in the pool.
        - Up to `min(avoid_recent, len(candidates) - 1)` most recently drawn items within
          the current candidate pool are also excluded as a sliding-window guard.
        - If every candidate in a small pool was drawn within `avoid_recent_days`, falls back
          gracefully to the least-recently-drawn candidates so small pools cycle cleanly.
        """
        unique_candidates: list[tuple[str, str]] = list(dict.fromkeys(candidates))
        if not unique_candidates:
            return None

        norm_chat = (chat_id or "").strip()
        now = float(now_ts) if now_ts is not None else time.time()

        if len(unique_candidates) == 1:
            chosen = unique_candidates[0]
            self._record_draw_hit(norm_chat, chosen[0], chosen[1], now)
            return chosen

        item_types = sorted({t for t, _ in unique_candidates})
        type_ph = ",".join("?" for _ in item_types)
        history: dict[tuple[str, str], tuple[int, float]] = {}
        with self.db.read() as conn:
            rows = conn.execute(
                f"""
                SELECT item_type, item_id, draw_count, last_drawn_ts
                FROM draw_history
                WHERE chat_id = ? AND item_type IN ({type_ph});
                """,
                [norm_chat, *item_types],
            ).fetchall()
            for r in rows:
                history[(str(r["item_type"]), str(r["item_id"]))] = (
                    int(r["draw_count"] or 0),
                    float(r["last_drawn_ts"] or 0.0),
                )

        recent_day_set: set[tuple[str, str]] = set()
        days_limit = max(0.0, float(avoid_recent_days or 0.0))
        if days_limit > 0.0:
            cutoff_ts = now - days_limit * 86400.0
            recent_day_set = {
                c
                for c in unique_candidates
                if c in history and history[c][1] > 0.0 and history[c][1] >= cutoff_ts
            }

        effective_avoid = min(max(0, int(avoid_recent)), len(unique_candidates) - 1)
        recent_count_set: set[tuple[str, str]] = set()
        if effective_avoid > 0:
            drawn_in_pool = [
                (history[c][1], c)
                for c in unique_candidates
                if c in history and history[c][1] > 0
            ]
            drawn_in_pool.sort(key=lambda pair: pair[0], reverse=True)
            recent_count_set = {c for _, c in drawn_in_pool[:effective_avoid]}

        eligible = [c for c in unique_candidates if c not in recent_day_set and c not in recent_count_set]
        if not eligible:
            eligible = [c for c in unique_candidates if c not in recent_day_set]
        if not eligible:
            eligible = [c for c in unique_candidates if c not in recent_count_set]
        if not eligible:
            min_ts = min(history.get(c, (0, 0.0))[1] for c in unique_candidates)
            eligible = [c for c in unique_candidates if history.get(c, (0, 0.0))[1] <= min_ts]

        base_unseen = max(0.1, float(unseen_weight))
        stale_unit = max(0.1, float(staleness_days))
        weights: list[float] = []
        for cand in eligible:
            count, last_ts = history.get(cand, (0, 0.0))
            if count <= 0:
                weights.append(base_unseen)
            else:
                elapsed_days = max(0.0, (now - last_ts) / 86400.0)
                recency_boost = 1.0 + min(2.0, elapsed_days / stale_unit)
                freq_decay = 1.0 / (1.0 + 0.5 * count)
                weights.append(max(0.05, freq_decay * recency_boost))

        chosen = random.choices(eligible, weights=weights, k=1)[0]
        self._record_draw_hit(norm_chat, chosen[0], chosen[1], now)
        return chosen

    def _record_draw_hit(self, chat_id: str, item_type: str, item_id: str, now_ts: float) -> None:
        with self.db.transaction() as tx:
            tx.execute(
                """
                INSERT INTO draw_history (chat_id, item_type, item_id, draw_count, last_drawn_ts)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(chat_id, item_type, item_id) DO UPDATE SET
                    draw_count = draw_history.draw_count + 1,
                    last_drawn_ts = excluded.last_drawn_ts;
                """,
                (chat_id, item_type, item_id, float(now_ts)),
            )

    def get_draw_stats(self, chat_id: str, item_type: str, item_id: str) -> tuple[int, float]:
        """Return (draw_count, last_drawn_ts) for a specific item in a chat."""
        with self.db.read() as conn:
            row = conn.execute(
                """
                SELECT draw_count, last_drawn_ts FROM draw_history
                WHERE chat_id = ? AND item_type = ? AND item_id = ?;
                """,
                ((chat_id or "").strip(), item_type, str(item_id)),
            ).fetchone()
            if not row:
                return (0, 0.0)
            return (int(row["draw_count"] or 0), float(row["last_drawn_ts"] or 0.0))

    def pick_random_quote_pool(
        self,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> tuple[str, RecordModel | CollectionItemModel] | None:
        """HARD ISOLATION: picks ONLY from records or 'person' collections, NEVER 'custom'."""
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT 'record' AS src, CAST(seq AS TEXT) AS item_id FROM records
                UNION ALL
                SELECT 'person_item' AS src, CAST(ci.id AS TEXT) AS item_id
                FROM collection_items ci
                JOIN collections c ON c.id = ci.coll_id
                WHERE c.kind = 'person' AND (ci.seq IS NULL OR ci.seq = 0);
                """
            ).fetchall()
        candidates = [(str(r["src"]), str(r["item_id"])) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        if picked[0] == "record":
            rec = self.get_record(int(picked[1]))
            return ("record", rec) if rec else None
        item = self.get_collection_item(int(picked[1]))
        return ("person_item", item) if item else None

    def pick_random_custom_pool(
        self,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> CollectionItemModel | None:
        """HARD ISOLATION: picks ONLY from 'custom' collections, NEVER records or 'person'."""
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT ci.id
                FROM collection_items ci
                JOIN collections c ON c.id = ci.coll_id
                WHERE c.kind = 'custom';
                """
            ).fetchall()
        candidates = [("collection_item", str(int(r["id"]))) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_collection_item(int(picked[1]))

    def pick_random_from_collection(
        self,
        coll_id: int,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> CollectionItemModel | None:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT id FROM collection_items WHERE coll_id = ?;",
                (coll_id,),
            ).fetchall()
        candidates = [("collection_item", str(int(r["id"]))) for r in rows]
        picked = self.pick_weighted_candidate(
            candidates,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        if not picked:
            return None
        return self.get_collection_item(int(picked[1]))

    @staticmethod
    def _row_to_collection_item(row: sqlite3.Row) -> CollectionItemModel:
        return CollectionItemModel(
            id=int(row["id"]),
            coll_id=int(row["coll_id"]),
            seq=int(row["seq"] or 0),
            file_path=row["file_path"] or "",
            kind="text" if row["kind"] == "text" else "image",
            created_at=row["created_at"] or "",
            added_by=row["added_by"] or "",
            content=row["content"] or "",
            sender=row["sender"] or "",
            sender_name=row["sender_name"] or "",
            sent_at=int(row["sent_at"] or 0),
            no_card=1 if int(row["no_card"] or 0) else 0,
        )
