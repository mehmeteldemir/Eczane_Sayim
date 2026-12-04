import { esc, fmtDate, fmtDateTime, fmtNum, icons, renderRegBadges } from "../../ui.js";
import { SKT_STYLE, STATUS_STYLE } from "./shared.js";

export function renderComparisonBody({ repData, tab, statusFilter, search, kindFilter, specialFilter, sort, offset, limit }) {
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
          <input id="rep-q" type="search" aria-label="Raporda barkod veya ürün adı ara" value="${esc(search)}" placeholder="Barkod veya ürün adı ara...">
        </div>
        <button id="rep-q-btn" type="button" class="btn btn-outline">Ara</button>
        <div class="field" style="flex:0 0 120px;">
          <select id="rep-kind" aria-label="Ürün türü filtresi">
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
                    <button type="button" class="link-btn rep-prod-detail" data-key="${esc(r.key)}">
                      <strong>${esc(r.name || "—")}</strong>
                    </button>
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

export function renderLotsBody({ lotsData }) {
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

export function renderOperationsBody({ operationsData }) {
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
                    <button type="button" class="link-btn op-prod-detail" data-key="${esc(g.key)}">
                      <strong>${esc(g.name || "— İsimsiz —")}</strong>
                    </button>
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

export function renderTrendBody({ trendData, sid }) {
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
                    <button type="button" class="link-btn tr-prod-detail" data-key="${esc(c.key)}">
                      <strong>${esc(c.name || c.key)}</strong>
                    </button>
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

export function renderBlindBody({ blindData, repData, blindOnlyConflict, userRole }) {
  const sum = blindData?.summary || { total: 0, matched: 0, conflicts: 0, resolved: 0 };
  const items = blindData?.items || [];
  const canResolve = repData?.session?.status !== "kapali" || userRole === "admin";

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

export function renderRecountBody({ recountData, repData }) {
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
