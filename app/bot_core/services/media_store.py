"""Media store: path anchor relocation, pure-Python 3-hash dedup, atomic HD replacement, and thumbnails."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import shutil
import time
import uuid
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from PIL import Image, ImageFilter, ImageOps

from bot_core.config import ConfigManager
from bot_core.models import ImageHashModel, RecordModel
from bot_core.storage.database import Database, now_created_at
from bot_core.storage.repositories import Repository

if TYPE_CHECKING:
    from bot_core.services.identity_service import IdentityService

logger = logging.getLogger(__name__)

ANCHOR_DIRS = ("images", "coll_uploads", "avatars", "meme_avatars")

# Precompute 32x32 Type-II DCT cosine table once for fast pure-Python pHash (<1ms, zero numpy/scipy)
_DCT_N = 32
_DCT_COS: list[list[float]] = [
    [math.cos(math.pi * (2 * x + 1) * u / (2 * _DCT_N)) for x in range(_DCT_N)]
    for u in range(_DCT_N)
]


def compute_dhash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute 64-bit difference hash (16-char lowercase hex) matching standard imagehash.dhash."""
    gray = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(gray.getdata())
    bits = 0
    for row in range(hash_size):
        row_start = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[row_start + col + 1] > pixels[row_start + col] else 0)
    return f"{bits:0{hash_size * hash_size // 4}x}"


def compute_phash(img: Image.Image, hash_size: int = 8) -> str:
    """Compute 64-bit perceptual DCT hash (16-char lowercase hex) without numpy/scipy."""
    gray = img.convert("L").resize((_DCT_N, _DCT_N), Image.Resampling.LANCZOS)
    flat = list(gray.getdata())
    matrix = [flat[r * _DCT_N : (r + 1) * _DCT_N] for r in range(_DCT_N)]

    # Separable 2D DCT-II: first along rows (only need first hash_size frequencies for cols too)
    tmp = [[0.0] * hash_size for _ in range(_DCT_N)]
    for r in range(_DCT_N):
        row = matrix[r]
        for u in range(hash_size):
            cos_u = _DCT_COS[u]
            tmp[r][u] = sum(row[x] * cos_u[x] for x in range(_DCT_N))

    lowfreq: list[float] = []
    for v in range(hash_size):
        cos_v = _DCT_COS[v]
        for u in range(hash_size):
            lowfreq.append(sum(tmp[y][u] * cos_v[y] for y in range(_DCT_N)))

    sorted_vals = sorted(lowfreq)
    mid = len(sorted_vals) // 2
    median = (sorted_vals[mid - 1] + sorted_vals[mid]) / 2.0

    bits = 0
    for val in lowfreq:
        bits = (bits << 1) | (1 if val > median else 0)
    return f"{bits:0{hash_size * hash_size // 4}x}"


def hamming_distance(hex_a: str, hex_b: str) -> int:
    if not hex_a or not hex_b:
        return 64
    try:
        return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()
    except ValueError:
        return 64


def detect_extension_from_format(fmt: str | None, fallback: str = ".png") -> str:
    mapping = {
        "JPEG": ".jpg",
        "JPG": ".jpg",
        "PNG": ".png",
        "GIF": ".gif",
        "WEBP": ".webp",
        "BMP": ".bmp",
    }
    if fmt and fmt.upper() in mapping:
        return mapping[fmt.upper()]
    return fallback if fallback.startswith(".") else f".{fallback}"


@dataclass
class ImageInspection:
    sha256: str
    phash: str
    dhash: str
    width: int
    height: int
    file_size: int
    is_animated: int
    ext: str


@dataclass
class IngestResult:
    status: Literal["created", "duplicate_exact", "hd_replaced", "similar_warning"]
    seq: int
    file_path: str = ""
    hit_count: int = 1
    similar_seq: int = 0
    phash_dist: int = 64
    dhash_dist: int = 64
    record: RecordModel | None = None
    pure_image_upgraded: bool = False


