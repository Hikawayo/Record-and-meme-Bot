import React, { useCallback, useEffect, useState } from 'react';
import {
  Archive,
  Pause,
  Play,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Trash2,
  Upload,
} from 'lucide-react';
import { apiForm, apiGet, apiJson } from '../lib/api';

interface IdentityRule {
  name: string;
  pattern: string;
  replace: string;
}

interface ConfigData {
  app: { debug_mode: boolean; dry_run: boolean; log_level: string };
  web_admin: {
    host: string;
    port: number;
    auto_admin_on_loopback: boolean;
    allow_guest_edit_remark?: boolean;
    allow_debug_quick_admin: boolean;
  };
  bridge: {
    enabled: boolean;
    ws_url: string;
    ops_base_url: string;
    min_send_interval_ms: number;
    ops_endpoints: {
      restart_upstream_confirm: boolean;
      restart_upstream_exe_path: string;
    };
  };
  governance: {
    admin_accounts: string[];
    collection_group_whitelist: string[];
    max_message_age_seconds: number;
    group_cooldown_seconds: number;
    quiet_hours_start: string;
    quiet_hours_end: string;
    meme_quota_limit: number;
    meme_quota_window_seconds: number;
    quota_warn_recall_seconds: number;
  };
  commands: {
    prefixes: string[];
    record_synonyms: string[];
    pure_image_keyword: string;
    custom_pool_aliases: string[];
    query_aliases?: string[];
    remark_aliases?: string[];
    delete_aliases?: string[];
    random_aliases?: string[];
    daily_quote_aliases?: string[];
    leaderboard_aliases?: string[];
    help_aliases?: string[];
    quota_aliases?: string[];
    meme_list_aliases?: string[];
    random_meme_aliases?: string[];
    explicit_meme_aliases?: string[];
    add_collection_aliases?: string[];
    replies?: {
      record_created: string;
      record_duplicate: string;
      record_image_duplicate: string;
      record_image_hd: string;
      remark_updated: string;
      remark_cleared: string;
      query_not_found: string;
      meme_not_found: string;
      meme_not_found_suggest: string;
      random_meme_picked: string;
      random_meme_no_capacity: string;
      cooldown_notice: string;
      quiet_hours_notice: string;
    };
    record_preview_enabled?: boolean;
    record_preview_recall_seconds?: number;
    leaderboard_default_limit: number;
    leaderboard_show_hits: boolean;
    random_avoid_recent_days?: number;
  };
  identity: {
    normalize_lowercase: boolean;
    remote_avatar_url_template: string;
    remote_avatar_timeout_seconds: number;
    remote_avatar_persist_local: boolean;
    rules: IdentityRule[];
  };
  media: {
    phash_replace_threshold: number;
    dhash_replace_threshold: number;
    phash_similar_threshold: number;
    dhash_similar_threshold: number;
    similar_action: 'warn_skip' | 'warn_save';
    outbound_compress_mode?: 'dynamic' | 'fixed';
    outbound_dynamic_min_area?: number;
    outbound_dynamic_max_area?: number;
    outbound_dynamic_readable_min?: number;
    outbound_dynamic_readable_max?: number;
    outbound_dynamic_max_long_side?: number;
    outbound_optimize_opaque?: boolean;
    outbound_jpeg_quality?: number;
    outbound_max_width: number;
    outbound_max_height: number;
    exempt_custom_collections: boolean;
    preserve_mirage_tank?: boolean;
  };
  card_renderer: {
    image_max_width: number;
    image_max_height: number;
    animated_format: 'gif' | 'webp';
    max_animated_frames: number;
  };
  meme_engine: {
    backend: 'auto' | 'rs_http' | 'py_http' | 'inprocess';
    base_url: string;
    mock_mode: 'auto' | 'always' | 'never';
    random_avoid_recent: number;
    autofill_quote_text: boolean;
    character_aliases?: Record<string, string>;
  };
}

interface NumberInputProps {
  value: number;
  min?: number;
  max?: number;
  fallback: number;
  onCommit: (next: number) => void;
}

const NumberInput: React.FC<NumberInputProps> = ({ value, min = 0, max = 999999, fallback, onCommit }) => {
  const [draft, setDraft] = useState<string>(String(value));

  useEffect(() => {
    setDraft(String(value));
  }, [value]);

  const commit = (raw: string) => {
    const trimmed = raw.trim();
    if (trimmed === '') {
      setDraft(String(fallback));
      onCommit(fallback);
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isFinite(parsed)) {
      setDraft(String(value));
      return;
    }
    const clamped = Math.min(max, Math.max(min, Math.round(parsed)));
    setDraft(String(clamped));
    onCommit(clamped);
  };

  return (
    <input
      className="c-input tabular"
      type="text"
      inputMode="numeric"
      value={draft}
      onChange={(e) => {
        const v = e.target.value.replace(/[^\d]/g, '');
        setDraft(v);
        if (v !== '') {
          const parsed = Number(v);
          if (Number.isFinite(parsed)) {
            onCommit(parsed);
          }
        }
      }}
      onBlur={() => commit(draft)}
    />
  );
};

