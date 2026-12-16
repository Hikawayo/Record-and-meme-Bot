"""Centralized TOML configuration management with backup and hot-reload support."""

from __future__ import annotations

import logging
import shutil
import tomllib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import tomlkit
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class AppSection(BaseModel):
    data_dir: str = "data"
    db_filename: str = "bot.db"
    debug_mode: bool = True
    dry_run: bool = False
    log_level: str = "INFO"
    auto_backup_interval_hours: int = 24


class WebAdminSection(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8080
    admin_password: str = "change-me-in-data-config"
    auto_admin_on_loopback: bool = True
    allow_guest_edit_remark: bool = True
    allow_debug_quick_admin: bool = True
    session_ttl_hours: int = 72


class BridgeProtocolSection(BaseModel):
    action_field: str = "action"
    params_field: str = "params"
    echo_field: str = "echo"
    action_send_text: str = "send_text"
    action_send_image: str = "send_image"
    action_recall: str = "recall"
    need_id_field: str = "need_id"
    always_send_need_id: bool = False
    receipt_message_id_paths: list[str] = Field(
        default_factory=lambda: ["data.message_id", "message_id", "result.message_id"]
    )


class BridgeOpsEndpointsSection(BaseModel):
    status: str = "/status"
    health: str = "/health"
    reload: str = "/reload"
    reconnect: str = "/reconnect"
    restart_upstream: str = "/restart_upstream"
    restart_upstream_confirm: bool = True
    restart_upstream_exe_path: str = ""


class BridgeSection(BaseModel):
    enabled: bool = True
    ws_url: str = "ws://127.0.0.1:4090/events"
    ops_base_url: str = "http://127.0.0.1:4091"
    min_send_interval_ms: int = 6000
    reconnect_min_seconds: float = 1.0
    reconnect_max_seconds: float = 60.0
    ops_timeout_seconds: float = 8.0
    protocol: BridgeProtocolSection = Field(default_factory=BridgeProtocolSection)
    ops_endpoints: BridgeOpsEndpointsSection = Field(default_factory=BridgeOpsEndpointsSection)


class GovernanceSection(BaseModel):
    admin_accounts: list[str] = Field(default_factory=lambda: ["u004"])
    collection_group_whitelist: list[str] = Field(default_factory=list)
    dedup_window_size: int = 2000
    max_message_age_seconds: int = 180
    group_cooldown_seconds: int = 2
    quiet_hours_start: str = ""
    quiet_hours_end: str = ""
    meme_quota_limit: int = 5
    meme_quota_window_seconds: int = 300
    quota_warn_recall_seconds: int = 8


class CommandRepliesSection(BaseModel):
    record_created: str = "已记录 #{seq}{remark_hint}"
    record_duplicate: str = "该语录已记录为 #{seq}（含典量 x{hits}）{remark_hint}。"
    record_image_duplicate: str = "该图片已记录为 #{seq}（含典量 x{hits}）{remark_hint}。"
    record_image_hd: str = "检测到更清晰版本，已为 #{seq} 完成高清替换（含典量 x{hits}）{remark_hint}。"
    remark_updated: str = "已更新 #{seq} 的备注：{remark}"
    remark_cleared: str = "已清空 #{seq} 的备注。"
    query_not_found: str = "未找到与「{query}」相关的语录。"
    meme_not_found: str = "未匹配到表情模板「{word}」。"
    meme_not_found_suggest: str = "未匹配到表情模板「{word}」，你是不是想找：{suggestions}"
    random_meme_picked: str = "随机到了这个：{meme_name}"
    random_meme_no_capacity: str = "当前可用表情模板中，没有支持至少 {min_members} 人的模板（当前最高支持 {max_cap} 人）。"
    cooldown_notice: str = "操作太快啦，请稍等几秒再试。"
    quiet_hours_notice: str = ""


class CommandsSection(BaseModel):
    prefixes: list[str] = Field(default_factory=lambda: ["/"])
    record_synonyms: list[str] = Field(
        default_factory=lambda: [
            "记录这个",
            "记录这张",
            "记下这个",
            "记录此条",
            "记下这条",
            "记录一下",
            "记住这个",
        ]
    )
    pure_image_keyword: str = "纯图片"
    custom_pool_aliases: list[str] = Field(default_factory=lambda: ["随机图片", "随机照片"])
    query_aliases: list[str] = Field(default_factory=lambda: ["查询"])
    remark_aliases: list[str] = Field(default_factory=lambda: ["备注", "改备注"])
    delete_aliases: list[str] = Field(default_factory=lambda: ["删除"])
    random_aliases: list[str] = Field(default_factory=lambda: ["随机"])
    daily_quote_aliases: list[str] = Field(default_factory=lambda: ["今日一典"])
    leaderboard_aliases: list[str] = Field(default_factory=lambda: ["排行榜"])
    help_aliases: list[str] = Field(default_factory=lambda: ["help", "帮助"])
    quota_aliases: list[str] = Field(default_factory=lambda: ["查余额", "查额度", "查限额"])
    meme_list_aliases: list[str] = Field(default_factory=lambda: ["表情列表", "表情list"])
    random_meme_aliases: list[str] = Field(default_factory=lambda: ["随机表情"])
    explicit_meme_aliases: list[str] = Field(default_factory=lambda: ["表情"])
    add_collection_aliases: list[str] = Field(default_factory=lambda: ["添加合集"])
    replies: CommandRepliesSection = Field(default_factory=CommandRepliesSection)
    record_preview_enabled: bool = True
    record_preview_recall_seconds: int = 110
    leaderboard_default_limit: int = 10
    leaderboard_show_hits: bool = True
    # Weighted anti-repeat random draw settings
    random_avoid_recent_window: int = 10
    random_avoid_recent_days: float = 3.0
    random_unseen_weight: float = 4.0
    random_staleness_days: float = 7.0


class IdentityRule(BaseModel):
    name: str = "rule"
    pattern: str
    replace: str = r"\1"


class IdentitySection(BaseModel):
    normalize_lowercase: bool = True
    remote_avatar_url_template: str = ""
    remote_avatar_timeout_seconds: float = 1.5
    remote_avatar_persist_local: bool = True
    rules: list[IdentityRule] = Field(
        default_factory=lambda: [
            IdentityRule(
                name="strip_single_letter_prefix_keep_leading_zeros",
                pattern=r"^[a-z]?(\d{3,})$",
                replace=r"\1",
            ),
            IdentityRule(
                name="strip_leading_letter_before_two_letter_prefix",
                pattern=r"^[a-z]([a-z]{2}\d{3,})$",
                replace=r"\1",
            ),
            IdentityRule(
                name="keep_alnum_prefixed_id",
                pattern=r"^([a-z]{1,2}\d{3,})$",
                replace=r"\1",
            ),
        ]
    )


class MediaSection(BaseModel):
    thumbnail_max_size: int = 420
    temp_ttl_hours: int = 12
    phash_replace_threshold: int = 6
    dhash_replace_threshold: int = 6
    phash_similar_threshold: int = 10
    dhash_similar_threshold: int = 10
    hd_area_ratio: float = 1.15
    hd_size_ratio: float = 1.25
    similar_action: Literal["warn_skip", "warn_save"] = "warn_skip"
    # Outbound compression mode: "dynamic" (adaptive area + content complexity) or "fixed" (legacy WxH box)
    outbound_compress_mode: Literal["dynamic", "fixed"] = "dynamic"
    # Dynamic mode pixel area budget (simple flat memes -> min_area; dense-text/high-detail -> max_area)
    outbound_dynamic_min_area: int = 115_000
    outbound_dynamic_max_area: int = 380_000
    # Dynamic mode readability short-side floor (px) for tall/wide images, interpolated by detail_score
    outbound_dynamic_readable_min: int = 260
    outbound_dynamic_readable_max: int = 560
    # Hard safety cap on longest side in dynamic mode (px, 0 = unlimited)
    outbound_dynamic_max_long_side: int = 2200
    # Opaque static image volume optimization: auto-pick smaller of adaptive JPEG vs optimized PNG
    outbound_optimize_opaque: bool = True
    outbound_jpeg_quality: int = 84
    # Legacy fixed-box outbound image compression limits (0 = unlimited). Used when outbound_compress_mode == "fixed".
    outbound_max_width: int = 480
    outbound_max_height: int = 560
    # Exempt custom collections (e.g. /随机图片) from outbound image compression by default
    exempt_custom_collections: bool = True
    # Auto-detect and exempt static Mirage Tank (幻影坦克) images from outbound compression
    preserve_mirage_tank: bool = True


class CardRendererSection(BaseModel):
    font_path: str = ""
    min_width: int = 360
    max_width: int = 760
    image_max_width: int = 560
    image_max_height: int = 640
    animated_format: Literal["gif", "webp"] = "gif"
    max_animated_frames: int = 60
    avatar_size: int = 60


DEFAULT_CHARACTER_ALIASES: dict[str, str] = {
    # Project SEKAI (pjsk)
    "初音未来": "miku",
    "初音": "miku",
    "镜音铃": "rin",
    "镜音连": "len",
    "巡音流歌": "luka",
    "流歌": "luka",
    "星乃一歌": "ichika",
    "一歌": "ichika",
    "天马咲希": "saki",
    "咲希": "saki",
    "望月穗波": "honami",
    "穗波": "honami",
    "日野森志步": "shiho",
    "志步": "shiho",
    "花里实乃理": "minori",
    "实乃理": "minori",
    "桐谷遥": "haruka",
    "桃井爱莉": "airi",
    "爱莉": "airi",
    "日野森雫": "shizuku",
    "小豆泽心羽": "kohane",
    "心羽": "kohane",
    "白石杏": "an",
    "东云彰人": "akito",
    "彰人": "akito",
    "青柳冬弥": "touya",
    "冬弥": "touya",
    "天马司": "tsukasa",
    "凤笑梦": "emu",
    "笑梦": "emu",
    "草薙宁宁": "nene",
    "宁宁": "nene",
    "神代类": "rui",
    "宵崎奏": "kanade",
    "朝比奈真冬": "mafuyu",
    "真冬": "mafuyu",
    "东云绘名": "ena",
    "绘名": "ena",
    "晓山瑞希": "mizuki",
    "瑞希": "mizuki",
    # BanG Dream! (bandori_say)
    "凑友希那": "友希那",
    "友希那": "友希那",
    "yukina": "友希那",
    "冰川纱夜": "纱夜",
    "纱夜": "纱夜",
    "sayo": "纱夜",
    "022": "纱夜",
    "今井莉莎": "莉莎",
    "莉莎": "莉莎",
    "lisa": "莉莎",
    "宇田川亚子": "亚子",
    "亚子": "亚子",
    "ako": "亚子",
    "白金燐子": "燐子",
    "燐子": "燐子",
    "rinko": "燐子",
    "户山香澄": "香澄",
    "香澄": "香澄",
    "kasumi": "香澄",
    "花园多惠": "多惠",
    "多惠": "多惠",
    "tae": "多惠",
    "牛込里美": "里美",
    "里美": "里美",
    "rimi": "里美",
    "山吹沙绫": "沙绫",
    "沙绫": "沙绫",
    "saaya": "沙绫",
    "市谷有咲": "有咲",
    "有咲": "有咲",
    "arisa": "有咲",
    "美竹兰": "兰",
    "ran": "兰",
    "青叶摩卡": "摩卡",
    "摩卡": "摩卡",
    "moca": "摩卡",
    "上原绯玛丽": "绯玛丽",
    "绯玛丽": "绯玛丽",
    "himari": "绯玛丽",
    "宇田川巴": "巴",
    "tomoe": "巴",
    "羽泽鸫": "鸫",
    "tsugumi": "鸫",
    "丸山彩": "彩",
    "aya": "彩",
    "冰川日菜": "日菜",
    "日菜": "日菜",
    "hina": "日菜",
    "白鹭千圣": "千圣",
    "千圣": "千圣",
    "chisato": "千圣",
    "大和麻弥": "麻弥",
    "麻弥": "麻弥",
    "maya": "麻弥",
    "若宫伊芙": "伊芙",
    "伊芙": "伊芙",
    "eve": "伊芙",
    "弦卷心": "心",
    "kokoro": "心",
    "濑田薰": "薰",
    "kaoru": "薰",
    "北泽育美": "育美",
    "育美": "育美",
    "hagumi": "育美",
    "松原花音": "花音",
    "花音": "花音",
    "kanon": "花音",
    "奥泽美咲": "美咲",
    "美咲": "美咲",
    "misaki": "美咲",
    "米歇尔": "米歇尔",
    "michelle": "米歇尔",
    "仓田真白": "真白",
    "真白": "真白",
    "mashiro": "真白",
    "桐谷透子": "透子",
    "透子": "透子",
    "touko": "透子",
    "广町七深": "七深",
    "七深": "七深",
    "nanami": "七深",
    "二叶筑紫": "筑紫",
    "筑紫": "筑紫",
    "tsukushi": "筑紫",
    "八潮瑠唯": "瑠唯",
    "瑠唯": "瑠唯",
    "rui": "瑠唯",
    "和奏瑞依": "LAYER",
    "瑞依": "LAYER",
    "layer": "LAYER",
    "朝日六花": "LOCK",
    "六花": "LOCK",
    "lock": "LOCK",
    "佐藤益木": "MASKING",
    "益木": "MASKING",
    "masking": "MASKING",
    "鳰原令王那": "PAREO",
    "令王那": "PAREO",
    "pareo": "PAREO",
    "珠手知由": "CHU2",
    "chuchu": "CHU2",
    "chu2": "CHU2",
    "高松灯": "灯",
    "tomori": "灯",
    "千早爱音": "爱音",
    "爱音": "爱音",
    "anon": "爱音",
    "要乐奈": "乐奈",
    "乐奈": "乐奈",
    "rana": "乐奈",
    "长崎爽世": "爽世",
    "爽世": "爽世",
    "soyo": "爽世",
    "椎名立希": "立希",
    "立希": "立希",
    "taki": "立希",
    "丰川祥子": "祥子",
    "祥子": "祥子",
    "sakiko": "祥子",
    "oblivionis": "祥子",
    "若叶睦": "睦",
    "mutsumi": "睦",
    "mortis": "睦",
    "三角初华": "初华",
    "初华": "初华",
    "uika": "初华",
    "doloris": "初华",
    "八幡海铃": "海铃",
    "海铃": "海铃",
    "umiri": "海铃",
    "timoris": "海铃",
    "祐天寺若麦": "喵梦",
    "喵梦": "喵梦",
    "nyamu": "喵梦",
    "amoris": "喵梦",
}


class MemeEngineSection(BaseModel):
    backend: Literal["auto", "rs_http", "py_http", "inprocess"] = "auto"
    base_url: str = "http://127.0.0.1:2233"
    timeout_seconds: float = 20.0
    mock_mode: Literal["auto", "always", "never"] = "auto"
    random_avoid_recent: int = 8
    autofill_quote_text: bool = True
    disabled_memes: list[str] = Field(default_factory=list)
    preview_cache_hours: int = 168
    character_aliases: dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_CHARACTER_ALIASES))


