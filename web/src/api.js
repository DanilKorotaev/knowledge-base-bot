const STORAGE_KEY = "kb_web_auth";

export function loadAuth() {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  } catch {
    return null;
  }
}

export function saveAuth(session) {
  if (session) localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
  else localStorage.removeItem(STORAGE_KEY);
}

function errorMessage(data, status) {
  return data?.error?.message || data?.detail || `Ошибка ${status}`;
}

let refreshInFlight = null;

function loseAuth() {
  saveAuth(null);
  window.dispatchEvent(new Event("kb-auth-lost"));
}

async function refreshSession(hint) {
  if (!refreshInFlight) {
    refreshInFlight = (async () => {
      const current = loadAuth() || hint;
      const token = current?.refresh_token;
      if (!token) throw new Error("Сессия истекла. Войдите снова.");
      const refreshed = await fetch("/api/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: token }),
      });
      if (!refreshed.ok) {
        const latest = loadAuth();
        if (!latest || latest.refresh_token === token) loseAuth();
        throw new Error("Сессия истекла. Войдите снова.");
      }
      const next = await refreshed.json();
      const base = loadAuth() || current;
      const saved = { ...base, ...next, mode: base.mode };
      saveAuth(saved);
      return saved;
    })().finally(() => {
      refreshInFlight = null;
    });
  }
  return refreshInFlight;
}

export async function api(path, options = {}, session = loadAuth()) {
  const headers = { ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  if (session?.access_token) headers.Authorization = `Bearer ${session.access_token}`;
  if (options.structuredUi !== false) headers["X-KB-Structured-UI"] = "1";

  let response = await fetch(path, { ...options, headers });
  if (response.status === 401 && !options._retried && (loadAuth()?.refresh_token || session?.refresh_token)) {
    try {
      const saved = await refreshSession(loadAuth() || session);
      return api(path, { ...options, _retried: true }, saved);
    } catch (error) {
      const failure = new Error(error.message || "Сессия истекла. Войдите снова.");
      failure.status = 401;
      throw failure;
    }
  }
  const text = await response.text();
  let data = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  if (!response.ok) {
    const error = new Error(errorMessage(data, response.status));
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

export async function apiBlob(path, session = loadAuth(), retried = false) {
  const headers = {};
  if (session?.access_token) headers.Authorization = `Bearer ${session.access_token}`;
  let response = await fetch(path, { headers });
  if (response.status === 401 && !retried && (loadAuth()?.refresh_token || session?.refresh_token)) {
    const saved = await refreshSession(loadAuth() || session);
    return apiBlob(path, saved, true);
  }
  if (!response.ok) throw new Error(`Ошибка ${response.status}`);
  return response.blob();
}
