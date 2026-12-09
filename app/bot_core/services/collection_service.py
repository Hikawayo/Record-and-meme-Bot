"""Collection management service enforcing hard isolation between quote pool (person) and custom pool."""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bot_core.models import CollectionItemModel, CollectionModel, RecordModel
from bot_core.services.identity_service import IdentityService
from bot_core.services.media_store import MediaStore
from bot_core.storage.repositories import Repository


@dataclass
class AddToCollectionResult:
    collection: CollectionModel
    item: CollectionItemModel
    created_new_collection: bool


class CollectionService:
    """Manages person & custom collections, aliases, uploads, ZIP export, and hard-isolated random pools."""

    def __init__(
        self,
        repo: Repository,
        identity: IdentityService,
        media_store: MediaStore,
    ) -> None:
        self.repo = repo
        self.identity = identity
        self.media_store = media_store

    def list_collections(self, kind: str = "") -> list[CollectionModel]:
        return self.repo.list_collections(kind=kind)

    def get_collection(self, coll_id: int) -> CollectionModel | None:
        return self.repo.get_collection(coll_id)

    def find_collection(self, query: str) -> CollectionModel | None:
        q = (query or "").strip()
        if not q:
            return None
        # 1. Exact name / display / alias match
        found = self.repo.find_collection_by_name_or_alias(q)
        if found:
            return found
        # 2. Account equivalence group match for person collections
        members = self.identity.get_group_members(q)
        if members:
            found = self.repo.find_person_collection_by_accounts(members)
            if found:
                return found
        return None

    def create_collection(
        self,
        *,
        name: str,
        kind: str = "custom",
        account: str = "",
        display: str = "",
        source: str = "admin",
        creator: str = "",
    ) -> CollectionModel:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("合集名称不能为空")
        existing = self.repo.find_collection_by_name_or_alias(clean_name)
        if existing:
            raise ValueError(f"合集或别名已存在: {clean_name}")
        return self.repo.create_collection(
            kind=kind,
            name=clean_name,
            account=account.strip(),
            display=display.strip() or clean_name,
            source=source,
            creator=creator,
        )

    def delete_collection(self, coll_id: int) -> bool:
        coll = self.repo.get_collection(coll_id)
        if not coll:
            return False
        orphans = self.repo.delete_collection(coll_id)
        for fp in orphans:
            self.media_store.delete_file_safely(fp)
        return True

    def add_record_to_collection(self, coll_id: int, seq: int, added_by: str = "") -> CollectionItemModel:
        coll = self.repo.get_collection(coll_id)
        if not coll:
            raise ValueError("合集不存在")
        rec = self.repo.get_record(seq)
        if not rec:
            raise ValueError(f"记录 #{seq} 不存在")
        return self.repo.add_collection_item(
            coll_id=coll_id,
            seq=rec.seq,
            file_path=rec.file_path,
            kind=rec.kind,
            added_by=added_by,
        )

    async def add_quoted_message_to_collection(
        self,
        *,
        target: str,
        kind: str,
        file_path: str = "",
        url: str = "",
        raw_bytes: bytes | None = None,
        filename_hint: str = "",
        added_by: str = "",
        content: str = "",
        sender: str = "",
        sender_name: str = "",
        sent_at: int = 0,
    ) -> AddToCollectionResult:
        """Handle /添加合集 <名称或账号>: does NOT allocate a records.seq."""
        clean_target = target.strip()
        if not clean_target:
            raise ValueError("请提供合集名称或账号")

        created_new = False
        coll: CollectionModel | None = None

        # Rule 1: If target matches account normalization rule -> person collection
        if self.identity.matches_account_rule(clean_target):
            members = self.identity.get_group_members(clean_target)
            coll = self.repo.find_person_collection_by_accounts(members)
            if coll is None:
                canonical = self.identity.resolve_canonical(clean_target)
                display = self.identity.get_display_name(clean_target, fallback=canonical)
                coll = self.repo.create_collection(
                    kind="person",
                    name=canonical,
                    account=canonical,
                    display=display,
                    source="command",
                    creator=added_by,
                )
                created_new = True
        else:
            # Rule 2: Existing collection by name or alias
            coll = self.find_collection(clean_target)
            # Rule 3: Create new custom collection
            if coll is None:
                coll = self.repo.create_collection(
                    kind="custom",
                    name=clean_target,
                    display=clean_target,
                    source="command",
                    creator=added_by,
                )
                created_new = True

        stored_path = ""
        item_kind = "image" if kind == "image" else "text"
        if item_kind == "image":
            stored_path = await self.media_store.save_collection_image(
                coll.id,
                file_path=file_path,
                url=url,
                raw_bytes=raw_bytes,
                filename_hint=filename_hint,
            )

        item = self.repo.add_collection_item(
            coll_id=coll.id,
            seq=0,
            file_path=stored_path,
            kind=item_kind,
            added_by=added_by,
            content=content if item_kind == "text" else "",
            sender=sender,
            sender_name=sender_name,
            sent_at=sent_at,
        )
        refreshed = self.repo.get_collection(coll.id) or coll
        return AddToCollectionResult(collection=refreshed, item=item, created_new_collection=created_new)

    async def upload_files_to_collection(
        self,
        coll_id: int,
        files: list[tuple[str, bytes]],
        added_by: str = "",
    ) -> list[CollectionItemModel]:
        coll = self.repo.get_collection(coll_id)
        if not coll:
            raise ValueError("合集不存在")
        added: list[CollectionItemModel] = []
        for filename, data in files:
            rel_path = await self.media_store.save_collection_image(
                coll_id,
                raw_bytes=data,
                filename_hint=filename,
            )
            item = self.repo.add_collection_item(
                coll_id=coll_id,
                seq=0,
                file_path=rel_path,
                kind="image",
                added_by=added_by,
            )
            added.append(item)
        return added

    def remove_item(self, item_id: int) -> bool:
        orphan = self.repo.remove_collection_item(item_id)
        if orphan:
            self.media_store.delete_file_safely(orphan)
        return True

    def add_alias(self, coll_id: int, alias: str, created_by: str = "") -> CollectionModel:
        if not self.repo.get_collection(coll_id):
            raise ValueError("合集不存在")
        self.repo.add_collection_alias(coll_id, alias, created_by=created_by)
        coll = self.repo.get_collection(coll_id)
        assert coll is not None
        return coll

    def remove_alias(self, coll_id: int, alias: str) -> CollectionModel:
        self.repo.remove_collection_alias(coll_id, alias)
        coll = self.repo.get_collection(coll_id)
        if not coll:
            raise ValueError("合集不存在")
        return coll

    # ------------------------------------------------------------------
    # Hard-Isolated Random Pools (Spec Section 2.1)
    # ------------------------------------------------------------------

    def random_quote_pool(
        self,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> tuple[str, RecordModel | CollectionItemModel] | None:
        """HARD ISOLATION: ONLY draws from records or person collections, NEVER custom collections."""
        return self.repo.pick_random_quote_pool(
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )

    def random_custom_pool(
        self,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> CollectionItemModel | None:
        """HARD ISOLATION: ONLY draws from custom collections, NEVER records or person collections."""
        return self.repo.pick_random_custom_pool(
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )

    def random_from_collection(
        self,
        query: str,
        *,
        chat_id: str = "",
        avoid_recent: int = 10,
        avoid_recent_days: float = 0.0,
        unseen_weight: float = 4.0,
        staleness_days: float = 7.0,
    ) -> tuple[CollectionModel, CollectionItemModel | None] | None:
        coll = self.find_collection(query)
        if not coll:
            return None
        item = self.repo.pick_random_from_collection(
            coll.id,
            chat_id=chat_id,
            avoid_recent=avoid_recent,
            avoid_recent_days=avoid_recent_days,
            unseen_weight=unseen_weight,
            staleness_days=staleness_days,
        )
        return coll, item

    # ------------------------------------------------------------------
    # ZIP Archive Download
    # ------------------------------------------------------------------

    def build_collection_zip_bytes(self, coll_id: int) -> tuple[str, bytes]:
        coll = self.repo.get_collection(coll_id)
        if not coll:
            raise ValueError("合集不存在")
        items = self.repo.list_collection_items(coll_id)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, item in enumerate(items, start=1):
                if item.kind == "image" and item.file_path:
                    resolved = self.media_store.resolve_path(item.file_path)
                    if resolved and resolved.exists():
                        ext = resolved.suffix or ".png"
                        arcname = f"{idx:03d}_item_{item.id}{ext}"
                        zf.write(resolved, arcname=arcname)
                elif item.kind == "text" and item.content:
                    zf.writestr(f"{idx:03d}_quote_{item.seq or item.id}.txt", item.content)
        safe_name = "".join(
            ch if ch not in ('/', '\\', ':', '*', '?', '"', '<', '>', '|', '\r', '\n', '\x00') else "_"
            for ch in (coll.name or "").strip()
        ).strip(" ._") or f"collection_{coll.id}"
        return f"{safe_name}.zip", buf.getvalue()
