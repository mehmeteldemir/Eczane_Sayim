import { apiFetch, markAuthenticated, setToken, setUnauthorizedHandler } from "./api.js";
import { closeModal, esc, getTheme, icons, isMuted, openModal, setMuted, toast, toggleTheme } from "./ui.js";
import * as viewDashboard from "./views/dashboard.js";
import * as viewPharmacies from "./views/pharmacies.js";
import * as viewScan from "./views/scan.js";
import * as viewSessions from "./views/sessions.js";
import * as viewLive from "./views/live.js";
import * as viewStock from "./views/stock.js";
import * as viewReport from "./views/report.js";
import * as viewIts from "./views/its.js";
import * as viewProducts from "./views/products.js";
import * as viewUsers from "./views/users.js";
import * as viewSystem from "./views/system.js";

const NAV_GROUPS = [
  { id: "overview", label: "Genel Bakış" },
  { id: "operations", label: "Sayım Süreci" },
  { id: "inventory", label: "Eczane, Stok & İTS" },
  { id: "management", label: "Yönetim" },
];

const NAV_ITEMS = [
  // 1. Genel Bakış
  { id: "dashboard", group: "overview", label: "Özet Panel", icon: icons.dashboard, roles: ["admin", "yetkili"], mod: viewDashboard },

  // 2. Sayım Süreci (Kronolojik operasyon akışı: Oturum Aç -> Okut -> İzle -> Raporla)
  { id: "sessions", group: "operations", label: "Oturumlar", icon: icons.sessions, roles: ["admin", "yetkili"], mod: viewSessions },
  { id: "scan", group: "operations", label: "Sayım Ekranı", icon: icons.scan, roles: ["admin", "yetkili", "sayimci"], mod: viewScan },
  { id: "live", group: "operations", label: "Canlı Takip", icon: icons.live, roles: ["admin", "yetkili"], mod: viewLive },
  { id: "report", group: "operations", label: "Raporlar", icon: icons.report, roles: ["admin", "yetkili"], mod: viewReport },

  // 3. Eczane, Stok & İTS (Hazırlık, veri tanımları ve İTS entegrasyonu)
  { id: "pharmacies", group: "inventory", label: "Eczaneler", icon: icons.pharmacy, roles: ["admin", "yetkili"], mod: viewPharmacies },
  { id: "stock", group: "inventory", label: "Stok Yükleme", icon: icons.stock, roles: ["admin", "yetkili"], mod: viewStock },
  { id: "products", group: "inventory", label: "Ürün Kataloğu", icon: icons.products, roles: ["admin", "yetkili"], mod: viewProducts },
  { id: "its", group: "inventory", label: "İTS Bildirimleri", icon: icons.its, roles: ["admin", "yetkili"], mod: viewIts },

  // 4. Yönetim (Sistem kuralları, yedekleme ve yetkilendirme)
  { id: "users", group: "management", label: "Kullanıcılar", icon: icons.users, roles: ["admin"], mod: viewUsers },
  { id: "system", group: "management", label: "Sistem Ayarları", icon: icons.system, roles: ["admin"], mod: viewSystem },
];

const ROLE_NAMES = { admin: "Yönetici", yetkili: "Yetkili", sayimci: "Sayımcı" };
const REMEMBER_USER_KEY = "sayim_remember_user";
const TERMINAL_MODE_KEY = "sayim_terminal_mode";

function isTerminalModeEnabled() {
  try {
    return localStorage.getItem(TERMINAL_MODE_KEY) === "1";
  } catch {
    return false;
  }
}

function setTerminalModeEnabled(enabled) {
  try {
    if (enabled) localStorage.setItem(TERMINAL_MODE_KEY, "1");
    else localStorage.removeItem(TERMINAL_MODE_KEY);
  } catch { /* ignore */ }
}

