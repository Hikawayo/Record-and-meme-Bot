import React, { useEffect, useRef, useState } from 'react';
import {
  AtSign,
  Code2,
  Image as ImageIcon,
  Reply,
  Send,
  Trash2,
  X,
} from 'lucide-react';
import { apiForm, apiGet, apiJson, formatMsTime } from '../lib/api';

interface SimMember {
  user_id: string;
  nickname: string;
  role: string;
}

interface SimMessage {
  id: string;
  direction: 'in' | 'out' | 'system';
  chat_id: string;
  sender_id: string;
  sender_name: string;
  timestamp_ms: number;
  kind: 'text' | 'image';
  text: string;
  image_url: string;
  reply_to_id: string;
  reply_preview: string;
  at_users: Array<{ user_id: string; nickname: string }>;
  recalled: boolean;
  throttle_notice_ms: number;
}

interface SimulatorTabProps {
  onToast: (msg: string) => void;
}

const SAMPLE_BRIDGE_JSON = JSON.stringify(
  {
    event_id: 'evt_replay_01',
    event_type: 'message',
    timestamp: Math.floor(Date.now() / 1000),
    chat_type: 'group',
    chat_id: 'group_demo_01',
    message_id: 'msg_replay_01',
    sender: { user_id: 'u001', nickname: 'Alice', avatar_path: '' },
    reply_to: null,
    segments: [{ type: 'text', text: '/排行榜 5' }],
  },
  null,
  2,
);

const QUICK_COMMANDS = ['/help', '/随机', '/随机图片', '/排行榜', '/表情列表', '/查额度', '/随机表情'];

