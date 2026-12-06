import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  CheckSquare,
  Download,
  Power,
  RefreshCw,
  Search,
  Sliders,
  Square,
  X,
} from 'lucide-react';
import {
  A2UIActionEvent,
  A2UISurfaceSpec,
  CeramicA2UIRenderer,
} from '../components/a2ui/CeramicA2UIRenderer';
import { apiGet, apiJson } from '../lib/api';

interface MemeItem {
  key: string;
  keywords: string[];
  tags: string[];
  min_images: number;
  max_images: number;
  min_texts: number;
  max_texts: number;
  enabled: boolean;
  is_mock: boolean;
  preview_url: string;
  options: Array<{ name: string; type: string; description: string }>;
}

interface MemeEngineStatus {
  backend?: string;
  active_backend?: string;
  engine_version?: string;
  base_url: string;
  mock_mode: string;
  using_mock: boolean;
  engine_online: boolean;
  total_templates: number;
  enabled_templates: number;
}

interface MemesTabProps {
  isAdmin: boolean;
  onToast: (msg: string) => void;
}

export const MemesTab: React.FC<MemesTabProps> = ({ isAdmin, onToast }) => {
  const [items, setItems] = useState<MemeItem[]>([]);
  const [status, setStatus] = useState<MemeEngineStatus | null>(null);
  const [keyword, setKeyword] = useState('');
  const [filterStatus, setFilterStatus] = useState<'all' | 'enabled' | 'disabled'>('all');
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [previewSalt, setPreviewSalt] = useState(0);

  // A2UI 1.0 Dynamic Playground Modal state
  const [playgroundKey, setPlaygroundKey] = useState<string | null>(null);
  const [a2uiSpec, setA2uiSpec] = useState<A2UISurfaceSpec | null>(null);
  const [a2uiData, setA2uiData] = useState<Record<string, unknown>>({});
  const [renderBusy, setRenderBusy] = useState(false);

  // Batch Generation ZIP Modal state (also driven by A2UI 1.0)
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchSpec, setBatchSpec] = useState<A2UISurfaceSpec | null>(null);
  const [batchData, setBatchData] = useState<Record<string, unknown>>({});
  const [batchFiles, setBatchFiles] = useState<File[]>([]);
  const batchFileInputRef = useRef<HTMLInputElement>(null);

  const loadMemes = useCallback(async () => {
    try {
      const qs = new URLSearchParams({ keyword, status: filterStatus });
      const res = await apiGet<{ items: MemeItem[]; status: MemeEngineStatus }>(`/api/memes?${qs}`);
      setItems(res.items);
      setStatus(res.status);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载表情库失败');
    }
  }, [keyword, filterStatus, onToast]);

  useEffect(() => {
    void loadMemes();
  }, [loadMemes]);

  const toggleSelect = (key: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };

  const handleToggleEnabled = async (keys: string[], enabled: boolean) => {
    if (keys.length === 0) return;
    try {
      await apiJson('/api/memes/toggle', 'POST', { keys, enabled });
      onToast(`已${enabled ? '启用' : '禁用'} ${keys.length} 个模板`);
      setSelected(new Set());
      await loadMemes();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '更新状态失败');
    }
  };

  const handleRebuildPreviews = async () => {
    try {
      const res = await apiJson<{ rebuilt: number; failed: number }>('/api/memes/previews/rebuild', 'POST');
      setPreviewSalt((s) => s + 1);
      onToast(`预览图重建完成：成功 ${res.rebuilt}，失败 ${res.failed}`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '重建预览失败');
    }
  };

  const handleRefreshTemplates = async () => {
    try {
      await apiJson('/api/memes/refresh', 'POST');
      await loadMemes();
      onToast('模板元数据已刷新');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '刷新失败');
    }
  };

  const openPlayground = async (key: string) => {
    try {
      const spec = await apiGet<A2UISurfaceSpec>(`/api/memes/${key}/a2ui`);
      setPlaygroundKey(key);
      setA2uiSpec(spec);
      setA2uiData(structuredClone(spec.dataModel));
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载动态表单失败');
    }
  };

  const handlePlaygroundAction = async (event: A2UIActionEvent) => {
    if (event.name === 'reset_form' && a2uiSpec) {
      setA2uiData(structuredClone(a2uiSpec.dataModel));
      return;
    }
    if (event.name === 'render_meme' && playgroundKey) {
      setRenderBusy(true);
      try {
        const dm = event.dataModel as {
          accounts?: { primary?: string; secondary?: string };
          texts?: Record<string, string>;
          options?: Record<string, unknown>;
        };
        const accounts = [dm.accounts?.primary, dm.accounts?.secondary].filter((x): x is string => Boolean(x));
        const texts = Object.keys(dm.texts || {})
          .sort()
          .map((k) => dm.texts?.[k] || '')
          .filter((t) => t.trim().length > 0);
        const res = await apiJson<{ image_url: string }>(`/api/memes/${playgroundKey}/render`, 'POST', {
          accounts,
          texts,
          options: dm.options || {},
        });
        setA2uiData((prev) => ({
          ...prev,
          result: {
            ...((prev.result as Record<string, unknown>) || {}),
            imageUrl: `${res.image_url}&t=${Date.now()}`,
          },
        }));
      } catch (err) {
        onToast(err instanceof Error ? err.message : '生成失败');
      } finally {
        setRenderBusy(false);
      }
    }
  };

  const openBatchModal = async () => {
    try {
      const spec = await apiGet<A2UISurfaceSpec>(`/api/memes/batch/a2ui?selected_count=${selected.size}`);
      setBatchSpec(spec);
      setBatchData(structuredClone(spec.dataModel));
      setBatchFiles([]);
      setBatchOpen(true);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载批量生成面板失败');
    }
  };

  const handleBatchAction = async (event: A2UIActionEvent) => {
    if (event.name !== 'batch_download_zip') return;
    setRenderBusy(true);
    try {
      const dm = event.dataModel as { account?: string; caption?: string; useAllEnabled?: boolean };
      const form = new FormData();
      form.append('account', String(dm.account || ''));
      form.append('caption', String(dm.caption || ''));
      const keys = dm.useAllEnabled || selected.size === 0 ? [] : Array.from(selected);
      form.append('keys_json', JSON.stringify(keys));
      for (const f of batchFiles) {
        form.append('files', f);
      }
      const resp = await fetch('/api/memes/batch/download', {
        method: 'POST',
        credentials: 'include',
        body: form,
      });
      if (!resp.ok) throw new Error(`打包失败 (${resp.status})`);
      const blob = await resp.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `memes_${dm.account || 'batch'}.zip`;
      a.click();
      URL.revokeObjectURL(url);
      setBatchOpen(false);
      onToast('批量表情包 ZIP 已开始下载');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '打包下载失败');
    } finally {
      setRenderBusy(false);
    }
  };

  return (
    <div>
      {status ? (
        <div className="stats-strip">
          <div className="metric-card">
            <div className="metric-label">引擎模式</div>
            <div className={`metric-value ${status.using_mock ? 'warm' : 'brand'}`} style={{ fontSize: 18 }}>
              {status.using_mock
                ? '离线 Mock'
                : status.active_backend === 'py_http'
                  ? 'Python HTTP'
                  : status.active_backend === 'inprocess'
                    ? '进程内直调'
                    : status.engine_version
                      ? `RS ${status.engine_version}`
                      : 'meme-generator-rs'}
            </div>
          </div>
          <div className="metric-card">
            <div className="metric-label">模板总数</div>
            <div className="metric-value">{status.total_templates}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">已启用</div>
            <div className="metric-value brand">{status.enabled_templates}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">已禁用</div>
            <div className="metric-value">{status.total_templates - status.enabled_templates}</div>
          </div>
        </div>
      ) : null}

      <div className="c-section" style={{ marginBottom: 18 }}>
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <div style={{ display: 'flex', gap: 8, flex: '1 1 220px', maxWidth: 320 }}>
            <input
              className="c-input"
              value={keyword}
              placeholder="搜索模板名 / 关键词 / 标签"
              onChange={(e) => setKeyword(e.target.value)}
            />
            <button type="button" className="c-btn-cta" onClick={() => void loadMemes()}>
              <Search size={15} />
            </button>
          </div>

          <div style={{ display: 'flex', gap: 6 }}>
            {(['all', 'enabled', 'disabled'] as const).map((s) => (
              <button
                key={s}
                type="button"
                className={`c-btn-chip ${filterStatus === s ? 'active' : ''}`}
                onClick={() => setFilterStatus(s)}
              >
                {s === 'all' ? '全部' : s === 'enabled' ? '启用' : '禁用'}
              </button>
            ))}
          </div>

          <div className="spacer" />

          {isAdmin ? (
            <>
              <button type="button" className="c-btn-cta" onClick={() => void openBatchModal()}>
                <Download size={14} />
                <span>批量生成 ZIP</span>
              </button>
              {selected.size > 0 ? (
                <>
                  <button
                    type="button"
                    className="c-btn-chip"
                    onClick={() => void handleToggleEnabled(Array.from(selected), true)}
                  >
                    启用 ({selected.size})
                  </button>
                  <button
                    type="button"
                    className="c-btn-chip danger"
                    onClick={() => void handleToggleEnabled(Array.from(selected), false)}
                  >
                    禁用 ({selected.size})
                  </button>
                </>
              ) : null}
              <button type="button" className="c-btn-chip" onClick={() => void handleRebuildPreviews()}>
                重建预览
              </button>
              <button type="button" className="c-btn-chip" onClick={() => void handleRefreshTemplates()}>
                <RefreshCw size={14} />
              </button>
            </>
          ) : null}
        </div>
      </div>

      {items.length === 0 ? (
        <div className="c-card" style={{ textAlign: 'center', padding: 48, color: 'var(--ink-muted)' }}>
          暂无可用表情模板
        </div>
      ) : (
        <div className="media-grid">
          {items.map((tpl) => {
            const isSel = selected.has(tpl.key);
            return (
              <div
                key={tpl.key}
                className={`record-tile ${isSel ? 'selected' : ''}`}
                style={{ opacity: tpl.enabled ? 1 : 0.62 }}
              >
                <div className="feed-meta">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                    <button
                      type="button"
                      onClick={() => toggleSelect(tpl.key)}
                      style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--brand)', flexShrink: 0 }}
                    >
                      {isSel ? <CheckSquare size={15} /> : <Square size={15} />}
                    </button>
                    <strong style={{ color: 'var(--ink-deep)', fontSize: 14, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {tpl.keywords[0] || tpl.key}
                    </strong>
                  </div>
                  <span style={{ color: tpl.enabled ? 'var(--brand-ink)' : 'var(--ink-muted)', fontWeight: 600 }}>
                    {tpl.enabled ? '启用' : '禁用'}
                  </span>
                </div>

                <div className="thumb-frame" style={{ cursor: 'pointer' }} onClick={() => void openPlayground(tpl.key)}>
                  <img
                    src={`${tpl.preview_url}?v=${previewSalt}`}
                    alt={tpl.key}
                    loading="lazy"
                  />
                </div>

                <div className="feed-meta">
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{tpl.key}</span>
                  {tpl.options.length > 0 ? (
                    <span className="tabular" style={{ color: 'var(--warm-accent)', fontWeight: 600 }}>
                      {tpl.options.length} 参数
                    </span>
                  ) : null}
                </div>

                <div style={{ display: 'flex', gap: 6, marginTop: 'auto' }}>
                  <button
                    type="button"
                    className="feed-btn primary"
                    style={{ flex: 1 }}
                    onClick={() => void openPlayground(tpl.key)}
                  >
                    <Sliders size={13} />
                    <span>动态试玩</span>
                  </button>
                  {isAdmin ? (
                    <button
                      type="button"
                      className={`feed-btn ${tpl.enabled ? 'danger' : ''}`}
                      onClick={() => void handleToggleEnabled([tpl.key], !tpl.enabled)}
                      title={tpl.enabled ? '禁用模板' : '启用模板'}
                    >
                      <Power size={13} />
                    </button>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {playgroundKey && a2uiSpec ? (
        <div className="modal-backdrop" onClick={() => setPlaygroundKey(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <strong style={{ fontSize: 17, color: 'var(--ink-deep)' }}>{playgroundKey}</strong>
                <span className="c-badge brand">A2UI 1.0</span>
              </div>
              <button type="button" className="c-btn-chip" onClick={() => setPlaygroundKey(null)}>
                <X size={15} />
              </button>
            </div>
            <CeramicA2UIRenderer
              spec={a2uiSpec}
              dataModel={a2uiData}
              onDataModelChange={setA2uiData}
              onAction={(ev) => void handlePlaygroundAction(ev)}
              busy={renderBusy}
            />
          </div>
        </div>
      ) : null}

      {batchOpen && batchSpec ? (
        <div className="modal-backdrop" onClick={() => setBatchOpen(false)}>
          <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <strong style={{ fontSize: 16, color: 'var(--ink-deep)' }}>批量生成并打包下载</strong>
              <button type="button" className="c-btn-chip" onClick={() => setBatchOpen(false)}>
                <X size={15} />
              </button>
            </div>

            <div style={{ marginBottom: 14 }}>
              <label className="c-label">可选：额外导入本地图片（不选则使用账号高清头像）</label>
              <input
                ref={batchFileInputRef}
                type="file"
                multiple
                accept="image/*"
                className="c-input"
                onChange={(e) => setBatchFiles(Array.from(e.target.files || []))}
              />
              {batchFiles.length > 0 ? (
                <div style={{ marginTop: 6, fontSize: 12, color: 'var(--brand-ink)' }}>
                  已选 {batchFiles.length} 张本地图片
                </div>
              ) : null}
            </div>

            <CeramicA2UIRenderer
              spec={batchSpec}
              dataModel={batchData}
              onDataModelChange={setBatchData}
              onAction={(ev) => void handleBatchAction(ev)}
              busy={renderBusy}
            />
          </div>
        </div>
      ) : null}
    </div>
  );
};
