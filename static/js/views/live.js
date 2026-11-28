import { apiFetch, downloadFile, subscribeServerEvents } from "../api.js";
import { confirmModal, esc, fmtDate, fmtDateTime, fmtNum, icons, openModal, openQuickProductModal, renderRegBadges, renderSkeleton, toast } from "../ui.js";

const STATUS_BADGE = {
  acik: { label: "Açık", cls: "badge-ok" },
  kilitli: { label: "Kilitli", cls: "badge-warn" },
  kapali: { label: "Kapalı", cls: "badge-neutral" },
};

const LIMIT = 50;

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

export async function render(container, ctx) {
  if (ctx.user?.role === "sayimci") {
    ctx.navigate("scan");
    return;
  }

  ctx.setTitle("Canlı Takip");
  container.innerHTML = renderSkeleton("table");

  let sessions = [];
  try {
    const res = await apiFetch("/api/sessions");
    sessions = res.sessions || [];
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
    return;
  }

  if (!sessions.length) {
    container.innerHTML = `
      <div class="card empty-state">
        <h3 style="margin-top:0;">Takip edilecek sayım oturumu bulunmuyor</h3>
        <p class="muted">Canlı okuma akışını görmek için önce bir sayım oturumu açın.</p>
        <button type="button" id="live-go-sessions" class="btn btn-primary">Oturumlara Git</button>
      </div>
    `;
    const btn = container.querySelector("#live-go-sessions");
    if (btn) btn.onclick = () => ctx.navigate("sessions");
    return;
  }

  const sessionPharmacies = [];
  const seenPh = new Set();
  for (const s of sessions) {
    if (s.pharmacy_id && !seenPh.has(s.pharmacy_id)) {
      seenPh.add(s.pharmacy_id);
      sessionPharmacies.push({ id: s.pharmacy_id, name: s.pharmacy_name, district: s.pharmacy_district });
    }
  }
  let pharmacyFilter = ctx.activePharmacyId && seenPh.has(ctx.activePharmacyId) ? String(ctx.activePharmacyId) : "";
  const filteredSessions = () => (
    pharmacyFilter ? sessions.filter((s) => String(s.pharmacy_id || "") === pharmacyFilter) : sessions
  );

  let sid = ctx.activeSessionId;
  const initList = filteredSessions();
  if (!initList.some((s) => s.id === sid)) {
    const firstOpen = initList.find((s) => s.status === "acik");
    sid = (firstOpen || initList[0]).id;
  }
  ctx.setActiveSessionId(sid);

  let autoRefresh = true;
  let intervalMs = 2000;
  let userFilter = "";
  let areaFilter = "";
  let kindFilter = "";
  let search = "";
  let showDeleted = false;
  let offset = 0;

  let disposed = false;
  let inFlight = false;
  let fetchSeq = 0;
  let pollTimer = null;
  let sseSource = null;
  let sseConnected = false;
  let sseDebounce = null;
  let searchTimer = null;
  let knownMaxId = null;
  let currentStatus = (sessions.find((s) => s.id === sid) || {}).status || "acik";
  let currentItems = [];

  const sessionOptionsHtml = (list, activeId) => list.map((s) => {
    const lbl = (STATUS_BADGE[s.status] || {}).label || s.status;
    const phText = s.pharmacy_name ? `${s.pharmacy_name} — ` : "";
    return `<option value="${s.id}" ${s.id === activeId ? "selected" : ""}>#${s.id} ${esc(phText)}${esc(s.name)} — ${esc(lbl)}</option>`;
  }).join("");

  container.innerHTML = `
    <div class="card">
      <div class="live-controls">
        ${sessionPharmacies.length ? `
          <div class="field" style="flex:1;min-width:170px;">
            <label for="live-pharmacy">Eczane Filtresi</label>
            <select id="live-pharmacy">
              <option value="">Tüm Eczaneler</option>
              ${sessionPharmacies.map((p) => `<option value="${p.id}" ${String(p.id) === pharmacyFilter ? "selected" : ""}>${esc(p.name)}${p.district ? ` (${esc(p.district)})` : ""}</option>`).join("")}
            </select>
          </div>
        ` : ""}
        <div class="field" style="flex:2;min-width:220px;">
          <label for="live-session">Sayım Oturumu</label>
          <select id="live-session">
            ${sessionOptionsHtml(initList, sid)}
          </select>
        </div>

        <div class="live-actions">
          <span id="live-status-badge" class="live-badge is-live">
            <span class="live-dot" aria-hidden="true"></span>
            <span id="live-status-text">CANLI</span>
          </span>

          <label class="check-row" for="live-auto">
            <input id="live-auto" type="checkbox" checked>
            <span>Canlı yenile</span>
          </label>

          <select id="live-interval" aria-label="Yenileme aralığı" style="width:auto;min-width:88px;">
            <option value="2000" selected>2 sn</option>
            <option value="5000">5 sn</option>
            <option value="10000">10 sn</option>
          </select>

          <button id="live-refresh" type="button" class="btn btn-outline">${icons.refresh} Yenile</button>
          <span id="live-updated" class="soft num" style="font-size:12px;">Son: —</span>
        </div>
      </div>
    </div>

    <div id="live-kpis" class="grid-4"></div>

    <div id="live-anomalies-card" class="card hidden"></div>

    <div id="live-zones-card" class="card"></div>

    <div id="live-users" class="card">
      <div class="card-head" style="margin-bottom:10px;">
        <h3 class="card-title">Sayım Ekibi ve Filtre</h3>
        <span class="soft" style="font-size:12px;">Kullanıcıya tıklayarak okumalarını filtreleyin</span>
      </div>
      <div id="live-user-pills" class="pills"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">
          Canlı Okutulan Ürünler
          <span id="live-items-total" class="badge badge-neutral num">0</span>
        </h3>
        <div class="form-row" style="gap:8px;align-items:center;">
          <input id="live-search" type="search" placeholder="Barkod, ürün adı, seri, LOT, kullanıcı ara..." style="width:260px;">
          <select id="live-kind" aria-label="Ürün türü" style="width:auto;min-width:130px;">
            <option value="">Tüm Türler</option>
            <option value="ilac">İlaç</option>
            <option value="urun">Ürün</option>
          </select>
          <label class="check-row" for="live-deleted">
            <input id="live-deleted" type="checkbox">
            <span>Silinenleri göster</span>
          </label>
          <button id="live-export-excel" type="button" class="btn btn-sm btn-outline">${icons.download} Excel'e Aktar</button>
        </div>
      </div>
      <div id="live-table-wrap">
        <p class="muted">Yükleniyor...</p>
      </div>
    </div>
  `;

  const selSess = container.querySelector("#live-session");
  const statusBadge = container.querySelector("#live-status-badge");
  const statusText = container.querySelector("#live-status-text");
  const autoChk = container.querySelector("#live-auto");
  const intervalSel = container.querySelector("#live-interval");
  const refreshBtn = container.querySelector("#live-refresh");
  const updatedEl = container.querySelector("#live-updated");
  const kpisEl = container.querySelector("#live-kpis");
  const anomaliesCard = container.querySelector("#live-anomalies-card");
  const zonesCard = container.querySelector("#live-zones-card");
  const userPillsEl = container.querySelector("#live-user-pills");
  const totalBadge = container.querySelector("#live-items-total");
  const searchInput = container.querySelector("#live-search");
  const kindSel = container.querySelector("#live-kind");
  const deletedChk = container.querySelector("#live-deleted");
  const exportExcelBtn = container.querySelector("#live-export-excel");
  const tableWrap = container.querySelector("#live-table-wrap");

  function setStatusBadge(mode, text) {
    statusBadge.classList.remove("is-live", "is-paused", "is-error");
    statusBadge.classList.add(mode);
    statusText.textContent = text;
  }

  function syncBadgeMode() {
    if (autoRefresh) {
      setStatusBadge("is-live", sseConnected ? "CANLI · SSE" : "CANLI");
    } else {
      setStatusBadge("is-paused", "DURAKLATILDI");
    }
  }

  function renderKPIs(prog) {
    const byKind = prog.by_kind || {};
    const hasStock = prog.stock_products !== undefined;
    const pct = hasStock && prog.stock_products
      ? Math.min(100, Math.round((1000 * prog.counted_of_stock) / prog.stock_products) / 10)
      : 0;

    kpisEl.innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">Toplam Okutma</div>
        <div class="kpi-value">${fmtNum(prog.scans)}</div>
        <div class="pills" style="margin-top:6px;">
          <span class="badge badge-primary">İlaç: ${fmtNum(byKind.ilac || 0)}</span>
          <span class="badge badge-neutral">Ürün: ${fmtNum(byKind.urun || 0)}</span>
        </div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">Toplam Adet</div>
        <div class="kpi-value">${fmtNum(prog.units)}</div>
        <div class="kpi-sub">Çeşit Ürün: <strong>${fmtNum(prog.distinct_products)}</strong></div>
      </div>

      <div class="kpi-card">
        <div class="kpi-label">Stok Kapsamı</div>
        ${hasStock ? `
          <div class="kpi-value">%${fmtNum(pct)}</div>
          <div class="kpi-sub" style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span><strong>${fmtNum(prog.counted_of_stock)}</strong> / ${fmtNum(prog.stock_products)} ürün</span>
            <span class="badge badge-purple">Stok dışı: ${fmtNum(prog.not_in_stock_products)}</span>
          </div>
          <div class="progress-track" style="margin-top:8px;"><div class="progress-fill" style="width:${pct}%"></div></div>
        ` : `
          <div class="kpi-value" style="font-size:19px;">Stoksuz Sayım</div>
          <div class="kpi-sub">Serbest sayım oturumu</div>
        `}
      </div>

      <div class="kpi-card">
        <div class="kpi-label">SKT Özeti</div>
        <div class="pills" style="margin-top:2px;">
          <span class="badge badge-error">Geçmiş: ${fmtNum(prog.expired_scans)} (${fmtNum(prog.expired_units)} ad.)</span>
          <span class="badge badge-warn">Yakın: ${fmtNum(prog.near_expiry_scans)} (${fmtNum(prog.near_expiry_units)} ad.)</span>
        </div>
        <div class="kpi-sub num" style="margin-top:8px;">Son okuma: ${esc(fmtDateTime(prog.last_scan))}</div>
      </div>
    `;
  }

  function renderAnomalies(anomRes) {
    const list = anomRes?.anomalies || [];
    if (!list.length) {
      anomaliesCard.classList.add("hidden");
      anomaliesCard.innerHTML = "";
      return;
    }
    const crit = anomRes?.summary?.critical || 0;
    anomaliesCard.classList.remove("hidden");
    anomaliesCard.style.borderColor = crit > 0 ? "var(--error-border)" : "var(--warn-border)";
    anomaliesCard.innerHTML = `
      <div class="card-head" style="margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <h3 class="card-title" style="color:${crit > 0 ? "var(--error)" : "var(--warn-badge-text)"};">
            Kalite &amp; Hız Anomali Denetimi (${list.length})
          </h3>
          ${crit > 0 ? `<span class="badge badge-error">${crit} Kritik</span>` : ""}
          <span class="soft" style="font-size:12px;">Yüksek adet eşiği: ≥${fmtNum(anomRes.threshold_high_qty || 50)} ad.</span>
        </div>
        <button type="button" id="live-anom-go-report" class="btn btn-sm btn-outline">Raporlarda İncele</button>
      </div>
      <div style="display:flex;flex-direction:column;gap:6px;">
        ${list.slice(0, 6).map((a) => `
          <div class="alert ${a.severity === "kritik" ? "alert-error" : "alert-warn"}" style="padding:8px 11px;">
            <div>
              <strong>${esc(a.title)}</strong>
              <span style="margin-left:6px;">${esc(a.detail)}</span>
            </div>
            ${a.key ? `<button type="button" class="btn btn-sm btn-outline live-anom-filter" data-q="${esc(a.key)}">Filtrele</button>` : ""}
          </div>
        `).join("")}
      </div>
    `;

    const goRep = anomaliesCard.querySelector("#live-anom-go-report");
    if (goRep) {
      goRep.onclick = () => {
        ctx.setActiveSessionId(sid);
        ctx.navigate("report");
      };
    }
    anomaliesCard.querySelectorAll(".live-anom-filter").forEach((b) => {
      b.onclick = () => {
        search = b.dataset.q || "";
        searchInput.value = search;
        offset = 0;
        refresh({ silent: false });
      };
    });
  }

  function renderZones(prog) {
    const zones = prog.zones || [];
    const totalZ = prog.zones_total ?? zones.length;
    const doneZ = prog.zones_completed ?? zones.filter((z) => z.status === "tamamlandi").length;
    const pct = totalZ ? Math.round((100 * doneZ) / totalZ) : 0;
    const canManage = currentStatus !== "kapali";

    zonesCard.innerHTML = `
      <div class="card-head" style="margin-bottom:${zones.length ? "10px" : "0"};">
        <div>
          <h3 class="card-title">Raf / Bölge İlerlemesi ${totalZ ? `<span class="badge ${doneZ === totalZ ? "badge-ok" : "badge-primary"} num">${doneZ} / ${totalZ} tamamlandı</span>` : ""}</h3>
          <div class="soft" style="font-size:12px;">${zones.length ? "Rafa tıklayarak okumaları filtreleyin veya tamamlandı olarak işaretleyin." : "Bu oturuma henüz sabit raf/bölge listesi tanımlanmamış."}</div>
        </div>
        ${canManage ? `<button type="button" id="live-zone-add" class="btn btn-sm btn-outline">${icons.plus} Raf Ekle</button>` : ""}
      </div>
      ${zones.length ? `
        <div class="progress-track" style="margin-bottom:10px;"><div class="progress-fill" style="width:${pct}%"></div></div>
        <div class="pills" style="align-items:center;">
          <button type="button" class="pill live-zone-pill ${areaFilter === "" ? "active" : ""}" data-area="">Tüm Bölgeler</button>
          ${zones.map((z) => {
            const stIcon = z.status === "tamamlandi" ? "✓" : z.status === "sayiliyor" ? "●" : "○";
            const isSel = areaFilter === z.name;
            const title = z.status === "tamamlandi" && z.completed_by_name
              ? `Tamamlayan: ${z.completed_by_name} (${fmtDateTime(z.completed_at)})`
              : "Tıklayarak bu rafı filtrele";
            return `
              <div style="display:inline-flex;align-items:center;gap:4px;">
                <button type="button" class="pill live-zone-pill ${isSel ? "active" : ""}" data-area="${esc(z.name)}" title="${esc(title)}">
                  <span>${stIcon} ${esc(z.name)}</span>
                  <span class="soft" style="font-size:11.5px;">· ${fmtNum(z.scans)}/${fmtNum(z.units)}</span>
                </button>
                ${canManage ? `
                  <button type="button" class="btn btn-sm ${z.status === "tamamlandi" ? "btn-outline" : "btn-ghost"} live-zone-toggle" data-zid="${z.id}" data-next="${z.status === "tamamlandi" ? "sayiliyor" : "tamamlandi"}" title="${z.status === "tamamlandi" ? "Yeniden Aç" : "Tamamlandı İşaretle"}" style="min-height:28px;padding:0 7px;font-size:12px;">
                    ${z.status === "tamamlandi" ? "↺" : "✓"}
                  </button>
                ` : ""}
              </div>
            `;
          }).join("")}
        </div>
      ` : ""}
    `;

    zonesCard.querySelectorAll(".live-zone-pill").forEach((btn) => {
      btn.onclick = () => {
        areaFilter = btn.dataset.area || "";
        offset = 0;
        refresh({ silent: false });
      };
    });

    zonesCard.querySelectorAll(".live-zone-toggle").forEach((btn) => {
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await apiFetch(`/api/sessions/${sid}/zones/${btn.dataset.zid}`, {
            method: "PATCH",
            body: { status: btn.dataset.next },
          });
          await refresh({ silent: false });
        } catch (e) {
          toast(e.message, "error");
          btn.disabled = false;
        }
      };
    });

    const addBtn = zonesCard.querySelector("#live-zone-add");
    if (addBtn) {
      addBtn.onclick = () => {
        openModal({
          title: "Oturuma Raf / Bölge Ekle",
          body: `
            <div class="field">
              <label for="new-zone-name">Raf / Bölge Adı *</label>
              <input id="new-zone-name" type="text" maxlength="40" placeholder="ör. Soğuk Zincir">
            </div>
          `,
          onMount: (root) => {
            const inp = root.querySelector("#new-zone-name");
            if (inp) setTimeout(() => inp.focus(), 20);
          },
          actions: [
            { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
            {
              label: "Ekle",
              className: "btn-primary",
              onClick: async (root, close) => {
                const nm = root.querySelector("#new-zone-name").value.trim();
                if (!nm) {
                  toast("Raf / bölge adı gerekli", "error");
                  return;
                }
                try {
                  await apiFetch(`/api/sessions/${sid}/zones`, { method: "POST", body: { name: nm } });
                  close();
                  toast("Raf eklendi", "ok");
                  await refresh({ silent: false });
                } catch (e) {
                  toast(e.message, "error");
                }
              },
            },
          ],
        });
      };
    }
  }

  function renderUserPills(prog) {
    const users = prog.users || [];
    const totalScans = prog.scans || 0;
    const totalUnits = prog.units || 0;

    userPillsEl.innerHTML = `
      <button type="button" class="pill live-user-pill ${userFilter === "" ? "active" : ""}" data-uid="">
        Tümü (${fmtNum(totalScans)} / ${fmtNum(totalUnits)} ad.)
      </button>
      ${users.map((u) => {
        const displayName = u.full_name || u.username;
        const areaText = u.area ? ` (${u.area})` : "";
        const active = String(userFilter) === String(u.id) ? "active" : "";
        return `
          <button type="button" class="pill live-user-pill ${active}" data-uid="${u.id}">
            ${esc(displayName)}${esc(areaText)} · ${fmtNum(u.scans || 0)} / ${fmtNum(u.units || 0)} ad.
          </button>
        `;
      }).join("")}
    `;

    userPillsEl.querySelectorAll(".live-user-pill").forEach((btn) => {
      btn.onclick = () => {
        userFilter = btn.dataset.uid || "";
        offset = 0;
        refresh({ silent: false });
      };
    });
  }

  function renderTable(items, total, newIds) {
    totalBadge.textContent = fmtNum(total);
    currentItems = items;

    if (!items.length) {
      tableWrap.innerHTML = `<div class="empty-state">Seçilen kriterlere uygun okutma kaydı bulunmuyor.</div>`;
      return;
    }

    const canEditSession = currentStatus !== "kapali";

    tableWrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Zaman</th>
              <th>Kullanıcı / Bölge</th>
              <th>Ürün / Barkod</th>
              <th>Tür</th>
              <th>Seri / LOT / SKT</th>
              <th class="td-right">Adet</th>
              <th class="td-right">İşlem</th>
            </tr>
          </thead>
          <tbody>
            ${items.map((it) => {
              const rowCls = [
                newIds.has(it.id) ? "row-new" : "",
                it.deleted ? "row-deleted" : "",
              ].filter(Boolean).join(" ");
              const who = it.full_name || it.username;
              const metaParts = [];
              if (it.serial) metaParts.push(`<div>Seri: <span class="mono">${esc(it.serial)}</span></div>`);
              if (it.lot || it.expiry) {
                metaParts.push(`<div class="muted">LOT: ${esc(it.lot || "—")} · SKT: ${esc(fmtDate(it.expiry))}</div>`);
              }
              const metaHtml = metaParts.length ? metaParts.join("") : `<span class="soft">—</span>`;

              return `
                <tr class="${rowCls}">
                  <td class="soft num" style="font-size:12px;white-space:nowrap;">${esc(fmtDateTime(it.created_at))}</td>
                  <td>
                    <div><strong>${esc(who)}</strong> <span class="soft" style="font-size:12px;">@${esc(it.username)}</span></div>
                    ${it.area ? `<span class="badge badge-neutral" style="margin-top:2px;">${esc(it.area)}</span>` : ""}
                  </td>
                  <td>
                    <div>
                      <strong>${esc(it.name || "İsimsiz ürün")}</strong>
                      ${renderRegBadges(it.reg_type, it.cold_chain)}
                      ${it.count_pass && it.count_pass > 1 ? `<span class="badge badge-purple">${it.count_pass}. Tur</span>` : ""}
                      ${!it.name && !it.deleted ? `<button type="button" class="btn btn-sm btn-outline live-define-prod" data-key="${esc(it.key)}" data-kind="${esc(it.kind)}" style="min-height:24px;padding:0 7px;font-size:11.5px;margin-left:6px;">${icons.edit} Tanımla</button>` : ""}
                      ${it.deleted ? `<span class="badge badge-error" style="margin-left:4px;">Silindi</span>` : ""}
                    </div>
                    <div class="mono soft" style="font-size:12px;">${esc(it.key)}</div>
                  </td>
                  <td>${it.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}</td>
                  <td style="font-size:12.5px;">${metaHtml}</td>
                  <td class="td-right num"><strong>${fmtNum(it.qty)}</strong></td>
                  <td class="td-actions">
                    ${canEditSession && !it.deleted ? `
                      ${it.kind !== "ilac" ? `<button type="button" class="btn btn-sm btn-outline live-edit-item" data-id="${it.id}">Adet</button>` : ""}
                      <button type="button" class="btn btn-sm btn-ghost live-del-item" data-id="${it.id}">Sil</button>
                    ` : `<span class="soft">—</span>`}
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
      <div class="pager">
        <span>Toplam ${fmtNum(total)} kayıt (${offset + 1}-${Math.min(offset + items.length, total)})</span>
        <div style="display:flex;gap:6px;">
          <button id="live-prev" type="button" class="btn btn-sm btn-outline" ${offset === 0 ? "disabled" : ""}>Önceki</button>
          <button id="live-next" type="button" class="btn btn-sm btn-outline" ${offset + LIMIT >= total ? "disabled" : ""}>Sonraki</button>
        </div>
      </div>
    `;

    const prevBtn = tableWrap.querySelector("#live-prev");
    const nextBtn = tableWrap.querySelector("#live-next");
    if (prevBtn) prevBtn.onclick = () => { offset = Math.max(0, offset - LIMIT); refresh({ silent: false }); };
    if (nextBtn) nextBtn.onclick = () => { offset += LIMIT; refresh({ silent: false }); };

    tableWrap.querySelectorAll(".live-define-prod").forEach((btn) => {
      btn.onclick = () => {
        openQuickProductModal({
          key: btn.dataset.key,
          kind: btn.dataset.kind || "urun",
          onSaved: () => refresh({ silent: false }),
        });
      };
    });

    tableWrap.querySelectorAll(".live-edit-item").forEach((btn) => {
      btn.onclick = () => {
        const it = currentItems.find((x) => x.id === Number(btn.dataset.id));
        if (!it) return;
        openModal({
          title: "Adet Düzenle",
          body: `
            <p style="margin:0;"><strong>${esc(it.name || it.key)}</strong> <span class="soft">(@${esc(it.username)})</span></p>
            <div class="field">
              <label for="live-edit-qty">Yeni Adet</label>
              <input id="live-edit-qty" type="number" step="1" inputmode="numeric" min="1" max="${esc(ctx.config.max_qty_per_scan || 999)}" value="${esc(it.qty)}">
            </div>
          `,
          actions: [
            { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
            {
              label: "Kaydet",
              className: "btn-primary",
              onClick: async (root, close) => {
                const rawVal = root.querySelector("#live-edit-qty").value.trim();
                const val = Number(rawVal);
                if (!/^\d+$/.test(rawVal) || !Number.isInteger(val) || val < 1) {
                  toast("Adet 1 veya üzeri tam sayı olmalıdır", "error");
                  return;
                }
                try {
                  await apiFetch(`/api/sessions/${sid}/items/${it.id}`, {
                    method: "PATCH",
                    body: { qty: val },
                  });
                  close();
                  toast("Adet güncellendi", "ok");
                  await refresh({ silent: false });
                } catch (e) {
                  toast(e.message, "error");
                }
              },
            },
          ],
        });
      };
    });

    tableWrap.querySelectorAll(".live-del-item").forEach((btn) => {
      btn.onclick = async () => {
        const okDel = await confirmModal("Okumayı Sil", "Bu okutma kaydını silmek istiyor musunuz?", "Sil", true);
        if (!okDel) return;
        try {
          await apiFetch(`/api/sessions/${sid}/items/${btn.dataset.id}`, { method: "DELETE" });
          toast("Okuma silindi", "ok");
          await refresh({ silent: false });
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  async function refresh({ silent = false } = {}) {
    if (disposed) return;
    if (silent && (inFlight || document.hidden || isModalOpen())) return;

    const reqSid = sid;
    const reqSeq = ++fetchSeq;
    inFlight = true;

    const qs = new URLSearchParams({
      limit: String(LIMIT),
      offset: String(offset),
    });
    if (search.trim()) qs.set("q", search.trim());
    if (kindFilter) qs.set("kind", kindFilter);
    if (userFilter) qs.set("user_id", String(userFilter));
    if (areaFilter) qs.set("area", areaFilter);
    if (showDeleted) qs.set("include_deleted", "1");

    try {
      const [progData, itemsData, anomData] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/progress`),
        apiFetch(`/api/sessions/${reqSid}/items?${qs.toString()}`),
        apiFetch(`/api/sessions/${reqSid}/anomalies`).catch(() => ({ anomalies: [] })),
      ]);
      if (disposed || reqSeq !== fetchSeq || reqSid !== sid) return;

      if (progData.session?.status) {
        currentStatus = progData.session.status;
      }

      const items = itemsData.items || [];
      const total = itemsData.total ?? items.length;
      const maxId = items.reduce((m, it) => Math.max(m, it.id), 0);
      const isUnfilteredTop = offset === 0 && !search.trim() && !kindFilter && !userFilter && !showDeleted;

      let newIds = new Set();
      if (knownMaxId === null) {
        if (isUnfilteredTop) knownMaxId = maxId;
      } else {
        if (offset === 0) {
          newIds = new Set(items.filter((it) => it.id > knownMaxId).map((it) => it.id));
        }
        if (maxId > knownMaxId) knownMaxId = maxId;
      }

      renderKPIs(progData);
      renderAnomalies(anomData);
      renderZones(progData);
      renderUserPills(progData);
      renderTable(items, total, newIds);
      updatedEl.textContent = `Son: ${formatClock(itemsData.server_time)}`;
      syncBadgeMode();
    } catch (e) {
      if (disposed || reqSeq !== fetchSeq || reqSid !== sid) return;
      if (silent) {
        setStatusBadge("is-error", "BAĞLANTI HATASI");
      } else {
        tableWrap.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
      }
    } finally {
      if (reqSeq === fetchSeq) inFlight = false;
    }
  }

  function closeSse() {
    if (sseSource) {
      try { sseSource(); } catch { /* ignore */ }
      sseSource = null;
    }
    sseConnected = false;
  }

  function connectSse() {
    closeSse();
    if (disposed || !autoRefresh) return;
    sseSource = subscribeServerEvents({
      sessionId: sid,
      onStateChange: (live) => {
        if (disposed) return;
        sseConnected = Boolean(live);
        syncBadgeMode();
      },
      onUpdate: () => {
        if (disposed || !autoRefresh) return;
        clearTimeout(sseDebounce);
        sseDebounce = setTimeout(() => refresh({ silent: true }), 180);
      },
    });
  }

  function resetTimer() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (!disposed && autoRefresh) {
      const fallbackMs = Math.max(intervalMs, 8000);
      pollTimer = setInterval(() => {
        if (!sseConnected) refresh({ silent: true });
      }, intervalMs);
      connectSse();
      void fallbackMs;
    } else {
      closeSse();
    }
    syncBadgeMode();
  }

  const selPharmacy = container.querySelector("#live-pharmacy");
  if (selPharmacy) {
    selPharmacy.onchange = () => {
      pharmacyFilter = selPharmacy.value;
      ctx.setActivePharmacyId(pharmacyFilter ? Number(pharmacyFilter) : null);
      const list = filteredSessions();
      if (!list.some((s) => s.id === sid)) {
        const firstOpen = list.find((s) => s.status === "acik");
        sid = (firstOpen || list[0]).id;
        ctx.setActiveSessionId(sid);
        currentStatus = (sessions.find((s) => s.id === sid) || {}).status || "acik";
        userFilter = "";
        areaFilter = "";
        offset = 0;
        knownMaxId = null;
      }
      selSess.innerHTML = sessionOptionsHtml(list, sid);
      refresh({ silent: false });
    };
  }

  selSess.onchange = () => {
    sid = Number(selSess.value);
    ctx.setActiveSessionId(sid);
    currentStatus = (sessions.find((s) => s.id === sid) || {}).status || "acik";
    userFilter = "";
    areaFilter = "";
    offset = 0;
    knownMaxId = null;
    resetTimer();
    refresh({ silent: false });
  };

  autoChk.onchange = () => {
    autoRefresh = autoChk.checked;
    resetTimer();
    if (autoRefresh) refresh({ silent: false });
  };

  intervalSel.onchange = () => {
    intervalMs = Number(intervalSel.value) || 2000;
    resetTimer();
  };

  refreshBtn.onclick = () => refresh({ silent: false });

  searchInput.oninput = () => {
    search = searchInput.value;
    offset = 0;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => refresh({ silent: false }), 250);
  };

  kindSel.onchange = () => {
    kindFilter = kindSel.value;
    offset = 0;
    refresh({ silent: false });
  };

  deletedChk.onchange = () => {
    showDeleted = deletedChk.checked;
    offset = 0;
    refresh({ silent: false });
  };

  exportExcelBtn.onclick = async () => {
    exportExcelBtn.disabled = true;
    try {
      const qs = new URLSearchParams();
      if (search.trim()) qs.set("q", search.trim());
      if (kindFilter) qs.set("kind", kindFilter);
      if (userFilter) qs.set("user_id", String(userFilter));
      if (areaFilter) qs.set("area", areaFilter);
      if (showDeleted) qs.set("include_deleted", "1");
      const qStr = qs.toString();
      await downloadFile(
        `/api/sessions/${sid}/items/export${qStr ? `?${qStr}` : ""}`,
        `sayim_oturum_${sid}_canli_okutmalar.xlsx`,
      );
      toast("Canlı okutmalar Excel'e aktarıldı", "ok");
    } catch (e) {
      toast(e.message, "error");
    } finally {
      exportExcelBtn.disabled = false;
    }
  };

  const onVis = () => {
    if (!disposed && !document.hidden && autoRefresh) {
      refresh({ silent: true });
    }
  };
  document.addEventListener("visibilitychange", onVis);

  await refresh({ silent: false });
  resetTimer();

  return () => {
    disposed = true;
    closeSse();
    if (pollTimer) clearInterval(pollTimer);
    if (sseDebounce) clearTimeout(sseDebounce);
    if (searchTimer) clearTimeout(searchTimer);
    document.removeEventListener("visibilitychange", onVis);
  };
}