function syncLoginHelpers() {
  const userEl = document.getElementById("login-username");
  const remEl = document.getElementById("login-remember");
  const termBtn = document.getElementById("login-terminal-mode");
  if (userEl && remEl) {
    try {
      const remembered = localStorage.getItem(REMEMBER_USER_KEY) || "";
      if (remembered) {
        userEl.value = remembered;
        remEl.checked = true;
      } else {
        remEl.checked = false;
      }
    } catch { /* ignore */ }
  }
  if (termBtn) {
    const active = isTerminalModeEnabled();
    termBtn.classList.toggle("is-active", active);
    termBtn.setAttribute("aria-pressed", active ? "true" : "false");
  }
}

const state = {
  user: null,
  config: {},
  currentView: null,
  activeSessionId: null,
  activePharmacyId: null,
  pendingItsSessionId: null,
  openSessionsCount: null,
};

let currentCleanup = null;
let navSeq = 0;

function runCleanup() {
  if (typeof currentCleanup === "function") {
    try {
      currentCleanup();
    } catch { /* ignore */ }
  }
  currentCleanup = null;
}

const loginScreen = document.getElementById("login-screen");
const forcePwScreen = document.getElementById("force-pw-screen");
const appShell = document.getElementById("app-shell");
const sidebar = document.getElementById("sidebar");
const sidebarBackdrop = document.getElementById("sidebar-backdrop");
const sidebarNav = document.getElementById("sidebar-nav");
const viewRoot = document.getElementById("view-root");
const pageSection = document.getElementById("page-section");
const pageTitle = document.getElementById("page-title");
const quickScanBtn = document.getElementById("quick-scan-btn");
const mobileQrBtn = document.getElementById("mobile-qr-btn");
const soundToggle = document.getElementById("sound-toggle");
const themeToggle = document.getElementById("theme-toggle");
const changePwBtn = document.getElementById("change-pw-btn");
const logoutBtn = document.getElementById("logout-btn");
const topProgress = document.getElementById("top-progress");
const netStatusPill = document.getElementById("net-status-pill");
const cmdPaletteBtn = document.getElementById("cmd-palette-btn");

let progressHideTimer = null;
function startTopProgress() {
  if (!topProgress) return;
  clearTimeout(progressHideTimer);
  topProgress.classList.remove("is-done");
  topProgress.classList.add("is-loading");
}

function finishTopProgress() {
  if (!topProgress) return;
  topProgress.classList.remove("is-loading");
  topProgress.classList.add("is-done");
  progressHideTimer = setTimeout(() => {
    topProgress.classList.remove("is-done");
  }, 240);
}

function syncNetworkStatus(notify = false) {
  const online = navigator.onLine !== false;
  if (netStatusPill) {
    netStatusPill.classList.toggle("hidden", online);
  }
  if (notify) {
    toast(
      online
        ? "Ağ bağlantısı yeniden sağlandı"
        : "İnternet/sunucu bağlantısı kesildi — çevrimdışı mod",
      online ? "ok" : "warn"
    );
  }
}

