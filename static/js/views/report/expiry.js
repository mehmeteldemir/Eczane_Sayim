import { esc, fmtDate, fmtNum, icons, renderRegBadges } from "../../ui.js";
import { SKT_STYLE, fmtTL } from "./shared.js";

export function renderExpiryAnalysisBody({ expiryAnalysisData, onlyMultiLot }) {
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
    no_expiry: "var(--text-soft)",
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
                      <button type="button" class="link-btn fefo-prod-detail" data-key="${esc(p.key)}">
                        <strong>${esc(p.name || p.key)}</strong>
                      </button>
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

export function renderExpiryActionsBody({ expiryActionsData, expiryDays }) {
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
