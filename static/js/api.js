const TOKEN_KEY = "sayim_token";
const CSRF_COOKIE_NAME = "sayim_csrf";
const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);

let unauthorizedHandler = null;
let sessionActive = false;
let handlingUnauthorized = false;

export function getCsrfToken() {
  try {
    const parts = (document.cookie || "").split(";");
    for (const part of parts) {
      const idx = part.indexOf("=");
      if (idx === -1) continue;
      if (part.slice(0, idx).trim() === CSRF_COOKIE_NAME) {
        return decodeURIComponent(part.slice(idx + 1).trim());
      }
    }
  } catch { /* ignore */ }
  return "";
}

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = fn;
}

export function markAuthenticated(active) {
  sessionActive = Boolean(active);
  if (active) handlingUnauthorized = false;
}

export function getToken() {
  try {
    return localStorage.getItem(TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setToken(token) {
  try {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token);
      sessionActive = true;
      handlingUnauthorized = false;
    } else {
      localStorage.removeItem(TOKEN_KEY);
      sessionActive = false;
      closeAllServerEvents();
    }
  } catch {
    if (token) {
      sessionActive = true;
      handlingUnauthorized = false;
    } else {
      sessionActive = false;
      closeAllServerEvents();
    }
  }
}

function triggerUnauthorized() {
  if (!unauthorizedHandler || handlingUnauthorized) return;
  if (!sessionActive && !getToken()) return;
  handlingUnauthorized = true;
  sessionActive = false;
  setToken("");
  unauthorizedHandler();
}

export async function apiFetch(path, opts = {}) {
  const {
    method = "GET",
    body,
    isForm = false,
    skipAuthRedirect = false,
    timeoutMs = isForm ? 60000 : 25000,
  } = opts;
  const headers = {};
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (MUTATING_METHODS.has(String(method).toUpperCase())) {
    const csrf = getCsrfToken();
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }

  let payload = body;
  if (body !== undefined && !isForm && typeof body !== "string") {
    headers["Content-Type"] = "application/json";
    payload = JSON.stringify(body);
  }

  const controller = new AbortController();
  const timer = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;

  let resp;
  try {
    resp = await fetch(path, {
      method,
      headers,
      body: payload,
      credentials: "same-origin",
      signal: controller.signal,
    });
  } catch (networkErr) {
    const isTimeout = networkErr?.name === "AbortError";
    const err = new Error(
      isTimeout
        ? "İstek zaman aşımına uğradı — sunucu yanıt vermedi"
        : "Sunucuya ulaşılamadı"
    );
    err.isNetworkError = true;
    err.isTimeout = isTimeout;
    err.cause = networkErr;
    throw err;
  } finally {
    if (timer) clearTimeout(timer);
  }

  let data = {};
  const ctype = resp.headers.get("content-type") || "";
  if (ctype.includes("application/json")) {
    try {
      data = await resp.json();
    } catch {
      data = {};
    }
  }

  if (resp.status === 401 && data.code !== "its_auth_failed" && !skipAuthRedirect) {
    triggerUnauthorized();
  }

  if (!resp.ok || data.ok === false) {
    const err = new Error(data.error || data.message || `İstek başarısız (${resp.status})`);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

export async function downloadFile(path, fallbackName, { timeoutMs = 60000 } = {}) {
  const headers = {};
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const controller = new AbortController();
  const timer = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;
  let resp;
  try {
    resp = await fetch(path, {
      headers,
      credentials: "same-origin",
      signal: controller.signal,
    });
  } catch (networkErr) {
    const isTimeout = networkErr?.name === "AbortError";
    throw new Error(
      isTimeout
        ? "Dosya indirme zaman aşımına uğradı"
        : "Sunucuya ulaşılamadı"
    );
  } finally {
    if (timer) clearTimeout(timer);
  }
  if (resp.status === 401) {
    triggerUnauthorized();
    throw new Error("Oturum süresi doldu");
  }
  if (!resp.ok) {
    let msg = `Dosya indirilemedi (${resp.status})`;
    try {
      const d = await resp.json();
      if (d.error) msg = d.error;
    } catch { /* ignore */ }
    throw new Error(msg);
  }

  const disp = resp.headers.get("content-disposition") || "";
  const m = disp.match(/filename\*?=(?:UTF-8'')?["']?([^"';]+)["']?/i);
  const filename = m ? decodeURIComponent(m[1]) : fallbackName;

  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------------------------------------------------------------- Tek Sekme Paylaşımlı & Biletli SSE İstemcisi
const SSE_LEADER_KEY = "sayim_sse_leader_v1";
const SSE_CHANNEL_NAME = "sayim_sse_bus_v1";
const SSE_LEASE_MS = 14000;
const SSE_HEARTBEAT_MS = 5000;

const TAB_ID = (typeof crypto !== "undefined" && crypto.randomUUID)
  ? crypto.randomUUID()
  : `tab-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;

const sseListeners = new Set();
let sseChannel = null;
let sharedSource = null;
let sharedConnected = false;
let sharedBusy = false;
let leaderTimer = null;
let reconnectTimer = null;
let connectSeq = 0;

function notifySseState() {
  const isLive = sharedConnected || hasFreshRemoteLeader();
  for (const sub of sseListeners) {
    if (sub.onStateChange) {
      try { sub.onStateChange(isLive); } catch { /* ignore */ }
    }
  }
}

function dispatchSseUpdate(payload) {
  for (const sub of sseListeners) {
    if (sub.sessionId !== null && sub.sessionId !== undefined) {
      const evSid = payload?.session_id;
      if (evSid !== null && evSid !== undefined && Number(evSid) !== Number(sub.sessionId)) {
        continue;
      }
    }
    if (sub.onUpdate) {
      try { sub.onUpdate(payload); } catch { /* ignore */ }
    }
  }
}

function readLeaderLease() {
  try {
    const raw = localStorage.getItem(SSE_LEADER_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

function hasFreshRemoteLeader() {
  if (!sseChannel) return false;
  const lease = readLeaderLease();
  return Boolean(lease && lease.tabId !== TAB_ID && (Date.now() - (lease.ts || 0)) < SSE_LEASE_MS);
}

function tryClaimLeaderLease() {
  if (!sseChannel) return true;
  const nowMs = Date.now();
  const lease = readLeaderLease();
  if (!lease || lease.tabId === TAB_ID || (nowMs - (lease.ts || 0)) >= SSE_LEASE_MS) {
    try {
      localStorage.setItem(SSE_LEADER_KEY, JSON.stringify({ tabId: TAB_ID, ts: nowMs }));
      const verify = readLeaderLease();
      return !verify || verify.tabId === TAB_ID;
    } catch {
      return true;
    }
  }
  return false;
}

function releaseLeaderLease() {
  try {
    const lease = readLeaderLease();
    if (lease && lease.tabId === TAB_ID) {
      localStorage.removeItem(SSE_LEADER_KEY);
      if (sseChannel) sseChannel.postMessage({ type: "leader_released", tabId: TAB_ID });
    }
  } catch { /* ignore */ }
}

function closeSharedSource() {
  connectSeq++;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (sharedSource) {
    try { sharedSource.close(); } catch { /* ignore */ }
    sharedSource = null;
  }
  sharedConnected = false;
}

async function ensureLeaderStream() {
  if (!sseListeners.size || sharedBusy || typeof window.EventSource === "undefined") return;
  if (!sessionActive && !getToken()) return;

  if (!tryClaimLeaderLease()) {
    if (sharedSource) closeSharedSource();
    notifySseState();
    return;
  }

  if (sharedSource) return;

  const mySeq = ++connectSeq;
  try {
    const res = await apiFetch("/api/events/ticket", {
      method: "POST",
      skipAuthRedirect: true,
    });
    if (mySeq !== connectSeq || !sseListeners.size || !res?.ticket) return;

    const es = new EventSource(`/api/events?ticket=${encodeURIComponent(res.ticket)}`);
    sharedSource = es;

    es.addEventListener("connected", () => {
      if (mySeq !== connectSeq) return;
      sharedConnected = true;
      tryClaimLeaderLease();
      if (sseChannel) sseChannel.postMessage({ type: "sse_state", connected: true, tabId: TAB_ID });
      notifySseState();
    });

    es.addEventListener("update", (ev) => {
      if (mySeq !== connectSeq) return;
      let payload = {};
      try { payload = JSON.parse(ev.data || "{}"); } catch { payload = {}; }
      dispatchSseUpdate(payload);
      if (sseChannel) sseChannel.postMessage({ type: "sse_update", payload, tabId: TAB_ID });
    });

    es.addEventListener("busy", () => {
      if (mySeq !== connectSeq) return;
      sharedBusy = true;
      closeSharedSource();
      releaseLeaderLease();
      notifySseState();
      reconnectTimer = setTimeout(() => {
        sharedBusy = false;
        ensureLeaderStream();
      }, 30000);
    });

    es.addEventListener("expired", () => {
      if (mySeq !== connectSeq) return;
      closeSharedSource();
      releaseLeaderLease();
      notifySseState();
    });

    es.onerror = () => {
      if (mySeq !== connectSeq) return;
      closeSharedSource();
      notifySseState();
      if (sseListeners.size && (sessionActive || getToken())) {
        reconnectTimer = setTimeout(() => ensureLeaderStream(), 5000);
      }
    };
  } catch {
    if (mySeq !== connectSeq) return;
    closeSharedSource();
    notifySseState();
    if (sseListeners.size && (sessionActive || getToken())) {
      reconnectTimer = setTimeout(() => ensureLeaderStream(), 8000);
    }
  }
}

function startSseCoordinator() {
  if (!sseChannel && typeof window.BroadcastChannel !== "undefined") {
    try {
      sseChannel = new BroadcastChannel(SSE_CHANNEL_NAME);
      sseChannel.onmessage = (ev) => {
        const msg = ev.data || {};
        if (msg.tabId === TAB_ID) return;
        if (msg.type === "sse_update") {
          dispatchSseUpdate(msg.payload || {});
          notifySseState();
        } else if (msg.type === "sse_state") {
          notifySseState();
        } else if (msg.type === "leader_released" && sseListeners.size) {
          ensureLeaderStream();
        }
      };
    } catch {
      sseChannel = null;
    }
  }
  if (!leaderTimer) {
    leaderTimer = setInterval(() => {
      if (!sseListeners.size) return;
      if (sharedSource && sharedConnected) {
        tryClaimLeaderLease();
      } else if (!sharedBusy) {
        ensureLeaderStream();
      }
      notifySseState();
    }, SSE_HEARTBEAT_MS);
  }
  ensureLeaderStream();
}

function stopSseCoordinatorIfIdle() {
  if (sseListeners.size > 0) return;
  if (leaderTimer) {
    clearInterval(leaderTimer);
    leaderTimer = null;
  }
  sharedBusy = false;
  closeSharedSource();
  releaseLeaderLease();
}

export function closeAllServerEvents() {
  sseListeners.clear();
  stopSseCoordinatorIfIdle();
}

if (typeof window !== "undefined") {
  window.addEventListener("pagehide", () => {
    closeSharedSource();
    releaseLeaderLease();
  });
}

export function subscribeServerEvents({ sessionId = null, onUpdate = null, onStateChange = null } = {}) {
  const sub = { sessionId, onUpdate, onStateChange };
  sseListeners.add(sub);
  startSseCoordinator();
  notifySseState();
  return () => {
    sseListeners.delete(sub);
    stopSseCoordinatorIfIdle();
  };
}
