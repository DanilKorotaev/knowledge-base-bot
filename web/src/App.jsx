import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, loadAuth, saveAuth } from "./api.js";
import { appendNewerMessages, clearCache, mergeLatestMessages, readCache, writeCache } from "./cache.js";
import { Composer, MessageAttachments } from "./Composer.jsx";
import { applyTheme, loadTheme } from "./theme.js";
import { Markdown } from "./markdown.jsx";
import { StructuredUI } from "./StructuredUI.jsx";

const PAGE = 20;

const TABS = [
  ["chats", "Чаты"],
  ["boards", "Обзор"],
  ["actions", "Экшены"],
  ["settings", "Настройки"],
];

function telegramInitData() {
  const tg = window.Telegram?.WebApp;
  tg?.ready?.();
  return tg?.initData || "";
}

export default function App() {
  const [session, setSession] = useState(loadAuth());
  const [booting, setBooting] = useState(true);
  const [bootError, setBootError] = useState("");
  const [tab, setTab] = useState(() => (new URLSearchParams(window.location.search).get("yandex") ? "settings" : "chats"));
  const [openChat, setOpenChat] = useState(null);
  const wide = useWide();

  useEffect(() => {
    function onLost() {
      clearCache();
      setSession(null);
      setOpenChat(null);
      setBootError("Сессия истекла. Войдите снова.");
    }
    window.addEventListener("kb-auth-lost", onLost);
    return () => window.removeEventListener("kb-auth-lost", onLost);
  }, []);

  useEffect(() => {
    let cancel = false;
    (async () => {
      const initData = telegramInitData();
      const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
      const handoff = hash.get("tg");
      const telegramError = hash.get("tg_error");
      if (handoff || telegramError) {
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
      }
      try {
        if (handoff) {
          const next = await api("/api/auth/telegram/oidc/exchange", {
            method: "POST",
            body: JSON.stringify({ handoff }),
          }, null);
          next.mode = "password";
          saveAuth(next);
          if (!cancel) setSession(next);
        } else if (telegramError) {
          if (!cancel) setBootError(telegramLoginError(telegramError));
        } else if (initData) {
          const next = await api("/api/auth/telegram/webapp", {
            method: "POST",
            body: JSON.stringify({ init_data: initData }),
          }, null);
          next.mode = "telegram";
          saveAuth(next);
          if (!cancel) setSession(next);
        } else if (loadAuth()?.access_token) {
          const me = await api("/api/auth/me");
          if (!cancel) setSession({ ...loadAuth(), user: me.user });
        }
      } catch (error) {
        if (initData) saveAuth(null);
        if (!cancel) setBootError(error.message);
      } finally {
        if (!cancel) setBooting(false);
      }
    })();
    return () => {
      cancel = true;
    };
  }, []);

  function logout() {
    const current = loadAuth();
    if (current?.refresh_token) {
      api("/api/auth/logout", {
        method: "POST",
        body: JSON.stringify({ refresh_token: current.refresh_token }),
      }).catch(() => {});
    }
    clearCache();
    saveAuth(null);
    setSession(null);
    setOpenChat(null);
  }

  if (booting) return <p className="main">Вход…</p>;
  if (!session?.access_token) {
    return <Login error={bootError} onSuccess={(next) => { saveAuth(next); setSession(next); }} />;
  }

  const hideNav = Boolean(openChat) && !wide;
  return (
    <div className={`app ${wide ? "wide" : ""} ${hideNav ? "hidden-nav" : ""}`}>
      <nav className="nav">
        {TABS.map(([id, label]) => (
          <button key={id} className={tab === id && !openChat ? "active" : ""} type="button" onClick={() => { setTab(id); setOpenChat(null); }}>
            {label}
          </button>
        ))}
      </nav>
      <main className={`main ${wide && tab === "chats" ? "locked" : ""}`}>
        {tab === "chats" && (
          <Chats
            wide={wide}
            telegram={session.mode === "telegram"}
            openChat={openChat}
            onOpen={setOpenChat}
            onClose={() => setOpenChat(null)}
          />
        )}
        {tab === "boards" && <BoardList surface="overview" />}
        {tab === "actions" && <BoardList surface="actions" />}
        {tab === "settings" && <Settings session={session} onLogout={logout} onUser={(user) => setSession({ ...loadAuth(), user })} />}
      </main>
    </div>
  );
}

function useWide() {
  const query = "(min-width: 900px)";
  const [wide, setWide] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const media = window.matchMedia(query);
    const onChange = () => setWide(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);
  return wide;
}

