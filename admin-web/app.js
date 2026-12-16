(() => {
  const API = ""; // same origin → /api/...
  const store = {
    get access() {
      return localStorage.getItem("kb_admin_access") || "";
    },
    set access(v) {
      if (v) localStorage.setItem("kb_admin_access", v);
      else localStorage.removeItem("kb_admin_access");
    },
    get refresh() {
      return localStorage.getItem("kb_admin_refresh") || "";
    },
    set refresh(v) {
      if (v) localStorage.setItem("kb_admin_refresh", v);
      else localStorage.removeItem("kb_admin_refresh");
    },
    clear() {
      this.access = "";
      this.refresh = "";
    },
  };

  const loginView = document.getElementById("login-view");
  const mainView = document.getElementById("main-view");
  const loginError = document.getElementById("login-error");
  const whoami = document.getElementById("whoami");
  const usersBody = document.getElementById("users-body");
  const createResult = document.getElementById("create-result");

  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (store.access) headers.Authorization = `Bearer ${store.access}`;
    let res = await fetch(`${API}${path}`, { ...opts, headers });
    if (res.status === 401 && store.refresh) {
      const refreshed = await fetch(`${API}/api/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: store.refresh }),
      });
      if (refreshed.ok) {
        const data = await refreshed.json();
        store.access = data.access_token;
        store.refresh = data.refresh_token;
        headers.Authorization = `Bearer ${store.access}`;
        res = await fetch(`${API}${path}`, { ...opts, headers });
      }
    }
    return res;
  }

  function showLogin() {
    loginView.hidden = false;
    mainView.hidden = true;
  }

  function showMain(user) {
    loginView.hidden = true;
    mainView.hidden = false;
    whoami.textContent = user ? `${user.login} (${user.role})` : "";
  }

  async function loadMe() {
    const res = await api("/api/auth/me");
    if (!res.ok) {
      store.clear();
      showLogin();
      return null;
    }
    const data = await res.json();
    if ((data.user.role || "") !== "admin" && !data.user.is_admin) {
      store.clear();
      loginError.hidden = false;
      loginError.textContent = "Нужен аккаунт с role=admin";
      showLogin();
      return null;
    }
    showMain(data.user);
    return data.user;
  }

  async function loadUsers() {
    const res = await api("/api/admin/users");
    if (!res.ok) {
      usersBody.innerHTML = `<tr><td colspan="7">Ошибка ${res.status}</td></tr>`;
      return;
    }
    const data = await res.json();
    usersBody.innerHTML = "";
    for (const u of data.users || []) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td>${u.id}</td>
        <td>${u.login}</td>
        <td>${u.role}</td>
        <td>
          <select class="iso" data-id="${u.id}">
            <option value="strict" ${u.cursor_isolation === "strict" ? "selected" : ""}>strict</option>
            <option value="host" ${u.cursor_isolation === "host" ? "selected" : ""}>host</option>
          </select>
        </td>
        <td>${u.is_allowed ? "yes" : "no"}</td>
        <td>${u.telegram_linked ? "привязан" : "нет"}</td>
        <td>
          <button type="button" class="ghost reset" data-id="${u.id}">Reset pwd</button>
          <button type="button" class="ghost toggle" data-id="${u.id}" data-allowed="${u.is_allowed}">${u.is_allowed ? "Disable" : "Enable"}</button>
          <button type="button" class="ghost invite" data-id="${u.id}" data-login="${u.login}">Ссылка в Telegram</button>
        </td>`;
      usersBody.appendChild(tr);
    }
    usersBody.querySelectorAll("select.iso").forEach((el) => {
      el.addEventListener("change", async () => {
        await api(`/api/admin/users/${el.dataset.id}`, {
          method: "PATCH",
          body: JSON.stringify({ cursor_isolation: el.value }),
        });
      });
    });
    usersBody.querySelectorAll("button.reset").forEach((el) => {
      el.addEventListener("click", async () => {
        const res = await api(`/api/admin/users/${el.dataset.id}/reset-password`, {
          method: "POST",
          body: JSON.stringify({ must_change_password: true }),
        });
        const data = await res.json();
        alert(res.ok ? `Temp password: ${data.temporary_password}` : `Error ${res.status}`);
      });
    });
    usersBody.querySelectorAll("button.toggle").forEach((el) => {
      el.addEventListener("click", async () => {
        const allowed = el.dataset.allowed === "true";
        await api(`/api/admin/users/${el.dataset.id}`, {
          method: "PATCH",
          body: JSON.stringify({ is_allowed: !allowed }),
        });
        await loadUsers();
      });
    });
    usersBody.querySelectorAll("button.invite").forEach((el) => {
      el.addEventListener("click", async () => {
        const res = await api(`/api/admin/users/${el.dataset.id}/telegram-invite`, {
          method: "POST",
          body: "{}",
        });
        const data = await res.json();
        if (!res.ok) {
          showInvite(null, data.detail || data.message || `Ошибка ${res.status}`);
          return;
        }
        showInvite(data.telegram_invite, el.dataset.login);
      });
    });
  }

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function showInvite(invite, loginOrError) {
    const box = document.getElementById("invite-box");
    if (!invite) {
      box.hidden = false;
      box.textContent = String(loginOrError || "Не удалось выдать ссылку");
      return;
    }
    const url = invite.url || "";
    const expires = invite.expires_at ? new Date(invite.expires_at).toLocaleString() : "";
    box.hidden = false;
    box.innerHTML = `
      <p>Ссылка для <b>${esc(loginOrError)}</b>. Человек откроет бота и нажмёт «Да, привязать».</p>
      <p><a href="${esc(url)}" target="_blank" rel="noreferrer">${esc(url || invite.command)}</a></p>
      <p class="muted">Действует до ${esc(expires)}. Код: ${esc(invite.code)}</p>
      <div class="row">
        <button type="button" id="btn-copy-invite">Скопировать ссылку</button>
      </div>`;
    const copy = document.getElementById("btn-copy-invite");
    if (copy) {
      copy.addEventListener("click", async () => {
        const text = url || invite.command;
        try {
          await navigator.clipboard.writeText(text);
          copy.textContent = "Скопировано";
        } catch (_) {
          copy.textContent = text;
        }
      });
    }
  }

  document.getElementById("btn-login").addEventListener("click", async () => {
    loginError.hidden = true;
    const login = document.getElementById("login").value.trim();
    const password = document.getElementById("password").value;
    const res = await fetch(`${API}/api/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ login, password }),
    });
    if (!res.ok) {
      loginError.hidden = false;
      loginError.textContent = `Ошибка входа (${res.status})`;
      return;
    }
    const data = await res.json();
    store.access = data.access_token;
    store.refresh = data.refresh_token;
    if (await loadMe()) {
      await loadUsers();
      await loadYandexDisk();
      await loadAdminSettings();
    }
  });

  document.getElementById("btn-logout").addEventListener("click", async () => {
    try {
      await api("/api/auth/logout", {
        method: "POST",
        body: JSON.stringify({ refresh_token: store.refresh || null }),
      });
    } catch (_) {}
    store.clear();
    showLogin();
  });

  document.getElementById("btn-refresh").addEventListener("click", () => loadUsers());

  document.getElementById("btn-create").addEventListener("click", async () => {
    createResult.hidden = true;
    const body = {
      login: document.getElementById("new-login").value.trim(),
      email: document.getElementById("new-email").value.trim() || null,
      role: document.getElementById("new-role").value,
      cursor_isolation: document.getElementById("new-isolation").value,
      must_change_password: true,
    };
    if (document.getElementById("new-telegram").checked) body.invite_via = "telegram";
    const res = await api("/api/admin/users", { method: "POST", body: JSON.stringify(body) });
    const data = await res.json();
    createResult.hidden = false;
    if (res.ok && data.user) {
      createResult.textContent = `Создан ${data.user.login}. Временный пароль: ${data.user.temporary_password}`;
      if (data.user.telegram_invite) showInvite(data.user.telegram_invite, data.user.login);
    } else {
      createResult.textContent = JSON.stringify(data, null, 2);
    }
    if (res.ok) await loadUsers();
  });

  function suggestedYandexRedirect() {
    return `${location.origin}/api/storage/bindings/yandex/oauth/callback`;
  }

  function limitOrNull(id) {
    const raw = document.getElementById(id).value.trim();
    if (!raw) return null;
    if (!/^[1-9]\d*$/.test(raw)) return undefined;
    return Number(raw);
  }

  async function loadYandexDisk() {
    const status = document.getElementById("yd-status");
    const res = await api("/api/admin/storage/providers/yandex_disk");
    if (!res.ok) {
      status.textContent = `Не удалось прочитать настройки (${res.status})`;
      return;
    }
    const data = await res.json();
    document.getElementById("yd-enabled").checked = Boolean(data.enabled);
    document.getElementById("yd-client-id").value = data.client_id || "";
    document.getElementById("yd-redirect").value = data.redirect_uri || suggestedYandexRedirect();
    document.getElementById("yd-max-files").value = data.max_files || "";
    document.getElementById("yd-max-bytes").value = data.max_bytes || "";
    const secret = document.getElementById("yd-client-secret");
    secret.value = "";
    secret.placeholder = data.client_secret_set
      ? "сохранён — введите новый, чтобы заменить"
      : "client secret";
    status.textContent = data.enabled
      ? "Яндекс.Диск включён."
      : "Яндекс.Диск выключен.";
  }

  document.getElementById("btn-yd-save").addEventListener("click", async () => {
    const status = document.getElementById("yd-status");
    const secretInput = document.getElementById("yd-client-secret");
    const body = {
      enabled: document.getElementById("yd-enabled").checked,
      client_id: document.getElementById("yd-client-id").value.trim(),
      redirect_uri: document.getElementById("yd-redirect").value.trim(),
    };
    const secret = secretInput.value.trim();
    if (secret) body.client_secret = secret;
    const maxFiles = limitOrNull("yd-max-files");
    const maxBytes = limitOrNull("yd-max-bytes");
    if (maxFiles === undefined || maxBytes === undefined) {
      status.textContent = "Квота — целое число больше нуля или пустое поле.";
      return;
    }
    body.max_files = maxFiles;
    body.max_bytes = maxBytes;
    status.textContent = "Сохраняю…";
    const res = await api("/api/admin/storage/providers/yandex_disk", {
      method: "PUT",
      body: JSON.stringify(body),
    });
    secretInput.value = "";
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      status.textContent = (data.error && data.error.message) || `Ошибка ${res.status}`;
      return;
    }
    secretInput.placeholder = data.client_secret_set
      ? "сохранён — введите новый, чтобы заменить"
      : "client secret";
    status.textContent = data.enabled
      ? "Сохранено. Яндекс.Диск включён."
      : "Сохранено. Яндекс.Диск выключен.";
  });

  async function loadAdminSettings() {
    const box = document.getElementById("accept-crash-logs");
    const crashStatus = document.getElementById("crash-logs-status");
    const sttSelect = document.getElementById("stt-default-provider");
    const sttStatus = document.getElementById("stt-status");
    const res = await api("/api/admin/settings");
    if (!res.ok) {
      if (crashStatus) crashStatus.textContent = `Не удалось прочитать настройку (${res.status})`;
      if (sttStatus) sttStatus.textContent = `Не удалось прочитать STT (${res.status})`;
      return;
    }
    const data = await res.json();
    if (box) {
      box.checked = Boolean(data.accept_crash_logs);
      if (crashStatus) crashStatus.textContent = "";
    }
    if (sttSelect) {
      const value = data.stt_default_provider || "auto";
      sttSelect.value = value;
      const providers = (data.stt && data.stt.providers) || [];
      const giga = providers.find((p) => p.id === "gigaam");
      const whisper = providers.find((p) => p.id === "whisper");
      const bits = [];
      if (giga) {
        bits.push(
          giga.available
            ? `GigaAM: доступен${giga.backend ? ` (${giga.backend})` : ""}`
            : `GigaAM: недоступен${giga.reason ? ` — ${giga.reason}` : ""}`
        );
      }
      if (whisper) {
        bits.push(whisper.available ? "Whisper: доступен" : "Whisper: нет ключа");
      }
      if (sttStatus) sttStatus.textContent = bits.join(" · ");
    }
  }

  const acceptCrashLogs = document.getElementById("accept-crash-logs");
  if (acceptCrashLogs) {
    acceptCrashLogs.addEventListener("change", async () => {
      const status = document.getElementById("crash-logs-status");
      const res = await api("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify({ accept_crash_logs: acceptCrashLogs.checked }),
      });
      status.textContent = res.ok ? "" : `Ошибка ${res.status}`;
      if (!res.ok) acceptCrashLogs.checked = !acceptCrashLogs.checked;
    });
  }

  const sttDefault = document.getElementById("stt-default-provider");
  if (sttDefault) {
    sttDefault.addEventListener("change", async () => {
      const status = document.getElementById("stt-status");
      const prev = sttDefault.dataset.prev || "auto";
      const res = await api("/api/admin/settings", {
        method: "PATCH",
        body: JSON.stringify({ stt_default_provider: sttDefault.value }),
      });
      if (!res.ok) {
        sttDefault.value = prev;
        if (status) status.textContent = `Ошибка ${res.status}`;
        return;
      }
      const data = await res.json();
      sttDefault.dataset.prev = data.stt_default_provider || sttDefault.value;
      await loadAdminSettings();
    });
  }

  (async () => {
    if (store.access && (await loadMe())) {
      await loadUsers();
      await loadYandexDisk();
      await loadAdminSettings();
      const sttSelect = document.getElementById("stt-default-provider");
      if (sttSelect) sttSelect.dataset.prev = sttSelect.value;
    } else showLogin();
  })();
})();
