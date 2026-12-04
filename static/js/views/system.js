import { apiFetch, downloadFile } from "../api.js";
import { confirmModal, debounce, esc, fmtBytes, fmtDateTime, icons, renderSkeleton, toast } from "../ui.js";

export async function render(container, ctx) {
  ctx.setTitle("Sistem, Ayarlar & Yedekleme");
  container.innerHTML = renderSkeleton("table");

  let tab = "settings"; // settings | backups | audit
  let settings = {};
  let backups = [];
  let audits = [];
  let syncStatus = null;
  let integrityReport = null;
  let auditLimit = 100;
  let auditQuery = "";

  async function loadAll() {
    const auditQs = new URLSearchParams({ limit: String(auditLimit) });
    if (auditQuery.trim()) auditQs.set("q", auditQuery.trim());
    const [sRes, bRes, aRes, syncRes] = await Promise.all([
      apiFetch("/api/settings"),
      apiFetch("/api/backups"),
      apiFetch(`/api/audit?${auditQs.toString()}`),
      apiFetch("/api/backups/sync-status"),
    ]);
    settings = sRes.settings || {};
    backups = bRes.backups || [];
    audits = aRes.items || [];
    syncStatus = syncRes.sync || null;
    draw();
  }

  async function loadAuditsOnly() {
    const auditQs = new URLSearchParams({ limit: String(auditLimit) });
    if (auditQuery.trim()) auditQs.set("q", auditQuery.trim());
    const aRes = await apiFetch(`/api/audit?${auditQs.toString()}`);
    audits = aRes.items || [];
    const tbody = container.querySelector("#audit-tbody");
    if (tbody) tbody.innerHTML = renderAuditRows();
  }

  function renderAuditRows() {
    if (!audits.length) {
      return `<tr><td colspan="4" class="muted">Kayıt bulunamadı.</td></tr>`;
    }
    return audits.map((a) => `
      <tr>
        <td class="soft num" style="font-size:12px;white-space:nowrap;">${esc(fmtDateTime(a.created_at))}</td>
        <td><strong>${esc(a.username || "sistem")}</strong></td>
        <td><span class="badge badge-neutral mono">${esc(a.action)}</span></td>
        <td class="muted">${esc(a.detail || "—")}</td>
      </tr>
    `).join("");
  }

  function formatScheduleLabel(mode, hours) {
    if (mode === "even_hours") return "Çift saat başlarında (00:00, 02:00, …, 22:00)";
    if (mode === "odd_hours") return "Tek saat başlarında (01:00, 03:00, …, 23:00)";
    return hours > 0 ? `Her ${hours} saatte bir` : "Kapalı";
  }

  function renderSettingsTab() {
    const mode = settings.auto_backup_mode || "interval";
    const detected = (syncStatus && syncStatus.detected_drive_dirs) || [];
    return `
      <form id="settings-form" style="display:flex;flex-direction:column;gap:16px;">
        <div class="alert alert-info">
          Burada yapılan değişiklikler <strong>sayim_config.ini</strong> dosyasına kaydedilir ve sunucuyu yeniden başlatmadan anında geçerli olur.
        </div>

        <div class="card" style="background:var(--surface-alt);box-shadow:none;">
          <h4 style="margin:0 0 12px;font-size:14px;">Sayım Kuralları</h4>
          <div style="display:flex;flex-direction:column;gap:10px;">
            <label class="check-row">
              <input id="set-show-stock" type="checkbox" ${settings.show_stock_to_counter ? "checked" : ""}>
              <span>Sayımcılar okutma sırasında sistem stoğunu görsün</span>
            </label>
            <label class="check-row">
              <input id="set-req-dm" type="checkbox" ${settings.require_datamatrix_for_drugs ? "checked" : ""}>
              <span>İlaç olarak tanımlı ürünlerde düz barkodu reddet (karekod zorunlu)</span>
            </label>
            <label class="check-row">
              <input id="set-auto-lookup" type="checkbox" ${settings.auto_internet_lookup ? "checked" : ""}>
              <span>Katalogda olmayan barkod okutulduğunda internetten otomatik arayıp kataloğa kaydet</span>
            </label>
          </div>
          <div class="form-row" style="margin-top:12px;">
            <div class="field">
              <label for="set-max-qty">Tek Okutmada En Fazla Adet</label>
              <input id="set-max-qty" type="number" min="1" max="100000" value="${esc(settings.max_qty_per_scan ?? 999)}">
            </div>
            <div class="field">
              <label for="set-undo-min">Sayımcı Geri Alma Süresi (Dakika)</label>
              <input id="set-undo-min" type="number" min="0" max="1440" value="${esc(settings.undo_window_minutes ?? 30)}">
            </div>
            <div class="field">
              <label for="set-anom-qty">Anomali Yüksek Adet Eşiği</label>
              <input id="set-anom-qty" type="number" min="2" max="100000" value="${esc(settings.anomaly_high_qty ?? 50)}">
            </div>
          </div>
        </div>

        <div class="card" style="background:var(--surface-alt);box-shadow:none;">
          <h4 style="margin:0 0 12px;font-size:14px;">SKT &amp; Fark Toleransları</h4>
          <div class="form-row">
            <div class="field">
              <label for="set-exp-policy">SKT Geçmiş İlaç Politikası</label>
              <select id="set-exp-policy">
                <option value="uyar" ${settings.expired_policy === "uyar" ? "selected" : ""}>Uyarı vererek kaydet (uyar)</option>
                <option value="reddet" ${settings.expired_policy === "reddet" ? "selected" : ""}>Okumayı reddet (reddet)</option>
              </select>
            </div>
            <div class="field">
              <label for="set-exp-days">SKT Yaklaşma Uyarı Eşiği (Gün)</label>
              <input id="set-exp-days" type="number" min="1" max="3650" value="${esc(settings.expiry_warn_days ?? 90)}">
            </div>
          </div>
          <div class="form-row" style="margin-top:12px;">
            <div class="field">
              <label for="set-tol-qty">Fark Toleransı (Adet)</label>
              <input id="set-tol-qty" type="number" min="0" max="100000" value="${esc(settings.diff_tolerance_qty ?? 0)}">
            </div>
            <div class="field">
              <label for="set-tol-pct">Fark Toleransı (%)</label>
              <input id="set-tol-pct" type="number" step="0.1" min="0" max="100" value="${esc(settings.diff_tolerance_pct ?? 0)}">
            </div>
          </div>
        </div>

        <div class="card" style="background:var(--surface-alt);box-shadow:none;">
          <h4 style="margin:0 0 12px;font-size:14px;">Stok İçe Aktarma, Rapor &amp; Yedekleme</h4>
          <div class="form-row">
            <div class="field">
              <label for="set-dup-policy">Stok Dosyasında Mükerrer Barkod Politikası</label>
              <select id="set-dup-policy">
                <option value="topla" ${settings.stock_dup_policy === "topla" ? "selected" : ""}>Miktarları topla (topla)</option>
                <option value="son" ${settings.stock_dup_policy === "son" ? "selected" : ""}>Son satırı al (son)</option>
                <option value="hata" ${settings.stock_dup_policy === "hata" ? "selected" : ""}>Hata olarak raporla (hata)</option>
              </select>
            </div>
            <div class="field">
              <label for="set-backup-keep">Yerelde Saklanacak Yedek Sayısı</label>
              <input id="set-backup-keep" type="number" min="1" max="100" value="${esc(settings.backup_keep ?? 14)}">
            </div>
          </div>

          <div class="form-row" style="margin-top:12px;">
            <div class="field">
              <label for="set-auto-backup-mode">Otomatik Yedekleme Zamanlaması</label>
              <select id="set-auto-backup-mode">
                <option value="even_hours" ${mode === "even_hours" ? "selected" : ""}>Çift saat başlarında (00:00, 02:00, …, 22:00)</option>
                <option value="odd_hours" ${mode === "odd_hours" ? "selected" : ""}>Tek saat başlarında (01:00, 03:00, …, 23:00)</option>
                <option value="interval" ${mode === "interval" ? "selected" : ""}>Saat aralığına göre (interval)</option>
              </select>
            </div>
            <div class="field">
              <label for="set-auto-backup-hrs">Aralık Modu İçin Saat (0=Kapalı)</label>
              <input id="set-auto-backup-hrs" type="number" min="0" max="720" value="${esc(settings.auto_backup_hours ?? 0)}" ${mode !== "interval" ? "disabled" : ""}>
            </div>
            <div class="field">
              <label for="set-sync-keep">Google Drive'da Saklanacak Yedek</label>
              <input id="set-sync-keep" type="number" min="1" max="200" value="${esc(settings.backup_sync_keep ?? 14)}">
            </div>
          </div>

          <div class="form-row" style="margin-top:12px;align-items:flex-end;">
            <div class="field" style="flex:2;">
              <label for="set-sync-dir">Google Drive / Harici Yedek Klasörü (Boş = Kapalı)</label>
              <input id="set-sync-dir" type="text" maxlength="500" placeholder="Örn: G:\\Drive'ım\\SayimYedekleri" value="${esc(settings.backup_sync_dir ?? "")}">
            </div>
            <div class="field" style="flex:0 0 auto;">
              <button id="test-sync-dir-btn" type="button" class="btn btn-outline">Klasörü Test Et</button>
            </div>
          </div>
          ${detected.length ? `
            <div style="margin-top:8px;display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
              <span class="soft" style="font-size:12px;">Algılanan Google Drive:</span>
              ${detected.map((d) => `
                <button type="button" class="btn btn-sm btn-ghost use-drive-dir" data-path="${esc(d.suggested)}" style="font-size:12px;border:1px solid var(--border);">
                  ${esc(d.suggested)}
                </button>
              `).join("")}
            </div>
          ` : `
            <div class="soft" style="font-size:12px;margin-top:6px;">
              İpucu: Google Drive Masaüstü kuruluysa <code>G:\\Drive'ım\\SayimYedekleri</code> gibi senkron klasörünüzü yazıp <strong>Klasörü Test Et</strong> ile doğrulayabilirsiniz.
            </div>
          `}

          <label class="check-row" style="margin-top:12px;">
            <input id="set-detail-sheet" type="checkbox" ${settings.export_detail_sheet ? "checked" : ""}>
            <span>Excel raporuna ham "Okutmalar" sayfasını ekle</span>
          </label>
        </div>

        <div class="form-actions">
          <button id="settings-save-btn" type="submit" class="btn btn-primary btn-lg">Ayarları Kaydet ve Uygula</button>
        </div>
      </form>
    `;
  }

  function renderBackupsTab() {
    const ic = integrityReport;
    const ss = syncStatus;
    const schedLabel = ss ? formatScheduleLabel(ss.auto_backup_mode, ss.auto_backup_hours) : "—";
    const syncBadge = !ss || !ss.enabled
      ? `<span class="badge badge-neutral">Tanımlı Değil</span>`
      : ss.dir_writable
        ? `<span class="badge badge-ok">Hazır (${ss.synced_count} yedek)</span>`
        : `<span class="badge badge-warn">Erişim Bekleniyor</span>`;
    return `
      <div class="card" style="background:var(--surface-alt);box-shadow:none;margin-bottom:14px;">
        <div class="card-head" style="margin-bottom:6px;">
          <div>
            <h4 style="margin:0;font-size:14px;">Otomatik Yedekleme &amp; Google Drive Senkronu</h4>
            <div class="soft" style="font-size:12.5px;">
              Zamanlama: <strong>${esc(schedLabel)}</strong>
              ${ss && ss.next_scheduled_at ? ` · Sonraki planlı yedek: <strong class="mono">${esc(fmtDateTime(ss.next_scheduled_at))}</strong>` : ""}
            </div>
          </div>
          ${syncBadge}
        </div>
        <div class="soft" style="font-size:12.5px;">
          Hedef Klasör: ${ss && ss.backup_sync_dir ? `<code class="mono">${esc(ss.backup_sync_dir)}</code>` : `<em>Ayarlar sekmesinden Google Drive klasörünüzü tanımlayabilirsiniz.</em>`}
          ${ss && ss.latest_synced ? ` · Son kopyalanan: <span class="mono">${esc(ss.latest_synced.filename)}</span>` : ""}
          ${ss && ss.enabled && !ss.dir_writable && ss.error ? `<div style="color:var(--warn);margin-top:4px;">${esc(ss.error)}</div>` : ""}
        </div>
      </div>

      <div class="card" style="background:var(--surface-alt);box-shadow:none;margin-bottom:14px;">
        <div class="card-head" style="margin-bottom:${ic ? "10px" : "0"};">
          <div>
            <h4 style="margin:0;font-size:14px;">Veritabanı Bütünlük Kontrolü (PRAGMA integrity_check)</h4>
            <div class="soft" style="font-size:12.5px;">Aktif veritabanı ve yedek dosyalarının yapısal sağlığını doğrulayın.</div>
          </div>
          <button id="sys-integrity-btn" type="button" class="btn btn-sm btn-outline">${icons.its} Aktif Veritabanını Doğrula</button>
        </div>
        ${ic ? `
          <div class="alert ${ic.ok ? "alert-ok" : "alert-error"}">
            <div>
              <strong>${esc(ic.target)}:</strong> ${ic.ok ? "Bütünlük doğrulandı (OK)" : esc(ic.status)}
              <span class="soft" style="margin-left:8px;font-size:12px;">
                Boyut: ${fmtBytes(ic.size)} · Mod: ${esc(ic.journal_mode?.toUpperCase() || "—")} · Kontrol: ${esc(fmtDateTime(ic.checked_at))}
              </span>
            </div>
            ${ic.counts ? `<span class="mono" style="font-size:12px;">Oturum: ${ic.counts.count_sessions ?? 0} · Okutma: ${ic.counts.count_items ?? 0} · Ürün: ${ic.counts.products ?? 0}</span>` : ""}
          </div>
        ` : ""}
      </div>

      <div class="card-head">
        <div>
          <h3 class="card-title">Veritabanı Yedekleri</h3>
          <div class="soft" style="font-size:12.5px;">Oturum kapatıldığında ve zamanlanmış aralıkta otomatik yedek alınır; dilerseniz anlık yedek alabilir veya doğrulayabilirsiniz.</div>
        </div>
        <button id="backup-create-btn" type="button" class="btn btn-primary">${icons.plus} Şimdi Yedek Al</button>
      </div>
      ${backups.length ? `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Dosya Adı</th>
                <th>Tarih</th>
                <th class="td-right">Boyut</th>
                <th class="td-right">İşlemler</th>
              </tr>
            </thead>
            <tbody>
              ${backups.map((b) => `
                <tr>
                  <td class="mono"><strong>${esc(b.filename)}</strong></td>
                  <td class="soft num">${esc(fmtDateTime(b.created_at))}</td>
                  <td class="td-right num">${fmtBytes(b.size)}</td>
                  <td class="td-actions">
                    <button type="button" class="btn btn-sm btn-outline verify-backup" data-file="${esc(b.filename)}">Doğrula</button>
                    <button type="button" class="btn btn-sm btn-outline dl-backup" data-file="${esc(b.filename)}">${icons.download} İndir</button>
                    <button type="button" class="btn btn-sm btn-warn restore-backup" data-file="${esc(b.filename)}">${icons.undo} Geri Yükle</button>
                    <button type="button" class="btn btn-sm btn-ghost del-backup" data-file="${esc(b.filename)}" style="color:var(--error);">Sil</button>
                  </td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      ` : `<div class="empty-state">Henüz alınmış bir yedek bulunmuyor.</div>`}
    `;
  }

  function renderAuditTab() {
    return `
      <div class="card-head">
        <h3 class="card-title">İşlem Kayıtları (Audit Log)</h3>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <input id="audit-q" type="search" aria-label="İşlem kayıtlarında ara" value="${esc(auditQuery)}" placeholder="Kullanıcı, işlem veya detay ara..." style="width:240px;">
          <select id="audit-limit" aria-label="Kayıt sayısı limiti" style="width:120px;">
            <option value="100" ${auditLimit === 100 ? "selected" : ""}>Son 100</option>
            <option value="250" ${auditLimit === 250 ? "selected" : ""}>Son 250</option>
            <option value="500" ${auditLimit === 500 ? "selected" : ""}>Son 500</option>
          </select>
          <button id="audit-refresh" type="button" class="btn btn-sm btn-outline">${icons.refresh} Yenile</button>
        </div>
      </div>
      <div class="table-wrap" style="max-height:460px;overflow-y:auto;">
        <table>
          <thead>
            <tr><th>Zaman</th><th>Kullanıcı</th><th>İşlem</th><th>Detay</th></tr>
          </thead>
          <tbody id="audit-tbody">${renderAuditRows()}</tbody>
        </table>
      </div>
    `;
  }

  function draw() {
    container.innerHTML = `
      <div class="card">
        <div class="tabs" role="tablist" aria-label="Sistem ayarları sekmeleri">
          <button type="button" role="tab" aria-selected="${tab === "settings" ? "true" : "false"}" class="tab ${tab === "settings" ? "active" : ""}" data-tab="settings">Ayarlar</button>
          <button type="button" role="tab" aria-selected="${tab === "backups" ? "true" : "false"}" class="tab ${tab === "backups" ? "active" : ""}" data-tab="backups">Yedekleme &amp; Geri Yükleme (${backups.length})</button>
          <button type="button" role="tab" aria-selected="${tab === "audit" ? "true" : "false"}" class="tab ${tab === "audit" ? "active" : ""}" data-tab="audit">İşlem Kayıtları</button>
        </div>
        ${tab === "settings" ? renderSettingsTab() : tab === "backups" ? renderBackupsTab() : renderAuditTab()}
      </div>
    `;

    container.querySelectorAll(".tab").forEach((t) => {
      t.onclick = () => {
        tab = t.dataset.tab;
        draw();
      };
    });

    if (tab === "settings") {
      const modeSel = container.querySelector("#set-auto-backup-mode");
      const hrsInp = container.querySelector("#set-auto-backup-hrs");
      const syncDirInp = container.querySelector("#set-sync-dir");
      if (modeSel && hrsInp) {
        modeSel.onchange = () => {
          hrsInp.disabled = modeSel.value !== "interval";
        };
      }
      container.querySelectorAll(".use-drive-dir").forEach((btn) => {
        btn.onclick = () => {
          if (syncDirInp) syncDirInp.value = btn.dataset.path || "";
        };
      });
      const testSyncBtn = container.querySelector("#test-sync-dir-btn");
      if (testSyncBtn) {
        testSyncBtn.onclick = async () => {
          testSyncBtn.disabled = true;
          try {
            const res = await apiFetch("/api/backups/sync-test", {
              method: "POST",
              body: { backup_sync_dir: syncDirInp ? syncDirInp.value : "" },
            });
            toast(`${res.message}: ${res.path}`, "ok", 4500);
          } catch (err) {
            toast(err.message, "error");
          } finally {
            testSyncBtn.disabled = false;
          }
        };
      }

      const form = container.querySelector("#settings-form");
      form.onsubmit = async (e) => {
        e.preventDefault();
        const saveBtn = container.querySelector("#settings-save-btn");
        saveBtn.disabled = true;
        try {
          const payload = {
            show_stock_to_counter: container.querySelector("#set-show-stock").checked,
            require_datamatrix_for_drugs: container.querySelector("#set-req-dm").checked,
            auto_internet_lookup: container.querySelector("#set-auto-lookup").checked,
            max_qty_per_scan: Number(container.querySelector("#set-max-qty").value),
            undo_window_minutes: Number(container.querySelector("#set-undo-min").value),
            anomaly_high_qty: Number(container.querySelector("#set-anom-qty").value),
            expired_policy: container.querySelector("#set-exp-policy").value,
            expiry_warn_days: Number(container.querySelector("#set-exp-days").value),
            diff_tolerance_qty: Number(container.querySelector("#set-tol-qty").value),
            diff_tolerance_pct: Number(container.querySelector("#set-tol-pct").value),
            stock_dup_policy: container.querySelector("#set-dup-policy").value,
            backup_keep: Number(container.querySelector("#set-backup-keep").value),
            auto_backup_mode: modeSel.value,
            auto_backup_hours: Number(hrsInp.value),
            backup_sync_dir: syncDirInp.value.trim(),
            backup_sync_keep: Number(container.querySelector("#set-sync-keep").value),
            export_detail_sheet: container.querySelector("#set-detail-sheet").checked,
          };
          const res = await apiFetch("/api/settings", { method: "PATCH", body: payload });
          settings = res.settings || settings;
          const syncRes = await apiFetch("/api/backups/sync-status");
          syncStatus = syncRes.sync || syncStatus;
          if (ctx.reloadConfig) await ctx.reloadConfig();
          toast("Ayarlar kaydedildi ve anında uygulandı", "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          saveBtn.disabled = false;
        }
      };
    }

    if (tab === "backups") {
      const checkBtn = container.querySelector("#sys-integrity-btn");
      if (checkBtn) {
        checkBtn.onclick = async () => {
          checkBtn.disabled = true;
          try {
            const res = await apiFetch("/api/system/integrity");
            integrityReport = res.integrity;
            toast(integrityReport.ok ? "Aktif veritabanı bütünlüğü doğrulandı" : "Bütünlük uyarısı tespit edildi!", integrityReport.ok ? "ok" : "error");
            draw();
          } catch (e) {
            toast(e.message, "error");
            checkBtn.disabled = false;
          }
        };
      }

      container.querySelectorAll(".verify-backup").forEach((b) => {
        b.onclick = async () => {
          b.disabled = true;
          try {
            const res = await apiFetch(`/api/backups/${encodeURIComponent(b.dataset.file)}/verify`);
            integrityReport = res.integrity;
            toast(integrityReport.ok ? `${b.dataset.file} doğrulandı (OK)` : `${b.dataset.file} hatalı!`, integrityReport.ok ? "ok" : "error");
            draw();
          } catch (e) {
            toast(e.message, "error");
            b.disabled = false;
          }
        };
      });

      const createBtn = container.querySelector("#backup-create-btn");
      createBtn.onclick = async () => {
        createBtn.disabled = true;
        try {
          const res = await apiFetch("/api/backups", { method: "POST" });
          const sync = res.backup && res.backup.sync;
          if (sync && sync.enabled && sync.synced) {
            toast(`Yedek alındı ve Google Drive klasörüne kopyalandı: ${res.backup.filename}`, "ok", 4500);
          } else if (sync && sync.enabled && !sync.synced) {
            toast(`Yerel yedek alındı (${res.backup.filename}), ancak harici klasöre kopyalanamadı: ${sync.error}`, "warn", 6000);
          } else {
            toast(`Yedek alındı: ${res.backup.filename}`, "ok");
          }
          await loadAll();
        } catch (e) {
          toast(e.message, "error");
          createBtn.disabled = false;
        }
      };

      container.querySelectorAll(".dl-backup").forEach((b) => {
        b.onclick = () => {
          const f = b.dataset.file;
          downloadFile(`/api/backups/${encodeURIComponent(f)}`, f).catch((e) => toast(e.message, "error"));
        };
      });

      container.querySelectorAll(".restore-backup").forEach((b) => {
        b.onclick = async () => {
          const f = b.dataset.file;
          const okRes = await confirmModal(
            "Yedeği Geri Yükle",
            `"${f}" yedeğine geri dönülecek. Mevcut veritabanınızın güvenlik yedeği önce otomatik olarak alınır, ardından seçili yedek aktif hale getirilir. Devam edilsin mi?`,
            "Geri Yükle",
            true
          );
          if (!okRes) return;
          try {
            const res = await apiFetch(`/api/backups/${encodeURIComponent(f)}/restore`, {
              method: "POST",
            });
            toast(`Yedek geri yüklendi (önceki güvenlik yedeği: ${res.safety_backup})`, "ok", 5500);
            await loadAll();
          } catch (e) {
            toast(e.message, "error");
          }
        };
      });

      container.querySelectorAll(".del-backup").forEach((b) => {
        b.onclick = async () => {
          const f = b.dataset.file;
          const okDel = await confirmModal(
            "Yedeği Sil",
            `"${f}" yedek dosyasını kalıcı olarak silmek istiyor musunuz?`,
            "Sil",
            true
          );
          if (!okDel) return;
          try {
            await apiFetch(`/api/backups/${encodeURIComponent(f)}`, { method: "DELETE" });
            toast("Yedek silindi", "ok");
            await loadAll();
          } catch (e) {
            toast(e.message, "error");
          }
        };
      });
    }

    if (tab === "audit") {
      const debouncedAuditSearch = debounce(() => {
        loadAuditsOnly().catch((e) => toast(e.message, "error"));
      }, 300);
      container.querySelector("#audit-limit").onchange = (e) => {
        auditLimit = Number(e.target.value);
        loadAuditsOnly().catch((err) => toast(err.message, "error"));
      };
      container.querySelector("#audit-refresh").onclick = () => loadAuditsOnly().catch((e) => toast(e.message, "error"));
      container.querySelector("#audit-q").oninput = (e) => {
        auditQuery = e.target.value;
        debouncedAuditSearch();
      };
    }
  }

  try {
    await loadAll();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
