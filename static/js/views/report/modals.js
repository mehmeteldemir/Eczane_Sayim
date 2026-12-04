import { apiFetch } from "../../api.js";
import { esc, fmtDate, fmtDateTime, fmtNum, icons, openModal, toast } from "../../ui.js";
import { STATUS_STYLE } from "./shared.js";

export async function openLinkStockModal({ getSid, sessions, getRepData, clearRepData, fetchReport, ctx }) {
  const sid = getSid();
  const repData = getRepData();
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
            clearRepData();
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

export function openGenerateRecountModal({ getSid, getRepData, setTab, fetchReport }) {
  const sid = getSid();
  const repData = getRepData();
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
            setTab("recount");
            await fetchReport();
          } catch (e) {
            toast(e.message, "error");
          }
        },
      },
    ],
  });
}

export async function openProductDetailModal(productKey, { getSid, fetchReport }) {
  const sid = getSid();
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