function Login({ error, onSuccess }) {
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(error || "");
  const [telegramLogin, setTelegramLogin] = useState(false);

  useEffect(() => {
    let gone = false;
    fetch("/api/auth/signup-status")
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (!gone && data?.telegram_login) setTelegramLogin(true);
      })
      .catch(() => {});
    return () => {
      gone = true;
    };
  }, []);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setMessage("");
    try {
      const next = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ login, password }),
      }, null);
      next.mode = "password";
      onSuccess(next);
    } catch (err) {
      setMessage(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="login" onSubmit={submit}>
      <h1>База знаний</h1>
      <p className="muted">Вход в аккаунт на этом сервере.</p>
      <label>Логин <input value={login} onChange={(event) => setLogin(event.target.value)} autoComplete="username" /></label>
      <label>Пароль <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" /></label>
      {message && <p className="error">{message}</p>}
      <button type="submit" className="primary" disabled={busy}>Войти</button>
      {telegramLogin && (
        <button
          type="button"
          className="ghost"
          onClick={() => { window.location.href = "/api/auth/telegram/oidc/start"; }}
        >
          Войти через Telegram
        </button>
      )}
    </form>
  );
}

function telegramLoginError(code) {
  if (code === "link") return "Этот Telegram не привязан к аккаунту. Войдите логином и паролем.";
  if (code === "denied") return "Вход через Telegram отменён.";
  if (code === "unavailable") return "Вход через Telegram пока не настроен.";
  return "Не удалось войти через Telegram.";
}

function sessionScope(archived) {
  return archived ? "sessions:archived" : "sessions:active";
}

function sessionPath(archived, page) {
  const base = archived ? "/api/sessions/archived" : "/api/sessions";
  return `${base}?page=${page}&per_page=${PAGE}`;
}

function mergeSessionPage(existing, pageSessions) {
  if (!existing.length) return pageSessions;
  const ids = new Set(pageSessions.map((item) => item.id));
  const previousIds = new Set(existing.slice(0, pageSessions.length).map((item) => item.id));
  pageSessions.forEach((item) => previousIds.delete(item.id));
  const tail = existing.slice(pageSessions.length).filter((item) => !ids.has(item.id) && !previousIds.has(item.id));
  return [...pageSessions, ...tail];
}

