import React, { useCallback, useEffect, useRef, useState } from 'react';
import { StudioShell, TabKey } from './components/shell/StudioShell';
import { AuthStatus, apiGet } from './lib/api';
import { CollectionsTab } from './pages/CollectionsTab';
import { HealthTab } from './pages/HealthTab';
import { MemesTab } from './pages/MemesTab';
import { RecordsTab } from './pages/RecordsTab';
import { SettingsTab } from './pages/SettingsTab';
import { SimulatorTab } from './pages/SimulatorTab';

const DEFAULT_AUTH: AuthStatus = {
  role: 'guest',
  is_admin: false,
  allow_guest_edit_remark: false,
  debug_mode: false,
  allow_debug_quick_admin: false,
};

export const App: React.FC = () => {
  const [auth, setAuth] = useState<AuthStatus>(DEFAULT_AUTH);
  const [activeTab, setActiveTab] = useState<TabKey>('records');
  const [leaving, setLeaving] = useState(false);
  const [toast, setToast] = useState('');
  const toastTimer = useRef<number | null>(null);

  const showToast = useCallback((msg: string) => {
    setToast(msg);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(''), 3200);
  }, []);

  const refreshAuth = useCallback(async () => {
    try {
      const st = await apiGet<AuthStatus>('/api/auth/status');
      setAuth(st);
      setActiveTab((cur) => {
        if (!st.is_admin && (cur === 'health' || cur === 'settings' || cur === 'simulator')) {
          return 'records';
        }
        if (!st.debug_mode && cur === 'simulator') {
          return 'records';
        }
        return cur;
      });
    } catch {
      setAuth(DEFAULT_AUTH);
    }
  }, []);

  useEffect(() => {
    void refreshAuth();
  }, [refreshAuth]);

  const switchTab = (next: TabKey) => {
    if (next === activeTab) return;
    setLeaving(true);
    window.setTimeout(() => {
      setActiveTab(next);
      setLeaving(false);
    }, 95);
  };

  const renderPage = () => {
    switch (activeTab) {
      case 'records':
        return (
          <RecordsTab
            isAdmin={auth.is_admin}
            canEditRemark={auth.is_admin || Boolean(auth.allow_guest_edit_remark)}
            onToast={showToast}
          />
        );
      case 'memes':
        return <MemesTab isAdmin={auth.is_admin} onToast={showToast} />;
      case 'collections':
        return <CollectionsTab isAdmin={auth.is_admin} onToast={showToast} />;
      case 'health':
        return auth.is_admin ? <HealthTab onToast={showToast} /> : null;
      case 'settings':
        return auth.is_admin ? <SettingsTab onToast={showToast} onConfigChanged={refreshAuth} /> : null;
      case 'simulator':
        return auth.is_admin && auth.debug_mode ? <SimulatorTab onToast={showToast} /> : null;
      default:
        return null;
    }
  };

  return (
    <>
      <StudioShell
        activeTab={activeTab}
        onSelectTab={switchTab}
        auth={auth}
        onAuthUpdated={refreshAuth}
        onToast={showToast}
        leaving={leaving}
      >
        {renderPage()}
      </StudioShell>
      {toast ? <div className="toast-banner">{toast}</div> : null}
    </>
  );
};

export default App;
