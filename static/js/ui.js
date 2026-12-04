import { apiFetch } from "./api.js";

const MUTE_KEY = "sayim_muted";
const THEME_KEY = "sayim_theme";
const QUEUE_PREFIX = "sayim_offline_queue_";

export function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function csvCell(val) {
  let s = String(val ?? "");
  const trimmed = s.replace(/^[ \t\r\n]+/, "");
  if (/^[=+\-@\t\r]/.test(s) || /^[=+\-@]/.test(trimmed)) {
    s = "'" + s;
  }
  return `"${s.replace(/"/g, '""')}"`;
}

export function fmtNum(val) {
  if (val === null || val === undefined || val === "") return "—";
  const n = Number(val);
  if (Number.isNaN(n)) return esc(val);
  return Number.isInteger(n) ? String(n) : n.toFixed(3).replace(/\.?0+$/, "");
}

export function fmtBytes(bytes) {
  const b = Number(bytes || 0);
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  return `${(b / (1024 * 1024)).toFixed(2)} MB`;
}

export function debounce(fn, wait = 240) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

export function renderSkeleton(kind = "table") {
  if (kind === "dashboard") {
    return `
      <div class="grid-4">
        ${Array.from({ length: 4 }, () => `
          <div class="kpi-card">
            <div class="skeleton skel-line sm" style="width:45%;"></div>
            <div class="skeleton skel-line lg" style="width:65%;margin-top:10px;"></div>
            <div class="skeleton skel-line sm" style="width:75%;margin-top:10px;"></div>
          </div>
        `).join("")}
      </div>
      <div class="card">
        <div class="skeleton skel-line md" style="width:32%;margin-bottom:14px;"></div>
        <div class="grid-2">
          <div class="skeleton skel-box" style="height:120px;"></div>
          <div class="skeleton skel-box" style="height:120px;"></div>
        </div>
      </div>
    `;
  }
  if (kind === "cards") {
    return `
      <div class="grid-3">
        ${Array.from({ length: 3 }, () => `
          <div class="card">
            <div class="skeleton skel-line md" style="width:55%;"></div>
            <div class="skeleton skel-line sm" style="width:80%;margin-top:12px;"></div>
            <div class="skeleton skel-line sm" style="width:60%;margin-top:8px;"></div>
          </div>
        `).join("")}
      </div>
    `;
  }
  return `
    <div class="card" aria-busy="true" aria-label="Yükleniyor">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;">
        <div class="skeleton skel-line md" style="width:220px;"></div>
        <div class="skeleton skel-line md" style="width:140px;"></div>
      </div>
      <div style="display:flex;flex-direction:column;gap:10px;">
        ${Array.from({ length: 6 }, () => `<div class="skeleton skel-line row"></div>`).join("")}
      </div>
    </div>
  `;
}

export function fmtDate(val) {
  if (val === null || val === undefined || val === "") return "—";
  if (val instanceof Date) {
    if (Number.isNaN(val.getTime())) return "—";
    const p = (n) => String(n).padStart(2, "0");
    return `${p(val.getDate())}.${p(val.getMonth() + 1)}.${val.getFullYear()}`;
  }
  const s = String(val).trim();
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})/);
  if (m) return `${m[3]}.${m[2]}.${m[1]}`;
  return s;
}

export function fmtDateTime(val) {
  if (val === null || val === undefined || val === "") return "—";
  if (val instanceof Date) {
    if (Number.isNaN(val.getTime())) return "—";
    const p = (n) => String(n).padStart(2, "0");
    return `${p(val.getDate())}.${p(val.getMonth() + 1)}.${val.getFullYear()} ${p(val.getHours())}:${p(val.getMinutes())}:${p(val.getSeconds())}`;
  }
  const s = String(val).trim();
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2})?))?/);
  if (m) {
    const dPart = `${m[3]}.${m[2]}.${m[1]}`;
    return m[4] ? `${dPart} ${m[4]}` : dPart;
  }
  return s;
}

export const REG_TYPE_META = {
  normal: { label: "Normal", cls: "badge-neutral" },
  kirmizi: { label: "Kırmızı Reçete", cls: "badge-error" },
  yesil: { label: "Yeşil Reçete", cls: "badge-ok" },
  mor: { label: "Mor Reçete", cls: "badge-purple" },
  turuncu: { label: "Turuncu Reçete", cls: "badge-orange" },
  kontrole_tabi: { label: "Kontrole Tabi", cls: "badge-warn" },
};

