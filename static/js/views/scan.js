import { apiFetch, downloadFile } from "../api.js";
import { createCameraScanner } from "../camera_scanner.js?v=1";
import { confirmModal, esc, fmtDate, fmtDateTime, fmtNum, icons, offlineQueue, openModal, openQuickProductModal, playSound, renderRegBadges, toast } from "../ui.js";

function localTs() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

export async function render(container, ctx) {
  ctx.setTitle("Sayım Ekranı");
  container.innerHTML = `<div class="card"><p class="muted">Oturumlar yükleniyor...</p></div>`;

  let allOpen = [];
  try {
    const res = await apiFetch("/api/sessions");
    allOpen = (res.sessions || []).filter((s) => s.status === "acik");
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
    return;
  }

  const sessions = allOpen.filter((s) => s.pharmacy_id);
  const unlinkedOpenCount = allOpen.length - sessions.length;

  if (!sessions.length) {
    const canManage = ctx.user.role !== "sayimci";
    container.innerHTML = `
      <div class="card empty-state">
        <h3 style="margin-top:0;">Eczaneye bağlı açık sayım oturumu bulunmuyor</h3>
        <p class="muted">Sayım yapabilmek için önce bir eczaneye bağlı ve durumu "Açık" olan bir oturum oluşturulmalıdır.</p>
        ${canManage && unlinkedOpenCount > 0 ? `<p class="muted"><strong>${unlinkedOpenCount}</strong> adet eczanesiz eski açık oturum var; Oturumlar ekranından yeni oturum açabilir veya Düzenle ile eczane bağlayabilirsiniz.</p>` : ""}
        ${canManage ? `<button type="button" id="go-sessions-btn" class="btn btn-primary">Oturumlara Git</button>` : ""}
      </div>
    `;
    const btn = container.querySelector("#go-sessions-btn");
    if (btn) btn.onclick = () => ctx.navigate("sessions");
    return;
  }

  const scanPharmacies = [];
  const seenPh = new Set();
  for (const s of sessions) {
    if (!seenPh.has(s.pharmacy_id)) {
      seenPh.add(s.pharmacy_id);
      scanPharmacies.push({
        id: s.pharmacy_id,
        name: s.pharmacy_name || `Eczane #${s.pharmacy_id}`,
        district: s.pharmacy_district || "",
      });
    }
  }

  let selectedPhId = "";
  let sid = null;
  let disposed = false;
  let cameraStarting = false;
  let itemsFetchSeq = 0;
  let recountFetchSeq = 0;
  if (ctx.activeSessionId) {
    const matched = sessions.find((s) => s.id === ctx.activeSessionId);
    if (matched) {
      sid = matched.id;
      selectedPhId = String(matched.pharmacy_id);
    }
  }

  const sessionsForPharmacy = (phId) => (
    phId ? sessions.filter((s) => String(s.pharmacy_id) === String(phId)) : []
  );
  const currentSess = () => (sid ? sessions.find((s) => s.id === sid) || null : null);
  const myAssignment = () => {
    const s = currentSess();
    return s ? (s.users || []).find((u) => u.id === ctx.user.id) : null;
  };

  const sessionOptionsHtml = (phId, activeSid) => {
    const list = sessionsForPharmacy(phId);
    if (!phId || !list.length) {
      return `<option value="">— Önce eczane seçiniz —</option>`;
    }
    return list.map((s) => `<option value="${s.id}" ${s.id === activeSid ? "selected" : ""}>${esc(s.name)}${s.stock_name ? ` — ${esc(s.stock_name)}` : ""}</option>`).join("");
  };

  container.innerHTML = `
    <div class="card">
      <div class="scan-bar">
        <div class="field" style="flex:1.4; min-width:190px;">
          <label for="scan-pharmacy">1. Eczane *</label>
          <select id="scan-pharmacy">
            <option value="">— Eczane Seçiniz —</option>
            ${scanPharmacies.map((p) => `<option value="${p.id}" ${String(p.id) === selectedPhId ? "selected" : ""}>${esc(p.name)}${p.district ? ` (${esc(p.district)})` : ""}</option>`).join("")}
          </select>
        </div>
        <div class="field" style="flex:2; min-width:210px;">
          <label for="scan-session">2. Aktif Sayım Oturumu *</label>
          <select id="scan-session" ${!selectedPhId ? "disabled" : ""}>
            ${sessionOptionsHtml(selectedPhId, sid)}
          </select>
        </div>
        <div class="field" style="flex:1.2; min-width:170px;">
          <label for="scan-area" id="scan-area-lbl">Bölge / Raf</label>
          <input id="scan-area" type="text" maxlength="40" placeholder="ör. Ön raf">
          <div id="scan-zone-box" style="display:none;gap:6px;align-items:center;">
            <select id="scan-zone-select" style="flex:1;min-width:120px;"></select>
            <button id="zone-toggle-btn" type="button" class="btn btn-sm btn-outline" style="white-space:nowrap;">Rafı Tamamla</button>
          </div>
        </div>
        <div class="field" style="flex:0 0 auto;">
          <button id="undo-btn" type="button" class="btn btn-outline">${icons.undo} Son Okumayı Geri Al</button>
        </div>
      </div>
      <div id="scan-select-prompt" class="alert alert-info ${sid ? "hidden" : ""}" style="margin-top:12px;">
        <span>Sayıma başlamak için yukarıdan önce bir <strong>Eczane</strong> seçin.</span>
      </div>
      <div id="blind-banner" class="alert alert-info hidden" style="margin-top:12px;">
        <span id="blind-banner-text"></span>
        <select id="scan-pass-select" class="hidden" style="width:auto;min-width:120px;min-height:32px;padding:3px 8px;">
          <option value="1">1. Tur Sayımı</option>
          <option value="2">2. Tur Sayımı</option>
        </select>
      </div>
      <div id="offline-banner" class="alert alert-warn hidden" style="margin-top:12px;">
        <span id="offline-text"></span>
        <button id="sync-btn" type="button" class="btn btn-sm btn-primary">Şimdi Gönder</button>
      </div>
      <div id="recount-banner" class="alert alert-warn hidden" style="margin-top:12px;">
        <span id="recount-banner-text"></span>
        <button id="recount-banner-btn" type="button" class="btn btn-sm btn-primary">Kontrol Listesini Aç</button>
      </div>
    </div>

    <div class="card">
      <div class="card-head" style="margin-bottom:12px;">
        <h3 class="card-title">Barkod / İTS Karekod Girişi</h3>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button id="recount-list-btn" type="button" class="btn btn-outline">Kontrol Listesi <span id="recount-pending-badge" class="badge badge-warn num hidden">0</span></button>
          <button id="camera-scan-btn" type="button" class="btn btn-outline">${icons.camera} Kamera ile Okut</button>
          <button id="manual-add-btn" type="button" class="btn btn-outline">${icons.plus} İsimden Ara / Manuel Ekle</button>
          <button id="excel-import-btn" type="button" class="btn btn-outline">${icons.upload} Excel'den Veri Ekle</button>
        </div>
      </div>
      <div id="camera-panel" class="camera-panel hidden">
        <div class="camera-viewport">
          <video id="camera-video" playsinline muted></video>
          <div id="camera-reticle" class="camera-reticle" aria-hidden="true"></div>
        </div>
        <div class="camera-controls">
          <span id="camera-status" class="muted" style="font-size:12.5px;">Kamera başlatılıyor...</span>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <label style="display:inline-flex;align-items:center;gap:5px;font-size:12.5px;cursor:pointer;">
              <input id="camera-continuous" type="checkbox" checked> Sürekli okut
            </label>
            <button id="camera-torch-btn" type="button" class="btn btn-sm btn-outline hidden">Fener</button>
            <button id="camera-close-btn" type="button" class="btn btn-sm btn-ghost">Kamerayı Kapat</button>
          </div>
        </div>
      </div>
      <form id="scan-form" autocomplete="off" novalidate>
        <div class="scan-input-row">
          <div class="scan-input-wrap">
            <label for="scan-raw" style="display:block;font-size:12.5px;font-weight:600;color:var(--text-muted);margin-bottom:5px;">Barkod / İTS Karekod</label>
            <input id="scan-raw" class="scan-input" type="text" placeholder="Barkodu okutun veya yazıp Enter'a basın..." autofocus>
          </div>
          <div>
            <label for="scan-qty" style="display:block;font-size:12.5px;font-weight:600;color:var(--text-muted);margin-bottom:5px;">Adet (İlaç dışı)</label>
            <div class="qty-box">
              <button type="button" id="qty-minus" aria-label="Azalt">−</button>
              <input id="scan-qty" type="number" step="1" inputmode="numeric" min="1" max="${esc(ctx.config.max_qty_per_scan || 999)}" value="1">
              <button type="button" id="qty-plus" aria-label="Arttır">+</button>
            </div>
          </div>
          <div style="display:flex;align-items:flex-end;gap:6px;">
            <div class="quick-qtys">
              <button type="button" class="btn btn-outline btn-sm quick-qty" data-q="1">1</button>
              <button type="button" class="btn btn-outline btn-sm quick-qty" data-q="5">5</button>
              <button type="button" class="btn btn-outline btn-sm quick-qty" data-q="10">10</button>
            </div>
            <button id="scan-submit" type="submit" class="btn btn-primary btn-lg">Okut</button>
          </div>
        </div>
      </form>

      <div id="scan-feedback" class="scan-feedback hidden" role="status" aria-live="polite" style="margin-top:14px;"></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3 class="card-title">Son Okutmalarım <span id="items-total-badge" class="badge badge-neutral num">0</span></h3>
        <div class="form-row" style="gap:8px;align-items:center;">
          <input id="items-search" type="search" aria-label="Okutma kayıtlarında ara" placeholder="Barkod, ürün adı veya seri ara..." style="width:240px;">
          <button id="items-export-excel" type="button" class="btn btn-sm btn-outline">${icons.download} Excel'e Aktar</button>
          <button id="items-refresh" type="button" class="btn btn-sm btn-outline">${icons.refresh} Yenile</button>
        </div>
      </div>
      <div id="items-table-wrap"></div>
    </div>
  `;

  const selPharmacy = container.querySelector("#scan-pharmacy");
  const selSess = container.querySelector("#scan-session");
  const selectPrompt = container.querySelector("#scan-select-prompt");
  const areaLabel = container.querySelector("#scan-area-lbl");
  const areaInput = container.querySelector("#scan-area");
  const zoneBox = container.querySelector("#scan-zone-box");
  const zoneSelect = container.querySelector("#scan-zone-select");
  const zoneToggleBtn = container.querySelector("#zone-toggle-btn");
  const rawInput = container.querySelector("#scan-raw");
  const qtyInput = container.querySelector("#scan-qty");
  const qtyMinusBtn = container.querySelector("#qty-minus");
  const qtyPlusBtn = container.querySelector("#qty-plus");
  const quickQtyBtns = container.querySelectorAll(".quick-qty");
  const scanSubmitBtn = container.querySelector("#scan-submit");
  const feedbackEl = container.querySelector("#scan-feedback");
  const offlineBanner = container.querySelector("#offline-banner");
  const offlineText = container.querySelector("#offline-text");
  const syncBtn = container.querySelector("#sync-btn");
  const recountBanner = container.querySelector("#recount-banner");
  const recountBannerText = container.querySelector("#recount-banner-text");
  const recountBannerBtn = container.querySelector("#recount-banner-btn");
  const recountListBtn = container.querySelector("#recount-list-btn");
  const recountPendingBadge = container.querySelector("#recount-pending-badge");
  const manualAddBtn = container.querySelector("#manual-add-btn");
  const undoBtn = container.querySelector("#undo-btn");
  const excelImportBtn = container.querySelector("#excel-import-btn");
  const searchInput = container.querySelector("#items-search");
  const exportExcelBtn = container.querySelector("#items-export-excel");
  const itemsWrap = container.querySelector("#items-table-wrap");
  const totalBadge = container.querySelector("#items-total-badge");

  const syncAreaLock = () => {
    const sess = currentSess();
    const zones = sess?.zones || [];
    const assign = myAssignment();
    const assignedArea = (assign?.area || "").trim();

    if (!zones.length) {
      zoneBox.style.display = "none";
      areaInput.style.display = "";
      areaLabel.setAttribute("for", "scan-area");
      areaInput.disabled = !sid;
      if (assignedArea) {
        areaInput.value = assignedArea;
        areaInput.readOnly = true;
        areaInput.title = "Bölgeniz oturum yöneticisi tarafından atanmıştır";
      } else {
        areaInput.readOnly = false;
        areaInput.title = "";
      }
      return;
    }

    areaInput.style.display = "none";
    zoneBox.style.display = "flex";
    areaLabel.setAttribute("for", "scan-zone-select");

    const lockedToZone = Boolean(assignedArea && zones.some((z) => z.name === assignedArea));
    let curVal = zoneSelect.value;
    if (lockedToZone) {
      curVal = assignedArea;
    } else if (!zones.some((z) => z.name === curVal)) {
      const firstOpen = zones.find((z) => z.status !== "tamamlandi");
      curVal = (firstOpen || zones[0]).name;
    }

    const iconFor = (st) => (st === "tamamlandi" ? "✓" : st === "sayiliyor" ? "●" : "○");
    zoneSelect.innerHTML = zones
      .map((z) => `<option value="${esc(z.name)}" ${z.name === curVal ? "selected" : ""}>${iconFor(z.status)} ${esc(z.name)}${z.units ? ` (${fmtNum(z.units)})` : ""}</option>`)
      .join("");
    zoneSelect.disabled = !sid || lockedToZone;
    zoneSelect.title = lockedToZone ? "Bölgeniz oturum yöneticisi tarafından atanmıştır" : "";

    const activeZ = zones.find((z) => z.name === zoneSelect.value);
    if (activeZ) {
      zoneToggleBtn.disabled = !sid;
      zoneToggleBtn.className = `btn btn-sm ${activeZ.status === "tamamlandi" ? "btn-outline" : "btn-primary"}`;
      zoneToggleBtn.textContent = activeZ.status === "tamamlandi" ? "Yeniden Aç" : "Rafı Tamamla";
    } else {
      zoneToggleBtn.disabled = true;
    }
  };

  const syncScanLock = () => {
    const ready = Boolean(sid);
    selectPrompt.classList.toggle("hidden", ready);
    rawInput.disabled = !ready;
    qtyInput.disabled = !ready;
    qtyMinusBtn.disabled = !ready;
    qtyPlusBtn.disabled = !ready;
    quickQtyBtns.forEach((b) => { b.disabled = !ready; });
    scanSubmitBtn.disabled = !ready;
    undoBtn.disabled = !ready;
    excelImportBtn.disabled = !ready;
    manualAddBtn.disabled = !ready;
    recountListBtn.disabled = !ready;
    exportExcelBtn.disabled = !ready;
    areaInput.disabled = !ready;

    const blindBanner = container.querySelector("#blind-banner");
    const blindText = container.querySelector("#blind-banner-text");
    const passSelect = container.querySelector("#scan-pass-select");
    const sess = currentSess();
    if (blindBanner && blindText && passSelect) {
      if (ready && sess?.blind_mode) {
        const assign = myAssignment();
        const myPass = Number(assign?.count_pass || 1);
        blindBanner.classList.remove("hidden");
        if (ctx.user?.role === "sayimci" && assign) {
          passSelect.value = String(myPass);
          passSelect.classList.add("hidden");
          blindText.innerHTML = `<strong>Çift Kör Sayım Aktif (${myPass}. Tur):</strong> Bağımsız doğrulama için yalnızca kendi okumalarınız görünür.`;
        } else {
          passSelect.classList.remove("hidden");
          blindText.innerHTML = `<strong>Çift Kör Sayım Aktif:</strong> Hangi tur adına okutma yapılacağını seçin.`;
        }
      } else {
        blindBanner.classList.add("hidden");
      }
    }
    syncAreaLock();
  };
  syncScanLock();

  zoneSelect.onchange = () => {
    syncAreaLock();
    focusScanner();
  };

  zoneToggleBtn.onclick = async () => {
    const sess = currentSess();
    if (!sid || !sess) return;
    const z = (sess.zones || []).find((x) => x.name === zoneSelect.value);
    if (!z) return;
    const nextStatus = z.status === "tamamlandi" ? "sayiliyor" : "tamamlandi";
    zoneToggleBtn.disabled = true;
    try {
      const res = await apiFetch(`/api/sessions/${sid}/zones/${z.id}`, {
        method: "PATCH",
        body: { status: nextStatus },
      });
      sess.zones = res.zones || [];
      playSound("ok");
      toast(
        nextStatus === "tamamlandi"
          ? `${z.name} tamamlandı olarak işaretlendi`
          : `${z.name} yeniden açıldı`,
        "ok",
      );
      syncAreaLock();
    } catch (e) {
      toast(e.message, "error");
      zoneToggleBtn.disabled = false;
    } finally {
      focusScanner();
    }
  };

  const updateOfflineBanner = () => {
    if (!sid) {
      offlineBanner.classList.add("hidden");
      return;
    }
    const cnt = offlineQueue.count(sid);
    if (cnt > 0) {
      offlineText.textContent = `Çevrimdışı kuyrukta gönderilmeyi bekleyen ${cnt} okutma var.`;
      offlineBanner.classList.remove("hidden");
    } else {
      offlineBanner.classList.add("hidden");
    }
  };
  updateOfflineBanner();

  const focusScanner = () => {
    if (!sid) return;
    const modalOpen = !document.getElementById("modal-root").classList.contains("hidden");
    if (!modalOpen) rawInput.focus();
  };

  const canDefineProduct = ctx.user?.role !== "sayimci";

  function showFeedback(res) {
    feedbackEl.classList.remove("hidden", "state-ok", "state-warn", "state-error");
    let cls = "state-ok";
    if (!res.ok) cls = "state-error";
    else if (res.sound === "warn" || (res.warnings && res.warnings.length)) cls = "state-warn";
    feedbackEl.classList.add(cls);

    const item = res.item || {};
    const counted = res.counted || {};
    const warnings = (res.warnings || []).map((w) => `<span class="badge badge-warn">${esc(w)}</span>`).join(" ");
    const title = res.name || (item.key ? `Barkod: ${item.key}` : res.message);
    const showDefineBtn = canDefineProduct && res.ok && !res.name && item.key && item.id;

    feedbackEl.innerHTML = `
      <div class="scan-feedback-top">
        <div>
          <h3>${esc(title)}</h3>
          <div style="font-weight:600;">${esc(res.message || "")}</div>
        </div>
        <div class="pills">
          ${item.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : item.kind ? `<span class="badge badge-neutral">Ürün</span>` : ""}
          ${renderRegBadges(res.reg_type || item.reg_type, res.cold_chain || item.cold_chain)}
          ${item.qty ? `<span class="badge badge-neutral num">Adet: ${esc(item.qty)}</span>` : ""}
          ${showDefineBtn ? `<button id="feedback-define-prod" type="button" class="btn btn-sm btn-outline">${icons.edit} Ürünü Tanımla</button>` : ""}
        </div>
      </div>
      <div class="scan-meta">
        ${item.key ? `<span>Barkod: <strong class="mono">${esc(item.key)}</strong></span>` : ""}
        ${item.serial ? `<span>Seri: <strong class="mono">${esc(item.serial)}</strong></span>` : ""}
        ${item.lot ? `<span>LOT: <strong class="mono">${esc(item.lot)}</strong></span>` : ""}
        ${item.expiry ? `<span>SKT: <strong class="num">${esc(fmtDate(item.expiry))}</strong></span>` : ""}
        ${counted.product_total !== undefined ? `<span>Oturum Toplamı: <strong class="num">${fmtNum(counted.product_total)}</strong></span>` : ""}
        ${counted.mine !== undefined ? `<span>Benim Sayımım: <strong class="num">${fmtNum(counted.mine)}</strong></span>` : ""}
        ${counted.stock_qty !== undefined ? `<span>Sistem Stoğu: <strong class="num">${fmtNum(counted.stock_qty)}</strong></span>` : ""}
      </div>
      ${warnings ? `<div style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px;">${warnings}</div>` : ""}
    `;

    const defBtn = feedbackEl.querySelector("#feedback-define-prod");
    if (defBtn) {
      defBtn.onclick = () => {
        openQuickProductModal({
          key: item.key,
          kind: item.kind || "urun",
          onSaved: async (prod) => {
            showFeedback({
              ...res,
              name: prod?.name || res.name,
              item: { ...item, kind: prod?.kind || item.kind },
            });
            await loadItems();
            focusScanner();
          },
        });
      };
    }
  }

  async function refreshRecountBadge() {
    const reqSid = sid;
    const seq = ++recountFetchSeq;
    if (!reqSid) {
      recountBanner.classList.add("hidden");
      recountPendingBadge.classList.add("hidden");
      return;
    }
    try {
      const data = await apiFetch(`/api/sessions/${reqSid}/recount-tasks`);
      if (disposed || seq !== recountFetchSeq || reqSid !== sid) return;
      const pending = data.summary?.pending || 0;
      if (pending > 0) {
        recountPendingBadge.textContent = String(pending);
        recountPendingBadge.classList.remove("hidden");
        recountBannerText.textContent = `Yönetici tarafından yeniden sayım / raf kontrolü istenen ${pending} ürün var.`;
        recountBanner.classList.remove("hidden");
      } else {
        recountPendingBadge.classList.add("hidden");
        recountBanner.classList.add("hidden");
      }
    } catch {
      if (disposed || seq !== recountFetchSeq || reqSid !== sid) return;
      recountBanner.classList.add("hidden");
      recountPendingBadge.classList.add("hidden");
    }
  }

  let items = [];
  async function loadItems() {
    const reqSid = sid;
    const seq = ++itemsFetchSeq;
    if (!reqSid) {
      items = [];
      totalBadge.textContent = "0";
      itemsWrap.innerHTML = `<div class="empty-state">Okutma kayıtlarını görmek için yukarıdan önce bir eczane seçin.</div>`;
      refreshRecountBadge();
      return;
    }
    refreshRecountBadge();
    const q = encodeURIComponent(searchInput.value.trim());
    try {
      const data = await apiFetch(`/api/sessions/${reqSid}/items?limit=25&mine=1&q=${q}`);
      if (disposed || seq !== itemsFetchSeq || reqSid !== sid) return;
      items = data.items || [];
      totalBadge.textContent = data.total ?? items.length;
      renderItems();
    } catch (e) {
      if (disposed || seq !== itemsFetchSeq || reqSid !== sid) return;
      itemsWrap.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
    }
  }

  function renderItems() {
    if (!items.length) {
      itemsWrap.innerHTML = `<div class="empty-state">Bu oturumda henüz okutma kaydı yok.</div>`;
      return;
    }
    itemsWrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Ürün / Barkod</th>
              <th>Tür</th>
              <th>Seri / LOT / SKT</th>
              <th class="td-right">Adet</th>
              <th>Zaman</th>
              <th class="td-right">İşlem</th>
            </tr>
          </thead>
          <tbody>
            ${items.map((it) => `
              <tr>
                <td>
                  <div>
                    <strong>${esc(it.name || "İsimsiz ürün")}</strong>
                    ${canDefineProduct && !it.name ? `<button type="button" class="btn btn-sm btn-outline scan-define-prod" data-key="${esc(it.key)}" data-kind="${esc(it.kind)}" style="min-height:24px;padding:0 7px;font-size:11.5px;margin-left:6px;">${icons.edit} Tanımla</button>` : ""}
                  </div>
                  <div class="mono soft" style="font-size:12px;">${esc(it.key)}</div>
                </td>
                <td>${it.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}</td>
                <td style="font-size:12.5px;">
                  ${it.serial ? `<div>Seri: <span class="mono">${esc(it.serial)}</span></div>` : ""}
                  ${it.lot || it.expiry ? `<div class="muted">LOT: ${esc(it.lot || "—")} · SKT: ${esc(fmtDate(it.expiry))}</div>` : (!it.serial ? "<span class='soft'>—</span>" : "")}
                </td>
                <td class="td-right num"><strong>${fmtNum(it.qty)}</strong></td>
                <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(it.created_at))}</td>
                <td class="td-actions">
                  ${it.kind !== "ilac" ? `<button type="button" class="btn btn-sm btn-outline edit-item" data-id="${it.id}">Adet</button>` : ""}
                  <button type="button" class="btn btn-sm btn-ghost del-item" data-id="${it.id}">Sil</button>
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;

    itemsWrap.querySelectorAll(".scan-define-prod").forEach((btn) => {
      btn.onclick = () => {
        openQuickProductModal({
          key: btn.dataset.key,
          kind: btn.dataset.kind || "urun",
          onSaved: async () => {
            await loadItems();
            focusScanner();
          },
        });
      };
    });

    itemsWrap.querySelectorAll(".edit-item").forEach((btn) => {
      btn.onclick = () => {
        const it = items.find((x) => x.id === Number(btn.dataset.id));
        if (!it) return;
        openModal({
          title: "Adet Düzenle",
          body: `
            <p style="margin:0;"><strong>${esc(it.name || it.key)}</strong></p>
            <div class="field">
              <label for="edit-item-qty">Yeni Adet</label>
              <input id="edit-item-qty" type="number" step="1" inputmode="numeric" min="1" max="${esc(ctx.config.max_qty_per_scan || 999)}" value="${esc(it.qty)}">
            </div>
          `,
          actions: [
            { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
            {
              label: "Kaydet",
              className: "btn-primary",
              onClick: async (root, close) => {
                const rawVal = root.querySelector("#edit-item-qty").value.trim();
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
                  await loadItems();
                  focusScanner();
                } catch (e) {
                  toast(e.message, "error");
                }
              },
            },
          ],
        });
      };
    });

    itemsWrap.querySelectorAll(".del-item").forEach((btn) => {
      btn.onclick = async () => {
        const okDel = await confirmModal("Okumayı Sil", "Bu okutma kaydını silmek istiyor musunuz?", "Sil", true);
        if (!okDel) return;
        try {
          await apiFetch(`/api/sessions/${sid}/items/${btn.dataset.id}`, { method: "DELETE" });
          toast("Okuma silindi", "ok");
          await loadItems();
          focusScanner();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  selPharmacy.onchange = () => {
    selectedPhId = selPharmacy.value;
    ctx.setActivePharmacyId(selectedPhId ? Number(selectedPhId) : null);
    const phSessions = sessionsForPharmacy(selectedPhId);
    if (phSessions.length) {
      sid = phSessions[0].id;
      ctx.setActiveSessionId(sid);
      selSess.disabled = false;
    } else {
      sid = null;
      ctx.setActiveSessionId(null);
      selSess.disabled = true;
    }
    selSess.innerHTML = sessionOptionsHtml(selectedPhId, sid);
    feedbackEl.classList.add("hidden");
    syncAreaLock();
    syncScanLock();
    updateOfflineBanner();
    loadItems();
    focusScanner();
  };

  selSess.onchange = () => {
    sid = selSess.value ? Number(selSess.value) : null;
    ctx.setActiveSessionId(sid);
    syncAreaLock();
    syncScanLock();
    updateOfflineBanner();
    feedbackEl.classList.add("hidden");
    loadItems();
    focusScanner();
  };

  rawInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey && !e.altKey && (e.key === "]" || e.code === "BracketRight")) || e.key === "GroupSeparator") {
      e.preventDefault();
      const pos = rawInput.selectionStart ?? rawInput.value.length;
      rawInput.value = rawInput.value.slice(0, pos) + "\x1d" + rawInput.value.slice(rawInput.selectionEnd ?? pos);
      rawInput.setSelectionRange(pos + 1, pos + 1);
    }
  });

  container.querySelector("#qty-minus").onclick = () => {
    qtyInput.value = Math.max(1, Number(qtyInput.value || 1) - 1);
  };
  container.querySelector("#qty-plus").onclick = () => {
    const mx = Number(ctx.config.max_qty_per_scan || 999);
    qtyInput.value = Math.min(mx, Number(qtyInput.value || 1) + 1);
  };
  container.querySelectorAll(".quick-qty").forEach((btn) => {
    btn.onclick = () => {
      qtyInput.value = btn.dataset.q;
      focusScanner();
    };
  });

  container.querySelector("#scan-form").onsubmit = async (e) => {
    e.preventDefault();
    if (!sid) {
      toast("Önce eczane seçmelisiniz", "error");
      return;
    }
    const raw = rawInput.value.trim();
    if (!raw) {
      focusScanner();
      return;
    }
    const rawQty = qtyInput.value.trim();
    const maxQty = Number(ctx.config.max_qty_per_scan || 999);
    const qty = Number(rawQty);
    if (!/^\d+$/.test(rawQty) || !Number.isInteger(qty) || qty < 1 || qty > maxQty) {
      const msg = `Adet 1-${maxQty} arasında tam sayı olmalıdır`;
      playSound("error");
      showFeedback({ ok: false, message: msg });
      toast(msg, "error");
      focusScanner();
      return;
    }
    const reqSid = sid;
    const sess = currentSess();
    const hasZones = Boolean(sess?.zones?.length);
    const area = (hasZones ? zoneSelect.value : areaInput.value).trim();
    const count_pass = sess?.blind_mode
      ? Number(container.querySelector("#scan-pass-select")?.value || myAssignment()?.count_pass || 1)
      : 1;
    const client_uuid = offlineQueue.uuid();

    rawInput.value = "";
    qtyInput.value = "1";
    focusScanner();

    try {
      const res = await apiFetch(`/api/sessions/${reqSid}/scan`, {
        method: "POST",
        body: { raw, qty, area, count_pass, client_uuid },
      });
      if (disposed || reqSid !== sid) return;
      playSound(res.sound || (res.ok ? "ok" : "error"));
      showFeedback(res);
      if (res.ok) {
        if (hasZones && area) {
          const z = sess.zones.find((x) => x.name === area);
          if (z) {
            if (z.status === "bekliyor") z.status = "sayiliyor";
            z.units = (z.units || 0) + (res.item?.qty || qty);
            syncAreaLock();
          }
        }
        await loadItems();
      }
    } catch (err) {
      if (disposed || reqSid !== sid) return;
      if (err.isNetworkError) {
        const queuedCount = offlineQueue.add(reqSid, { client_uuid, raw, qty, area, count_pass, scanned_at: localTs() });
        if (queuedCount === null) {
          playSound("error");
          const fullMsg = "Çevrimdışı kuyruk dolu — lütfen bağlantıyı kontrol edip senkronize edin";
          showFeedback({ ok: false, message: fullMsg });
          toast(fullMsg, "error");
          return;
        }
        updateOfflineBanner();
        playSound("warn");
        showFeedback({
          ok: true,
          sound: "warn",
          message: "Bağlantı yok — okuma çevrimdışı kuyruğa alındı",
          warnings: ["İnternet/sunucu bağlantısı geldiğinde 'Şimdi Gönder' butonuna basın"],
          item: { key: raw.slice(0, 48), qty },
        });
      } else if (err.data && err.data.ok === false && err.data.status) {
        playSound(err.data.sound || "error");
        showFeedback(err.data);
        toast(err.data.message || err.message, "error");
      } else {
        playSound("error");
        showFeedback({ ok: false, message: err.message });
        toast(err.message, "error");
      }
    }
  };

  syncBtn.onclick = async () => {
    if (!sid) return;
    const queued = offlineQueue.list(sid);
    if (!queued.length) return;
    syncBtn.disabled = true;
    try {
      const batch = queued.slice(0, 200);
      const res = await apiFetch(`/api/sessions/${sid}/scan-batch`, {
        method: "POST",
        body: { items: batch },
      });
      const results = res.results || [];
      const savedUuids = results.filter((r) => r.ok === true).map((r) => r.client_uuid).filter(Boolean);
      const failedItems = results.filter((r) => r.ok !== true);
      offlineQueue.removeMany(sid, savedUuids);
      updateOfflineBanner();
      toast(`Senkronizasyon: ${res.saved} kaydedildi, ${res.failed} başarısız`, res.failed ? "warn" : "ok");
      if (failedItems.length) {
        const failedUuids = failedItems.map((r) => r.client_uuid).filter(Boolean);
        openModal({
          title: `Gönderilemeyen Çevrimdışı Okutmalar (${failedItems.length})`,
          body: `
            <p class="soft" style="margin:0 0 8px;">Aşağıdaki okutmalar sunucu tarafından reddedildiği için kuyrukta bırakıldı:</p>
            <div style="max-height:240px;overflow-y:auto;">
              <table class="table">
                <thead><tr><th>Barkod</th><th>Neden</th></tr></thead>
                <tbody>
                  ${failedItems.slice(0, 50).map((f) => `
                    <tr>
                      <td class="mono">${esc(f.raw || f.key || "-")}</td>
                      <td>${esc(f.message || f.error || "Reddedildi")}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          `,
          actions: [
            { label: "Kuyrukta Bırak", className: "btn-ghost", onClick: (_, close) => close() },
            {
              label: "Başarısızları Kuyruktan Temizle",
              className: "btn-danger",
              onClick: (_, close) => {
                offlineQueue.removeMany(sid, failedUuids);
                updateOfflineBanner();
                close();
                toast(`${failedUuids.length} hatalı kayıt kuyruktan temizlendi`, "info");
              },
            },
          ],
        });
      }
      await loadItems();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      syncBtn.disabled = false;
      focusScanner();
    }
  };

  function showExcelImportFeedback(res) {
    feedbackEl.classList.remove("hidden", "state-ok", "state-warn", "state-error");
    const hasWarn = Boolean(res.error_count || res.warning_count);
    feedbackEl.classList.add(hasWarn ? "state-warn" : "state-ok");
    feedbackEl.innerHTML = `
      <div class="scan-feedback-top">
        <div>
          <h3>Excel'den Sayım Verisi Eklendi</h3>
          <div style="font-weight:600;">${fmtNum(res.saved)} satır işlendi · Toplam ${fmtNum(res.total_units)} adet sayıma eklendi</div>
        </div>
        <div class="pills">
          <span class="badge badge-primary num">Karekod: ${fmtNum(res.datamatrix_count)} adet</span>
          <span class="badge badge-neutral num">Barkod: ${fmtNum(res.barcode_count)} satır (${fmtNum(res.barcode_units)} adet)</span>
          ${res.error_count ? `<span class="badge badge-warn num">Atlanan: ${fmtNum(res.error_count)} satır</span>` : ""}
        </div>
      </div>
      <div class="scan-meta">
        <span>Dosya: <strong>${esc(res.filename || "")}</strong></span>
        ${res.duplicate_count ? `<span>Mükerrer Seri (Atlandı): <strong class="num">${fmtNum(res.duplicate_count)}</strong></span>` : ""}
        ${res.warning_count ? `<span>Uyarılı Kayıt: <strong class="num">${fmtNum(res.warning_count)}</strong></span>` : ""}
      </div>
    `;
  }

  function openExcelImportModal() {
    if (!sid) {
      toast("Önce eczane ve sayım oturumu seçmelisiniz", "error");
      return;
    }
    const sess = currentSess();
    const hasZones = Boolean(sess?.zones?.length);
    const activeArea = (hasZones ? zoneSelect.value : areaInput.value).trim();

    let selectedFile = null;
    let preview = null;
    let skipHeaderMode = "auto";
    let allowDrugBarcode = true;
    let busy = false;

    function syncCommitBtn(modalRoot) {
      const btn = modalRoot?.querySelector("#modal-foot-slot .btn-primary");
      if (!btn) return;
      const canSave = Boolean(selectedFile && preview && preview.valid_count > 0 && !busy);
      btn.disabled = !canSave;
      if (busy && preview && preview.valid_count > 0) {
        btn.textContent = "Ekleniyor...";
      } else if (preview && preview.valid_count > 0) {
        btn.textContent = `Sayım Listesine Ekle (${fmtNum(preview.total_units)} Adet)`;
      } else {
        btn.textContent = "Sayım Listesine Ekle";
      }
    }

    openModal({
      title: "Excel'den Sayım Verisi Ekle",
      size: "lg",
      body: `
        <div class="alert alert-info" style="align-items:flex-start;">
          <div style="line-height:1.55;">
            <div><strong>Oturum:</strong> ${esc(sess?.name || "")}${activeArea ? ` · <strong>Bölge/Raf:</strong> ${esc(activeArea)}` : ""}</div>
            <div style="margin-top:4px;">
              <strong>A Sütunu:</strong> İTS Karekod (DataMatrix) veya Ürün Barkodu<br>
              <strong>B Sütunu:</strong> Barkodlu ürünler için Adet <em>(ör. 10 yazıyorsa 10 adet girilir, boşsa 1 alınır; DataMatrix karekodlar her zaman 1 adet alınır)</em>
            </div>
          </div>
          <button id="dl-scan-tpl" type="button" class="btn btn-sm btn-outline" style="flex-shrink:0;">${icons.download} Örnek Şablon</button>
        </div>
        <div id="scan-excel-slot"></div>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Sayım Listesine Ekle",
          className: "btn-primary",
          onClick: async (root, close) => {
            if (busy || !selectedFile || !preview || !preview.valid_count) return;
            busy = true;
            syncCommitBtn(root);
            const fd = new FormData();
            fd.append("file", selectedFile);
            fd.append("area", activeArea);
            fd.append("dry_run", "0");
            fd.append("skip_header", skipHeaderMode);
            fd.append("allow_drug_barcode", allowDrugBarcode ? "1" : "0");
            try {
              const res = await apiFetch(`/api/sessions/${sid}/import-excel`, {
                method: "POST",
                body: fd,
                isForm: true,
              });
              if (sess && Array.isArray(res.zones)) {
                sess.zones = res.zones;
                syncAreaLock();
              }
              close();
              const hasIssues = Boolean(res.error_count || res.warning_count);
              playSound(hasIssues ? "warn" : "ok");
              showExcelImportFeedback(res);
              toast(
                `Excel'den ${res.saved} kayıt (${res.total_units} adet) eklendi${res.error_count ? `, ${res.error_count} satır atlandı` : ""}`,
                res.error_count ? "warn" : "ok",
                4500,
              );
              await loadItems();
              focusScanner();
            } catch (e) {
              playSound("error");
              toast(e.message, "error");
              busy = false;
              syncCommitBtn(root);
            }
          },
        },
      ],
      onClose: () => focusScanner(),
      onMount: (root) => {
        const slot = root.querySelector("#scan-excel-slot");
        const tplBtn = root.querySelector("#dl-scan-tpl");
        if (tplBtn) {
          tplBtn.onclick = () => downloadFile("/api/sessions/import-template", "sayim_sablonu.xlsx")
            .catch((e) => toast(e.message, "error"));
        }

        async function runPreview(file) {
          selectedFile = file;
          busy = true;
          syncCommitBtn(root);
          slot.innerHTML = `<div class="empty-state" style="padding:28px 16px;">Dosya okunuyor ve doğrulanıyor...</div>`;

          const fd = new FormData();
          fd.append("file", file);
          fd.append("area", activeArea);
          fd.append("dry_run", "1");
          fd.append("skip_header", skipHeaderMode);
          fd.append("allow_drug_barcode", allowDrugBarcode ? "1" : "0");

          try {
            preview = await apiFetch(`/api/sessions/${sid}/import-excel`, {
              method: "POST",
              body: fd,
              isForm: true,
            });
            busy = false;
            drawSlot();
          } catch (e) {
            busy = false;
            selectedFile = null;
            preview = null;
            toast(e.message, "error");
            drawSlot();
          }
        }

        function drawSlot() {
          syncCommitBtn(root);
          if (!selectedFile || !preview) {
            slot.innerHTML = `
              <div id="scan-excel-dropzone" class="dropzone">
                <p style="margin:0 0 6px;font-weight:600;font-size:15px;">Excel veya CSV sayım dosyasını buraya sürükleyin</p>
                <p class="soft" style="margin:0 0 14px;font-size:13px;">Desteklenen formatlar: .xlsx, .xlsm, .csv (en fazla ${esc(ctx.config.max_upload_mb || 20)} MB)</p>
                <input id="scan-excel-file" type="file" accept=".xlsx,.xlsm,.csv" class="hidden">
                <button id="scan-excel-pick" type="button" class="btn btn-primary">${icons.upload} Dosya Seç</button>
              </div>
            `;
            const dz = slot.querySelector("#scan-excel-dropzone");
            const fi = slot.querySelector("#scan-excel-file");
            const pb = slot.querySelector("#scan-excel-pick");
            const pick = (f) => {
              if (!f) return;
              skipHeaderMode = "auto";
              runPreview(f);
            };
            pb.onclick = (ev) => { ev.stopPropagation(); fi.click(); };
            dz.onclick = (ev) => { if (ev.target !== pb && ev.target !== fi) fi.click(); };
            fi.onchange = () => pick(fi.files[0]);
            dz.ondragover = (ev) => { ev.preventDefault(); dz.classList.add("dragover"); };
            dz.ondragleave = () => dz.classList.remove("dragover");
            dz.ondrop = (ev) => {
              ev.preventDefault();
              dz.classList.remove("dragover");
              pick(ev.dataTransfer.files[0]);
            };
            return;
          }

          const firstA = (preview.first_row_preview && preview.first_row_preview[0]) || "";
          const firstHint = firstA ? ` <span class="soft mono" style="font-size:12px;">(1. satır: ${esc(firstA.slice(0, 28))}${firstA.length > 28 ? "…" : ""})</span>` : "";
          const errs = preview.errors || [];
          const rows = preview.preview_items || [];

          slot.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:12px;">
              <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 12px;background:var(--surface-alt);border:1px solid var(--border);border-radius:var(--radius-sm);">
                <span>Dosya: <strong>${esc(preview.filename)}</strong> · İşlenen satır: <strong>${fmtNum(preview.total_rows)}</strong></span>
                <button id="xl-change-file" type="button" class="btn btn-sm btn-outline">Farklı Dosya Seç</button>
              </div>

              <div style="display:flex;gap:16px;flex-wrap:wrap;align-items:center;">
                <label class="check-row">
                  <input id="xl-skip-header" type="checkbox" ${preview.header_skipped ? "checked" : ""}>
                  <span>İlk satırı başlık olarak atla${firstHint}</span>
                </label>
                <label class="check-row">
                  <input id="xl-allow-drug-bc" type="checkbox" ${allowDrugBarcode ? "checked" : ""}>
                  <span>İlaç kayıtlı ürünlerde de düz barkod + adet girişine izin ver</span>
                </label>
              </div>

              <div class="grid-4">
                <div class="kpi-card">
                  <div class="kpi-label">Karekod (DataMatrix)</div>
                  <div class="kpi-value" style="color:var(--primary);">${fmtNum(preview.datamatrix_count)}</div>
                  <div class="kpi-sub">Her biri 1 adet</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Barkodlu Ürün</div>
                  <div class="kpi-value">${fmtNum(preview.barcode_count)}</div>
                  <div class="kpi-sub">Toplam ${fmtNum(preview.barcode_units)} adet</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Toplam Eklenecek</div>
                  <div class="kpi-value" style="color:var(--ok);">${fmtNum(preview.total_units)}</div>
                  <div class="kpi-sub">${fmtNum(preview.valid_count)} geçerli satır</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Atlanacak Satır</div>
                  <div class="kpi-value" style="color:${preview.error_count ? "var(--error)" : "var(--ok)"};">${fmtNum(preview.error_count)}</div>
                  <div class="kpi-sub">${preview.duplicate_count ? `${fmtNum(preview.duplicate_count)} mükerrer seri` : "Hatalı / geçersiz"}</div>
                </div>
              </div>

              ${errs.length ? `
                <div class="alert alert-warn">
                  <span><strong>${fmtNum(preview.error_count)} satır</strong> hatalı veya mükerrer olduğu için atlanacak; geçerli satırlar eklenecektir.</span>
                </div>
                <div class="table-wrap" style="max-height:165px;overflow-y:auto;">
                  <table>
                    <thead>
                      <tr>
                        <th>Satır</th>
                        <th>A Sütunu</th>
                        <th>B Sütunu</th>
                        <th>Neden</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${errs.map((er) => `
                        <tr>
                          <td class="num">${er.row}</td>
                          <td class="mono" style="font-size:12px;">${esc(er.raw || "—")}</td>
                          <td class="num">${esc(er.qty_raw || "—")}</td>
                          <td>${esc(er.reason)}</td>
                        </tr>
                      `).join("")}
                    </tbody>
                  </table>
                </div>
              ` : ""}

              ${rows.length ? `
                <div>
                  <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">
                    Önizleme (${preview.valid_count > rows.length ? `ilk ${rows.length} / ${fmtNum(preview.valid_count)}` : `${fmtNum(rows.length)}`} geçerli satır)
                  </div>
                  <div class="table-wrap" style="max-height:210px;overflow-y:auto;">
                    <table>
                      <thead>
                        <tr>
                          <th>Satır</th>
                          <th>Ürün / Barkod</th>
                          <th>Veri Türü</th>
                          <th>Seri / SKT</th>
                          <th class="td-right">Adet</th>
                        </tr>
                      </thead>
                      <tbody>
                        ${rows.map((r) => `
                          <tr>
                            <td class="soft num">${r.row}</td>
                            <td>
                              <div><strong>${esc(r.name || "İsimsiz ürün")}</strong></div>
                              <div class="mono soft" style="font-size:12px;">${esc(r.key)}</div>
                            </td>
                            <td>
                              ${r.is_datamatrix
                                ? `<span class="badge badge-primary">DataMatrix</span>`
                                : `<span class="badge badge-neutral">Barkod</span>`}
                            </td>
                            <td style="font-size:12px;">
                              ${r.serial ? `<span class="mono">${esc(r.serial)}</span>` : ""}
                              ${r.expiry ? `<span class="muted">${r.serial ? " · " : ""}SKT: ${esc(fmtDate(r.expiry))}</span>` : (!r.serial ? "<span class='soft'>—</span>" : "")}
                            </td>
                            <td class="td-right num"><strong>${fmtNum(r.qty)}</strong></td>
                          </tr>
                        `).join("")}
                      </tbody>
                    </table>
                  </div>
                </div>
              ` : `<div class="alert alert-error">Dosyada sayıma eklenecek geçerli satır bulunamadı.</div>`}
            </div>
          `;

          slot.querySelector("#xl-change-file").onclick = () => {
            selectedFile = null;
            preview = null;
            skipHeaderMode = "auto";
            drawSlot();
          };
          slot.querySelector("#xl-skip-header").onchange = (ev) => {
            skipHeaderMode = ev.target.checked ? "1" : "0";
            runPreview(selectedFile);
          };
          slot.querySelector("#xl-allow-drug-bc").onchange = (ev) => {
            allowDrugBarcode = ev.target.checked;
            runPreview(selectedFile);
          };
        }

        drawSlot();
      },
    });
  }

  function openManualAddModal(prefill = null) {
    if (!sid) {
      toast("Önce eczane ve sayım oturumu seçmelisiniz", "error");
      return;
    }
    const sess = currentSess();
    const hasZones = Boolean(sess?.zones?.length);
    const activeArea = (hasZones ? zoneSelect.value : areaInput.value).trim();
    const maxQty = Number(ctx.config.max_qty_per_scan || 999);

    let chosenKey = prefill?.key || "";
    let chosenName = prefill?.name || "";
    let searchTimerMan = null;

    openModal({
      title: "İsimden Ara / Karekodu Okunamayan Ürün Ekle",
      size: "lg",
      body: `
        <p class="soft" style="margin:0;font-size:13px;">
          Karekodu veya barkodu yırtılmış/silinmiş kutuları ürün adından arayarak veya barkodunu yazarak sayıma ekleyebilirsiniz.
        </p>
        <div class="field">
          <label for="man-search">1. Ürün Adı veya Barkod Ara</label>
          <input id="man-search" type="search" placeholder="En az 2 harf yazın (ör. Parol, Majezik, Enjektör...)" value="${esc(chosenName || chosenKey)}">
          <div id="man-results" style="max-height:175px;overflow-y:auto;"></div>
        </div>

        <div class="form-row">
          <div class="field" style="flex:1.3;">
            <label for="man-key">Seçilen Barkod / Ürün Kodu *</label>
            <input id="man-key" type="text" class="mono" value="${esc(chosenKey)}" placeholder="Listeden seçin veya barkod yazın">
          </div>
          <div class="field" style="flex:1.7;">
            <label>Seçilen Ürün Adı</label>
            <input id="man-name-ro" type="text" value="${esc(chosenName)}" placeholder="Katalogdan seçildiğinde otomatik dolar" readonly>
          </div>
        </div>

        <div class="grid-3">
          <div class="field">
            <label for="man-qty">Adet *</label>
            <input id="man-qty" type="number" min="1" max="${esc(maxQty)}" step="1" value="1">
          </div>
          <div class="field">
            <label for="man-expiry">SKT <span class="soft">(isteğe bağlı)</span></label>
            <input id="man-expiry" type="date">
          </div>
          <div class="field">
            <label for="man-lot">LOT / Parti <span class="soft">(isteğe bağlı)</span></label>
            <input id="man-lot" type="text" maxlength="20" placeholder="ör. LOT24A">
          </div>
        </div>

        <div class="field">
          <label for="man-serial">Seri No (21) <span class="soft">(kutuda okunabiliyorsa yazın; okunamıyorsa boş bırakın)</span></label>
          <input id="man-serial" type="text" class="mono" maxlength="20" placeholder="Boş bırakılırsa serisiz manuel kayıt olarak eklenir">
        </div>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Sayıma Ekle",
          className: "btn-primary",
          onClick: async (root, close) => {
            const key = root.querySelector("#man-key").value.trim();
            if (!key) {
              toast("Lütfen listeden bir ürün seçin veya barkod girin", "error");
              return;
            }
            const serial = root.querySelector("#man-serial").value.trim();
            const qtyVal = serial ? 1 : Number(root.querySelector("#man-qty").value || 0);
            if (!Number.isInteger(qtyVal) || qtyVal < 1 || qtyVal > maxQty) {
              toast(`Adet 1-${maxQty} arasında tam sayı olmalıdır`, "error");
              return;
            }
            const expiry = root.querySelector("#man-expiry").value.trim();
            const lot = root.querySelector("#man-lot").value.trim();

            const count_pass = sess?.blind_mode
              ? Number(container.querySelector("#scan-pass-select")?.value || myAssignment()?.count_pass || 1)
              : 1;

            try {
              const res = await apiFetch(`/api/sessions/${sid}/manual-add`, {
                method: "POST",
                body: { key, qty: qtyVal, expiry, lot, serial, area: activeArea, count_pass },
              });
              playSound(res.sound || (res.ok ? "warn" : "error"));
              showFeedback(res);
              if (!res.ok) {
                toast(res.message || "Eklenemedi", "error");
                return;
              }
              if (hasZones && activeArea) {
                const z = sess.zones.find((x) => x.name === activeArea);
                if (z) {
                  if (z.status === "bekliyor") z.status = "sayiliyor";
                  z.units = (z.units || 0) + (res.item?.qty || qtyVal);
                  syncAreaLock();
                }
              }
              close();
              toast(`Manuel eklendi: ${res.name || res.item?.key || key} (${res.item?.qty || qtyVal} adet)`, "ok");
              await loadItems();
              focusScanner();
            } catch (e) {
              playSound("error");
              toast(e.message, "error");
            }
          },
        },
      ],
      onClose: () => {
        clearTimeout(searchTimerMan);
        focusScanner();
      },
      onMount: (root) => {
        const sIn = root.querySelector("#man-search");
        const resBox = root.querySelector("#man-results");
        const keyIn = root.querySelector("#man-key");
        const nameRo = root.querySelector("#man-name-ro");
        const qtyIn = root.querySelector("#man-qty");
        const snIn = root.querySelector("#man-serial");

        snIn.oninput = () => {
          if (snIn.value.trim()) {
            qtyIn.value = "1";
            qtyIn.disabled = true;
          } else {
            qtyIn.disabled = false;
          }
        };

        async function doSearch(term) {
          if (term.length < 2) {
            resBox.innerHTML = "";
            return;
          }
          try {
            const d = await apiFetch(`/api/sessions/${sid}/catalog-search?q=${encodeURIComponent(term)}`);
            if (!resBox.isConnected) return;
            const found = d.items || [];
            if (!found.length) {
              resBox.innerHTML = `<div class="soft" style="padding:8px 4px;font-size:12.5px;">Eşleşen katalog ürünü bulunamadı; barkodu doğrudan aşağıya yazabilirsiniz.</div>`;
              return;
            }
            resBox.innerHTML = `
              <div class="table-wrap" style="margin-top:6px;">
                <table>
                  <tbody>
                    ${found.map((p) => `
                      <tr class="man-pick-row">
                        <td>
                          <button type="button" class="man-pick-btn" data-key="${esc(p.key)}" data-name="${esc(p.name)}">
                            <strong>${esc(p.name || "İsimsiz")}</strong>
                            ${p.company ? `<span class="soft" style="font-size:11.5px;"> · ${esc(p.company)}</span>` : ""}
                            <div class="mono soft" style="font-size:11.5px;">${esc(p.key)}</div>
                          </button>
                        </td>
                        <td class="td-right">${p.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            `;
            resBox.querySelectorAll(".man-pick-btn").forEach((btn) => {
              btn.onclick = () => {
                keyIn.value = btn.dataset.key;
                nameRo.value = btn.dataset.name;
                resBox.innerHTML = "";
                qtyIn.focus();
                qtyIn.select();
              };
            });
          } catch (e) {
            resBox.innerHTML = `<div class="soft" style="color:var(--error);padding:6px;">${esc(e.message)}</div>`;
          }
        }

        sIn.oninput = () => {
          clearTimeout(searchTimerMan);
          searchTimerMan = setTimeout(() => doSearch(sIn.value.trim()), 200);
        };
        setTimeout(() => (chosenKey ? qtyIn.focus() : sIn.focus()), 20);
      },
    });
  }

  function openRecountChecklistModal() {
    if (!sid) return;
    openModal({
      title: "Yeniden Sayım / Raf Kontrol Listesi",
      size: "lg",
      body: `<div id="scan-rc-slot"><p class="muted">Kontrol listesi yükleniyor...</p></div>`,
      actions: [{ label: "Kapat", className: "btn-outline", onClick: (_, close) => close() }],
      onClose: () => {
        refreshRecountBadge();
        focusScanner();
      },
      onMount: async (root, close) => {
        const slot = root.querySelector("#scan-rc-slot");

        async function loadTasks() {
          try {
            const d = await apiFetch(`/api/sessions/${sid}/recount-tasks`);
            const tasks = d.tasks || [];
            const sum = d.summary || { total: 0, pending: 0, checked: 0 };
            if (!tasks.length) {
              slot.innerHTML = `<div class="empty-state">Bu oturumda kontrol bekleyen ürün bulunmuyor.</div>`;
              return;
            }
            slot.innerHTML = `
              <div style="display:flex;flex-direction:column;gap:12px;">
                <div class="pills">
                  <span class="badge badge-warn">Bekleyen: ${fmtNum(sum.pending)}</span>
                  <span class="badge badge-ok">Tamamlanan: ${fmtNum(sum.checked)}</span>
                </div>
                <div class="table-wrap" style="max-height:420px;overflow-y:auto;">
                  <table>
                    <thead>
                      <tr>
                        <th>Ürün / Barkod</th>
                        <th>Hangi Rafta Okutuldu?</th>
                        <th class="td-right">Mevcut Sayım</th>
                        <th>Doğrulanan Adet &amp; Not</th>
                        <th class="td-right">İşlem</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${tasks.map((t) => {
                        const done = t.status === "kontrol_edildi";
                        const stockInfo = t.expected_stock !== undefined && t.expected_stock !== null
                          ? `<div class="soft" style="font-size:11.5px;">Stok: ${fmtNum(t.expected_stock)}</div>`
                          : "";
                        return `
                          <tr>
                            <td>
                              <div><strong>${esc(t.name || "İsimsiz Ürün")}</strong></div>
                              <div class="mono soft" style="font-size:11.5px;">${esc(t.key)}</div>
                              ${t.note ? `<div class="badge badge-warn" style="margin-top:3px;">${esc(t.note)}</div>` : ""}
                            </td>
                            <td style="font-size:12.5px;">${t.hint_areas ? esc(t.hint_areas) : "<span class='soft'>Hiç okutulmadı</span>"}</td>
                            <td class="td-right num">
                              <strong>${fmtNum(t.live_counted)}</strong>
                              ${stockInfo}
                            </td>
                            <td>
                              ${done
                                ? `<span class="badge badge-ok">Kontrol Edildi${t.checked_qty !== null && t.checked_qty !== undefined ? ` (${fmtNum(t.checked_qty)})` : ""}</span>
                                   ${t.checked_note ? `<div class="soft" style="font-size:11.5px;margin-top:2px;">${esc(t.checked_note)}</div>` : ""}`
                                : `<div style="display:flex;gap:6px;align-items:center;">
                                     <input type="number" class="rc-qty-in" data-id="${t.id}" min="0" max="100000" value="${esc(t.live_counted)}" style="width:72px;min-height:32px;padding:4px 6px;" title="Rafta saydığınız gerçek adet">
                                     <input type="text" class="rc-note-in" data-id="${t.id}" maxlength="160" placeholder="Kısa açıklama (isteğe bağlı)" style="min-height:32px;padding:4px 8px;min-width:140px;">
                                   </div>`}
                            </td>
                            <td class="td-actions">
                              ${!done ? `<button type="button" class="btn btn-sm btn-outline rc-manual-btn" data-key="${esc(t.key)}" data-name="${esc(t.name)}">+ Ekle</button>` : ""}
                              <button type="button" class="btn btn-sm ${done ? "btn-ghost" : "btn-primary"} rc-done-btn" data-id="${t.id}" data-done="${done ? "1" : "0"}">
                                ${done ? "Geri Aç" : "Onayla"}
                              </button>
                            </td>
                          </tr>
                        `;
                      }).join("")}
                    </tbody>
                  </table>
                </div>
              </div>
            `;

            slot.querySelectorAll(".rc-manual-btn").forEach((b) => {
              b.onclick = () => {
                close();
                openManualAddModal({ key: b.dataset.key, name: b.dataset.name });
              };
            });

            slot.querySelectorAll(".rc-done-btn").forEach((b) => {
              b.onclick = async () => {
                const tid = Number(b.dataset.id);
                const isDone = b.dataset.done === "1";
                const body = { status: isDone ? "bekliyor" : "kontrol_edildi" };
                if (!isDone) {
                  const qIn = slot.querySelector(`.rc-qty-in[data-id="${tid}"]`);
                  const nIn = slot.querySelector(`.rc-note-in[data-id="${tid}"]`);
                  if (qIn && qIn.value.trim() !== "") body.checked_qty = Number(qIn.value.trim());
                  if (nIn && nIn.value.trim()) body.checked_note = nIn.value.trim();
                }
                b.disabled = true;
                try {
                  await apiFetch(`/api/sessions/${sid}/recount-tasks/${tid}`, {
                    method: "PATCH",
                    body,
                  });
                  toast(isDone ? "Görev yeniden açıldı" : "Kontrol onaylandı", "ok");
                  await loadTasks();
                  refreshRecountBadge();
                } catch (e) {
                  toast(e.message, "error");
                  b.disabled = false;
                }
              };
            });
          } catch (e) {
            slot.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
          }
        }

        await loadTasks();
      },
    });
  }

  excelImportBtn.onclick = openExcelImportModal;
  manualAddBtn.onclick = () => openManualAddModal(null);
  recountListBtn.onclick = openRecountChecklistModal;
  recountBannerBtn.onclick = openRecountChecklistModal;

  undoBtn.onclick = async () => {
    if (!sid) return;
    undoBtn.disabled = true;
    try {
      const res = await apiFetch(`/api/sessions/${sid}/undo`, { method: "POST" });
      playSound("warn");
      const rem = res.removed || {};
      const undoMsg = `Geri alındı: ${rem.key || ""}${rem.serial ? ` (${rem.serial})` : ""}`.trim();
      showFeedback({ ok: true, sound: "warn", message: undoMsg });
      toast(undoMsg, "warn");
      await loadItems();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      undoBtn.disabled = false;
      focusScanner();
    }
  };

  let searchTimer = null;
  searchInput.oninput = () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadItems, 220);
  };
  container.querySelector("#items-refresh").onclick = loadItems;
  exportExcelBtn.onclick = async () => {
    if (!sid) return;
    exportExcelBtn.disabled = true;
    try {
      const qs = new URLSearchParams({ mine: "1" });
      const qVal = searchInput.value.trim();
      if (qVal) qs.set("q", qVal);
      await downloadFile(`/api/sessions/${sid}/items/export?${qs.toString()}`, `sayim_oturum_${sid}_okutmalarim.xlsx`);
      toast("Okutulan ürünler Excel'e aktarıldı", "ok");
    } catch (e) {
      toast(e.message, "error");
    } finally {
      exportExcelBtn.disabled = !sid;
      focusScanner();
    }
  };

  const scanForm = container.querySelector("#scan-form");
  const cameraBtn = container.querySelector("#camera-scan-btn");
  const cameraPanel = container.querySelector("#camera-panel");
  const cameraVideo = container.querySelector("#camera-video");
  const cameraReticle = container.querySelector("#camera-reticle");
  const cameraStatus = container.querySelector("#camera-status");
  const cameraContinuous = container.querySelector("#camera-continuous");
  const cameraTorchBtn = container.querySelector("#camera-torch-btn");
  const cameraCloseBtn = container.querySelector("#camera-close-btn");

  let activeCamera = null;
  let flashTimer = null;

  const stopCamera = () => {
    if (activeCamera) {
      activeCamera.stop();
      activeCamera = null;
    }
    if (flashTimer) {
      clearTimeout(flashTimer);
      flashTimer = null;
    }
    cameraPanel.classList.add("hidden");
    cameraTorchBtn.classList.add("hidden");
    cameraTorchBtn.textContent = "Fener";
    cameraBtn.innerHTML = `${icons.camera} Kamera ile Okut`;
  };

  const startCamera = async () => {
    if (!sid) {
      toast("Önce eczane seçmelisiniz", "error");
      return;
    }
    if (cameraStarting) return;
    if (activeCamera) {
      stopCamera();
      return;
    }
    cameraStarting = true;
    cameraPanel.classList.remove("hidden");
    cameraStatus.textContent = "Kamera izni isteniyor...";
    try {
      const cam = await createCameraScanner({
        videoEl: cameraVideo,
        continuous: cameraContinuous.checked,
        onStatus: (msg) => {
          cameraStatus.textContent = msg;
        },
        onDetect: (code) => {
          cameraReticle.classList.add("is-hit");
          if (flashTimer) clearTimeout(flashTimer);
          flashTimer = setTimeout(() => cameraReticle.classList.remove("is-hit"), 280);
          rawInput.value = code;
          if (typeof scanForm.requestSubmit === "function") {
            scanForm.requestSubmit();
          } else {
            scanForm.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
          }
          if (!cameraContinuous.checked) {
            stopCamera();
          }
        },
      });
      if (disposed) {
        cam.stop();
        return;
      }
      activeCamera = cam;
      cameraBtn.innerHTML = `${icons.camera} Kamerayı Kapat`;
      if (activeCamera.torchSupported) {
        cameraTorchBtn.classList.remove("hidden");
      }
    } catch (err) {
      stopCamera();
      if (!disposed) toast(err.message || "Kamera açılamadı", "error");
    } finally {
      cameraStarting = false;
    }
  };

  cameraBtn.onclick = startCamera;
  cameraCloseBtn.onclick = () => {
    stopCamera();
    focusScanner();
  };
  cameraContinuous.onchange = () => {
    if (activeCamera) activeCamera.setContinuous(cameraContinuous.checked);
  };
  cameraTorchBtn.onclick = async () => {
    if (!activeCamera) return;
    const on = await activeCamera.toggleTorch();
    cameraTorchBtn.textContent = on ? "Feneri Kapat" : "Fener";
  };
  window.addEventListener("pagehide", stopCamera);

  const onKeyDown = (e) => {
    const modalRoot = document.getElementById("modal-root");
    if (modalRoot && !modalRoot.classList.contains("hidden")) return;
    if (e.key === "F2") {
      e.preventDefault();
      focusScanner();
    } else if (e.altKey && !e.ctrlKey && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (!undoBtn.disabled) undoBtn.click();
    }
  };
  document.addEventListener("keydown", onKeyDown);

  await loadItems();
  if (!disposed) focusScanner();

  return () => {
    disposed = true;
    clearTimeout(searchTimer);
    stopCamera();
    window.removeEventListener("pagehide", stopCamera);
    document.removeEventListener("keydown", onKeyDown);
  };
}
