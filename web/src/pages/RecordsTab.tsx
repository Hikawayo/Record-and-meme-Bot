import React, { useCallback, useEffect, useState } from 'react';
import {
  CheckSquare,
  Database,
  Eye,
  Image as ImageIcon,
  RefreshCw,
  Search,
  Square,
  Tag,
  Trash2,
  X,
} from 'lucide-react';
import { Lightbox } from '../components/Lightbox';
import { apiGet, apiJson, formatMsTime } from '../lib/api';

interface RecordItem {
  seq: number;
  content: string;
  sender: string;
  sender_name: string;
  group_id: string;
  group_remark: string;
  sent_at: number;
  created_at: string;
  kind: 'text' | 'image';
  file_path: string;
  recorder: string;
  recorder_name: string;
  no_card: number;
  hit_count: number;
  remark?: string;
  thumb_url: string;
  original_url: string;
  card_preview_url?: string;
  image_hash?: {
    sha256: string;
    phash: string;
    dhash: string;
    width: number;
    height: number;
    file_size: number;
    is_animated: number;
  } | null;
}

interface StatsData {
  total_records: number;
  text_records: number;
  image_records: number;
  total_hits: number;
  person_collections: number;
  custom_collections: number;
  groups: Array<{ group_id: string; cnt: number; remark: string }>;
}

interface RecordsTabProps {
  isAdmin: boolean;
  canEditRemark?: boolean;
  onToast: (msg: string) => void;
}

