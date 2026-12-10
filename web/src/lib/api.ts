export interface AuthStatus {
  role: 'guest' | 'admin';
  is_admin: boolean;
  is_loopback?: boolean;
  auto_admin_loopback?: boolean;
  allow_guest_edit_remark?: boolean;
  debug_mode: boolean;
  allow_debug_quick_admin: boolean;
}

async function handleResponse<T>(resp: Response): Promise<T> {
  if (!resp.ok) {
    let message = `请求失败 (${resp.status})`;
    try {
      const data = await resp.json();
      if (data && typeof data.detail === 'string') {
        message = data.detail;
      }
    } catch {
      // ignore json parse failure
    }
    throw new Error(message);
  }
  return resp.json() as Promise<T>;
}

export async function apiGet<T>(url: string): Promise<T> {
  const resp = await fetch(url, { credentials: 'include' });
  return handleResponse<T>(resp);
}

export async function apiJson<T>(url: string, method: 'POST' | 'PUT' | 'PATCH' | 'DELETE', body?: unknown): Promise<T> {
  const resp = await fetch(url, {
    method,
    credentials: 'include',
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  return handleResponse<T>(resp);
}

export async function apiForm<T>(url: string, formData: FormData): Promise<T> {
  const resp = await fetch(url, {
    method: 'POST',
    credentials: 'include',
    body: formData,
  });
  return handleResponse<T>(resp);
}

export function formatMsTime(ms: number, fallback = ''): string {
  if (!ms || ms <= 0) return fallback;
  const sec = ms >= 10_000_000_000 ? ms : ms * 1000;
  const d = new Date(sec);
  if (Number.isNaN(d.getTime())) return fallback;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