function readHashView() {
  const raw = (window.location.hash || "").replace(/^#\/?/, "").trim();
  return raw || null;
}

function openCommandPalette() {
  if (!state.user) return;
  const modalRoot = document.getElementById("modal-root");
  if (modalRoot && !modalRoot.classList.contains("hidden")) return;

  const allowed = allowedNav();
  const actions = [
    ...allowed.map((item) => {
      const grp = NAV_GROUPS.find((g) => g.id === item.group);
      return {
        id: `nav:${item.id}`,
        label: item.label,
        hint: grp ? grp.label : "Ekran",
        icon: item.icon,
        run: () => navigate(item.id),
      };
    }),
    {
      id: "act:mobile-qr",
      label: "Mobil Bağlantı (QR Kod)",
      hint: "Bağlantı",
      icon: icons.qr,
      run: () => openMobileQrModal(),
    },
    {
      id: "act:theme",
      label: getTheme() === "dark" ? "Açık Temaya Geç" : "Koyu Temaya Geç",
      hint: "Görünüm",
      icon: getTheme() === "dark" ? icons.sun : icons.moon,
      run: () => {
        toggleTheme();
        renderThemeButton();
      },
    },
    {
      id: "act:sound",
      label: isMuted() ? "Okutma Sesini Aç" : "Okutma Sesini Kapat",
      hint: "Ses",
      icon: isMuted() ? icons.soundOn : icons.soundOff,
      run: () => {
        setMuted(!isMuted());
        renderSoundButton();
      },
    },
  ];

  openModal({
    title: "Hızlı Geçiş (Ctrl+K)",
    body: `
      <div class="field" style="margin-bottom:4px;">
        <input id="cmd-search-input" type="search" placeholder="Ekran veya işlem ara... (ör. rapor, katalog, oturum)" autocomplete="off">
      </div>
      <div id="cmd-list" class="cmd-list" role="listbox"></div>
    `,
    onMount: (root, close) => {
      const inp = root.querySelector("#cmd-search-input");
      const listEl = root.querySelector("#cmd-list");
      let filtered = [...actions];
      let activeIdx = 0;

      const execute = (act) => {
        if (!act) return;
        close();
        act.run();
      };

      const renderList = () => {
        if (!filtered.length) {
          listEl.innerHTML = `<div class="empty-state" style="padding:18px;">Eşleşen ekran veya komut bulunamadı.</div>`;
          return;
        }
        if (activeIdx >= filtered.length) activeIdx = 0;
        listEl.innerHTML = filtered
          .map((act, idx) => `
            <button type="button" class="cmd-item ${idx === activeIdx ? "is-selected" : ""}" data-idx="${idx}" role="option" aria-selected="${idx === activeIdx ? "true" : "false"}">
              <span class="cmd-item-ico">${act.icon}</span>
              <span class="cmd-item-lbl">${esc(act.label)}</span>
              <span class="cmd-item-hint">${esc(act.hint)}</span>
            </button>
          `)
          .join("");
        listEl.querySelectorAll(".cmd-item").forEach((btn) => {
          btn.onclick = () => execute(filtered[Number(btn.dataset.idx)]);
        });
      };

      inp.oninput = () => {
        const term = inp.value.trim().toLocaleLowerCase("tr-TR");
        filtered = term
          ? actions.filter((a) =>
              `${a.label} ${a.hint}`.toLocaleLowerCase("tr-TR").includes(term)
            )
          : [...actions];
        activeIdx = 0;
        renderList();
      };

      inp.addEventListener("keydown", (ev) => {
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          if (filtered.length) {
            activeIdx = (activeIdx + 1) % filtered.length;
            renderList();
          }
        } else if (ev.key === "ArrowUp") {
          ev.preventDefault();
          if (filtered.length) {
            activeIdx = (activeIdx - 1 + filtered.length) % filtered.length;
            renderList();
          }
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          execute(filtered[activeIdx]);
        }
      });

      renderList();
      setTimeout(() => inp.focus(), 20);
    },
  });
}

function showScreen(which) {
  loginScreen.classList.toggle("hidden", which !== "login");
  forcePwScreen.classList.toggle("hidden", which !== "force");
  appShell.classList.toggle("hidden", which !== "app");
}

function toggleDrawer(open) {
  sidebar.classList.toggle("open", open);
  sidebarBackdrop.classList.toggle("hidden", !open);
  const menuBtn = document.getElementById("menu-toggle");
  if (menuBtn) menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
}

function renderMobileQrButton() {
  if (!mobileQrBtn) return;
  mobileQrBtn.setAttribute("aria-label", "Mobil Bağlantı (QR)");
  mobileQrBtn.setAttribute("title", "Mobil Bağlantı (QR Kod)");
  mobileQrBtn.innerHTML = `${icons.qr} <span class="btn-label">Mobil QR</span>`;
}