interface BackupEntry {
  filename: string;
  size: number;
  modified_at: string;
}

interface MemberGroup {
  canonical: string;
  members: string[];
  display_name: string;
  wids: string[];
  has_avatar: boolean;
  avatar_width: number;
  avatar_height: number;
}

interface SettingsTabProps {
  onToast: (msg: string) => void;
  onConfigChanged: () => Promise<void>;
}

const splitCsv = (s: string) =>
  s
    .split(/[,，|｜\n]/)
    .map((x) => x.trim())
    .filter(Boolean);

const PipeListInput: React.FC<{
  value: string[];
  placeholder?: string;
  onCommit: (next: string[]) => void;
}> = ({ value, placeholder, onCommit }) => {
  const joined = value.join(' | ');
  const [draft, setDraft] = useState(joined);

  useEffect(() => {
    setDraft((prev) => {
      const prevNorm = splitCsv(prev).join(' | ');
      return prevNorm === joined ? prev : joined;
    });
  }, [joined]);

  return (
    <input
      className="c-input"
      value={draft}
      placeholder={placeholder}
      onChange={(e) => {
        const raw = e.target.value;
        setDraft(raw);
        onCommit(splitCsv(raw));
      }}
      onBlur={() => {
        const parsed = splitCsv(draft);
        setDraft(parsed.join(' | '));
        onCommit(parsed);
      }}
    />
  );
};

