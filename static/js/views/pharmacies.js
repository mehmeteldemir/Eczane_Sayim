import { apiFetch } from "../api.js";
import { confirmModal, esc, fmtNum, icons, openModal, renderSkeleton, toast } from "../ui.js";

export async function render(container, ctx) {
  if (ctx.user?.role === "sayimci") {
    ctx.navigate("scan");
    return;
  }

  ctx.setTitle("Eczane Yönetimi");
  container.innerHTML = renderSkeleton("table");

  let pharmacies = [];
  let q = "";
  let onlyActive = false;
  let disposed = false;
  let fetchSeq = 0;
  let searchTimer = null;
  let shellReady = false;

  async function loadAll() {
    const seq = ++fetchSeq;
    const qs = new URLSearchParams();
    if (q.trim()) qs.set("q", q.trim());
    if (onlyActive) qs.set("active", "1");
    const qstr = qs.toString();
    const res = await apiFetch(`/api/pharmacies${qstr ? `?${qstr}` : ""}`);
    if (disposed || seq !== fetchSeq) return;
    pharmacies = res.pharmacies || [];
    draw();
  }

  async function safeLoadAll() {
    try {
      await loadAll();
    } catch (e) {
      if (!disposed) toast(e.message, "error");
    }
  }

  function openPharmacyModal(existing = null) {
    const isEdit = Boolean(existing);
    const body = `
      <div class="form-row">
        <div class="field" style="flex:2;">
          <label for="ph-name">Eczane Adı *</label>
          <input id="ph-name" type="text" required value="${esc(existing?.name || "")}" placeholder="ör. Hayat Eczanesi">
        </div>
        <div class="field" style="flex:1;">
          <label for="ph-district">Semt *</label>
          <input id="ph-district" type="text" required value="${esc(existing?.district || "")}" placeholder="ör. Kadıköy">
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label for="ph-pharmacist">Eczacı Adı Soyadı *</label>
          <input id="ph-pharmacist" type="text" required value="${esc(existing?.pharmacist_name || "")}" placeholder="ör. Ecz. Ayşe Yılmaz">
        </div>
        <div class="field">
          <label for="ph-phone">Telefon *</label>
          <input id="ph-phone" type="text" required value="${esc(existing?.phone || "")}" placeholder="ör. 0532 000 00 00">
        </div>
      </div>

      <div class="form-row">
        <div class="field">
          <label for="ph-gln">GLN Numarası <span class="soft">(13 hane, isteğe bağlı)</span></label>
          <input id="ph-gln" type="text" maxlength="13" inputmode="numeric" class="mono" value="${esc(existing?.gln || "")}" placeholder="ör. 8680001234567">
        </div>
        <div class="field">
          <label for="ph-note">Not <span class="soft">(isteğe bağlı)</span></label>
          <input id="ph-note" type="text" maxlength="300" value="${esc(existing?.note || "")}" placeholder="ör. Ana depo veya raf bilgisi">
        </div>
      </div>

      <div class="field">
        <label for="ph-address">Açık Adres <span class="soft">(isteğe bağlı)</span></label>
        <input id="ph-address" type="text" maxlength="300" value="${esc(existing?.address || "")}" placeholder="Mahalle, cadde, no">
      </div>

      ${isEdit ? `
        <label class="check-row" style="margin-top:4px;">
          <input id="ph-active" type="checkbox" ${existing.active ? "checked" : ""}>
          <span>Aktif Eczane (yeni sayım oturumlarında seçilebilir)</span>
        </label>
      ` : ""}
    `;

    openModal({
      title: isEdit ? `Eczane Düzenle (#${existing.id})` : "Yeni Eczane Ekle",
      size: "lg",
      body,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: isEdit ? "Değişiklikleri Kaydet" : "Eczaneyi Kaydet",
          className: "btn-primary",
          onClick: async (root, close) => {
            const payload = {
              name: root.querySelector("#ph-name").value.trim(),
              district: root.querySelector("#ph-district").value.trim(),
              pharmacist_name: root.querySelector("#ph-pharmacist").value.trim(),
              phone: root.querySelector("#ph-phone").value.trim(),
              gln: root.querySelector("#ph-gln").value.trim(),
              note: root.querySelector("#ph-note").value.trim(),
              address: root.querySelector("#ph-address").value.trim(),
            };
            if (isEdit) {
              payload.active = root.querySelector("#ph-active").checked;
            }
            if (!payload.name || !payload.district || !payload.pharmacist_name || !payload.phone) {
              toast("Eczane adı, semt, eczacı adı soyadı ve telefon zorunludur", "error");
              return;
            }
            try {
              if (isEdit) {
                await apiFetch(`/api/pharmacies/${existing.id}`, { method: "PATCH", body: payload });
                toast("Eczane güncellendi", "ok");
              } else {
                await apiFetch("/api/pharmacies", { method: "POST", body: payload });
                toast("Eczane eklendi", "ok");
              }
              close();
              await loadAll();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
      onMount: (root) => {
        const inp = root.querySelector("#ph-name");
        if (inp) setTimeout(() => inp.focus(), 20);
      },
    });
  }

  function renderTableHtml() {
    if (!pharmacies.length) {
      return `<div class="empty-state">Kayıtlı eczane bulunamadı. Yeni bir eczane ekleyerek başlayın.</div>`;
    }
    return `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Eczane / Semt</th>
              <th>Eczacı Adı Soyadı</th>
              <th>Telefon / GLN</th>
              <th class="td-right">Oturum / Stok</th>
              <th>Durum</th>
              <th class="td-right">İşlemler</th>
            </tr>
          </thead>
          <tbody>
            ${pharmacies.map((p) => {
              const canDelete = ctx.user.role === "admin" && p.sessions_count === 0 && p.imports_count === 0;
              return `
                <tr>
                  <td>
                    <div><strong>${esc(p.name)}</strong></div>
                    <div class="soft" style="font-size:12.5px;">${esc(p.district)}${p.address ? ` · ${esc(p.address)}` : ""}</div>
                    ${p.note ? `<div class="soft" style="font-size:11.5px;">${esc(p.note)}</div>` : ""}
                  </td>
                  <td><strong>${esc(p.pharmacist_name)}</strong></td>
                  <td>
                    <div class="num">${esc(p.phone)}</div>
                    ${p.gln ? `<div class="mono soft" style="font-size:12px;">GLN: ${esc(p.gln)}</div>` : ""}
                  </td>
                  <td class="td-right num">
                    <strong>${fmtNum(p.sessions_count)}</strong> oturum
                    ${p.open_sessions_count ? `<span class="badge badge-ok" style="margin-left:4px;">${p.open_sessions_count} açık</span>` : ""}
                    <div class="soft" style="font-size:12px;">${fmtNum(p.imports_count)} stok</div>
                  </td>
                  <td>${p.active ? `<span class="badge badge-ok">Aktif</span>` : `<span class="badge badge-neutral">Pasif</span>`}</td>
                  <td class="td-actions">
                    <button type="button" class="btn btn-sm btn-primary ph-sessions" data-id="${p.id}">Oturumlar</button>
                    <button type="button" class="btn btn-sm btn-outline ph-edit" data-id="${p.id}">Düzenle</button>
                    <button type="button" class="btn btn-sm btn-outline ph-toggle" data-id="${p.id}">${p.active ? "Pasife Al" : "Aktifleştir"}</button>
                    ${canDelete ? `<button type="button" class="btn btn-sm btn-ghost ph-del" data-id="${p.id}">Sil</button>` : ""}
                  </td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
  }

  function bindRowActions() {
    container.querySelectorAll(".ph-sessions").forEach((b) => {
      b.onclick = () => {
        ctx.setActivePharmacyId(Number(b.dataset.id));
        ctx.navigate("sessions");
      };
    });

    container.querySelectorAll(".ph-edit").forEach((b) => {
      b.onclick = () => openPharmacyModal(pharmacies.find((x) => x.id === Number(b.dataset.id)));
    });

    container.querySelectorAll(".ph-toggle").forEach((b) => {
      b.onclick = async () => {
        const ph = pharmacies.find((x) => x.id === Number(b.dataset.id));
        if (!ph) return;
        try {
          await apiFetch(`/api/pharmacies/${ph.id}`, {
            method: "PATCH",
            body: { active: !ph.active },
          });
          if (disposed) return;
          toast(ph.active ? "Eczane pasife alındı" : "Eczane aktifleştirildi", "ok");
          await safeLoadAll();
        } catch (e) {
          if (!disposed) toast(e.message, "error");
        }
      };
    });

    container.querySelectorAll(".ph-del").forEach((b) => {
      b.onclick = async () => {
        const ph = pharmacies.find((x) => x.id === Number(b.dataset.id));
        if (!ph) return;
        const okDel = await confirmModal(
          "Eczaneyi Sil",
          `"${ph.name}" kaydını kalıcı olarak silmek istiyor musunuz?`,
          "Sil",
          true
        );
        if (!okDel || disposed) return;
        try {
          await apiFetch(`/api/pharmacies/${ph.id}`, { method: "DELETE" });
          if (disposed) return;
          toast("Eczane silindi", "ok");
          await safeLoadAll();
        } catch (e) {
          if (!disposed) toast(e.message, "error");
        }
      };
    });
  }

  function draw() {
    if (!shellReady) {
      container.innerHTML = `
        <div class="card">
          <div class="card-head">
            <div>
              <h3 class="card-title">Kayıtlı Eczaneler (<span id="ph-count">0</span>)</h3>
              <div class="soft" style="font-size:12.5px;">Sayım başlatmadan önce eczaneleri kaydedin; rapor ve tutanaklara otomatik yansır.</div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
              <input id="ph-search" type="search" aria-label="Eczane ara" value="${esc(q)}" placeholder="Eczane, semt, eczacı, tel, GLN ara..." style="width:240px;">
              <label class="check-row" for="ph-only-active">
                <input id="ph-only-active" type="checkbox" ${onlyActive ? "checked" : ""}>
                <span>Sadece aktifler</span>
              </label>
              <button id="ph-refresh-btn" type="button" class="btn btn-outline">${icons.refresh} Yenile</button>
              <button id="ph-new-btn" type="button" class="btn btn-primary">${icons.plus} Yeni Eczane</button>
            </div>
          </div>
          <div id="ph-table-wrap"></div>
        </div>
      `;
      shellReady = true;
      container.querySelector("#ph-new-btn").onclick = () => openPharmacyModal(null);
      container.querySelector("#ph-refresh-btn").onclick = safeLoadAll;

      const searchInp = container.querySelector("#ph-search");
      searchInp.oninput = () => {
        q = searchInp.value;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(safeLoadAll, 240);
      };
      container.querySelector("#ph-only-active").onchange = (e) => {
        onlyActive = e.target.checked;
        safeLoadAll();
      };
    }

    const countEl = container.querySelector("#ph-count");
    if (countEl) countEl.textContent = String(pharmacies.length);
    const wrapEl = container.querySelector("#ph-table-wrap");
    if (wrapEl) wrapEl.innerHTML = renderTableHtml();
    bindRowActions();
  }

  try {
    await loadAll();
  } catch (e) {
    if (!disposed) container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }

  return () => {
    disposed = true;
    clearTimeout(searchTimer);
  };
}