function openMobileQrModal() {
  let activeUrl = "";
  const loadQr = async (box, ip) => {
    if (!box) return;
    try {
      const qs = ip ? `?ip=${encodeURIComponent(ip)}` : "";
      const data = await apiFetch(`/api/system/mobile-connect${qs}`);
      activeUrl = data.primary_url || "";
      const ipButtons = (data.urls || []).length > 1
        ? `<div class="mobile-qr-ips">${data.urls.map((u) => `
            <button type="button" class="btn btn-sm ${u.ip === data.primary_ip ? "btn-primary" : "btn-ghost"}" data-qr-ip="${esc(u.ip)}">${esc(u.ip)}</button>
          `).join("")}</div>`
        : "";
      const lanWarn = data.lan_available
        ? ""
        : `<div class="alert alert-warn">Yerel ağ (Wi-Fi/Ethernet) IP adresi bulunamadı; yalnızca yerel adres gösteriliyor.</div>`;
      const httpsNote = data.https_enabled
        ? `<li><strong>Güvenli değil uyarısını kalıcı kaldırmak için:</strong> Telefonda aşağıdaki <em>Sertifikayı İndir</em> bağlantısına dokunup CA sertifikası olarak yükleyin (Android: <em>Ayarlar → Güvenlik → Sertifika yükle → CA sertifikası</em>; iPhone: <em>Ayarlar → Profil İndirildi → Yükle</em> ve ardından <em>Hakkında → Sertifika Güven Ayarları</em>).</li>`
        : "";
      const certBtn = data.ca_cert_url
        ? `<a class="btn btn-sm btn-outline" href="/sertifika.crt" download="sayim_ca.crt">Güvenli Sertifikayı İndir (sayim_ca.crt)</a>`
        : "";
      const qrImg = typeof data.qr_data_uri === "string" && data.qr_data_uri.startsWith("data:image/")
        ? `<img src="${esc(data.qr_data_uri)}" alt="Mobil bağlantı QR kodu" width="220" height="220">`
        : `<div class="soft" style="padding:18px;font-size:12.5px;">QR görseli oluşturulamadı</div>`;
      box.innerHTML = `
        ${lanWarn}
        <div class="mobile-qr-frame">
          ${qrImg}
        </div>
        <div class="mobile-qr-url">${esc(activeUrl)}</div>
        ${ipButtons}
        ${certBtn}
        <ol class="mobile-qr-steps">
          <li>Telefonun bu bilgisayar ile <strong>aynı Wi-Fi ağında</strong> olduğundan emin olun.</li>
          <li>Telefon kamerasını QR koda tutun ve açılan bağlantıya dokunun.</li>
          ${httpsNote}
        </ol>
      `;
      box.querySelectorAll("[data-qr-ip]").forEach((btn) => {
        btn.onclick = () => loadQr(box, btn.dataset.qrIp);
      });
    } catch (err) {
      box.innerHTML = `<div class="alert alert-error">${esc(err.message || "QR kod oluşturulamadı")}</div>`;
    }
  };

  openModal({
    title: "Mobil Bağlantı (QR Kod)",
    body: `
      <div id="mobile-qr-box" class="mobile-qr-box">
        <div class="muted">Ağ adresi ve QR kod hazırlanıyor...</div>
      </div>
    `,
    onMount: (root) => {
      loadQr(root.querySelector("#mobile-qr-box"), null);
    },
    actions: [
      { label: "Kapat", className: "btn-ghost", onClick: (_, close) => close() },
      {
        label: "Adresi Kopyala",
        className: "btn-primary",
        onClick: async () => {
          if (!activeUrl) return;
          try {
            await navigator.clipboard.writeText(activeUrl);
            toast("Bağlantı adresi kopyalandı", "ok");
          } catch {
            toast(activeUrl, "info");
          }
        },
      },
    ],
  });
}

function renderSoundButton() {
  const muted = isMuted();
  const label = muted ? "Ses Kapalı" : "Ses Açık";
  soundToggle.setAttribute("aria-label", label);
  soundToggle.setAttribute("title", label);
  soundToggle.innerHTML = `${muted ? icons.soundOff : icons.soundOn} <span class="btn-label">${label}</span>`;
}

