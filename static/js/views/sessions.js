import { apiFetch } from "../api.js";
import { confirmModal, esc, fmtDateTime, fmtNum, icons, openModal, renderSkeleton, toast } from "../ui.js";

const STATUS_BADGE = {
  acik: { label: "Açık", cls: "badge-ok" },
  kilitli: { label: "Kilitli", cls: "badge-warn" },
  kapali: { label: "Kapalı", cls: "badge-neutral" },
};

const DEFAULT_ZONES = [
  "Reçeteli Raf 1",
  "Reçeteli Raf 2",
  "Soğuk Zincir",
  "OTC / Dermokozmetik",
  "Kasa Arkası",
  "Depo",
];

export async function render(container, ctx) {
  ctx.setTitle("Sayım Oturumları");
  container.innerHTML = renderSkeleton("table");

  let sessions = [];
  let imports = [];
  let users = [];
  let pharmacies = [];
  let pharmacyFilter = ctx.activePharmacyId ? String(ctx.activePharmacyId) : "";

  async function loadAll() {
    const [sRes, iRes, uRes, pRes] = await Promise.all([
      apiFetch("/api/sessions"),
      apiFetch("/api/stock/imports"),
      apiFetch("/api/users"),
      apiFetch("/api/pharmacies"),
    ]);
    sessions = sRes.sessions || [];
    imports = iRes.imports || [];
    users = (uRes.users || []).filter((u) => u.active);
    pharmacies = pRes.pharmacies || [];
    if (ctx.setOpenSessionsCount) {
      ctx.setOpenSessionsCount(sessions.filter((s) => s.status === "acik").length);
    }
    if (pharmacyFilter && !pharmacies.some((p) => String(p.id) === pharmacyFilter)) {
      pharmacyFilter = "";
    }
    draw();
  }

  function renderStockOptions(selectedPhId, selectedStockId) {
    const pid = selectedPhId ? Number(selectedPhId) : null;
    const sorted = [...imports].sort((a, b) => {
      const aMatch = pid && a.pharmacy_id === pid ? 1 : 0;
      const bMatch = pid && b.pharmacy_id === pid ? 1 : 0;
      if (aMatch !== bMatch) return bMatch - aMatch;
      return b.id - a.id;
    });
    return `
      <option value="">Stok bağlantısı yok (serbest sayım)</option>
      ${sorted.map((im) => {
        const match = pid && im.pharmacy_id === pid;
        const phTag = im.pharmacy_name ? ` [${im.pharmacy_name}]` : "";
        return `<option value="${im.id}" ${Number(selectedStockId) === im.id ? "selected" : ""}>${match ? "★ " : ""}${esc(im.name)}${esc(phTag)} (${im.products} ürün)</option>`;
      }).join("")}
    `;
  }

  function openSessionModal(existing = null) {
    const isEdit = Boolean(existing);
    const assignedMap = new Map((existing?.users || []).map((u) => [u.id, { area: u.area || "", count_pass: u.count_pass || 1 }]));
    const activePharmacies = pharmacies.filter((p) => p.active || (isEdit && p.id === existing.pharmacy_id));
    const hasPharmacyChoices = activePharmacies.length > 0;
    const defaultPhId = existing?.pharmacy_id
      || (pharmacyFilter && activePharmacies.some((p) => String(p.id) === pharmacyFilter) ? Number(pharmacyFilter) : "");
    const lockPharmacy = isEdit && Boolean(existing.pharmacy_id) && existing.scans > 0;

    const body = `
      ${!hasPharmacyChoices && !isEdit ? `
        <div class="alert alert-warn">
          <span>Sayıma başlamak için önce en az bir aktif eczane kaydetmelisiniz.</span>
          <button type="button" id="sess-go-pharmacies" class="btn btn-sm btn-primary">Eczanelere Git</button>
        </div>
      ` : ""}
      <div class="form-row">
        <div class="field" style="flex:1;">
          <label for="sess-pharmacy">Eczane *</label>
          <select id="sess-pharmacy" required ${lockPharmacy || !hasPharmacyChoices ? "disabled" : ""}>
            <option value="">— Eczane Seçiniz —</option>
            ${activePharmacies.map((p) => `<option value="${p.id}" ${Number(defaultPhId) === p.id ? "selected" : ""}>${esc(p.name)} (${esc(p.district)}) — ${esc(p.pharmacist_name)}</option>`).join("")}
          </select>
          ${lockPharmacy ? `<small class="soft">Okutma başladığı için bağlı eczane değiştirilemez.</small>` : ""}
        </div>
        <div class="field" style="flex:1;">
          <label for="sess-name">Oturum Adı *</label>
          <input id="sess-name" type="text" required value="${esc(existing?.name || "")}" placeholder="ör. Kasım 2026 Genel Sayım">
        </div>
      </div>
      <div class="field">
        <label for="sess-stock">Karşılaştırılacak Stok Kaydı</label>
        <select id="sess-stock">
          ${renderStockOptions(defaultPhId, existing?.stock_import_id)}
        </select>
        <small class="soft">Stok listesini şimdi seçebilir veya sayım bittikten sonra yükleyip bağlayabilirsiniz.</small>
      </div>
      <div class="field">
        <label for="sess-note">Not</label>
        <input id="sess-note" type="text" value="${esc(existing?.note || "")}" placeholder="İsteğe bağlı açıklama">
      </div>
      <div class="field">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:4px;">
          <label for="sess-zones" style="margin:0;">Raf / Bölge Planı <span class="soft">(isteğe bağlı: sayımcılar listeden seçer)</span></label>
          <button type="button" id="sess-zones-preset" class="btn btn-sm btn-outline">Standart Eczane Şablonu</button>
        </div>
        <textarea id="sess-zones" rows="2" placeholder="Virgül veya satır sonu ile ayırın (ör. Soğuk Zincir, Reçeteli Raf 1, Depo)">${esc((existing?.zones || []).map((z) => z.name).join(", "))}</textarea>
      </div>
      <div class="field">
        <label class="check-row">
          <input id="sess-blind-mode" type="checkbox" ${existing?.blind_mode ? "checked" : ""}>
          <span><strong>Çift Kör Sayım (Double-Blind) Modu</strong> — 1. Tur ve 2. Tur sayımcıları birbirinin rakamını ve stoğu görmeden bağımsız sayar; farklar hakem onayına düşer</span>
        </label>
      </div>
      <div class="field">
        <label>Sayım Ekibi, Tur ve Bölge Ataması <span class="soft">(hiçbiri seçilmezse tüm sayımcılar görebilir)</span></label>
        <div class="table-wrap" style="max-height:220px;overflow-y:auto;">
          <table>
            <thead><tr><th>Seç</th><th>Kullanıcı</th><th>Rol</th><th>Sayım Turu</th><th>Bölge / Raf</th></tr></thead>
            <tbody>
              ${users.map((u) => {
                const checked = assignedMap.has(u.id);
                const meta = assignedMap.get(u.id) || { area: "", count_pass: 1 };
                return `
                  <tr>
                    <td><input type="checkbox" class="sess-user-chk" data-uid="${u.id}" ${checked ? "checked" : ""}></td>
                    <td><strong>${esc(u.full_name || u.username)}</strong> <span class="soft">(${esc(u.username)})</span></td>
                    <td><span class="badge badge-neutral">${esc(u.role)}</span></td>
                    <td>
                      <select class="sess-user-pass" data-uid="${u.id}" style="min-height:32px;padding:3px 6px;width:auto;">
                        <option value="1" ${Number(meta.count_pass) !== 2 ? "selected" : ""}>1. Tur</option>
                        <option value="2" ${Number(meta.count_pass) === 2 ? "selected" : ""}>2. Tur</option>
                      </select>
                    </td>
                    <td><input type="text" class="sess-user-area" data-uid="${u.id}" value="${esc(meta.area)}" placeholder="ör. Ön raf" style="min-height:32px;padding:4px 8px;"></td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;

    openModal({
      title: isEdit ? `Oturumu Düzenle (#${existing.id})` : "Yeni Sayım Oturumu",
      size: "lg",
      body,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: isEdit ? "Değişiklikleri Kaydet" : "Oturumu Aç",
          className: "btn-primary",
          onClick: async (root, close) => {
            const phVal = root.querySelector("#sess-pharmacy")?.value;
            if (!phVal) {
              toast("Sayıma başlamak için bir eczane seçmelisiniz", "error");
              return;
            }
            const name = root.querySelector("#sess-name").value.trim();
            if (!name) {
              toast("Oturum adı gerekli", "error");
              return;
            }
            const stockVal = root.querySelector("#sess-stock").value;
            const note = root.querySelector("#sess-note").value.trim();
            const zonesRaw = root.querySelector("#sess-zones")?.value || "";
            const zones = zonesRaw.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
            const blind_mode = Boolean(root.querySelector("#sess-blind-mode")?.checked);
            const pickedUsers = [];
            root.querySelectorAll(".sess-user-chk:checked").forEach((chk) => {
              const uid = Number(chk.dataset.uid);
              const area = root.querySelector(`.sess-user-area[data-uid="${uid}"]`)?.value.trim() || "";
              const count_pass = Number(root.querySelector(`.sess-user-pass[data-uid="${uid}"]`)?.value || 1);
              pickedUsers.push({ id: uid, area, count_pass });
            });
            const payload = {
              pharmacy_id: Number(phVal),
              name,
              note,
              blind_mode,
              stock_import_id: stockVal ? Number(stockVal) : null,
              users: pickedUsers,
              zones,
            };
            try {
              if (isEdit) {
                await apiFetch(`/api/sessions/${existing.id}`, { method: "PATCH", body: payload });
                toast("Oturum güncellendi", "ok");
              } else {
                const res = await apiFetch("/api/sessions", { method: "POST", body: payload });
                ctx.setActiveSessionId(res.id);
                toast("Yeni oturum açıldı", "ok");
              }
              close();
              await loadAll();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
      onMount: (root, close) => {
        const goPh = root.querySelector("#sess-go-pharmacies");
        if (goPh) {
          goPh.onclick = () => {
            close();
            ctx.navigate("pharmacies");
          };
        }
        const phSel = root.querySelector("#sess-pharmacy");
        const stSel = root.querySelector("#sess-stock");
        if (phSel && stSel) {
          phSel.onchange = () => {
            const curStock = stSel.value;
            stSel.innerHTML = renderStockOptions(phSel.value, curStock);
          };
        }
        const presetBtn = root.querySelector("#sess-zones-preset");
        const zonesTa = root.querySelector("#sess-zones");
        if (presetBtn && zonesTa) {
          presetBtn.onclick = () => {
            const cur = zonesTa.value.split(/[\n,]+/).map((s) => s.trim()).filter(Boolean);
            const merged = [...cur];
            for (const d of DEFAULT_ZONES) {
              if (!merged.some((x) => x.toLocaleLowerCase("tr-TR") === d.toLocaleLowerCase("tr-TR"))) {
                merged.push(d);
              }
            }
            zonesTa.value = merged.join(", ");
          };
        }
      },
    });
  }

  function openMergeModal() {
    const mergeTargets = sessions.filter((s) => s.status !== "kapali" || ctx.user.role === "admin");
    if (mergeTargets.length < 1 || sessions.length < 2) {
      toast("Birleştirme için en az 2 sayım oturumu bulunmalıdır", "warn");
      return;
    }

    let targetId = mergeTargets[0].id;
    let selectedSources = new Set();
    let closeSources = true;
    let preview = null;
    let busy = false;

    const getTarget = () => sessions.find((s) => s.id === Number(targetId)) || mergeTargets[0];
    const eligibleSources = () => {
      const t = getTarget();
      return sessions.filter((s) => {
        if (s.id === t.id) return false;
        if (t.pharmacy_id && s.pharmacy_id && t.pharmacy_id !== s.pharmacy_id) return false;
        return true;
      });
    };

    openModal({
      title: "Ayrı Sayım Oturumlarını Birleştir",
      size: "lg",
      body: `<div id="merge-modal-slot"></div>`,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Seçili Oturumları Birleştir",
          className: "btn-primary",
          onClick: async (root, close) => {
            if (busy || !selectedSources.size) {
              toast("En az bir kaynak oturum seçmelisiniz", "warn");
              return;
            }
            const t = getTarget();
            const okMerge = await confirmModal(
              "Oturumları Birleştir",
              `Seçilen ${selectedSources.size} oturumdaki tüm okutmalar "#${t.id} ${t.name}" oturumuna aktarılacak. Onaylıyor musunuz?`,
              "Birleştir",
            );
            if (!okMerge) return;
            try {
              const res = await apiFetch(`/api/sessions/${t.id}/merge`, {
                method: "POST",
                body: {
                  source_session_ids: Array.from(selectedSources),
                  close_sources: closeSources,
                  dry_run: false,
                },
              });
              toast(
                `Birleştirildi: ${res.merged_scans} okutma (${res.merged_units} adet) aktarıldı${res.duplicate_serials_skipped ? `, ${res.duplicate_serials_skipped} mükerrer seri atlandı` : ""}`,
                "ok",
                5000,
              );
              ctx.setActiveSessionId(t.id);
              await loadAll();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
      onMount: (root) => {
        const slot = root.querySelector("#merge-modal-slot");

        async function updatePreview() {
          const prevBox = slot.querySelector("#merge-prev-box");
          const commitBtn = root.querySelector("#modal-foot-slot .btn-primary");
          if (commitBtn) commitBtn.disabled = !selectedSources.size || busy;
          if (!selectedSources.size) {
            preview = null;
            if (prevBox) prevBox.innerHTML = `<span class="soft">Önizleme için aşağıdan en az bir kaynak oturum işaretleyin.</span>`;
            return;
          }
          busy = true;
          if (commitBtn) commitBtn.disabled = true;
          if (prevBox) prevBox.innerHTML = `<span class="muted">Hesaplanıyor...</span>`;
          try {
            preview = await apiFetch(`/api/sessions/${targetId}/merge`, {
              method: "POST",
              body: {
                source_session_ids: Array.from(selectedSources),
                close_sources: closeSources,
                dry_run: true,
              },
            });
            if (prevBox) {
              prevBox.innerHTML = `
                <span>
                  Aktarılacak: <strong>${fmtNum(preview.merged_scans)} okutma (${fmtNum(preview.merged_units)} adet)</strong>
                  ${preview.duplicate_serials_skipped ? ` · Atlanacak mükerrer seri: <strong>${fmtNum(preview.duplicate_serials_skipped)}</strong>` : ""}
                </span>
              `;
            }
          } catch (e) {
            if (prevBox) prevBox.innerHTML = `<span style="color:var(--error);">${esc(e.message)}</span>`;
          } finally {
            busy = false;
            if (commitBtn) commitBtn.disabled = !selectedSources.size;
          }
        }

        function renderSlot() {
          const srcs = eligibleSources();
          selectedSources = new Set(Array.from(selectedSources).filter((id) => srcs.some((x) => x.id === id)));
          slot.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:12px;">
              <div class="field">
                <label for="merge-target">1. Verilerin Toplanacağı Ana (Hedef) Oturum *</label>
                <select id="merge-target">
                  ${mergeTargets.map((s) => `<option value="${s.id}" ${s.id === Number(targetId) ? "selected" : ""}>#${s.id} ${s.pharmacy_name ? `${esc(s.pharmacy_name)} — ` : ""}${esc(s.name)} (${fmtNum(s.scans)} okuma / ${fmtNum(s.units)} adet)</option>`).join("")}
                </select>
              </div>
              <div class="field">
                <label>2. Ana Oturuma Katılacak Kaynak Oturumlar (Aynı Eczane)</label>
                ${srcs.length ? `
                  <div class="table-wrap" style="max-height:220px;overflow-y:auto;">
                    <table>
                      <thead><tr><th>Seç</th><th>Oturum</th><th>Durum</th><th class="td-right">Okutma / Adet</th></tr></thead>
                      <tbody>
                        ${srcs.map((s) => {
                          const st = STATUS_BADGE[s.status] || { label: s.status, cls: "badge-neutral" };
                          return `
                            <tr>
                              <td><input type="checkbox" class="merge-src-chk" data-id="${s.id}" ${selectedSources.has(s.id) ? "checked" : ""}></td>
                              <td><strong>#${s.id} ${esc(s.name)}</strong></td>
                              <td><span class="badge ${st.cls}">${esc(st.label)}</span></td>
                              <td class="td-right num">${fmtNum(s.scans)} / <strong>${fmtNum(s.units)}</strong></td>
                            </tr>
                          `;
                        }).join("")}
                      </tbody>
                    </table>
                  </div>
                ` : `<div class="alert alert-warn">Seçilen ana oturumla aynı eczaneye ait başka oturum bulunmuyor.</div>`}
              </div>
              <label class="check-row">
                <input id="merge-close-src" type="checkbox" ${closeSources ? "checked" : ""}>
                <span>Birleştirme tamamlandığında kaynak oturumları otomatik kapat (mükerrer raporlamayı önler)</span>
              </label>
              <div id="merge-prev-box" class="alert alert-info">
                <span class="soft">Önizleme için en az bir kaynak oturum işaretleyin.</span>
              </div>
            </div>
          `;

          slot.querySelector("#merge-target").onchange = (ev) => {
            targetId = Number(ev.target.value);
            renderSlot();
            updatePreview();
          };
          slot.querySelectorAll(".merge-src-chk").forEach((chk) => {
            chk.onchange = () => {
              const id = Number(chk.dataset.id);
              if (chk.checked) selectedSources.add(id);
              else selectedSources.delete(id);
              updatePreview();
            };
          });
          slot.querySelector("#merge-close-src").onchange = (ev) => {
            closeSources = ev.target.checked;
          };
        }

        renderSlot();
        updatePreview();
      },
    });
  }

  function openProgressModal(sid) {
    let timer = null;
    openModal({
      title: `Canlı İlerleme (#${sid})`,
      size: "lg",
      body: `<div id="prog-slot"><p class="muted">Yükleniyor...</p></div>`,
      actions: [
        {
          label: "Canlı Okutmaları Aç",
          className: "btn-primary",
          onClick: (_, close) => {
            close();
            ctx.setActiveSessionId(sid);
            ctx.navigate("live");
          },
        },
        { label: "Kapat", className: "btn-outline", onClick: (_, close) => close() },
      ],
      onClose: () => {
        if (timer) clearInterval(timer);
      },
      onMount: async (root) => {
        const slot = root.querySelector("#prog-slot");
        const refresh = async () => {
          try {
            const d = await apiFetch(`/api/sessions/${sid}/progress`);
            const pct = d.stock_products ? Math.min(100, Math.round((1000 * d.counted_of_stock) / d.stock_products) / 10) : 0;
            const kindBadges = Object.entries(d.by_kind || {})
              .map(([k, v]) => `<span class="badge badge-neutral">${esc(k === "ilac" ? "İlaç" : "Ürün")}: ${fmtNum(v)}</span>`)
              .join(" ");
            slot.innerHTML = `
              <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px;">
                <div><strong>${esc(d.session.name)}</strong> <span class="badge ${(STATUS_BADGE[d.session.status] || {}).cls || "badge-neutral"}">${esc((STATUS_BADGE[d.session.status] || {}).label || d.session.status)}</span></div>
                <label class="check-row"><input type="checkbox" id="prog-auto" ${timer ? "checked" : ""}> 5 sn otomatik yenile</label>
              </div>
              <div class="grid-4" style="margin-top:10px;">
                <div class="kpi-card"><div class="kpi-label">Okutma</div><div class="kpi-value">${fmtNum(d.scans)}</div></div>
                <div class="kpi-card"><div class="kpi-label">Toplam Adet</div><div class="kpi-value">${fmtNum(d.units)}</div></div>
                <div class="kpi-card"><div class="kpi-label">Çeşit Ürün</div><div class="kpi-value">${fmtNum(d.distinct_products)}</div></div>
                <div class="kpi-card"><div class="kpi-label">Son Okuma</div><div class="kpi-value" style="font-size:14px;">${esc(fmtDateTime(d.last_scan))}</div></div>
              </div>
              ${d.stock_products !== undefined ? `
                <div class="card" style="padding:12px;margin-top:10px;">
                  <div style="display:flex;justify-content:space-between;margin-bottom:6px;font-size:13px;">
                    <span>Stok Kapsamı: <strong>${d.counted_of_stock} / ${d.stock_products}</strong> ürün (%${pct})</span>
                    <span class="badge badge-purple">Stok dışı: ${d.not_in_stock_products}</span>
                  </div>
                  <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
                </div>
              ` : ""}
              <div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;">
                ${kindBadges}
                <span class="badge badge-error">SKT Geçmiş: ${d.expired_scans} okuma (${fmtNum(d.expired_units)} adet)</span>
                <span class="badge badge-warn">SKT Yakın: ${d.near_expiry_scans} okuma (${fmtNum(d.near_expiry_units)} adet)</span>
              </div>
              <div class="table-wrap" style="margin-top:12px;">
                <table>
                  <thead><tr><th>Kullanıcı</th><th>Bölge</th><th class="td-right">Okutma</th><th class="td-right">Adet</th><th>Son Okuma</th></tr></thead>
                  <tbody>
                    ${(d.users || []).length ? d.users.map((u) => `
                      <tr>
                        <td><strong>${esc(u.full_name || u.username)}</strong> <span class="soft">(${esc(u.username)})</span></td>
                        <td>${esc(u.area || "—")}</td>
                        <td class="td-right num">${fmtNum(u.scans)}</td>
                        <td class="td-right num"><strong>${fmtNum(u.units)}</strong></td>
                        <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(u.last_scan))}</td>
                      </tr>
                    `).join("") : `<tr><td colspan="5" class="muted">Henüz okutma yapan kullanıcı yok</td></tr>`}
                  </tbody>
                </table>
              </div>
            `;
            const autoChk = slot.querySelector("#prog-auto");
            autoChk.onchange = () => {
              if (autoChk.checked) {
                timer = setInterval(refresh, 5000);
              } else {
                clearInterval(timer);
                timer = null;
              }
            };
          } catch (e) {
            slot.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
          }
        };
        await refresh();
      },
    });
  }

  function draw() {
    const visibleSessions = pharmacyFilter
      ? sessions.filter((s) => String(s.pharmacy_id || "") === pharmacyFilter)
      : sessions;

    container.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h3 class="card-title">Sayım Oturumları (${visibleSessions.length})</h3>
            <div class="soft" style="font-size:12.5px;">Eczane seçip oturum açın, sayımcı atayın ve canlı ilerlemeyi izleyin.</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <select id="sess-filter-pharmacy" aria-label="Eczaneye göre filtrele" style="width:auto;min-width:190px;">
              <option value="">Tüm Eczaneler</option>
              ${pharmacies.map((p) => `<option value="${p.id}" ${String(p.id) === pharmacyFilter ? "selected" : ""}>${esc(p.name)} (${esc(p.district)})</option>`).join("")}
            </select>
            <button id="refresh-sess-btn" type="button" class="btn btn-outline">${icons.refresh} Yenile</button>
            <button id="merge-sess-btn" type="button" class="btn btn-outline" ${sessions.length < 2 ? "disabled" : ""}>Oturumları Birleştir</button>
            <button id="new-sess-btn" type="button" class="btn btn-primary">${icons.plus} Yeni Oturum</button>
          </div>
        </div>

        ${visibleSessions.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Oturum</th>
                  <th>Eczane</th>
                  <th>Durum</th>
                  <th>Bağlı Stok</th>
                  <th>Ekip</th>
                  <th class="td-right">Okutma / Adet</th>
                  <th class="td-right">İşlemler</th>
                </tr>
              </thead>
              <tbody>
                ${visibleSessions.map((s) => {
                  const st = STATUS_BADGE[s.status] || { label: s.status, cls: "badge-neutral" };
                  const team = (s.users || []).length
                    ? s.users.map((u) => `${esc(u.username)}${s.blind_mode ? ` [T${u.count_pass || 1}]` : ""}${u.area ? ` (${esc(u.area)})` : ""}`).join(", ")
                    : "<span class='soft'>Tüm sayımcılar</span>";
                  const zList = s.zones || [];
                  const zDone = zList.filter((z) => z.status === "tamamlandi").length;
                  const zBadge = zList.length
                    ? `<div style="margin-top:3px;"><span class="badge ${zDone === zList.length ? "badge-ok" : "badge-neutral"}">Raflar: ${zDone}/${zList.length}</span></div>`
                    : "";
                  const blindBadge = s.blind_mode ? `<span class="badge badge-purple" style="margin-left:4px;">Çift Kör</span>` : "";
                  const canReopen = s.status !== "kapali" || ctx.user.role === "admin";
                  return `
                    <tr>
                      <td>
                        <div><strong>#${s.id} ${esc(s.name)}</strong>${blindBadge}</div>
                        ${s.note ? `<div class="soft" style="font-size:12px;">${esc(s.note)}</div>` : ""}
                        <div class="soft" style="font-size:11.5px;">${esc(fmtDateTime(s.created_at))}</div>
                      </td>
                      <td>
                        ${s.pharmacy_name
                          ? `<div><strong>${esc(s.pharmacy_name)}</strong></div><div class="soft" style="font-size:12px;">${esc(s.pharmacy_district || "")}</div>`
                          : `<span class="badge badge-warn">Eczane seçilmemiş</span>`}
                      </td>
                      <td><span class="badge ${st.cls}">${esc(st.label)}</span></td>
                      <td>${s.stock_name ? esc(s.stock_name) : "<span class='soft'>Stoksuz</span>"}</td>
                      <td style="font-size:12.5px;">${team}${zBadge}</td>
                      <td class="td-right num"><strong>${fmtNum(s.scans)}</strong> / ${fmtNum(s.units)}</td>
                      <td class="td-actions">
                        ${s.status === "acik" && s.pharmacy_id ? `<button type="button" class="btn btn-sm btn-primary act-scan" data-id="${s.id}">Say</button>` : ""}
                        <button type="button" class="btn btn-sm btn-outline act-live" data-id="${s.id}">Canlı</button>
                        <button type="button" class="btn btn-sm btn-outline act-prog" data-id="${s.id}">İlerleme</button>
                        <button type="button" class="btn btn-sm btn-outline act-rep" data-id="${s.id}">Rapor</button>
                        <button type="button" class="btn btn-sm btn-ghost act-edit" data-id="${s.id}">Düzenle</button>
                        ${s.status !== "acik" && canReopen ? `<button type="button" class="btn btn-sm btn-outline act-status" data-id="${s.id}" data-status="acik">Aç</button>` : ""}
                        ${s.status === "acik" ? `<button type="button" class="btn btn-sm btn-warn act-status" data-id="${s.id}" data-status="kilitli">Kilitle</button>` : ""}
                        ${s.status !== "kapali" ? `<button type="button" class="btn btn-sm btn-outline act-status" data-id="${s.id}" data-status="kapali">Kapat</button>` : ""}
                        ${ctx.user.role === "admin" && s.scans === 0 ? `<button type="button" class="btn btn-sm btn-ghost act-del" data-id="${s.id}">Sil</button>` : ""}
                      </td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="empty-state">Henüz sayım oturumu oluşturulmamış.</div>`}
      </div>
    `;

    container.querySelector("#sess-filter-pharmacy").onchange = (e) => {
      pharmacyFilter = e.target.value;
      ctx.setActivePharmacyId(pharmacyFilter ? Number(pharmacyFilter) : null);
      draw();
    };
    container.querySelector("#new-sess-btn").onclick = () => openSessionModal(null);
    container.querySelector("#merge-sess-btn").onclick = openMergeModal;
    container.querySelector("#refresh-sess-btn").onclick = loadAll;

    container.querySelectorAll(".act-scan").forEach((b) => {
      b.onclick = () => {
        ctx.setActiveSessionId(Number(b.dataset.id));
        ctx.navigate("scan");
      };
    });
    container.querySelectorAll(".act-live").forEach((b) => {
      b.onclick = () => {
        ctx.setActiveSessionId(Number(b.dataset.id));
        ctx.navigate("live");
      };
    });
    container.querySelectorAll(".act-prog").forEach((b) => {
      b.onclick = () => openProgressModal(Number(b.dataset.id));
    });
    container.querySelectorAll(".act-rep").forEach((b) => {
      b.onclick = () => {
        ctx.setActiveSessionId(Number(b.dataset.id));
        ctx.navigate("report");
      };
    });
    container.querySelectorAll(".act-edit").forEach((b) => {
      b.onclick = () => openSessionModal(sessions.find((x) => x.id === Number(b.dataset.id)));
    });
    container.querySelectorAll(".act-status").forEach((b) => {
      b.onclick = async () => {
        const id = Number(b.dataset.id);
        const status = b.dataset.status;
        if (status === "kapali") {
          const okClose = await confirmModal("Oturumu Kapat", "Kapatılan oturuma sayım yapılamaz ve yalnızca yönetici yeniden açabilir. Devam edilsin mi?", "Kapat");
          if (!okClose) return;
        }
        try {
          const res = await apiFetch(`/api/sessions/${id}`, { method: "PATCH", body: { status } });
          if (status === "kapali" && res.auto_backup) {
            toast(`Oturum kapatıldı (otomatik yedek: ${res.auto_backup})`, "ok", 5000);
          } else {
            toast("Oturum durumu güncellendi", "ok");
          }
          await loadAll();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
    container.querySelectorAll(".act-del").forEach((b) => {
      b.onclick = async () => {
        const id = Number(b.dataset.id);
        const okDel = await confirmModal("Oturumu Sil", `#${id} numaralı boş oturumu kalıcı olarak silmek istiyor musunuz?`, "Sil", true);
        if (!okDel) return;
        try {
          await apiFetch(`/api/sessions/${id}`, { method: "DELETE" });
          toast("Oturum silindi", "ok");
          await loadAll();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  try {
    await loadAll();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
