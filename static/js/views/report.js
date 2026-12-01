import { apiFetch, downloadFile } from "../api.js";
import { confirmModal, esc, fmtDate, fmtDateTime, fmtNum, icons, openModal, renderRegBadges, renderSkeleton, toast } from "../ui.js";

const STATUS_STYLE = {
  esit: { label: "Eşit", cls: "badge-ok" },
  tolerans: { label: "Tolerans", cls: "badge-warn" },
  eksik: { label: "Eksik", cls: "badge-error" },
  fazla: { label: "Fazla", cls: "badge-warn" },
  sayilmadi: { label: "Sayılmadı", cls: "badge-orange" },
  stokta_yok: { label: "Stokta yok", cls: "badge-purple" },
};

const SKT_STYLE = {
  "Geçmiş": "badge-error",
  "Yakın": "badge-warn",
  "Normal": "badge-ok",
  "SKT yok": "badge-neutral",
};

const ZONE_STATUS_LABEL = {
  bekliyor: "Bekliyor",
  sayiliyor: "Sayılıyor",
  tamamlandi: "Tamamlandı",
};

export async function render(container, ctx) {
  ctx.setTitle("Raporlar & Karşılaştırma");
  container.innerHTML = renderSkeleton("dashboard");

  let sessions = [];
  try {
    const res = await apiFetch("/api/sessions");
    sessions = res.sessions || [];
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
    return;
  }

  if (!sessions.length) {
    container.innerHTML = `<div class="card empty-state">Henüz raporlanacak bir sayım oturumu bulunmuyor.</div>`;
    return;
  }

  const reportPharmacies = [];
  const seenPh = new Set();
  for (const s of sessions) {
    if (s.pharmacy_id && !seenPh.has(s.pharmacy_id)) {
      seenPh.add(s.pharmacy_id);
      reportPharmacies.push({ id: s.pharmacy_id, name: s.pharmacy_name, district: s.pharmacy_district });
    }
  }
  let pharmacyFilter = ctx.activePharmacyId && seenPh.has(ctx.activePharmacyId) ? String(ctx.activePharmacyId) : "";
  const filteredSessions = () => (
    pharmacyFilter ? sessions.filter((s) => String(s.pharmacy_id || "") === pharmacyFilter) : sessions
  );

  let sid = ctx.activeSessionId;
  const initList = filteredSessions();
  if (!initList.some((s) => s.id === sid)) {
    sid = initList[0].id;
    ctx.setActiveSessionId(sid);
  }

  let tab = "all"; // all | diff | lots | expiry_analysis | expiry_actions | trend | operations | recount
  let statusFilter = "";
  let kindFilter = "";
  let specialFilter = "";
  let search = "";
  let sort = "name";
  let offset = 0;
  const limit = 100;

  let repData = null;
  let lotsData = null;
  let expiryAnalysisData = null;
  let onlyMultiLot = false;
  let expiryActionsData = null;
  let expiryDays = ctx.config?.expiry_warn_days || 90;
  let trendData = null;
  let trendPrevId = "";
  let operationsData = null;
  let blindData = null;
  let blindOnlyConflict = false;
  let recountData = null;

  function fmtTL(val) {
    if (val === null || val === undefined || val === "") return "—";
    const n = Number(val);
    if (Number.isNaN(n)) return "—";
    return `${n.toLocaleString("tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ₺`;
  }

  async function fetchReport() {
    if (tab === "lots") {
      lotsData = await apiFetch(`/api/sessions/${sid}/report/lots`);
      if (!repData || repData.session.id !== sid) {
        repData = await apiFetch(`/api/sessions/${sid}/report?limit=1`);
      }
    } else if (tab === "expiry_analysis") {
      const qs = onlyMultiLot ? "?only_multi_lot=1" : "";
      const [ea, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/report/expiry-analysis${qs}`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      expiryAnalysisData = ea;
      repData = baseRep;
    } else if (tab === "expiry_actions") {
      const [ea, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/report/expiry-actions?days=${expiryDays}`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      expiryActionsData = ea;
      repData = baseRep;
    } else if (tab === "operations") {
      const [op, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/report/operations`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      operationsData = op;
      repData = baseRep;
    } else if (tab === "trend") {
      const qs = trendPrevId ? `?prev_session_id=${encodeURIComponent(trendPrevId)}` : "";
      const [tr, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/report/trend${qs}`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      trendData = tr;
      if (tr.previous_session?.id) trendPrevId = String(tr.previous_session.id);
      repData = baseRep;
    } else if (tab === "blind") {
      const qs = blindOnlyConflict ? "?only_conflict=1" : "";
      const [bl, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/blind-comparison${qs}`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      blindData = bl;
      repData = baseRep;
    } else if (tab === "recount") {
      const [rc, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/recount-tasks`),
        (!repData || repData.session.id !== sid)
          ? apiFetch(`/api/sessions/${sid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      recountData = rc;
      repData = { ...baseRep, recount_summary: rc.summary };
    } else {
      const qs = new URLSearchParams({
        limit: String(limit),
        offset: String(offset),
        sort,
      });
      if (tab === "diff") qs.set("only_diff", "1");
      if (statusFilter) qs.set("status", statusFilter);
      if (kindFilter) qs.set("kind", kindFilter);
      if (specialFilter === "special") qs.set("special", "1");
      else if (specialFilter === "cold_chain") qs.set("cold_chain", "1");
      else if (specialFilter) qs.set("reg_type", specialFilter);
      if (search.trim()) qs.set("q", search.trim());
      repData = await apiFetch(`/api/sessions/${sid}/report?${qs.toString()}`);
    }
    draw();
  }

  async function openLinkStockModal() {
    let imports = [];
    try {
      const res = await apiFetch("/api/stock/imports");
      imports = res.imports || [];
    } catch (e) {
      toast(e.message, "error");
      return;
    }

    const sessMeta = sessions.find((s) => s.id === sid) || {};
    const curStockId = repData?.session?.stock_import_id ?? sessMeta.stock_import_id ?? "";
    const phId = repData?.session?.pharmacy?.id ?? sessMeta.pharmacy_id ?? null;
    const sorted = [...imports].sort((a, b) => {
      const am = phId && a.pharmacy_id === phId ? 1 : 0;
      const bm = phId && b.pharmacy_id === phId ? 1 : 0;
      if (am !== bm) return bm - am;
      return b.id - a.id;
    });

    openModal({
      title: "Oturuma Stok Listesi Bağla / Değiştir",
      body: `
        <p class="soft" style="margin:0;font-size:13px;">
          Sayım tamamlandıktan sonra dahi eczane programından aldığınız stok listesini bu oturuma bağlayarak anında fark karşılaştırması yapabilirsiniz.
        </p>
        <div class="field">
          <label for="rep-stock-pick">Kayıtlı Stok Listesi</label>
          <select id="rep-stock-pick">
            <option value="">— Stok bağlantısı yok (serbest sayım) —</option>
            ${sorted.map((im) => {
              const isMatch = phId && im.pharmacy_id === phId;
              const phLbl = im.pharmacy_name ? ` [${im.pharmacy_name}]` : "";
              return `<option value="${im.id}" ${Number(curStockId) === im.id ? "selected" : ""}>${isMatch ? "★ " : ""}${esc(im.name)}${esc(phLbl)} (${fmtNum(im.products)} ürün / ${fmtNum(im.total_qty)} adet)</option>`;
            }).join("")}
          </select>
        </div>
        <div style="display:flex;justify-content:flex-end;">
          <button id="rep-goto-stock-upload" type="button" class="btn btn-sm btn-outline">${icons.upload} Yeni Stok Excel'i Yüklemeye Git</button>
        </div>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Kaydet & Karşılaştır",
          className: "btn-primary",
          onClick: async (root, close) => {
            const val = root.querySelector("#rep-stock-pick").value;
            const nextId = val ? Number(val) : null;
            try {
              await apiFetch(`/api/sessions/${sid}`, {
                method: "PATCH",
                body: { stock_import_id: nextId },
              });
              const chosen = imports.find((x) => x.id === nextId);
              if (sessMeta) {
                sessMeta.stock_import_id = nextId;
                sessMeta.stock_name = chosen ? chosen.name : null;
              }
              close();
              toast(nextId ? "Stok listesi oturuma bağlandı ve karşılaştırma güncellendi" : "Stok bağlantısı kaldırıldı", "ok");
              repData = null;
              await fetchReport();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
      onMount: (root, close) => {
        const goBtn = root.querySelector("#rep-goto-stock-upload");
        if (goBtn) {
          goBtn.onclick = () => {
            close();
            ctx.navigate("stock");
          };
        }
      },
    });
  }

  function openGenerateRecountModal() {
    if (repData?.session?.status === "kapali") {
      toast("Kapalı oturumda kontrol listesi oluşturulamaz", "error");
      return;
    }
    const counts = repData?.summary?.status_counts || {};
    openModal({
      title: "Farklı Çıkanları Yeniden Sayım (Kontrol) Listesine Gönder",
      body: `
        <p class="soft" style="margin:0;font-size:13px;">
          Seçtiğiniz fark durumlarındaki ürünler sayımcıların ekranında <strong>Kontrol Listesi</strong> olarak açılır ve ürünün daha önce hangi rafta okutulduğu ipucu olarak gösterilir.
        </p>
        <div class="field">
          <label>Kontrol Listesine Eklenecek Durumlar</label>
          <div style="display:flex;flex-direction:column;gap:8px;margin-top:4px;">
            <label class="check-row"><input type="checkbox" class="rc-st-chk" value="eksik" checked> <span><strong>Eksik</strong> çıkan ürünler (${fmtNum(counts.eksik || 0)})</span></label>
            <label class="check-row"><input type="checkbox" class="rc-st-chk" value="fazla" checked> <span><strong>Fazla</strong> çıkan ürünler (${fmtNum(counts.fazla || 0)})</span></label>
            <label class="check-row"><input type="checkbox" class="rc-st-chk" value="sayilmadi" checked> <span>Hiç okutulmayan / <strong>Sayılmadı</strong> (${fmtNum(counts.sayilmadi || 0)})</span></label>
            <label class="check-row"><input type="checkbox" class="rc-st-chk" value="stokta_yok"> <span><strong>Stokta Yok</strong> görünenler (${fmtNum(counts.stokta_yok || 0)})</span></label>
          </div>
        </div>
        <div class="field">
          <label for="rc-gen-note">Ekip İçin Kontrol Notu (İsteğe Bağlı)</label>
          <input id="rc-gen-note" type="text" maxlength="200" placeholder="ör. Arka depoyu ve kasa altını da kontrol edin">
        </div>
        <label class="check-row">
          <input id="rc-reset-done" type="checkbox">
          <span>Daha önce kontrol edildi işaretlenenleri de yeniden aç</span>
        </label>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Kontrol Listesi Oluştur",
          className: "btn-primary",
          onClick: async (root, close) => {
            const statuses = Array.from(root.querySelectorAll(".rc-st-chk:checked")).map((c) => c.value);
            if (!statuses.length) {
              toast("En az bir fark durumu seçmelisiniz", "error");
              return;
            }
            const note = root.querySelector("#rc-gen-note").value.trim();
            const reset_checked = root.querySelector("#rc-reset-done").checked;
            try {
              const res = await apiFetch(`/api/sessions/${sid}/recount-tasks`, {
                method: "POST",
                body: { statuses, note, reset_checked },
              });
              close();
              toast(`${res.added_or_updated} ürün kontrol listesine gönderildi`, "ok");
              tab = "recount";
              await fetchReport();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  async function openProductDetailModal(productKey) {
    openModal({
      title: `Ürün Okutma Detayı — ${productKey}`,
      size: "lg",
      body: `<div id="prod-det-slot"><p class="muted">Okutma detayları yükleniyor...</p></div>`,
      actions: [
        {
          label: "Kontrol Listesine Ekle",
          className: "btn-outline",
          onClick: async (_, close) => {
            try {
              await apiFetch(`/api/sessions/${sid}/recount-tasks`, {
                method: "POST",
                body: { keys: [productKey], note: "Yönetici tarafından inceleme sonrası kontrole eklendi" },
              });
              toast("Ürün kontrol listesine eklendi", "ok");
              close();
              await fetchReport();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
        { label: "Kapat", className: "btn-primary", onClick: (_, close) => close() },
      ],
      onMount: async (root) => {
        const slot = root.querySelector("#prod-det-slot");
        let changed = false;

        async function loadDetail() {
          try {
            const d = await apiFetch(`/api/sessions/${sid}/report/product/${encodeURIComponent(productKey)}`);
            const p = d.product || {};
            const canEdit = d.session?.status !== "kapali";
            const stStyle = STATUS_STYLE[p.status] || { label: p.label, cls: "badge-neutral" };
            const byUser = d.by_user_area || [];
            const scans = d.scans || [];

            slot.innerHTML = `
              <div style="display:flex;flex-direction:column;gap:12px;">
                <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:10px;flex-wrap:wrap;">
                  <div>
                    <h4 style="margin:0 0 3px;font-size:16px;">${esc(p.name || "İsimsiz Ürün")}</h4>
                    <div class="mono soft" style="font-size:12.5px;">Barkod: ${esc(p.key)}${p.company ? ` · ${esc(p.company)}` : ""}</div>
                  </div>
                  <span class="badge ${stStyle.cls}">${esc(p.label)}</span>
                </div>

                <div class="grid-3">
                  <div class="kpi-card"><div class="kpi-label">Sistem Stoğu</div><div class="kpi-value">${p.stock === null ? "—" : fmtNum(p.stock)}</div></div>
                  <div class="kpi-card"><div class="kpi-label">Toplam Sayılan</div><div class="kpi-value" style="color:var(--primary);">${fmtNum(p.counted)}</div></div>
                  <div class="kpi-card">
                    <div class="kpi-label">Net Fark</div>
                    <div class="kpi-value" style="color:${p.diff < 0 ? "var(--error)" : p.diff > 0 ? "var(--warn)" : "var(--ok)"};">${p.diff > 0 ? "+" : ""}${fmtNum(p.diff)}</div>
                  </div>
                </div>

                <div>
                  <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Kim, Hangi Rafta Okuttu? (${byUser.length} grup)</div>
                  ${byUser.length ? `
                    <div class="table-wrap">
                      <table>
                        <thead><tr><th>Sayımcı</th><th>Raf / Bölge</th><th class="td-right">Okutma</th><th class="td-right">Toplam Adet</th><th>Son Okuma</th></tr></thead>
                        <tbody>
                          ${byUser.map((u) => `
                            <tr>
                              <td><strong>${esc(u.full_name || u.username)}</strong> <span class="soft">(@${esc(u.username)})</span></td>
                              <td><span class="badge badge-neutral">${esc(u.area)}</span></td>
                              <td class="td-right num">${fmtNum(u.scans)}</td>
                              <td class="td-right num"><strong>${fmtNum(u.units)}</strong></td>
                              <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(u.last_scan))}</td>
                            </tr>
                          `).join("")}
                        </tbody>
                      </table>
                    </div>
                  ` : `<div class="empty-state" style="padding:18px;">Bu ürün için hiç okutma kaydı bulunmuyor.</div>`}
                </div>

                ${scans.length ? `
                  <div>
                    <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Tekil Okutma Kayıtları (${scans.length})</div>
                    <div class="table-wrap" style="max-height:220px;overflow-y:auto;">
                      <table>
                        <thead>
                          <tr>
                            <th>Zaman</th>
                            <th>Sayımcı</th>
                            <th>Raf</th>
                            <th>Seri / LOT / SKT</th>
                            <th class="td-right">Adet</th>
                            ${canEdit ? `<th class="td-right">Düzelt / Sil</th>` : ""}
                          </tr>
                        </thead>
                        <tbody>
                          ${scans.map((sc) => `
                            <tr>
                              <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(sc.created_at))}</td>
                              <td>${esc(sc.full_name || sc.username)}</td>
                              <td>${esc(sc.area || "—")}</td>
                              <td style="font-size:12px;">
                                ${sc.serial ? `<span class="mono">${esc(sc.serial)}</span>` : ""}
                                ${sc.lot || sc.expiry ? `<span class="muted">${sc.serial ? " · " : ""}LOT:${esc(sc.lot || "—")} SKT:${esc(fmtDate(sc.expiry))}</span>` : (!sc.serial ? "—" : "")}
                              </td>
                              <td class="td-right num">
                                ${canEdit && sc.kind !== "ilac"
                                  ? `<input type="number" class="det-qty-in" data-id="${sc.id}" min="1" max="9999" value="${esc(sc.qty)}" style="width:70px;min-height:30px;padding:3px 6px;text-align:right;">`
                                  : `<strong>${fmtNum(sc.qty)}</strong>`}
                              </td>
                              ${canEdit ? `
                                <td class="td-actions">
                                  ${sc.kind !== "ilac" ? `<button type="button" class="btn btn-sm btn-outline det-save-qty" data-id="${sc.id}">Kaydet</button>` : ""}
                                  <button type="button" class="btn btn-sm btn-ghost det-del-scan" data-id="${sc.id}">Sil</button>
                                </td>
                              ` : ""}
                            </tr>
                          `).join("")}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ` : ""}
              </div>
            `;

            slot.querySelectorAll(".det-save-qty").forEach((btn) => {
              btn.onclick = async () => {
                const iid = Number(btn.dataset.id);
                const inp = slot.querySelector(`.det-qty-in[data-id="${iid}"]`);
                const val = Number(inp?.value || 0);
                if (!Number.isInteger(val) || val < 1) {
                  toast("Adet en az 1 tam sayı olmalıdır", "error");
                  return;
                }
                btn.disabled = true;
                try {
                  await apiFetch(`/api/sessions/${sid}/items/${iid}`, {
                    method: "PATCH",
                    body: { qty: val },
                  });
                  changed = true;
                  toast("Adet güncellendi", "ok");
                  await loadDetail();
                  fetchReport().catch(() => {});
                } catch (e) {
                  toast(e.message, "error");
                  btn.disabled = false;
                }
              };
            });

            slot.querySelectorAll(".det-del-scan").forEach((btn) => {
              btn.onclick = async () => {
                const iid = Number(btn.dataset.id);
                btn.disabled = true;
                try {
                  await apiFetch(`/api/sessions/${sid}/items/${iid}`, { method: "DELETE" });
                  changed = true;
                  toast("Okutma kaydı silindi", "ok");
                  await loadDetail();
                  fetchReport().catch(() => {});
                } catch (e) {
                  toast(e.message, "error");
                  btn.disabled = false;
                }
              };
            });
          } catch (e) {
            slot.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
          }
        }

        await loadDetail();
        if (changed) fetchReport().catch(() => {});
      },
    });
  }

  function draw() {
    const summary = repData?.summary || {};
    const counts = summary.status_counts || {};
    const rcSum = repData?.recount_summary || { total: 0, pending: 0, checked: 0 };
    const hasStock = repData?.session?.has_stock;
    const phInfo = repData?.session?.pharmacy || null;
    const visibleSessions = filteredSessions();

    container.innerHTML = `
      <div class="card">
        <div class="form-row">
          ${reportPharmacies.length ? `
            <div class="field" style="flex:1;min-width:170px;">
              <label for="rep-pharmacy">Eczane Filtresi</label>
              <select id="rep-pharmacy">
                <option value="">Tüm Eczaneler</option>
                ${reportPharmacies.map((p) => `<option value="${p.id}" ${String(p.id) === pharmacyFilter ? "selected" : ""}>${esc(p.name)}${p.district ? ` (${esc(p.district)})` : ""}</option>`).join("")}
              </select>
            </div>
          ` : ""}
          <div class="field" style="flex:2;">
            <label for="rep-session">Sayım Oturumu</label>
            <select id="rep-session">
              ${visibleSessions.map((s) => `<option value="${s.id}" ${s.id === sid ? "selected" : ""}>#${s.id} ${s.pharmacy_name ? `${esc(s.pharmacy_name)} — ` : ""}${esc(s.name)}${s.stock_name ? ` — ${esc(s.stock_name)}` : " (Stoksuz)"}</option>`).join("")}
            </select>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button id="rep-link-stock" type="button" class="btn btn-outline">${icons.stock} Stok Bağla / Değiştir</button>
            <button id="rep-refresh" type="button" class="btn btn-outline">${icons.refresh} Yenile</button>
            <button id="rep-sign-btn" type="button" class="btn btn-outline">${icons.edit} Dijital İmza</button>
            <button id="rep-print" type="button" class="btn btn-outline">${icons.print} Yazdır</button>
            <button id="rep-pdf" type="button" class="btn btn-outline">${icons.download} Resmi PDF Tutanak</button>
            <button id="rep-export" type="button" class="btn btn-primary">${icons.download} Excel Raporu İndir</button>
          </div>
        </div>
        ${!hasStock ? `
          <div class="alert alert-info" style="margin-top:12px;">
            <span>Bu oturuma henüz stok listesi bağlı değil. Eczane stoğunu sayımdan sonra da yükleyip buraya bağlayarak fark analizi yapabilirsiniz.</span>
            <button id="rep-banner-link-stock" type="button" class="btn btn-sm btn-primary">Stok Listesi Bağla</button>
          </div>
        ` : ""}
        ${phInfo ? `
          <div class="soft" style="margin-top:10px;font-size:12.5px;">
            Eczane: <strong>${esc(phInfo.name)}</strong> (${esc(phInfo.district)}) ·
            Eczacı: <strong>${esc(phInfo.pharmacist_name)}</strong> ·
            Tel: <strong class="num">${esc(phInfo.phone)}</strong>
            ${phInfo.gln ? ` · GLN: <span class="mono">${esc(phInfo.gln)}</span>` : ""}
          </div>
        ` : ""}
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px;padding-top:10px;border-top:1px solid var(--border);">
          <span class="soft" style="font-size:12.5px;font-weight:600;">Saha Kontrol &amp; İTS:</span>
          <button id="rep-gen-recount" type="button" class="btn btn-sm btn-outline">Farklıları Kontrole Gönder</button>
          <button id="rep-its-txt" type="button" class="btn btn-sm btn-outline">${icons.download} İTS Karekod (.txt)</button>
          <button id="rep-its-csv" type="button" class="btn btn-sm btn-outline">${icons.download} İTS Karekod (.csv)</button>
          <button id="rep-stock-xlsx" type="button" class="btn btn-sm btn-outline">${icons.download} Eczane Stok (.xlsx)</button>
          <button id="rep-stock-csv" type="button" class="btn btn-sm btn-outline">${icons.download} Eczane Stok (.csv)</button>
          <button id="rep-open-its-reconcile" type="button" class="btn btn-sm btn-outline">${icons.its} İTS Mutabakatı</button>
          <button id="rep-open-its" type="button" class="btn btn-sm btn-primary">${icons.its} İTS Paneline Aktar</button>
        </div>
      </div>

      <div class="grid-4">
        <div class="kpi-card">
          <div class="kpi-label">Sayılma Oranı</div>
          <div class="kpi-value">${hasStock ? `%${fmtNum(summary.counted_pct)}` : "Stoksuz"}</div>
          <div class="kpi-sub">${hasStock ? `${summary.counted_of_stock} / ${summary.stock_products} ürün` : `${summary.products || 0} ürün sayıldı`}</div>
          ${hasStock ? `<div class="progress-track" style="margin-top:8px;"><div class="progress-fill" style="width:${Math.min(100, summary.counted_pct || 0)}%"></div></div>` : ""}
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Toplam Stok / Sayılan</div>
          <div class="kpi-value">${fmtNum(summary.stock_total)} / ${fmtNum(summary.counted_total)}</div>
          <div class="kpi-sub">
            Toplam adet karşılaştırması
          </div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Net Fark</div>
          <div class="kpi-value" style="color:${(summary.diff_total || 0) < 0 ? "var(--error)" : (summary.diff_total || 0) > 0 ? "var(--warn)" : "var(--ok)"};">
            ${(summary.diff_total || 0) > 0 ? "+" : ""}${fmtNum(summary.diff_total)}
          </div>
          <div class="kpi-sub">
            Tolerans: ±${fmtNum(repData?.tolerance?.qty)} adet / %${fmtNum(repData?.tolerance?.pct)}
          </div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Fark Özeti</div>
          <div class="pills" style="margin-top:4px;">
            <span class="badge badge-error">Eksik: ${counts.eksik || 0}</span>
            <span class="badge badge-warn">Fazla: ${counts.fazla || 0}</span>
            <span class="badge badge-orange">Sayılmadı: ${counts.sayilmadi || 0}</span>
            <span class="badge badge-purple">Stokta yok: ${counts.stokta_yok || 0}</span>
          </div>
        </div>
      </div>

      <div class="card">
        ${summary.special_diff_products > 0 ? `
          <div class="alert alert-error" style="margin-bottom:14px;">
            <span>
              <strong>Mevzuat Uyarısı:</strong> Kontrole tabi / renkli reçeteli veya soğuk zincir ürünlerin <strong>${fmtNum(summary.special_diff_products)}</strong> kaleminde sayım farkı tespit edildi${summary.cold_chain_diff_products ? ` (Soğuk zincir farkı: <strong>${fmtNum(summary.cold_chain_diff_products)}</strong>)` : ""}.
            </span>
            <button id="rep-jump-special-diff" type="button" class="btn btn-sm btn-danger">Kritik Farkları Göster</button>
          </div>
        ` : ""}
        <div class="tabs">
          <button type="button" class="tab ${tab === "all" ? "active" : ""}" data-tab="all">Karşılaştırma</button>
          <button type="button" class="tab ${tab === "diff" ? "active" : ""}" data-tab="diff">Farklılar</button>
          ${repData?.session?.blind_mode ? `<button type="button" class="tab ${tab === "blind" ? "active" : ""}" data-tab="blind">Çift Kör Mutabakat${summary.blind_conflicts ? ` (${summary.blind_conflicts})` : ""}</button>` : ""}
          <button type="button" class="tab ${tab === "lots" ? "active" : ""}" data-tab="lots">İlaç LOT &amp; SKT</button>
          <button type="button" class="tab ${tab === "expiry_analysis" ? "active" : ""}" data-tab="expiry_analysis">Miat Takvimi &amp; FEFO</button>
          <button type="button" class="tab ${tab === "expiry_actions" ? "active" : ""}" data-tab="expiry_actions">İmha &amp; İade Listesi</button>
          <button type="button" class="tab ${tab === "trend" ? "active" : ""}" data-tab="trend">Dönemsel Trend</button>
          <button type="button" class="tab ${tab === "operations" ? "active" : ""}" data-tab="operations">Operasyon &amp; Veri Kalitesi</button>
          <button type="button" class="tab ${tab === "recount" ? "active" : ""}" data-tab="recount">Kontrol Listesi${rcSum.total ? ` (${rcSum.checked}/${rcSum.total})` : ""}</button>
        </div>

        ${tab === "lots"
          ? renderLotsBody()
          : tab === "expiry_analysis"
          ? renderExpiryAnalysisBody()
          : tab === "expiry_actions"
          ? renderExpiryActionsBody()
          : tab === "trend"
          ? renderTrendBody()
          : tab === "operations"
          ? renderOperationsBody()
          : tab === "blind"
          ? renderBlindBody()
          : tab === "recount"
          ? renderRecountBody()
          : renderComparisonBody()}
      </div>
    `;

    const repPhSel = container.querySelector("#rep-pharmacy");
    if (repPhSel) {
      repPhSel.onchange = (e) => {
        pharmacyFilter = e.target.value;
        ctx.setActivePharmacyId(pharmacyFilter ? Number(pharmacyFilter) : null);
        const list = filteredSessions();
        if (!list.some((s) => s.id === sid)) {
          sid = list[0].id;
          ctx.setActiveSessionId(sid);
        }
        offset = 0;
        fetchReport().catch((err) => toast(err.message, "error"));
      };
    }

    container.querySelector("#rep-session").onchange = (e) => {
      sid = Number(e.target.value);
      ctx.setActiveSessionId(sid);
      trendPrevId = "";
      offset = 0;
      fetchReport().catch((err) => toast(err.message, "error"));
    };
    const jumpSpecialBtn = container.querySelector("#rep-jump-special-diff");
    if (jumpSpecialBtn) {
      jumpSpecialBtn.onclick = () => {
        tab = "diff";
        specialFilter = "special";
        statusFilter = "";
        offset = 0;
        fetchReport().catch((e) => toast(e.message, "error"));
      };
    }
    container.querySelector("#rep-link-stock").onclick = openLinkStockModal;
    const bannerLinkBtn = container.querySelector("#rep-banner-link-stock");
    if (bannerLinkBtn) bannerLinkBtn.onclick = openLinkStockModal;
    container.querySelector("#rep-gen-recount").onclick = openGenerateRecountModal;
    container.querySelector("#rep-refresh").onclick = () => fetchReport().catch((e) => toast(e.message, "error"));
    container.querySelector("#rep-sign-btn").onclick = () => openSignatureModal();
    container.querySelector("#rep-print").onclick = () => printReport();
    container.querySelector("#rep-pdf").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export-pdf`, `sayim_tutanagi_${sid}.pdf`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-export").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export`, `sayim_raporu_${sid}.xlsx`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-its-txt").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export-its?format=txt`, `its_karekodlar_${sid}.txt`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-its-csv").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export-its?format=csv`, `its_karekodlar_${sid}.csv`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-stock-xlsx").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export-stock?format=xlsx`, `eczane_stok_aktarim_${sid}.xlsx`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-stock-csv").onclick = () => {
      downloadFile(`/api/sessions/${sid}/report/export-stock?format=csv`, `eczane_stok_aktarim_${sid}.csv`)
        .catch((e) => toast(e.message, "error"));
    };
    container.querySelector("#rep-open-its-reconcile").onclick = () => {
      try { sessionStorage.setItem("sayim_its_open_module", "reconcile"); } catch { /* ignore */ }
      ctx.setPendingItsSessionId(sid);
      ctx.navigate("its");
    };
    container.querySelector("#rep-open-its").onclick = () => {
      ctx.setPendingItsSessionId(sid);
      ctx.navigate("its");
    };

    container.querySelectorAll(".tab").forEach((t) => {
      t.onclick = () => {
        tab = t.dataset.tab;
        if (tab === "diff" && sort === "name") sort = "diff";
        statusFilter = "";
        offset = 0;
        fetchReport().catch((e) => toast(e.message, "error"));
      };
    });

    if (tab === "expiry_analysis") {
      const multiChk = container.querySelector("#ea-multi-lot-chk");
      if (multiChk) {
        multiChk.onchange = () => {
          onlyMultiLot = multiChk.checked;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      const dlAnalysis = container.querySelector("#ea-analysis-xlsx");
      if (dlAnalysis) {
        dlAnalysis.onclick = () => {
          const qs = onlyMultiLot ? "?only_multi_lot=1" : "";
          downloadFile(
            `/api/sessions/${sid}/report/export-expiry-analysis${qs}`,
            `miat_takvimi_fefo_${sid}.xlsx`,
          ).catch((e) => toast(e.message, "error"));
        };
      }
      container.querySelectorAll(".fefo-prod-detail").forEach((el) => {
        el.onclick = (ev) => {
          ev.preventDefault();
          openProductDetailModal(el.dataset.key);
        };
      });
    } else if (tab === "operations") {
      const dlOp = container.querySelector("#op-dl-xlsx");
      if (dlOp) {
        dlOp.onclick = () => {
          downloadFile(
            `/api/sessions/${sid}/report/export-operations`,
            `operasyon_veri_kalitesi_${sid}.xlsx`,
          ).catch((e) => toast(e.message, "error"));
        };
      }
      container.querySelectorAll(".op-prod-detail").forEach((el) => {
        el.onclick = (ev) => {
          ev.preventDefault();
          openProductDetailModal(el.dataset.key);
        };
      });
    } else if (tab === "expiry_actions") {
      const daysSel = container.querySelector("#ea-days");
      if (daysSel) {
        daysSel.onchange = () => {
          expiryDays = Number(daysSel.value) || 90;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      const dlXlsx = container.querySelector("#ea-dl-xlsx");
      if (dlXlsx) {
        dlXlsx.onclick = () => {
          downloadFile(
            `/api/sessions/${sid}/report/export-expiry-actions?days=${expiryDays}&format=xlsx`,
            `imha_ve_iade_${sid}.xlsx`,
          ).catch((e) => toast(e.message, "error"));
        };
      }
      const dlExpTxt = container.querySelector("#ea-dl-exp-txt");
      if (dlExpTxt) {
        dlExpTxt.onclick = () => {
          downloadFile(
            `/api/sessions/${sid}/report/export-expiry-actions?days=${expiryDays}&format=txt&bucket=expired`,
            `imha_karekodlar_${sid}.txt`,
          ).catch((e) => toast(e.message, "error"));
        };
      }
      const sendItsReturn = container.querySelector("#ea-send-its-return");
      if (sendItsReturn) {
        sendItsReturn.onclick = () => {
          const nearCodes = expiryActionsData?.serials?.near || [];
          const expCodes = expiryActionsData?.serials?.expired || [];
          const codes = nearCodes.length ? nearCodes : expCodes;
          if (!codes.length) {
            toast("Aktarılacak karekod bulunamadı", "warn");
            return;
          }
          try {
            sessionStorage.setItem("sayim_its_open_module", "return");
            sessionStorage.setItem("sayim_its_prefill_codes", JSON.stringify(codes));
          } catch { /* ignore */ }
          ctx.navigate("its");
        };
      }
    } else if (tab === "trend") {
      const prevSel = container.querySelector("#tr-prev-session");
      if (prevSel) {
        prevSel.onchange = () => {
          trendPrevId = prevSel.value;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      container.querySelectorAll(".tr-prod-detail").forEach((el) => {
        el.onclick = (ev) => {
          ev.preventDefault();
          openProductDetailModal(el.dataset.key);
        };
      });
    } else if (tab === "blind") {
      const onlyConfChk = container.querySelector("#bl-only-conflict");
      if (onlyConfChk) {
        onlyConfChk.onchange = () => {
          blindOnlyConflict = onlyConfChk.checked;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      container.querySelectorAll(".bl-quick-pick").forEach((btn) => {
        btn.onclick = async () => {
          btn.disabled = true;
          try {
            await apiFetch(`/api/sessions/${sid}/blind-resolve`, {
              method: "POST",
              body: {
                key: btn.dataset.key,
                resolved_qty: Number(btn.dataset.qty),
                note: btn.dataset.note || "",
              },
            });
            toast("Hakem onayı kaydedildi", "ok");
            repData = null;
            await fetchReport();
          } catch (e) {
            toast(e.message, "error");
            btn.disabled = false;
          }
        };
      });
      container.querySelectorAll(".bl-custom-btn").forEach((btn) => {
        btn.onclick = () => {
          const key = btn.dataset.key;
          const curQty = btn.dataset.qty ?? "";
          openModal({
            title: `Hakem Nihai Adet Onayı — ${key}`,
            body: `
              <div class="field">
                <label for="bl-res-qty">Onaylanan Nihai Adet *</label>
                <input id="bl-res-qty" type="number" min="0" max="100000" value="${esc(curQty)}" required>
              </div>
              <div class="field">
                <label for="bl-res-note">Hakem Notu (İsteğe Bağlı)</label>
                <input id="bl-res-note" type="text" maxlength="200" placeholder="ör. Raf yerinde 3. kez sayıldı">
              </div>
            `,
            actions: [
              { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
              {
                label: "Nihai Adedi Onayla",
                className: "btn-primary",
                onClick: async (root, close) => {
                  const val = root.querySelector("#bl-res-qty").value.trim();
                  const note = root.querySelector("#bl-res-note").value.trim();
                  try {
                    await apiFetch(`/api/sessions/${sid}/blind-resolve`, {
                      method: "POST",
                      body: { key, resolved_qty: Number(val), note },
                    });
                    close();
                    toast("Hakem onayı kaydedildi", "ok");
                    repData = null;
                    await fetchReport();
                  } catch (e) {
                    toast(e.message, "error");
                  }
                },
              },
            ],
          });
        };
      });
    } else if (tab === "recount") {
      const genBtn = container.querySelector("#rc-tab-gen");
      if (genBtn) genBtn.onclick = openGenerateRecountModal;
      const clrDoneBtn = container.querySelector("#rc-clear-done");
      if (clrDoneBtn) {
        clrDoneBtn.onclick = async () => {
          try {
            await apiFetch(`/api/sessions/${sid}/recount-tasks?only_checked=1`, { method: "DELETE" });
            toast("Kontrol edilen görevler listeden temizlendi", "ok");
            await fetchReport();
          } catch (e) {
            toast(e.message, "error");
          }
        };
      }
      const clrAllBtn = container.querySelector("#rc-clear-all");
      if (clrAllBtn) {
        clrAllBtn.onclick = async () => {
          const okClr = await confirmModal("Kontrol Listesini Temizle", "Bu oturumdaki tüm kontrol listesi görevlerini silmek istiyor musunuz?", "Temizle", true);
          if (!okClr) return;
          try {
            await apiFetch(`/api/sessions/${sid}/recount-tasks`, { method: "DELETE" });
            toast("Kontrol listesi temizlendi", "ok");
            await fetchReport();
          } catch (e) {
            toast(e.message, "error");
          }
        };
      }
      container.querySelectorAll(".rc-row-detail").forEach((b) => {
        b.onclick = () => openProductDetailModal(b.dataset.key);
      });
      container.querySelectorAll(".rc-row-toggle").forEach((b) => {
        b.onclick = async () => {
          const tid = Number(b.dataset.id);
          const nextSt = b.dataset.next;
          b.disabled = true;
          try {
            await apiFetch(`/api/sessions/${sid}/recount-tasks/${tid}`, {
              method: "PATCH",
              body: { status: nextSt },
            });
            await fetchReport();
          } catch (e) {
            toast(e.message, "error");
            b.disabled = false;
          }
        };
      });
    } else if (tab !== "lots") {
      container.querySelectorAll(".st-pill").forEach((p) => {
        p.onclick = () => {
          statusFilter = p.dataset.status;
          offset = 0;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      });
      const kindSel = container.querySelector("#rep-kind");
      kindSel.onchange = () => {
        kindFilter = kindSel.value;
        offset = 0;
        fetchReport().catch((e) => toast(e.message, "error"));
      };
      const specSel = container.querySelector("#rep-special");
      if (specSel) {
        specSel.onchange = () => {
          specialFilter = specSel.value;
          offset = 0;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      const sortSel = container.querySelector("#rep-sort");
      if (sortSel) {
        sortSel.onchange = () => {
          sort = sortSel.value;
          offset = 0;
          fetchReport().catch((e) => toast(e.message, "error"));
        };
      }
      const qInput = container.querySelector("#rep-q");
      qInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          search = qInput.value;
          offset = 0;
          fetchReport().catch((err) => toast(err.message, "error"));
        }
      });
      container.querySelector("#rep-q-btn").onclick = () => {
        search = qInput.value;
        offset = 0;
        fetchReport().catch((err) => toast(err.message, "error"));
      };
      const prev = container.querySelector("#rep-prev");
      const next = container.querySelector("#rep-next");
      if (prev) prev.onclick = () => { offset = Math.max(0, offset - limit); fetchReport(); };
      if (next) next.onclick = () => { offset += limit; fetchReport(); };
      container.querySelectorAll(".rep-prod-detail").forEach((el) => {
        el.onclick = (ev) => {
          ev.preventDefault();
          openProductDetailModal(el.dataset.key);
        };
      });
    }
  }

  function renderComparisonBody() {
    const rows = repData?.rows || [];
    const total = repData?.total || 0;
    const pills = tab === "all"
      ? [["", "Tümü"], ["eksik", "Eksik"], ["fazla", "Fazla"], ["sayilmadi", "Sayılmadı"], ["stokta_yok", "Stokta yok"], ["tolerans", "Tolerans"], ["esit", "Eşit"]]
      : [["", "Tüm Farklar"], ["eksik", "Eksik"], ["fazla", "Fazla"], ["sayilmadi", "Sayılmadı"], ["stokta_yok", "Stokta yok"]];

    return `
      <div style="display:flex;flex-direction:column;gap:10px;margin-bottom:12px;">
        <div class="pills">
          ${pills.map(([k, lbl]) => `<button type="button" class="pill st-pill ${statusFilter === k ? "active" : ""}" data-status="${k}">${esc(lbl)}</button>`).join("")}
        </div>
        <div class="form-row">
          <div class="field" style="flex:2;">
            <input id="rep-q" type="search" value="${esc(search)}" placeholder="Barkod veya ürün adı ara...">
          </div>
          <button id="rep-q-btn" type="button" class="btn btn-outline">Ara</button>
          <div class="field" style="flex:0 0 120px;">
            <select id="rep-kind">
              <option value="" ${kindFilter === "" ? "selected" : ""}>Tüm Türler</option>
              <option value="ilac" ${kindFilter === "ilac" ? "selected" : ""}>İlaç</option>
              <option value="urun" ${kindFilter === "urun" ? "selected" : ""}>Ürün</option>
            </select>
          </div>
          <div class="field" style="flex:0 0 175px;">
            <select id="rep-special" aria-label="Mevzuat ve soğuk zincir filtresi">
              <option value="" ${specialFilter === "" ? "selected" : ""}>Tüm Mevzuat</option>
              <option value="special" ${specialFilter === "special" ? "selected" : ""}>Özel Reçete &amp; Soğuk Zincir</option>
              <option value="cold_chain" ${specialFilter === "cold_chain" ? "selected" : ""}>❄ Sadece Soğuk Zincir</option>
              <option value="kirmizi" ${specialFilter === "kirmizi" ? "selected" : ""}>Kırmızı Reçete</option>
              <option value="yesil" ${specialFilter === "yesil" ? "selected" : ""}>Yeşil Reçete</option>
              <option value="mor" ${specialFilter === "mor" ? "selected" : ""}>Mor Reçete</option>
              <option value="turuncu" ${specialFilter === "turuncu" ? "selected" : ""}>Turuncu Reçete</option>
              <option value="kontrole_tabi" ${specialFilter === "kontrole_tabi" ? "selected" : ""}>Kontrole Tabi</option>
            </select>
          </div>
          <div class="field" style="flex:0 0 185px;">
            <select id="rep-sort" aria-label="Sıralama">
              <option value="name" ${sort === "name" ? "selected" : ""}>Ada Göre Sırala</option>
              <option value="diff" ${sort === "diff" ? "selected" : ""}>Fark Adedine Göre</option>
            </select>
          </div>
        </div>
      </div>

      ${rows.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Barkod</th>
                <th>Ürün Adı</th>
                <th>Grup</th>
                <th>Tür</th>
                <th class="td-right">Stok</th>
                <th class="td-right">Sayılan</th>
                <th class="td-right">Fark</th>
                <th>Durum</th>
                <th class="td-right">İncele</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((r) => {
                const st = STATUS_STYLE[r.status] || { label: r.label, cls: "badge-neutral" };
                return `
                  <tr>
                    <td class="mono">${esc(r.key)}</td>
                    <td>
                      <a href="#" class="rep-prod-detail" data-key="${esc(r.key)}" style="color:inherit;text-decoration:none;border-bottom:1px dashed var(--border-strong);">
                        <strong>${esc(r.name || "—")}</strong>
                      </a>
                      ${renderRegBadges(r.reg_type, r.cold_chain) ? `<div style="margin-top:3px;">${renderRegBadges(r.reg_type, r.cold_chain)}</div>` : ""}
                      ${r.company ? `<div class="soft" style="font-size:11.5px;">${esc(r.company)}</div>` : ""}
                    </td>
                    <td class="muted">${esc(r.group || "—")}</td>
                    <td>${r.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}</td>
                    <td class="td-right num">${r.stock === null ? "—" : fmtNum(r.stock)}</td>
                    <td class="td-right num"><strong>${fmtNum(r.counted)}</strong></td>
                    <td class="td-right num" style="font-weight:700;color:${r.diff < 0 ? "var(--error)" : r.diff > 0 ? "var(--warn)" : "var(--ok)"};">
                      ${r.diff > 0 ? "+" : ""}${fmtNum(r.diff)}
                    </td>
                    <td><span class="badge ${st.cls}">${esc(r.label)}</span></td>
                    <td class="td-actions">
                      <button type="button" class="btn btn-sm btn-outline rep-prod-detail" data-key="${esc(r.key)}">Detay</button>
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
        <div class="pager">
          <span>Toplam ${total} satır (${offset + 1}-${Math.min(offset + rows.length, total)})</span>
          <div style="display:flex;gap:6px;">
            <button id="rep-prev" type="button" class="btn btn-sm btn-outline" ${offset === 0 ? "disabled" : ""}>Önceki</button>
            <button id="rep-next" type="button" class="btn btn-sm btn-outline" ${offset + limit >= total ? "disabled" : ""}>Sonraki</button>
          </div>
        </div>
      ` : `<div class="empty-state">Seçilen filtrelere uygun kayıt bulunamadı.</div>`}
    `;
  }

  function renderLotsBody() {
    const sum = lotsData?.summary || {};
    const rows = lotsData?.rows || [];
    return `
      <div class="pills" style="margin-bottom:12px;">
        <span class="badge badge-error">SKT Geçmiş: ${fmtNum(sum.expired_units)} adet</span>
        <span class="badge badge-warn">SKT Yakın: ${fmtNum(sum.near_units)} adet</span>
        <span class="badge badge-ok">Normal: ${fmtNum(sum.normal_units)} adet</span>
        <span class="badge badge-neutral">SKT Yok: ${fmtNum(sum.no_expiry_units)} adet</span>
      </div>
      ${rows.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Barkod</th>
                <th>Ürün Adı</th>
                <th>LOT</th>
                <th>SKT</th>
                <th class="td-right">Adet</th>
                <th class="td-right">Kalan Gün</th>
                <th>SKT Durumu</th>
              </tr>
            </thead>
            <tbody>
              ${rows.map((r) => `
                <tr>
                  <td class="mono">${esc(r.key)}</td>
                  <td><strong>${esc(r.name || "—")}</strong></td>
                  <td class="mono">${esc(r.lot || "—")}</td>
                  <td class="num">${esc(fmtDate(r.expiry))}</td>
                  <td class="td-right num"><strong>${fmtNum(r.qty)}</strong></td>
                  <td class="td-right num">${r.days_left === null ? "—" : r.days_left}</td>
                  <td><span class="badge ${SKT_STYLE[r.skt_status] || "badge-neutral"}">${esc(r.skt_status)}</span></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : `<div class="empty-state">Bu oturumda LOT/SKT içeren okutma bulunmuyor.</div>`}
    `;
  }

  function renderExpiryAnalysisBody() {
    const sum = expiryAnalysisData?.summary || {};
    const buckets = expiryAnalysisData?.buckets || [];
    const monthly = expiryAnalysisData?.monthly || [];
    const fefo = expiryAnalysisData?.fefo_products || [];
    const hasAny = (sum.total_units || 0) > 0;

    const bucketColors = {
      expired: "var(--error)",
      d0_30: "var(--error)",
      d31_90: "var(--warn)",
      m3_6: "var(--warn)",
      m6_12: "var(--primary)",
      m12_plus: "var(--ok)",
      no_expiry: "var(--muted)",
    };

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
        <div class="pills">
          <span class="badge badge-primary">Toplam: ${fmtNum(sum.total_units || 0)} adet</span>
          <span class="badge badge-neutral">LOT Grubu: ${fmtNum(sum.total_lot_groups || 0)}</span>
          <span class="badge badge-warn">Çoklu LOT Ürün: ${fmtNum(sum.multi_lot_products || 0)}</span>
          ${sum.priced_units ? `<span class="badge badge-ok">Değer: ${esc(fmtTL(sum.total_value))}</span>` : ""}
        </div>
        <button id="ea-analysis-xlsx" type="button" class="btn btn-sm btn-outline" ${!hasAny ? "disabled" : ""}>${icons.download} Miat &amp; FEFO Excel</button>
      </div>

      ${!hasAny ? `<div class="empty-state">Bu oturumda SKT/LOT içeren ilaç okutması bulunmuyor.</div>` : `
        <div class="grid-2" style="margin-bottom:16px;">
          <div>
            <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:8px;">SKT Yaşlandırma Dağılımı</div>
            <div class="area-list">
              ${buckets.map((b) => `
                <div class="area-row">
                  <div class="area-head">
                    <strong>${esc(b.label)}</strong>
                    <span class="muted num">
                      <strong>${fmtNum(b.units)}</strong> ad. (%${fmtNum(b.pct)})
                      ${b.value > 0 ? ` · ${esc(fmtTL(b.value))}` : ""}
                    </span>
                  </div>
                  <div class="area-bar-track">
                    <div class="area-bar-fill" style="width:${Math.min(100, b.pct || 0)}%;background:${bucketColors[b.code] || "var(--primary)"};"></div>
                  </div>
                </div>
              `).join("")}
            </div>
          </div>

          <div>
            <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:8px;">Aylık Miat Takvimi (${monthly.length} ay)</div>
            ${monthly.length ? `
              <div class="table-wrap" style="max-height:290px;overflow-y:auto;">
                <table>
                  <thead>
                    <tr>
                      <th>Dönem</th>
                      <th class="td-right">Ürün</th>
                      <th class="td-right">LOT</th>
                      <th class="td-right">Adet</th>
                      <th class="td-right">Tutar</th>
                    </tr>
                  </thead>
                  <tbody>
                    ${monthly.map((m) => `
                      <tr>
                        <td>
                          <strong>${esc(m.label)}</strong>
                          ${m.is_expired ? ` <span class="badge badge-error" style="font-size:10.5px;">Geçmiş</span>` : ""}
                        </td>
                        <td class="td-right num">${fmtNum(m.product_count)}</td>
                        <td class="td-right num">${fmtNum(m.lot_count)}</td>
                        <td class="td-right num"><strong>${fmtNum(m.units)}</strong></td>
                        <td class="td-right num">${m.value > 0 ? esc(fmtTL(m.value)) : "—"}</td>
                      </tr>
                    `).join("")}
                  </tbody>
                </table>
              </div>
            ` : `<div class="empty-state" style="padding:18px;">Geçerli SKT içeren kayıt yok.</div>`}
          </div>
        </div>

        <div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px;">
            <div class="muted" style="font-size:12.5px;font-weight:600;">FEFO / Çoklu LOT Kırılımı (${fefo.length} ürün — önce çıkması gereken SKT en üstte)</div>
            <label class="check-row">
              <input id="ea-multi-lot-chk" type="checkbox" ${onlyMultiLot ? "checked" : ""}>
              <span>Yalnızca 2+ farklı LOT/SKT içeren ilaçları göster (${fmtNum(sum.multi_lot_products || 0)})</span>
            </label>
          </div>
          ${fefo.length ? `
            <div class="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Ürün / Barkod</th>
                    <th class="td-right">LOT Sayısı</th>
                    <th>FEFO Sırası (LOT · SKT · Adet · Raf)</th>
                    <th class="td-right">Toplam Adet</th>
                  </tr>
                </thead>
                <tbody>
                  ${fefo.map((p) => `
                    <tr>
                      <td>
                        <a href="#" class="fefo-prod-detail" data-key="${esc(p.key)}" style="color:inherit;text-decoration:none;border-bottom:1px dashed var(--border-strong);">
                          <strong>${esc(p.name || p.key)}</strong>
                        </a>
                        ${renderRegBadges(p.reg_type, p.cold_chain)}
                        <div class="mono soft" style="font-size:12px;">${esc(p.key)}${p.company ? ` · ${esc(p.company)}` : ""}</div>
                      </td>
                      <td class="td-right num">
                        <span class="badge ${p.is_multi_lot ? "badge-warn" : "badge-neutral"}">${fmtNum(p.lot_count)} LOT</span>
                      </td>
                      <td>
                        <div style="display:flex;flex-direction:column;gap:4px;">
                          ${p.lots.map((l) => `
                            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12.5px;">
                              <span class="badge ${l.fefo_order === 1 ? "badge-primary" : "badge-neutral"}" style="min-width:24px;text-align:center;">#${l.fefo_order}</span>
                              <span class="mono">${esc(l.lot || "LOT yok")}</span>
                              <span class="num">SKT: <strong>${esc(fmtDate(l.expiry))}</strong></span>
                              <span class="badge ${SKT_STYLE[l.skt_status] || "badge-neutral"}">${esc(l.skt_status)}${l.days_left !== null ? ` (${l.days_left}g)` : ""}</span>
                              <span class="num"><strong>${fmtNum(l.qty)}</strong> ad.</span>
                              ${l.areas ? `<span class="soft">· ${esc(l.areas)}</span>` : ""}
                            </div>
                          `).join("")}
                        </div>
                      </td>
                      <td class="td-right num">
                        <strong>${fmtNum(p.total_qty)}</strong>
                        ${p.total_value !== null ? `<div class="soft" style="font-size:11.5px;">${esc(fmtTL(p.total_value))}</div>` : ""}
                      </td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          ` : `<div class="empty-state">Seçilen filtreye uygun LOT/SKT kaydı bulunmuyor.</div>`}
        </div>
      `}
    `;
  }

  function renderOperationsBody() {
    const sum = operationsData?.summary || {};
    const users = operationsData?.users || [];
    const hourly = operationsData?.hourly || [];
    const gaps = operationsData?.catalog_gaps || [];
    const maxHourUnits = Math.max(...hourly.map((h) => h.units || 0), 1);

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
        <div class="pills">
          <span class="badge badge-primary">Aktif Sayımcı: ${fmtNum(sum.active_users || 0)}</span>
          <span class="badge badge-ok">Ort. Hız: ${fmtNum(sum.overall_rate_per_min || 0)} ad/dk</span>
          <span class="badge badge-neutral">Süre: ${fmtNum(sum.duration_minutes || 0)} dk</span>
          <span class="badge ${sum.deleted_scans ? "badge-warn" : "badge-neutral"}">İptal: ${fmtNum(sum.deleted_scans || 0)} okutma</span>
          <span class="badge ${sum.incomplete_catalog_count ? "badge-error" : "badge-ok"}">Eksik Katalog: ${fmtNum(sum.incomplete_catalog_count || 0)} ürün</span>
        </div>
        <button id="op-dl-xlsx" type="button" class="btn btn-sm btn-outline" ${!users.length && !gaps.length ? "disabled" : ""}>${icons.download} Operasyon &amp; Veri Kalitesi Excel</button>
      </div>

      <div style="margin-bottom:16px;">
        <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Sayımcı (Kullanıcı) Performans Raporu (${users.length} kullanıcı)</div>
        ${users.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Sayımcı</th>
                  <th class="td-right">Okutma</th>
                  <th class="td-right">Toplam Adet</th>
                  <th class="td-right">Farklı Ürün</th>
                  <th class="td-right">Süre (dk)</th>
                  <th class="td-right">Hız (ad/dk)</th>
                  <th class="td-right">İptal</th>
                  <th>Çalışılan Raflar</th>
                  <th>İlk / Son Okutma</th>
                </tr>
              </thead>
              <tbody>
                ${users.map((u) => `
                  <tr>
                    <td>
                      <strong>${esc(u.full_name || u.username)}</strong>
                      <div class="soft" style="font-size:11.5px;">@${esc(u.username)} · ${esc(u.role_label)}</div>
                    </td>
                    <td class="td-right num">${fmtNum(u.scans)}</td>
                    <td class="td-right num"><strong>${fmtNum(u.units)}</strong></td>
                    <td class="td-right num">${fmtNum(u.distinct_products)}</td>
                    <td class="td-right num">${fmtNum(u.active_minutes)}</td>
                    <td class="td-right num"><span class="badge badge-primary">${fmtNum(u.rate_per_min)}</span></td>
                    <td class="td-right num">
                      ${u.deleted_scans
                        ? `<span class="badge badge-warn">${fmtNum(u.deleted_scans)} (%${fmtNum(u.cancel_rate_pct)})</span>`
                        : `<span class="soft">0</span>`}
                    </td>
                    <td style="font-size:12px;">${esc(u.areas || "—")}</td>
                    <td class="soft num" style="font-size:11.5px;">
                      <div>${esc(fmtDateTime(u.first_scan))}</div>
                      <div>${esc(fmtDateTime(u.last_scan))}</div>
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="empty-state" style="padding:18px;">Bu oturumda henüz kullanıcı okutması bulunmuyor.</div>`}
      </div>

      <div style="margin-bottom:16px;">
        <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Saatlik Sayım Yoğunluğu (${hourly.length} saat dilimi)</div>
        ${hourly.length ? `
          <div class="area-list">
            ${hourly.map((h) => {
              const pct = Math.min(100, Math.round((100 * (h.units || 0)) / maxHourUnits));
              return `
                <div class="area-row">
                  <div class="area-head">
                    <strong class="num">${esc(h.label)}</strong>
                    <span class="muted num">
                      <strong>${fmtNum(h.units)}</strong> adet · ${fmtNum(h.scans)} okutma · ${fmtNum(h.active_users)} kişi
                    </span>
                  </div>
                  <div class="area-bar-track">
                    <div class="area-bar-fill" style="width:${pct}%;"></div>
                  </div>
                </div>
              `;
            }).join("")}
          </div>
        ` : `<div class="empty-state" style="padding:18px;">Saatlik yoğunluk verisi bulunmuyor.</div>`}
      </div>

      <div>
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:6px;">
          <div class="muted" style="font-size:12.5px;font-weight:600;">Eksik Katalog / Tanımsız Barkod Raporu (${gaps.length} ürün)</div>
          ${gaps.length ? `
            <div class="pills">
              ${sum.missing_catalog_count ? `<span class="badge badge-error">Katalogda Yok: ${fmtNum(sum.missing_catalog_count)}</span>` : ""}
              ${sum.missing_name_count ? `<span class="badge badge-warn">Ad Eksik: ${fmtNum(sum.missing_name_count)}</span>` : ""}
              ${sum.missing_company_count ? `<span class="badge badge-warn">Firma Eksik: ${fmtNum(sum.missing_company_count)}</span>` : ""}
              ${sum.missing_group_count ? `<span class="badge badge-neutral">Grup Eksik: ${fmtNum(sum.missing_group_count)}</span>` : ""}
              ${sum.missing_price_count ? `<span class="badge badge-neutral">Fiyat Eksik: ${fmtNum(sum.missing_price_count)}</span>` : ""}
            </div>
          ` : ""}
        </div>
        ${gaps.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Barkod</th>
                  <th>Ürün Adı</th>
                  <th>Tür</th>
                  <th class="td-right">Sayılan</th>
                  <th>Eksik Bilgiler</th>
                  <th>Raflar</th>
                </tr>
              </thead>
              <tbody>
                ${gaps.map((g) => `
                  <tr>
                    <td class="mono">${esc(g.key)}</td>
                    <td>
                      <a href="#" class="op-prod-detail" data-key="${esc(g.key)}" style="color:inherit;text-decoration:none;border-bottom:1px dashed var(--border-strong);">
                        <strong>${esc(g.name || "— İsimsiz —")}</strong>
                      </a>
                    </td>
                    <td>${g.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}</td>
                    <td class="td-right num"><strong>${fmtNum(g.counted)}</strong></td>
                    <td>
                      <div class="pills">
                        ${g.missing_fields.map((f) => `<span class="badge ${f === "Katalogda Yok" ? "badge-error" : "badge-warn"}">${esc(f)}</span>`).join("")}
                      </div>
                    </td>
                    <td style="font-size:12px;">${esc(g.areas || "—")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="alert alert-ok">Sayımda okutulan tüm ürünlerin katalog bilgileri eksiksiz görünüyor.</div>`}
      </div>
    `;
  }

  function renderExpiryActionsBody() {
    const sum = expiryActionsData?.summary || {};
    const companies = expiryActionsData?.by_company || [];
    const items = expiryActionsData?.items || [];
    const totalSerials = sum.total_serial_count || 0;

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <label for="ea-days" class="muted" style="font-size:12.5px;font-weight:600;">İade Uyarı Eşiği:</label>
          <select id="ea-days" style="width:auto;min-width:155px;">
            <option value="30" ${expiryDays === 30 ? "selected" : ""}>30 Gün ve Altı</option>
            <option value="60" ${expiryDays === 60 ? "selected" : ""}>60 Gün ve Altı</option>
            <option value="90" ${expiryDays === 90 ? "selected" : ""}>90 Gün ve Altı</option>
            <option value="180" ${expiryDays === 180 ? "selected" : ""}>180 Gün (6 Ay)</option>
            <option value="365" ${expiryDays === 365 ? "selected" : ""}>365 Gün (1 Yıl)</option>
          </select>
          <span class="badge badge-error">İmha (SKT Geçmiş): ${fmtNum(sum.expired_units || 0)} ad.</span>
          <span class="badge badge-warn">İade (≤${expiryDays} Gün): ${fmtNum(sum.near_units || 0)} ad.</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button id="ea-dl-xlsx" type="button" class="btn btn-sm btn-outline" ${!items.length ? "disabled" : ""}>${icons.download} İmha &amp; İade Excel</button>
          <button id="ea-dl-exp-txt" type="button" class="btn btn-sm btn-outline" ${!(sum.expired_serial_count) ? "disabled" : ""}>${icons.download} İmha Karekod (.txt)</button>
          <button id="ea-send-its-return" type="button" class="btn btn-sm btn-primary" ${!totalSerials ? "disabled" : ""}>${icons.its} İTS İade Paneline Aktar</button>
        </div>
      </div>

      ${companies.length ? `
        <div style="margin-bottom:14px;">
          <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Firma / Ruhsat Sahibi Bazlı Gruplama (${companies.length} firma)</div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Firma / Ruhsat Sahibi</th>
                  <th class="td-right">Kalem</th>
                  <th class="td-right">İmha (Geçmiş)</th>
                  <th class="td-right">İade (≤${expiryDays} Gün)</th>
                  <th class="td-right">Toplam Adet</th>
                </tr>
              </thead>
              <tbody>
                ${companies.map((c) => `
                  <tr>
                    <td><strong>${esc(c.company)}</strong></td>
                    <td class="td-right num">${fmtNum(c.item_count)}</td>
                    <td class="td-right num" style="color:${c.expired_units ? "var(--error)" : "inherit"};font-weight:${c.expired_units ? "700" : "400"};">${fmtNum(c.expired_units)}</td>
                    <td class="td-right num" style="color:${c.near_units ? "var(--warn)" : "inherit"};font-weight:${c.near_units ? "700" : "400"};">${fmtNum(c.near_units)}</td>
                    <td class="td-right num"><strong>${fmtNum(c.total_units)}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>

        <div>
          <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Aksiyon Kalemleri (${items.length})</div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Aksiyon</th>
                  <th>Firma</th>
                  <th>Ürün / Barkod</th>
                  <th>LOT / SKT</th>
                  <th class="td-right">Kalan Gün</th>
                  <th class="td-right">Adet</th>
                  <th>Raf</th>
                </tr>
              </thead>
              <tbody>
                ${items.map((it) => `
                  <tr>
                    <td>
                      <span class="badge ${it.action === "imha" ? "badge-error" : "badge-warn"}">
                        ${esc(it.action_label)}
                      </span>
                    </td>
                    <td>${esc(it.company)}</td>
                    <td>
                      <div><strong>${esc(it.name || "—")}</strong> ${renderRegBadges(it.reg_type, it.cold_chain)}</div>
                      <div class="mono soft" style="font-size:12px;">${esc(it.key)}</div>
                    </td>
                    <td style="font-size:12.5px;">
                      <div>LOT: <span class="mono">${esc(it.lot || "—")}</span></div>
                      <div class="num">SKT: <strong>${esc(fmtDate(it.expiry))}</strong></div>
                    </td>
                    <td class="td-right num" style="font-weight:700;color:${it.days_left < 0 ? "var(--error)" : "var(--warn)"};">${it.days_left}</td>
                    <td class="td-right num"><strong>${fmtNum(it.qty)}</strong></td>
                    <td style="font-size:12px;">${esc(it.areas || "—")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      ` : `<div class="empty-state">Seçilen ${expiryDays} günlük eşik içinde SKT'si geçmiş veya yaklaşan ilaç bulunmuyor.</div>`}
    `;
  }

  function renderTrendBody() {
    const candidates = trendData?.previous_candidates || [];
    const prevSess = trendData?.previous_session;
    const k = trendData?.kpis;
    const chronic = trendData?.chronic_missing || [];
    const changes = trendData?.changes || [];

    if (!candidates.length || !prevSess || !k) {
      return `<div class="empty-state">Dönemsel karşılaştırma yapabilmek için aynı eczaneye ait en az bir önceki sayım oturumu bulunmalıdır.</div>`;
    }

    const dUnits = k.delta_units || 0;

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:14px;">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <label for="tr-prev-session" class="muted" style="font-size:12.5px;font-weight:600;">Baz Alınan Önceki Sayım:</label>
          <select id="tr-prev-session" style="width:auto;min-width:260px;">
            ${candidates.map((c) => `<option value="${c.id}" ${c.id === prevSess.id ? "selected" : ""}>#${c.id} ${esc(c.name)} (${esc(c.created_at ? fmtDate(c.created_at) : "")} · ${fmtNum(c.units)} ad.)</option>`).join("")}
          </select>
        </div>
        <span class="soft" style="font-size:12.5px;">#${prevSess.id} → #${sid} dönemsel stok ve fire karşılaştırması</span>
      </div>

      <div class="grid-3" style="margin-bottom:14px;">
        <div class="kpi-card">
          <div class="kpi-label">Sayılan Adet Değişimi</div>
          <div class="kpi-value" style="color:${dUnits < 0 ? "var(--error)" : dUnits > 0 ? "var(--ok)" : "var(--text)"};">
            ${dUnits > 0 ? "+" : ""}${fmtNum(dUnits)}
          </div>
          <div class="kpi-sub">Önceki: <strong>${fmtNum(k.prev_counted_total)}</strong> → Yeni: <strong>${fmtNum(k.curr_counted_total)}</strong></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Farklı Kalem Değişimi</div>
          <div class="kpi-value" style="color:${k.delta_diff_products > 0 ? "var(--warn)" : "var(--ok)"};">
            ${k.delta_diff_products > 0 ? "+" : ""}${fmtNum(k.delta_diff_products)}
          </div>
          <div class="kpi-sub">Önceki fark: <strong>${fmtNum(k.prev_diff_products)}</strong> → Yeni: <strong>${fmtNum(k.curr_diff_products)}</strong></div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">Kronik Fire Kalemi</div>
          <div class="kpi-value" style="color:${k.chronic_missing_count ? "var(--error)" : "var(--ok)"};">
            ${fmtNum(k.chronic_missing_count)}
          </div>
          <div class="kpi-sub">Her iki sayımda da eksik çıkan ürün</div>
        </div>
      </div>

      ${chronic.length ? `
        <div style="margin-bottom:16px;">
          <div class="alert alert-error" style="margin-bottom:8px;">
            <span><strong>Kronik Fire Uyarısı:</strong> Aşağıdaki <strong>${chronic.length}</strong> ürün hem önceki sayımda hem bu sayımda sistem stoğuna göre eksik çıkmıştır.</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ürün / Barkod</th>
                  <th class="td-right">Önceki Fark</th>
                  <th class="td-right">Bu Sayım Farkı</th>
                  <th class="td-right">Toplam Kayıp Adet</th>
                </tr>
              </thead>
              <tbody>
                ${chronic.map((c) => `
                  <tr>
                    <td>
                      <a href="#" class="tr-prod-detail" data-key="${esc(c.key)}" style="color:inherit;text-decoration:none;border-bottom:1px dashed var(--border-strong);">
                        <strong>${esc(c.name || c.key)}</strong>
                      </a>
                      ${renderRegBadges(c.reg_type, c.cold_chain)}
                      <div class="mono soft" style="font-size:12px;">${esc(c.key)}</div>
                    </td>
                    <td class="td-right num" style="color:var(--error);">${fmtNum(c.prev_diff)}</td>
                    <td class="td-right num" style="color:var(--error);font-weight:700;">${fmtNum(c.curr_diff)}</td>
                    <td class="td-right num"><strong>${fmtNum(c.total_missing)}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      ` : ""}

      <div>
        <div class="muted" style="font-size:12.5px;font-weight:600;margin-bottom:6px;">Dönemsel Miktar ve Durum Değişimleri (${changes.length})</div>
        ${changes.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ürün / Barkod</th>
                  <th class="td-right">Önceki Sayılan</th>
                  <th class="td-right">Yeni Sayılan</th>
                  <th class="td-right">Değişim</th>
                  <th>Önceki → Yeni Durum</th>
                </tr>
              </thead>
              <tbody>
                ${changes.map((ch) => `
                  <tr>
                    <td>
                      <div><strong>${esc(ch.name || "—")}</strong> ${renderRegBadges(ch.reg_type, ch.cold_chain)}</div>
                      <div class="mono soft" style="font-size:12px;">${esc(ch.key)}</div>
                    </td>
                    <td class="td-right num">${fmtNum(ch.prev_counted)}</td>
                    <td class="td-right num"><strong>${fmtNum(ch.curr_counted)}</strong></td>
                    <td class="td-right num" style="font-weight:700;color:${ch.delta_qty < 0 ? "var(--error)" : ch.delta_qty > 0 ? "var(--ok)" : "inherit"};">
                      ${ch.delta_qty > 0 ? "+" : ""}${fmtNum(ch.delta_qty)}
                    </td>
                    <td style="font-size:12px;">${esc(ch.prev_status)} → <strong>${esc(ch.curr_status)}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="empty-state">İki sayım oturumu arasında miktar veya durum farkı bulunmuyor.</div>`}
      </div>
    `;
  }

  function renderBlindBody() {
    const sum = blindData?.summary || { total: 0, matched: 0, conflicts: 0, resolved: 0 };
    const items = blindData?.items || [];
    const canResolve = repData?.session?.status !== "kapali" || ctx.user?.role === "admin";

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:14px;">
        <div class="pills">
          <span class="badge badge-ok">Turlar Eşleşti: ${fmtNum(sum.matched)}</span>
          <span class="badge badge-error">Uyuşmazlık (Hakem Bekleyen): ${fmtNum(sum.conflicts)}</span>
          <span class="badge badge-primary">Hakem Onaylı: ${fmtNum(sum.resolved)}</span>
        </div>
        <label class="check-row">
          <input id="bl-only-conflict" type="checkbox" ${blindOnlyConflict ? "checked" : ""}>
          <span>Yalnızca uyuşmayan kalemleri göster</span>
        </label>
      </div>

      ${items.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ürün / Barkod</th>
                <th class="td-right">Sistem Stoğu</th>
                <th class="td-right">1. Tur</th>
                <th class="td-right">2. Tur</th>
                <th class="td-right">Tur Farkı</th>
                <th class="td-right">Nihai Sayılan</th>
                <th>Durum</th>
                ${canResolve ? `<th class="td-right">Hakem Onayı</th>` : ""}
              </tr>
            </thead>
            <tbody>
              ${items.map((it) => {
                const badgeCls = it.blind_status === "uyusmazlik"
                  ? "badge-error"
                  : it.blind_status === "onaylandi"
                  ? "badge-primary"
                  : "badge-ok";
                const badgeLbl = it.blind_status === "uyusmazlik"
                  ? "Uyuşmazlık"
                  : it.blind_status === "onaylandi"
                  ? "Hakem Onaylı"
                  : "Eşleşti";
                return `
                  <tr>
                    <td>
                      <div><strong>${esc(it.name || "—")}</strong> ${renderRegBadges(it.reg_type, it.cold_chain)}</div>
                      <div class="mono soft" style="font-size:12px;">${esc(it.key)}</div>
                      ${it.resolved_by ? `<div class="soft" style="font-size:11.5px;">Onaylayan: ${esc(it.resolved_by)}${it.note ? ` — "${esc(it.note)}"` : ""}</div>` : ""}
                    </td>
                    <td class="td-right num">${it.stock === null ? "—" : fmtNum(it.stock)}</td>
                    <td class="td-right num">
                      <strong>${fmtNum(it.pass1_qty)}</strong>
                      ${it.pass1_users ? `<div class="soft" style="font-size:11px;">${esc(it.pass1_users)}</div>` : ""}
                    </td>
                    <td class="td-right num">
                      <strong>${fmtNum(it.pass2_qty)}</strong>
                      ${it.pass2_users ? `<div class="soft" style="font-size:11px;">${esc(it.pass2_users)}</div>` : ""}
                    </td>
                    <td class="td-right num" style="font-weight:700;color:${it.pass_diff !== 0 ? "var(--error)" : "var(--ok)"};">
                      ${it.pass_diff > 0 ? "+" : ""}${fmtNum(it.pass_diff)}
                    </td>
                    <td class="td-right num"><strong>${fmtNum(it.final_counted)}</strong></td>
                    <td><span class="badge ${badgeCls}">${badgeLbl}</span></td>
                    ${canResolve ? `
                      <td class="td-actions">
                        <button type="button" class="btn btn-sm btn-outline bl-quick-pick" data-key="${esc(it.key)}" data-qty="${it.pass1_qty}" data-note="1. Tur kabul edildi">1. Tur (${fmtNum(it.pass1_qty)})</button>
                        <button type="button" class="btn btn-sm btn-outline bl-quick-pick" data-key="${esc(it.key)}" data-qty="${it.pass2_qty}" data-note="2. Tur kabul edildi">2. Tur (${fmtNum(it.pass2_qty)})</button>
                        <button type="button" class="btn btn-sm btn-primary bl-custom-btn" data-key="${esc(it.key)}" data-qty="${it.final_counted}">Hakem Adet</button>
                      </td>
                    ` : ""}
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      ` : `<div class="empty-state">Gösterilecek çift kör sayım kaydı bulunmuyor.</div>`}
    `;
  }

  async function openSignatureModal() {
    let sigState = null;
    try {
      sigState = await apiFetch(`/api/sessions/${sid}/signatures`);
    } catch (e) {
      toast(e.message, "error");
      return;
    }

    const ph = repData?.session?.pharmacy || null;
    let activeRole = "sorumlu";
    let hasStroke = false;

    openModal({
      title: `Dijital İmzalı Tutanak — Oturum #${sid}`,
      size: "lg",
      body: `<div id="sig-modal-slot"></div>`,
      actions: [
        { label: "Kapat", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Resmi PDF İndir",
          className: "btn-outline",
          onClick: () => {
            downloadFile(`/api/sessions/${sid}/report/export-pdf`, `sayim_tutanagi_${sid}.pdf`)
              .catch((e) => toast(e.message, "error"));
          },
        },
        {
          label: "İmzalı Tutanak Yazdır",
          className: "btn-primary",
          onClick: (_, close) => {
            close();
            printReport();
          },
        },
      ],
      onMount: (root) => {
        const slot = root.querySelector("#sig-modal-slot");

        const defaultNameFor = (rk) => {
          const existing = sigState.signatures?.[rk];
          if (existing?.signer_name) return existing.signer_name;
          if (rk === "eczaci") return ph?.pharmacist_name || "";
          if (rk === "sorumlu") return ctx.user?.full_name || ctx.user?.username || "";
          return "";
        };

        const renderSigModal = () => {
          const sigs = sigState.signatures || {};
          const curSig = sigs[activeRole] || null;
          const isClosed = sigState.session?.status === "kapali";
          slot.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:12px;">
              <div class="alert alert-info">
                <span>Belge Doğrulama Kodu (SHA-256): <strong class="mono">${esc(sigState.record_hash)}</strong></span>
                <span class="soft" style="font-size:12px;">İmzalar resmi A4/PDF tutanağa otomatik basılır</span>
              </div>

              ${isClosed ? `
                <div class="alert alert-warn">
                  <span>Bu sayım oturumu <strong>Kapalı</strong> durumdadır; resmi tutanak bütünlüğü gereği mevcut imzalar silinemez ve değiştirilemez.</span>
                </div>
              ` : ""}

              <div class="pills">
                ${Object.entries(sigState.roles || {}).map(([rk, lbl]) => {
                  const s = sigs[rk];
                  const mark = s ? (s.hash_valid ? "✓ " : "⚠ ") : "";
                  return `<button type="button" class="pill sig-role-pill ${activeRole === rk ? "active" : ""}" data-role="${rk}">${mark}${esc(lbl)}</button>`;
                }).join("")}
              </div>

              ${curSig ? `
                <div class="alert ${curSig.hash_valid ? "alert-ok" : "alert-warn"}">
                  <div>
                    <strong>${esc(curSig.signer_name)}</strong>${curSig.signer_title ? ` (${esc(curSig.signer_title)})` : ""} tarafından ${esc(fmtDateTime(curSig.signed_at))} tarihinde imzalandı.
                    ${!curSig.hash_valid ? `<div style="font-size:12px;">Not: İmzadan sonra sayım verisi değiştiği için yeniden imzalanması önerilir.</div>` : ""}
                  </div>
                  ${!isClosed ? `<button type="button" id="sig-delete-btn" class="btn btn-sm btn-outline">İmzayı Sil</button>` : ""}
                </div>
              ` : (isClosed ? `<div class="empty-state" style="padding:18px;">Bu rol için oturum kapatılmadan önce dijital imza eklenmemiş.</div>` : "")}

              ${!isClosed ? `
                <div class="form-row">
                  <div class="field" style="flex:1.4;">
                    <label for="sig-signer-name">İmzalayan Ad Soyad *</label>
                    <input id="sig-signer-name" type="text" value="${esc(defaultNameFor(activeRole))}" placeholder="ör. Ecz. Ayşe Yılmaz">
                  </div>
                  <div class="field" style="flex:1;">
                    <label for="sig-signer-title">Unvan / Not</label>
                    <input id="sig-signer-title" type="text" value="${esc(curSig?.signer_title || (activeRole === "eczaci" ? "Mesul Müdür" : activeRole === "sorumlu" ? "Sayım Sorumlusu" : "Denetçi"))}" placeholder="İsteğe bağlı">
                  </div>
                </div>

                <div class="field">
                  <div style="display:flex;justify-content:space-between;align-items:center;">
                    <label>Dokunmatik / Fare İmza Alanı *</label>
                    <button type="button" id="sig-clear-pad" class="btn btn-sm btn-ghost">Temizle</button>
                  </div>
                  <div class="sig-pad-wrap">
                    <canvas id="sig-canvas" class="sig-pad-canvas" width="680" height="160"></canvas>
                  </div>
                </div>

                <div style="display:flex;justify-content:flex-end;">
                  <button type="button" id="sig-save-btn" class="btn btn-primary">Bu Rol İçin İmzayı Kaydet</button>
                </div>
              ` : ""}
            </div>
          `;

          slot.querySelectorAll(".sig-role-pill").forEach((b) => {
            b.onclick = () => {
              activeRole = b.dataset.role;
              renderSigModal();
            };
          });

          if (isClosed) return;

          hasStroke = false;
          const canvas = slot.querySelector("#sig-canvas");
          const cctx = canvas.getContext("2d");
          cctx.lineWidth = 2.4;
          cctx.lineCap = "round";
          cctx.lineJoin = "round";
          cctx.strokeStyle = "#0f172a";

          let drawing = false;
          const posOf = (ev) => {
            const rect = canvas.getBoundingClientRect();
            const scaleX = canvas.width / (rect.width || 1);
            const scaleY = canvas.height / (rect.height || 1);
            return {
              x: (ev.clientX - rect.left) * scaleX,
              y: (ev.clientY - rect.top) * scaleY,
            };
          };

          canvas.addEventListener("pointerdown", (ev) => {
            ev.preventDefault();
            canvas.setPointerCapture(ev.pointerId);
            drawing = true;
            const p = posOf(ev);
            cctx.beginPath();
            cctx.moveTo(p.x, p.y);
          });
          canvas.addEventListener("pointermove", (ev) => {
            if (!drawing) return;
            ev.preventDefault();
            const p = posOf(ev);
            cctx.lineTo(p.x, p.y);
            cctx.stroke();
            hasStroke = true;
          });
          const stopDraw = () => { drawing = false; };
          canvas.addEventListener("pointerup", stopDraw);
          canvas.addEventListener("pointercancel", stopDraw);

          slot.querySelector("#sig-clear-pad").onclick = () => {
            cctx.clearRect(0, 0, canvas.width, canvas.height);
            hasStroke = false;
          };

          const delBtn = slot.querySelector("#sig-delete-btn");
          if (delBtn) {
            delBtn.onclick = async () => {
              try {
                await apiFetch(`/api/sessions/${sid}/signatures/${activeRole}`, { method: "DELETE" });
                sigState = await apiFetch(`/api/sessions/${sid}/signatures`);
                toast("İmza silindi", "ok");
                renderSigModal();
              } catch (e) {
                toast(e.message, "error");
              }
            };
          }

          slot.querySelector("#sig-save-btn").onclick = async () => {
            const signer_name = slot.querySelector("#sig-signer-name").value.trim();
            const signer_title = slot.querySelector("#sig-signer-title").value.trim();
            if (!signer_name) {
              toast("İmzalayan kişinin adını soyadını girin", "error");
              return;
            }
            if (!hasStroke) {
              toast("Lütfen beyaz imza alanına imzanızı çizin", "error");
              return;
            }
            const signature_data = canvas.toDataURL("image/png");
            try {
              await apiFetch(`/api/sessions/${sid}/signatures`, {
                method: "POST",
                body: { role_key: activeRole, signer_name, signer_title, signature_data },
              });
              sigState = await apiFetch(`/api/sessions/${sid}/signatures`);
              toast("Dijital imza kaydedildi", "ok");
              renderSigModal();
            } catch (e) {
              toast(e.message, "error");
            }
          };
        };

        renderSigModal();
      },
    });
  }

  function renderRecountBody() {
    const sum = recountData?.summary || { total: 0, pending: 0, checked: 0 };
    const tasks = recountData?.tasks || [];
    const canModify = repData?.session?.status !== "kapali";

    return `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px;">
        <div class="pills">
          <span class="badge badge-neutral">Toplam Görev: ${fmtNum(sum.total)}</span>
          <span class="badge badge-warn">Bekleyen: ${fmtNum(sum.pending)}</span>
          <span class="badge badge-ok">Kontrol Edilen: ${fmtNum(sum.checked)}</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          ${canModify ? `<button id="rc-tab-gen" type="button" class="btn btn-sm btn-primary">Farklılardan Liste Oluştur / Güncelle</button>` : ""}
          ${canModify && sum.checked ? `<button id="rc-clear-done" type="button" class="btn btn-sm btn-outline">Kontrol Edilenleri Temizle</button>` : ""}
          ${canModify && sum.total ? `<button id="rc-clear-all" type="button" class="btn btn-sm btn-ghost">Tümünü Sil</button>` : ""}
        </div>
      </div>
      ${tasks.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Ürün / Barkod</th>
                <th>Önceki Okutulan Raflar</th>
                <th class="td-right">Stok / Güncel Sayılan</th>
                <th>Kontrol Durumu &amp; Not</th>
                <th class="td-right">İşlem</th>
              </tr>
            </thead>
            <tbody>
              ${tasks.map((t) => {
                const done = t.status === "kontrol_edildi";
                const diffTxt = t.diff !== null && t.diff !== undefined
                  ? ` <span style="font-weight:700;color:${t.diff < 0 ? "var(--error)" : t.diff > 0 ? "var(--warn)" : "var(--ok)"};">(${t.diff > 0 ? "+" : ""}${fmtNum(t.diff)})</span>`
                  : "";
                return `
                  <tr>
                    <td>
                      <div><strong>${esc(t.name || "İsimsiz Ürün")}</strong></div>
                      <div class="mono soft" style="font-size:12px;">${esc(t.key)}</div>
                      ${t.note ? `<div class="soft" style="font-size:11.5px;">Not: ${esc(t.note)}</div>` : ""}
                    </td>
                    <td style="font-size:12.5px;">${t.hint_areas ? esc(t.hint_areas) : "<span class='soft'>Hiç okutulmadı</span>"}</td>
                    <td class="td-right num">
                      ${t.expected_stock === null || t.expected_stock === undefined ? "—" : fmtNum(t.expected_stock)} / <strong>${fmtNum(t.live_counted)}</strong>${diffTxt}
                    </td>
                    <td style="font-size:12.5px;">
                      ${done
                        ? `<span class="badge badge-ok">Kontrol Edildi${t.checked_qty !== null && t.checked_qty !== undefined ? ` (${fmtNum(t.checked_qty)} adet)` : ""}</span>
                           <div class="soft" style="font-size:11.5px;margin-top:3px;">${esc(t.checked_by)}${t.checked_note ? ` — "${esc(t.checked_note)}"` : ""}</div>`
                        : `<span class="badge badge-warn">Kontrol Bekliyor</span>`}
                    </td>
                    <td class="td-actions">
                      <button type="button" class="btn btn-sm btn-outline rc-row-detail" data-key="${esc(t.key)}">Detay</button>
                      ${canModify ? `
                        <button type="button" class="btn btn-sm ${done ? "btn-ghost" : "btn-primary"} rc-row-toggle" data-id="${t.id}" data-next="${done ? "bekliyor" : "kontrol_edildi"}">
                          ${done ? "Yeniden Aç" : "Onayla"}
                        </button>
                      ` : ""}
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      ` : `<div class="empty-state">Bu oturumda henüz kontrol listesi oluşturulmamış. Farklı çıkan ürünleri ekibe göndermek için <strong>Farklılardan Liste Oluştur</strong> butonuna tıklayın.</div>`}
    `;
  }

  async function printReport() {
    const printBtn = container.querySelector("#rep-print");
    const printRoot = document.getElementById("print-report-root");
    if (!printRoot) return;
    if (printBtn) printBtn.disabled = true;
    try {
      const [diffRep, specialRep, lotsRep, prog, sigRep] = await Promise.all([
        apiFetch(`/api/sessions/${sid}/report?limit=1000&only_diff=1&sort=diff`),
        apiFetch(`/api/sessions/${sid}/report?limit=500&special=1`),
        apiFetch(`/api/sessions/${sid}/report/lots`),
        apiFetch(`/api/sessions/${sid}/progress`),
        apiFetch(`/api/sessions/${sid}/signatures`).catch(() => ({ record_hash: "", signatures: {} })),
      ]);
      const sessMeta = sessions.find((s) => s.id === sid) || {};
      const sum = diffRep.summary || {};
      const counts = sum.status_counts || {};
      const diffRows = diffRep.rows || [];
      const specialRows = specialRep.rows || [];
      const sigs = sigRep.signatures || {};
      const recHash = sigRep.record_hash || "";
      const riskLots = (lotsRep.rows || []).filter(
        (r) => r.skt_status === "Geçmiş" || r.skt_status === "Yakın"
      );
      const statusText = { acik: "Açık", kilitli: "Kilitli", kapali: "Kapalı" }[prog.session?.status] || prog.session?.status || "";
      const preparer = ctx.user?.full_name || ctx.user?.username || "";
      const ph = diffRep.session?.pharmacy || prog.session?.pharmacy || null;
      const zones = prog.zones || [];

      printRoot.innerHTML = `
        <div class="print-header">
          <div>
            <h1>Resmî Stok Sayım Tutanağı</h1>
            <div class="print-meta">
              Oturum: <strong>#${sid} ${esc(prog.session?.name || sessMeta.name || "")}</strong> (${esc(statusText)})
              · Stok: <strong>${esc(diffRep.session?.stock_name || "Stoksuz sayım")}</strong>
            </div>
            ${ph ? `
              <div class="print-meta">
                Eczane: <strong>${esc(ph.name)}</strong> (${esc(ph.district)}) ·
                Eczacı: <strong>${esc(ph.pharmacist_name)}</strong> ·
                Tel: <strong>${esc(ph.phone)}</strong>
                ${ph.gln ? ` · GLN: <span class="mono">${esc(ph.gln)}</span>` : ""}
              </div>
              ${ph.address ? `<div class="print-meta">Adres: ${esc(ph.address)}</div>` : ""}
            ` : ""}
          </div>
          <div class="print-meta" style="text-align:right;">
            <div>Tarih: <strong>${esc(fmtDateTime(new Date()))}</strong></div>
            <div>Düzenleyen: <strong>${esc(preparer)}</strong></div>
          </div>
        </div>

        <div class="print-kpis">
          <div class="print-kpi">
            <div class="lbl">Sayılma Oranı</div>
            <div class="val">${diffRep.session?.has_stock ? `%${fmtNum(sum.counted_pct)}` : "Stoksuz"}</div>
          </div>
          <div class="print-kpi">
            <div class="lbl">Toplam Stok / Sayılan</div>
            <div class="val">${fmtNum(sum.stock_total)} / ${fmtNum(sum.counted_total)}</div>
          </div>
          <div class="print-kpi">
            <div class="lbl">Net Fark</div>
            <div class="val">${(sum.diff_total || 0) > 0 ? "+" : ""}${fmtNum(sum.diff_total)}</div>
          </div>
          <div class="print-kpi">
            <div class="lbl">Farklı / SKT Riski</div>
            <div class="val">${fmtNum((counts.eksik || 0) + (counts.fazla || 0) + (counts.sayilmadi || 0) + (counts.stokta_yok || 0))} / ${fmtNum((prog.expired_units || 0) + (prog.near_expiry_units || 0))}</div>
          </div>
        </div>

        <div class="print-section">
          <h2>Sayım Ekibi Özeti</h2>
          ${(prog.users || []).length ? `
            <table class="print-table">
              <thead><tr><th>Kullanıcı</th><th>Bölge / Raf</th><th>Okutma</th><th>Adet</th><th>Son Okuma</th></tr></thead>
              <tbody>
                ${prog.users.map((u) => `
                  <tr>
                    <td>${esc(u.full_name || u.username)} (@${esc(u.username)})</td>
                    <td>${esc(u.area || "—")}</td>
                    <td>${fmtNum(u.scans)}</td>
                    <td><strong>${fmtNum(u.units)}</strong></td>
                    <td>${esc(fmtDateTime(u.last_scan))}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          ` : `<p style="font-size:9.5pt;">Okutma yapan kullanıcı kaydı yok.</p>`}
        </div>

        ${zones.length ? `
          <div class="print-section">
            <h2>Raf / Bölge Tamamlama Durumu (${prog.zones_completed || 0}/${zones.length})</h2>
            <table class="print-table">
              <thead><tr><th>Raf / Bölge</th><th>Durum</th><th>Okutma</th><th>Adet</th><th>Tamamlayan</th></tr></thead>
              <tbody>
                ${zones.map((z) => `
                  <tr>
                    <td>${esc(z.name)}</td>
                    <td>${esc(ZONE_STATUS_LABEL[z.status] || z.status)}</td>
                    <td>${fmtNum(z.scans)}</td>
                    <td><strong>${fmtNum(z.units)}</strong></td>
                    <td>${z.completed_by_name ? `${esc(z.completed_by_name)} (${esc(fmtDateTime(z.completed_at))})` : "—"}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : ""}

        <div class="print-section">
          <h2>Farklı Çıkan Ürünler (${diffRows.length})</h2>
          ${diffRows.length ? `
            <table class="print-table">
              <thead><tr><th>Barkod</th><th>Ürün Adı</th><th>Tür</th><th>Stok</th><th>Sayılan</th><th>Fark</th><th>Durum</th></tr></thead>
              <tbody>
                ${diffRows.map((r) => `
                  <tr>
                    <td class="mono">${esc(r.key)}</td>
                    <td>${esc(r.name || "—")}</td>
                    <td>${r.kind === "ilac" ? "İlaç" : "Ürün"}</td>
                    <td>${r.stock === null ? "—" : fmtNum(r.stock)}</td>
                    <td>${fmtNum(r.counted)}</td>
                    <td><strong>${r.diff > 0 ? "+" : ""}${fmtNum(r.diff)}</strong></td>
                    <td>${esc(r.label)}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          ` : `<p style="font-size:9.5pt;">Stok ile sayım arasında fark bulunmamaktadır.</p>`}
        </div>

        <div class="print-section">
          <h2>SKT Geçmiş / Yaklaşan İlaçlar (${riskLots.length})</h2>
          ${riskLots.length ? `
            <table class="print-table">
              <thead><tr><th>Barkod</th><th>Ürün Adı</th><th>LOT</th><th>SKT</th><th>Adet</th><th>Kalan Gün</th><th>Durum</th></tr></thead>
              <tbody>
                ${riskLots.map((r) => `
                  <tr>
                    <td class="mono">${esc(r.key)}</td>
                    <td>${esc(r.name || "—")}</td>
                    <td class="mono">${esc(r.lot || "—")}</td>
                    <td>${esc(fmtDate(r.expiry))}</td>
                    <td>${fmtNum(r.qty)}</td>
                    <td>${r.days_left === null ? "—" : r.days_left}</td>
                    <td><strong>${esc(r.skt_status)}</strong></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          ` : `<p style="font-size:9.5pt;">SKT'si geçmiş veya yaklaşan ilaç tespit edilmedi.</p>`}
        </div>

        ${specialRows.length ? `
          <div class="print-section">
            <h2>Kontrole Tabi Reçete &amp; Soğuk Zincir Ürünleri (${specialRows.length})</h2>
            <table class="print-table">
              <thead><tr><th>Barkod</th><th>Ürün Adı</th><th>Mevzuat / Soğuk Zincir</th><th>Stok</th><th>Sayılan</th><th>Fark</th><th>Durum</th></tr></thead>
              <tbody>
                ${specialRows.map((r) => {
                  const mTags = [];
                  if (r.reg_type && r.reg_type !== "normal") mTags.push(r.reg_type.toUpperCase());
                  if (r.cold_chain) mTags.push("SOĞUK ZİNCİR (+2/+8°C)");
                  return `
                    <tr>
                      <td class="mono">${esc(r.key)}</td>
                      <td>${esc(r.name || "—")}</td>
                      <td><strong>${esc(mTags.join(" · "))}</strong></td>
                      <td>${r.stock === null ? "—" : fmtNum(r.stock)}</td>
                      <td>${fmtNum(r.counted)}</td>
                      <td><strong>${r.diff > 0 ? "+" : ""}${fmtNum(r.diff)}</strong></td>
                      <td>${esc(r.label)}</td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
        ` : ""}

        <div class="print-signatures">
          ${[
            ["sorumlu", "Sayım Sorumlusu", "Ad Soyad / İmza"],
            ["eczaci", "Eczacı / Mesul Müdür", `${ph?.pharmacist_name || "Ad Soyad"} / Kaşe & İmza`],
            ["denetci", "Kontrol / Onay", "Ad Soyad / İmza"],
          ].map(([rk, title, fallbackSub]) => {
            const sg = sigs[rk];
            return `
              <div class="print-sig-box">
                ${sg?.signature_data ? `<img class="print-sig-img" src="${esc(sg.signature_data)}" alt="İmza">` : `<div style="height:48px;"></div>`}
                <strong>${esc(title)}</strong>
                <small>${sg ? `${esc(sg.signer_name)}${sg.signer_title ? ` (${esc(sg.signer_title)})` : ""} · ${esc(fmtDateTime(sg.signed_at))}` : esc(fallbackSub)}</small>
              </div>
            `;
          }).join("")}
        </div>
        ${recHash ? `
          <div class="print-hash-bar">
            <span>Resmî Sayım Doğrulama Özeti (SHA-256): <strong class="mono">${esc(recHash)}</strong></span>
            <span>Sayım — Eczane &amp; Medikal Stok Sayım Sistemi</span>
          </div>
        ` : ""}
      `;
      window.print();
    } catch (e) {
      toast(e.message, "error");
    } finally {
      if (printBtn) printBtn.disabled = false;
    }
  }

  try {
    await fetchReport();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
