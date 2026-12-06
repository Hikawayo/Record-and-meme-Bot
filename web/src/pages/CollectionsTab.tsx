import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Download,
  FolderPlus,
  Link2,
  Plus,
  Trash2,
  Upload,
  X,
} from 'lucide-react';
import { Lightbox } from '../components/Lightbox';
import { apiForm, apiGet, apiJson } from '../lib/api';

interface CollectionInfo {
  id: number;
  kind: 'person' | 'custom';
  name: string;
  account: string;
  display: string;
  created_at: string;
  item_count: number;
  aliases: string[];
}

interface CollectionItem {
  id: number;
  coll_id: number;
  seq: number;
  file_path: string;
  kind: 'text' | 'image';
  created_at: string;
  content: string;
  sender_name: string;
  thumb_url: string;
  original_url: string;
}

interface CollectionsTabProps {
  isAdmin: boolean;
  onToast: (msg: string) => void;
}

export const CollectionsTab: React.FC<CollectionsTabProps> = ({ isAdmin, onToast }) => {
  const [collections, setCollections] = useState<CollectionInfo[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [activeColl, setActiveColl] = useState<CollectionInfo | null>(null);
  const [items, setItems] = useState<CollectionItem[]>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [newKind, setNewKind] = useState<'custom' | 'person'>('custom');
  const [newAccount, setNewAccount] = useState('');
  const [aliasInput, setAliasInput] = useState('');
  const [seqInput, setSeqInput] = useState('');
  const [dragOver, setDragOver] = useState(false);
  const [previewImg, setPreviewImg] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const loadCollections = useCallback(async () => {
    try {
      const res = await apiGet<{ items: CollectionInfo[] }>('/api/collections');
      setCollections(res.items);
      if (res.items.length > 0 && (activeId === null || !res.items.some((c) => c.id === activeId))) {
        setActiveId(res.items[0].id);
      } else if (res.items.length === 0) {
        setActiveId(null);
        setActiveColl(null);
        setItems([]);
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加载合集失败');
    }
  }, [activeId, onToast]);

  const loadItems = useCallback(
    async (collId: number) => {
      try {
        const res = await apiGet<{ collection: CollectionInfo; items: CollectionItem[] }>(
          `/api/collections/${collId}/items`,
        );
        setActiveColl(res.collection);
        setItems(res.items);
      } catch (err) {
        onToast(err instanceof Error ? err.message : '读取合集条目失败');
      }
    },
    [onToast],
  );

  useEffect(() => {
    void loadCollections();
  }, [loadCollections]);

  useEffect(() => {
    if (!isAdmin || !activeColl) return;
    const onPaste = (e: ClipboardEvent) => {
      const targetEl = e.target as HTMLElement | null;
      if (targetEl && (targetEl.tagName === 'INPUT' || targetEl.tagName === 'TEXTAREA')) return;
      const itemsList = e.clipboardData?.items;
      if (!itemsList) return;
      const imgFiles: File[] = [];
      for (let i = 0; i < itemsList.length; i += 1) {
        const it = itemsList[i];
        if (it.kind === 'file' && it.type.startsWith('image/')) {
          const f = it.getAsFile();
          if (f) imgFiles.push(f);
        }
      }
      if (imgFiles.length > 0) {
        e.preventDefault();
        void handleUploadFiles(imgFiles);
      }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  }, [isAdmin, activeColl]);

  useEffect(() => {
    if (activeId !== null) {
      void loadItems(activeId);
    }
  }, [activeId, loadItems]);

  const handleCreate = async () => {
    if (!newName.trim()) return;
    try {
      const created = await apiJson<CollectionInfo>('/api/collections', 'POST', {
        name: newName.trim(),
        kind: newKind,
        account: newKind === 'person' ? newAccount.trim() || newName.trim() : '',
        display: newName.trim(),
      });
      setCreateOpen(false);
      setNewName('');
      setNewAccount('');
      setActiveId(created.id);
      onToast(`已创建合集「${created.name}」`);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '创建失败');
    }
  };

  const handleDeleteCollection = async (coll: CollectionInfo) => {
    if (!window.confirm(`确认删除合集「${coll.display || coll.name}」？`)) return;
    try {
      await apiJson(`/api/collections/${coll.id}`, 'DELETE');
      onToast('合集已删除');
      setActiveId(null);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '删除失败');
    }
  };

  const handleUploadFiles = async (fileList: FileList | File[]) => {
    if (!activeId) return;
    const files = Array.from(fileList).filter((f) => f.type.startsWith('image/'));
    if (files.length === 0) {
      onToast('请选择图片文件');
      return;
    }
    const form = new FormData();
    for (const f of files) {
      form.append('files', f);
    }
    try {
      await apiForm(`/api/collections/${activeId}/items/upload`, form);
      onToast(`已上传 ${files.length} 张图片`);
      await loadItems(activeId);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '上传失败');
    }
  };

  const handleAddRecordSeq = async () => {
    if (!activeId || !seqInput.trim()) return;
    const seq = parseInt(seqInput.trim().replace(/^#/, ''), 10);
    if (!Number.isFinite(seq) || seq <= 0) {
      onToast('请输入有效记录序号');
      return;
    }
    try {
      await apiJson(`/api/collections/${activeId}/items/record`, 'POST', { seq });
      setSeqInput('');
      onToast(`已将记录 #${seq} 加入合集`);
      await loadItems(activeId);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '加入失败');
    }
  };

  const handleAddAlias = async () => {
    if (!activeId || !aliasInput.trim()) return;
    try {
      await apiJson(`/api/collections/${activeId}/aliases`, 'POST', { alias: aliasInput.trim() });
      setAliasInput('');
      onToast('别名已添加');
      await loadItems(activeId);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '添加别名失败');
    }
  };

  const handleRemoveAlias = async (alias: string) => {
    if (!activeId) return;
    try {
      await apiJson(`/api/collections/${activeId}/aliases/${encodeURIComponent(alias)}`, 'DELETE');
      await loadItems(activeId);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '移除别名失败');
    }
  };

  const handleRemoveItem = async (itemId: number) => {
    if (!activeId) return;
    try {
      await apiJson(`/api/collections/${activeId}/items/${itemId}`, 'DELETE');
      await loadItems(activeId);
      await loadCollections();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '移除条目失败');
    }
  };

  return (
    <div className="split-pane">
      <div className="c-section">
        <div className="toolbar" style={{ marginBottom: 12 }}>
          <strong style={{ color: 'var(--ink-deep)' }}>合集列表</strong>
          <div className="spacer" />
          {isAdmin ? (
            <button type="button" className="c-btn-cta" style={{ padding: '6px 12px' }} onClick={() => setCreateOpen(true)}>
              <FolderPlus size={14} />
              <span>新建</span>
            </button>
          ) : null}
        </div>

        <div className="a2ui-col" style={{ gap: 8 }}>
          {collections.length === 0 ? (
            <div style={{ color: 'var(--ink-muted)', fontSize: 13, padding: 12 }}>暂无合集</div>
          ) : (
            collections.map((c) => (
              <button
                key={c.id}
                type="button"
                className={`nav-chip ${activeId === c.id ? 'active' : ''}`}
                style={{ justifyContent: 'space-between', width: '100%' }}
                onClick={() => setActiveId(c.id)}
              >
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{c.display || c.name}</span>
                <span style={{ display: 'inline-flex', gap: 6, alignItems: 'center', fontSize: 12 }}>
                  <span>{c.kind === 'person' ? '人物' : '自定义'}</span>
                  <span className="tabular">{c.item_count}</span>
                </span>
              </button>
            ))
          )}
        </div>
      </div>

      <div className="c-card">
        {activeColl ? (
          <>
            <div className="toolbar">
              <strong style={{ fontSize: 18, color: 'var(--ink-deep)' }}>
                {activeColl.display || activeColl.name}
              </strong>
              <span className={`c-badge ${activeColl.kind === 'person' ? 'brand' : 'warm'}`}>
                {activeColl.kind === 'person' ? '人物语录池' : '自定义图池'}
              </span>
              <div className="spacer" />
              <a
                href={`/api/collections/${activeColl.id}/download`}
                className="c-btn-chip"
                style={{ textDecoration: 'none' }}
              >
                <Download size={14} />
                <span>打包下载</span>
              </a>
              {isAdmin ? (
                <button
                  type="button"
                  className="c-btn-chip danger"
                  onClick={() => void handleDeleteCollection(activeColl)}
                >
                  <Trash2 size={14} />
                  <span>删除</span>
                </button>
              ) : null}
            </div>

            {/* Aliases */}
            <div className="c-slot" style={{ marginBottom: 14 }}>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
                <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-muted)' }}>别名</span>
                {activeColl.aliases.length === 0 ? (
                  <span style={{ fontSize: 12, color: 'var(--ink-muted)' }}>无</span>
                ) : (
                  activeColl.aliases.map((al) => (
                    <span key={al} className="c-badge brand">
                      {al}
                      {isAdmin ? (
                        <button
                          type="button"
                          onClick={() => void handleRemoveAlias(al)}
                          style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'inherit' }}
                        >
                          <X size={12} />
                        </button>
                      ) : null}
                    </span>
                  ))
                )}
                {isAdmin ? (
                  <div style={{ display: 'inline-flex', gap: 6, marginLeft: 'auto' }}>
                    <input
                      className="c-input"
                      style={{ width: 140, padding: '4px 8px', fontSize: 13 }}
                      value={aliasInput}
                      placeholder="新增别名"
                      onChange={(e) => setAliasInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') void handleAddAlias();
                      }}
                    />
                    <button type="button" className="c-btn-chip" onClick={() => void handleAddAlias()}>
                      <Plus size={13} />
                    </button>
                  </div>
                ) : null}
              </div>
            </div>

            {isAdmin ? (
              <div className="a2ui-row" style={{ marginBottom: 16 }}>
                <div
                  className={`dropzone ${dragOver ? 'over' : ''}`}
                  onClick={() => fileInputRef.current?.click()}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragOver(true);
                  }}
                  onDragLeave={() => setDragOver(false)}
                  onDrop={(e) => {
                    e.preventDefault();
                    setDragOver(false);
                    void handleUploadFiles(e.dataTransfer.files);
                  }}
                >
                  <Upload size={20} style={{ color: 'var(--brand)', marginBottom: 6 }} />
                  <div style={{ fontWeight: 600, color: 'var(--ink-deep)', fontSize: 14 }}>拖拽图片、点击上传或 Ctrl+V 直接粘贴入库</div>
                  <input
                    ref={fileInputRef}
                    type="file"
                    multiple
                    accept="image/*"
                    hidden
                    onChange={(e) => {
                      if (e.target.files) void handleUploadFiles(e.target.files);
                      e.target.value = '';
                    }}
                  />
                </div>

                <div className="c-section" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <label className="c-label" style={{ marginBottom: 0 }}>加入已有语录序号</label>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <input
                      className="c-input"
                      value={seqInput}
                      placeholder="例如 12"
                      onChange={(e) => setSeqInput(e.target.value)}
                    />
                    <button type="button" className="c-btn-cta" onClick={() => void handleAddRecordSeq()}>
                      <Link2 size={14} />
                      <span>关联</span>
                    </button>
                  </div>
                </div>
              </div>
            ) : null}

            {items.length === 0 ? (
              <div style={{ textAlign: 'center', padding: 36, color: 'var(--ink-muted)' }}>合集暂无条目</div>
            ) : (
              <div className="media-grid">
                {items.map((it) => (
                  <div key={it.id} className="record-tile">
                    {it.kind === 'image' ? (
                      <div className="thumb-frame" onClick={() => setPreviewImg(it.original_url)}>
                        <img src={it.thumb_url} alt={`item-${it.id}`} loading="lazy" />
                      </div>
                    ) : (
                      <div className="quote-snippet">{it.content || '(文本条目)'}</div>
                    )}
                    <div className="feed-meta">
                      <span className="tabular">{it.seq > 0 ? `#${it.seq}` : `ID ${it.id}`}</span>
                      {isAdmin ? (
                        <button
                          type="button"
                          className="feed-btn danger"
                          style={{ padding: '3px 7px' }}
                          onClick={() => void handleRemoveItem(it.id)}
                          title="移除"
                        >
                          <Trash2 size={13} />
                        </button>
                      ) : null}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </>
        ) : (
          <div style={{ textAlign: 'center', padding: 48, color: 'var(--ink-muted)' }}>选择或新建一个合集</div>
        )}
      </div>

      {createOpen ? (
        <div className="modal-backdrop" onClick={() => setCreateOpen(false)}>
          <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <strong style={{ color: 'var(--ink-deep)' }}>新建合集</strong>
              <button type="button" className="c-btn-chip" onClick={() => setCreateOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="a2ui-col">
              <div>
                <label className="c-label">类型</label>
                <div style={{ display: 'flex', gap: 8 }}>
                  <button
                    type="button"
                    className={`c-btn-chip ${newKind === 'custom' ? 'active' : ''}`}
                    style={{ flex: 1 }}
                    onClick={() => setNewKind('custom')}
                  >
                    自定义合集 (custom)
                  </button>
                  <button
                    type="button"
                    className={`c-btn-chip ${newKind === 'person' ? 'active' : ''}`}
                    style={{ flex: 1 }}
                    onClick={() => setNewKind('person')}
                  >
                    人物语录 (person)
                  </button>
                </div>
              </div>
              <div>
                <label className="c-label">合集名称</label>
                <input
                  className="c-input"
                  value={newName}
                  placeholder="demo_collection"
                  onChange={(e) => setNewName(e.target.value)}
                />
              </div>
              {newKind === 'person' ? (
                <div>
                  <label className="c-label">绑定账号</label>
                  <input
                    className="c-input"
                    value={newAccount}
                    placeholder="u001"
                    onChange={(e) => setNewAccount(e.target.value)}
                  />
                </div>
              ) : null}
              <button type="button" className="c-btn-cta" onClick={() => void handleCreate()}>
                创建
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {(() => {
        const gallery = items.filter((it) => it.kind === 'image' && it.original_url).map((it) => it.original_url);
        const curIdx = previewImg ? gallery.indexOf(previewImg) : -1;
        const canNav = curIdx >= 0 && gallery.length > 1;
        return (
          <Lightbox
            src={previewImg}
            alt="合集大图"
            onClose={() => setPreviewImg(null)}
            onPrev={canNav ? () => setPreviewImg(gallery[(curIdx - 1 + gallery.length) % gallery.length]) : undefined}
            onNext={canNav ? () => setPreviewImg(gallery[(curIdx + 1) % gallery.length]) : undefined}
            counter={canNav ? `${curIdx + 1} / ${gallery.length}` : undefined}
          />
        );
      })()}
    </div>
  );
};
