import { apiFetch } from "../api.js";
import { confirmModal, copyText, esc, fmtDateTime, icons, openModal, renderSkeleton, toast } from "../ui.js";

const ROLE_LABELS = {
  admin: { label: "Yönetici", cls: "badge-primary" },
  yetkili: { label: "Yetkili", cls: "badge-warn" },
  sayimci: { label: "Sayımcı", cls: "badge-neutral" },
};

export async function render(container, ctx) {
  ctx.setTitle("Kullanıcı Yönetimi");
  container.innerHTML = renderSkeleton("table");

  let users = [];
  let searchQuery = "";

  async function load() {
    const res = await apiFetch("/api/users");
    users = res.users || [];
    draw();
  }

  function showTempPasswordModal(username, tempPwd) {
    openModal({
      title: "Geçici Şifre Oluşturuldu",
      body: `
        <p style="margin:0;"><strong>${esc(username)}</strong> kullanıcısı için geçici şifre:</p>
        <div class="temp-pw-box">
          <code id="tmp-pw-val">${esc(tempPwd)}</code>
          <button id="copy-tmp-pw" type="button" class="btn btn-sm btn-primary">Kopyala</button>
        </div>
        <p class="soft" style="margin:0;font-size:12.5px;">Kullanıcı ilk girişte kendi şifresini belirlemek zorundadır. Bu pencere kapatıldıktan sonra şifre tekrar görüntülenemez.</p>
      `,
      actions: [{ label: "Tamam", className: "btn-primary", onClick: (_, c) => c() }],
      onMount: (root) => {
        root.querySelector("#copy-tmp-pw").onclick = async () => {
          try {
            await copyText(tempPwd);
            toast("Şifre panoya kopyalandı", "ok");
          } catch {
            toast("Kopyalamak için metni seçin", "warn");
          }
        };
      },
    });
  }

  function openCreateModal() {
    openModal({
      title: "Yeni Kullanıcı Ekle",
      body: `
        <div class="field">
          <label for="u-username">Kullanıcı Adı *</label>
          <input id="u-username" type="text" placeholder="ör. ahmet.yilmaz (küçük harf, rakam, . _ -)">
        </div>
        <div class="field">
          <label for="u-fullname">Ad Soyad</label>
          <input id="u-fullname" type="text" placeholder="ör. Ahmet Yılmaz">
        </div>
        <div class="field">
          <label for="u-role">Rol</label>
          <select id="u-role">
            <option value="sayimci">Sayımcı</option>
            <option value="yetkili">Yetkili</option>
            <option value="admin">Yönetici (Admin)</option>
          </select>
        </div>
        <div class="field">
          <label for="u-pw">Başlangıç Şifresi <span class="soft">(boş bırakılırsa otomatik üretilir)</span></label>
          <input id="u-pw" type="password" placeholder="En az 6 karakter">
        </div>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, c) => c() },
        {
          label: "Kullanıcı Oluştur",
          className: "btn-primary",
          onClick: async (root, close) => {
            const payload = {
              username: root.querySelector("#u-username").value.trim(),
              full_name: root.querySelector("#u-fullname").value.trim(),
              role: root.querySelector("#u-role").value,
            };
            const pw = root.querySelector("#u-pw").value;
            if (pw) payload.password = pw;
            try {
              const res = await apiFetch("/api/users", { method: "POST", body: payload });
              close();
              await load();
              showTempPasswordModal(res.username, res.temp_password);
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  function openEditModal(u) {
    openModal({
      title: `Kullanıcıyı Düzenle (${u.username})`,
      body: `
        <div class="field">
          <label for="eu-fullname">Ad Soyad</label>
          <input id="eu-fullname" type="text" value="${esc(u.full_name || "")}">
        </div>
        <div class="field">
          <label for="eu-role">Rol</label>
          <select id="eu-role">
            <option value="sayimci" ${u.role === "sayimci" ? "selected" : ""}>Sayımcı</option>
            <option value="yetkili" ${u.role === "yetkili" ? "selected" : ""}>Yetkili</option>
            <option value="admin" ${u.role === "admin" ? "selected" : ""}>Yönetici (Admin)</option>
          </select>
        </div>
        <label class="check-row"><input id="eu-active" type="checkbox" ${u.active ? "checked" : ""}> Hesap Aktif</label>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, c) => c() },
        {
          label: "Kaydet",
          className: "btn-primary",
          onClick: async (root, close) => {
            try {
              await apiFetch(`/api/users/${u.id}`, {
                method: "PATCH",
                body: {
                  full_name: root.querySelector("#eu-fullname").value.trim(),
                  role: root.querySelector("#eu-role").value,
                  active: root.querySelector("#eu-active").checked,
                },
              });
              close();
              toast("Kullanıcı güncellendi", "ok");
              await load();
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  function renderRows() {
    const q = searchQuery.trim().toLocaleLowerCase("tr-TR");
    const list = q
      ? users.filter((u) =>
          (u.username || "").toLocaleLowerCase("tr-TR").includes(q) ||
          (u.full_name || "").toLocaleLowerCase("tr-TR").includes(q)
        )
      : users;
    if (!list.length) {
      return `<tr><td colspan="5" class="muted">Eşleşen kullanıcı bulunamadı.</td></tr>`;
    }
    return list.map((u) => {
      const rl = ROLE_LABELS[u.role] || { label: u.role, cls: "badge-neutral" };
      const canDelete = u.id !== ctx.user?.id;
      return `
        <tr>
          <td>
            <div><strong>${esc(u.full_name || u.username)}</strong></div>
            <div class="mono soft" style="font-size:12px;">@${esc(u.username)}</div>
          </td>
          <td><span class="badge ${rl.cls}">${esc(rl.label)}</span></td>
          <td>
            ${u.active ? `<span class="badge badge-ok">Aktif</span>` : `<span class="badge badge-error">Pasif</span>`}
            ${u.must_change_password ? `<span class="badge badge-warn">Şifre bekliyor</span>` : ""}
            ${u.locked_until ? `<span class="badge badge-error">Kilitli (${esc(fmtDateTime(u.locked_until))})</span>` : ""}
          </td>
          <td class="soft num" style="font-size:12px;">${esc(fmtDateTime(u.created_at))}</td>
          <td class="td-actions">
            <button type="button" class="btn btn-sm btn-outline u-edit" data-id="${u.id}">Düzenle</button>
            ${u.locked_until ? `<button type="button" class="btn btn-sm btn-warn u-unlock" data-id="${u.id}">Kilidi Aç</button>` : ""}
            <button type="button" class="btn btn-sm btn-ghost u-reset" data-id="${u.id}">Şifre Sıfırla</button>
            ${canDelete ? `<button type="button" class="btn btn-sm btn-ghost u-del" data-id="${u.id}" style="color:var(--error);">Sil</button>` : ""}
          </td>
        </tr>
      `;
    }).join("");
  }

  function bindRowEvents() {
    container.querySelectorAll(".u-edit").forEach((b) => {
      b.onclick = () => openEditModal(users.find((x) => x.id === Number(b.dataset.id)));
    });
    container.querySelectorAll(".u-unlock").forEach((b) => {
      b.onclick = async () => {
        try {
          await apiFetch(`/api/users/${b.dataset.id}`, { method: "PATCH", body: { unlock: true } });
          toast("Hesap kilidi kaldırıldı", "ok");
          await load();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
    container.querySelectorAll(".u-reset").forEach((b) => {
      b.onclick = async () => {
        const u = users.find((x) => x.id === Number(b.dataset.id));
        if (!u) return;
        const okReset = await confirmModal(
          "Şifre Sıfırla",
          `${u.username} kullanıcısının mevcut oturumları kapatılacak ve yeni bir geçici şifre üretilecektir. Devam edilsin mi?`,
          "Sıfırla",
          true,
        );
        if (!okReset) return;
        try {
          const res = await apiFetch(`/api/users/${u.id}`, {
            method: "PATCH",
            body: { reset_password: true },
          });
          await load();
          showTempPasswordModal(u.username, res.temp_password);
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
    container.querySelectorAll(".u-del").forEach((b) => {
      b.onclick = async () => {
        const u = users.find((x) => x.id === Number(b.dataset.id));
        if (!u) return;
        const okDel = await confirmModal(
          "Kullanıcıyı Sil",
          `${u.full_name || u.username} (@${u.username}) hesabını kalıcı olarak silmek istiyor musunuz?`,
          "Sil",
          true,
        );
        if (!okDel) return;
        try {
          await apiFetch(`/api/users/${u.id}`, { method: "DELETE" });
          toast("Kullanıcı silindi", "ok");
          await load();
        } catch (e) {
          toast(e.message, "error");
        }
      };
    });
  }

  function draw() {
    container.innerHTML = `
      <div class="card">
        <div class="card-head">
          <div>
            <h3 class="card-title">Kullanıcılar (${users.length})</h3>
            <div class="soft" style="font-size:12.5px;">Sayımcı, yetkili ve yönetici hesaplarını yönetin.</div>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <input id="u-search" type="search" aria-label="Kullanıcı ara" value="${esc(searchQuery)}" placeholder="Kullanıcı veya ad soyad ara..." style="width:220px;">
            <button id="u-refresh" type="button" class="btn btn-outline">${icons.refresh} Yenile</button>
            <button id="u-new" type="button" class="btn btn-primary">${icons.plus} Yeni Kullanıcı</button>
          </div>
        </div>

        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Kullanıcı</th>
                <th>Rol</th>
                <th>Durum</th>
                <th>Oluşturulma</th>
                <th class="td-right">İşlemler</th>
              </tr>
            </thead>
            <tbody id="u-tbody">${renderRows()}</tbody>
          </table>
        </div>
      </div>
    `;

    container.querySelector("#u-refresh").onclick = load;
    container.querySelector("#u-new").onclick = openCreateModal;
    container.querySelector("#u-search").oninput = (e) => {
      searchQuery = e.target.value;
      container.querySelector("#u-tbody").innerHTML = renderRows();
      bindRowEvents();
    };
    bindRowEvents();
  }

  try {
    await load();
  } catch (e) {
    container.innerHTML = `<div class="alert alert-error">${esc(e.message)}</div>`;
  }
}