function renderThemeButton() {
  const dark = getTheme() === "dark";
  const label = dark ? "Açık Tema" : "Koyu Tema";
  themeToggle.setAttribute("aria-label", label);
  themeToggle.setAttribute("title", label);
  themeToggle.innerHTML = `${dark ? icons.sun : icons.moon} <span class="btn-label">${label}</span>`;
}

function renderAccountButtons() {
  if (changePwBtn) {
    changePwBtn.innerHTML = `${icons.key} <span>Şifre</span>`;
  }
  if (logoutBtn) {
    logoutBtn.innerHTML = `${icons.logout} <span>Çıkış</span>`;
  }
  if (quickScanBtn) {
    quickScanBtn.innerHTML = `${icons.scan} <span class="btn-label">Sayım Ekranı</span>`;
  }
}

async function reloadConfig() {
  try {
    const cfgRes = await apiFetch("/api/config");
    state.config = cfgRes.config || {};
  } catch {
    state.config = {};
  }
  return state.config;
}

async function refreshOpenSessionsBadge() {
  if (!state.user || state.user.role === "sayimci") return;
  try {
    const res = await apiFetch("/api/sessions");
    const openCnt = (res.sessions || []).filter((s) => s.status === "acik").length;
    if (state.openSessionsCount !== openCnt) {
      state.openSessionsCount = openCnt;
      renderNav();
    }
  } catch { /* ignore */ }
}

function allowedNav() {
  if (!state.user) return [];
  return NAV_ITEMS.filter((item) => item.roles.includes(state.user.role));
}

function renderNav() {
  const items = allowedNav();
  const showGroupHeaders = items.length > 1;

  const groupedHtml = NAV_GROUPS.map((grp) => {
    const grpItems = items.filter((it) => it.group === grp.id);
    if (!grpItems.length) return "";
    return `
      <div class="nav-group" role="group" aria-label="${esc(grp.label)}">
        ${showGroupHeaders ? `<div class="nav-group-label">${esc(grp.label)}</div>` : ""}
        <div class="nav-group-items">
          ${grpItems.map((it) => {
            const isActive = state.currentView === it.id;
            const badgeHtml = it.id === "sessions" && state.openSessionsCount > 0
              ? `<span class="nav-badge" title="${state.openSessionsCount} açık sayım oturumu">${state.openSessionsCount}</span>`
              : "";
            return `
              <button type="button" class="nav-item ${isActive ? "active" : ""}" data-view="${it.id}" ${isActive ? 'aria-current="page"' : ""}>
                <span class="nav-icon">${it.icon}</span>
                <span class="nav-label">${esc(it.label)}</span>
                ${badgeHtml}
              </button>
            `;
          }).join("")}
        </div>
      </div>
    `;
  }).join("");

  sidebarNav.innerHTML = groupedHtml;

  sidebarNav.querySelectorAll(".nav-item").forEach((btn) => {
    btn.onclick = () => {
      toggleDrawer(false);
      navigate(btn.dataset.view);
    };
  });
}

