import { loadAuth } from "./api.js";

const PREFIX = "kb.web.cache.";
const memory = new Map();

function owner() {
  const auth = loadAuth();
  if (auth?.user?.id) return String(auth.user.id);
  const token = auth?.access_token;
  if (!token) return "self";
  try {
    const part = token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
    const payload = JSON.parse(atob(part));
    if (payload.sub) return String(payload.sub);
  } catch {
    /* token is only a cache key, not a credential check */
  }
  return "self";
}

function storageKey(scope) {
  return `${PREFIX}${owner()}:${scope}`;
}

export function readCache(scope) {
  const key = storageKey(scope);
  if (memory.has(key)) return memory.get(key);
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw);
    memory.set(key, value);
    return value;
  } catch {
    return null;
  }
}

export function writeCache(scope, value) {
  const key = storageKey(scope);
  memory.set(key, value);
  try {
    sessionStorage.setItem(key, JSON.stringify(value));
  } catch {
    /* quota or private mode: the tab still keeps the memory copy */
  }
}

export function clearCache() {
  memory.clear();
  try {
    const drop = [];
    for (let index = 0; index < sessionStorage.length; index += 1) {
      const key = sessionStorage.key(index);
      if (key?.startsWith(PREFIX)) drop.push(key);
    }
    drop.forEach((key) => sessionStorage.removeItem(key));
  } catch {
    /* sessionStorage can be unavailable */
  }
}

export function mergeLatestMessages(existing, incoming) {
  const fresh = incoming || [];
  if (!existing?.length) return fresh;
  if (!fresh.length) return existing;
  const index = existing.findIndex((message) => String(message.id) === String(fresh[0].id));
  if (index === -1) return fresh;
  return [...existing.slice(0, index), ...fresh];
}

export function appendNewerMessages(existing, incoming) {
  if (!existing?.length) return incoming || [];
  let newest = -Infinity;
  const known = new Set();
  for (const message of existing) {
    known.add(String(message.id));
    const id = Number(message.id);
    if (id > newest) newest = id;
  }
  const updates = new Map();
  const added = [];
  for (const message of incoming || []) {
    const key = String(message.id);
    if (known.has(key)) updates.set(key, message);
    else if (Number(message.id) > newest) added.push(message);
  }
  return [...existing.map((message) => updates.get(String(message.id)) || message), ...added];
}
