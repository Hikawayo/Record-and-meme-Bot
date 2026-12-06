import React, { useCallback, useEffect, useState } from 'react';
import { Activity, Database, HardDrive, RefreshCw, RotateCcw, Server, Trash2, Wifi, WifiOff } from 'lucide-react';
import { apiGet, apiJson } from '../lib/api';

interface HealthPayload {
  version: string;
  uptime_seconds: number;
  schema_version: number;
  quiet_hours_active: boolean;
  bridge: {
    enabled: boolean;
    ws_url: string;
    ops_base_url: string;
    ws_connected: boolean;
    paused: boolean;
    dry_run: boolean;
    queue_size: number;
    min_send_interval_ms: number;
    next_send_wait_ms: number;
    reconnect_attempts: number;
    last_error: string;
    total_events_received: number;
    total_actions_sent: number;
  };
  meme_engine: {
    base_url: string;
    using_mock: boolean;
    engine_online: boolean;
    total_templates: number;
    enabled_templates: number;
  };
  quotas: Array<{
    account: string;
    display_name: string;
    used: number;
    limit: number;
    remaining: number;
    reset_in_seconds: number;
    reset_at: string;
  }>;
}

interface HealthTabProps {
  onToast: (msg: string) => void;
}

const OPS_ACTIONS = [
  { key: 'status', label: 'Bridge 状态' },
  { key: 'health', label: '健康检查' },
  { key: 'reload', label: '重载配置' },
  { key: 'reconnect', label: '重连通道' },
  { key: 'restart_upstream', label: '重启上游' },
] as const;

function formatUptime(sec: number): string {
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return `${h}h ${m}m ${s}s`;
}