function Chats({ wide, telegram, openChat, onOpen, onClose }) {
  const initial = readCache(sessionScope(false));
  const [archived, setArchived] = useState(false);
  const [sessions, setSessions] = useState(initial?.sessions || []);
  const [total, setTotal] = useState(initial?.total || 0);
  const [query, setQuery] = useState("");
  const [results, setResults] = useState(null);
  const [searching, setSearching] = useState(false);
  const [focusId, setFocusId] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(!initial?.sessions);
  const [refreshing, setRefreshing] = useState(Boolean(initial?.sessions?.length));
  const [loadingMore, setLoadingMore] = useState(false);
  const [reloadTick, setReloadTick] = useState(0);
  const pageRef = useRef(1);
  const totalRef = useRef(initial?.total || 0);
  const sessionsRef = useRef(sessions);
  const moreLock = useRef(false);
  const listGen = useRef(0);
  const moreRef = useRef(null);
  sessionsRef.current = sessions;

  useEffect(() => {
    const scope = sessionScope(archived);
    const generation = listGen.current + 1;
    listGen.current = generation;
    const cached = readCache(scope);
    pageRef.current = 1;
    moreLock.current = false;
    if (cached?.sessions) {
      setSessions(cached.sessions);
      setTotal(cached.total || cached.sessions.length);
      totalRef.current = cached.total || cached.sessions.length;
      setLoading(false);
      setRefreshing(true);
    } else {
      setSessions([]);
      setTotal(0);
      totalRef.current = 0;
      setLoading(true);
      setRefreshing(false);
    }
    let cancel = false;
    (async () => {
      try {
        const data = await api(sessionPath(archived, 1));
        if (cancel || listGen.current !== generation) return;
        const next = data.sessions || [];
        const nextTotal = data.total ?? next.length;
        pageRef.current = data.page || 1;
        totalRef.current = nextTotal;
        setTotal(nextTotal);
        setSessions((current) => {
          const merged = mergeSessionPage(current, next);
          writeCache(scope, { sessions: merged, total: nextTotal });
          return merged;
        });
        setError("");
      } catch (err) {
        if (!cancel) setError(err.message);
      } finally {
        if (!cancel) {
          setLoading(false);
          setRefreshing(false);
        }
      }
    })();
    return () => {
      cancel = true;
    };
  }, [archived, reloadTick]);

  async function loadMore() {
    if (moreLock.current || results || sessionsRef.current.length >= totalRef.current) return;
    moreLock.current = true;
    setLoadingMore(true);
    const scope = sessionScope(archived);
    try {
      const nextPage = pageRef.current + 1;
      const generation = listGen.current;
      const data = await api(sessionPath(archived, nextPage));
      if (listGen.current !== generation) return;
      const incoming = data.sessions || [];
      if (!incoming.length) {
        totalRef.current = sessionsRef.current.length;
        setTotal(sessionsRef.current.length);
        return;
      }
      pageRef.current = data.page || nextPage;
      const nextTotal = data.total ?? totalRef.current;
      totalRef.current = nextTotal;
      setTotal(nextTotal);
      setSessions((current) => {
        const ids = new Set(current.map((item) => item.id));
        const merged = [...current, ...incoming.filter((item) => !ids.has(item.id))];
        writeCache(scope, { sessions: merged, total: nextTotal });
        return merged;
      });
    } catch (err) {
      setError(err.message);
    } finally {
      moreLock.current = false;
      setLoadingMore(false);
    }
  }

  const loadMoreRef = useRef(loadMore);
  loadMoreRef.current = loadMore;

  useEffect(() => {
    const node = moreRef.current;
    if (!node || results) return undefined;
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting)) loadMoreRef.current();
    }, { rootMargin: "240px" });
    observer.observe(node);
    return () => observer.disconnect();
  }, [results, sessions.length, total, archived, loading]);

  useEffect(() => {
    if (!telegram) return undefined;
    let cancel = false;
    api("/api/sessions/telegram-focus")
      .then((data) => {
        if (!cancel) setFocusId(data.session_id || null);
      })
      .catch(() => {});
    return () => {
      cancel = true;
    };
  }, [telegram]);

  useEffect(() => {
    const q = query.trim();
    if (!q) {
      setResults(null);
      setSearching(false);
      return undefined;
    }
    let cancel = false;
    setSearching(true);
    const timer = setTimeout(() => {
      api(`/api/sessions/search?q=${encodeURIComponent(q)}`)
        .then((data) => {
          if (!cancel) setResults(data.sessions || []);
        })
        .catch((err) => {
          if (!cancel) setError(err.message);
        })
        .finally(() => {
          if (!cancel) setSearching(false);
        });
    }, 250);
    return () => {
      cancel = true;
      clearTimeout(timer);
    };
  }, [query]);

  async function create(useKnowledgeBase) {
    const data = await api("/api/sessions", {
      method: "POST",
      body: JSON.stringify({ title: "", use_knowledge_base: useKnowledgeBase }),
    });
    setReloadTick((value) => value + 1);
    onOpen(data.session);
  }

  const list = (
    <section className="pane">
      <div className="page-head">
        <h1>Чаты</h1>
        <button type="button" className="primary" onClick={() => create(true)}>Новый</button>
      </div>
      <input
        className="search"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        placeholder="ID или текст сообщения"
        aria-label="Поиск чатов"
      />
      <div className="segment">
        <button type="button" className={archived ? "" : "on"} onClick={() => setArchived(false)}>Сессии</button>
        <button type="button" className={archived ? "on" : ""} onClick={() => setArchived(true)}>Архив</button>
      </div>
      {error && <p className="error">{error}</p>}
      {loading && !sessions.length && !results ? (
        <Status label={archived ? "Загружаем архив…" : "Загружаем чаты…"} />
      ) : (
        <div className="list">
          {refreshing && !results && <p className="inline-note"><i className="spinner" /> Обновляем чаты…</p>}
          {(results || sessions).map((item) => (
            <button key={item.id} type="button" className={`card ${openChat?.id === item.id ? "active" : ""}`} onClick={() => onOpen(item)}>
              <strong>{item.title}</strong>
              <time>
                {formatWhen(item.updated_at)}
                {!results && archived ? " · архив" : ""}
                {telegram && String(item.id) === String(focusId) ? " · в этом чате" : ""}
              </time>
            </button>
          ))}
          {searching && <p className="inline-note"><i className="spinner" /> Ищем…</p>}
          {!searching && results && !results.length && <p className="muted">Ничего не найдено.</p>}
          {!searching && !results && !loading && !error && !sessions.length && <p className="muted">Пока пусто.</p>}
          {!results && sessions.length < total && (
            <button ref={moreRef} type="button" className="ghost history-more" onClick={loadMore} disabled={loadingMore}>
              {loadingMore && <i className="spinner" />}
              {loadingMore ? "Загружаем ещё чаты…" : "Ещё чаты"}
            </button>
          )}
        </div>
      )}
    </section>
  );

  const chat = openChat ? (
    <ChatThread
      key={openChat.id}
      session={openChat}
      archived={archived}
      telegram={telegram}
      focused={telegram && String(openChat.id) === String(focusId)}
      onFocus={() => setFocusId(String(openChat.id))}
      onClose={onClose}
      onChanged={() => setReloadTick((value) => value + 1)}
    />
  ) : (
    <p className="muted pane">Выберите чат.</p>
  );

  if (!wide) return openChat ? chat : list;
  return <div className="split">{list}<section className="chat-pane">{chat}</section></div>;
}

function kbEnabled(session) {
  const stored = localStorage.getItem(`kb.web.kb.${session.id}`);
  if (stored === "0") return false;
  if (stored === "1") return true;
  return session.use_knowledge_base !== false;
}

function rememberMessages(sessionId, next, hasMore) {
  const cap = 40;
  const sliced = next.length > cap ? next.slice(-cap) : next;
  writeCache(`messages:${sessionId}`, {
    messages: sliced,
    has_more_older: next.length > sliced.length || hasMore,
  });
}