class MediaStore:
    """Centralized media storage, path relocator, 3-hash atomic dedup, and thumbnail cache."""

    def __init__(
        self,
        config_mgr: ConfigManager,
        db: Database,
        repo: Repository,
        identity: IdentityService | None = None,
    ) -> None:
        self.config_mgr = config_mgr
        self.db = db
        self.repo = repo
        self.identity = identity

    def _resolve_dedup_sender_accounts(self, sender: str) -> list[str] | None:
        """Return all equivalent account IDs for the same person; None if sender is empty."""
        clean = (sender or "").strip()
        if not clean:
            return None
        members: list[str] = []
        if self.identity is not None:
            members = list(self.identity.get_group_members(clean))
        if clean.lower() not in {m.lower() for m in members}:
            members.append(clean)
        return members

    def _canonical_sender_key(self, sender: str) -> str:
        clean = (sender or "").strip()
        if not clean:
            return ""
        if self.identity is not None:
            return (self.identity.resolve_canonical(clean) or clean).lower()
        return clean.lower()

    @property
    def data_dir(self) -> Path:
        return self.config_mgr.data_dir

    @property
    def images_dir(self) -> Path:
        p = self.data_dir / "images"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def coll_uploads_dir(self) -> Path:
        p = self.data_dir / "coll_uploads"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def temp_dir(self) -> Path:
        p = self.data_dir / "temp"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def thumb_dir(self) -> Path:
        p = self.data_dir / "thumbnails"
        p.mkdir(parents=True, exist_ok=True)
        return p

    # ------------------------------------------------------------------
    # Path Anchor Relocator (Spec Section 4.3)
    # ------------------------------------------------------------------

    def resolve_path(self, stored_path: str) -> Path | None:
        """Resolve stored path: direct existing path -> data_dir relative -> anchor segment relocation."""
        raw = (stored_path or "").strip()
        if not raw:
            return None

        # 1. Direct existence check (as stored)
        direct = Path(raw)
        if direct.is_absolute() and direct.exists():
            return direct

        # Normalize both Windows '\' and POSIX '/' separators
        normalized = raw.replace("\\", "/")
        parts = [p for p in normalized.split("/") if p and p != "."]
        if not parts:
            return None

        # 2. Relative to current data_dir
        if not direct.is_absolute() and not (len(parts[0]) == 2 and parts[0].endswith(":")):
            rel_candidate = self.data_dir.joinpath(*parts)
            if rel_candidate.exists():
                return rel_candidate

        # 3. Anchor-based relocation (images/, coll_uploads/, avatars/, meme_avatars/)
        lower_parts = [p.lower() for p in parts]
        for anchor in ANCHOR_DIRS:
            # Find last matching anchor segment in path
            indices = [i for i, seg in enumerate(lower_parts) if seg == anchor]
            if indices:
                idx = indices[-1]
                tail = parts[idx:]
                candidate = self.data_dir.joinpath(*tail)
                if candidate.exists():
                    return candidate

        # 4. Basename fallback inside data/images/ and data/coll_uploads/ for bare filenames or legacy dirs
        basename = parts[-1]
        for sub in ("images", "coll_uploads"):
            candidate = self.data_dir / sub / basename
            if candidate.exists() and candidate.is_file():
                return candidate

        return None

    def to_portable_rel_path(self, path: Path) -> str:
        """Convert path inside data_dir to portable POSIX relative path (e.g. images/abc.png)."""
        resolved = path.resolve()
        try:
            return resolved.relative_to(self.data_dir.resolve()).as_posix()
        except ValueError:
            return str(resolved)

    # ------------------------------------------------------------------
    # Image inspection & 3-hash computation
    # ------------------------------------------------------------------

    def inspect_file(self, path: Path) -> ImageInspection:
        raw_bytes = path.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()
        file_size = len(raw_bytes)
        with Image.open(BytesIO(raw_bytes)) as img:
            img.load()
            fmt = img.format
            is_animated = 1 if (getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1) else 0
            frame0 = ImageOps.exif_transpose(img.copy())
            width, height = frame0.size
            phash = compute_phash(frame0)
            dhash = compute_dhash(frame0)
        ext = path.suffix.lower() if path.suffix else detect_extension_from_format(fmt)
        if not ext or ext == ".tmp":
            ext = detect_extension_from_format(fmt)
        return ImageInspection(
            sha256=sha256,
            phash=phash,
            dhash=dhash,
            width=width,
            height=height,
            file_size=file_size,
            is_animated=is_animated,
            ext=ext,
        )

    async def stage_source_to_temp(
        self,
        *,
        file_path: str = "",
        url: str = "",
        raw_bytes: bytes | None = None,
        filename_hint: str = "",
    ) -> Path:
        """Stage any incoming image into data/temp/ and verify it opens cleanly with Pillow."""
        suffix = Path(filename_hint or file_path).suffix.lower() if (filename_hint or file_path) else ""
        tmp_path = self.temp_dir / f"stage_{uuid.uuid4().hex}{suffix or '.tmp'}"

        if raw_bytes is not None:
            tmp_path.write_bytes(raw_bytes)
        elif file_path:
            resolved = self.resolve_path(file_path) or Path(file_path)
            if not resolved.exists():
                if url:
                    await self._download_to_path(url, tmp_path)
                else:
                    raise FileNotFoundError(f"Source image not found: {file_path}")
            else:
                shutil.copy2(resolved, tmp_path)
        elif url:
            await self._download_to_path(url, tmp_path)
        else:
            raise ValueError("No image bytes, file_path, or url provided")

        # Validate with Pillow and normalize extension if missing
        try:
            with Image.open(tmp_path) as img:
                img.load()
                fmt = img.format
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise ValueError(f"Invalid image payload: {exc}") from exc

        if tmp_path.suffix.lower() == ".tmp":
            real_ext = detect_extension_from_format(fmt)
            renamed = tmp_path.with_suffix(real_ext)
            tmp_path.replace(renamed)
            tmp_path = renamed
        return tmp_path

    async def _download_to_path(self, url: str, dest: Path) -> None:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            dest.write_bytes(resp.content)

    # ------------------------------------------------------------------
    # Atomic 3-hash deduplication & HD replacement (Spec Section 2.2)
    # ------------------------------------------------------------------

    def _is_better_quality(self, new_info: ImageInspection, old_info: ImageHashModel) -> bool:
        cfg = self.config_mgr.config.media
        new_area = new_info.width * new_info.height
        old_area = max(1, old_info.width * old_info.height)
        if new_info.is_animated and not old_info.is_animated:
            return True
        if new_area >= old_area * cfg.hd_area_ratio:
            return True
        if new_area >= old_area and new_info.file_size >= max(1, old_info.file_size) * cfg.hd_size_ratio:
            return True
        return False

    async def ingest_record_image(
        self,
        *,
        file_path: str = "",
        url: str = "",
        raw_bytes: bytes | None = None,
        filename_hint: str = "",
        msg_id: str = "",
        sender: str = "",
        sender_name: str = "",
        group_id: str = "",
        sent_at: int = 0,
        recorder: str = "",
        recorder_name: str = "",
        no_card: int = 0,
        content: str = "",
        remark: str = "",
    ) -> IngestResult:
        """Stage to temp/, run 3-hash dedup / atomic HD replacement, and persist record."""
        tmp_path = await self.stage_source_to_temp(
            file_path=file_path,
            url=url,
            raw_bytes=raw_bytes,
            filename_hint=filename_hint,
        )
        try:
            info = await self.inspect_file_async(tmp_path)
            cfg = self.config_mgr.config.media

            sender_accounts = self._resolve_dedup_sender_accounts(sender)

            # 1. Exact SHA-256 duplicate (scoped to the same sender / equivalence group)
            exact = self.repo.get_image_hash_by_sha256(info.sha256, sender_accounts=sender_accounts)
            if exact is not None:
                tmp_path.unlink(missing_ok=True)
                new_hits = self.repo.increment_hit_count(exact.seq)
                rec = (
                    self.repo.append_remark(exact.seq, remark)
                    if remark.strip()
                    else self.repo.get_record(exact.seq)
                )
                pure_upgraded = False
                if no_card and rec is not None and rec.no_card == 0:
                    rec = self.repo.set_no_card(exact.seq, 1) or rec
                    pure_upgraded = True
                return IngestResult(
                    status="duplicate_exact",
                    seq=exact.seq,
                    file_path=exact.file_path,
                    hit_count=new_hits,
                    phash_dist=0,
                    dhash_dist=0,
                    record=rec,
                    pure_image_upgraded=pure_upgraded,
                )

            # 2. Perceptual similarity scan (pHash / dHash, scoped to the same sender / equivalence group)
            best_match: tuple[int, int, ImageHashModel] | None = None
            for existing in self.repo.list_all_image_hashes(sender_accounts=sender_accounts):
                p_dist = hamming_distance(info.phash, existing.phash)
                d_dist = hamming_distance(info.dhash, existing.dhash)
                if p_dist <= cfg.phash_similar_threshold or d_dist <= cfg.dhash_similar_threshold:
                    score = p_dist + d_dist
                    if best_match is None or score < (best_match[0] + best_match[1]):
                        best_match = (p_dist, d_dist, existing)

            if best_match is not None:
                p_dist, d_dist, existing = best_match
                within_replace = (
                    p_dist <= cfg.phash_replace_threshold or d_dist <= cfg.dhash_replace_threshold
                )
                if within_replace and self._is_better_quality(info, existing):
                    return self._atomic_hd_replace(
                        tmp_path, info, existing, p_dist, d_dist, remark=remark, no_card=no_card
                    )

                # Similar but NOT an HD upgrade
                if cfg.similar_action == "warn_skip":
                    tmp_path.unlink(missing_ok=True)
                    rec = self.repo.get_record(existing.seq)
                    return IngestResult(
                        status="similar_warning",
                        seq=existing.seq,
                        file_path=existing.file_path,
                        hit_count=rec.hit_count if rec else 1,
                        similar_seq=existing.seq,
                        phash_dist=p_dist,
                        dhash_dist=d_dist,
                        record=rec,
                    )

            # 3. Brand new image -> move atomically to data/images/ then insert in one transaction
            final_name = f"img_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{info.ext}"
            final_path = self.images_dir / final_name
            shutil.move(str(tmp_path), str(final_path))
            rel_path = self.to_portable_rel_path(final_path)
            assert not rel_path.startswith("temp/"), "Temp path must never enter formal DB"

            try:
                with self.db.transaction() as tx:
                    rec = self.repo.create_record(
                        content=content,
                        msg_id=msg_id,
                        sender=sender,
                        sender_name=sender_name,
                        group_id=group_id,
                        sent_at=sent_at,
                        kind="image",
                        file_path=rel_path,
                        recorder=recorder,
                        recorder_name=recorder_name,
                        no_card=no_card,
                        remark=remark,
                        conn=tx,
                    )
                    self.repo.upsert_image_hash(
                        ImageHashModel(
                            seq=rec.seq,
                            sha256=info.sha256,
                            phash=info.phash,
                            dhash=info.dhash,
                            width=info.width,
                            height=info.height,
                            file_size=info.file_size,
                            is_animated=info.is_animated,
                            file_path=rel_path,
                            created_at=now_created_at(),
                        ),
                        conn=tx,
                    )
            except Exception:
                final_path.unlink(missing_ok=True)
                raise

            similar_seq = best_match[2].seq if best_match else 0
            return IngestResult(
                status="created",
                seq=rec.seq,
                file_path=rel_path,
                hit_count=rec.hit_count,
                similar_seq=similar_seq,
                phash_dist=best_match[0] if best_match else 64,
                dhash_dist=best_match[1] if best_match else 64,
                record=rec,
            )
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def _atomic_hd_replace(
        self,
        tmp_path: Path,
        info: ImageInspection,
        existing: ImageHashModel,
        p_dist: int,
        d_dist: int,
        remark: str = "",
        no_card: int = 0,
    ) -> IngestResult:
        """Move verified temp file to formal images/, then atomically update records + collection_items + image_hashes."""
        final_name = f"img_hd_{existing.seq}_{uuid.uuid4().hex[:8]}{info.ext}"
        final_path = self.images_dir / final_name
        shutil.move(str(tmp_path), str(final_path))
        rel_path = self.to_portable_rel_path(final_path)
        assert not rel_path.startswith("temp/"), "Temp path must never enter formal DB"

        old_record = self.repo.get_record(existing.seq)
        old_stored_paths = {p for p in (existing.file_path, old_record.file_path if old_record else "") if p}

        try:
            with self.db.transaction() as tx:
                tx.execute(
                    "UPDATE records SET file_path = ?, hit_count = COALESCE(hit_count, 1) + 1 WHERE seq = ?;",
                    (rel_path, existing.seq),
                )
                tx.execute(
                    "UPDATE collection_items SET file_path = ? WHERE seq = ?;",
                    (rel_path, existing.seq),
                )
                self.repo.upsert_image_hash(
                    ImageHashModel(
                        seq=existing.seq,
                        sha256=info.sha256,
                        phash=info.phash,
                        dhash=info.dhash,
                        width=info.width,
                        height=info.height,
                        file_size=info.file_size,
                        is_animated=info.is_animated,
                        file_path=rel_path,
                        created_at=now_created_at(),
                    ),
                    conn=tx,
                )
                pure_upgraded = bool(no_card and old_record is not None and old_record.no_card == 0)
                if pure_upgraded:
                    tx.execute("UPDATE records SET no_card = 1 WHERE seq = ?;", (existing.seq,))
                if remark.strip():
                    self.repo.append_remark(existing.seq, remark, conn=tx)
                hit_row = tx.execute("SELECT hit_count FROM records WHERE seq = ?;", (existing.seq,)).fetchone()
                new_hits = int(hit_row["hit_count"]) if hit_row else 1
        except Exception:
            final_path.unlink(missing_ok=True)
            raise

        # Post-commit cleanup of replaced old files (only if different and unreferenced)
        for old_p in old_stored_paths:
            if old_p != rel_path:
                self.delete_file_safely(old_p)

        updated_rec = self.repo.get_record(existing.seq)
        return IngestResult(
            status="hd_replaced",
            seq=existing.seq,
            file_path=rel_path,
            hit_count=new_hits,
            phash_dist=p_dist,
            dhash_dist=d_dist,
            record=updated_rec,
            pure_image_upgraded=pure_upgraded,
        )

    # ------------------------------------------------------------------
    # Collection upload saving, backfill, thumbnails, cleanup
    # ------------------------------------------------------------------

    async def save_collection_image(
        self,
        coll_id: int,
        *,
        file_path: str = "",
        url: str = "",
        raw_bytes: bytes | None = None,
        filename_hint: str = "",
    ) -> str:
        tmp_path = await self.stage_source_to_temp(
            file_path=file_path,
            url=url,
            raw_bytes=raw_bytes,
            filename_hint=filename_hint,
        )
        try:
            info = await self.inspect_file_async(tmp_path)
            target_dir = self.coll_uploads_dir / str(coll_id)
            target_dir.mkdir(parents=True, exist_ok=True)
            final_path = target_dir / f"coll_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{info.ext}"
            shutil.move(str(tmp_path), str(final_path))
            return self.to_portable_rel_path(final_path)
        finally:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)

    def backfill_missing_hashes(self) -> dict[str, int]:
        """Backfill sha256/phash/dhash for legacy image records lacking image_hashes rows."""
        pending = self.repo.list_unhashed_image_records()
        done = 0
        missing = 0
        failed = 0
        for rec in pending:
            resolved = self.resolve_path(rec.file_path)
            if not resolved or not resolved.exists():
                missing += 1
                continue
            try:
                info = self.inspect_file(resolved)
                self.repo.upsert_image_hash(
                    ImageHashModel(
                        seq=rec.seq,
                        sha256=info.sha256,
                        phash=info.phash,
                        dhash=info.dhash,
                        width=info.width,
                        height=info.height,
                        file_size=info.file_size,
                        is_animated=info.is_animated,
                        file_path=rec.file_path,
                        created_at=now_created_at(),
                    )
                )
                done += 1
            except Exception:
                logger.exception("Failed to backfill hash for record #%s", rec.seq)
                failed += 1
        return {"total": len(pending), "backfilled": done, "missing_files": missing, "failed": failed}

    def delete_file_safely(self, stored_path: str) -> bool:
        resolved = self.resolve_path(stored_path)
        if not resolved or not resolved.exists():
            return False
        # Only delete files residing inside data_dir
        try:
            resolved.resolve().relative_to(self.data_dir.resolve())
        except ValueError:
            return False
        try:
            resolved.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def get_thumbnail_path(self, stored_path: str) -> Path | None:
        resolved = self.resolve_path(stored_path)
        if not resolved or not resolved.exists():
            return None
        key = hashlib.sha1(f"{resolved}:{resolved.stat().st_mtime_ns}".encode()).hexdigest()
        thumb_path = self.thumb_dir / f"{key}.webp"
        if thumb_path.exists():
            return thumb_path
        max_side = self.config_mgr.config.media.thumbnail_max_size
        try:
            with Image.open(resolved) as img:
                frame = ImageOps.exif_transpose(img.convert("RGBA"))
                frame.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                frame.save(thumb_path, format="WEBP", quality=82)
            return thumb_path
        except Exception:
            return resolved

    def cleanup_expired_temp(self) -> int:
        ttl_sec = max(1, self.config_mgr.config.media.temp_ttl_hours) * 3600
        cutoff = time.time() - ttl_sec
        removed = 0
        if not self.temp_dir.exists():
            return 0
        for p in self.temp_dir.iterdir():
            if not p.is_file():
                continue
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def make_temp_output_path(self, prefix: str = "out", ext: str = ".png") -> Path:
        if not ext.startswith("."):
            ext = f".{ext}"
        return (self.temp_dir / f"{prefix}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}{ext}").resolve()

    @staticmethod
    def _is_mirage_tank_image(img: Image.Image) -> bool:
        """Detect static Mirage Tank (幻影坦克) images so outbound compression can exempt them.

        Covers the three primary static Mirage Tank encodings:
        1. Extreme PNG gAMA chunk dual-image tricks (gamma far from standard sRGB ~0.4545).
        2. Semi-transparent RGBA/LA/PA Mirage Tanks with a large share of intermediate alpha (1..254).
        3. Checkerboard binary-alpha Mirage Tanks with dense adjacent 0/255 alpha alternation.
        """
        gamma = img.info.get("gamma")
        if isinstance(gamma, (int, float)) and (gamma < 0.15 or gamma > 1.5):
            return True

        has_alpha_channel = img.mode in ("RGBA", "LA", "PA") or ("transparency" in img.info)
        if not has_alpha_channel:
            return False

        alpha = img.getchannel("A") if img.mode in ("RGBA", "LA") else img.convert("RGBA").getchannel("A")
        hist = alpha.histogram()
        total = sum(hist)
        if total <= 0:
            return False

        semi_ratio = sum(hist[1:255]) / total
        if semi_ratio >= 0.25:
            return True

        zero_ratio = hist[0] / total
        full_ratio = hist[255] / total
        def _checkerboard_ratio(channel: Image.Image, diff_threshold: int) -> float:
            w, h = channel.size
            cw = min(w, 128)
            ch = min(h, 128)
            if cw < 4 or ch < 4:
                return 0.0
            left = (w - cw) // 2
            top = (h - ch) // 2
            raw = channel.crop((left, top, left + cw, top + ch)).tobytes()
            transitions = 0
            pairs = 0
            for y in range(ch):
                row_off = y * cw
                for x in range(cw - 1):
                    if abs(raw[row_off + x] - raw[row_off + x + 1]) >= diff_threshold:
                        transitions += 1
                    pairs += 1
                if y + 1 < ch:
                    next_off = (y + 1) * cw
                    for x in range(cw):
                        if abs(raw[row_off + x] - raw[next_off + x]) >= diff_threshold:
                            transitions += 1
                        pairs += 1
            return (transitions / pairs) if pairs > 0 else 0.0

        # Binary-alpha checkerboard Mirage Tank
        if zero_ratio >= 0.15 and full_ratio >= 0.15:
            if _checkerboard_ratio(alpha, 128) >= 0.35:
                return True

        # RGB luminance checkerboard Mirage Tank (e.g. meme-emoji miragetank.rs:
        # even pixels (255,255,255,255-top_l), odd pixels (0,0,0,255-bottom_l))
        if _checkerboard_ratio(img.convert("L"), 180) >= 0.45:
            return True
        return False

    @staticmethod
    def compute_detail_score(img: Image.Image) -> float:
        """Estimate high-frequency detail & text density in [0.0, 1.0].

        Scales probe by short_side (capped at 360px) rather than max_side so ultra-tall
        or ultra-wide screenshots preserve thin CJK/Latin text strokes before measurement.
        """
        w, h = img.size
        if w <= 0 or h <= 0:
            return 0.5
        short_side = min(w, h)
        if short_side > 360:
            s = 360.0 / short_side
            probe = img.convert("L").resize(
                (max(16, int(round(w * s))), max(16, int(round(h * s)))),
                Image.Resampling.BILINEAR,
            )
        else:
            probe = img.convert("L")

        pw, ph = probe.size
        if ph > 900:
            y0 = (ph - 900) // 2
            probe = probe.crop((0, y0, pw, y0 + 900))
            pw, ph = probe.size
        elif pw > 900:
            x0 = (pw - 900) // 2
            probe = probe.crop((x0, 0, x0 + 900, ph))
            pw, ph = probe.size

        blurred = probe.filter(ImageFilter.GaussianBlur(radius=1.1))
        p_bytes = probe.tobytes()
        b_bytes = blurred.tobytes()
        total = len(p_bytes)
        if total == 0:
            return 0.5

        fine_mask = [1 if abs(a - b) >= 14 else 0 for a, b in zip(p_bytes, b_bytes)]
        fine_ratio = sum(fine_mask) / total

        gx, gy = 8, 8
        bw = max(1, pw // gx)
        bh = max(1, ph // gy)
        dense_blocks = 0
        total_blocks = 0
        for by in range(gy):
            y0 = by * bh
            y1 = ph if by == gy - 1 else min(ph, (by + 1) * bh)
            if y0 >= y1:
                continue
            for bx in range(gx):
                x0 = bx * bw
                x1 = pw if bx == gx - 1 else min(pw, (bx + 1) * bw)
                if x0 >= x1:
                    continue
                total_blocks += 1
                cnt = 0
                area_b = (y1 - y0) * (x1 - x0)
                for y in range(y0, y1):
                    off = y * pw
                    cnt += sum(fine_mask[off + x0 : off + x1])
                if cnt / max(1, area_b) >= 0.12:
                    dense_blocks += 1

        block_ratio = dense_blocks / max(1, total_blocks)
        score = 0.50 * min(1.0, fine_ratio / 0.20) + 0.50 * min(1.0, block_ratio / 0.65)
        return max(0.0, min(1.0, score))

    def compute_dynamic_target_size(self, w: int, h: int, detail_score: float) -> tuple[int, int, float]:
        """Compute adaptive target (width, height, scale) from geometry & detail_score."""
        media_cfg = self.config_mgr.config.media
        min_area = max(40_000, int(media_cfg.outbound_dynamic_min_area or 115_000))
        max_area = max(min_area, int(media_cfg.outbound_dynamic_max_area or 380_000))
        min_readable_low = max(120, int(media_cfg.outbound_dynamic_readable_min or 260))
        min_readable_high = max(min_readable_low, int(media_cfg.outbound_dynamic_readable_max or 560))
        max_long_side = int(media_cfg.outbound_dynamic_max_long_side or 0)
        min_protect_side = min(240, min_readable_low)

        short_side = min(w, h)
        long_side = max(w, h)
        if short_side <= min_protect_side and (max_long_side <= 0 or long_side <= max_long_side):
            return w, h, 1.0

        score = max(0.0, min(1.0, float(detail_score)))
        area = w * h
        target_pixels = min_area + score * (max_area - min_area)
        min_readable_short = min_readable_low + score * (min_readable_high - min_readable_low)

        if area > target_pixels:
            scale = math.sqrt(target_pixels / area)
        else:
            gentle = 0.72 + 0.28 * score
            scale = min(1.0, gentle)
            if short_side * scale < min_protect_side:
                scale = min(1.0, min_protect_side / max(1, short_side))

        if short_side > min_readable_short:
            floor_scale = min_readable_short / max(1, short_side)
            scale = max(scale, min(1.0, floor_scale))

        if max_long_side > 0 and long_side * scale > max_long_side:
            scale = max_long_side / max(1, long_side)

        if scale >= 0.96:
            return w, h, 1.0

        tw = max(1, int(round(w * scale)))
        th = max(1, int(round(h * scale)))
        return tw, th, scale

    def encode_best_opaque_bytes(self, img: Image.Image, *, detail_score: float = 0.5) -> tuple[bytes, str]:
        """Encode an opaque static image as whichever is smaller: adaptive JPEG or optimized PNG."""
        media_cfg = self.config_mgr.config.media
        rgb = img.convert("RGB")
        buf_png = BytesIO()
        rgb.save(buf_png, format="PNG", optimize=True)
        png_bytes = buf_png.getvalue()

        if not media_cfg.outbound_optimize_opaque:
            return png_bytes, ".png"

        quality = max(50, min(98, int(media_cfg.outbound_jpeg_quality or 84)))
        subsampling = 0 if detail_score >= 0.45 else 2
        buf_jpg = BytesIO()
        rgb.save(buf_jpg, format="JPEG", quality=quality, subsampling=subsampling, optimize=True)
        jpg_bytes = buf_jpg.getvalue()

        if len(jpg_bytes) <= len(png_bytes):
            return jpg_bytes, ".jpg"
        return png_bytes, ".png"

    def fit_outbound_image(
        self,
        source_path: Path | str,
        *,
        exempt: bool = False,
    ) -> Path:
        """Apply unified outbound image compression (dynamic adaptive or legacy fixed box).

        Preserves aspect ratio using Lanczos resampling, preserves alpha transparency and
        multi-frame animation for GIF/WebP, exempts Mirage Tanks, and optimizes opaque static
        image size (adaptive JPEG vs optimized PNG) with an anti-bloat guard.
        """
        path = Path(source_path)
        if exempt or not path.exists():
            return path.resolve()

        media_cfg = self.config_mgr.config.media
        card_cfg = self.config_mgr.config.card_renderer
        mode = media_cfg.outbound_compress_mode
        max_w = int(media_cfg.outbound_max_width or 0)
        max_h = int(media_cfg.outbound_max_height or 0)
        if mode == "fixed" and max_w <= 0 and max_h <= 0:
            return path.resolve()

        try:
            orig_file_size = path.stat().st_size
            with Image.open(path) as img:
                is_anim = getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1
                if media_cfg.preserve_mirage_tank and self._is_mirage_tank_image(img):
                    return path.resolve()
                if is_anim:
                    orig_w, orig_h = img.size
                    probe_frame = img.convert("RGB")
                else:
                    frame0 = ImageOps.exif_transpose(img.copy())
                    orig_w, orig_h = frame0.size
                    probe_frame = frame0

                detail_score = 0.5
                exceeded_hard_cap = False
                if mode == "dynamic":
                    detail_score = self.compute_detail_score(probe_frame)
                    tw, th, scale = self.compute_dynamic_target_size(orig_w, orig_h, detail_score)
                    max_long = int(media_cfg.outbound_dynamic_max_long_side or 0)
                    exceeded_hard_cap = max_long > 0 and max(orig_w, orig_h) > max_long
                else:
                    scale_w = (max_w / orig_w) if (max_w > 0 and orig_w > max_w) else 1.0
                    scale_h = (max_h / orig_h) if (max_h > 0 and orig_h > max_h) else 1.0
                    scale = min(scale_w, scale_h)
                    if scale >= 1.0:
                        return path.resolve()
                    tw = max(1, int(round(orig_w * scale)))
                    th = max(1, int(round(orig_h * scale)))
                    exceeded_hard_cap = True

                def _has_alpha(im: Image.Image) -> bool:
                    if im.mode not in ("RGBA", "LA", "PA"):
                        return False
                    lo, _ = im.getchannel("A").getextrema()
                    return lo < 255

                def _scale_frame(src: Image.Image) -> Image.Image:
                    if scale >= 1.0:
                        return src.copy()
                    rgba = src.convert("RGBA")
                    resized = rgba.resize((tw, th), Image.Resampling.LANCZOS)
                    if _has_alpha(resized):
                        return resized
                    return resized.convert("RGB")

                def _quantize_gif_frame(fr: Image.Image, transparent: bool) -> Image.Image:
                    if not transparent:
                        return fr.convert("RGB").quantize(
                            colors=256,
                            method=Image.Quantize.FASTOCTREE,
                            dither=Image.Dither.FLOYDSTEINBERG,
                        )
                    rgba = fr.convert("RGBA")
                    alpha = rgba.getchannel("A")
                    # Composite semi-transparent anti-aliased edges onto white so there is never a black fringe
                    white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    composited = Image.alpha_composite(white_bg, rgba).convert("RGB")
                    p_frame = composited.quantize(
                        colors=255,
                        method=Image.Quantize.FASTOCTREE,
                        dither=Image.Dither.FLOYDSTEINBERG,
                    )
                    pal = list(p_frame.getpalette() or [])
                    if len(pal) < 768:
                        pal.extend([0] * (768 - len(pal)))
                    # Set reserved index 255 to white as a safe fallback for viewers ignoring GIF transparency
                    pal[255 * 3 : 255 * 3 + 3] = [255, 255, 255]
                    p_frame.putpalette(pal)
                    trans_mask = alpha.point(lambda a: 255 if a < 128 else 0)
                    p_frame.paste(255, mask=trans_mask)
                    p_frame.info["transparency"] = 255
                    return p_frame

                if is_anim:
                    if scale >= 1.0:
                        return path.resolve()
                    n_frames = getattr(img, "n_frames", 1)
                    max_frames = max(2, card_cfg.max_animated_frames)
                    step = max(1, n_frames // max_frames)
                    scaled_frames: list[Image.Image] = []
                    durations: list[int] = []
                    for idx in range(0, n_frames, step):
                        img.seek(idx)
                        scaled_frames.append(_scale_frame(img.copy()))
                        dur = int(img.info.get("duration") or 80) * step
                        durations.append(max(30, dur))

                    any_alpha = any(_has_alpha(fr) for fr in scaled_frames)

                    if card_cfg.animated_format == "webp":
                        out = self.make_temp_output_path("out_anim", ".webp")
                        webp_frames = [fr.convert("RGBA") if any_alpha else fr.convert("RGB") for fr in scaled_frames]
                        webp_frames[0].save(
                            out,
                            format="WEBP",
                            save_all=True,
                            append_images=webp_frames[1:],
                            duration=durations,
                            loop=0,
                            quality=88,
                            method=4,
                        )
                        return out

                    gif_frames = [_quantize_gif_frame(fr, any_alpha) for fr in scaled_frames]
                    out = self.make_temp_output_path("out_anim", ".gif")
                    save_kwargs: dict[str, Any] = {
                        "format": "GIF",
                        "save_all": True,
                        "append_images": gif_frames[1:],
                        "duration": durations,
                        "loop": 0,
                        "disposal": 2,
                        "optimize": False,
                    }
                    if any_alpha:
                        save_kwargs["transparency"] = 255
                    gif_frames[0].save(out, **save_kwargs)
                    return out

                scaled = _scale_frame(frame0)
                if _has_alpha(scaled):
                    if scale >= 1.0:
                        return path.resolve()
                    out = self.make_temp_output_path("out_fit", ".png")
                    scaled.save(out, format="PNG", optimize=True)
                    return out

                best_bytes, ext = self.encode_best_opaque_bytes(scaled, detail_score=detail_score)
                # Anti-bloat guard: never inflate tiny flat-color images that are within safe bounds
                if not exceeded_hard_cap and len(best_bytes) >= orig_file_size:
                    return path.resolve()
                out = self.make_temp_output_path("out_fit", ext)
                out.write_bytes(best_bytes)
                return out
        except Exception:
            logger.exception("fit_outbound_image failed for %s; falling back to original", path)
            return path.resolve()

    async def inspect_file_async(self, path: Path) -> ImageInspection:
        return await asyncio.to_thread(self.inspect_file, path)

    async def get_thumbnail_path_async(self, stored_path: str) -> Path | None:
        return await asyncio.to_thread(self.get_thumbnail_path, stored_path)

    async def fit_outbound_image_async(self, source_path: Path | str, *, exempt: bool = False) -> Path:
        return await asyncio.to_thread(self.fit_outbound_image, source_path, exempt=exempt)

    async def backfill_missing_hashes_async(self) -> dict[str, int]:
        return await asyncio.to_thread(self.backfill_missing_hashes)

    def ensure_sendable_image(self, stored_path: str, *, original: bool = False, exempt: bool = False) -> Path | None:
        """Resolve local absolute path for Bridge send_image and optionally apply outbound compression."""
        resolved = self.resolve_path(stored_path)
        if not resolved or not resolved.exists():
            return None
        if original or exempt:
            return resolved.resolve()
        return self.fit_outbound_image(resolved, exempt=False)

    async def ensure_sendable_image_async(
        self, stored_path: str, *, original: bool = False, exempt: bool = False
    ) -> Path | None:
        return await asyncio.to_thread(self.ensure_sendable_image, stored_path, original=original, exempt=exempt)

    def audit_storage(self) -> dict[str, Any]:
        """Inspect orphan media files, thumbnail cache footprint, suspected pHash duplicates, and DB backups."""
        referenced_resolved: set[Path] = set()
        for raw_fp in self.repo.list_referenced_file_paths():
            p = self.resolve_path(raw_fp)
            if p is not None:
                referenced_resolved.add(p.resolve())

        orphans: list[dict[str, Any]] = []
        orphan_bytes = 0
        for root_dir in (self.images_dir, self.coll_uploads_dir):
            if not root_dir.exists():
                continue
            for p in root_dir.rglob("*"):
                if not p.is_file() or p.name.startswith("."):
                    continue
                res = p.resolve()
                if res not in referenced_resolved:
                    sz = res.stat().st_size
                    orphan_bytes += sz
                    orphans.append({"path": self.to_portable_rel_path(res), "size": sz})

        thumb_count = 0
        thumb_bytes = 0
        if self.thumb_dir.exists():
            for p in self.thumb_dir.iterdir():
                if p.is_file():
                    thumb_count += 1
                    thumb_bytes += p.stat().st_size

        cfg = self.config_mgr.config.media
        hashes = self.repo.list_all_image_hashes()
        sender_by_seq: dict[int, str] = {}
        for h in hashes:
            rec = self.repo.get_record(h.seq)
            sender_by_seq[h.seq] = self._canonical_sender_key(rec.sender if rec else "")
        suspected_dups: list[dict[str, Any]] = []
        n = len(hashes)
        for i in range(n):
            if len(suspected_dups) >= 50:
                break
            a = hashes[i]
            sender_a = sender_by_seq.get(a.seq, "")
            for j in range(i + 1, n):
                b = hashes[j]
                sender_b = sender_by_seq.get(b.seq, "")
                if sender_a and sender_b and sender_a != sender_b:
                    continue
                p_dist = hamming_distance(a.phash, b.phash)
                d_dist = hamming_distance(a.dhash, b.dhash)
                if p_dist <= cfg.phash_similar_threshold or d_dist <= cfg.dhash_similar_threshold:
                    suspected_dups.append(
                        {
                            "seq_a": a.seq,
                            "seq_b": b.seq,
                            "phash_dist": p_dist,
                            "dhash_dist": d_dist,
                            "file_a": a.file_path,
                            "file_b": b.file_path,
                        }
                    )
                    if len(suspected_dups) >= 50:
                        break

        db_backups: list[dict[str, Any]] = []
        if self.db.backup_dir.exists():
            for p in sorted(self.db.backup_dir.glob("bot_*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
                st = p.stat()
                db_backups.append({"filename": p.name, "size": st.st_size, "mtime": int(st.st_mtime)})

        return {
            "orphan_count": len(orphans),
            "orphan_bytes": orphan_bytes,
            "orphans": orphans[:100],
            "thumbnail_count": thumb_count,
            "thumbnail_bytes": thumb_bytes,
            "suspected_duplicates_count": len(suspected_dups),
            "suspected_duplicates": suspected_dups,
            "db_backups": db_backups,
        }

    async def audit_storage_async(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.audit_storage)

    def cleanup_storage(self, *, clean_orphans: bool = False, clean_thumbnails: bool = False) -> dict[str, int]:
        """Remove unreferenced orphan media files and/or cached thumbnails."""
        removed_orphans = 0
        removed_thumbs = 0
        freed_bytes = 0
        if clean_orphans:
            audit = self.audit_storage()
            for item in audit["orphans"]:
                p = self.resolve_path(item["path"])
                if p and p.exists():
                    try:
                        p.resolve().relative_to(self.data_dir.resolve())
                        sz = p.stat().st_size
                        p.unlink(missing_ok=True)
                        removed_orphans += 1
                        freed_bytes += sz
                    except Exception:
                        continue
        if clean_thumbnails and self.thumb_dir.exists():
            for p in self.thumb_dir.iterdir():
                if p.is_file():
                    try:
                        sz = p.stat().st_size
                        p.unlink(missing_ok=True)
                        removed_thumbs += 1
                        freed_bytes += sz
                    except OSError:
                        continue
        return {
            "removed_orphans": removed_orphans,
            "removed_thumbnails": removed_thumbs,
            "freed_bytes": freed_bytes,
        }

    async def cleanup_storage_async(
        self, *, clean_orphans: bool = False, clean_thumbnails: bool = False
    ) -> dict[str, int]:
        return await asyncio.to_thread(
            self.cleanup_storage, clean_orphans=clean_orphans, clean_thumbnails=clean_thumbnails
        )