async function navigate(viewId, { updateHash = true } = {}) {
  closeModal();
  runCleanup();
  const mySeq = ++navSeq;
  const allowed = allowedNav();
  const target = allowed.find((x) => x.id === viewId) || allowed[0];
  if (!target) return;
  state.currentView = target.id;
  if (updateHash && window.location.hash !== `#${target.id}`) {
    try {
      window.history.replaceState(null, "", `#${target.id}`);
    } catch {
      window.location.hash = target.id;
    }
  }
  const grp = NAV_GROUPS.find((g) => g.id === target.group);
  if (pageSection) {
    pageSection.textContent = grp ? grp.label : "Sayım";
  }
  if (quickScanBtn) {
    const canScan = allowed.some((x) => x.id === "scan");
    quickScanBtn.classList.toggle("hidden", !canScan || target.id === "scan");
  }
  renderNav();
  startTopProgress();
  let cleanup = null;
  try {
    cleanup = await target.mod.render(viewRoot, {
      user: state.user,
      config: state.config,
      navigate,
      reloadConfig,
      setTitle: (t) => { pageTitle.textContent = t; },
      setOpenSessionsCount: (cnt) => {
        const next = Number(cnt) || 0;
        if (state.openSessionsCount !== next) {
          state.openSessionsCount = next;
          renderNav();
        }
      },
      get activeSessionId() { return state.activeSessionId; },
      setActiveSessionId: (id) => { state.activeSessionId = id; },
      get activePharmacyId() { return state.activePharmacyId; },
      setActivePharmacyId: (id) => { state.activePharmacyId = id; },
      setPendingItsSessionId: (id) => { state.pendingItsSessionId = id; },
      consumePendingItsSessionId: () => {
        const id = state.pendingItsSessionId;
        state.pendingItsSessionId = null;
        return id;
      },
    });
  } finally {
    if (mySeq === navSeq) finishTopProgress();
  }
  if (mySeq !== navSeq) {
    if (typeof cleanup === "function") {
      try { cleanup(); } catch { /* ignore */ }
    }
    return;
  }
  viewRoot.classList.remove("view-enter");
  void viewRoot.offsetWidth;
  viewRoot.classList.add("view-enter");
  currentCleanup = typeof cleanup === "function" ? cleanup : null;
}

async function enterApp(user) {
  markAuthenticated(true);
  state.user = user;
  if (user.must_change_password) {
    document.getElementById("force-pw-error").classList.add("hidden");
    document.getElementById("force-pw-form").reset();
    showScreen("force");
    return;
  }

  await reloadConfig();

  const roleLabel = ROLE_NAMES[user.role] || user.role;
  const displayName = (user.full_name || "").trim() || user.username;
  document.getElementById("sb-avatar").textContent = (displayName[0] || "U").toLocaleUpperCase("tr-TR");
  document.getElementById("sb-fullname").textContent = displayName;
  const userHandleEl = document.getElementById("sb-username");
  if (userHandleEl) {
    userHandleEl.textContent = `@${user.username}`;
  }
  const roleEl = document.getElementById("sb-role");
  roleEl.textContent = roleLabel;
  roleEl.dataset.role = user.role || "";

  renderAccountButtons();
  renderMobileQrButton();
  renderThemeButton();
  renderSoundButton();
  syncNetworkStatus(false);
  showScreen("app");

  refreshOpenSessionsBadge();
  const hashView = readHashView();
  const allowed = allowedNav();
  const hashAllowed = hashView && allowed.some((x) => x.id === hashView) ? hashView : null;
  const defaultView = hashAllowed || ((isTerminalModeEnabled() || user.role === "sayimci") ? "scan" : "dashboard");
  await navigate(defaultView);
}

function logoutToLogin() {
  navSeq++;
  closeModal();
  runCleanup();
  toggleDrawer(false);
  markAuthenticated(false);
  if (typeof viewIts.clearItsRuntimeSecrets === "function") {
    viewIts.clearItsRuntimeSecrets();
  }
  setToken("");
  state.user = null;
  state.currentView = null;
  state.activeSessionId = null;
  state.activePharmacyId = null;
  state.pendingItsSessionId = null;
  state.openSessionsCount = null;
  document.getElementById("login-error").classList.add("hidden");
  document.getElementById("login-username").value = "";
  const pwEl = document.getElementById("login-password");
  pwEl.value = "";
  pwEl.type = "password";
  syncLoginHelpers();
  showScreen("login");
  const userInput = document.getElementById("login-username");
  if (userInput.value) document.getElementById("login-password").focus();
  else userInput.focus();
}

setUnauthorizedHandler(() => {
  logoutToLogin();
  toast("Oturumunuz sonlandı, yeniden giriş yapın", "warn");
});

const loginPwToggle = document.getElementById("login-pw-toggle");
if (loginPwToggle) {
  loginPwToggle.onclick = () => {
    const pwEl = document.getElementById("login-password");
    const show = pwEl.type === "password";
    pwEl.type = show ? "text" : "password";
    loginPwToggle.setAttribute("aria-pressed", show ? "true" : "false");
    loginPwToggle.setAttribute("title", show ? "Şifreyi gizle" : "Şifreyi göster");
  };
}

