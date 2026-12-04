import { apiFetch, downloadFile } from "../api.js";
import { confirmModal, debounce, esc, fmtNum, icons, openModal, renderRegBadges, renderSkeleton, toast } from "../ui.js";

const CATALOG_FIELDS = [
  { key: "barcode", label: "Barkod *" },
  { key: "name", label: "Ürün Adı" },
  { key: "company", label: "Firma" },
  { key: "group", label: "Grup / Kategori" },
  { key: "kind", label: "Ürün Türü (İlaç / Ürün)" },
  { key: "reg_type", label: "Reçete / Mevzuat Sınıfı" },
  { key: "cold_chain", label: "Soğuk Zincir (Evet/Hayır)" },
  { key: "alt_barcode", label: "Alternatif Barkod" },
];

export async function render(container, ctx) {
  ctx.setTitle("Ürün Kataloğu");

  let q = "";
  let kind = "";
  let specialFilter = "";
  let offset = 0;
  const limit = 50;
  let data = { total: 0, special_total: 0, items: [] };
  let selectedKeys = new Set();

  let wizardOpen = false;
  let wizStep = 1;
  let previewData = null;
  let dryResult = null;
  let sheetName = "";
  let headerRow = 1;
  let defaultKind = "urun";
  let mapping = {};
  let skipErrors = false;

  function applySpecialFilterParams(qs) {
    if (specialFilter === "special") qs.set("special", "1");
    else if (specialFilter === "cold_chain") qs.set("cold_chain", "1");
    else if (specialFilter) qs.set("reg_type", specialFilter);
  }

  async function load({ keepFocus = false } = {}) {
    selectedKeys.clear();
    const qs = new URLSearchParams({ limit: String(limit), offset: String(offset) });
    if (q.trim()) qs.set("q", q.trim());
    if (kind) qs.set("kind", kind);
    applySpecialFilterParams(qs);
    data = await apiFetch(`/api/products?${qs.toString()}`);
    draw();
    if (keepFocus) {
      const inp = container.querySelector("#prod-q");
      if (inp) {
        inp.focus();
        const len = inp.value.length;
        inp.setSelectionRange(len, len);
      }
    }
  }

  function resetWizard(keepOpen = true) {
    wizardOpen = keepOpen;
    wizStep = 1;
    previewData = null;
    dryResult = null;
    sheetName = "";
    headerRow = 1;
    mapping = {};
    skipErrors = false;
    draw();
  }

  function openCreateModal() {
    openModal({
      title: "Yeni Ürün Ekle",
      body: `
        <div class="form-row">
          <div class="field" style="flex:2;">
            <label for="new-prod-bc">Ana Barkod / GTIN *</label>
            <div style="display:flex;gap:6px;">
              <input id="new-prod-bc" type="text" class="mono" placeholder="ör. 8699546010011" required style="flex:1;">
              <button id="new-prod-net-btn" type="button" class="btn btn-outline btn-sm" style="white-space:nowrap;">İnternetten Getir</button>
            </div>
          </div>
          <div class="field" style="flex:1;">
            <label for="new-prod-kind">Ürün Türü</label>
            <select id="new-prod-kind">
              <option value="urun">Ürün (Düz barkod / adet)</option>
              <option value="ilac">İlaç (Karekod zorunlu)</option>
            </select>
          </div>
        </div>
        <div class="field">
          <label for="new-prod-name">Ürün Adı *</label>
          <input id="new-prod-name" type="text" placeholder="ör. PAROL 500 MG TABLET" required>
        </div>
        <div class="form-row">
          <div class="field">
            <label for="new-prod-company">Firma</label>
            <input id="new-prod-company" type="text" placeholder="ör. ATABAY İLAÇ">
          </div>
          <div class="field">
            <label for="new-prod-grp">Grup / Kategori</label>
            <input id="new-prod-grp" type="text" placeholder="İsteğe bağlı">
          </div>
        </div>
        <div class="form-row">
          <div class="field">
            <label for="new-prod-reg">Reçete / Mevzuat Sınıfı</label>
            <select id="new-prod-reg">
              <option value="normal">Normal Reçete</option>
              <option value="kirmizi">Kırmızı Reçete (Uyuşturucu)</option>
              <option value="yesil">Yeşil Reçete (Psikotrop)</option>
              <option value="mor">Mor Reçete (Kan Ürünü)</option>
              <option value="turuncu">Turuncu Reçete</option>
              <option value="kontrole_tabi">Kontrole Tabi İlaç</option>
            </select>
          </div>
          <div class="field">
            <label for="new-prod-alt">Alternatif Barkod</label>
            <input id="new-prod-alt" type="text" class="mono" placeholder="İsteğe bağlı">
          </div>
        </div>
        <label class="check-row">
          <input id="new-prod-cold" type="checkbox">
          <span>❄ Soğuk Zincir Ürünü (+2 / +8 °C buzdolabı takibi)</span>
        </label>
      `,
      onMount: (root) => {
        const bc = root.querySelector("#new-prod-bc");
        if (bc) setTimeout(() => bc.focus(), 20);
        const netBtn = root.querySelector("#new-prod-net-btn");
        if (netBtn) {
          netBtn.onclick = async () => {
            const code = (bc ? bc.value : "").trim();
            if (!code) {
              toast("Önce aranacak barkodu girin", "error");
              return;
            }
            netBtn.disabled = true;
            netBtn.textContent = "Aranıyor…";
            try {
              const res = await apiFetch("/api/products/lookup-internet", {
                method: "POST",
                body: { barcode: code, save: false },
              });
              if (!res.found || !res.product) {
                toast("İnternet kaynaklarında eşleşen ürün bulunamadı", "warn");
              } else {
                const p = res.product;
                root.querySelector("#new-prod-name").value = p.name || "";
                root.querySelector("#new-prod-kind").value = p.kind || "urun";
                root.querySelector("#new-prod-company").value = p.company || "";
                root.querySelector("#new-prod-grp").value = p.grp || "";
                root.querySelector("#new-prod-reg").value = p.reg_type || "normal";
                root.querySelector("#new-prod-cold").checked = Boolean(p.cold_chain);
                toast(`Bulundu (${res.source}): ${p.name}`, "ok", 4000);
              }
            } catch (e) {
              toast(e.message, "error");
            } finally {
              netBtn.disabled = false;
              netBtn.textContent = "İnternetten Getir";
            }
          };
        }
      },
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Ürünü Ekle",
          className: "btn-primary",
          onClick: async (root, close) => {
            const barcode = root.querySelector("#new-prod-bc").value.trim();
            const name = root.querySelector("#new-prod-name").value.trim();
            if (!barcode || !name) {
              toast("Barkod ve ürün adı zorunludur", "error");
              return;
            }
            const body = {
              barcode,
              name,
              kind: root.querySelector("#new-prod-kind").value,
              reg_type: root.querySelector("#new-prod-reg").value,
              cold_chain: root.querySelector("#new-prod-cold").checked,
              company: root.querySelector("#new-prod-company").value.trim(),
              grp: root.querySelector("#new-prod-grp").value.trim(),
              alt_barcode: root.querySelector("#new-prod-alt").value.trim(),
            };
            try {
              await apiFetch("/api/products", { method: "POST", body });
              toast("Ürün kataloğa eklendi", "ok");
              close();
              offset = 0;
              await load();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  function openEditModal(prod) {
    let current = { ...prod, barcodes: [...(prod.barcodes || [])] };

    const renderBody = (root) => {
      const slot = root.querySelector("#modal-body-slot");
      slot.innerHTML = `
        <div class="field">
          <label>Ana Barkod / Anahtar</label>
          <input type="text" class="mono" value="${esc(current.key)}" disabled>
        </div>
        <div class="field">
          <label for="prod-name">Ürün Adı</label>
          <input id="prod-name" type="text" value="${esc(current.name)}">
        </div>
        <div class="form-row">
          <div class="field">
            <label for="prod-kind">Ürün Türü</label>
            <select id="prod-kind">
              <option value="urun" ${current.kind === "urun" ? "selected" : ""}>Ürün (Düz barkod / adet)</option>
              <option value="ilac" ${current.kind === "ilac" ? "selected" : ""}>İlaç (Karekod zorunlu)</option>
            </select>
          </div>
          <div class="field">
            <label for="prod-grp">Grup / Kategori</label>
            <input id="prod-grp" type="text" value="${esc(current.grp)}">
          </div>
        </div>
        <div class="form-row">
          <div class="field">
            <label for="prod-company">Firma</label>
            <input id="prod-company" type="text" value="${esc(current.company || "")}">
          </div>
          <div class="field">
            <label for="prod-reg">Reçete / Mevzuat Sınıfı</label>
            <select id="prod-reg">
              <option value="normal" ${(current.reg_type || "normal") === "normal" ? "selected" : ""}>Normal Reçete</option>
              <option value="kirmizi" ${current.reg_type === "kirmizi" ? "selected" : ""}>Kırmızı Reçete (Uyuşturucu)</option>
              <option value="yesil" ${current.reg_type === "yesil" ? "selected" : ""}>Yeşil Reçete (Psikotrop)</option>
              <option value="mor" ${current.reg_type === "mor" ? "selected" : ""}>Mor Reçete (Kan Ürünü)</option>
              <option value="turuncu" ${current.reg_type === "turuncu" ? "selected" : ""}>Turuncu Reçete</option>
              <option value="kontrole_tabi" ${current.reg_type === "kontrole_tabi" ? "selected" : ""}>Kontrole Tabi İlaç</option>
            </select>
          </div>
        </div>
        <label class="check-row" style="margin-bottom:8px;">
          <input id="prod-cold" type="checkbox" ${current.cold_chain ? "checked" : ""}>
          <span>❄ Soğuk Zincir (+2 / +8 °C)</span>
        </label>
        <div class="field">
          <label>Alternatif Barkodlar</label>
          <div class="pills" style="margin-bottom:6px;">
            ${current.barcodes.length
              ? current.barcodes.map((bc) => `
                  <span class="badge badge-neutral mono">
                    ${esc(bc)}
                    <button type="button" class="rem-bc" data-bc="${esc(bc)}" style="border:none;background:none;cursor:pointer;font-weight:700;padding:0 2px;color:var(--error);" title="Kaldır">×</button>
                  </span>
                `).join("")
              : `<span class="soft" style="font-size:12.5px;">Alternatif barkod tanımlı değil</span>`}
          </div>
          <div style="display:flex;gap:8px;">
            <input id="prod-add-bc" type="text" placeholder="Yeni alternatif barkod...">
            <button id="prod-add-bc-btn" type="button" class="btn btn-outline">Ekle</button>
          </div>
        </div>
      `;

      slot.querySelectorAll(".rem-bc").forEach((b) => {
        b.onclick = async () => {
          try {
            const res = await apiFetch(`/api/products/${encodeURIComponent(current.key)}`, {
              method: "PATCH",
              body: { remove_barcode: b.dataset.bc },
            });
            current = res.product;
            toast("Alternatif barkod kaldırıldı", "ok");
            renderBody(root);
          } catch (e) {
            toast(e.message, "error");
          }
        };
      });

      slot.querySelector("#prod-add-bc-btn").onclick = async () => {
        const bc = slot.querySelector("#prod-add-bc").value.trim();
        if (!bc) return;
        try {
          const res = await apiFetch(`/api/products/${encodeURIComponent(current.key)}`, {
            method: "PATCH",
            body: {
              name: slot.querySelector("#prod-name").value.trim(),
              kind: slot.querySelector("#prod-kind").value,
              reg_type: slot.querySelector("#prod-reg").value,
              cold_chain: slot.querySelector("#prod-cold").checked,
              grp: slot.querySelector("#prod-grp").value.trim(),
              company: slot.querySelector("#prod-company").value.trim(),
              add_barcode: bc,
            },
          });
          current = res.product;
          toast("Alternatif barkod eklendi", "ok");
          renderBody(root);
        } catch (e) {
          toast(e.message, "error");
        }
      };
    };

    openModal({
      title: "Ürün Düzenle",
      body: "",
      onMount: (root) => renderBody(root),
      onClose: () => { load().catch(() => {}); },
      actions: [
        { label: "Kapat", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Kaydet",
          className: "btn-primary",
          onClick: async (root, close) => {
            try {
              await apiFetch(`/api/products/${encodeURIComponent(current.key)}`, {
                method: "PATCH",
                body: {
                  name: root.querySelector("#prod-name").value.trim(),
                  kind: root.querySelector("#prod-kind").value,
                  reg_type: root.querySelector("#prod-reg").value,
                  cold_chain: root.querySelector("#prod-cold").checked,
                  grp: root.querySelector("#prod-grp").value.trim(),
                  company: root.querySelector("#prod-company").value.trim(),
                },
              });
              toast("Ürün güncellendi", "ok");
              close();
              await load();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  function renderWizardBody() {
    const modeBar = `
      <div class="soft" style="font-size:12.5px;margin-bottom:12px;">
        Excel/CSV içindeki yeni ürünleri kataloğa ekler; mevcut ürünlerin ürün adı, firma, grup, tür ve mevzuat bilgilerini günceller.
      </div>
    `;

    const stepBar = `
      <div class="steps" style="margin-bottom:14px;">
        <span class="step-chip ${wizStep === 1 ? "active" : "done"}">1. Dosya Seç</span>
        <span class="step-chip ${wizStep === 2 ? "active" : wizStep > 2 ? "done" : ""}">2. Sayfa &amp; Sütun Eşleştir</span>
        <span class="step-chip ${wizStep === 3 ? "active" : ""}">3. Kontrol &amp; Uygula</span>
      </div>
    `;

    if (wizStep === 1) {
      return `
        ${modeBar}
        ${stepBar}
        <div id="cat-dropzone" class="dropzone">
          <p style="margin:0 0 6px;font-weight:600;font-size:15px;">Ürün kataloğu dosyasını buraya sürükleyin</p>
          <p class="soft" style="margin:0 0 6px;font-size:13px;">Desteklenen formatlar: .xlsx, .xlsm, .csv (en fazla ${esc(ctx.config.max_upload_mb || 20)} MB)</p>
          <p class="soft" style="margin:0 0 14px;font-size:12px;">Çok sayfalı Excel listelerinde veri sayfası otomatik algılanır.</p>
          <input id="cat-file" type="file" accept=".xlsx,.xlsm,.csv" class="hidden">
          <button id="cat-pick-btn" type="button" class="btn btn-primary">${icons.upload} Dosya Seç</button>
        </div>
      `;
    }

    if (wizStep === 2 && previewData) {
      const headers = previewData.headers || [];
      const sheets = previewData.sheets || [];
      return `
        ${modeBar}
        ${stepBar}
        <div class="alert alert-info" style="margin-bottom:12px;">
          <span>Dosya: <strong>${esc(previewData.filename)}</strong> · Sayfa satırı: ~${fmtNum(previewData.total_rows)}</span>
          <button id="cat-wiz-reset" type="button" class="btn btn-sm btn-ghost">Farklı Dosya Seç</button>
        </div>

        <div class="form-row" style="margin-bottom:12px;">
          <div class="field" style="flex:1.4;">
            <label for="cat-sheet">Excel Sayfası</label>
            <select id="cat-sheet" ${sheets.length <= 1 ? "disabled" : ""}>
              ${sheets.map((s) => `<option value="${esc(s.name)}" ${s.name === sheetName ? "selected" : ""}>${esc(s.name)} (~${fmtNum(s.rows)} satır)</option>`).join("")}
            </select>
          </div>
          <div class="field" style="flex:0 0 140px;">
            <label for="cat-header-row">Başlık Satırı</label>
            <input id="cat-header-row" type="number" min="1" max="50" value="${esc(headerRow)}">
          </div>
          <div class="field" style="flex:1.2;">
            <label for="cat-default-kind">Varsayılan Ürün Türü</label>
            <select id="cat-default-kind">
              <option value="urun" ${defaultKind === "urun" ? "selected" : ""}>Ürün (Düz barkod / adet)</option>
              <option value="ilac" ${defaultKind === "ilac" ? "selected" : ""}>İlaç (Karekod zorunlu)</option>
            </select>
          </div>
        </div>

        <div class="grid-3" style="margin-bottom:14px;">
          ${CATALOG_FIELDS.map((f) => `
            <div class="field">
              <label for="cat-map-${f.key}">${esc(f.label)}</label>
              <select id="cat-map-${f.key}" class="cat-map-sel" data-field="${f.key}">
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
          <button id="cat-dry-btn" type="button" class="btn btn-primary">Kontrol Et (Önizleme)</button>
        </div>
      `;
    }

    if (wizStep === 3 && dryResult) {
      const errs = dryResult.errors || [];
      const changes = dryResult.preview_changes || [];
      const kpis = `
        <div class="kpi-card"><div class="kpi-label">Yeni Ürün</div><div class="kpi-value" style="color:var(--ok);">${fmtNum(dryResult.new_count)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Güncellenecek</div><div class="kpi-value" style="color:var(--primary);">${fmtNum(dryResult.update_count)}</div></div>
        <div class="kpi-card"><div class="kpi-label">Hatalı Satır</div><div class="kpi-value" style="color:${dryResult.error_count ? "var(--error)" : "var(--ok)"};">${fmtNum(dryResult.error_count)}</div></div>
      `;

      return `
        ${modeBar}
        ${stepBar}
        <div class="grid-3" style="margin-bottom:14px;">${kpis}</div>

        ${dryResult.duplicates_in_file ? `
          <div class="alert alert-info" style="margin-bottom:12px;">
            Dosyada tekrar eden <strong>${fmtNum(dryResult.duplicates_in_file)}</strong> barkod satırı son satır esas alınarak birleştirildi.
          </div>
        ` : ""}

        ${changes.length ? `
          <div class="table-wrap" style="max-height:220px;overflow-y:auto;margin-bottom:12px;">
            <table>
              <thead>
                <tr>
                  <th>Barkod</th>
                  <th>Ürün Adı</th>
                  <th>İşlem</th>
                </tr>
              </thead>
              <tbody>
                ${changes.map((c) => `
                  <tr>
                    <td class="mono">${esc(c.key)}</td>
                    <td>${esc(c.name)}</td>
                    <td>${c.action === "new" ? `<span class="badge badge-ok">Yeni</span>` : `<span class="badge badge-neutral">Güncelle</span>`}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : ""}

        ${dryResult.error_count ? `
          <div class="alert alert-error" style="margin-bottom:12px;">
            <span><strong>${dryResult.error_count} hatalı satır bulundu.</strong> Atlayarak devam edebilir veya hata raporunu indirebilirsiniz.</span>
            ${dryResult.error_report ? `<button id="cat-dl-err" type="button" class="btn btn-sm btn-outline">${icons.download} Hata Raporu</button>` : ""}
          </div>
          <div class="table-wrap" style="max-height:180px;overflow-y:auto;margin-bottom:12px;">
            <table>
              <thead><tr><th>Satır</th><th>Barkod</th><th>Neden</th></tr></thead>
              <tbody>
                ${errs.map((e) => `<tr><td class="num">${e.row}</td><td class="mono">${esc(e.barcode || "—")}</td><td>${esc(e.reason)}</td></tr>`).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="alert alert-ok" style="margin-bottom:12px;">Tüm satırlar doğrulandı, hata bulunamadı.</div>`}

        <div class="form-actions" style="justify-content:space-between;">
          <button id="cat-back-2" type="button" class="btn btn-outline">Geri (Eşleştirmeyi Düzenle)</button>
          <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;">
            ${dryResult.error_count ? `<label class="check-row"><input id="cat-skip-err" type="checkbox" ${skipErrors ? "checked" : ""}> Hatalı satırları atla</label>` : ""}
            <button id="cat-save-btn" type="button" class="btn btn-primary">Kataloğa Kaydet</button>
          </div>
        </div>
      `;
    }
    return "";
  }

  function bindWizardEvents() {
    const closeBtn = container.querySelector("#cat-wiz-close");
    if (closeBtn) closeBtn.onclick = () => { wizardOpen = false; draw(); };

    const dropzone = container.querySelector("#cat-dropzone");
    const fileInput = container.querySelector("#cat-file");
    const pickBtn = container.querySelector("#cat-pick-btn");
    if (dropzone && fileInput) {
      const uploadFile = async (file) => {
        if (!file) return;
        const fd = new FormData();
        fd.append("file", file);
        pickBtn.disabled = true;
        pickBtn.textContent = "Okunuyor...";
        try {
          previewData = await apiFetch("/api/products/import/preview", { method: "POST", body: fd, isForm: true });
          sheetName = previewData.sheet_name || "";
          headerRow = previewData.header_row || 1;
          mapping = { ...(previewData.mapping || {}) };
          skipErrors = false;
          wizStep = 2;
          draw();
        } catch (e) {
          toast(e.message, "error");
          pickBtn.disabled = false;
          pickBtn.innerHTML = `${icons.upload} Dosya Seç`;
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

    const resetBtn = container.querySelector("#cat-wiz-reset");
    if (resetBtn) resetBtn.onclick = () => resetWizard(true);

    const sheetSel = container.querySelector("#cat-sheet");
    if (sheetSel && previewData) {
      sheetSel.onchange = async () => {
        try {
          const next = await apiFetch("/api/products/import/preview", {
            method: "POST",
            body: { file_id: previewData.file_id, sheet_name: sheetSel.value },
          });
          previewData = { ...previewData, ...next };
          sheetName = previewData.sheet_name || sheetSel.value;
          headerRow = previewData.header_row || 1;
          mapping = { ...(previewData.mapping || {}) };
          draw();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    }

    const hdrIn = container.querySelector("#cat-header-row");
    if (hdrIn && previewData) {
      hdrIn.onchange = async () => {
        const val = Math.max(1, Number(hdrIn.value || 1));
        try {
          const next = await apiFetch("/api/products/import/preview", {
            method: "POST",
            body: { file_id: previewData.file_id, sheet_name: sheetName, header_row: val },
          });
          previewData = { ...previewData, ...next };
          headerRow = previewData.header_row || val;
          mapping = { ...(previewData.mapping || {}) };
          draw();
        } catch (e) {
          toast(e.message, "error");
          hdrIn.value = headerRow;
        }
      };
    }

    const defKindSel = container.querySelector("#cat-default-kind");
    if (defKindSel) {
      defKindSel.onchange = () => { defaultKind = defKindSel.value; };
    }

    const dryBtn = container.querySelector("#cat-dry-btn");
    if (dryBtn && previewData) {
      dryBtn.onclick = async () => {
        headerRow = Math.max(1, Number(container.querySelector("#cat-header-row").value || 1));
        if (defKindSel) defaultKind = defKindSel.value;
        const nextMap = {};
        container.querySelectorAll(".cat-map-sel").forEach((sel) => {
          if (sel.value !== "") nextMap[sel.dataset.field] = Number(sel.value);
        });
        mapping = nextMap;
        dryBtn.disabled = true;
        dryBtn.textContent = "Kontrol ediliyor...";
        try {
          dryResult = await apiFetch("/api/products/import", {
            method: "POST",
            body: {
              file_id: previewData.file_id,
              sheet_name: sheetName || null,
              header_row: headerRow,
              mapping,
              mode: "upsert",
              default_kind: defaultKind,
              dry_run: true,
            },
          });
          wizStep = 3;
          draw();
        } catch (e) {
          toast(e.message, "error");
          dryBtn.disabled = false;
          dryBtn.textContent = "Kontrol Et (Önizleme)";
        }
      };
    }

    const backBtn = container.querySelector("#cat-back-2");
    if (backBtn) backBtn.onclick = () => { wizStep = 2; draw(); };
    const dlErr = container.querySelector("#cat-dl-err");
    if (dlErr) {
      dlErr.onclick = () => downloadFile(dryResult.error_report, "katalog_hatali_satirlar.xlsx").catch((e) => toast(e.message, "error"));
    }
    const skipChk = container.querySelector("#cat-skip-err");
    if (skipChk) skipChk.onchange = () => { skipErrors = skipChk.checked; };

    const saveBtn = container.querySelector("#cat-save-btn");
    if (saveBtn && previewData) {
      saveBtn.onclick = async () => {
        saveBtn.disabled = true;
        saveBtn.textContent = "Kaydediliyor...";
        try {
          const res = await apiFetch("/api/products/import", {
            method: "POST",
            body: {
              file_id: previewData.file_id,
              sheet_name: sheetName || null,
              header_row: headerRow,
              mapping,
              mode: "upsert",
              default_kind: defaultKind,
              skip_errors: skipErrors,
            },
          });
          toast(`Katalog aktarıldı (${fmtNum(res.new_count)} yeni, ${fmtNum(res.update_count)} güncellenen)`, "ok");
          wizardOpen = false;
          wizStep = 1;
          previewData = null;
          dryResult = null;
          offset = 0;
          await load();
        } catch (e) {
          toast(e.message, "error");
          saveBtn.disabled = false;
          saveBtn.textContent = "Kataloğa Kaydet";
        }
      };
    }
  }

  function draw() {
    const items = data.items || [];
    const total = data.total || 0;

    container.innerHTML = `
      ${wizardOpen ? `
        <div class="card" style="margin-bottom:16px;">
          <div class="card-head">
            <h3 class="card-title">Toplu Ürün Kataloğu Yükleme</h3>
            <button id="cat-wiz-close" type="button" class="btn btn-sm btn-ghost">Kapat</button>
          </div>
          ${renderWizardBody()}
        </div>
      ` : ""}

      <div class="card">
        <div class="card-head" style="gap:10px;flex-wrap:wrap;">
          <div>
            <h3 class="card-title">Ürün Kataloğu (${fmtNum(total)})</h3>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button id="prod-bulk-del" type="button" class="btn btn-sm btn-danger hidden">Seçilenleri Sil (<span id="prod-bulk-del-cnt">0</span>)</button>
            <button id="prod-add-btn" type="button" class="btn btn-sm btn-primary">${icons.plus} Yeni Ürün</button>
            <button id="prod-bulk-toggle" type="button" class="btn btn-sm ${wizardOpen ? "btn-primary" : "btn-outline"}">${icons.upload} Toplu Yükle</button>
            <button id="prod-export-btn" type="button" class="btn btn-sm btn-outline">${icons.download} Excel İndir</button>
            <button id="prod-refresh" type="button" class="btn btn-sm btn-outline">${icons.refresh} Yenile</button>
          </div>
        </div>

        <div class="form-row" style="margin-bottom:14px;">
          <div class="field" style="flex:2;">
            <input id="prod-q" type="search" aria-label="Ürün kataloğunda ara" value="${esc(q)}" placeholder="Barkod, ürün adı, firma, grup veya alt barkod ara...">
          </div>
          <button id="prod-search-btn" type="button" class="btn btn-outline">Ara</button>
          <div class="field" style="flex:0 0 135px;">
            <select id="prod-kind-filter" aria-label="Ürün türü filtresi">
              <option value="" ${kind === "" ? "selected" : ""}>Tüm Türler</option>
              <option value="ilac" ${kind === "ilac" ? "selected" : ""}>İlaç</option>
              <option value="urun" ${kind === "urun" ? "selected" : ""}>Ürün</option>
            </select>
          </div>
          <div class="field" style="flex:0 0 175px;">
            <select id="prod-special-filter" aria-label="Mevzuat ve soğuk zincir filtresi">
              <option value="" ${specialFilter === "" ? "selected" : ""}>Tüm Mevzuat Sınıfları</option>
              <option value="special" ${specialFilter === "special" ? "selected" : ""}>Özel Reçete &amp; Soğuk Zincir</option>
              <option value="cold_chain" ${specialFilter === "cold_chain" ? "selected" : ""}>❄ Sadece Soğuk Zincir</option>
              <option value="kirmizi" ${specialFilter === "kirmizi" ? "selected" : ""}>Kırmızı Reçete</option>
              <option value="yesil" ${specialFilter === "yesil" ? "selected" : ""}>Yeşil Reçete</option>
              <option value="mor" ${specialFilter === "mor" ? "selected" : ""}>Mor Reçete</option>
              <option value="turuncu" ${specialFilter === "turuncu" ? "selected" : ""}>Turuncu Reçete</option>
              <option value="kontrole_tabi" ${specialFilter === "kontrole_tabi" ? "selected" : ""}>Kontrole Tabi</option>
            </select>
          </div>
        </div>

        ${items.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th style="width:36px;text-align:center;"><input id="prod-select-all" type="checkbox" aria-label="Tümünü seç"></th>
                  <th>Barkod</th>
                  <th>Ürün Adı / Firma</th>
                  <th>Tür &amp; Mevzuat</th>
                  <th class="td-right">İşlem</th>
                </tr>
              </thead>
              <tbody>
                ${items.map((p) => {
                  const subMeta = [p.company, p.grp].filter(Boolean).join(" · ");
                  const regBadges = renderRegBadges(p.reg_type, p.cold_chain);
                  const isSel = selectedKeys.has(p.key);
                  return `
                    <tr>
                      <td style="text-align:center;"><input type="checkbox" class="prod-row-chk" data-key="${esc(p.key)}" ${isSel ? "checked" : ""} aria-label="Ürünü seç"></td>
                      <td class="mono">${esc(p.key)}</td>
                      <td>
                        <strong>${esc(p.name || "—")}</strong>
                        ${subMeta ? `<div class="soft" style="font-size:12px;">${esc(subMeta)}</div>` : ""}
                      </td>
                      <td>
                        <div class="pills" style="gap:4px;">
                          ${p.kind === "ilac" ? `<span class="badge badge-primary">İlaç</span>` : `<span class="badge badge-neutral">Ürün</span>`}
                          ${regBadges}
                        </div>
                      </td>
                      <td class="td-actions">
                        <button type="button" class="btn btn-sm btn-outline prod-edit" data-key="${esc(p.key)}">Düzenle</button>
                        <button type="button" class="btn btn-sm btn-ghost prod-del" data-key="${esc(p.key)}" style="color:var(--error);">Sil</button>
                      </td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
          <div class="pager">
            <span>Toplam ${fmtNum(total)} ürün (${offset + 1}-${Math.min(offset + items.length, total)})</span>
            <div style="display:flex;gap:6px;">
              <button id="prod-prev" type="button" class="btn btn-sm btn-outline" ${offset === 0 ? "disabled" : ""}>Önceki</button>
              <button id="prod-next" type="button" class="btn btn-sm btn-outline" ${offset + limit >= total ? "disabled" : ""}>Sonraki</button>
            </div>
          </div>
        ` : `<div class="empty-state">Kayıtlı ürün bulunamadı.</div>`}
      </div>
    `;

    if (wizardOpen) bindWizardEvents();

    container.querySelector("#prod-add-btn").onclick = openCreateModal;
    container.querySelector("#prod-bulk-toggle").onclick = () => {
      wizardOpen = !wizardOpen;
      draw();
    };
    container.querySelector("#prod-export-btn").onclick = () => {
      const qs = new URLSearchParams();
      if (q.trim()) qs.set("q", q.trim());
      if (kind) qs.set("kind", kind);
      applySpecialFilterParams(qs);
      const qStr = qs.toString() ? `?${qs.toString()}` : "";
      downloadFile(`/api/products/export${qStr}`, "urun_katalogu.xlsx").catch((e) => toast(e.message, "error"));
    };

    const qIn = container.querySelector("#prod-q");
    const debouncedSearch = debounce(() => {
      q = qIn.value;
      offset = 0;
      load({ keepFocus: true }).catch((e) => toast(e.message, "error"));
    }, 300);
    container.querySelector("#prod-refresh").onclick = () => load();
    container.querySelector("#prod-search-btn").onclick = () => { q = qIn.value; offset = 0; load(); };
    qIn.addEventListener("input", debouncedSearch);
    qIn.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { q = qIn.value; offset = 0; load({ keepFocus: true }); }
    });
    container.querySelector("#prod-kind-filter").onchange = (e) => { kind = e.target.value; offset = 0; load(); };
    container.querySelector("#prod-special-filter").onchange = (e) => { specialFilter = e.target.value; offset = 0; load(); };
    container.querySelectorAll(".prod-edit").forEach((b) => {
      b.onclick = () => openEditModal(items.find((x) => x.key === b.dataset.key));
    });

    const bulkDelBtn = container.querySelector("#prod-bulk-del");
    const bulkDelCnt = container.querySelector("#prod-bulk-del-cnt");
    const selectAllChk = container.querySelector("#prod-select-all");
    const rowChks = Array.from(container.querySelectorAll(".prod-row-chk"));

    const syncSelectionUi = () => {
      const cnt = selectedKeys.size;
      if (bulkDelBtn && bulkDelCnt) {
        bulkDelCnt.textContent = String(cnt);
        bulkDelBtn.classList.toggle("hidden", cnt === 0);
      }
      if (selectAllChk) {
        const allChecked = rowChks.length > 0 && rowChks.every((c) => selectedKeys.has(c.dataset.key));
        const someChecked = rowChks.some((c) => selectedKeys.has(c.dataset.key));
        selectAllChk.checked = allChecked;
        selectAllChk.indeterminate = !allChecked && someChecked;
      }
    };
    syncSelectionUi();

    if (selectAllChk) {
      selectAllChk.onchange = () => {
        rowChks.forEach((c) => {
          c.checked = selectAllChk.checked;
          if (selectAllChk.checked) selectedKeys.add(c.dataset.key);
          else selectedKeys.delete(c.dataset.key);
        });
        syncSelectionUi();
      };
    }

    rowChks.forEach((c) => {
      c.onchange = () => {
        if (c.checked) selectedKeys.add(c.dataset.key);
        else selectedKeys.delete(c.dataset.key);
        syncSelectionUi();
      };
    });

    container.querySelectorAll(".prod-del").forEach((b) => {
      b.onclick = async () => {
        const prod = items.find((x) => x.key === b.dataset.key);
        const key = b.dataset.key;
        const label = prod?.name ? `${prod.name} (${key})` : key;
        const okDel = await confirmModal(
          "Ürünü Katalogdan Sil",
          `${label} ürününü ve alternatif barkodlarını katalogdan silmek istiyor musunuz? (Geçmiş sayım ve stok kayıtları korunur.)`,
          "Sil",
          true,
        );
        if (!okDel) return;
        try {
          if (key.includes("/")) {
            await apiFetch("/api/products/bulk-delete", { method: "POST", body: { keys: [key] } });
          } else {
            await apiFetch(`/api/products/${encodeURIComponent(key)}`, { method: "DELETE" });
          }
          toast("Ürün katalogdan silindi", "ok");
          if (items.length === 1 && offset > 0) {
            offset = Math.max(0, offset - limit);
          }
          await load();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });

    if (bulkDelBtn) {
      bulkDelBtn.onclick = async () => {
        const keys = Array.from(selectedKeys);
        if (!keys.length) return;
        const okDel = await confirmModal(
          "Seçili Ürünleri Sil",
          `Seçilen ${fmtNum(keys.length)} ürünü ve alternatif barkodlarını katalogdan kalıcı olarak silmek istiyor musunuz?`,
          "Seçilenleri Sil",
          true,
        );
        if (!okDel) return;
        try {
          const res = await apiFetch("/api/products/bulk-delete", {
            method: "POST",
            body: { keys },
          });
          toast(`${fmtNum(res.deleted)} ürün katalogdan silindi`, "ok");
          if (keys.length >= items.length && offset > 0) {
            offset = Math.max(0, offset - limit);
          }
          await load();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    }
    const prev = container.querySelector("#prod-prev");
    const next = container.querySelector("#prod-next");
    if (prev) prev.onclick = () => { offset = Math.max(0, offset - limit); load(); };
    if (next) next.onclick = () => { offset += limit; load(); };
  }

  container.innerHTML = renderSkeleton("table");
  try {
    await load();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