export function renderRegBadges(regType, coldChain) {
  const parts = [];
  if (regType && regType !== "normal" && REG_TYPE_META[regType]) {
    const m = REG_TYPE_META[regType];
    parts.push(`<span class="badge ${m.cls}">${esc(m.label)}</span>`);
  }
  if (coldChain) {
    parts.push(`<span class="badge badge-cold" title="+2/+8 °C Soğuk Zincir">❄ Soğuk Zincir</span>`);
  }
  return parts.join(" ");
}

export const icons = {
  dashboard: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/></svg>`,
  pharmacy: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 21h18"/><path d="M5 21V7l7-4 7 4v14"/><path d="M12 9v6M9 12h6"/></svg>`,
  scan: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7V5a2 2 0 0 1 2-2h2M20 7V5a2 2 0 0 0-2-2h-2M4 17v2a2 2 0 0 0 2 2h2M20 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 7v10M11 7v10M14 7v10M17 7v10"/></svg>`,
  live: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>`,
  sessions: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 9h8M8 13h5M8 17h3"/></svg>`,
  stock: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="M3.27 6.96 12 12.01l8.73-5.05M12 22.08V12"/></svg>`,
  report: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18"/><path d="M18 17V9M13 17V5M8 17v-3"/></svg>`,
  products: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20.59 13.41 13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><circle cx="7" cy="7" r="1.5"/></svg>`,
  users: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>`,
  system: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>`,
  soundOn: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>`,
  soundOff: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><line x1="23" y1="9" x2="17" y2="15"/><line x1="17" y1="9" x2="23" y2="15"/></svg>`,
  sun: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>`,
  moon: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`,
  print: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 6 2 18 2 18 9"/><path d="M6 18H4a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8"/></svg>`,
  copy: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
  qr: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM18 18h3v3h-3zM14 21h2M21 14v2"/></svg>`,
  camera: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg>`,
  edit: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>`,
  undo: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7v6h6"/><path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13"/></svg>`,
  download: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>`,
  upload: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>`,
  its: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/></svg>`,
  plus: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`,
  refresh: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>`,
  key: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>`,
  logout: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>`,
  search: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>`,
  trash: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>`,
};

const TOAST_ICONS = { ok: "✓", warn: "⚠", error: "✕", info: "ℹ" };

export function toast(msg, type = "info", duration = 3500) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  if (type === "error") {
    el.setAttribute("role", "alert");
    el.setAttribute("aria-live", "assertive");
  } else {
    el.setAttribute("role", "status");
    el.setAttribute("aria-live", "polite");
  }

  const ico = document.createElement("span");
  ico.className = "toast-ico";
  ico.setAttribute("aria-hidden", "true");
  ico.textContent = TOAST_ICONS[type] || TOAST_ICONS.info;

  const txt = document.createElement("span");
  txt.className = "toast-msg";
  txt.textContent = msg;

  el.append(ico, txt);
  root.appendChild(el);

  let dismissed = false;
  const dismiss = () => {
    if (dismissed) return;
    dismissed = true;
    el.classList.add("toast-leave");
    setTimeout(() => el.remove(), 180);
  };
  el.addEventListener("click", dismiss);
  setTimeout(dismiss, duration);
}

let activeModalClose = null;
let lastFocusedBeforeModal = null;
let activeConfirmClose = null;
let lastFocusedBeforeConfirm = null;

function getFocusable(container) {
  if (!container) return [];
  return [...container.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )].filter((el) => el.offsetParent !== null || el === document.activeElement);
}

function trapModalTab(container, e) {
  if (e.key !== "Tab") return;
  const list = getFocusable(container);
  if (!list.length) return;
  const first = list[0];
  const last = list[list.length - 1];
  if (e.shiftKey) {
    if (document.activeElement === first || !container.contains(document.activeElement)) {
      e.preventDefault();
      last.focus();
    }
  } else if (document.activeElement === last || !container.contains(document.activeElement)) {
    e.preventDefault();
    first.focus();
  }
}