const loginTermBtn = document.getElementById("login-terminal-mode");
if (loginTermBtn) {
  loginTermBtn.onclick = () => {
    const next = !isTerminalModeEnabled();
    setTerminalModeEnabled(next);
    syncLoginHelpers();
    toast(next ? "El Terminali Modu aktif: girişte Sayım Ekranı açılacak" : "El Terminali Modu kapatıldı", "info");
  };
}

const loginForgotBtn = document.getElementById("login-forgot-btn");
if (loginForgotBtn) {
  loginForgotBtn.onclick = () => {
    openModal({
      title: "Şifre Sıfırlama",
      body: `
        <p style="margin-top:0;">Güvenlik nedeniyle şifreler yalnızca eczane veya sistem yöneticisi tarafından sıfırlanabilir.</p>
        <p class="muted" style="margin-bottom:0;">Lütfen yöneticinizden <strong>Kullanıcılar</strong> ekranı üzerinden şifrenizi sıfırlamasını isteyin; size verilecek geçici şifre ile giriş yaptığınızda yeni şifrenizi belirleyebilirsiniz.</p>
      `,
      actions: [{ label: "Anladım", className: "btn-primary", onClick: (_, close) => close() }],
    });
  };
}

const loginHelpBtn = document.getElementById("login-help-btn");
if (loginHelpBtn) {
  loginHelpBtn.onclick = () => {
    openModal({
      title: "Yardım & Hızlı Kullanım",
      body: `
        <div style="display:flex;flex-direction:column;gap:10px;font-size:13.5px;">
          <div><strong>1. Karekod &amp; Barkod Okutma:</strong> USB veya Bluetooth el terminali ile Sayım Ekranı üzerinden kesintisiz okutma yapabilirsiniz.</div>
          <div><strong>2. Çevrimdışı Çalışma:</strong> İnternet veya yerel ağ bağlantısı kesilse bile okumalar cihazda kuyruğa alınır ve bağlantı geldiğinde tek tıkla gönderilir.</div>
          <div><strong>3. El Terminali Modu:</strong> Giriş kartındaki <em>El Terminali Modu</em> seçeneği açıkken giriş yaptığınızda doğrudan Sayım Ekranına yönlendirilirsiniz.</div>
        </div>
      `,
      actions: [{ label: "Kapat", className: "btn-primary", onClick: (_, close) => close() }],
    });
  };
}

document.getElementById("login-form").onsubmit = async (e) => {
  e.preventDefault();
  const errBox = document.getElementById("login-error");
  const btn = document.getElementById("login-submit");
  const usernameVal = document.getElementById("login-username").value.trim();
  const rememberChk = document.getElementById("login-remember");
  errBox.classList.add("hidden");
  btn.disabled = true;
  try {
    const res = await apiFetch("/api/login", {
      method: "POST",
      skipAuthRedirect: true,
      body: {
        username: usernameVal,
        password: document.getElementById("login-password").value,
      },
    });
    try {
      if (rememberChk && rememberChk.checked && usernameVal) {
        localStorage.setItem(REMEMBER_USER_KEY, usernameVal);
      } else {
        localStorage.removeItem(REMEMBER_USER_KEY);
      }
      localStorage.removeItem("sayim_token");
    } catch { /* ignore */ }
    markAuthenticated(true);
    await enterApp(res.user);
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  } finally {
    btn.disabled = false;
  }
};

document.getElementById("force-pw-form").onsubmit = async (e) => {
  e.preventDefault();
  const errBox = document.getElementById("force-pw-error");
  errBox.classList.add("hidden");
  const old_password = document.getElementById("force-old-pw").value;
  const new_password = document.getElementById("force-new-pw").value;
  const new_password2 = document.getElementById("force-new-pw2").value;
  if (new_password !== new_password2) {
    errBox.textContent = "Yeni şifreler eşleşmiyor";
    errBox.classList.remove("hidden");
    return;
  }
  try {
    await apiFetch("/api/me/password", {
      method: "POST",
      body: { old_password, new_password },
    });
    const me = await apiFetch("/api/me");
    toast("Şifreniz güncellendi", "ok");
    await enterApp(me.user);
  } catch (err) {
    errBox.textContent = err.message;
    errBox.classList.remove("hidden");
  }
};