export const SimulatorTab: React.FC<SimulatorTabProps> = ({ onToast }) => {
  const [members, setMembers] = useState<SimMember[]>([]);
  const [messages, setMessages] = useState<SimMessage[]>([]);
  const [minIntervalMs, setMinIntervalMs] = useState(6000);
  const [senderId, setSenderId] = useState('u001');
  const [atIds, setAtIds] = useState<string[]>([]);
  const [replyTarget, setReplyTarget] = useState<SimMessage | null>(null);
  const [text, setText] = useState('');
  const [imageFile, setImageFile] = useState<File | null>(null);
  const [sending, setSending] = useState(false);
  const [jsonOpen, setJsonOpen] = useState(false);
  const [rawJson, setRawJson] = useState(SAMPLE_BRIDGE_JSON);

  const timelineRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    let closed = false;
    void apiGet<{
      members: SimMember[];
      messages: SimMessage[];
      min_send_interval_ms: number;
    }>('/api/simulator/state')
      .then((st) => {
        if (closed) return;
        setMembers(st.members);
        setMessages(st.messages);
        setMinIntervalMs(st.min_send_interval_ms);
      })
      .catch((err) => onToast(err instanceof Error ? err.message : '加载模拟器失败'));

    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws';
    const ws = new WebSocket(`${proto}://${window.location.host}/ws/simulator`);
    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.type === 'snapshot' && data.state) {
          setMembers(data.state.members || []);
          setMessages(data.state.messages || []);
        } else if (data.type === 'message' && data.message) {
          setMessages((prev) => {
            if (prev.some((m) => m.id === data.message.id)) return prev;
            return [...prev, data.message];
          });
        } else if (data.type === 'recall' && data.message_id) {
          setMessages((prev) =>
            prev.map((m) => (m.id === data.message_id ? { ...m, recalled: true } : m)),
          );
        }
      } catch {
        // ignore malformed ws frames
      }
    };

    return () => {
      closed = true;
      ws.close();
    };
  }, [onToast]);

  useEffect(() => {
    const el = timelineRef.current;
    if (el) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages]);

  const toggleAt = (uid: string) => {
    setAtIds((prev) => (prev.includes(uid) ? prev.filter((x) => x !== uid) : [...prev, uid]));
  };

  const handleSend = async (overrideText?: string) => {
    const content = overrideText !== undefined ? overrideText : text;
    if (!content.trim() && !imageFile) return;
    setSending(true);
    try {
      const form = new FormData();
      form.append('sender_id', senderId);
      form.append('text', content);
      form.append('at_user_ids_json', JSON.stringify(atIds));
      if (replyTarget) form.append('reply_to_id', replyTarget.id);
      if (imageFile) form.append('image', imageFile);

      await apiForm('/api/simulator/send', form);
      if (overrideText === undefined) setText('');
      setImageFile(null);
      setAtIds([]);
      setReplyTarget(null);
    } catch (err) {
      onToast(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleReplayJson = async () => {
    try {
      const parsed = JSON.parse(rawJson);
      await apiJson('/api/simulator/replay-json', 'POST', { payload: parsed });
      setJsonOpen(false);
      onToast('标准事件 JSON 回放已执行');
    } catch (err) {
      onToast(err instanceof Error ? err.message : 'JSON 解析或回放失败');
    }
  };

  const handleClear = async () => {
    await apiJson('/api/simulator/clear', 'POST');
    setMessages([]);
    setReplyTarget(null);
  };

  return (
    <div className="a2ui-col" style={{ gap: 14 }}>
      <div className="c-section">
        <div className="toolbar" style={{ marginBottom: 0 }}>
          <span style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink-muted)' }}>当前发言角色</span>
          {members.map((m) => (
            <button
              key={m.user_id}
              type="button"
              className={`c-btn-chip ${senderId === m.user_id ? 'active' : ''}`}
              onClick={() => setSenderId(m.user_id)}
            >
              {m.nickname} ({m.user_id})
            </button>
          ))}
          <div className="spacer" />
          <span className="c-badge warm tabular">节流提示 {minIntervalMs}ms</span>
          <button type="button" className="c-btn-chip" onClick={() => setJsonOpen(true)}>
            <Code2 size={14} />
            <span>JSON 回放</span>
          </button>
          <button type="button" className="c-btn-chip danger" onClick={() => void handleClear()}>
            <Trash2 size={14} />
          </button>
        </div>
      </div>

      <div className="chat-stage">
        <div ref={timelineRef} className="chat-timeline">
          {messages.length === 0 ? (
            <div style={{ textAlign: 'center', margin: 'auto', color: 'var(--ink-muted)', fontSize: 14 }}>
              离线虚拟群聊已就绪，点击任意消息可引用回复
            </div>
          ) : (
            messages.map((m) => (
              <div key={m.id} className={`chat-row ${m.direction}`}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 12, color: 'var(--ink-muted)' }}>
                  <strong style={{ color: 'var(--ink-deep)' }}>{m.sender_name}</strong>
                  <span className="tabular">{formatMsTime(m.timestamp_ms)}</span>
                  {m.throttle_notice_ms > 0 ? (
                    <span className="c-badge warm tabular">实盘将节流 {m.throttle_notice_ms}ms</span>
                  ) : null}
                  {m.recalled ? <span className="c-badge danger">已自动撤回</span> : null}
                  {m.direction === 'in' ? (
                    <button
                      type="button"
                      className="c-btn-chip"
                      style={{ padding: '1px 8px', fontSize: 11 }}
                      onClick={() => setReplyTarget(m)}
                    >
                      <Reply size={11} />
                      <span>引用</span>
                    </button>
                  ) : null}
                </div>

                <div className={`chat-bubble ${m.recalled ? 'recalled' : ''}`}>
                  {m.reply_preview ? (
                    <div
                      style={{
                        fontSize: 12,
                        color: 'var(--ink-muted)',
                        borderLeft: '3px solid var(--brand)',
                        paddingLeft: 8,
                        marginBottom: 6,
                      }}
                    >
                      引用 {m.reply_preview}
                    </div>
                  ) : null}
                  {m.at_users.length > 0 ? (
                    <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap', marginBottom: 4 }}>
                      {m.at_users.map((u) => (
                        <span key={u.user_id} className="c-badge brand">
                          @{u.nickname}
                        </span>
                      ))}
                    </div>
                  ) : null}
                  {m.kind === 'image' && m.image_url ? (
                    <img
                      src={m.image_url}
                      alt="sim-media"
                      style={{ maxWidth: 340, maxHeight: 360, borderRadius: 10, display: 'block' }}
                    />
                  ) : null}
                  {m.text ? <div style={{ marginTop: m.image_url ? 6 : 0 }}>{m.text}</div> : null}
                </div>
              </div>
            ))
          )}
        </div>

        <div className="chat-composer">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
            {QUICK_COMMANDS.map((cmd) => (
              <button
                key={cmd}
                type="button"
                className="c-btn-chip"
                style={{ padding: '3px 10px', fontSize: 12 }}
                onClick={() => void handleSend(cmd)}
              >
                {cmd}
              </button>
            ))}
            {replyTarget ? (
              <span className="c-badge brand">
                引用 {replyTarget.sender_name}：{replyTarget.text.slice(0, 16) || '[图片]'}
                <button
                  type="button"
                  onClick={() => setReplyTarget(null)}
                  style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'inherit' }}
                >
                  <X size={12} />
                </button>
              </span>
            ) : null}
            {imageFile ? (
              <span className="c-badge warm">
                图片：{imageFile.name}
                <button
                  type="button"
                  onClick={() => setImageFile(null)}
                  style={{ background: 'none', border: 'none', padding: 0, cursor: 'pointer', color: 'inherit' }}
                >
                  <X size={12} />
                </button>
              </span>
            ) : null}
          </div>

          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
            <span style={{ fontSize: 12, color: 'var(--ink-muted)', display: 'inline-flex', alignItems: 'center', gap: 3 }}>
              <AtSign size={12} />
            </span>
            {members.map((m) => (
              <button
                key={`at-${m.user_id}`}
                type="button"
                className={`c-btn-chip ${atIds.includes(m.user_id) ? 'active' : ''}`}
                style={{ padding: '2px 8px', fontSize: 12 }}
                onClick={() => toggleAt(m.user_id)}
              >
                @{m.nickname}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              void handleSend();
            }}
            style={{ display: 'flex', gap: 8 }}
          >
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              hidden
              onChange={(e) => {
                setImageFile(e.target.files?.[0] || null);
                e.target.value = '';
              }}
            />
            <button type="button" className="c-btn-chip" onClick={() => fileRef.current?.click()}>
              <ImageIcon size={16} />
            </button>
            <input
              className="c-input"
              value={text}
              placeholder="输入群聊消息或指令（引用后可发：记录这个 / 记录这张 纯图片 / /添加合集 demo）"
              onChange={(e) => setText(e.target.value)}
            />
            <button type="submit" className="c-btn-cta" disabled={sending}>
              <Send size={15} />
              <span>发送</span>
            </button>
          </form>
        </div>
      </div>

      {jsonOpen ? (
        <div className="modal-backdrop" onClick={() => setJsonOpen(false)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <strong style={{ color: 'var(--ink-deep)' }}>标准 Bridge 事件 JSON 回放</strong>
              <button type="button" className="c-btn-chip" onClick={() => setJsonOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <textarea
              className="c-textarea tabular"
              rows={13}
              value={rawJson}
              onChange={(e) => setRawJson(e.target.value)}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 }}>
              <button type="button" className="c-btn-chip" onClick={() => setRawJson(SAMPLE_BRIDGE_JSON)}>
                重置示例
              </button>
              <button type="button" className="c-btn-cta" onClick={() => void handleReplayJson()}>
                执行回放
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
};