class AppConfig(BaseModel):
    app: AppSection = Field(default_factory=AppSection)
    web_admin: WebAdminSection = Field(default_factory=WebAdminSection)
    bridge: BridgeSection = Field(default_factory=BridgeSection)
    governance: GovernanceSection = Field(default_factory=GovernanceSection)
    commands: CommandsSection = Field(default_factory=CommandsSection)
    identity: IdentitySection = Field(default_factory=IdentitySection)
    media: MediaSection = Field(default_factory=MediaSection)
    card_renderer: CardRendererSection = Field(default_factory=CardRendererSection)
    meme_engine: MemeEngineSection = Field(default_factory=MemeEngineSection)


def _deep_update_toml(doc: Any, data: dict[str, Any]) -> None:
    """Update a tomlkit document in-place while preserving existing comments."""
    for key, value in data.items():
        if isinstance(value, dict) and key in doc and isinstance(doc[key], dict):
            _deep_update_toml(doc[key], value)
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            aot = tomlkit.aot()
            for item in value:
                tbl = tomlkit.table()
                for k, v in item.items():
                    tbl[k] = v
                aot.append(tbl)
            doc[key] = aot
        elif isinstance(value, dict):
            tbl = tomlkit.table()
            _deep_update_toml(tbl, value)
            doc[key] = tbl
        else:
            doc[key] = value