function ChatThread({ session, archived, telegram, focused, onFocus, onClose, onChanged }) {
  const cached = readCache(`messages:${session.id}`);
  const [messages, setMessages] = useState(cached?.messages || []);
  const [hasMore, setHasMore] = useState(Boolean(cached?.has_more_older));
  const [title, setTitle] = useState(session.title || "");
  const [useKb, setUseKb] = useState(kbEnabled(session));
  const [menu, setMenu] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(!cached?.messages?.length);
  const [refreshing, setRefreshing] = useState(Boolean(cached?.messages?.length));
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [error, setError] = useState("");
  const [dragOver, setDragOver] = useState(false);
  const scroller = useRef(null);
  const composerRef = useRef(null);
  const messagesRef = useRef(messages);
  const hasMoreRef = useRef(hasMore);
  const olderLock = useRef(false);
  const stick = useRef(true);
  const pendingAnchor = useRef(null);
  messagesRef.current = messages;
  hasMoreRef.current = hasMore;

  function publish(next, more) {
    messagesRef.current = next;
    hasMoreRef.current = more;
    setMessages(next);
    setHasMore(more);
    rememberMessages(session.id, next, more);
  }

  useEffect(() => {
    let cancel = false;
    setTitle(session.title || "");
    setUseKb(kbEnabled(session));
    setMenu(false);
    setError("");
    stick.current = true;
    const stored = readCache(`messages:${session.id}`);
    if (stored?.messages?.length) {
      setMessages(stored.messages);
      setHasMore(Boolean(stored.has_more_older));
      setLoading(false);
      setRefreshing(true);
    } else {
      setMessages([]);
      setHasMore(false);
      setLoading(true);
      setRefreshing(false);
    }
    api(`/api/sessions/${session.id}/messages?limit=${PAGE}`)
      .then((data) => {
        if (cancel) return;
        const next = mergeLatestMessages(messagesRef.current, data.messages || []);
        publish(next, Boolean(data.has_more_older));
      })
      .catch((err) => {
        if (!cancel) setError(err.message);
      })
      .finally(() => {
        if (!cancel) {
          setLoading(false);
          setRefreshing(false);
        }
      });
    return () => {
      cancel = true;
    };
  }, [session.id]);

  useLayoutEffect(() => {
    const node = scroller.current;
    if (!node) return;
    const anchor = pendingAnchor.current;
    if (anchor) {
      pendingAnchor.current = null;
      node.scrollTop = node.scrollHeight - anchor.height + anchor.top;
      return;
    }
    if (stick.current) node.scrollTop = node.scrollHeight;
  }, [messages, loading]);

  useEffect(() => {
    const node = scroller.current;
    if (!node) return undefined;
    function onScroll() {
      const gap = node.scrollHeight - node.scrollTop - node.clientHeight;
      stick.current = gap < 96;
      const overflow = node.scrollHeight > node.clientHeight + 24;
      if (overflow && node.scrollTop < 72) loadOlder();
    }
    node.addEventListener("scroll", onScroll, { passive: true });
    return () => node.removeEventListener("scroll", onScroll);
  }, [session.id, hasMore, loadingOlder, loading]);

  async function loadOlder() {
    if (olderLock.current || !hasMoreRef.current || loading) return;
    const oldest = messagesRef.current[0];
    if (!oldest) return;
    olderLock.current = true;
    setLoadingOlder(true);
    stick.current = false;
    const node = scroller.current;
    const snapshot = node ? { height: node.scrollHeight, top: node.scrollTop } : null;
    try {
      const data = await api(`/api/sessions/${session.id}/messages?limit=${PAGE}&before=${encodeURIComponent(oldest.id)}`);
      const older = data.messages || [];
      if (!older.length) {
        publish(messagesRef.current, false);
        return;
      }
      pendingAnchor.current = snapshot;
      const ids = new Set(messagesRef.current.map((message) => String(message.id)));
      const prefix = older.filter((message) => !ids.has(String(message.id)));
      publish([...prefix, ...messagesRef.current], Boolean(data.has_more_older));
    } catch (err) {
      setError(err.message);
    } finally {
      olderLock.current = false;
      setLoadingOlder(false);
    }
  }

  async function sendDraft({ text, files, voices }) {
    setBusy(true);
    setError("");
    const body = new FormData();
    body.append("content", text || "");
    body.append("use_knowledge_base", useKb ? "true" : "false");
    body.append("client_message_id", crypto.randomUUID());
    for (const file of files) body.append("files", file, file.name);
    if (voices.length) {
      body.append("audio_transcriptions", JSON.stringify(voices.map((voice) => voice.transcription || "")));
      for (const voice of voices) body.append("audio", voice.blob, voice.name);
    }
    try {
      const data = await api(`/api/sessions/${session.id}/messages/compose`, {
        method: "POST",
        structuredUi: true,
        body,
      });
      stick.current = true;
      publish(appendNewerMessages(messagesRef.current, data.messages || []), hasMoreRef.current);
      onChanged();
    } catch (err) {
      setError(err.message);
      throw err;
    } finally {
      setBusy(false);
    }
  }

  async function rename(event) {
    event.preventDefault();
    const next = title.trim();
    if (!next) return;
    await api(`/api/sessions/${session.id}`, {
      method: "PATCH",
      body: JSON.stringify({ title: next }),
    });
    onChanged();
  }

  async function toggleArchive() {
    await api(`/api/sessions/${session.id}/${archived ? "restore" : "archive"}`, { method: "POST" });
    onChanged();
    onClose();
  }

  async function makeMain() {
    setError("");
    try {
      await api(`/api/sessions/${session.id}/telegram-focus`, { method: "POST" });
      onFocus();
      onChanged();
      setMenu(false);
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <section
      className={`chat ${dragOver ? "drag-over" : ""}`}
      onDragEnter={(event) => {
        if ([...(event.dataTransfer?.types || [])].includes("Files")) setDragOver(true);
      }}
      onDragOver={(event) => {
        if ([...(event.dataTransfer?.types || [])].includes("Files")) {
          event.preventDefault();
          setDragOver(true);
        }
      }}
      onDragLeave={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setDragOver(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        setDragOver(false);
        composerRef.current?.addFiles(event.dataTransfer?.files);
      }}
    >
      {dragOver && <div className="drop-overlay">Отпустите файлы</div>}
      {menu && <button type="button" className="scrim" aria-label="Закрыть меню" onClick={() => setMenu(false)} />}
      <header className="chat-bar">
        <button type="button" className="icon" onClick={onClose} aria-label="Назад">←</button>
        <h2>{title}</h2>
        <div className="menu">
          <button type="button" className="icon" aria-label="Действия" onClick={() => setMenu((open) => !open)}>⋯</button>
          {menu && (
            <div className="menu-pop">
              <form onSubmit={rename}>
                <input value={title} onChange={(event) => setTitle(event.target.value)} aria-label="Название чата" />
                <button type="submit">Переименовать</button>
              </form>
              <label className="check">
                <input
                  type="checkbox"
                  checked={useKb}
                  onChange={(event) => {
                    const next = event.target.checked;
                    setUseKb(next);
                    localStorage.setItem(`kb.web.kb.${session.id}`, next ? "1" : "0");
                  }}
                />
                Использовать базу знаний
              </label>
              {telegram && (
                <button type="button" onClick={makeMain} disabled={focused}>
                  {focused ? "Основная в чате" : "Сделать основной"}
                </button>
              )}
              <button type="button" onClick={toggleArchive}>{archived ? "Вернуть из архива" : "В архив"}</button>
            </div>
          )}
        </div>
      </header>
      <div className="messages" ref={scroller}>
        {loading && !messages.length && <Status label="Загружаем переписку…" />}
        {!loading && refreshing && messages.length > 0 && (
          <p className="inline-note"><i className="spinner" /> Обновляем переписку…</p>
        )}
        {hasMore && (
          <button type="button" className="ghost history-more" onClick={loadOlder} disabled={loadingOlder || loading}>
            {loadingOlder && <i className="spinner" />}
            {loadingOlder ? "Загружаем предыдущие сообщения…" : "Предыдущие сообщения"}
          </button>
        )}
        {messages.map((message) => (
          message.role === "external" ? (
            <ExternalMessage key={message.id} message={message} />
          ) : (
          <article key={message.id} className={`bubble ${message.role === "user" ? "user" : "assistant"}`}>
            <header>
              <span>{messageLabel(message)}</span>
              <time>{formatWhen(message.created_at)}</time>
            </header>
            <Markdown text={message.content} />
            <MessageAttachments attachments={message.attachments} />
            {message.role === "assistant" && message.related_changed_files?.length > 0 && (
              <ChangedFiles files={message.related_changed_files} source={message.related_changed_files_source} />
            )}
            {message.role === "assistant" && message.structured_ui && (
              <StructuredUI
                document={message.structured_ui}
                busy={busy}
                interactive={String(message.id) === String(livePanelId(messages))}
                onEvent={async (event) => {
                  setBusy(true);
                  try {
                    const data = await api(`/api/sessions/${session.id}/ui-events`, {
                      method: "POST",
                      body: JSON.stringify(event),
                    });
                    stick.current = true;
                    publish(appendNewerMessages(messagesRef.current, data.messages || []), hasMoreRef.current);
                  } catch (err) {
                    setError(err.message);
                  } finally {
                    setBusy(false);
                  }
                }}
              />
            )}
          </article>
          )
        ))}
      </div>
      {error && <p className="error composer-error">{error}</p>}
      <Composer ref={composerRef} disabled={busy} status={busy ? "Отправка…" : ""} onSend={sendDraft} />
    </section>
  );
}

function messageLabel(message) {
  if (message.role === "user") return "Вы";
  if (message.role === "system") return "Система";
  return "Ассистент";
}

function livePanelId(messages) {
  const panel = [...messages].reverse().find((message) => message.role === "assistant" && message.structured_ui);
  return panel?.id ?? null;
}

function ExternalMessage({ message }) {
  const [open, setOpen] = useState(false);
  const external = message.external || {};
  const summary = String(external.summary || message.content || "").trim();
  const detail = String(external.detail || "").trim();
  const links = Array.isArray(external.links) ? external.links : [];
  const label = external.participant?.label || external.source || "Входящее";
  const avatar = external.participant?.avatar_url || "";
  const showAvatar = /^https?:\/\//.test(avatar);
  return (
    <article className="bubble external">
      <header>
        {showAvatar ? <img className="avatar" src={avatar} alt="" /> : <span className="avatar mark" aria-hidden="true">↓</span>}
        <span>{label}</span>
        <time>{formatWhen(message.created_at)}</time>
      </header>
      {summary && <p>{summary}</p>}
      {(detail || links.length > 0) && (
        <button type="button" className="ghost" onClick={() => setOpen((value) => !value)}>
          {open ? "Скрыть подробности" : "Подробности"}
        </button>
      )}
      {open && detail && <pre className="external-detail">{detail}</pre>}
      {open && links.map((link) => (
        <a key={link.url} href={link.url} target="_blank" rel="noreferrer">{link.title || link.url}</a>
      ))}
    </article>
  );
}

const CHANGE_KIND = { created: "создан", modified: "изменён", deleted: "удалён" };

function ChangedFiles({ files, source }) {
  const [open, setOpen] = useState(false);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");
  const title = source === "recent" ? "Недавние изменённые файлы" : "Изменённые файлы в ответе";

  async function openFile(file) {
    setBusyId(file.id);
    setError("");
    try {
      const link = await api("/api/files/open-link", {
        method: "POST",
        body: JSON.stringify({ file_id: file.id }),
      });
      const url = link.web_url;
      if (!url) throw new Error("Не удалось открыть файл");
      const telegram = window.Telegram?.WebApp;
      if (telegram?.openLink) telegram.openLink(url);
      else window.open(url, "_blank", "noopener");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusyId("");
    }
  }

  return (
    <div className="changed-files">
      <button type="button" className="changed-toggle" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        <span>{title}</span>
        <span className="count">{files.length}</span>
        <span className={`chevron ${open ? "open" : ""}`} aria-hidden="true">⌄</span>
      </button>
      {open && (
        <div className="changed-list">
          {files.map((file) => (
            <button key={file.id} type="button" disabled={Boolean(busyId)} onClick={() => openFile(file)}>
              <span className="path" title={file.path}>{file.path}</span>
              <span className="kind">{CHANGE_KIND[file.change_kind] || file.change_kind}</span>
            </button>
          ))}
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

function isActionBoard(board) {
  const id = String(board.id || "");
  return id === "actions-presets" || id === "active-jobs" || id.startsWith("actions-") || board.surface === "actions";
}

function BoardList({ surface }) {
  const cached = readCache("boards");
  const [boards, setBoards] = useState(cached?.boards || []);
  const [presets, setPresets] = useState(cached?.presets || []);
  const [selected, setSelected] = useState(null);
  const [period, setPeriod] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(!cached);
  const [refreshing, setRefreshing] = useState(Boolean(cached));
  const [opening, setOpening] = useState(false);
  const [detailBusy, setDetailBusy] = useState(false);

  async function reload() {
    if (!readCache("boards")) setLoading(true);
    else setRefreshing(true);
    try {
      const [boardData, archivedData, presetData] = await Promise.all([
        api("/api/boards"),
        api("/api/boards/archived"),
        api("/api/boards/presets"),
      ]);
      const active = boardData.boards || [];
      const archived = (archivedData.boards || []).map((board) => ({ ...board, archived: true }));
      const nextBoards = [...active, ...archived];
      const nextPresets = presetData.presets || [];
      setBoards(nextBoards);
      setPresets(nextPresets);
      writeCache("boards", { boards: nextBoards, presets: nextPresets });
      setError("");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  useEffect(() => {
    reload().catch((err) => setError(err.message));
  }, []);

  const visible = boards.filter((board) => (surface === "actions" ? isActionBoard(board) : !isActionBoard(board)));
  const catalog = presets.filter((preset) => (surface === "actions" ? isActionBoard(preset) : !isActionBoard(preset)));

  async function open(board, nextPeriod = period) {
    const query = nextPeriod ? `?period=${encodeURIComponent(nextPeriod)}` : "";
    if (selected) setDetailBusy(true);
    else setOpening(true);
    setError("");
    try {
      const detail = await api(`/api/boards/${board.id}${query}`);
      setSelected(detail);
    } catch (err) {
      setError(err.message);
    } finally {
      setOpening(false);
      setDetailBusy(false);
    }
  }

  async function refresh() {
    if (!selected?.board?.id) return;
    const query = period ? `?period=${encodeURIComponent(period)}` : "";
    setDetailBusy(true);
    setError("");
    try {
      const detail = await api(`/api/boards/${selected.board.id}/refresh${query}`, { method: "POST" });
      setSelected(detail);
    } catch (err) {
      setError(err.message);
    } finally {
      setDetailBusy(false);
    }
  }

  return (
    <section>
      <h1>{surface === "actions" ? "Экшены" : "Обзор"}</h1>
      {error && <p className="error">{error}</p>}
      {loading && !visible.length && !catalog.length ? (
        <Status label={surface === "actions" ? "Загружаем экшены…" : "Загружаем обзор…"} />
      ) : opening ? (
        <Status label={surface === "actions" ? "Открываем экшен…" : "Открываем обзор…"} />
      ) : selected ? (
        <div className="list">
          <div className="toolbar">
            <button type="button" className="ghost" onClick={() => setSelected(null)}>Назад</button>
            <input
              type="month"
              aria-label="Период"
              value={period === "all" ? "" : period}
              onChange={(event) => {
                const next = event.target.value;
                setPeriod(next);
                open(selected.board, next).catch((err) => setError(err.message));
              }}
            />
            <button type="button" className="ghost" onClick={() => { setPeriod("all"); open(selected.board, "all").catch((err) => setError(err.message)); }}>Всё</button>
            <button type="button" className="ghost" onClick={refresh}>Обновить</button>
          </div>
          {detailBusy && <p className="inline-note"><i className="spinner" /> Обновляем…</p>}
          <h2>{selected.board?.title || selected.title}</h2>
          {(selected.board?.subtitle) && <p className="muted">{selected.board.subtitle}</p>}
          <StructuredUI document={selected.document || selected.rendered_document} onEvent={null} />
        </div>
      ) : (
        <div className="list">
          {visible.map((board) => {
            const cell = board.list_cell || {};
            const metrics = Array.isArray(cell.metrics) ? cell.metrics.slice(0, 3) : [];
            return (
              <button key={board.id} type="button" className="card" onClick={() => open(board).catch((err) => setError(err.message))}>
                <strong>{cell.title || board.title}</strong>
                <span className="sub">{board.archived ? "Архив · " : ""}{cell.subtitle || board.subtitle || ""}</span>
                {metrics.length > 0 && (
                  <span className="metric-line">
                    {metrics.map((metric) => (
                      <span key={metric.label}>
                        <small>{metric.label}</small>
                        <b>{metric.value}</b>
                      </span>
                    ))}
                  </span>
                )}
                {cell.status_text && <span className="chip">{cell.status_text}</span>}
              </button>
            );
          })}
          {catalog.map((preset) => (
            <div key={preset.id} className="card">
              <strong>{preset.title}</strong>
              <small>{preset.installed ? "установлен" : "не установлен"}</small>
              <button
                type="button"
                className="ghost"
                onClick={async () => {
                  const method = preset.installed ? "DELETE" : "POST";
                  const path = preset.installed
                    ? `/api/boards/presets/${preset.id}`
                    : `/api/boards/presets/${preset.id}/install`;
                  await api(path, { method });
                  await reload();
                }}
              >
                {preset.installed ? "Убрать" : "Установить"}
              </button>
            </div>
          ))}
          {refreshing && <p className="inline-note"><i className="spinner" /> Обновляем…</p>}
          {!loading && !error && !visible.length && !catalog.length && <p className="muted">Пока пусто.</p>}
        </div>
      )}
    </section>
  );
}

function Settings({ session, onLogout, onUser }) {
  const user = session.user || {};
  const telegram = session.mode === "telegram";
  const [currentPassword, setCurrentPassword] = useState("");
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState("");
  const [theme, setTheme] = useState(loadTheme);

  async function changePassword(event) {
    event.preventDefault();
    setMessage("");
    try {
      const body = { new_password: password };
      if (currentPassword) body.current_password = currentPassword;
      await api("/api/auth/change-password", {
        method: "POST",
        body: JSON.stringify(body),
      });
      setCurrentPassword("");
      setPassword("");
      setMessage("Пароль обновлён");
      const me = await api("/api/auth/me");
      onUser(me.user);
    } catch (err) {
      setMessage(err.message);
    }
  }

  return (
    <section className="list">
      <h1>Настройки</h1>
      <p className="muted">Тема</p>
      <div className="segment">
        {[
          ["light", "Светлая"],
          ["dark", "Тёмная"],
          ["system", "Системная"],
        ].map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={theme === id ? "on" : ""}
            onClick={() => setTheme(applyTheme(id))}
          >
            {label}
          </button>
        ))}
      </div>
      <p><strong>{user.login}</strong></p>
      <p className="muted">Роль: {user.role || "user"}</p>
      <YandexDisk />
      <p>Telegram: {user.telegram_linked ? `привязан${user.telegram_username ? ` (@${user.telegram_username})` : ""}` : "не привязан"}</p>
      {!telegram && (
        <form className="list" onSubmit={changePassword}>
          <label>Текущий пароль <input type="password" value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} autoComplete="current-password" /></label>
          <label>Новый пароль <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} minLength={8} autoComplete="new-password" /></label>
          <button type="submit" className="primary">Сменить пароль</button>
        </form>
      )}
      {message && <p className="muted">{message}</p>}
      <button type="button" className="ghost" onClick={onLogout}>Выйти</button>
    </section>
  );
}

function parentDiskPath(value) {
  if (!value || value === "/") return "/";
  const parts = value.split("/").filter(Boolean);
  parts.pop();
  return parts.length ? `/${parts.join("/")}` : "/";
}

function YandexDisk() {
  const [loaded, setLoaded] = useState(false);
  const [enabled, setEnabled] = useState(false);
  const [binding, setBinding] = useState(null);
  const [notice, setNotice] = useState("");
  const [path, setPath] = useState("/");
  const [folders, setFolders] = useState([]);
  const [detail, setDetail] = useState("");

  useEffect(() => {
    let cancel = false;
    (async () => {
      const params = new URLSearchParams(window.location.search);
      const flag = params.get("yandex");
      if (flag) {
        params.delete("yandex");
        const query = params.toString();
        window.history.replaceState(null, "", `${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`);
      }
      try {
        const providers = await api("/api/storage/providers");
        const listed = await api("/api/storage/bindings");
        if (cancel) return;
        const on = Boolean(providers.yandex_disk?.enabled);
        const row = (listed.bindings || []).find((item) => item.provider === "yandex_disk") || null;
        setEnabled(on);
        setBinding(row);
        if (!on) setNotice("");
        else if (flag === "connected") setNotice("Доступ разрешён. Выберите папку.");
        else if (flag === "denied") setNotice("Яндекс не дал доступ. Можно попробовать ещё раз.");
        else if (flag === "error") setNotice("Не удалось закончить подключение. Начните ещё раз.");
        else if (row?.status === "needs_reauth") setNotice("Нужно заново разрешить доступ.");
        else if (row?.status === "active" && row.meta?.folder_chosen && row.remote_root && row.remote_root !== "/") setNotice(`Папка: ${row.remote_root}`);
        else if (row?.status === "active" && row.meta?.folder_chosen) setNotice("Весь Диск выбрать нельзя. Откройте папку и нажмите «Эта папка».");
        else if (row?.status === "active") setNotice("Диск подключён. Откройте папку и нажмите «Эта папка».");
        else setNotice("Диск ещё не подключён.");
        if (row?.status === "active" && row.has_credentials) {
          const start = row.meta?.folder_chosen && row.remote_root && row.remote_root !== "/" ? row.remote_root : "/";
          setPath(start);
          const data = await api(`/api/storage/bindings/${row.id}/folders?path=${encodeURIComponent(start)}`);
          if (!cancel) setFolders(data.folders || []);
        }
      } catch (error) {
        if (!cancel) setNotice(error.message);
      } finally {
        if (!cancel) setLoaded(true);
      }
    })();
    return () => {
      cancel = true;
    };
  }, []);

  async function openFolder(nextPath) {
    setDetail("");
    setPath(nextPath);
    const data = await api(`/api/storage/bindings/${binding.id}/folders?path=${encodeURIComponent(nextPath)}`);
    setFolders(data.folders || []);
  }

  async function connect() {
    setNotice("Открываю Яндекс…");
    try {
      const data = await api("/api/storage/bindings/yandex/oauth/start", { method: "POST", body: "{}" });
      window.location.href = data.authorize_url;
    } catch (error) {
      setNotice(error.message);
    }
  }

  async function chooseFolder() {
    setDetail("");
    try {
      const data = await api(`/api/storage/bindings/${binding.id}`, {
        method: "PATCH",
        body: JSON.stringify({ remote_root: path }),
      });
      setBinding(data.binding);
      setNotice(`Папка сохранена: ${data.binding.remote_root}`);
    } catch (error) {
      setDetail(error.message);
    }
  }

  async function syncFolder() {
    setDetail("Скачиваю…");
    try {
      const data = await api(`/api/storage/bindings/${binding.id}/sync`, { method: "POST", body: "{}" });
      setDetail(`Скачано файлов: ${data.downloaded}. Пропущено: ${data.skipped}.`);
    } catch (error) {
      setDetail(error.message);
    }
  }

  if (!loaded) return null;
  const connected = binding?.status === "active" && binding?.has_credentials;
  if (!enabled && !connected && !notice) return null;

  return (
    <section className="list">
      <h2>Яндекс.Диск</h2>
      {notice && <p className="muted">{notice}</p>}
      {enabled && !connected && (
        <button type="button" className="primary" onClick={connect}>Привязать Яндекс.Диск</button>
      )}
      {connected && (
        <>
          <p className="muted">{path}</p>
          <div className="list">
            {path !== "/" && (
              <button type="button" className="ghost" onClick={() => openFolder(parentDiskPath(path)).catch((error) => setDetail(error.message))}>Вверх</button>
            )}
            {folders.map((folder) => (
              <button key={folder.path} type="button" className="ghost" onClick={() => openFolder(folder.path).catch((error) => setDetail(error.message))}>
                {folder.name}
              </button>
            ))}
            {!folders.length && <p className="muted">Вложенных папок нет.</p>}
          </div>
          {path !== "/" && <button type="button" className="primary" onClick={chooseFolder}>Эта папка</button>}
          {path === "/" && <p className="muted">Откройте папку. Корень Диска целиком не подключается.</p>}
          <button type="button" className="ghost" onClick={syncFolder}>Скачать файлы из папки</button>
          {detail && <p className="muted">{detail}</p>}
        </>
      )}
    </section>
  );
}

function Status({ label }) {
  return (
    <div className="loader" role="status">
      <span />
      <p>{label}</p>
    </div>
  );
}

function formatWhen(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString();
}
