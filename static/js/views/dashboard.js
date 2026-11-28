import { apiFetch, subscribeServerEvents } from "../api.js";
import { esc, fmtDateTime, fmtNum, icons, renderSkeleton, toast } from "../ui.js";

function formatClock(serverTime) {
  if (serverTime && serverTime.length >= 19) return serverTime.slice(11, 19);
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function isModalOpen() {
  const modal = document.getElementById("modal-root");
  return Boolean(modal && !modal.classList.contains("hidden"));
}

async function copyText(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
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

export async function render(container, ctx) {
  if (ctx.user?.role === "sayimci") {
    ctx.navigate("scan");
    return;
  }

  ctx.setTitle("Yönetici Özet Paneli");

  let disposed = false;
  let inFlight = false;
  let fetchSeq = 0;
  let pollTimer = null;

  container.innerHTML = `
    <div class="dash-toolbar card">
      <div class="lan-box">
        <div class="dash-lan-meta">
          <span class="dash-lan-title">Ağ / El Terminali Bağlantısı</span>
          <div id="dash-lan-urls" class="lan-urls">
            <span class="muted">Adres algılanıyor...</span>
          </div>
        </div>
        <div class="dash-toolbar-actions">
          <span id="dash-updated" class="soft num" style="font-size:12px;">Son: —</span>
          <button id="dash-refresh" type="button" class="btn btn-sm btn-outline">${icons.refresh} Yenile</button>
        </div>
      </div>
    </div>

    <div id="dash-skel">${renderSkeleton("dashboard")}</div>
    <div id="dash-content" class="hidden" style="display:flex;flex-direction:column;gap:16px;">
      <div id="dash-onboard" class="hidden"></div>
      <div id="dash-kpis" class="grid-4"></div>

      <div class="card">
        <div class="card-head">
          <div>
            <h3 class="card-title">Aktif Sayım Oturumları</h3>
            <span class="soft" style="font-size:12px;">Devam eden sayımlara doğrudan katılın veya canlı izleyin</span>
          </div>
          <button id="dash-go-sessions" type="button" class="btn btn-sm btn-outline">Tüm Oturumlar</button>
        </div>
        <div id="dash-sessions"></div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-head">
            <h3 class="card-title">Son 12 Saat Sayım Hızı</h3>
            <span class="soft" style="font-size:12px;">Saatlik okutulan adet</span>
          </div>
          <div id="dash-hourly"></div>
        </div>

        <div class="card">
          <div class="card-head">
            <h3 class="card-title">Bölge / Raf Dağılımı</h3>
            <span class="soft" style="font-size:12px;">Açık oturumlar</span>
          </div>
          <div id="dash-areas"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Ekip Performansı</h3>
          <span id="dash-users-scope" class="soft" style="font-size:12px;"></span>
        </div>
        <div id="dash-users"></div>
      </div>
    </div>
  `;

  const lanEl = container.querySelector("#dash-lan-urls");
  const updatedEl = container.querySelector("#dash-updated");
  const refreshBtn = container.querySelector("#dash-refresh");
  const skelEl = container.querySelector("#dash-skel");
  const contentEl = container.querySelector("#dash-content");
  const onboardEl = container.querySelector("#dash-onboard");
  const kpisEl = container.querySelector("#dash-kpis");
  const hourlyEl = container.querySelector("#dash-hourly");
  const areasEl = container.querySelector("#dash-areas");
  const sessionsEl = container.querySelector("#dash-sessions");
  const usersEl = container.querySelector("#dash-users");
  const usersScopeEl = container.querySelector("#dash-users-scope");

  container.querySelector("#dash-go-sessions").onclick = () => ctx.navigate("sessions");

  function renderNetwork(net) {
    const urls = net?.lan_urls || [];
    if (!urls.length) {
      lanEl.innerHTML = `<span class="soft">Yerel adres algılanamadı (Port: ${esc(net?.port || 5000)})</span>`;
      return;
    }
    lanEl.innerHTML = urls.map((u) => `
      <span class="badge badge-primary mono">${esc(u)}</span>
      <button type="button" class="btn btn-sm btn-outline dash-copy-url" data-url="${esc(u)}">${icons.copy} Kopyala</button>
    `).join("");

    lanEl.querySelectorAll(".dash-copy-url").forEach((btn) => {
      btn.onclick = async () => {
        try {
          await copyText(btn.dataset.url);
          toast(`Kopyalandı: ${btn.dataset.url}`, "ok");
        } catch {
          toast("Kopyalanamadı", "error");
        }
      };
    });
  }

  function renderOnboarding(k) {
    if ((k.total_sessions || 0) > 0) {
      onboardEl.classList.add("hidden");
      onboardEl.innerHTML = "";
      return;
    }
    const phDone = (k.active_pharmacies || 0) > 0;
    onboardEl.classList.remove("hidden");
    onboardEl.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h3 class="card-title">Hızlı Başlangıç</h3>
            <div class="soft" style="font-size:12.5px;">İlk sayımınızı başlatmak için aşağıdaki adımları sırayla tamamlayın.</div>
          </div>
        </div>
        <div class="onboard-grid">
          <div class="onboard-step ${phDone ? "is-done" : ""}">
            <div>
              <div style="font-weight:700;margin-bottom:4px;">
                <span class="onboard-step-num">${phDone ? "✓" : "1"}</span>Eczane Kaydet
              </div>
              <div class="soft" style="font-size:12.5px;">${phDone ? `${fmtNum(k.active_pharmacies)} aktif eczane hazır.` : "Sayım yapılacak eczane bilgilerini sisteme ekleyin."}</div>
            </div>
            <div><button type="button" class="btn btn-sm ${phDone ? "btn-outline" : "btn-primary"} dash-ob-nav" data-view="pharmacies">Eczanelere Git</button></div>
          </div>
          <div class="onboard-step">
            <div>
              <div style="font-weight:700;margin-bottom:4px;">
                <span class="onboard-step-num">2</span>Stok Listesi Yükle (İsteğe Bağlı)
              </div>
              <div class="soft" style="font-size:12.5px;">Karşılaştırmalı rapor için eczane programından aldığınız stok Excel'ini yükleyin.</div>
            </div>
            <div><button type="button" class="btn btn-sm btn-outline dash-ob-nav" data-view="stock">Stok Yüklemeye Git</button></div>
          </div>
          <div class="onboard-step">
            <div>
              <div style="font-weight:700;margin-bottom:4px;">
                <span class="onboard-step-num">3</span>Sayım Oturumu Aç
              </div>
              <div class="soft" style="font-size:12.5px;">Eczaneyi seçip yeni oturumu açın ve barkod/karekod okutmaya başlayın.</div>
            </div>
            <div><button type="button" class="btn btn-sm btn-primary dash-ob-nav" data-view="sessions">Oturumlara Git</button></div>
          </div>
        </div>
      </div>
    `;
    onboardEl.querySelectorAll(".dash-ob-nav").forEach((b) => {
      b.onclick = () => ctx.navigate(b.dataset.view);
    });
  }

  function renderKPIs(k) {
    kpisEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Açık Oturumlar</div>
        <div class="kpi-value">${fmtNum(k.open_sessions)}</div>
        <div class="kpi-sub">Toplam: <strong>${fmtNum(k.total_sessions)}</strong> · Aktif eczane: <strong>${fmtNum(k.active_pharmacies)}</strong></div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">Bugünkü Okutma</div>
        <div class="kpi-value">${fmtNum(k.scans_today)}</div>
        <div class="kpi-sub">Toplam adet: <strong>${fmtNum(k.units_today)}</strong></div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">Anlık Ekip Hızı</div>
        <div class="kpi-value">${fmtNum(k.rate_per_min)} <span style="font-size:13px;font-weight:500;" class="muted">okuma/dk</span></div>
        <div class="kpi-sub">Son 15 dk: <strong>${fmtNum(k.scans_last_15m)}</strong> · Aktif sayımcı: <strong>${fmtNum(k.active_users_today)}</strong></div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">SKT Riski (Açık Oturum)</div>
        <div class="pills" style="margin-top:4px;">
          <span class="badge badge-error">Geçmiş: ${fmtNum(k.expired_units)} ad.</span>
          <span class="badge badge-warn">Yakın: ${fmtNum(k.near_expiry_units)} ad.</span>
        </div>
        <div class="kpi-sub" style="margin-top:6px;">Katalog: <strong>${fmtNum(k.catalog_products)}</strong> ürün</div>
      </div>
    `;
  }

  function renderHourly(hourly) {
    const list = hourly || [];
    const maxUnits = Math.max(...list.map((x) => x.units || 0), 0);
    if (!list.length || maxUnits === 0) {
      hourlyEl.innerHTML = `<div class="empty-state" style="padding:24px 12px;">Son 12 saatte okutma kaydı bulunmuyor.</div>`;
      return;
    }
    hourlyEl.innerHTML = `
      <div class="bar-chart">
        ${list.map((h) => {
          const pct = maxUnits ? Math.round((100 * (h.units || 0)) / maxUnits) : 0;
          const heightStyle = h.units > 0 ? Math.max(pct, 4) : 0;
          return `
            <div class="bar-col" title="${esc(h.hour)} — ${fmtNum(h.scans)} okutma / ${fmtNum(h.units)} adet">
              <div class="bar-val num">${h.units > 0 ? fmtNum(h.units) : ""}</div>
              <div class="bar-track">
                <div class="bar-fill" style="height:${heightStyle}%;"></div>
              </div>
              <div class="bar-lbl num">${esc(h.hour.slice(0, 2))}</div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  function renderAreas(areas) {
    const list = areas || [];
    if (!list.length) {
      areasEl.innerHTML = `<div class="empty-state" style="padding:24px 12px;">Açık oturumlarda henüz bölge verisi yok.</div>`;
      return;
    }
    const maxUnits = Math.max(...list.map((a) => a.units || 0), 1);
    areasEl.innerHTML = `
      <div class="area-list">
        ${list.map((a) => {
          const pct = Math.min(100, Math.round((100 * (a.units || 0)) / maxUnits));
          return `
            <div class="area-row">
              <div class="area-head">
                <strong>${esc(a.area)}</strong>
                <span class="muted num">${fmtNum(a.scans)} okutma · <strong>${fmtNum(a.units)}</strong> adet</span>
              </div>
              <div class="area-bar-track">
                <div class="area-bar-fill" style="width:${pct}%;"></div>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  }

  function renderOpenSessions(openSessions) {
    const list = openSessions || [];
    if (!list.length) {
      sessionsEl.innerHTML = `
        <div class="empty-state" style="padding:24px 12px;">
          Şu anda açık sayım oturumu bulunmuyor.
          <div style="margin-top:10px;">
            <button type="button" id="dash-new-sess" class="btn btn-sm btn-primary">Oturumlara Git</button>
          </div>
        </div>
      `;
      const btn = sessionsEl.querySelector("#dash-new-sess");
      if (btn) btn.onclick = () => ctx.navigate("sessions");
      return;
    }

    sessionsEl.innerHTML = `
      <div class="grid-2">
        ${list.map((s) => {
          const hasStock = s.stock_products !== undefined;
          const pct = hasStock ? Math.min(100, s.counted_pct || 0) : 0;
          return `
            <div class="dash-sess-card">
              <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:8px;">
                <div>
                  <div style="font-size:15px;"><strong>#${s.id} ${esc(s.name)}</strong></div>
                  ${s.pharmacy_name ? `<div style="font-size:12.5px;font-weight:600;color:var(--primary);">${esc(s.pharmacy_name)}${s.pharmacy_district ? ` (${esc(s.pharmacy_district)})` : ""}</div>` : ""}
                  <div class="soft" style="font-size:12.5px;">${s.stock_name ? esc(s.stock_name) : "Stoksuz sayım"}</div>
                </div>
                <span class="badge badge-ok">Açık</span>
              </div>
              <div style="display:flex;flex-wrap:wrap;gap:12px;font-size:13px;" class="muted num">
                <span>Okutma: <strong>${fmtNum(s.scans)}</strong></span>
                <span>Adet: <strong>${fmtNum(s.units)}</strong></span>
                <span>Çeşit: <strong>${fmtNum(s.distinct_products)}</strong></span>
                <span>Kişi: <strong>${fmtNum(s.active_users)}</strong></span>
              </div>
              ${hasStock ? `
                <div>
                  <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:4px;" class="muted">
                    <span>Stok Kapsamı: <strong>${fmtNum(s.counted_of_stock)} / ${fmtNum(s.stock_products)}</strong></span>
                    <span class="num"><strong>%${fmtNum(pct)}</strong></span>
                  </div>
                  <div class="progress-track"><div class="progress-fill" style="width:${pct}%;"></div></div>
                </div>
              ` : ""}
              <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end;">
                <button type="button" class="btn btn-sm btn-primary dash-act" data-view="scan" data-id="${s.id}">Say</button>
                <button type="button" class="btn btn-sm btn-outline dash-act" data-view="live" data-id="${s.id}">Canlı Takip</button>
                <button type="button" class="btn btn-sm btn-outline dash-act" data-view="report" data-id="${s.id}">Rapor</button>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;

    sessionsEl.querySelectorAll(".dash-act").forEach((btn) => {
      btn.onclick = () => {
        ctx.setActiveSessionId(Number(btn.dataset.id));
        ctx.navigate(btn.dataset.view);
      };
    });
  }

  function renderUsers(users, scope) {
    usersScopeEl.textContent = scope === "open_sessions"
      ? "Açık oturumlar toplamı"
      : "Bugünkü performans";
    const list = users || [];
    if (!list.length) {
      usersEl.innerHTML = `<div class="empty-state" style="padding:20px 12px;">Henüz okutma yapan kullanıcı bulunmuyor.</div>`;
      return;
    }
    usersEl.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Kullanıcı</th>
              <th class="td-right">Okutma</th>
              <th class="td-right">Adet</th>
              <th>Son Okuma</th>
            </tr>
          </thead>
          <tbody>
            ${list.map((u) => `
              <tr>
                <td><strong>${esc(u.full_name || u.username)}</strong> <span class="soft">(@${esc(u.username)})</span></td>
                <td class="td-right num">${fmtNum(u.scans)}</td>
                <td class="td-right num"><strong>${fmtNum(u.units)}</strong></td>
                <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(u.last_scan))}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  async function load({ silent = false } = {}) {
    if (disposed) return;
    if (silent && (inFlight || document.hidden || isModalOpen())) return;

    const reqSeq = ++fetchSeq;
    inFlight = true;
    try {
      const d = await apiFetch("/api/dashboard");
      if (disposed || reqSeq !== fetchSeq) return;
      if (ctx.setOpenSessionsCount && d.kpis && d.kpis.open_sessions !== undefined) {
        ctx.setOpenSessionsCount(d.kpis.open_sessions);
      }
      renderNetwork(d.network);
      renderOnboarding(d.kpis || {});
      renderKPIs(d.kpis || {});
      renderHourly(d.hourly);
      renderAreas(d.areas);
      renderOpenSessions(d.open_sessions);
      renderUsers(d.top_users, d.top_users_scope);
      if (skelEl) skelEl.classList.add("hidden");
      if (contentEl) contentEl.classList.remove("hidden");
      updatedEl.textContent = `Son: ${formatClock(d.server_time)}`;
    } catch (e) {
      if (disposed || reqSeq !== fetchSeq) return;
      if (!silent) {
        toast(e.message, "error");
      }
    } finally {
      if (reqSeq === fetchSeq) inFlight = false;
    }
  }

  refreshBtn.onclick = () => load({ silent: false });

  const onVis = () => {
    if (!disposed && !document.hidden) load({ silent: true });
  };
  document.addEventListener("visibilitychange", onVis);

  await load({ silent: false });
  let sseConnected = false;
  let sseDebounce = null;
  let lastAutoPollAt = Date.now();

  pollTimer = setInterval(() => {
    const interval = sseConnected ? 45000 : 12000;
    if (Date.now() - lastAutoPollAt >= interval) {
      lastAutoPollAt = Date.now();
      load({ silent: true });
    }
  }, 4000);

  const unsubscribeSse = subscribeServerEvents({
    onStateChange: (live) => {
      sseConnected = Boolean(live);
    },
    onUpdate: () => {
      if (disposed) return;
      clearTimeout(sseDebounce);
      sseDebounce = setTimeout(() => {
        lastAutoPollAt = Date.now();
        load({ silent: true });
      }, 300);
    },
  });

  return () => {
    disposed = true;
    unsubscribeSse();
    if (sseDebounce) clearTimeout(sseDebounce);
    if (pollTimer) clearInterval(pollTimer);
    document.removeEventListener("visibilitychange", onVis);
  };
}
