"""Configurable account normalization, equivalence-group indexing, and HD avatar selection."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from bot_core.config import ConfigManager
from bot_core.storage.repositories import Repository

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        if x not in self.parent:
            self.parent[x] = x
            return x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            # Prefer shorter/lexicographically stable root
            if (len(ra), ra) <= (len(rb), rb):
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


@dataclass
class AvatarCandidate:
    account: str
    path: Path
    source: str  # "avatars" | "meme_avatars"
    width: int = 0
    height: int = 0

    @property
    def area(self) -> int:
        return self.width * self.height


@dataclass
class IdentityGroup:
    canonical: str
    members: set[str] = field(default_factory=set)
    display_name: str = ""
    wids: set[str] = field(default_factory=set)
    avatars: list[AvatarCandidate] = field(default_factory=list)


class IdentityService:
    """Normalizes accounts via configurable regex rules and merges variants into equivalence groups."""

    def __init__(self, config_mgr: ConfigManager, repo: Repository) -> None:
        self.config_mgr = config_mgr
        self.repo = repo
        self._compiled_rules: list[tuple[str, re.Pattern[str], str]] = []
        self._uf = _UnionFind()
        self._groups: dict[str, IdentityGroup] = {}
        self._member_to_root: dict[str, str] = {}
        self._display_names: dict[str, str] = {}
        self.rebuild_index()

    def _compile_rules(self) -> None:
        rules = []
        for rule in self.config_mgr.config.identity.rules:
            try:
                rules.append((rule.name, re.compile(rule.pattern, re.IGNORECASE), rule.replace))
            except re.error:
                logger.warning("Invalid identity regex rule '%s': %s", rule.name, rule.pattern)
        self._compiled_rules = rules

    def clean_account(self, raw: str) -> str:
        val = (raw or "").strip()
        if self.config_mgr.config.identity.normalize_lowercase:
            val = val.lower()
        return val

    def matches_account_rule(self, raw: str) -> bool:
        val = self.clean_account(raw)
        if not val:
            return False
        for _, pat, _ in self._compiled_rules:
            if pat.fullmatch(val):
                return True
        return False

    def normalize_stem(self, raw: str) -> str:
        """Apply ordered configurable regex rules to extract canonical stem (preserving leading zeros)."""
        val = self.clean_account(raw)
        if not val:
            return ""
        for _, pat, repl in self._compiled_rules:
            m = pat.fullmatch(val)
            if m:
                try:
                    extracted = m.expand(repl)
                except re.error:
                    extracted = m.group(1) if m.groups() else val
                return extracted.lower() if self.config_mgr.config.identity.normalize_lowercase else extracted
        return val

    @staticmethod
    def _probe_image_size(path: Path) -> tuple[int, int]:
        try:
            with Image.open(path) as img:
                return img.size
        except Exception:
            return (0, 0)

    def rebuild_index(self) -> None:
        """Scan avatars/, meme_avatars/, *.name.json (wid merging), and DB accounts."""
        self._compile_rules()
        uf = _UnionFind()
        avatars_by_acct: dict[str, list[AvatarCandidate]] = {}
        wid_to_accounts: dict[str, list[str]] = {}
        display_names: dict[str, str] = {}
        all_accounts: set[str] = set()

        def _register_account(raw_acct: str, name: str = "") -> str:
            acct = self.clean_account(raw_acct)
            if not acct:
                return ""
            all_accounts.add(acct)
            uf.find(acct)
            stem = self.normalize_stem(acct)
            if stem and stem != acct:
                all_accounts.add(stem)
                uf.union(acct, stem)
            if name and acct not in display_names:
                display_names[acct] = name.strip()
            return acct

        data_dir = self.config_mgr.data_dir
        avatars_dir = data_dir / "avatars"
        meme_avatars_dir = data_dir / "meme_avatars"

        # 1. Scan data/avatars/<account_lower>.<ext>
        if avatars_dir.exists():
            for path in sorted(avatars_dir.iterdir()):
                if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                acct = _register_account(path.stem)
                if acct:
                    w, h = self._probe_image_size(path)
                    avatars_by_acct.setdefault(acct, []).append(
                        AvatarCandidate(account=acct, path=path, source="avatars", width=w, height=h)
                    )

        # 2. Scan data/meme_avatars/<account_lower>.meme.png and <account_lower>.name.json
        if meme_avatars_dir.exists():
            for path in sorted(meme_avatars_dir.iterdir()):
                if not path.is_file():
                    continue
                fname = path.name.lower()
                if fname.endswith(".name.json"):
                    raw_acct = path.name[: -len(".name.json")]
                    try:
                        meta = json.loads(path.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}
                    name = str(meta.get("name") or meta.get("display_name") or meta.get("nickname") or "").strip()
                    acct = _register_account(raw_acct, name=name)
                    wid = str(meta.get("wid") or "").strip()
                    if acct and wid:
                        wid_to_accounts.setdefault(wid, []).append(acct)
                elif path.suffix.lower() in IMAGE_EXTENSIONS:
                    stem = path.stem
                    if stem.lower().endswith(".meme"):
                        stem = stem[: -len(".meme")]
                    acct = _register_account(stem)
                    if acct:
                        w, h = self._probe_image_size(path)
                        avatars_by_acct.setdefault(acct, []).append(
                            AvatarCandidate(account=acct, path=path, source="meme_avatars", width=w, height=h)
                        )

        # 3. Scan DB accounts
        for raw_acct, name in self.repo.get_all_distinct_accounts():
            _register_account(raw_acct, name=name)

        # 4. Merge accounts sharing the same wid
        for wid, accts in wid_to_accounts.items():
            if len(accts) > 1:
                head = accts[0]
                for other in accts[1:]:
                    uf.union(head, other)

        # 5. Materialize equivalence groups
        groups: dict[str, IdentityGroup] = {}
        member_to_root: dict[str, str] = {}
        for acct in all_accounts:
            root = uf.find(acct)
            member_to_root[acct] = root
            grp = groups.setdefault(root, IdentityGroup(canonical=root))
            grp.members.add(acct)
            if acct in avatars_by_acct:
                grp.avatars.extend(avatars_by_acct[acct])
            if not grp.display_name and acct in display_names:
                grp.display_name = display_names[acct]

        for wid, accts in wid_to_accounts.items():
            if accts:
                root = uf.find(accts[0])
                if root in groups:
                    groups[root].wids.add(wid)

        self._uf = uf
        self._groups = groups
        self._member_to_root = member_to_root
        self._display_names = display_names

    def resolve_canonical(self, account: str) -> str:
        acct = self.clean_account(account)
        if not acct:
            return ""
        if acct in self._member_to_root:
            return self._member_to_root[acct]
        stem = self.normalize_stem(acct)
        if stem in self._member_to_root:
            return self._member_to_root[stem]
        return stem or acct

    def get_group_members(self, account: str) -> list[str]:
        acct = self.clean_account(account)
        if not acct:
            return []
        root = self.resolve_canonical(acct)
        members = {acct, self.normalize_stem(acct), root}
        if root in self._groups:
            members.update(self._groups[root].members)
        return sorted(m for m in members if m)

    def are_equivalent(self, a: str, b: str) -> bool:
        ca, cb = self.resolve_canonical(a), self.resolve_canonical(b)
        return bool(ca) and ca == cb

    def is_known_account(self, token: str) -> bool:
        acct = self.clean_account(token)
        if not acct:
            return False
        if acct in self._member_to_root:
            return True
        stem = self.normalize_stem(acct)
        if stem in self._member_to_root:
            return True
        return self.matches_account_rule(acct)

    def get_display_name(self, account: str, fallback: str = "") -> str:
        acct = self.clean_account(account)
        if acct in self._display_names and self._display_names[acct]:
            return self._display_names[acct]
        root = self.resolve_canonical(acct)
        grp = self._groups.get(root)
        if grp and grp.display_name:
            return grp.display_name
        return fallback or account

    def find_best_avatar_path(self, account: str) -> Path | None:
        """Select highest-resolution local avatar across all members of the equivalence group."""
        root = self.resolve_canonical(account)
        grp = self._groups.get(root)
        if not grp or not grp.avatars:
            return None
        valid = [c for c in grp.avatars if c.path.exists()]
        if not valid:
            return None
        # Prefer largest pixel area; break ties by preferring avatars/ over meme_avatars/ and larger file size
        best = max(
            valid,
            key=lambda c: (c.area, 1 if c.source == "avatars" else 0, c.path.stat().st_size),
        )
        return best.path

    def load_avatar_image(self, account: str, size: int = 128) -> Image.Image | None:
        """Load best avatar for equivalence group and resize cleanly with Lanczos."""
        path = self.find_best_avatar_path(account)
        if not path:
            return None
        try:
            with Image.open(path) as img:
                rgba = ImageOps.exif_transpose(img).convert("RGBA")
                w, h = rgba.size
                if w != h:
                    side = min(w, h)
                    left = (w - side) // 2
                    top = (h - side) // 2
                    rgba = rgba.crop((left, top, left + side, top + side))
                return rgba.resize((size, size), Image.Resampling.LANCZOS)
        except Exception:
            logger.exception("Failed to load avatar %s", path)
            return None

    def save_member_avatar(
        self,
        *,
        account: str,
        image_bytes: bytes,
        filename: str = "avatar.png",
        display_name: str = "",
        wid: str = "",
        target: str = "avatars",
    ) -> Path:
        """Validate and persist a local member avatar, updating metadata and equivalence index."""
        acct = self.clean_account(account)
        if not acct:
            raise ValueError("账号不能为空")
        if (
            acct in (".", "..")
            or "/" in acct
            or "\\" in acct
            or "\x00" in acct
            or ".." in acct
            or Path(acct).name != acct
        ):
            raise ValueError("账号包含非法路径字符")
        # Validate image bytes via Pillow
        with Image.open(BytesIO(image_bytes)) as img:
            img.load()
            fmt = (img.format or "PNG").lower()

        ext = Path(filename).suffix.lower()
        if ext not in IMAGE_EXTENSIONS:
            ext = ".jpg" if fmt == "jpeg" else f".{fmt}"
            if ext not in IMAGE_EXTENSIONS:
                ext = ".png"

        data_dir = self.config_mgr.data_dir
        if target == "meme_avatars":
            folder = data_dir / "meme_avatars"
            folder.mkdir(parents=True, exist_ok=True)
            dest = (folder / f"{acct}.meme.png").resolve()
            dest.relative_to(folder.resolve())
            with Image.open(BytesIO(image_bytes)) as img:
                ImageOps.exif_transpose(img).convert("RGBA").save(dest, format="PNG")
            if display_name or wid:
                meta_path = folder / f"{acct}.name.json"
                meta: dict[str, Any] = {}
                if meta_path.exists():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}
                if display_name:
                    meta["name"] = display_name.strip()
                if wid:
                    meta["wid"] = wid.strip()
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            folder = data_dir / "avatars"
            folder.mkdir(parents=True, exist_ok=True)
            dest = (folder / f"{acct}{ext}").resolve()
            dest.relative_to(folder.resolve())
            tmp = (folder / f".{acct}.tmp").resolve()
            tmp.relative_to(folder.resolve())
            tmp.write_bytes(image_bytes)
            tmp.replace(dest)
            # Clean up stale avatars of the same account with different extensions so new upload takes effect
            for existing in folder.iterdir():
                if (
                    existing.is_file()
                    and existing.stem == acct
                    and existing.suffix.lower() in IMAGE_EXTENSIONS
                    and existing.resolve() != dest
                ):
                    existing.unlink(missing_ok=True)
            if display_name or wid:
                meme_dir = data_dir / "meme_avatars"
                meme_dir.mkdir(parents=True, exist_ok=True)
                meta_path = meme_dir / f"{acct}.name.json"
                meta = {}
                if meta_path.exists():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    except Exception:
                        meta = {}
                if display_name:
                    meta["name"] = display_name.strip()
                if wid:
                    meta["wid"] = wid.strip()
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

        self.rebuild_index()
        return dest

    def list_member_groups(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for root in sorted(self._groups.keys()):
            grp = self._groups[root]
            best = self.find_best_avatar_path(root)
            best_dims = self._probe_image_size(best) if best else (0, 0)
            result.append(
                {
                    "canonical": grp.canonical,
                    "members": sorted(grp.members),
                    "display_name": grp.display_name or grp.canonical,
                    "wids": sorted(grp.wids),
                    "has_avatar": best is not None,
                    "avatar_width": best_dims[0],
                    "avatar_height": best_dims[1],
                    "avatar_count": len([c for c in grp.avatars if c.path.exists()]),
                }
            )
        return result