export function closeModal() {
  const root = document.getElementById("modal-root");
  if (!root || root.classList.contains("hidden")) return;
  root.classList.add("hidden");
  root.innerHTML = "";
  root.removeAttribute("aria-labelledby");
  if (!activeConfirmClose) document.body.classList.remove("modal-open");
  const prevFocus = lastFocusedBeforeModal;
  lastFocusedBeforeModal = null;
  if (activeModalClose) {
    const fn = activeModalClose;
    activeModalClose = null;
    fn();
  }
  if (prevFocus && typeof prevFocus.focus === "function" && prevFocus.isConnected) {
    try { prevFocus.focus(); } catch { /* ignore */ }
  }
}

export function openModal({ title, body, size = "md", actions = [], onMount = null, onClose = null }) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  if (root.classList.contains("hidden")) {
    lastFocusedBeforeModal = document.activeElement;
  } else if (activeModalClose) {
    const prevFn = activeModalClose;
    activeModalClose = null;
    try { prevFn(); } catch { /* ignore */ }
  }
  activeModalClose = onClose;
  document.body.classList.add("modal-open");
  root.setAttribute("aria-labelledby", "modal-title");
  root.innerHTML = `
    <div class="modal-card ${size === "lg" ? "lg" : ""}">
      <div class="modal-head">
        <h3 id="modal-title">${esc(title)}</h3>
        <button type="button" class="icon-btn" id="modal-close-x" aria-label="Kapat">✕</button>
      </div>
      <div class="modal-body" id="modal-body-slot">${body}</div>
      ${actions.length ? `<div class="modal-foot" id="modal-foot-slot"></div>` : ""}
    </div>
  `;
  root.classList.remove("hidden");

  const foot = root.querySelector("#modal-foot-slot");
  actions.forEach((act) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `btn ${act.className || "btn-outline"}`;
    btn.textContent = act.label;
    btn.addEventListener("click", () => act.onClick && act.onClick(root, closeModal));
    foot.appendChild(btn);
  });

  root.querySelector("#modal-close-x").addEventListener("click", closeModal);
  root.onclick = (e) => {
    if (e.target === root) closeModal();
  };
  if (onMount) onMount(root, closeModal);
  requestAnimationFrame(() => {
    if (root.classList.contains("hidden") || activeConfirmClose) return;
    if (!root.contains(document.activeElement)) {
      const list = getFocusable(root);
      const preferred = root.querySelector("#modal-body-slot input:not([disabled]), #modal-body-slot select:not([disabled]), #modal-body-slot textarea:not([disabled])");
      const target = preferred || list[0];
      if (target) {
        try { target.focus(); } catch { /* ignore */ }
      }
    }
  });
}

if (typeof document !== "undefined") {
  document.addEventListener("keydown", (e) => {
    const confirmRoot = document.getElementById("confirm-modal-root");
    if (confirmRoot && !confirmRoot.classList.contains("hidden")) {
      if (e.key === "Escape") {
        e.preventDefault();
        if (activeConfirmClose) activeConfirmClose(false);
        return;
      }
      trapModalTab(confirmRoot, e);
      return;
    }
    const modalRoot = document.getElementById("modal-root");
    if (modalRoot && !modalRoot.classList.contains("hidden")) {
      if (e.key === "Escape") {
        e.preventDefault();
        closeModal();
        return;
      }
      trapModalTab(modalRoot, e);
    }
  });
}

export function confirmModal(title, message, confirmLabel = "Onayla", danger = false) {
  return new Promise((resolve) => {
    let root = document.getElementById("confirm-modal-root");
    if (!root) {
      root = document.createElement("div");
      root.id = "confirm-modal-root";
      root.className = "modal-root confirm-overlay hidden";
      root.setAttribute("role", "alertdialog");
      root.setAttribute("aria-modal", "true");
      root.setAttribute("aria-labelledby", "confirm-modal-title");
      document.body.appendChild(root);
    }
    if (activeConfirmClose) {
      const prev = activeConfirmClose;
      activeConfirmClose = null;
      prev(false);
    }
    lastFocusedBeforeConfirm = document.activeElement;
    document.body.classList.add("modal-open");

    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      activeConfirmClose = null;
      root.classList.add("hidden");
      root.innerHTML = "";
      const mainModal = document.getElementById("modal-root");
      if (!mainModal || mainModal.classList.contains("hidden")) {
        document.body.classList.remove("modal-open");
      }
      const prevFocus = lastFocusedBeforeConfirm;
      lastFocusedBeforeConfirm = null;
      if (prevFocus && typeof prevFocus.focus === "function" && prevFocus.isConnected) {
        try { prevFocus.focus(); } catch { /* ignore */ }
      }
      resolve(val);
    };
    activeConfirmClose = finish;

    root.innerHTML = `
      <div class="modal-card">
        <div class="modal-head">
          <h3 id="confirm-modal-title">${esc(title)}</h3>
          <button type="button" class="icon-btn" id="confirm-close-x" aria-label="Kapat">✕</button>
        </div>
        <div class="modal-body"><p style="margin:0;">${esc(message)}</p></div>
        <div class="modal-foot">
          <button type="button" class="btn btn-ghost" id="confirm-cancel-btn">Vazgeç</button>
          <button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"}" id="confirm-ok-btn">${esc(confirmLabel)}</button>
        </div>
      </div>
    `;
    root.classList.remove("hidden");
    root.querySelector("#confirm-close-x").onclick = () => finish(false);
    root.querySelector("#confirm-cancel-btn").onclick = () => finish(false);
    root.querySelector("#confirm-ok-btn").onclick = () => finish(true);
    root.onclick = (e) => {
      if (e.target === root) finish(false);
    };
    requestAnimationFrame(() => {
      const cancelBtn = root.querySelector("#confirm-cancel-btn");
      if (cancelBtn) cancelBtn.focus();
    });
  });
}

