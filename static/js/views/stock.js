import { apiFetch, downloadFile } from "../api.js";
import { confirmModal, esc, fmtDateTime, fmtNum, icons, openModal, toast } from "../ui.js";

const MAP_FIELDS = [
  { key: "barcode", label: "Barkod *" },
  { key: "qty", label: "Stok Miktarı *" },
  { key: "name", label: "Ürün Adı" },
  { key: "group", label: "Grup / Kategori" },
  { key: "alt_barcode", label: "Alternatif Barkod" },
  { key: "kind", label: "Ürün Türü (İlaç / Ürün)" },
];

export async function render(container, ctx) {
  ctx.setTitle("Stok Yükleme");

  let step = 1;
  let previewData = null;
  let dryResult = null;
  let importName = "";
  let pharmacyId = ctx.activePharmacyId ? String(ctx.activePharmacyId) : "";
  let listPharmacyFilter = "";
  let skipErrors = false;
  let headerRow = 1;
  let mapping = {};
  let imports = [];
  let pharmacies = [];

  async function loadImports() {
    const [impRes, phRes] = await Promise.all([
      apiFetch("/api/stock/imports"),
      apiFetch("/api/pharmacies"),
    ]);
    imports = impRes.imports || [];
    pharmacies = phRes.pharmacies || [];
    draw();
  }

  function openInspectModal(imp) {
    let q = "";
    let offset = 0;
    const limit = 50;

    openModal({
      title: `Stok İçeriği — ${imp.name}`,
      size: "lg",
      body: `
        <div class="form-row">
          <div class="field">
            <input id="imp-search" type="search" aria-label="Stok içeriğinde ara" placeholder="Barkod veya ürün adı ara...">
          </div>
          <button id="imp-search-btn" type="button" class="btn btn-outline">Ara</button>
        </div>
        <div id="imp-items-slot"><p class="muted">Yükleniyor...</p></div>
      `,
      actions: [{ label: "Kapat", className: "btn-outline", onClick: (_, c) => c() }],
      onMount: (root) => {
        const slot = root.querySelector("#imp-items-slot");
        const sInput = root.querySelector("#imp-search");
        const loadPage = async () => {
          try {
            const res = await apiFetch(`/api/stock/imports/${imp.id}?q=${encodeURIComponent(q)}&limit=${limit}&offset=${offset}`);
            const rows = res.items || [];
            const total = res.total || 0;
            slot.innerHTML = rows.length ? `
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Barkod</th><th>Ürün Adı</th><th class="td-right">Stok</th></tr></thead>
                  <tbody>
                    ${rows.map((r) => `<tr><td class="mono">${esc(r.key)}</td><td>${esc(r.name || "—")}</td><td class="td-right num"><strong>${fmtNum(r.qty)}</strong></td></tr>`).join("")}
                  </tbody>
                </table>
              </div>
              <div class="pager">
                <span>Toplam ${total} kayıt (${offset + 1}-${Math.min(offset + rows.length, total)})</span>
                <div style="display:flex;gap:6px;">
                  <button id="imp-prev" type="button" class="btn btn-sm btn-outline" ${offset === 0 ? "disabled" : ""}>Önceki</button>
                  <button id="imp-next" type="button" class="btn btn-sm btn-outline" ${offset + limit >= total ? "disabled" : ""}>Sonraki</button>
                </div>
              </div>
            ` : `<div class="empty-state">Kayıt bulunamadı.</div>`;

            const p = slot.querySelector("#imp-prev");
            const n = slot.querySelector("#imp-next");
            if (p) p.onclick = () => { offset = Math.max(0, offset - limit); loadPage(); };
            if (n) n.onclick = () => { offset += limit; loadPage(); };
          } catch (e) {
            slot.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
          }
        };
        root.querySelector("#imp-search-btn").onclick = () => {
          q = sInput.value.trim();
          offset = 0;
          loadPage();
        };
        sInput.addEventListener("keydown", (e) => {
          if (e.key === "Enter") {
            q = sInput.value.trim();
            offset = 0;
            loadPage();
          }
        });
        loadPage();
      },
    });
  }

  function renderWizard() {
    const stepBar = `
      <div class="steps" style="margin-bottom:14px;">
        <span class="step-chip ${step === 1 ? "active" : "done"}">1. Dosya Seç</span>
        <span class="step-chip ${step === 2 ? "active" : step > 2 ? "done" : ""}">2. Sütun Eşleştir</span>
        <span class="step-chip ${step === 3 ? "active" : ""}">3. Kontrol &amp; Kaydet</span>
      </div>
    `;

    if (step === 1) {
      return `
        ${stepBar}
        <div id="stock-dropzone" class="dropzone">
          <p style="margin:0 0 6px;font-weight:600;font-size:15px;">Excel veya CSV stok dosyasını buraya sürükleyin</p>
          <p class="soft" style="margin:0 0 6px;font-size:13px;">Desteklenen formatlar: .xlsx, .xlsm, .csv (en fazla ${esc(ctx.config.max_upload_mb || 20)} MB)</p>
          <p class="soft" style="margin:0 0 14px;font-size:12px;">Not: Stok miktarları yalnızca 0 veya pozitif tam sayı (0, 1, 2...) olarak kabul edilir.</p>
          <input id="stock-file" type="file" accept=".xlsx,.xlsm,.csv" class="hidden">
          <button id="stock-pick-btn" type="button" class="btn btn-primary">Dosya Seç</button>
        </div>
      `;
    }

    if (step === 2 && previewData) {
      const headers = previewData.headers || [];
      return `
        ${stepBar}
        <div class="alert alert-info" style="margin-bottom:12px;">
          <span>Dosya: <strong>${esc(previewData.filename)}</strong> · Toplam ${previewData.total_rows} satır</span>
          <button id="wiz-reset" type="button" class="btn btn-sm btn-ghost">Farklı Dosya Seç</button>
        </div>

        <div class="form-row" style="margin-bottom:12px;">
          <div class="field" style="flex:2;">
            <label for="imp-name">İçe Aktarma Adı *</label>
            <input id="imp-name" type="text" value="${esc(importName)}" placeholder="ör. Kasım 2026 Eczane Stoğu">
          </div>
          <div class="field" style="flex:1;">
            <label for="imp-pharmacy">Eczane <span class="soft">(isteğe bağlı)</span></label>
            <select id="imp-pharmacy">
              <option value="">— Genel / Eczane Bağlı Değil —</option>
              ${pharmacies.filter((p) => p.active).map((p) => `<option value="${p.id}" ${String(p.id) === pharmacyId ? "selected" : ""}>${esc(p.name)} (${esc(p.district)})</option>`).join("")}
            </select>
          </div>
          <div class="field" style="flex:0 0 150px;">
            <label for="imp-header-row">Başlık Satırı</label>
            <input id="imp-header-row" type="number" min="1" max="50" value="${esc(headerRow)}">
          </div>
        </div>

        <div class="grid-3" style="margin-bottom:14px;">
          ${MAP_FIELDS.map((f) => `
            <div class="field">
              <label for="map-${f.key}">${esc(f.label)}</label>
              <select id="map-${f.key}" class="map-sel" data-field="${f.key}">
                <option value="">— Seçilmedi —</option>
                ${headers.map((h, idx) => `<option value="${idx}" ${mapping[f.key] === idx ? "selected" : ""}>Sütun ${idx + 1}: ${esc(h || "(Boş)")}</option>`).join("")}
              </select>
            </div>
          `).join("")}
        </div>

        <div class="table-wrap" style="margin-bottom:14px;">
          <table>
            <thead>
              <tr>
                <th>#</th>
                ${headers.map((_, idx) => `<th>Sütun ${idx + 1}</th>`).join("")}
              </tr>
            </thead>
            <tbody>
              ${(previewData.sample || []).map((row, rIdx) => `
                <tr ${rIdx + 1 === headerRow ? 'style="background:var(--primary-soft);font-weight:600;"' : ""}>
                  <td class="soft num">${rIdx + 1}</td>
                  ${headers.map((_, cIdx) => `<td>${esc(row[cIdx] ?? "")}</td>`).join("")}
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>

        <div class="form-actions">
          <button id="wiz-dry-btn" type="button" class="btn btn-primary">Kontrol Et (Önizleme)</button>
        </div>
      `;
    }

    if (step === 3 && dryResult) {
      const errs = dryResult.errors || [];
      const warns = dryResult.warnings || [];
      return `
        ${stepBar}
        <div class="grid-4" style="margin-bottom:14px;">
          <div class="kpi-card"><div class="kpi-label">Geçerli Ürün</div><div class="kpi-value" style="color:var(--ok);">${fmtNum(dryResult.products)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Toplam Stok Adedi</div><div class="kpi-value">${fmtNum(dryResult.total_qty)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Birleştirilen Tekrar</div><div class="kpi-value">${fmtNum(dryResult.duplicates_merged)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Hatalı Satır</div><div class="kpi-value" style="color:${dryResult.error_count ? "var(--error)" : "var(--ok)"};">${fmtNum(dryResult.error_count)}</div></div>
        </div>

        ${dryResult.error_count ? `
          <div class="alert alert-error" style="margin-bottom:12px;">
            <span><strong>${dryResult.error_count} hatalı satır bulundu.</strong> Bunları atlayarak devam edebilir veya hata raporunu indirebilirsiniz.</span>
            ${dryResult.error_report ? `<button id="dl-err-rep" type="button" class="btn btn-sm btn-outline">${icons.download} Hata Raporu</button>` : ""}
          </div>
          <div class="table-wrap" style="max-height:200px;overflow-y:auto;margin-bottom:12px;">
            <table>
              <thead><tr><th>Satır</th><th>Barkod</th><th>Neden</th></tr></thead>
              <tbody>
                ${errs.map((e) => `<tr><td class="num">${e.row}</td><td class="mono">${esc(e.barcode || "—")}</td><td>${esc(e.reason)}</td></tr>`).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="alert alert-ok" style="margin-bottom:12px;">Tüm satırlar doğrulandı, hata bulunamadı.</div>`}

        ${warns.length ? `
          <div class="alert alert-warn" style="margin-bottom:12px;">
            <span>${dryResult.warning_count} satırda barkod uyarısı var (ör. standart dışı iç kod veya kontrol hanesi farkı).</span>
          </div>
        ` : ""}

        <div class="form-actions" style="justify-content:space-between;">
          <button id="wiz-back-2" type="button" class="btn btn-outline">Geri (Eşleştirmeyi Düzenle)</button>
          <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;">
            ${dryResult.error_count ? `<label class="check-row"><input id="chk-skip-err" type="checkbox" ${skipErrors ? "checked" : ""}> Hatalı satırları atla</label>` : ""}
            <button id="wiz-save-btn" type="button" class="btn btn-primary">Stoku Kaydet</button>
          </div>
        </div>
      `;
    }
    return "";
  }

  function draw() {
    const visibleImports = listPharmacyFilter
      ? imports.filter((im) => String(im.pharmacy_id || "") === listPharmacyFilter)
      : imports;

    container.innerHTML = `
      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Yeni Stok Listesi Yükle</h3>
        </div>
        ${renderWizard()}
      </div>

      <div class="card">
        <div class="card-head">
          <h3 class="card-title">Kayıtlı Stok Listeleri (${visibleImports.length})</h3>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            ${pharmacies.length ? `
              <select id="imp-filter-pharmacy" aria-label="Eczaneye göre filtrele" style="width:auto;min-width:180px;">
                <option value="">Tüm Eczaneler</option>
                ${pharmacies.map((p) => `<option value="${p.id}" ${String(p.id) === listPharmacyFilter ? "selected" : ""}>${esc(p.name)} (${esc(p.district)})</option>`).join("")}
              </select>
            ` : ""}
            <button id="refresh-imp-btn" type="button" class="btn btn-sm btn-outline">${icons.refresh} Yenile</button>
          </div>
        </div>
        ${visibleImports.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ad</th>
                  <th>Eczane</th>
                  <th>Kaynak Dosya</th>
                  <th class="td-right">Ürün Çeşidi</th>
                  <th class="td-right">Toplam Adet</th>
                  <th class="td-right">Oturum</th>
                  <th>Tarih / Yükleyen</th>
                  <th class="td-right">İşlem</th>
                </tr>
              </thead>
              <tbody>
                ${visibleImports.map((im) => `
                  <tr>
                    <td><strong>#${im.id} ${esc(im.name)}</strong></td>
                    <td>${im.pharmacy_name ? `<strong>${esc(im.pharmacy_name)}</strong> <span class="soft">(${esc(im.pharmacy_district || "")})</span>` : `<span class="soft">—</span>`}</td>
                    <td class="soft">${esc(im.source_file || "—")}</td>
                    <td class="td-right num">${fmtNum(im.products)}</td>
                    <td class="td-right num"><strong>${fmtNum(im.total_qty)}</strong></td>
                    <td class="td-right num">${fmtNum(im.sessions)}</td>
                    <td class="soft" style="font-size:12px;">${esc(fmtDateTime(im.created_at))} · ${esc(im.created_by || "—")}</td>
                    <td class="td-actions">
                      <button type="button" class="btn btn-sm btn-outline imp-view" data-id="${im.id}">İncele</button>
                      ${ctx.user.role === "admin" && im.sessions === 0 ? `<button type="button" class="btn btn-sm btn-ghost imp-del" data-id="${im.id}">Sil</button>` : ""}
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="empty-state">Kayıtlı stok listesi bulunamadı.</div>`}
      </div>
    `;

    // Bind Step 1
    const dropzone = container.querySelector("#stock-dropzone");
    const fileInput = container.querySelector("#stock-file");
    const pickBtn = container.querySelector("#stock-pick-btn");
    if (dropzone && fileInput) {
      const uploadFile = async (file) => {
        if (!file) return;
        const fd = new FormData();
        fd.append("file", file);
        pickBtn.disabled = true;
        pickBtn.textContent = "Okunuyor...";
        try {
          previewData = await apiFetch("/api/stock/preview", { method: "POST", body: fd, isForm: true });
          headerRow = previewData.header_row || 1;
          mapping = { ...(previewData.mapping || {}) };
          importName = file.name.replace(/\.[^.]+$/, "");
          skipErrors = false;
          step = 2;
          draw();
        } catch (e) {
          toast(e.message, "error");
          pickBtn.disabled = false;
          pickBtn.textContent = "Dosya Seç";
        }
      };
      pickBtn.onclick = () => fileInput.click();
      fileInput.onchange = () => uploadFile(fileInput.files[0]);
      dropzone.ondragover = (e) => { e.preventDefault(); dropzone.classList.add("dragover"); };
      dropzone.ondragleave = () => dropzone.classList.remove("dragover");
      dropzone.ondrop = (e) => {
        e.preventDefault();
        dropzone.classList.remove("dragover");
        uploadFile(e.dataTransfer.files[0]);
      };
    }

    // Bind Step 2
    const resetBtn = container.querySelector("#wiz-reset");
    if (resetBtn) resetBtn.onclick = () => { step = 1; previewData = null; dryResult = null; draw(); };
    const dryBtn = container.querySelector("#wiz-dry-btn");
    if (dryBtn) {
      dryBtn.onclick = async () => {
        importName = container.querySelector("#imp-name").value.trim();
        pharmacyId = container.querySelector("#imp-pharmacy")?.value || "";
        headerRow = Math.max(1, Number(container.querySelector("#imp-header-row").value || 1));
        const nextMap = {};
        container.querySelectorAll(".map-sel").forEach((sel) => {
          if (sel.value !== "") nextMap[sel.dataset.field] = Number(sel.value);
        });
        mapping = nextMap;
        dryBtn.disabled = true;
        try {
          dryResult = await apiFetch("/api/stock/import", {
            method: "POST",
            body: {
              file_id: previewData.file_id,
              mapping,
              header_row: headerRow,
              name: importName,
              source_file: previewData.filename,
              dry_run: true,
            },
          });
          step = 3;
          draw();
        } catch (e) {
          toast(e.message, "error");
          dryBtn.disabled = false;
        }
      };
    }

    // Bind Step 3
    const backBtn = container.querySelector("#wiz-back-2");
    if (backBtn) backBtn.onclick = () => { step = 2; draw(); };
    const dlErr = container.querySelector("#dl-err-rep");
    if (dlErr) {
      dlErr.onclick = () => downloadFile(dryResult.error_report, "hatali_satirlar.xlsx").catch((e) => toast(e.message, "error"));
    }
    const skipChk = container.querySelector("#chk-skip-err");
    if (skipChk) skipChk.onchange = () => { skipErrors = skipChk.checked; };
    const saveBtn = container.querySelector("#wiz-save-btn");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        if (!importName.trim()) {
          toast("İçe aktarma adı girin", "error");
          step = 2;
          draw();
          return;
        }
        saveBtn.disabled = true;
        try {
          const res = await apiFetch("/api/stock/import", {
            method: "POST",
            body: {
              file_id: previewData.file_id,
              mapping,
              header_row: headerRow,
              name: importName,
              pharmacy_id: pharmacyId ? Number(pharmacyId) : null,
              source_file: previewData.filename,
              skip_errors: skipErrors,
            },
          });
          toast(`Stok kaydedildi (${res.products} ürün)`, "ok");
          step = 1;
          previewData = null;
          dryResult = null;
          await loadImports();
        } catch (e) {
          toast(e.message, "error");
          saveBtn.disabled = false;
        }
      };
    }

    // Bind table actions
    const filterPhSel = container.querySelector("#imp-filter-pharmacy");
    if (filterPhSel) {
      filterPhSel.onchange = (e) => {
        listPharmacyFilter = e.target.value;
        draw();
      };
    }
    container.querySelector("#refresh-imp-btn").onclick = loadImports;
    container.querySelectorAll(".imp-view").forEach((b) => {
      b.onclick = () => openInspectModal(imports.find((x) => x.id === Number(b.dataset.id)));
    });
    container.querySelectorAll(".imp-del").forEach((b) => {
      b.onclick = async () => {
        const id = Number(b.dataset.id);
        const okDel = await confirmModal("Stok Kaydını Sil", `#${id} numaralı stok kaydını silmek istiyor musunuz?`, "Sil", true);
        if (!okDel) return;
        try {
          await apiFetch(`/api/stock/imports/${id}`, { method: "DELETE" });
          toast("Stok silindi", "ok");
          await loadImports();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  try {
    await loadImports();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
