import { apiFetch, downloadFile } from "../api.js";
import { confirmModal, esc, fmtNum, icons, openModal, renderSkeleton, toast } from "../ui.js";
import { renderExpiryActionsBody, renderExpiryAnalysisBody } from "./report/expiry.js";
import { openGenerateRecountModal, openLinkStockModal, openProductDetailModal } from "./report/modals.js";
import { openSignatureModal, printReport } from "./report/protocol.js";
import {
  renderBlindBody,
  renderComparisonBody,
  renderLotsBody,
  renderOperationsBody,
  renderRecountBody,
  renderTrendBody,
} from "./report/tables.js";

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

  let tab = "all";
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
  let disposed = false;
  let fetchSeq = 0;

  async function fetchReport() {
    const seq = ++fetchSeq;
    const reqSid = sid;
    if (tab === "lots") {
      const l = await apiFetch(`/api/sessions/${reqSid}/report/lots`);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      lotsData = l;
      if (!repData || repData.session.id !== reqSid) {
        const b = await apiFetch(`/api/sessions/${reqSid}/report?limit=1`);
        if (disposed || seq !== fetchSeq || reqSid !== sid) return;
        repData = b;
      }
    } else if (tab === "expiry_analysis") {
      const qs = onlyMultiLot ? "?only_multi_lot=1" : "";
      const [ea, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/report/expiry-analysis${qs}`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      expiryAnalysisData = ea;
      repData = baseRep;
    } else if (tab === "expiry_actions") {
      const [ea, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/report/expiry-actions?days=${expiryDays}`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      expiryActionsData = ea;
      repData = baseRep;
    } else if (tab === "operations") {
      const [op, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/report/operations`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      operationsData = op;
      repData = baseRep;
    } else if (tab === "trend") {
      const qs = trendPrevId ? `?prev_session_id=${encodeURIComponent(trendPrevId)}` : "";
      const [tr, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/report/trend${qs}`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      trendData = tr;
      if (tr.previous_session?.id) trendPrevId = String(tr.previous_session.id);
      repData = baseRep;
    } else if (tab === "blind") {
      const qs = blindOnlyConflict ? "?only_conflict=1" : "";
      const [bl, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/blind-comparison${qs}`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      blindData = bl;
      repData = baseRep;
    } else if (tab === "recount") {
      const [rc, baseRep] = await Promise.all([
        apiFetch(`/api/sessions/${reqSid}/recount-tasks`),
        (!repData || repData.session.id !== reqSid)
          ? apiFetch(`/api/sessions/${reqSid}/report?limit=1`)
          : Promise.resolve(repData),
      ]);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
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
      const nextRep = await apiFetch(`/api/sessions/${reqSid}/report?${qs.toString()}`);
      if (disposed || seq !== fetchSeq || reqSid !== sid) return;
      repData = nextRep;
    }
    draw();
  }

  const handleLinkStock = () => openLinkStockModal({
    getSid: () => sid,
    sessions,
    getRepData: () => repData,
    clearRepData: () => { repData = null; },
    fetchReport,
    ctx,
  });

  const handleGenerateRecount = () => openGenerateRecountModal({
    getSid: () => sid,
    getRepData: () => repData,
    setTab: (nextTab) => { tab = nextTab; },
    fetchReport,
  });

  const handleProductDetail = (productKey) => openProductDetailModal(productKey, {
    getSid: () => sid,
    fetchReport,
  });

  const handlePrint = () => printReport({
    container,
    getSid: () => sid,
    sessions,
    ctx,
    isDisposed: () => disposed,
  });

  const handleSignatures = () => openSignatureModal({
    getSid: () => sid,
    getRepData: () => repData,
    ctx,
    onPrint: handlePrint,
  });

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
          <div class="kpi-sub">Toplam adet karşılaştırması</div>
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
        <div class="tabs" role="tablist" aria-label="Rapor sekmeleri">
          <button type="button" role="tab" aria-selected="${tab === "all" ? "true" : "false"}" class="tab ${tab === "all" ? "active" : ""}" data-tab="all">Karşılaştırma</button>
          <button type="button" role="tab" aria-selected="${tab === "diff" ? "true" : "false"}" class="tab ${tab === "diff" ? "active" : ""}" data-tab="diff">Farklılar</button>
          ${repData?.session?.blind_mode ? `<button type="button" role="tab" aria-selected="${tab === "blind" ? "true" : "false"}" class="tab ${tab === "blind" ? "active" : ""}" data-tab="blind">Çift Kör Mutabakat${summary.blind_conflicts ? ` (${summary.blind_conflicts})` : ""}</button>` : ""}
          <button type="button" role="tab" aria-selected="${tab === "lots" ? "true" : "false"}" class="tab ${tab === "lots" ? "active" : ""}" data-tab="lots">İlaç LOT &amp; SKT</button>
          <button type="button" role="tab" aria-selected="${tab === "expiry_analysis" ? "true" : "false"}" class="tab ${tab === "expiry_analysis" ? "active" : ""}" data-tab="expiry_analysis">Miat Takvimi &amp; FEFO</button>
          <button type="button" role="tab" aria-selected="${tab === "expiry_actions" ? "true" : "false"}" class="tab ${tab === "expiry_actions" ? "active" : ""}" data-tab="expiry_actions">İmha &amp; İade Listesi</button>
          <button type="button" role="tab" aria-selected="${tab === "trend" ? "true" : "false"}" class="tab ${tab === "trend" ? "active" : ""}" data-tab="trend">Dönemsel Trend</button>
          <button type="button" role="tab" aria-selected="${tab === "operations" ? "true" : "false"}" class="tab ${tab === "operations" ? "active" : ""}" data-tab="operations">Operasyon &amp; Veri Kalitesi</button>
          <button type="button" role="tab" aria-selected="${tab === "recount" ? "true" : "false"}" class="tab ${tab === "recount" ? "active" : ""}" data-tab="recount">Kontrol Listesi${rcSum.total ? ` (${rcSum.checked}/${rcSum.total})` : ""}</button>
        </div>

        ${tab === "lots"
          ? renderLotsBody({ lotsData })
          : tab === "expiry_analysis"
          ? renderExpiryAnalysisBody({ expiryAnalysisData, onlyMultiLot })
          : tab === "expiry_actions"
          ? renderExpiryActionsBody({ expiryActionsData, expiryDays })
          : tab === "trend"
          ? renderTrendBody({ trendData, sid })
          : tab === "operations"
          ? renderOperationsBody({ operationsData })
          : tab === "blind"
          ? renderBlindBody({ blindData, repData, blindOnlyConflict, userRole: ctx.user?.role })
          : tab === "recount"
          ? renderRecountBody({ recountData, repData })
          : renderComparisonBody({ repData, tab, statusFilter, search, kindFilter, specialFilter, sort, offset, limit })}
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
    container.querySelector("#rep-link-stock").onclick = handleLinkStock;
    const bannerLinkBtn = container.querySelector("#rep-banner-link-stock");
    if (bannerLinkBtn) bannerLinkBtn.onclick = handleLinkStock;
    container.querySelector("#rep-gen-recount").onclick = handleGenerateRecount;
    container.querySelector("#rep-refresh").onclick = () => fetchReport().catch((e) => toast(e.message, "error"));
    container.querySelector("#rep-sign-btn").onclick = handleSignatures;
    container.querySelector("#rep-print").onclick = handlePrint;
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
          handleProductDetail(el.dataset.key);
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
          handleProductDetail(el.dataset.key);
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
          handleProductDetail(el.dataset.key);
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
      if (genBtn) genBtn.onclick = handleGenerateRecount;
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
        b.onclick = () => handleProductDetail(b.dataset.key);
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
      if (prev) prev.onclick = () => { offset = Math.max(0, offset - limit); fetchReport().catch((err) => toast(err.message, "error")); };
      if (next) next.onclick = () => { offset += limit; fetchReport().catch((err) => toast(err.message, "error")); };
      container.querySelectorAll(".rep-prod-detail").forEach((el) => {
        el.onclick = (ev) => {
          ev.preventDefault();
          handleProductDetail(el.dataset.key);
        };
      });
    }
  }

  try {
    await fetchReport();
  } catch (e) {
    if (!disposed) container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }

  return () => {
    disposed = true;
  };
}