export function isMuted() {
  try {
    return localStorage.getItem(MUTE_KEY) === "1";
  } catch {
    return false;
  }
}

export function setMuted(muted) {
  try {
    localStorage.setItem(MUTE_KEY, muted ? "1" : "0");
  } catch { /* depolama engelli */ }
}

export function getTheme() {
  return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
}

export function setTheme(mode) {
  const next = mode === "dark" ? "dark" : "light";
  if (next === "dark") document.documentElement.setAttribute("data-theme", "dark");
  else document.documentElement.removeAttribute("data-theme");
  try {
    localStorage.setItem(THEME_KEY, next);
  } catch { /* ignore */ }
  return next;
}

export function toggleTheme() {
  return setTheme(getTheme() === "dark" ? "light" : "dark");
}

export function openQuickProductModal({ key, kind = "urun", name = "", grp = "", company = "", reg_type = "normal", cold_chain = false, onSaved = null }) {
  openModal({
    title: "Ürünü Hızlı Tanımla",
    body: `
      <div class="field">
        <label>Barkod / Anahtar</label>
        <input type="text" class="mono" value="${esc(key)}" readonly>
      </div>
      <div class="field">
        <label for="qp-name">Ürün Adı *</label>
        <input id="qp-name" type="text" value="${esc(name)}" placeholder="ör. Parol 500 mg Tablet" required>
      </div>
      <div class="form-row">
        <div class="field">
          <label for="qp-kind">Ürün Türü</label>
          <select id="qp-kind">
            <option value="urun" ${kind === "urun" ? "selected" : ""}>Ürün (Düz barkod / adet)</option>
            <option value="ilac" ${kind === "ilac" ? "selected" : ""}>İlaç (Karekod zorunlu)</option>
          </select>
        </div>
        <div class="field">
          <label for="qp-reg">Reçete / Mevzuat Sınıfı</label>
          <select id="qp-reg">
            <option value="normal" ${reg_type === "normal" ? "selected" : ""}>Normal Reçete / Standart</option>
            <option value="kirmizi" ${reg_type === "kirmizi" ? "selected" : ""}>Kırmızı Reçete (Uyuşturucu)</option>
            <option value="yesil" ${reg_type === "yesil" ? "selected" : ""}>Yeşil Reçete (Psikotrop)</option>
            <option value="mor" ${reg_type === "mor" ? "selected" : ""}>Mor Reçete (Kan Ürünü)</option>
            <option value="turuncu" ${reg_type === "turuncu" ? "selected" : ""}>Turuncu Reçete</option>
            <option value="kontrole_tabi" ${reg_type === "kontrole_tabi" ? "selected" : ""}>Kontrole Tabi İlaç</option>
          </select>
        </div>
      </div>
      <div class="form-row">
        <div class="field">
          <label for="qp-company">Firma</label>
          <input id="qp-company" type="text" value="${esc(company)}" placeholder="İsteğe bağlı">
        </div>
        <div class="field">
          <label for="qp-grp">Grup / Kategori</label>
          <input id="qp-grp" type="text" value="${esc(grp)}" placeholder="İsteğe bağlı">
        </div>
      </div>
      <label class="check-row">
        <input id="qp-cold" type="checkbox" ${cold_chain ? "checked" : ""}>
        <span>❄ Soğuk Zincir Ürünü (+2 / +8 °C buzdolabı takibi)</span>
      </label>
    `,
    actions: [
      { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
      {
        label: "Kaydet",
        className: "btn-primary",
        onClick: async (root, close) => {
          const nextName = root.querySelector("#qp-name").value.trim();
          if (!nextName) {
            toast("Ürün adı gerekli", "error");
            root.querySelector("#qp-name").focus();
            return;
          }
          const nextKind = root.querySelector("#qp-kind").value;
          const nextReg = root.querySelector("#qp-reg").value;
          const nextCold = root.querySelector("#qp-cold").checked;
          const nextGrp = root.querySelector("#qp-grp").value.trim();
          const nextCompany = root.querySelector("#qp-company").value.trim();
          const body = {
            name: nextName,
            kind: nextKind,
            reg_type: nextReg,
            cold_chain: nextCold,
            grp: nextGrp,
            company: nextCompany,
          };
          try {
            const res = await apiFetch(`/api/products/${encodeURIComponent(key)}`, {
              method: "PATCH",
              body,
            });
            close();
            toast("Ürün tanımlandı", "ok");
            if (onSaved) await onSaved(res.product);
          } catch (e) {
            toast(e.message, "error");
          }
        },
      },
    ],
    onMount: (root) => {
      const inp = root.querySelector("#qp-name");
      if (inp) setTimeout(() => inp.focus(), 20);
    },
  });
}

let audioCtx = null;
function beep(freq, startDelay, duration, type = "sine", vol = 0.14) {
  const Ctx = window.AudioContext || window.webkitAudioContext;
  if (!Ctx) return;
  if (!audioCtx) audioCtx = new Ctx();
  if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
  const t = audioCtx.currentTime + startDelay;
  const osc = audioCtx.createOscillator();
  const gain = audioCtx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, t);
  gain.gain.setValueAtTime(vol, t);
  gain.gain.exponentialRampToValueAtTime(0.001, t + duration);
  osc.connect(gain);
  gain.connect(audioCtx.destination);
  osc.start(t);
  osc.stop(t + duration + 0.02);
}

