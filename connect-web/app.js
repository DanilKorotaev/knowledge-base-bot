(() => {
  const store = {
    get access() { return localStorage.getItem("kb_connect_access") || ""; },
    set access(v) { if (v) localStorage.setItem("kb_connect_access", v); else localStorage.removeItem("kb_connect_access"); },
    get refresh() { return localStorage.getItem("kb_connect_refresh") || ""; },
    set refresh(v) { if (v) localStorage.setItem("kb_connect_refresh", v); else localStorage.removeItem("kb_connect_refresh"); },
    clear() { this.access = ""; this.refresh = ""; },
  };

  const loginView = document.getElementById("login-view");
  const mainView = document.getElementById("main-view");
  const loginError = document.getElementById("login-error");
  const notice = document.getElementById("notice");
  const picker = document.getElementById("picker");
  const foldersEl = document.getElementById("folders");
  let binding = null;
  let path = "/";

  async function api(pathName, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (store.access) headers.Authorization = `Bearer ${store.access}`;
    let res = await fetch(pathName, { ...opts, headers });
    if (res.status === 401 && store.refresh && pathName !== "/api/auth/refresh") {
      const refreshed = await fetch("/api/auth/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: store.refresh }),
      });
      if (refreshed.ok) {
        const data = await refreshed.json();
        store.access = data.access_token;
        store.refresh = data.refresh_token;
        headers.Authorization = `Bearer ${store.access}`;
        res = await fetch(pathName, { ...opts, headers });
      }
    }
    return res;
  }

  function showLogin() {
    loginView.hidden = false;
    mainView.hidden = true;
  }

  function showMain(login) {
    loginView.hidden = true;
    mainView.hidden = false;
    document.getElementById("whoami").textContent = login || "";
  }

  function parentPath(value) {
    if (!value || value === "/") return "/";
    const parts = value.split("/").filter(Boolean);
    parts.pop();
    return parts.length ? `/${parts.join("/")}` : "/";
  }

  async function loadFolders() {
    const res = await api(`/api/storage/bindings/${binding.id}/folders?path=${encodeURIComponent(path)}`);
    const data = await res.json().catch(() => ({}));
    foldersEl.innerHTML = "";
    if (!res.ok) {
      notice.textContent = (data.error && data.error.message) || `Ошибка ${res.status}`;
      return;
    }
    document.getElementById("current-path").textContent = data.path || path;
    document.getElementById("btn-choose").hidden = (data.path || path) === "/";
    const folders = data.folders || [];
    if (!folders.length) {
      const empty = document.createElement("p");
      empty.className = "muted";
      empty.textContent = "Вложенных папок нет.";
      foldersEl.appendChild(empty);
      return;
    }
    for (const folder of folders) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "ghost";
      button.textContent = folder.name;
      button.addEventListener("click", async () => {
        path = folder.path || "/";
        await loadFolders();
      });
      foldersEl.appendChild(button);
    }
  }

  async function refresh() {
    const providers = await api("/api/storage/providers");
    const providerBody = await providers.json().catch(() => ({}));
    const enabled = Boolean(providerBody.yandex_disk && providerBody.yandex_disk.enabled);
    const listed = await api("/api/storage/bindings");
    const body = await listed.json().catch(() => ({}));
    binding = (body.bindings || []).find((row) => row.provider === "yandex_disk") || null;
    const flag = new URLSearchParams(location.search).get("yandex");
    document.getElementById("btn-connect").hidden = !enabled || (binding && binding.status === "active" && flag !== "error");
    if (!enabled) {
      notice.textContent = "Яндекс.Диск на сервере выключен. Сначала сохраните OAuth-клиент в админке и включите галку.";
      picker.hidden = true;
      return;
    }
    if (flag === "connected") notice.textContent = "Доступ разрешён. Выберите папку базы.";
    else if (flag === "denied") notice.textContent = "Яндекс не дал доступ. Можно попробовать ещё раз.";
    else if (flag === "error") notice.textContent = "Не удалось закончить подключение. Начните ещё раз.";
    else if (binding && binding.status === "needs_reauth") notice.textContent = "Нужно заново разрешить доступ.";
    else if (binding && binding.status === "active") notice.textContent = "Диск подключён.";
    else notice.textContent = "Диск ещё не подключён.";
    const usable = binding && binding.status === "active" && binding.has_credentials;
    picker.hidden = !usable;
    if (usable) {
      path = (binding.meta && binding.meta.folder_chosen && binding.remote_root) || "/";
      await loadFolders();
    }
  }

  document.getElementById("btn-login").addEventListener("click", async () => {
    loginError.hidden = true;
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        login: document.getElementById("login").value.trim(),
        password: document.getElementById("password").value,
      }),
    });
    if (!res.ok) {
      loginError.hidden = false;
      loginError.textContent = `Ошибка входа (${res.status})`;
      return;
    }
    const data = await res.json();
    store.access = data.access_token;
    store.refresh = data.refresh_token;
    showMain(data.user && data.user.login);
    await refresh();
  });

  document.getElementById("btn-logout").addEventListener("click", () => {
    store.clear();
    showLogin();
  });

  document.getElementById("btn-connect").addEventListener("click", async () => {
    notice.textContent = "Открываю Яндекс…";
    const res = await api("/api/storage/bindings/yandex/oauth/start", { method: "POST", body: "{}" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.authorize_url) {
      notice.textContent = (data.error && data.error.message) || `Ошибка ${res.status}`;
      return;
    }
    location.href = data.authorize_url;
  });

  document.getElementById("btn-up").addEventListener("click", async () => {
    path = parentPath(path);
    await loadFolders();
  });

  document.getElementById("btn-choose").addEventListener("click", async () => {
    if (path === "/") {
      document.getElementById("sync-status").textContent = "Откройте папку. Корень Диска целиком не подключается.";
      return;
    }
    const res = await api(`/api/storage/bindings/${binding.id}`, {
      method: "PATCH",
      body: JSON.stringify({ remote_root: path }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      document.getElementById("sync-status").textContent = (data.error && data.error.message) || `Ошибка ${res.status}`;
      return;
    }
    binding = data.binding;
    document.getElementById("sync-status").textContent = `Папка сохранена: ${binding.remote_root}`;
  });

  document.getElementById("btn-sync").addEventListener("click", async () => {
    const status = document.getElementById("sync-status");
    status.textContent = "Скачиваю…";
    const res = await api(`/api/storage/bindings/${binding.id}/sync`, { method: "POST", body: "{}" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      status.textContent = (data.error && data.error.message) || `Ошибка ${res.status}`;
      return;
    }
    status.textContent = `Скачано файлов: ${data.downloaded}. Пропущено: ${data.skipped}. Папка на сервере: ${data.local_subdir}`;
  });

  (async () => {
    if (!store.access) {
      showLogin();
      return;
    }
    const me = await api("/api/auth/me");
    if (!me.ok) {
      store.clear();
      showLogin();
      return;
    }
    const data = await me.json();
    showMain(data.user && data.user.login);
    await refresh();
  })();
})();