export const SettingsTab: React.FC<SettingsTabProps> = ({ onToast, onConfigChanged }) => {
  const [cfg, setCfg] = useState<ConfigData | null>(null);
  const [backups, setBackups] = useState<BackupEntry[]>([]);
  const [paused, setPaused] = useState(false);
  const [members, setMembers] = useState<MemberGroup[]>([]);
  const [saving, setSaving] = useState(false);

  // Avatar upload form
  const [avAccount, setAvAccount] = useState('');
  const [avName, setAvName] = useState('');
  const [avWid, setAvWid] = useState('');
  const [avTarget, setAvTarget] = useState<'avatars' | 'meme_avatars'>('avatars');
  const [avFile, setAvFile] = useState<File | null>(null);
  const [avatarSalt, setAvatarSalt] = useState(0);

  const loadSettings = useCallback(async () => {
    try {
      const res = await apiGet<{
        config: ConfigData;
        backups: BackupEntry[];
        paused: boolean;
        members: MemberGroup[];
      }>('/api/settings');
      setCfg(res.config);
      setBackups(res.backups);
      setPaused(res.paused);
      setMembers(res.members);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载设置失败');
    }
  }, [onToast]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  const handleSave = async () => {
    if (!cfg) return;
    setSaving(true);
    try {
      const res = await apiJson<{ config: ConfigData; backups: BackupEntry[] }>('/api/settings', 'PUT', {
        config: cfg,
      });
      setCfg(res.config);
      setBackups(res.backups);
      await onConfigChanged();
      onToast('配置已保存并热重载（已自动备份上一版）');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '保存配置失败');
    } finally {
      setSaving(false);
    }
  };

  const handleTogglePause = async () => {
    try {
      const res = await apiJson<{ paused: boolean }>('/api/settings/service/pause', 'POST', {
        paused: !paused,
      });
      setPaused(res.paused);
      onToast(res.paused ? '已暂停消息处理' : '已恢复消息处理');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '切换失败');
    }
  };

  const handleHotReload = async () => {
    try {
      await apiJson('/api/settings/reload', 'POST');
      await loadSettings();
      await onConfigChanged();
      onToast('已从磁盘热重载 data/config.toml');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '热重载失败');
    }
  };

  const handleManualBackup = async () => {
    try {
      const res = await apiJson<{ filename: string; backups: BackupEntry[] }>('/api/settings/backup', 'POST');
      setBackups(res.backups);
      onToast(`已创建配置备份：${res.filename}`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '备份失败');
    }
  };

  const handleRestore = async (filename: string) => {
    if (!window.confirm(`确认恢复配置备份 ${filename}？`)) return;
    try {
      const res = await apiJson<{ config: ConfigData; backups: BackupEntry[] }>('/api/settings/restore', 'POST', {
        filename,
      });
      setCfg(res.config);
      setBackups(res.backups);
      await onConfigChanged();
      onToast(`已恢复配置 ${filename}`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '恢复失败');
    }
  };

  const handleUploadAvatar = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!avAccount.trim() || !avFile) {
      onToast('请填写账号并选择头像图片');
      return;
    }
    const form = new FormData();
    form.append('account', avAccount.trim());
    form.append('display_name', avName.trim());
    form.append('wid', avWid.trim());
    form.append('target', avTarget);
    form.append('file', avFile);
    try {
      const res = await apiForm<{ members: MemberGroup[] }>('/api/settings/avatars', form);
      setMembers(res.members);
      setAvAccount('');
      setAvName('');
      setAvWid('');
      setAvFile(null);
      setAvatarSalt((s) => s + 1);
      onToast('本地头像已绑定并刷新等价组索引');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '头像上传失败');
    }
  };

  if (!cfg) {
    return <div className="c-card">正在读取配置…</div>;
  }

  return (
    <div className="a2ui-col" style={{ gap: 18 }}>
      {/* Service Control Bar */}
      <div className="c-section">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <button type="button" className="c-btn-cta" onClick={() => void handleSave()} disabled={saving}>
            <Save size={15} />
            <span>保存并热重载</span>
          </button>
          <button type="button" className="c-btn-chip" onClick={() => void handleHotReload()}>
            <RefreshCw size={14} />
            <span>从磁盘重载</span>
          </button>
          <button
            type="button"
            className={`c-btn-chip ${paused ? 'active' : ''}`}
            onClick={() => void handleTogglePause()}
          >
            {paused ? <Play size={14} /> : <Pause size={14} />}
            <span>{paused ? '恢复处理' : '暂停处理'}</span>
          </button>
          <button type="button" className="c-btn-chip" onClick={() => void handleManualBackup()}>
            <Archive size={14} />
            <span>立即备份</span>
          </button>
          <div className="spacer" />
          <button
            type="button"
            className="c-btn-chip"
            onClick={async () => {
              await apiJson('/api/settings/service/restart-bridge', 'POST');
              onToast('已重启本地 Bridge 客户端连接');
            }}
          >
            <RotateCcw size={14} />
            <span>重启 WS 客户端</span>
          </button>
        </div>
      </div>

      {/* Business Config Sections (NO legacy polling interval!) */}
      <div className="a2ui-row">
        <div className="c-card a2ui-col">
          <strong style={{ color: 'var(--ink-deep)' }}>运行与 Chat Bridge</strong>

          <div style={{ display: 'flex', gap: 18, flexWrap: 'wrap' }}>
            <label className="a2ui-checkbox">
              <input
                type="checkbox"
                checked={cfg.app.debug_mode}
                onChange={(e) => setCfg({ ...cfg, app: { ...cfg.app, debug_mode: e.target.checked } })}
              />
              <span>调试模式（模拟群聊）</span>
            </label>
            <label className="a2ui-checkbox">
              <input
                type="checkbox"
                checked={cfg.app.dry_run}
                onChange={(e) => setCfg({ ...cfg, app: { ...cfg.app, dry_run: e.target.checked } })}
              />
              <span>干跑模式 (Dry-Run)</span>
            </label>
            <label className="a2ui-checkbox">
              <input
                type="checkbox"
                checked={cfg.bridge.enabled}
                onChange={(e) => setCfg({ ...cfg, bridge: { ...cfg.bridge, enabled: e.target.checked } })}
              />
              <span>启用 Bridge WS</span>
            </label>
            <label className="a2ui-checkbox">
              <input
                type="checkbox"
                checked={cfg.web_admin?.auto_admin_on_loopback ?? true}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    web_admin: { ...cfg.web_admin, auto_admin_on_loopback: e.target.checked },
                  })
                }
              />
              <span>本机 127.0.0.1 自动管理员</span>
            </label>
            <label className="a2ui-checkbox">
              <input
                type="checkbox"
                checked={cfg.web_admin?.allow_guest_edit_remark ?? true}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    web_admin: { ...cfg.web_admin, allow_guest_edit_remark: e.target.checked },
                  })
                }
              />
              <span>允许访客编辑语录备注</span>
            </label>
          </div>

          <div>
            <label className="c-label">Bridge WS 地址</label>
            <input
              className="c-input"
              value={cfg.bridge.ws_url}
              onChange={(e) => setCfg({ ...cfg, bridge: { ...cfg.bridge, ws_url: e.target.value } })}
            />
          </div>
          <div>
            <label className="c-label">Bridge HTTP 运维根地址</label>
            <input
              className="c-input"
              value={cfg.bridge.ops_base_url}
              onChange={(e) => setCfg({ ...cfg, bridge: { ...cfg.bridge, ops_base_url: e.target.value } })}
            />
          </div>
          <div>
            <label className="c-label">全局最小发送间隔 (ms)</label>
            <input
              className="c-input tabular"
              type="number"
              min={0}
              value={cfg.bridge.min_send_interval_ms}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  bridge: { ...cfg.bridge, min_send_interval_ms: Number(e.target.value) || 0 },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">重启上游可选程序路径（Bridge 未预配时填写）</label>
            <input
              className="c-input"
              value={cfg.bridge.ops_endpoints?.restart_upstream_exe_path || ''}
              placeholder="留空则使用 Bridge 默认配置"
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  bridge: {
                    ...cfg.bridge,
                    ops_endpoints: {
                      ...cfg.bridge.ops_endpoints,
                      restart_upstream_exe_path: e.target.value,
                    },
                  },
                })
              }
            />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '0.9fr 1.3fr', gap: 10 }}>
            <div>
              <label className="c-label">表情引擎后端</label>
              <select
                className="c-select"
                value={cfg.meme_engine.backend || 'auto'}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    meme_engine: {
                      ...cfg.meme_engine,
                      backend: e.target.value as 'auto' | 'rs_http' | 'py_http' | 'inprocess',
                    },
                  })
                }
              >
                <option value="auto">auto（自动识别）</option>
                <option value="rs_http">rs_http（Rust 2233）</option>
                <option value="py_http">py_http（Python 2233）</option>
                <option value="inprocess">inprocess（进程内）</option>
              </select>
            </div>
            <div>
              <label className="c-label">表情引擎地址 (meme-generator-rs)</label>
              <input
                className="c-input"
                value={cfg.meme_engine.base_url}
                onChange={(e) => setCfg({ ...cfg, meme_engine: { ...cfg.meme_engine, base_url: e.target.value } })}
              />
            </div>
          </div>
          <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
            <div style={{ flex: 1 }}>
              <label className="c-label">离线 Mock 策略</label>
              <select
                className="c-select"
                value={cfg.meme_engine.mock_mode}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    meme_engine: { ...cfg.meme_engine, mock_mode: e.target.value as 'auto' | 'always' | 'never' },
                  })
                }
              >
                <option value="auto">auto（断连自动降级）</option>
                <option value="always">always（仅本地 Mock）</option>
                <option value="never">never（仅真实引擎）</option>
              </select>
            </div>
            <label className="a2ui-checkbox" style={{ paddingTop: 18 }}>
              <input
                type="checkbox"
                checked={cfg.meme_engine.autofill_quote_text}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    meme_engine: { ...cfg.meme_engine, autofill_quote_text: e.target.checked },
                  })
                }
              />
              <span>缺台词自动补语录</span>
            </label>
          </div>

          <div>
            <label className="c-label">角色别名映射（每行一条 别名=角色名，免写 character=，如 初音未来=miku / 022=纱夜）</label>
            <textarea
              className="c-input"
              rows={4}
              style={{ fontFamily: 'monospace', fontSize: 12, resize: 'vertical' }}
              value={Object.entries(cfg.meme_engine.character_aliases ?? {})
                .map(([k, v]) => `${k}=${v}`)
                .join('\n')}
              onChange={(e) => {
                const next: Record<string, string> = {};
                for (const line of e.target.value.split('\n')) {
                  const idx = line.indexOf('=');
                  if (idx <= 0) continue;
                  const k = line.slice(0, idx).trim();
                  const v = line.slice(idx + 1).trim();
                  if (k && v) next[k] = v;
                }
                setCfg({
                  ...cfg,
                  meme_engine: { ...cfg.meme_engine, character_aliases: next },
                });
              }}
            />
          </div>

          <hr className="a2ui-divider" />
          <strong style={{ color: 'var(--ink-deep)' }}>出口整图压缩与动图设置（作用于语录卡与表情包，帮助卡恒豁免）</strong>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <div>
              <label className="c-label">压缩模式</label>
              <select
                className="c-input"
                value={cfg.media?.outbound_compress_mode ?? 'dynamic'}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    media: { ...cfg.media, outbound_compress_mode: e.target.value as 'dynamic' | 'fixed' },
                  })
                }
              >
                <option value="dynamic">动态自适应（按清晰度与文字密度，推荐）</option>
                <option value="fixed">固定宽高框（传统模式）</option>
              </select>
            </div>
            <div>
              <label className="c-label">非透明静态图 JPEG 质量 (50~98)</label>
              <NumberInput
                value={cfg.media?.outbound_jpeg_quality ?? 84}
                min={50}
                max={98}
                fallback={84}
                onCommit={(val) =>
                  setCfg({
                    ...cfg,
                    media: { ...cfg.media, outbound_jpeg_quality: val },
                  })
                }
              />
            </div>
          </div>
          {(cfg.media?.outbound_compress_mode ?? 'dynamic') === 'dynamic' ? (
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <div>
                <label className="c-label">长图保底阅读短边上限 (px)</label>
                <NumberInput
                  value={cfg.media?.outbound_dynamic_readable_max ?? 560}
                  min={260}
                  max={1200}
                  fallback={560}
                  onCommit={(val) =>
                    setCfg({
                      ...cfg,
                      media: { ...cfg.media, outbound_dynamic_readable_max: val },
                    })
                  }
                />
              </div>
              <div>
                <label className="c-label">单边安全上限 (px，0=不限)</label>
                <NumberInput
                  value={cfg.media?.outbound_dynamic_max_long_side ?? 2200}
                  min={0}
                  max={6000}
                  fallback={2200}
                  onCommit={(val) =>
                    setCfg({
                      ...cfg,
                      media: { ...cfg.media, outbound_dynamic_max_long_side: val },
                    })
                  }
                />
              </div>
            </div>
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
              <div>
                <label className="c-label">出口整图最大宽度 (px，0=不限)</label>
                <NumberInput
                  value={cfg.media?.outbound_max_width ?? 480}
                  min={0}
                  max={2000}
                  fallback={480}
                  onCommit={(val) =>
                    setCfg({
                      ...cfg,
                      media: { ...cfg.media, outbound_max_width: val },
                    })
                  }
                />
              </div>
              <div>
                <label className="c-label">出口整图最大高度 (px，0=不限)</label>
                <NumberInput
                  value={cfg.media?.outbound_max_height ?? 560}
                  min={0}
                  max={2000}
                  fallback={560}
                  onCommit={(val) =>
                    setCfg({
                      ...cfg,
                      media: { ...cfg.media, outbound_max_height: val },
                    })
                  }
                />
              </div>
            </div>
          )}
          <label className="a2ui-checkbox">
            <input
              type="checkbox"
              checked={cfg.media?.outbound_optimize_opaque ?? true}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  media: { ...cfg.media, outbound_optimize_opaque: e.target.checked },
                })
              }
            />
            <span>非透明静态图自动体积优化（JPEG 与 PNG 择小输出，防反向膨胀）</span>
          </label>
          <label className="a2ui-checkbox">
            <input
              type="checkbox"
              checked={cfg.media?.exempt_custom_collections ?? true}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  media: { ...cfg.media, exempt_custom_collections: e.target.checked },
                })
              }
            />
            <span>自定义合集图片豁免压缩（保留原分辨率发送）</span>
          </label>
          <label className="a2ui-checkbox">
            <input
              type="checkbox"
              checked={cfg.media?.preserve_mirage_tank ?? true}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  media: { ...cfg.media, preserve_mirage_tank: e.target.checked },
                })
              }
            />
            <span>自动识别静态幻影坦克并豁免压缩（保留点开前后双图效果）</span>
          </label>
          <div>
            <label className="c-label">随机抽取按天防重冷却（天，0=不按天过滤；作用于语录/查询/合集/表情/自动补语录）</label>
            <NumberInput
              value={cfg.commands?.random_avoid_recent_days ?? 3}
              min={0}
              max={365}
              fallback={3}
              onCommit={(val) =>
                setCfg({
                  ...cfg,
                  commands: { ...cfg.commands, random_avoid_recent_days: val },
                })
              }
            />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <div>
              <label className="c-label">动图输出格式</label>
              <select
                className="c-select"
                value={cfg.card_renderer?.animated_format ?? 'gif'}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    card_renderer: {
                      ...cfg.card_renderer,
                      animated_format: e.target.value as 'gif' | 'webp',
                    },
                  })
                }
              >
                <option value="gif">GIF（逐帧保色抖动，高兼容）</option>
                <option value="webp">WebP（24位真彩无偏色）</option>
              </select>
            </div>
            <div>
              <label className="c-label">动图最大帧数</label>
              <NumberInput
                value={cfg.card_renderer?.max_animated_frames ?? 60}
                min={10}
                max={150}
                fallback={60}
                onCommit={(val) =>
                  setCfg({
                    ...cfg,
                    card_renderer: { ...cfg.card_renderer, max_animated_frames: val },
                  })
                }
              />
            </div>
          </div>
        </div>

        <div className="c-card a2ui-col">
          <strong style={{ color: 'var(--ink-deep)' }}>权限治理与指令配置</strong>

          <div>
            <label className="c-label">管理员账号白名单（逗号分隔）</label>
            <input
              className="c-input"
              value={cfg.governance.admin_accounts.join(', ')}
              onChange={(e) =>
                setCfg({ ...cfg, governance: { ...cfg.governance, admin_accounts: splitCsv(e.target.value) } })
              }
            />
          </div>
          <div>
            <label className="c-label">合集群白名单（留空不限制）</label>
            <input
              className="c-input"
              value={cfg.governance.collection_group_whitelist.join(', ')}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  governance: { ...cfg.governance, collection_group_whitelist: splitCsv(e.target.value) },
                })
              }
            />
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10 }}>
            <div>
              <label className="c-label">表情窗口限额</label>
              <input
                className="c-input tabular"
                type="number"
                value={cfg.governance.meme_quota_limit}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    governance: { ...cfg.governance, meme_quota_limit: Number(e.target.value) || 1 },
                  })
                }
              />
            </div>
            <div>
              <label className="c-label">窗口秒数</label>
              <input
                className="c-input tabular"
                type="number"
                value={cfg.governance.meme_quota_window_seconds}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    governance: { ...cfg.governance, meme_quota_window_seconds: Number(e.target.value) || 60 },
                  })
                }
              />
            </div>
            <div>
              <label className="c-label">超额撤回(秒)</label>
              <input
                className="c-input tabular"
                type="number"
                value={cfg.governance.quota_warn_recall_seconds}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    governance: { ...cfg.governance, quota_warn_recall_seconds: Number(e.target.value) || 0 },
                  })
                }
              />
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
            <div>
              <label className="c-label">静默开始 (HH:MM)</label>
              <input
                className="c-input"
                placeholder="例如 23:30"
                value={cfg.governance.quiet_hours_start}
                onChange={(e) =>
                  setCfg({ ...cfg, governance: { ...cfg.governance, quiet_hours_start: e.target.value } })
                }
              />
            </div>
            <div>
              <label className="c-label">静默结束 (HH:MM)</label>
              <input
                className="c-input"
                placeholder="例如 07:30"
                value={cfg.governance.quiet_hours_end}
                onChange={(e) =>
                  setCfg({ ...cfg, governance: { ...cfg.governance, quiet_hours_end: e.target.value } })
                }
              />
            </div>
          </div>

          <div>
            <label className="c-label">自定义合集随机池触发别名（用 | 隔开，硬隔离 custom 池）</label>
            <PipeListInput
              value={cfg.commands.custom_pool_aliases}
              placeholder="例如 随机图片 | 随机照片"
              onCommit={(next) =>
                setCfg({ ...cfg, commands: { ...cfg.commands, custom_pool_aliases: next } })
              }
            />
          </div>

          <div>
            <label className="c-label">引用记录触发同义词（用 | 隔开）</label>
            <PipeListInput
              value={cfg.commands.record_synonyms}
              placeholder="例如 记录这个 | 记下这个 | 记录一下"
              onCommit={(next) =>
                setCfg({ ...cfg, commands: { ...cfg.commands, record_synonyms: next } })
              }
            />
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10, alignItems: 'center' }}>
            <label className="a2ui-checkbox" style={{ paddingTop: 18 }}>
              <input
                type="checkbox"
                checked={cfg.commands.record_preview_enabled ?? true}
                onChange={(e) =>
                  setCfg({
                    ...cfg,
                    commands: { ...cfg.commands, record_preview_enabled: e.target.checked },
                  })
                }
              />
              <span>记录成功后自动发预览图</span>
            </label>
            <div>
              <label className="c-label">预览图自动撤回(秒，0=不撤回)</label>
              <NumberInput
                value={cfg.commands.record_preview_recall_seconds ?? 110}
                min={0}
                max={300}
                fallback={110}
                onCommit={(val) =>
                  setCfg({
                    ...cfg,
                    commands: { ...cfg.commands, record_preview_recall_seconds: val },
                  })
                }
              />
            </div>
          </div>
        </div>
      </div>

      {/* Configurable Command Aliases & Randomized Reply Templates */}
      <div className="c-card a2ui-col">
        <strong style={{ color: 'var(--ink-deep)' }}>指令触发词与随机回复话术配置（多条用 | 隔开）</strong>
        <p className="muted" style={{ margin: '2px 0 8px', fontSize: 12 }}>
          触发词和回复语句均支持使用 <code>|</code> 隔开多个候选项；回复语句每次触发时将随机抽取一条发送。
        </p>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          <div>
            <label className="c-label">指令前缀（用 | 隔开）</label>
            <PipeListInput
              value={cfg.commands.prefixes}
              placeholder="/"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, prefixes: next } })}
            />
          </div>
          <div>
            <label className="c-label">备注修改指令（支持 /备注 序号 关键词）</label>
            <PipeListInput
              value={cfg.commands.remark_aliases ?? ['备注', '改备注']}
              placeholder="备注 | 改备注"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, remark_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">查询指令</label>
            <PipeListInput
              value={cfg.commands.query_aliases ?? ['查询']}
              placeholder="查询"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, query_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">随机语录指令</label>
            <PipeListInput
              value={cfg.commands.random_aliases ?? ['随机']}
              placeholder="随机"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, random_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">随机表情指令</label>
            <PipeListInput
              value={cfg.commands.random_meme_aliases ?? ['随机表情']}
              placeholder="随机表情"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, random_meme_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">显式表情指令</label>
            <PipeListInput
              value={cfg.commands.explicit_meme_aliases ?? ['表情']}
              placeholder="表情"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, explicit_meme_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">添加合集指令</label>
            <PipeListInput
              value={cfg.commands.add_collection_aliases ?? ['添加合集']}
              placeholder="添加合集"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, add_collection_aliases: next } })}
            />
          </div>
          <div>
            <label className="c-label">帮助指令</label>
            <PipeListInput
              value={cfg.commands.help_aliases ?? ['help', '帮助']}
              placeholder="help | 帮助"
              onCommit={(next) => setCfg({ ...cfg, commands: { ...cfg.commands, help_aliases: next } })}
            />
          </div>
        </div>

        <hr className="a2ui-divider" />
        <strong style={{ color: 'var(--ink-deep)', fontSize: 13 }}>回复话术模板（支持用 | 隔开随机回复）</strong>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
          <div>
            <label className="c-label">记录成功（可用 {'{seq}'} {'{remark_hint}'}）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.record_created ?? '已记录 #{seq}{remark_hint}'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), record_created: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">重复文字语录（可用 {'{seq}'} {'{hits}'} {'{remark_hint}'}）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.record_duplicate ?? '该语录已记录为 #{seq}（含典量 x{hits}）{remark_hint}。'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), record_duplicate: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">更新备注成功（可用 {'{seq}'} {'{remark}'}）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.remark_updated ?? '已更新 #{seq} 的备注：{remark}'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), remark_updated: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">查询未命中（可用 {'{query}'}）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.query_not_found ?? '未找到与「{query}」相关的语录。'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), query_not_found: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">表情未命中推荐（可用 {'{word}'} {'{suggestions}'}）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.meme_not_found_suggest ?? '未匹配到表情模板「{word}」，你是不是想找：{suggestions}'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), meme_not_found_suggest: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">随机表情提示（可用 {'{meme_name}'}，留空则不发文字）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.random_meme_picked ?? '随机到了这个：{meme_name}'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), random_meme_picked: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">冷却中提示（留空则静默）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.cooldown_notice ?? '操作太快啦，请稍等几秒再试。'}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), cooldown_notice: e.target.value },
                  },
                })
              }
            />
          </div>
          <div>
            <label className="c-label">静默时段提示（留空则静默）</label>
            <input
              className="c-input"
              value={cfg.commands.replies?.quiet_hours_notice ?? ''}
              placeholder="留空则静默，例如：当前处于静默时段，暂不响应指令。"
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  commands: {
                    ...cfg.commands,
                    replies: { ...(cfg.commands.replies as NonNullable<ConfigData['commands']['replies']>), quiet_hours_notice: e.target.value },
                  },
                })
              }
            />
          </div>
        </div>
      </div>

      {/* Configurable Identity Regex Pipeline & Remote Avatar */}
      <div className="c-card a2ui-col">
        <strong style={{ color: 'var(--ink-deep)' }}>远端实时头像拉取（留空则仅使用本地头像）</strong>
        <div style={{ display: 'grid', gridTemplateColumns: '2fr 0.7fr auto', gap: 10, alignItems: 'end' }}>
          <div className="field-group">
            <label>URL 模板（支持 {'{wid}'} 占位符）</label>
            <input
              className="c-input"
              value={cfg.identity.remote_avatar_url_template || ''}
              placeholder="例如 http://127.0.0.1:9000/avatar/{wid}/0"
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  identity: { ...cfg.identity, remote_avatar_url_template: e.target.value },
                })
              }
            />
          </div>
          <div className="field-group">
            <label>超时（秒）</label>
            <input
              className="c-input"
              type="number"
              step="0.1"
              min="0.2"
              value={cfg.identity.remote_avatar_timeout_seconds ?? 1.5}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  identity: { ...cfg.identity, remote_avatar_timeout_seconds: Number(e.target.value) || 1.5 },
                })
              }
            />
          </div>
          <label className="c-check" style={{ paddingBottom: 8 }}>
            <input
              type="checkbox"
              checked={cfg.identity.remote_avatar_persist_local ?? true}
              onChange={(e) =>
                setCfg({
                  ...cfg,
                  identity: { ...cfg.identity, remote_avatar_persist_local: e.target.checked },
                })
              }
            />
            <span>同步落盘本地兜底</span>
          </label>
        </div>

        <div className="toolbar" style={{ marginBottom: 0, marginTop: 6 }}>
          <strong style={{ color: 'var(--ink-deep)' }}>账号归一化正则管线 (identity.rules)</strong>
          <div className="spacer" />
          <button
            type="button"
            className="c-btn-chip"
            onClick={() =>
              setCfg({
                ...cfg,
                identity: {
                  ...cfg.identity,
                  rules: [...cfg.identity.rules, { name: 'custom_rule', pattern: '^([a-z0-9]+)$', replace: '\\1' }],
                },
              })
            }
          >
            <Plus size={14} />
            <span>新增规则</span>
          </button>
        </div>

        {cfg.identity.rules.map((rule, idx) => (
          <div key={idx} style={{ display: 'grid', gridTemplateColumns: '1fr 1.6fr 0.7fr auto', gap: 8 }}>
            <input
              className="c-input"
              value={rule.name}
              placeholder="规则名"
              onChange={(e) => {
                const next = [...cfg.identity.rules];
                next[idx] = { ...rule, name: e.target.value };
                setCfg({ ...cfg, identity: { ...cfg.identity, rules: next } });
              }}
            />
            <input
              className="c-input"
              value={rule.pattern}
              placeholder="正则表达式"
              onChange={(e) => {
                const next = [...cfg.identity.rules];
                next[idx] = { ...rule, pattern: e.target.value };
                setCfg({ ...cfg, identity: { ...cfg.identity, rules: next } });
              }}
            />
            <input
              className="c-input"
              value={rule.replace}
              placeholder="替换模板"
              onChange={(e) => {
                const next = [...cfg.identity.rules];
                next[idx] = { ...rule, replace: e.target.value };
                setCfg({ ...cfg, identity: { ...cfg.identity, rules: next } });
              }}
            />
            <button
              type="button"
              className="c-btn-chip danger"
              onClick={() => {
                const next = cfg.identity.rules.filter((_, i) => i !== idx);
                setCfg({ ...cfg, identity: { ...cfg.identity, rules: next } });
              }}
            >
              <Trash2 size={14} />
            </button>
          </div>
        ))}
      </div>

      {/* Local Member Avatar Binding & Config Backups */}
      <div className="a2ui-row">
        <div className="c-card a2ui-col">
          <strong style={{ color: 'var(--ink-deep)' }}>成员本地头像上传与等价组管理</strong>

          <form onSubmit={(e) => void handleUploadAvatar(e)} className="c-section a2ui-col" style={{ gap: 10 }}>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <input
                className="c-input"
                value={avAccount}
                placeholder="账号（如 u001）"
                onChange={(e) => setAvAccount(e.target.value)}
              />
              <input
                className="c-input"
                value={avName}
                placeholder="显示名（可选）"
                onChange={(e) => setAvName(e.target.value)}
              />
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <input
                className="c-input"
                value={avWid}
                placeholder="关联 wid（可选，同 wid 自动归并）"
                onChange={(e) => setAvWid(e.target.value)}
              />
              <select
                className="c-select"
                value={avTarget}
                onChange={(e) => setAvTarget(e.target.value as 'avatars' | 'meme_avatars')}
              >
                <option value="avatars">存入 data/avatars/</option>
                <option value="meme_avatars">存入 data/meme_avatars/</option>
              </select>
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <input
                type="file"
                accept="image/*"
                className="c-input"
                onChange={(e) => setAvFile(e.target.files?.[0] || null)}
              />
              <button type="submit" className="c-btn-cta">
                <Upload size={14} />
                <span>上传绑定</span>
              </button>
            </div>
          </form>

          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(190px, 1fr))', gap: 10 }}>
            {members.map((m) => (
              <div key={m.canonical} className="c-slot" style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
                {m.has_avatar ? (
                  <img
                    src={`/api/media/avatar/${encodeURIComponent(m.canonical)}?v=${avatarSalt}`}
                    alt={m.canonical}
                    style={{ width: 42, height: 42, borderRadius: 10, objectFit: 'cover', flexShrink: 0 }}
                  />
                ) : (
                  <div
                    style={{
                      width: 42,
                      height: 42,
                      borderRadius: 10,
                      background: 'var(--brand)',
                      color: '#fff',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      fontWeight: 700,
                      flexShrink: 0,
                    }}
                  >
                    {m.display_name.slice(0, 1).toUpperCase()}
                  </div>
                )}
                <div style={{ minWidth: 0, fontSize: 13 }}>
                  <div style={{ fontWeight: 700, color: 'var(--ink-deep)', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                    {m.display_name}
                  </div>
                  <div className="tabular" style={{ fontSize: 12, color: 'var(--ink-muted)' }}>
                    {m.members.join(' / ')}
                  </div>
                </div>
              </div>
            ))}
          </div>
        </div>

        <div className="c-card a2ui-col">
          <strong style={{ color: 'var(--ink-deep)' }}>配置历史备份</strong>
          {backups.length === 0 ? (
            <div style={{ color: 'var(--ink-muted)', fontSize: 13 }}>暂无备份文件</div>
          ) : (
            <table className="c-table">
              <thead>
                <tr>
                  <th>文件名</th>
                  <th>时间</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {backups.map((b) => (
                  <tr key={b.filename}>
                    <td style={{ fontSize: 12 }}>{b.filename}</td>
                    <td className="tabular" style={{ fontSize: 12 }}>
                      {b.modified_at}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        type="button"
                        className="c-btn-chip"
                        style={{ padding: '4px 10px', fontSize: 12 }}
                        onClick={() => void handleRestore(b.filename)}
                      >
                        恢复
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
};