export function playSound(kind) {
  if (isMuted()) return;
  try {
    if (kind === "ok") {
      beep(880, 0, 0.08, "sine", 0.12);
      beep(1174, 0.08, 0.11, "sine", 0.13);
    } else if (kind === "warn") {
      beep(660, 0, 0.11, "triangle", 0.15);
      beep(660, 0.14, 0.11, "triangle", 0.15);
    } else if (kind === "error") {
      beep(240, 0, 0.14, "sawtooth", 0.12);
      beep(175, 0.14, 0.22, "sawtooth", 0.12);
    }
  } catch { /* audio engelli olabilir */ }
}

export const STATUS_BADGE = {
  acik: { label: "Açık", cls: "badge-ok" },
  kilitli: { label: "Kilitli", cls: "badge-warn" },
  kapali: { label: "Kapalı", cls: "badge-neutral" },
};

export function makeUuid(prefix = "id") {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

export function isModalOpen() {
  if (typeof document === "undefined") return false;
  const modal = document.getElementById("modal-root");
  return Boolean(modal && !modal.classList.contains("hidden"));
}

export function formatClock(serverTime) {
  if (serverTime && serverTime.length >= 19) return serverTime.slice(11, 19);
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export async function copyText(text) {
  if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  ta.remove();
}

export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const offlineQueue = {
  _key(sid) {
    return `${QUEUE_PREFIX}${sid}`;
  },
  list(sid) {
    try {
      const raw = localStorage.getItem(this._key(sid));
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  },
  add(sid, item) {
    const items = this.list(sid);
    items.push(item);
    try {
      localStorage.setItem(this._key(sid), JSON.stringify(items));
      return items.length;
    } catch {
      return null;
    }
  },
  removeMany(sid, uuids) {
    const drop = new Set(uuids);
    const left = this.list(sid).filter((x) => !drop.has(x.client_uuid));
    try {
      if (left.length) localStorage.setItem(this._key(sid), JSON.stringify(left));
      else localStorage.removeItem(this._key(sid));
    } catch { /* depolama engelli */ }
    return left.length;
  },
  count(sid) {
    return this.list(sid).length;
  },
  uuid() {
    return makeUuid("q");
  },
};