class ConfigManager:
    """Manages data/config.toml loading, comment-preserving writes, backups, and hot-reload."""

    def __init__(
        self,
        project_root: Path,
        config_path: Path | None = None,
        example_path: Path | None = None,
    ) -> None:
        self.project_root = project_root.resolve()
        self.example_path = (example_path or (self.project_root / "config.example.toml")).resolve()
        self.config_path = (config_path or (self.project_root / "data" / "config.toml")).resolve()
        self._callbacks: list[Callable[[AppConfig], Any]] = []
        self._config: AppConfig = self._ensure_and_load()

    @property
    def config(self) -> AppConfig:
        return self._config

    @property
    def data_dir(self) -> Path:
        raw = Path(self._config.app.data_dir)
        if raw.is_absolute():
            return raw
        return (self.project_root / raw).resolve()

    @property
    def db_path(self) -> Path:
        return self.data_dir / self._config.app.db_filename

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def ensure_runtime_dirs(self) -> None:
        for sub in (
            "",
            "images",
            "coll_uploads",
            "avatars",
            "meme_avatars",
            "temp",
            "thumbnails",
            "meme_previews",
            "backups",
        ):
            target = self.data_dir / sub if sub else self.data_dir
            target.mkdir(parents=True, exist_ok=True)

    def _ensure_and_load(self) -> AppConfig:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            if self.example_path.exists():
                shutil.copy2(self.example_path, self.config_path)
                logger.info("Initialized %s from %s", self.config_path, self.example_path)
            else:
                default_cfg = AppConfig()
                doc = tomlkit.document()
                _deep_update_toml(doc, default_cfg.model_dump())
                self.config_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
        return self._read_disk()

    def _read_disk(self) -> AppConfig:
        raw_bytes = self.config_path.read_bytes()
        parsed = tomllib.loads(raw_bytes.decode("utf-8"))
        return AppConfig.model_validate(parsed)

    def register_reload_callback(self, cb: Callable[[AppConfig], Any]) -> None:
        self._callbacks.append(cb)

    def _notify_callbacks(self) -> None:
        for cb in self._callbacks:
            try:
                cb(self._config)
            except Exception:
                logger.exception("Error in config reload callback %s", cb)

    def reload(self) -> AppConfig:
        self._config = self._read_disk()
        self.ensure_runtime_dirs()
        self._notify_callbacks()
        return self._config

    def create_backup(self, tag: str = "manual") -> Path:
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_file = self.backup_dir / f"config_{tag}_{ts}.toml"
        shutil.copy2(self.config_path, backup_file)
        # Keep latest 20 config backups
        backups = sorted(self.backup_dir.glob("config_*.toml"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in backups[20:]:
            stale.unlink(missing_ok=True)
        return backup_file

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backup_dir.exists():
            return []
        items = []
        for path in sorted(self.backup_dir.glob("config_*.toml"), key=lambda p: p.stat().st_mtime, reverse=True):
            stat = path.stat()
            items.append(
                {
                    "filename": path.name,
                    "size": stat.st_size,
                    "modified_at": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
        return items

    def restore_backup(self, filename: str) -> AppConfig:
        safe_name = Path(filename).name
        target = self.backup_dir / safe_name
        if not target.exists() or not safe_name.startswith("config_") or not safe_name.endswith(".toml"):
            raise FileNotFoundError(f"Backup not found: {safe_name}")
        # Validate before restoring
        parsed = tomllib.loads(target.read_text(encoding="utf-8"))
        validated = AppConfig.model_validate(parsed)
        self.create_backup(tag="pre_restore")
        shutil.copy2(target, self.config_path)
        self._config = validated
        self.ensure_runtime_dirs()
        self._notify_callbacks()
        return self._config

    def update(self, new_data: dict[str, Any], *, backup: bool = True) -> AppConfig:
        merged_dict = self._config.model_dump()
        self._merge_dict(merged_dict, new_data)
        validated = AppConfig.model_validate(merged_dict)

        if backup and self.config_path.exists():
            self.create_backup(tag="auto")

        if self.config_path.exists():
            doc = tomlkit.parse(self.config_path.read_text(encoding="utf-8"))
        else:
            doc = tomlkit.document()

        _deep_update_toml(doc, validated.model_dump())
        tmp_path = self.config_path.with_suffix(".toml.tmp")
        tmp_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
        tmp_path.replace(self.config_path)

        self._config = validated
        self.ensure_runtime_dirs()
        self._notify_callbacks()
        return self._config

    @staticmethod
    def _merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> None:
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(base.get(k), dict):
                ConfigManager._merge_dict(base[k], v)
            else:
                base[k] = v
