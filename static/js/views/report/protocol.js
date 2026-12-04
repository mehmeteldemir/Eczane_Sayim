import { apiFetch, downloadFile } from "../../api.js";
import { esc, fmtDate, fmtDateTime, fmtNum, openModal, toast } from "../../ui.js";
import { ZONE_STATUS_LABEL } from "./shared.js";

export async function openSignatureModal({ getSid, getRepData, ctx, onPrint }) {
  const sid = getSid();
  const repData = getRepData();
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
          onPrint();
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
                return `<button type="button" class="pill sig-role-pill ${activeRole === rk ? "active" : ""}" data-role="${esc(rk)}">${mark}${esc(lbl)}</button>`;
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

export async function printReport({ container, getSid, sessions, ctx, isDisposed }) {
  const sid = getSid();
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
    if (isDisposed()) return;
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
          const hasPng = typeof sg?.signature_data === "string" && sg.signature_data.startsWith("data:image/png;");
          return `
            <div class="print-sig-box">
              ${hasPng ? `<img class="print-sig-img" src="${esc(sg.signature_data)}" alt="İmza">` : `<div style="height:48px;"></div>`}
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
    if (!isDisposed()) toast(e.message, "error");
  } finally {
    if (printBtn) printBtn.disabled = false;
  }
}
