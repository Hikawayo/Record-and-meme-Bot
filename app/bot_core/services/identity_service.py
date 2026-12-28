"""Configurable account normalization, equivalence-group indexing, and HD avatar selection."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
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
        self._wid_to_root: dict[str, str] = {}
        self._display_names: dict[str, str] = {}
        self._name_to_canonicals: dict[str, list[str]] = {}
        self._observed_members: dict[str, str] = {}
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

    @staticmethod
    def _parse_wid_values(raw: Any) -> list[str]:
        """Normalize a wid field that may be a string, list/tuple/set of strings, or None."""
        if raw is None or isinstance(raw, bool):
            return []
        items: list[Any]
        if isinstance(raw, (list, tuple, set)):
            items = list(raw)
        elif isinstance(raw, str):
            items = [part for part in re.split(r"[,，;；\r\n]+", raw)]
        elif isinstance(raw, (int, float)):
            items = [str(raw)]
        else:
            return []
        result: list[str] = []
        seen: set[str] = set()
        for item in items:
            if item is None or isinstance(item, bool):
                continue
            if isinstance(item, (list, tuple, set)):
                for nested in IdentityService._parse_wid_values(item):
                    key = nested.lower()
                    if key not in seen:
                        seen.add(key)
                        result.append(nested)
                continue
            val = str(item).strip()
            if not val:
                continue
            key = val.lower()
            if key not in seen:
                seen.add(key)
                result.append(val)
        return result

    def _update_name_meta(
        self,
        meta_path: Path,
        *,
        display_name: str = "",
        wid: str | list[str] = "",
    ) -> None:
        meta: dict[str, Any] = {}
        if meta_path.exists():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                meta = {}
        if display_name:
            meta["name"] = display_name.strip()
        new_wids = self._parse_wid_values(wid)
        if new_wids:
            existing_raw = meta.get("wid")
            merged_wids = self._parse_wid_values(existing_raw)
            seen = {w.lower() for w in merged_wids}
            for w in new_wids:
                if w.lower() not in seen:
                    seen.add(w.lower())
                    merged_wids.append(w)
            if isinstance(existing_raw, list) or len(merged_wids) > 1:
                meta["wid"] = merged_wids
            else:
                meta["wid"] = merged_wids[0]
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    def rebuild_index(self) -> None:
        """Scan avatars/, meme_avatars/, *.name.json (wid merging), and DB accounts."""
        self._compile_rules()
        uf = _UnionFind()
        avatars_by_acct: dict[str, list[AvatarCandidate]] = {}
        wid_to_accounts: dict[str, list[str]] = {}
        wid_raw_values: dict[str, list[str]] = {}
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
                        loaded_meta = json.loads(path.read_text(encoding="utf-8"))
                        meta = loaded_meta if isinstance(loaded_meta, dict) else {}
                    except Exception:
                        meta = {}
                    raw_name = meta.get("name") or meta.get("display_name") or meta.get("nickname") or ""
                    name = str(raw_name).strip() if isinstance(raw_name, (str, int, float)) else ""
                    acct = _register_account(raw_acct, name=name)
                    wids = self._parse_wid_values(meta.get("wid"))
                    for extra_w in self._parse_wid_values(meta.get("wids")):
                        if extra_w.lower() not in {x.lower() for x in wids}:
                            wids.append(extra_w)
                    if acct and wids:
                        for wid in wids:
                            wid_key = self.clean_account(wid)
                            if not wid_key:
                                continue
                            bucket = wid_to_accounts.setdefault(wid_key, [])
                            if acct not in bucket:
                                bucket.append(acct)
                            raw_bucket = wid_raw_values.setdefault(wid_key, [])
                            if wid not in raw_bucket:
                                raw_bucket.append(wid)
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

        # 3. Scan DB accounts & runtime-observed group members
        for raw_acct, name in self.repo.get_all_distinct_accounts():
            _register_account(raw_acct, name=name)
        for obs_acct, obs_name in self._observed_members.items():
            _register_account(obs_acct, name=obs_name)

        # 4. Merge accounts sharing the same wid, and link existing accounts matching a declared wid
        for wid_key, accts in wid_to_accounts.items():
            if not accts:
                continue
            head = accts[0]
            for other in accts[1:]:
                uf.union(head, other)
            if wid_key in all_accounts:
                uf.union(head, wid_key)
            wid_stem = self.normalize_stem(wid_key)
            if wid_stem and wid_stem in all_accounts:
                uf.union(head, wid_stem)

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

        wid_to_root: dict[str, str] = {}
        for wid_key, accts in wid_to_accounts.items():
            if accts:
                root = uf.find(accts[0])
                if root in groups:
                    wid_to_root[wid_key] = root
                    for raw_w in wid_raw_values.get(wid_key, [wid_key]):
                        groups[root].wids.add(raw_w)

        name_to_canonicals: dict[str, list[str]] = {}
        for root, grp in groups.items():
            seen_names: set[str] = set()
            candidates = [grp.display_name] + [display_names.get(m, "") for m in grp.members]
            for nm in candidates:
                key_nm = (nm or "").strip().lower()
                if key_nm and key_nm not in seen_names:
                    seen_names.add(key_nm)
                    bucket = name_to_canonicals.setdefault(key_nm, [])
                    if root not in bucket:
                        bucket.append(root)

        self._uf = uf
        self._groups = groups
        self._member_to_root = member_to_root
        self._wid_to_root = wid_to_root
        self._display_names = display_names
        self._name_to_canonicals = name_to_canonicals

    def resolve_canonical(self, account: str) -> str:
        acct = self.clean_account(account)
        if not acct:
            return ""
        if acct in self._member_to_root:
            return self._member_to_root[acct]
        if acct in self._wid_to_root:
            return self._wid_to_root[acct]
        stem = self.normalize_stem(acct)
        if stem in self._member_to_root:
            return self._member_to_root[stem]
        if stem in self._wid_to_root:
            return self._wid_to_root[stem]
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

    def observe_member(self, account: str, display_name: str = "") -> None:
        """Register a live group participant in memory so unrecorded members & nicknames resolve immediately."""
        acct = self.clean_account(account)
        if not acct:
            return
        name = (display_name or "").strip()
        if name:
            self._observed_members[acct] = name
        elif acct not in self._observed_members:
            self._observed_members[acct] = ""

        is_new_member = acct not in self._member_to_root
        if is_new_member:
            self._uf.find(acct)
            stem = self.normalize_stem(acct)
            root = (
                self._member_to_root.get(stem)
                if stem and stem in self._member_to_root
                else (
                    self._wid_to_root.get(acct)
                    or (self._wid_to_root.get(stem) if stem else None)
                    or ""
                )
            )
            if root:
                self._uf.union(acct, root)
            else:
                if stem and stem != acct:
                    self._uf.find(stem)
                    self._uf.union(acct, stem)
                root = self._uf.find(acct)
            self._member_to_root[acct] = root
            if stem:
                self._member_to_root.setdefault(stem, root)
            grp = self._groups.setdefault(root, IdentityGroup(canonical=root))
            grp.members.add(acct)
            if stem:
                grp.members.add(stem)
        else:
            root = self._member_to_root[acct]
            grp = self._groups.setdefault(root, IdentityGroup(canonical=root))

        if name:
            if acct not in self._display_names or not self._display_names[acct]:
                self._display_names[acct] = name
            if not grp.display_name:
                grp.display_name = name
            key_nm = name.lower()
            bucket = self._name_to_canonicals.setdefault(key_nm, [])
            if root not in bucket:
                bucket.append(root)

    def is_known_account(self, token: str) -> bool:
        acct = self.clean_account(token)
        if not acct:
            return False
        if acct in self._member_to_root or acct in self._wid_to_root:
            return True
        stem = self.normalize_stem(acct)
        if stem in self._member_to_root or stem in self._wid_to_root:
            return True
        return self.matches_account_rule(acct)

    def resolve_account_token(self, token: str) -> str | None:
        """Resolve an explicit account ID, @mention, or unique member nickname to a usable account identifier."""
        raw = (token or "").strip().lstrip("@")
        if not raw:
            return None
        if self.is_known_account(raw):
            return self.clean_account(raw)
        matches = self._name_to_canonicals.get(raw.lower())
        if matches and len(matches) == 1:
            return matches[0]
        return None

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

    @staticmethod
    def _is_safe_account_segment(acct: str) -> bool:
        return bool(
            acct
            and acct not in (".", "..")
            and "/" not in acct
            and "\\" not in acct
            and "\x00" not in acct
            and ".." not in acct
            and Path(acct).name == acct
        )

    @staticmethod
    def _decode_and_resize_avatar(src: Path | BytesIO, size: int) -> Image.Image:
        with Image.open(src) as img:
            rgba = ImageOps.exif_transpose(img).convert("RGBA")
            w, h = rgba.size
            if w != h:
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                rgba = rgba.crop((left, top, left + side, top + side))
            return rgba.resize((size, size), Image.Resampling.LANCZOS)

    def get_remote_avatar_candidates(self, account: str) -> list[str]:
        """Build ordered remote avatar IDs: explicit wids -> normalized stem -> canonical -> raw/prefixed fallbacks."""
        acct = self.clean_account(account)
        if not acct:
            return []
        stem = self.normalize_stem(acct)
        root = self.resolve_canonical(acct)
        grp = self._groups.get(root)

        ordered: list[str] = []
        seen: set[str] = set()

        def _push(val: str) -> None:
            cand = (val or "").strip()
            if not cand or cand in seen:
                return
            if any(ch in cand for ch in ("/", "\\", "\x00", "?", "#")) or ".." in cand:
                return
            seen.add(cand)
            ordered.append(cand)

        if grp and grp.wids:
            for wid in sorted(grp.wids):
                _push(wid)
        _push(stem)
        _push(root)
        _push(acct)
        if grp and grp.members:
            for member in sorted(grp.members, key=lambda m: (len(m), m)):
                _push(member)
        return ordered

    def fetch_remote_avatar_bytes(self, account: str) -> tuple[bytes, str] | None:
        """Fetch latest avatar bytes from configured remote URL template, trying candidates in order."""
        cfg = self.config_mgr.config.identity
        template = (cfg.remote_avatar_url_template or "").strip()
        if not template:
            return None
        candidates = self.get_remote_avatar_candidates(account)
        if not candidates:
            return None

        timeout = max(0.2, float(cfg.remote_avatar_timeout_seconds or 1.5))
        try:
            with httpx.Client(timeout=timeout, follow_redirects=True, trust_env=False) as client:
                for cand in candidates:
                    encoded = quote(cand, safe="")
                    try:
                        url = template.format(wid=encoded, id=encoded, account=encoded)
                    except (KeyError, ValueError, IndexError):
                        logger.warning("Invalid remote_avatar_url_template: %s", template)
                        return None
                    try:
                        resp = client.get(url)
                    except httpx.HTTPError as exc:
                        logger.debug("Remote avatar request failed for %s (%s): %s", account, cand, exc)
                        return None
                    if resp.status_code != 200 or not resp.content:
                        continue
                    try:
                        with Image.open(BytesIO(resp.content)) as img:
                            img.load()
                            fmt = (img.format or "JPEG").lower()
                    except Exception:
                        logger.debug("Remote avatar response for %s (%s) is not a valid image", account, cand)
                        continue
                    ext = ".jpg" if fmt == "jpeg" else f".{fmt}"
                    if ext not in IMAGE_EXTENSIONS:
                        ext = ".jpg"
                    return resp.content, ext
        except Exception as exc:
            logger.debug("Unexpected error fetching remote avatar for %s: %s", account, exc)
        return None

    def _persist_remote_avatar_if_changed(self, account: str, raw_bytes: bytes, ext: str) -> None:
        """Persist fetched remote avatar locally only when bytes changed, cleaning stale group variants."""
        best = self.find_best_avatar_path(account)
        if best and best.exists():
            try:
                if best.read_bytes() == raw_bytes:
                    return
            except OSError:
                pass

        target_acct = self.resolve_canonical(account) or self.clean_account(account)
        if not self._is_safe_account_segment(target_acct):
            return

        data_dir = self.config_mgr.data_dir
        avatars_dir = data_dir / "avatars"
        avatars_dir.mkdir(parents=True, exist_ok=True)
        dest = (avatars_dir / f"{target_acct}{ext}").resolve()
        dest.relative_to(avatars_dir.resolve())
        tmp = (avatars_dir / f".{target_acct}.remote.tmp").resolve()
        tmp.relative_to(avatars_dir.resolve())
        tmp.write_bytes(raw_bytes)
        tmp.replace(dest)

        group_members = set(self.get_group_members(account))
        group_members.add(target_acct)

        for existing in avatars_dir.iterdir():
            if (
                existing.is_file()
                and existing.suffix.lower() in IMAGE_EXTENSIONS
                and self.clean_account(existing.stem) in group_members
                and existing.resolve() != dest
            ):
                existing.unlink(missing_ok=True)

        meme_dir = data_dir / "meme_avatars"
        if meme_dir.exists():
            for existing in meme_dir.iterdir():
                if not existing.is_file() or existing.suffix.lower() not in IMAGE_EXTENSIONS:
                    continue
                stem = existing.stem
                if stem.lower().endswith(".meme"):
                    stem = stem[: -len(".meme")]
                if self.clean_account(stem) in group_members:
                    existing.unlink(missing_ok=True)

        self.rebuild_index()

    def load_avatar_image(
        self,
        account: str,
        size: int = 128,
        *,
        refresh_remote: bool = True,
    ) -> Image.Image | None:
        """Load latest avatar (live remote fetch if configured, else best local avatar) and resize with Lanczos."""
        if refresh_remote:
            fetched = self.fetch_remote_avatar_bytes(account)
            if fetched is not None:
                raw_bytes, ext = fetched
                if self.config_mgr.config.identity.remote_avatar_persist_local:
                    try:
                        self._persist_remote_avatar_if_changed(account, raw_bytes, ext)
                    except Exception:
                        logger.debug("Failed to persist remote avatar for %s", account, exc_info=True)
                try:
                    return self._decode_and_resize_avatar(BytesIO(raw_bytes), size)
                except Exception:
                    logger.exception("Failed to decode remote avatar for %s", account)

        path = self.find_best_avatar_path(account)
        if not path:
            return None
        try:
            return self._decode_and_resize_avatar(path, size)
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
                self._update_name_meta(folder / f"{acct}.name.json", display_name=display_name, wid=wid)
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
                self._update_name_meta(meme_dir / f"{acct}.name.json", display_name=display_name, wid=wid)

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