export const HealthTab: React.FC<HealthTabProps> = ({ onToast }) => {
  const [data, setData] = useState<HealthPayload | null>(null);
  const [opsResult, setOpsResult] = useState<Record<string, unknown> | null>(null);
  const [opsBusy, setOpsBusy] = useState('');
  const [audit, setAudit] = useState<{
    orphan_count: number;
    orphan_bytes: number;
    thumbnail_count: number;
    thumbnail_bytes: number;
    suspected_duplicates_count: number;
    suspected_duplicates: Array<{ seq_a: number; seq_b: number; phash_dist: number; dhash_dist: number }>;
    db_backups: Array<{ filename: string; size: number; mtime: number }>;
  } | null>(null);
  const [auditBusy, setAuditBusy] = useState(false);

  const loadAudit = useCallback(async () => {
    setAuditBusy(true);
    try {
      const res = await apiGet<NonNullable<typeof audit>>('/api/health/storage-audit');
      setAudit(res);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '存储体检失败');
    } finally {
      setAuditBusy(false);
    }
  }, [onToast]);

  const handleCleanup = async (cleanOrphans: boolean, cleanThumbnails: boolean) => {
    setAuditBusy(true);
    try {
      const res = await apiJson<{ removed_orphans: number; removed_thumbnails: number; freed_bytes: number }>(
        '/api/health/storage-cleanup',
        'POST',
        { clean_orphans: cleanOrphans, clean_thumbnails: cleanThumbnails },
      );
      onToast(
        `清理完成：孤儿文件 ${res.removed_orphans}，缩略图 ${res.removed_thumbnails}（释放 ${Math.round(res.freed_bytes / 1024)} KB）`,
      );
      await loadAudit();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '清理失败');
    } finally {
      setAuditBusy(false);
    }
  };

  const handleManualBackup = async () => {
    setAuditBusy(true);
    try {
      const res = await apiJson<{ filename: string; size: number }>('/api/health/db-backup', 'POST');
      onToast(`数据库热备完成：${res.filename}`);
      await loadAudit();
    } catch (err) {
      onToast(err instanceof Error ? err.message : '热备失败');
    } finally {
      setAuditBusy(false);
    }
  };

  const loadHealth = useCallback(async () => {
    try {
      const res = await apiGet<HealthPayload>('/api/health');
      setData(res);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '读取运行状态失败');
    }
  }, [onToast]);

  useEffect(() => {
    void loadHealth();
    const timer = window.setInterval(() => void loadHealth(), 5000);
    return () => window.clearInterval(timer);
  }, [loadHealth]);

  const callBridgeOps = async (op: string) => {
    if (op === 'restart_upstream' && !window.confirm('确认重启上游通道进程？')) {
      return;
    }
    setOpsBusy(op);
    try {
      const payload = op === 'restart_upstream' ? { confirm: true } : undefined;
      const res = await apiJson<Record<string, unknown>>(`/api/health/bridge-ops/${op}`, 'POST', payload);
      setOpsResult(res);
      onToast(res.ok ? `Bridge ${op} 执行成功` : `Bridge ${op} 未响应`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '调用运维接口失败');
    } finally {
      setOpsBusy('');
    }
  };

  if (!data) {
    return <div className="c-card">正在读取健康数据…</div>;
  }

  return (
    <div className="a2ui-col" style={{ gap: 18 }}>
      <div className="stats-strip" style={{ marginBottom: 0 }}>
        <div className="metric-card">
          <div className="metric-label">Bridge WS</div>
          <div className={`metric-value ${data.bridge.ws_connected ? 'brand' : 'danger'}`} style={{ fontSize: 18, display: 'flex', alignItems: 'center', gap: 6 }}>
            {data.bridge.ws_connected ? <Wifi size={18} /> : <WifiOff size={18} />}
            <span>{data.bridge.ws_connected ? '已连接' : '离线'}</span>
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">发送队列 / 节流</div>
          <div className="metric-value">
            {data.bridge.queue_size}
            <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-muted)', marginLeft: 8 }}>
              {data.bridge.min_send_interval_ms}ms
            </span>
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">累计收 / 发</div>
          <div className="metric-value brand">
            {data.bridge.total_events_received} / {data.bridge.total_actions_sent}
          </div>
        </div>
        <div className="metric-card">
          <div className="metric-label">运行时长</div>
          <div className="metric-value" style={{ fontSize: 18 }}>
            {formatUptime(data.uptime_seconds)}
          </div>
        </div>
      </div>

      <div className="a2ui-row">
        <div className="c-card">
          <div className="toolbar" style={{ marginBottom: 12 }}>
            <strong style={{ color: 'var(--ink-deep)', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Server size={16} />
              <span>Chat Bridge HTTP 运维控制</span>
            </strong>
            <div className="spacer" />
            <button type="button" className="c-btn-chip" onClick={() => void loadHealth()}>
              <RefreshCw size={14} />
            </button>
          </div>

          <div style={{ fontSize: 13, color: 'var(--ink-muted)', marginBottom: 12 }}>
            WS：{data.bridge.ws_url} · Ops：{data.bridge.ops_base_url}
          </div>

          <div className="toolbar">
            {OPS_ACTIONS.map((op) => (
              <button
                key={op.key}
                type="button"
                className={op.key === 'restart_upstream' ? 'c-btn-chip danger' : 'c-btn-chip'}
                disabled={opsBusy === op.key}
                onClick={() => void callBridgeOps(op.key)}
              >
                <RotateCcw size={13} />
                <span>{op.label}</span>
              </button>
            ))}
          </div>

          {data.bridge.last_error ? (
            <div className="c-slot" style={{ marginBottom: 10, color: 'var(--danger)', fontSize: 13 }}>
              最近连接异常：{data.bridge.last_error}（重试 {data.bridge.reconnect_attempts} 次）
            </div>
          ) : null}

          {opsResult ? (
            <pre
              className="c-slot tabular"
              style={{ margin: 0, fontSize: 12, overflowX: 'auto', maxHeight: 220 }}
            >
              {JSON.stringify(opsResult, null, 2)}
            </pre>
          ) : null}
        </div>

        <div className="c-card">
          <div className="toolbar" style={{ marginBottom: 12 }}>
            <strong style={{ color: 'var(--ink-deep)', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
              <Activity size={16} />
              <span>运行摘要与限额统计</span>
            </strong>
            <div className="spacer" />
            <span className="c-badge brand">Schema v{data.schema_version}</span>
            {data.bridge.dry_run ? <span className="c-badge warm">Dry-Run</span> : null}
            {data.bridge.paused ? <span className="c-badge danger">已暂停</span> : null}
          </div>

          {data.quotas.length === 0 ? (
            <div className="c-section" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
              当前滑动窗口内暂无表情限额消耗记录
            </div>
          ) : (
            <table className="c-table">
              <thead>
                <tr>
                  <th>成员</th>
                  <th>已用 / 限额</th>
                  <th>恢复时间</th>
                </tr>
              </thead>
              <tbody>
                {data.quotas.map((q) => (
                  <tr key={q.account}>
                    <td>
                      <strong style={{ color: 'var(--ink-deep)' }}>{q.display_name}</strong>{' '}
                      <span style={{ color: 'var(--ink-muted)', fontSize: 12 }}>({q.account})</span>
                    </td>
                    <td className="tabular">
                      {q.used} / {q.limit}
                    </td>
                    <td className="tabular">{q.reset_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="c-card">
        <div className="toolbar" style={{ marginBottom: 12 }}>
          <strong style={{ color: 'var(--ink-deep)', display: 'inline-flex', alignItems: 'center', gap: 6 }}>
            <HardDrive size={16} />
            <span>存储体检与 SQLite 热备</span>
          </strong>
          <div className="spacer" />
          <button type="button" className="c-btn-chip" disabled={auditBusy} onClick={() => void loadAudit()}>
            <RefreshCw size={13} />
            <span>{audit ? '重新体检' : '开始体检'}</span>
          </button>
          <button type="button" className="c-btn-chip" disabled={auditBusy} onClick={() => void handleManualBackup()}>
            <Database size={13} />
            <span>立即热备</span>
          </button>
        </div>

        {audit ? (
          <div className="a2ui-col" style={{ gap: 12 }}>
            <div className="toolbar" style={{ marginBottom: 0 }}>
              <span className="c-badge">孤儿文件：{audit.orphan_count}（{Math.round(audit.orphan_bytes / 1024)} KB）</span>
              <span className="c-badge">缩略图缓存：{audit.thumbnail_count}（{Math.round(audit.thumbnail_bytes / 1024)} KB）</span>
              <span className="c-badge warm">疑似重复图对：{audit.suspected_duplicates_count}</span>
              <span className="c-badge brand">历史热备：{audit.db_backups.length} / 15</span>
              <div className="spacer" />
              {audit.orphan_count > 0 ? (
                <button
                  type="button"
                  className="c-btn-chip danger"
                  disabled={auditBusy}
                  onClick={() => void handleCleanup(true, false)}
                >
                  <Trash2 size={13} />
                  <span>清理孤儿文件</span>
                </button>
              ) : null}
              {audit.thumbnail_count > 0 ? (
                <button
                  type="button"
                  className="c-btn-chip"
                  disabled={auditBusy}
                  onClick={() => void handleCleanup(false, true)}
                >
                  <Trash2 size={13} />
                  <span>清空缩略图</span>
                </button>
              ) : null}
            </div>
            {audit.suspected_duplicates.length > 0 ? (
              <div className="c-slot" style={{ fontSize: 12 }}>
                疑似感知哈希重复：
                {audit.suspected_duplicates
                  .slice(0, 8)
                  .map((d) => `#${d.seq_a}↔#${d.seq_b} (p=${d.phash_dist},d=${d.dhash_dist})`)
                  .join(' · ')}
              </div>
            ) : null}
          </div>
        ) : (
          <div className="c-section" style={{ color: 'var(--ink-muted)', fontSize: 13 }}>
            点击「开始体检」扫描无引用孤儿文件、缩略图缓存、疑似重复感知哈希与 SQLite 滚动热备状态。
          </div>
        )}
      </div>
    </div>
  );
};