document.getElementById("force-logout-btn").onclick = async () => {
  try { await apiFetch("/api/logout", { method: "POST" }); } catch { /* ignore */ }
  logoutToLogin();
};

document.getElementById("logout-btn").onclick = async () => {
  try { await apiFetch("/api/logout", { method: "POST" }); } catch { /* ignore */ }
  logoutToLogin();
};

document.getElementById("change-pw-btn").onclick = () => {
  openModal({
    title: "Şifre Değiştir",
    body: `
      <div class="field"><label for="cp-old">Mevcut Şifre</label><input id="cp-old" type="password"></div>
      <div class="field"><label for="cp-new">Yeni Şifre</label><input id="cp-new" type="password" placeholder="En az 6 karakter"></div>
      <div class="field"><label for="cp-new2">Yeni Şifre (Tekrar)</label><input id="cp-new2" type="password"></div>
    `,
    actions: [
      { label: "Vazgeç", className: "btn-ghost", onClick: (_, c) => c() },
      {
        label: "Şifreyi Güncelle",
        className: "btn-primary",
        onClick: async (root, close) => {
          const old_password = root.querySelector("#cp-old").value;
          const new_password = root.querySelector("#cp-new").value;
          const new_password2 = root.querySelector("#cp-new2").value;
          if (new_password !== new_password2) {
            toast("Yeni şifreler eşleşmiyor", "error");
            return;
          }
          try {
            await apiFetch("/api/me/password", {
              method: "POST",
              body: { old_password, new_password },
            });
            close();
            toast("Şifreniz değiştirildi", "ok");
          } catch (err) {
            toast(err.message, "error");
          }
        },
      },
    ],
  });
};

if (quickScanBtn) {
  quickScanBtn.onclick = () => navigate("scan");
}
if (cmdPaletteBtn) {
  cmdPaletteBtn.onclick = openCommandPalette;
}

window.addEventListener("hashchange", () => {
  if (!state.user) return;
  const hv = readHashView();
  if (hv && hv !== state.currentView && allowedNav().some((x) => x.id === hv)) {
    navigate(hv, { updateHash: false });
  }
});

window.addEventListener("online", () => syncNetworkStatus(true));
window.addEventListener("offline", () => syncNetworkStatus(true));

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && sidebar.classList.contains("open")) {
    toggleDrawer(false);
    return;
  }
  if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === "k") {
    e.preventDefault();
    openCommandPalette();
  }
});

if (mobileQrBtn) {
  mobileQrBtn.onclick = openMobileQrModal;
}
soundToggle.onclick = () => {
  setMuted(!isMuted());
  renderSoundButton();
};

themeToggle.onclick = () => {
  toggleTheme();
  renderThemeButton();
};
renderAccountButtons();
renderMobileQrButton();
renderThemeButton();

document.getElementById("menu-toggle").onclick = () => toggleDrawer(true);
document.getElementById("sidebar-close").onclick = () => toggleDrawer(false);
sidebarBackdrop.onclick = () => toggleDrawer(false);

const desktopMediaQuery = window.matchMedia("(min-width: 761px)");
const handleViewportChange = (event) => {
  if (event.matches) toggleDrawer(false);
};
if (desktopMediaQuery.addEventListener) {
  desktopMediaQuery.addEventListener("change", handleViewportChange);
} else if (desktopMediaQuery.addListener) {
  desktopMediaQuery.addListener(handleViewportChange);
}

(async function boot() {
  syncLoginHelpers();
  try {
    const me = await apiFetch("/api/me", { skipAuthRedirect: true });
    await enterApp(me.user);
  } catch {
    showScreen("login");
  }
})();
