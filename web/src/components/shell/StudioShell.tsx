import React, { useEffect, useRef, useState } from 'react';
import {
  Activity,
  BookMarked,
  FolderHeart,
  Lock,
  LogOut,
  MessageSquareCode,
  Palette,
  Settings,
  Smile,
  X,
} from 'lucide-react';
import { AuthStatus, apiJson } from '../../lib/api';
import { STUDIO_THEMES, applyStudioTheme, getSavedTheme } from '../../lib/themes';

export type TabKey = 'records' | 'memes' | 'collections' | 'health' | 'settings' | 'simulator';

interface NavDef {
  key: TabKey;
  label: string;
  icon: React.ReactNode;
  adminOnly?: boolean;
  debugOnly?: boolean;
}

const NAV_ITEMS: NavDef[] = [
  { key: 'records', label: '记录', icon: <BookMarked size={15} /> },
  { key: 'memes', label: '表情库', icon: <Smile size={15} /> },
  { key: 'collections', label: '合集', icon: <FolderHeart size={15} /> },
  { key: 'health', label: '健康', icon: <Activity size={15} />, adminOnly: true },
  { key: 'settings', label: '设置', icon: <Settings size={15} />, adminOnly: true },
  { key: 'simulator', label: '模拟群聊', icon: <MessageSquareCode size={15} />, adminOnly: true, debugOnly: true },
];

interface StudioShellProps {
  activeTab: TabKey;
  onSelectTab: (tab: TabKey) => void;
  auth: AuthStatus;
  onAuthUpdated: () => Promise<void>;
  onToast: (msg: string) => void;
  leaving: boolean;
  children: React.ReactNode;
}