export const RecordsTab: React.FC<RecordsTabProps> = ({ isAdmin, canEditRemark = isAdmin, onToast }) => {
  const [items, setItems] = useState<RecordItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize] = useState(24);
  const [groupId, setGroupId] = useState('');
  const [kind, setKind] = useState('');
  const [keyword, setKeyword] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [stats, setStats] = useState<StatsData | null>(null);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [detail, setDetail] = useState<RecordItem | null>(null);
  const [recordRemarkInput, setRecordRemarkInput] = useState('');
  const [savingRecordRemark, setSavingRecordRemark] = useState(false);
  const [previewMode, setPreviewMode] = useState<'original' | 'card'>('original');
  const [lightboxSrc, setLightboxSrc] = useState<string | null>(null);
  const [remarkModal, setRemarkModal] = useState(false);
  const [remarkGroup, setRemarkGroup] = useState('');
  const [remarkValue, setRemarkValue] = useState('');
  const [loading, setLoading] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archivePeriod, setArchivePeriod] = useState('all');
  const [archiveData, setArchiveData] = useState<{
    period: string;
    total_records: number;
    text_records: number;
    image_records: number;
    total_hits: number;
    available_months: string[];
    top_recorded: Array<{ sender: string; name: string; cnt: number }>;
    top_recorders: Array<{ recorder: string; name: string; cnt: number }>;
    top_hits: Array<{ seq: number; sender: string; sender_name: string; content: string; hit_count: number }>;
  } | null>(null);

  const loadArchive = useCallback(
    async (period: string) => {
      try {
        const res = await apiGet<NonNullable<typeof archiveData>>(
          `/api/records/archive?period=${encodeURIComponent(period)}`,
        );
        setArchiveData(res);
      } catch (err) {
        onToast(err instanceof Error ? err.message : '加载群史档案失败');
      }
    },
    [onToast],
  );

  const loadStats = useCallback(async () => {
    try {
      const statRes = await apiGet<StatsData>('/api/records/stats');
      setStats(statRes);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载统计失败');
    }
  }, [onToast]);

  const loadRecords = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({
        page: String(page),
        page_size: String(pageSize),
        group_id: groupId,
        kind,
        keyword,
      });
      const recRes = await apiGet<{ items: RecordItem[]; total: number }>(`/api/records?${qs}`);
      setItems(recRes.items);
      setTotal(recRes.total);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载记录失败');
    } finally {
      setLoading(false);
    }
  }, [page, pageSize, groupId, kind, keyword, onToast]);

  const loadAll = useCallback(async () => {
    await Promise.all([loadRecords(), loadStats()]);
  }, [loadRecords, loadStats]);

  useEffect(() => {
    void loadStats();
  }, [loadStats]);

  useEffect(() => {
    void loadRecords();
  }, [loadRecords]);

  const openDetail = async (seq: number) => {
    try {
      const d = await apiGet<RecordItem>(`/api/records/${seq}`);
      setPreviewMode(d.kind === 'image' ? 'original' : 'card');
      setRecordRemarkInput(d.remark || '');
      setDetail(d);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '读取详情失败');
    }
  };

  const toggleSelect = (seq: number) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(seq)) next.delete(seq);
      else next.add(seq);
      return next;
    });
  };

  const handleSaveRecordRemark = async (nextRemark: string) => {
    if (!detail) return;
    const cleaned = nextRemark.trim();
    setSavingRecordRemark(true);
    try {
      const updated = await apiJson<RecordItem>(`/api/records/${detail.seq}/remark`, 'PATCH', {
        remark: cleaned,
      });
      const savedRemark = updated.remark || '';
      setRecordRemarkInput(savedRemark);
      setDetail((prev) => (prev && prev.seq === detail.seq ? { ...prev, remark: savedRemark } : prev));
      setItems((prev) => prev.map((it) => (it.seq === detail.seq ? { ...it, remark: savedRemark } : it)));
      onToast(savedRemark ? `#${detail.seq} 备注已保存` : `#${detail.seq} 备注已清除`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '保存备注失败');
    } finally {
      setSavingRecordRemark(false);
    }
  };

  const handleToggleNoCard = async (rec: RecordItem) => {
    try {
      const nextVal = rec.no_card ? 0 : 1;
      await apiJson(`/api/records/${rec.seq}/no-card`, 'PATCH', { no_card: nextVal });
      onToast(`#${rec.seq} 已切换为${nextVal ? '纯图片模式' : '卡片模式'}`);
      await loadAll();
      if (detail?.seq === rec.seq) {
        setDetail((prev) => (prev ? { ...prev, no_card: nextVal } : null));
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : '切换失败');
    }
  };

  const handleDelete = async (seqs: number[]) => {
    if (seqs.length === 0) return;
    if (!window.confirm(`确认删除选中的 ${seqs.length} 条记录？将级联清理合集引用与哈希索引。`)) return;
    try {
      if (seqs.length === 1) {
        await apiJson(`/api/records/${seqs[0]}`, 'DELETE');
      } else {
        await apiJson('/api/records/batch-delete', 'POST', { seqs });
      }
      setSelected(new Set());
      if (detail && seqs.includes(detail.seq)) setDetail(null);
      onToast(`已删除 ${seqs.length} 条记录`);
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '删除失败');
    }
  };

  const handleSaveRemark = async () => {
    if (!remarkGroup.trim()) return;
    try {
      await apiJson('/api/records/group-remark', 'PUT', {
        group_id: remarkGroup.trim(),
        remark: remarkValue.trim(),
      });
      setRemarkModal(false);
      onToast('群名备注已更新');
      await loadAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '保存备注失败');
    }
  };

  const handleBackfill = async () => {
    try {
      const res = await apiJson<{ total: number; backfilled: number; missing_files: number }>(
        '/api/records/backfill-hashes',
        'POST',
      );
      onToast(`补算完成：共 ${res.total} 条，成功 ${res.backfilled}，缺失 ${res.missing_files}`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '补算失败');
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  return (
    <div>
      {stats ? (
        <div className="stats-strip">
          <div className="metric-card">
            <div className="metric-label">总记录</div>
            <div className="metric-value brand">{stats.total_records}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">文字语录</div>
            <div className="metric-value">{stats.text_records}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">图片记录</div>
            <div className="metric-value">{stats.image_records}</div>
          </div>
          <div className="metric-card">
            <div className="metric-label">累计含典量</div>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
              <div className="metric-value warm">{stats.total_hits}</div>
              <button
                type="button"
                className="c-btn-chip"
                onClick={() => {
                  setArchiveOpen(true);
                  void loadArchive(archivePeriod);
                }}
              >
                群史看板
              </button>
            </div>
          </div>
        </div>
      ) : null}

      <div className="c-section" style={{ marginBottom: 18 }}>
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setPage(1);
              setKeyword(searchInput.trim());
            }}
            style={{ display: 'flex', gap: 8, flex: '1 1 240px', maxWidth: 360 }}
          >
            <input
              className="c-input"
              value={searchInput}
              placeholder="筛选发送人 / 账号 / 文本 / 备注关键词"
              onChange={(e) => setSearchInput(e.target.value)}
            />
            <button type="submit" className="c-btn-cta">
              <Search size={15} />
            </button>
          </form>

          <select
            className="c-select"
            style={{ width: 170 }}
            value={groupId}
            onChange={(e) => {
              setPage(1);
              setGroupId(e.target.value);
            }}
          >
            <option value="">全部群聊</option>
            {(stats?.groups || []).map((g) => (
              <option key={g.group_id || '_empty'} value={g.group_id}>
                {g.remark ? `${g.remark} (${g.cnt})` : `${g.group_id || '未分组'} (${g.cnt})`}
              </option>
            ))}
          </select>

          <div style={{ display: 'flex', gap: 6 }}>
            {(['', 'text', 'image'] as const).map((k) => (
              <button
                key={k || 'all'}
                type="button"
                className={`c-btn-chip ${kind === k ? 'active' : ''}`}
                onClick={() => {
                  setPage(1);
                  setKind(k);
                }}
              >
                {k === '' ? '全部' : k === 'text' ? '文本' : '图片'}
              </button>
            ))}
          </div>

          <div className="spacer" />

          {isAdmin ? (
            <>
              <button
                type="button"
                className="c-btn-chip"
                onClick={() => {
                  setRemarkGroup(groupId || stats?.groups?.[0]?.group_id || '');
                  const cur = stats?.groups?.find((g) => g.group_id === (groupId || stats?.groups?.[0]?.group_id));
                  setRemarkValue(cur?.remark || '');
                  setRemarkModal(true);
                }}
              >
                <Tag size={14} />
                <span>群备注</span>
              </button>
              <button type="button" className="c-btn-chip" onClick={() => void handleBackfill()}>
                <Database size={14} />
                <span>补算哈希</span>
              </button>
              {selected.size > 0 ? (
                <button
                  type="button"
                  className="c-btn-chip danger"
                  onClick={() => void handleDelete(Array.from(selected))}
                >
                  <Trash2 size={14} />
                  <span>批量删除 ({selected.size})</span>
                </button>
              ) : null}
            </>
          ) : null}

          <button type="button" className="c-btn-chip" onClick={() => void loadAll()} disabled={loading}>
            <RefreshCw size={14} />
          </button>
        </div>
      </div>

      {items.length === 0 ? (
        <div className="c-card" style={{ textAlign: 'center', padding: 48, color: 'var(--ink-muted)' }}>
          {loading ? '正在读取记录…' : '暂无匹配记录'}
        </div>
      ) : (
        <div className="media-grid">
          {items.map((rec) => {
            const isSel = selected.has(rec.seq);
            return (
              <div key={rec.seq} className={`record-tile ${isSel ? 'selected' : ''}`}>
                <div className="feed-meta">
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    {isAdmin ? (
                      <button
                        type="button"
                        onClick={() => toggleSelect(rec.seq)}
                        style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'var(--brand)' }}
                        aria-label={`选择 #${rec.seq}`}
                      >
                        {isSel ? <CheckSquare size={15} /> : <Square size={15} />}
                      </button>
                    ) : null}
                    <span className="tabular" style={{ fontWeight: 700, color: 'var(--brand-ink)' }}>
                      #{rec.seq}
                    </span>
                    {rec.hit_count > 1 ? (
                      <span className="tabular" style={{ fontWeight: 600, color: 'var(--warm-accent)' }}>
                        ×{rec.hit_count}
                      </span>
                    ) : null}
                  </div>
                  {rec.no_card === 1 ? <span>纯图</span> : null}
                </div>

                {rec.kind === 'image' ? (
                  <div className="thumb-frame" onClick={() => setLightboxSrc(rec.original_url)}>
                    <img src={rec.thumb_url} alt={`#${rec.seq}`} loading="lazy" />
                  </div>
                ) : (
                  <div className="quote-snippet" onClick={() => void openDetail(rec.seq)}>
                    {rec.content || '(空文本)'}
                  </div>
                )}

                <div className="feed-meta">
                  <strong style={{ color: 'var(--ink-deep)', fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {rec.sender_name || rec.sender || '匿名'}
                  </strong>
                  <span className="tabular">
                    {formatMsTime(rec.sent_at, rec.created_at.slice(0, 16))}
                  </span>
                </div>

                <div style={{ display: 'flex', gap: 6, marginTop: 'auto' }}>
                  <button
                    type="button"
                    className="feed-btn"
                    style={{ flex: 1 }}
                    onClick={() => void openDetail(rec.seq)}
                  >
                    <Eye size={13} />
                    <span>详情</span>
                  </button>
                  {isAdmin && rec.kind === 'image' ? (
                    <button
                      type="button"
                      className={`feed-btn ${rec.no_card ? 'active' : ''}`}
                      onClick={() => void handleToggleNoCard(rec)}
                      title="切换纯图片/卡片"
                    >
                      <ImageIcon size={13} />
                    </button>
                  ) : null}
                  {isAdmin ? (
                    <button
                      type="button"
                      className="feed-btn danger"
                      onClick={() => void handleDelete([rec.seq])}
                      title="删除"
                    >
                      <Trash2 size={13} />
                    </button>
                  ) : null}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="toolbar" style={{ marginTop: 20, justifyContent: 'center' }}>
        <button
          type="button"
          className="c-btn-chip"
          disabled={page <= 1}
          onClick={() => setPage((p) => Math.max(1, p - 1))}
        >
          上一页
        </button>
        <span className="c-badge tabular">
          {page} / {totalPages}（共 {total} 条）
        </span>
        <button
          type="button"
          className="c-btn-chip"
          disabled={page >= totalPages}
          onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
        >
          下一页
        </button>
      </div>

      {detail ? (
        <div className="modal-backdrop" onClick={() => setDetail(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span className="c-badge brand">#{detail.seq}</span>
                <strong style={{ color: 'var(--ink-deep)' }}>{detail.sender_name || detail.sender}</strong>
                {detail.hit_count > 1 ? <span className="c-badge warm">含典量 ×{detail.hit_count}</span> : null}
              </div>
              <button type="button" className="c-btn-chip" onClick={() => setDetail(null)}>
                <X size={15} />
              </button>
            </div>

            <div className="toolbar">
              {detail.kind === 'image' ? (
                <button
                  type="button"
                  className={`c-btn-chip ${previewMode === 'original' ? 'active' : ''}`}
                  onClick={() => setPreviewMode('original')}
                >
                  原图预览
                </button>
              ) : null}
              <button
                type="button"
                className={`c-btn-chip ${previewMode === 'card' ? 'active' : ''}`}
                onClick={() => setPreviewMode('card')}
              >
                语录卡片预览
              </button>
              {isAdmin && detail.kind === 'image' ? (
                <button
                  type="button"
                  className={`c-btn-chip ${detail.no_card ? 'active' : ''}`}
                  onClick={() => void handleToggleNoCard(detail)}
                >
                  {detail.no_card ? '当前：纯图片' : '当前：出卡片'}
                </button>
              ) : null}
            </div>

            <div className="a2ui-image-frame" style={{ marginBottom: 14 }}>
              <img
                src={
                  previewMode === 'card'
                    ? `/api/media/record-card/${detail.seq}?t=${detail.no_card}`
                    : detail.original_url
                }
                alt={`#${detail.seq}`}
              />
            </div>

            <div className="c-section" style={{ fontSize: 13 }}>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 8 }}>
                <div>发送账号：{detail.sender || '—'}</div>
                <div>记录人：{detail.recorder_name || detail.recorder || '—'}</div>
                <div>群组：{detail.group_remark || detail.group_id || '—'}</div>
                <div className="tabular">原消息时间：{formatMsTime(detail.sent_at, detail.created_at)}</div>
                <div className="tabular">入库时间：{detail.created_at}</div>
                {detail.image_hash ? (
                  <div className="tabular">
                    尺寸：{detail.image_hash.width}×{detail.image_hash.height}（
                    {Math.round(detail.image_hash.file_size / 1024)} KB）
                  </div>
                ) : null}
              </div>
              {detail.image_hash ? (
                <div className="tabular" style={{ marginTop: 8, color: 'var(--ink-muted)', wordBreak: 'break-all' }}>
                  SHA256: {detail.image_hash.sha256.slice(0, 24)}… · pHash: {detail.image_hash.phash} · dHash:{' '}
                  {detail.image_hash.dhash}
                </div>
              ) : null}
              {canEditRemark ? (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void handleSaveRecordRemark(recordRemarkInput);
                  }}
                  style={{
                    marginTop: 12,
                    paddingTop: 12,
                    borderTop: '1px solid var(--border-subtle, rgba(0, 0, 0, 0.08))',
                  }}
                >
                  <label className="c-label" style={{ display: 'block', marginBottom: 6 }}>
                    备注（用于 /查询 与搜索检索）
                  </label>
                  <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                    <input
                      className="c-input"
                      style={{ flex: '1 1 220px' }}
                      value={recordRemarkInput}
                      placeholder="为图片或语录添加备注关键词，留空保存可清除"
                      disabled={savingRecordRemark}
                      onChange={(e) => setRecordRemarkInput(e.target.value)}
                    />
                    <button type="submit" className="c-btn-cta" disabled={savingRecordRemark}>
                      保存备注
                    </button>
                    {detail.remark || recordRemarkInput.trim() ? (
                      <button
                        type="button"
                        className="c-btn-chip danger"
                        disabled={savingRecordRemark}
                        onClick={() => void handleSaveRecordRemark('')}
                      >
                        删除备注
                      </button>
                    ) : null}
                  </div>
                </form>
              ) : detail.remark ? (
                <div
                  style={{
                    marginTop: 12,
                    paddingTop: 10,
                    borderTop: '1px solid var(--border-subtle, rgba(0, 0, 0, 0.08))',
                  }}
                >
                  备注：{detail.remark}
                </div>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}

      {archiveOpen ? (
        <div className="modal-backdrop" onClick={() => setArchiveOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <strong style={{ color: 'var(--ink-deep)' }}>群聊记忆看板</strong>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <select
                  className="c-select"
                  style={{ width: 140 }}
                  value={archivePeriod}
                  onChange={(e) => {
                    const next = e.target.value;
                    setArchivePeriod(next);
                    void loadArchive(next);
                  }}
                >
                  <option value="all">全部时间</option>
                  {(archiveData?.available_months || []).map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
                <button type="button" className="c-btn-chip" onClick={() => setArchiveOpen(false)}>
                  <X size={15} />
                </button>
              </div>
            </div>
            {archiveData ? (
              <div className="a2ui-col" style={{ gap: 12, fontSize: 13 }}>
                <div className="toolbar" style={{ marginBottom: 0 }}>
                  <span className="c-badge brand">总收录：{archiveData.total_records}</span>
                  <span className="c-badge">文字：{archiveData.text_records}</span>
                  <span className="c-badge">图片：{archiveData.image_records}</span>
                  <span className="c-badge warm">含典量：{archiveData.total_hits}</span>
                </div>
                <div className="a2ui-row">
                  <div className="c-section">
                    <div style={{ fontWeight: 600, marginBottom: 6 }}>被记录最多</div>
                    {archiveData.top_recorded.slice(0, 5).map((r, i) => (
                      <div key={r.sender + i}>
                        {i + 1}. {r.name || r.sender} — {r.cnt} 条
                      </div>
                    ))}
                  </div>
                  <div className="c-section">
                    <div style={{ fontWeight: 600, marginBottom: 6 }}>热心记录人</div>
                    {archiveData.top_recorders.slice(0, 5).map((r, i) => (
                      <div key={r.recorder + i}>
                        {i + 1}. {r.name || r.recorder} — {r.cnt} 条
                      </div>
                    ))}
                  </div>
                </div>
                {archiveData.top_hits.length > 0 ? (
                  <div className="c-section">
                    <div style={{ fontWeight: 600, marginBottom: 6 }}>热门典中典</div>
                    {archiveData.top_hits.map((h) => (
                      <div key={h.seq}>
                        #{h.seq} {h.sender_name || h.sender}：{h.content ? h.content.slice(0, 32) : '[图片]'}（x{h.hit_count}）
                      </div>
                    ))}
                  </div>
                ) : null}
              </div>
            ) : (
              <div style={{ color: 'var(--ink-muted)' }}>加载中…</div>
            )}
          </div>
        </div>
      ) : null}

      {remarkModal ? (
        <div className="modal-backdrop" onClick={() => setRemarkModal(false)}>
          <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <strong style={{ color: 'var(--ink-deep)' }}>维护群名备注</strong>
              <button type="button" className="c-btn-chip" onClick={() => setRemarkModal(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="a2ui-col">
              <div>
                <label className="c-label">群组 ID</label>
                <input
                  className="c-input"
                  value={remarkGroup}
                  placeholder="group_demo_01"
                  onChange={(e) => setRemarkGroup(e.target.value)}
                />
              </div>
              <div>
                <label className="c-label">备注名称</label>
                <input
                  className="c-input"
                  value={remarkValue}
                  placeholder="示例朋友群"
                  onChange={(e) => setRemarkValue(e.target.value)}
                />
              </div>
              <button type="button" className="c-btn-cta" onClick={() => void handleSaveRemark()}>
                保存备注
              </button>
            </div>
          </div>
        </div>
      ) : null}
      {(() => {
        const gallery = items.filter((it) => it.kind === 'image' && it.original_url).map((it) => it.original_url);
        const curIdx = lightboxSrc ? gallery.indexOf(lightboxSrc) : -1;
        const canNav = curIdx >= 0 && gallery.length > 1;
        return (
          <Lightbox
            src={lightboxSrc}
            alt="记录原图"
            onClose={() => setLightboxSrc(null)}
            onPrev={canNav ? () => setLightboxSrc(gallery[(curIdx - 1 + gallery.length) % gallery.length]) : undefined}
            onNext={canNav ? () => setLightboxSrc(gallery[(curIdx + 1) % gallery.length]) : undefined}
            counter={canNav ? `${curIdx + 1} / ${gallery.length}` : undefined}
          />
        );
      })()}
    </div>
  );
};