export const StudioShell: React.FC<StudioShellProps> = ({
  activeTab,
  onSelectTab,
  auth,
  onAuthUpdated,
  onToast,
  leaving,
  children,
}) => {
  const [themeId, setThemeId] = useState<string>(() => getSavedTheme());
  const [themeModalOpen, setThemeModalOpen] = useState(false);
  const [loginModalOpen, setLoginModalOpen] = useState(false);
  const [password, setPassword] = useState('');
  const [loginBusy, setLoginBusy] = useState(false);
  const [barsHidden, setBarsHidden] = useState(false);

  const lastScrollY = useRef(0);

  // Sync mobile top-bar & floating-island nav hide/show on scroll (<= 860px only)
  useEffect(() => {
    setBarsHidden(false);
    lastScrollY.current = window.scrollY;
  }, [activeTab]);

  useEffect(() => {
    const mq = window.matchMedia('(max-width: 860px)');
    const onScroll = () => {
      if (!mq.matches) {
        setBarsHidden(false);
        return;
      }
      const cur = window.scrollY;
      if (cur <= 8) {
        setBarsHidden(false);
        lastScrollY.current = cur;
        return;
      }
      const delta = cur - lastScrollY.current;
      if (delta >= 10) {
        setBarsHidden(true);
        lastScrollY.current = cur;
      } else if (delta <= -10) {
        setBarsHidden(false);
        lastScrollY.current = cur;
      }
    };
    const onMediaChange = () => {
      if (!mq.matches) setBarsHidden(false);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    mq.addEventListener('change', onMediaChange);
    return () => {
      window.removeEventListener('scroll', onScroll);
      mq.removeEventListener('change', onMediaChange);
    };
  }, []);

  const visibleTabs = NAV_ITEMS.filter((item) => {
    if (item.adminOnly && !auth.is_admin) return false;
    if (item.debugOnly && !auth.debug_mode) return false;
    return true;
  });

  const handleSelectTheme = (id: string) => {
    setThemeId(id);
    applyStudioTheme(id);
  };

  const handleLogin = async (quickDebug = false) => {
    setLoginBusy(true);
    try {
      await apiJson('/api/auth/login', 'POST', quickDebug ? { quick_debug: true } : { password });
      setPassword('');
      setLoginModalOpen(false);
      await onAuthUpdated();
      onToast('已切换为管理员模式');
    } catch (err) {
      onToast(err instanceof Error ? err.message : '登录失败');
    } finally {
      setLoginBusy(false);
    }
  };

  const handleLogout = async () => {
    await apiJson('/api/auth/logout', 'POST');
    await onAuthUpdated();
    onToast('已退出管理员模式');
  };

  return (
    <div className="studio-shell">
      <header className="studio-header">
        <div className="studio-header-inner">
          {/* .top-bar is display:contents on desktop, fixed top on mobile so <header> never uses transform */}
          <div className={`top-bar ${barsHidden ? 'bars-hidden' : ''}`}>
            <div className="brand-mark">
              <span className="brand-dot">
                <BookMarked size={15} />
              </span>
              <span>Record-and-meme-Bot</span>
            </div>

            <div className="header-actions">
              <button
                type="button"
                className="c-btn-chip"
                onClick={() => setThemeModalOpen(true)}
                aria-label="切换主题"
              >
                <Palette size={15} />
                <span>主题</span>
              </button>

              {auth.is_admin ? (
                auth.auto_admin_loopback ? (
                  <span className="c-btn-chip active" style={{ cursor: 'default' }}>
                    <span>本机管理员</span>
                  </span>
                ) : (
                  <button type="button" className="c-btn-chip active" onClick={handleLogout}>
                    <LogOut size={15} />
                    <span>管理员</span>
                  </button>
                )
              ) : (
                <button type="button" className="c-btn-chip" onClick={() => setLoginModalOpen(true)}>
                  <Lock size={15} />
                  <span>登录</span>
                </button>
              )}
            </div>
          </div>

          <nav className={`studio-nav ${barsHidden ? 'bars-hidden' : ''}`} aria-label="主导航">
            {visibleTabs.map((item) => (
              <button
                key={item.key}
                type="button"
                className={`nav-chip ${activeTab === item.key ? 'active' : ''}`}
                onClick={() => onSelectTab(item.key)}
              >
                {item.icon}
                <span>{item.label}</span>
              </button>
            ))}
          </nav>
        </div>
      </header>

      <main className="studio-main">
        <div key={activeTab} className={`view-stage ${leaving ? 'leaving' : ''}`}>
          {children}
        </div>
      </main>

      <footer className="studio-footer">
        <div className="studio-footer-inner">
          <span>Record-and-meme-Bot V1</span>
          <span className="tabular">{auth.is_admin ? '管理员视图' : '访客只读'}</span>
        </div>
      </footer>

      {themeModalOpen ? (
        <div className="modal-backdrop" onClick={() => setThemeModalOpen(false)}>
          <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong style={{ fontSize: 16, color: 'var(--ink-deep)' }}>切换主题</strong>
              <button type="button" className="c-btn-chip" onClick={() => setThemeModalOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <div className="theme-grid">
              {STUDIO_THEMES.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  className={`theme-swatch-btn ${themeId === t.id ? 'active' : ''}`}
                  onClick={() => handleSelectTheme(t.id)}
                >
                  <span className="swatch-dots">
                    {t.swatches.map((hex, i) => (
                      <span key={i} className="swatch-dot" style={{ backgroundColor: hex }} />
                    ))}
                  </span>
                  <span>{t.label}</span>
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : null}

      {loginModalOpen ? (
        <div className="modal-backdrop" onClick={() => setLoginModalOpen(false)}>
          <div className="modal-card compact" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
              <strong style={{ fontSize: 16, color: 'var(--ink-deep)' }}>管理员登录</strong>
              <button type="button" className="c-btn-chip" onClick={() => setLoginModalOpen(false)}>
                <X size={15} />
              </button>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void handleLogin(false);
              }}
              className="a2ui-col"
            >
              <div>
                <label className="c-label">管理员口令</label>
                <input
                  className="c-input"
                  type="password"
                  value={password}
                  autoFocus
                  placeholder="输入 data/config.toml 中的口令"
                  onChange={(e) => setPassword(e.target.value)}
                />
              </div>
              <div style={{ display: 'flex', gap: 10 }}>
                <button type="submit" className="c-btn-cta" disabled={loginBusy} style={{ flex: 1 }}>
                  登录
                </button>
                {auth.allow_debug_quick_admin ? (
                  <button
                    type="button"
                    className="c-btn-chip"
                    disabled={loginBusy}
                    onClick={() => void handleLogin(true)}
                  >
                    调试快捷登录
                  </button>
                ) : null}
              </div>
            </form>
          </div>
        </div>
      ) : null}
    </div>
  );
};
