import { apiFetch } from "../api.js";
import { esc, fmtDate, fmtNum, icons, openModal, toast } from "../ui.js";

const ITS_SESSION_CFG_KEY = "sayim_its_session_cfg";

// İTS parolası güvenlik gereği tarayıcı depolamasına (sessionStorage/localStorage) yazılmaz;
// yalnızca sekme açıkken JavaScript çalışma belleğinde (RAM) tutulur.
let runtimeItsPassword = "";

export function clearItsRuntimeSecrets() {
  runtimeItsPassword = "";
}

const ITS_MODULES = [
  {
    id: "accept",
    name: "Mal Alım Bildirimi",
    subtitle: "Depodan Gelen",
    description: "Ecza deposundan gelen ilaçların karekodlarını okutarak eczane stoğunuza alın.",
    endpoint: "/common/app/accept/",
  },
  {
    id: "return",
    name: "Mal İade Bildirimi",
    subtitle: "Ecza Deposuna İade",
    description: "Ecza deposuna iade edilen ürünlerin mal iade bildirimini İTS sunucusuna iletin.",
    endpoint: "/common/app/return/",
    requiresTargetGln: true,
    targetGlnLabel: "Alıcı Ecza Deposu GLN (13 Hane)",
  },
  {
    id: "sale",
    name: "Satış Bildirimi",
    subtitle: "Elden / Reçeteli",
    description: "Elden (reçetesiz) veya reçeteli satış işlemlerini tek ekrandan İTS sistemine bildirin.",
    endpoint: "/common/app/retail/",
    hasSaleToggle: true,
  },
  {
    id: "sale_cancel",
    name: "Satış İptal Bildirimi",
    subtitle: "Hatalı Satış İptali",
    description: "Daha önce bildirimi yapılmış perakende veya reçeteli satış işlemlerini iptal edin.",
    endpoint: "/prescription/app/pharmacysalecancel/",
  },
  {
    id: "transfer",
    name: "Takas Verme / Mal Devir",
    subtitle: "Başka Eczaneye Devir",
    description: "Başka bir eczaneye devredilen (takas) ilaçları karşı eczane GLN numarasıyla bildirin.",
    endpoint: "/common/app/transfer/",
    requiresTargetGln: true,
    targetGlnLabel: "Karşı Eczane GLN (13 Hane)",
  },
  {
    id: "transfer_cancel",
    name: "Takas Alma / Devir İptal",
    subtitle: "Devir İşlemi İptali",
    description: "Daha önce yapılan mal devir (takas) bildirimlerini geri alın veya iptal edin.",
    endpoint: "/common/app/transfercancel/",
    requiresTargetGln: true,
    targetGlnOptional: true,
    targetGlnLabel: "Karşı Eczane GLN (Opsiyonel)",
  },
  {
    id: "verify",
    name: "Durum Sorgulama / Doğrulama",
    subtitle: "Karekod Kontrolü",
    description: "Karekodların İTS üzerindeki sahiplik, satış ve geçerlilik durumunu sorgulayın.",
    endpoint: "/reference/app/verify/",
  },
  {
    id: "pts",
    name: "PTS Paket Sorgulama",
    subtitle: "Paket Transfer Sistemi",
    description: "Ecza deposundan adınıza gönderilen PTS paketlerini sorgulayıp karekodları çekin.",
    endpoint: "/pts/app/search/",
    isPtsModule: true,
  },
  {
    id: "reconcile",
    name: "İTS Stok Mutabakatı",
    subtitle: "Rafta Var / İTS'de Yok",
    description: "Sayım oturumundaki karekodları İTS karekod listesiyle karşılaştırarak eczane üzerine alınmamış veya rafta bulunmayan karekodları tespit edin.",
    endpoint: "/api/its/reconcile/",
    isReconcileModule: true,
  },
];

const QUICK_GLNS = [
  { name: "Selçuk Ecza Deposu (Örnek)", gln: "8680001001001" },
  { name: "Alliance Healthcare (Örnek)", gln: "8680001002002" },
  { name: "Hedef Ecza Deposu (Örnek)", gln: "8680001003003" },
];

const GS = String.fromCharCode(29);

function isValidYymmdd(v) {
  if (!/^\d{6}$/.test(v)) return false;
  const yy = Number(v.slice(0, 2));
  const mm = Number(v.slice(2, 4));
  const dd = Number(v.slice(4, 6));
  if (mm < 1 || mm > 12) return false;
  const maxDay = new Date(2000 + yy, mm, 0).getDate();
  return dd === 0 || (dd >= 1 && dd <= maxDay);
}

function compareScoreTuples(a, b) {
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return a[i] - b[i];
  }
  return 0;
}

function scorePharmaCandidate(cand) {
  const ord = cand.order.join("-");
  let orderTier = 0;
  if (ord === "21-17-10") orderTier = 4;
  else if (ord === "17-10-21" || ord === "17-21-10" || ord === "10-17-21") orderTier = 3;
  else if (ord === "21-10-17" || ord === "10-21-17") orderTier = 1;
  const yr = 2000 + Number(cand.xdRaw.slice(0, 2));
  const plausibleExp = yr >= 2015 && yr <= 2050 ? 1 : 0;
  const reasonableLens = cand.sn.length >= 4 && cand.bn.length >= 3 ? 1 : 0;
  return [orderTier, plausibleExp, reasonableLens, cand.sn.length, -cand.bn.length];
}

function parsePharmaNoGs(rest) {
  const results = [];
  let steps = 0;

  function walk(idx, state, order) {
    if (steps >= 2000 || results.length >= 64) return;
    steps += 1;
    if (idx === rest.length) {
      if (state.sn && state.xdRaw && state.bn) {
        results.push({ ...state, order });
      }
      return;
    }
    const ai = rest.slice(idx, idx + 2);
    if (ai === "17" && !state.xdRaw) {
      const val = rest.slice(idx + 2, idx + 8);
      if (isValidYymmdd(val)) {
        walk(idx + 8, { ...state, xdRaw: val }, [...order, "17"]);
      }
      return;
    }
    if ((ai === "21" && !state.sn) || (ai === "10" && !state.bn)) {
      const key = ai === "21" ? "sn" : "bn";
      const valStart = idx + 2;
      const limit = Math.min(20, rest.length - valStart);
      for (let n = limit; n >= 1; n--) {
        const nxt = valStart + n;
        if (nxt < rest.length) {
          const nextAi = rest.slice(nxt, nxt + 2);
          if (nextAi !== "17" && nextAi !== "21" && nextAi !== "10") continue;
          if (
            (nextAi === "17" && state.xdRaw) ||
            (nextAi === "21" && (ai === "21" || state.sn)) ||
            (nextAi === "10" && (ai === "10" || state.bn))
          ) {
            continue;
          }
        }
        const val = rest.slice(valStart, nxt);
        if (!val || /\s/.test(val)) continue;
        walk(nxt, { ...state, [key]: val }, [...order, ai]);
      }
    }
  }

  walk(0, { sn: "", xdRaw: "", bn: "" }, []);
  if (!results.length) return null;
  let best = results[0];
  let bestScore = scorePharmaCandidate(best);
  for (let i = 1; i < results.length; i++) {
    const s = scorePharmaCandidate(results[i]);
    if (compareScoreTuples(s, bestScore) > 0) {
      best = results[i];
      bestScore = s;
    }
  }
  return best;
}

function parseGs1Item(raw, aliases = ["<GS>", "{GS}", "^]", "\u241d"]) {
  if (!raw || typeof raw !== "string") {
    throw new Error("Boş veya geçersiz karekod.");
  }
  let cleaned = raw.trim();
  let gtin = "";
  let sn = "";
  let xdRaw = "";
  let bn = "";

  if (cleaned.includes("(01)")) {
    const mGtin = cleaned.match(/\(01\)(\d{14})/);
    const mSn = cleaned.match(/\(21\)([^(]+)/);
    const mXd = cleaned.match(/\(17\)(\d{6})/);
    const mBn = cleaned.match(/\(10\)([^(]+)/);
    gtin = mGtin ? mGtin[1] : "";
    sn = mSn ? mSn[1].trim() : "";
    xdRaw = mXd ? mXd[1] : "";
    bn = mBn ? mBn[1].trim() : "";
  } else {
    let data = cleaned.replace(/^\]d2/i, "").replace(/[\r\n]/g, "");
    for (const al of aliases) {
      data = data.split(al).join(GS);
    }
    data = data.replace(/^\x1d+/, "");
    if (!data.startsWith("01") || data.length < 26) {
      throw new Error('Geçersiz GS1 DataMatrix formatı ("01" ile başlamalı).');
    }
    gtin = data.substring(2, 16);
    const rest = data.substring(16);

    if (rest.includes(GS)) {
      rest.split(GS).forEach((rawPart) => {
        let part = rawPart;
        while (part.startsWith("17") && !xdRaw && part.length >= 8) {
          const cand = part.substring(2, 8);
          if (!isValidYymmdd(cand)) break;
          xdRaw = cand;
          part = part.substring(8);
        }
        if (!part) return;
        if (part.startsWith("21") && !sn) {
          sn = part.substring(2);
        } else if (part.startsWith("10") && !bn) {
          bn = part.substring(2);
        }
      });
    } else {
      const parsed = parsePharmaNoGs(rest);
      if (!parsed) {
        throw new Error("Seri No (21), SKT (17) ve Parti No (10) ayrıştırılamadı.");
      }
      ({ sn, xdRaw, bn } = parsed);
    }
  }

  if (!/^\d{14}$/.test(gtin) || !sn || sn.length > 20 || !isValidYymmdd(xdRaw) || !bn || bn.length > 20) {
    throw new Error("Karekod alanları eksik, uzun veya geçersiz (GTIN, SN, SKT, BN).");
  }
  const yy = xdRaw.substring(0, 2);
  const mm = xdRaw.substring(2, 4);
  let dd = xdRaw.substring(4, 6);
  const monthNum = Number(mm);
  if (dd === "00") {
    dd = String(new Date(2000 + Number(yy), monthNum, 0).getDate()).padStart(2, "0");
  }
  return {
    gtin,
    sn,
    xd: `20${yy}-${mm}-${dd}`,
    bn,
    name: "",
    raw: cleaned,
  };
}

function generateSampleCode() {
  const gtins = ["08699546090011", "08699514010023", "08699525090156", "08699717010089"];
  const gtin = gtins[Math.floor(Math.random() * gtins.length)];
  const sn = "100" + Math.floor(100000000 + Math.random() * 900000000);
  const yy = 26 + Math.floor(Math.random() * 3);
  const mm = String(1 + Math.floor(Math.random() * 12)).padStart(2, "0");
  const dd = String(1 + Math.floor(Math.random() * 28)).padStart(2, "0");
  const bn = `LOT2026${String.fromCharCode(65 + Math.floor(Math.random() * 6))}`;
  return `01${gtin}21${sn}${GS}17${yy}${mm}${dd}10${bn}`;
}

function makeUid() {
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
  return `its-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
}

export async function render(container, ctx) {
  ctx.setTitle("İTS Bildirimleri");

  let pharmacies = [];
  let sessions = [];
  try {
    const [phRes, sessRes] = await Promise.all([
      apiFetch("/api/pharmacies").catch(() => ({ pharmacies: [] })),
      apiFetch("/api/sessions").catch(() => ({ sessions: [] })),
    ]);
    pharmacies = phRes.pharmacies || [];
    sessions = sessRes.sessions || [];
  } catch {
    pharmacies = [];
    sessions = [];
  }

  const activePh = pharmacies.find((p) => p.id === ctx.activePharmacyId) || pharmacies.find((p) => p.gln);
  const initGln = activePh?.gln || "8680001000001";

  let openModFlag = "";
  let prefillCodes = [];
  try {
    openModFlag = sessionStorage.getItem("sayim_its_open_module") || "";
    if (openModFlag) sessionStorage.removeItem("sayim_its_open_module");
    const rawPrefill = sessionStorage.getItem("sayim_its_prefill_codes");
    if (rawPrefill) {
      sessionStorage.removeItem("sayim_its_prefill_codes");
      const parsedCodes = JSON.parse(rawPrefill);
      if (Array.isArray(parsedCodes)) prefillCodes = parsedCodes;
    }
  } catch { /* ignore */ }

  const pendingSidInit = ctx.consumePendingItsSessionId ? ctx.consumePendingItsSessionId() : null;
  const defaultRecSid = pendingSidInit
    || (ctx.activeSessionId && sessions.some((s) => s.id === ctx.activeSessionId) ? ctx.activeSessionId : (sessions[0]?.id ?? ""));

  const validModFlag = ITS_MODULES.some((m) => m.id === openModFlag) ? openModFlag : "accept";

  const st = {
    activeModuleId: validModFlag,
    items: [],
    reconcileSessionId: defaultRecSid,
    reconcileResult: null,
    reconcileTab: "only_counted",
    lastResponseJson: null,
    lastStatusText: "Henüz gönderim yapılmadı",
    inspectorOpen: false,
    tokenVerified: false,
    tokenPreview: "",
    config: {
      mode: "simulation", // simulation | proxy
      environment: "test", // test | live
      gln: initGln,
      username: `${initGln}0000`,
      password: runtimeItsPassword,
      rememberSession: false,
    },
    context: {
      targetGln: "",
      saleMode: "retail",
      prescriptionNo: "",
      tckn: "",
      ptsStartDate: new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10),
      ptsEndDate: new Date().toISOString().slice(0, 10),
      ptsSourceGln: "",
    },
  };

  try {
    const saved = sessionStorage.getItem(ITS_SESSION_CFG_KEY);
    if (saved) {
      const parsed = JSON.parse(saved);
      if (parsed && typeof parsed === "object") {
        const {
          mode,
          environment,
          gln,
          username,
          rememberSession,
        } = parsed;
        st.config = {
          ...st.config,
          ...(mode ? { mode } : {}),
          ...(environment ? { environment } : {}),
          ...(gln !== undefined ? { gln } : {}),
          ...(username !== undefined ? { username } : {}),
          rememberSession: Boolean(rememberSession),
          password: runtimeItsPassword,
        };
        if ("password" in parsed) {
          sessionStorage.setItem(
            ITS_SESSION_CFG_KEY,
            JSON.stringify({
              mode: st.config.mode,
              environment: st.config.environment,
              gln: st.config.gln,
              username: st.config.username,
              rememberSession: st.config.rememberSession,
            }),
          );
        }
      }
    }
  } catch { /* ignore */ }

  const saveSessionCfg = () => {
    runtimeItsPassword = st.config.password || "";
    try {
      if (st.config.rememberSession) {
        sessionStorage.setItem(
          ITS_SESSION_CFG_KEY,
          JSON.stringify({
            mode: st.config.mode,
            environment: st.config.environment,
            gln: st.config.gln,
            username: st.config.username,
            rememberSession: true,
          }),
        );
      } else {
        sessionStorage.removeItem(ITS_SESSION_CFG_KEY);
      }
    } catch { /* ignore */ }
  };

  const getMod = () => ITS_MODULES.find((m) => m.id === st.activeModuleId) || ITS_MODULES[0];

  const getEndpoint = () => {
    const mod = getMod();
    if (mod.id === "sale") {
      return st.context.saleMode === "prescription"
        ? "/prescription/app/pharmacysale/"
        : "/common/app/retail/";
    }
    return mod.endpoint;
  };

  const buildPayload = () => {
    const mod = getMod();
    if (mod.isPtsModule) {
      return {
        sourceGln: st.context.ptsSourceGln || "",
        destinationGln: st.config.gln || "",
        startDate: st.context.ptsStartDate,
        endDate: st.context.ptsEndDate,
        bringNotDownloaded: true,
      };
    }
    const payload = {};
    if (mod.requiresTargetGln && st.context.targetGln) {
      payload.to = st.context.targetGln;
    }
    if (mod.id === "sale") {
      if (st.context.saleMode === "prescription") {
        payload.dt = "S";
        payload.fr = st.config.gln;
        if (st.context.prescriptionNo) payload.prescriptionNumber = st.context.prescriptionNo;
        if (st.context.tckn) payload.patientTckn = st.context.tckn;
      } else {
        payload.to = "0000000000000";
      }
    }
    payload.productList = st.items.map((i) => ({
      gtin: i.gtin,
      sn: i.sn,
      xd: i.xd,
      bn: i.bn,
    }));
    return payload;
  };

  const gtinNameCache = new Map();
  const pendingGtins = new Set();

  async function resolveCatalogNames(gtins) {
    const uniq = Array.from(new Set((gtins || []).filter((g) => typeof g === "string" && g.trim())));
    if (!uniq.length) return;

    let touched = false;
    const missing = [];
    for (const g of uniq) {
      if (gtinNameCache.has(g)) {
        const cached = gtinNameCache.get(g);
        if (cached) {
          for (const it of st.items) {
            if (it.gtin === g && !it.name) {
              it.name = cached;
              touched = true;
            }
          }
        }
      } else if (!pendingGtins.has(g)) {
        missing.push(g);
      }
    }
    if (touched) drawTable();
    if (!missing.length) return;

    missing.forEach((g) => pendingGtins.add(g));
    drawTable();
    try {
      const res = await apiFetch("/api/its/lookup-gtins", {
        method: "POST",
        body: { gtins: missing },
      });
      const names = res.names || {};
      for (const g of missing) {
        const found = names[g] || "";
        gtinNameCache.set(g, found);
        if (found) {
          for (const it of st.items) {
            if (it.gtin === g && !it.name) {
              it.name = found;
            }
          }
        }
      }
    } catch {
      // Katalog sorgusu başarısız olursa karekod okutma akışı kesilmez.
    } finally {
      missing.forEach((g) => pendingGtins.delete(g));
      drawTable();
    }
  }

  const addParsedItem = (parsed) => {
    if (st.items.some((i) => i.gtin === parsed.gtin && i.sn === parsed.sn)) {
      return false;
    }
    const item = { ...parsed };
    if (item.name) {
      gtinNameCache.set(item.gtin, item.name);
    } else if (gtinNameCache.get(item.gtin)) {
      item.name = gtinNameCache.get(item.gtin);
    }
    st.items.unshift({
      id: makeUid(),
      ...item,
      status: "pending",
      itsCode: null,
      itsMessage: "Bekliyor",
    });
    return true;
  };

  async function loadFromSession(sid) {
    const res = await apiFetch(`/api/its/session-items/${sid}`);
    const loaded = res.items || [];
    let added = 0;
    let dup = 0;
    const missingGtins = new Set();
    for (const it of loaded) {
      if (!it.gtin || !it.sn) continue;
      if (it.name) gtinNameCache.set(it.gtin, it.name);
      else missingGtins.add(it.gtin);
      if (addParsedItem({
        gtin: it.gtin,
        sn: it.sn,
        xd: it.xd || "",
        bn: it.bn || "",
        name: it.name || "",
        raw: it.raw || "",
      })) {
        added++;
      } else {
        dup++;
      }
    }
    if (res.session?.pharmacy_gln && st.config.gln !== res.session.pharmacy_gln) {
      const wasDefault = st.config.username === `${st.config.gln}0000`;
      st.config.gln = res.session.pharmacy_gln;
      if (wasDefault || !st.config.username) st.config.username = `${res.session.pharmacy_gln}0000`;
      saveSessionCfg();
    }
    drawAll();
    if (missingGtins.size) {
      resolveCatalogNames(Array.from(missingGtins));
    }
    if (!loaded.length) {
      toast("Bu oturumda aktarılacak seri numaralı ilaç karekodu bulunamadı", "warn");
    } else {
      toast(`${added} karekod oturumdan yüklendi${dup ? ` (${dup} mükerrer atlandı)` : ""}`, added ? "ok" : "warn");
    }
  }

  function downloadText(content, filename, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function openLoadSessionModal() {
    if (!sessions.length) {
      toast("Yüklenecek sayım oturumu bulunamadı", "warn");
      return;
    }
    const defaultSid = ctx.activeSessionId && sessions.some((s) => s.id === ctx.activeSessionId)
      ? ctx.activeSessionId
      : sessions[0].id;
    openModal({
      title: "Sayım Oturumundan Karekod Yükle",
      body: `
        <div class="field">
          <label for="its-sess-pick">Sayım Oturumu</label>
          <select id="its-sess-pick">
            ${sessions.map((s) => `<option value="${s.id}" ${s.id === defaultSid ? "selected" : ""}>#${s.id} ${s.pharmacy_name ? `${esc(s.pharmacy_name)} — ` : ""}${esc(s.name)} (${fmtNum(s.scans)} okuma)</option>`).join("")}
          </select>
        </div>
        <p class="soft" style="font-size:12.5px;margin:0;">Seçilen oturumda okutulan tüm silinmemiş seri numaralı ilaç karekodları (GTIN, Seri No, SKT, Parti No) İTS listesine aktarılır.</p>
      `,
      actions: [
        { label: "Vazgeç", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Karekodları Yükle",
          className: "btn-primary",
          onClick: async (root, close) => {
            const pickSid = Number(root.querySelector("#its-sess-pick").value);
            close();
            try {
              await loadFromSession(pickSid);
            } catch (e) {
              toast(e.message, "error");
            }
          },
        },
      ],
    });
  }

  function openBulkPasteModal() {
    openModal({
      title: "Toplu Karekod Yapıştır",
      body: `
        <p class="soft" style="font-size:12.5px;margin-top:0;">Her satıra bir GS1 DataMatrix karekod yapıştırın. Geçerli karekodlar ayrıştırılıp listeye eklenecektir.</p>
        <div class="field">
          <textarea id="its-bulk-text" rows="7" class="mono" placeholder="010869954609001121100000012345<GS>1727123110LOT2026A&#10;(01)08699514010023(21)SN99887766(17)280630(10)P2026B"></textarea>
        </div>
      `,
      onMount: (root) => {
        const ta = root.querySelector("#its-bulk-text");
        if (ta) setTimeout(() => ta.focus(), 20);
      },
      actions: [
        { label: "İptal", className: "btn-ghost", onClick: (_, close) => close() },
        {
          label: "Listeye Ekle",
          className: "btn-primary",
          onClick: (root, close) => {
            const lines = (root.querySelector("#its-bulk-text").value || "")
              .split(/\r?\n/)
              .map((l) => l.trim())
              .filter(Boolean);
            if (!lines.length) {
              toast("Lütfen en az bir karekod yapıştırın", "warn");
              return;
            }
            const aliases = ctx.config.gs_aliases || ["<GS>", "{GS}", "^]", "\u241d"];
            let added = 0;
            let dup = 0;
            let bad = 0;
            const addedGtins = new Set();
            for (const line of lines) {
              try {
                const parsed = parseGs1Item(line, aliases);
                if (addParsedItem(parsed)) {
                  added++;
                  addedGtins.add(parsed.gtin);
                } else {
                  dup++;
                }
              } catch {
                bad++;
              }
            }
            close();
            drawTable();
            drawInspector();
            if (addedGtins.size) resolveCatalogNames(Array.from(addedGtins));
            toast(`${added} eklendi, ${dup} mükerrer, ${bad} hatalı`, added > 0 ? "ok" : "warn");
          },
        },
      ],
    });
  }

  function openSettingsModal() {
    const glnPharmacies = pharmacies.filter((p) => p.gln);
    openModal({
      title: "İTS Bağlantı & Kimlik Ayarları",
      size: "lg",
      body: `
        <div class="field" style="margin-bottom:12px;">
          <label>Çalışma Modu</label>
          <div class="grid-2" style="gap:10px;">
            <label class="card" style="padding:10px;cursor:pointer;display:flex;gap:8px;align-items:flex-start;">
              <input type="radio" name="itsMode" value="simulation" ${st.config.mode === "simulation" ? "checked" : ""}>
              <div>
                <strong>Simülasyon Modu (Demo)</strong>
                <div class="soft" style="font-size:12px;">İTS sunucusuna bağlanmadan test yanıtı üretir</div>
              </div>
            </label>
            <label class="card" style="padding:10px;cursor:pointer;display:flex;gap:8px;align-items:flex-start;">
              <input type="radio" name="itsMode" value="proxy" ${st.config.mode === "proxy" ? "checked" : ""}>
              <div>
                <strong>Gerçek İTS Bağlantısı (Dahili Proxy)</strong>
                <div class="soft" style="font-size:12px;">Sayım sunucusu üzerinden doğrudan İTS v2 REST API</div>
              </div>
            </label>
          </div>
        </div>

        <div class="form-row">
          <div class="field" style="flex:1;">
            <label for="its-cfg-env">İTS Ortamı</label>
            <select id="its-cfg-env">
              <option value="test" ${st.config.environment === "test" ? "selected" : ""}>İTS Test (itstest2.saglik.gov.tr)</option>
              <option value="live" ${st.config.environment === "live" ? "selected" : ""}>İTS Canlı (its2.saglik.gov.tr)</option>
            </select>
          </div>
          ${glnPharmacies.length ? `
            <div class="field" style="flex:1;">
              <label for="its-cfg-ph">Kayıtlı Eczaneden GLN Seç</label>
              <select id="its-cfg-ph">
                <option value="">— Eczane Seçiniz —</option>
                ${glnPharmacies.map((p) => `<option value="${esc(p.gln)}" ${p.gln === st.config.gln ? "selected" : ""}>${esc(p.name)} (${esc(p.gln)})</option>`).join("")}
              </select>
            </div>
          ` : ""}
        </div>

        <div class="form-row">
          <div class="field" style="flex:1;">
            <label for="its-cfg-gln">Eczane GLN (13 Hane)</label>
            <input id="its-cfg-gln" type="text" class="mono" maxlength="13" inputmode="numeric" value="${esc(st.config.gln)}" placeholder="8680001000001">
          </div>
          <div class="field" style="flex:1;">
            <label for="its-cfg-user">İTS Kullanıcı Adı</label>
            <input id="its-cfg-user" type="text" class="mono" value="${esc(st.config.username)}" placeholder="86800010000010000">
          </div>
        </div>

        <div class="field">
          <label for="its-cfg-pass">İTS Parola</label>
          <div style="display:flex;gap:8px;">
            <input id="its-cfg-pass" type="password" autocomplete="off" value="${esc(st.config.password)}" placeholder="İTS Web Servis Parolanız">
            <button id="its-toggle-pass" type="button" class="btn btn-outline">Göster</button>
          </div>
        </div>

        <label class="check-row" style="margin:6px 0 10px;">
          <input id="its-cfg-remember" type="checkbox" ${st.config.rememberSession ? "checked" : ""}>
          <span>GLN ve kullanıcı ayarlarını bu sekmede hatırla (İTS parolası güvenlik gereği tarayıcı depolamasına yazılmaz, yalnızca RAM'de tutulur).</span>
        </label>

        <div id="its-token-box" class="alert hidden" style="margin-bottom:8px;"></div>
      `,
      onMount: (root) => {
        const glnIn = root.querySelector("#its-cfg-gln");
        const userIn = root.querySelector("#its-cfg-user");
        const passIn = root.querySelector("#its-cfg-pass");
        const phSel = root.querySelector("#its-cfg-ph");
        const togglePass = root.querySelector("#its-toggle-pass");
        const box = root.querySelector("#its-token-box");

        const syncUserFromGln = (digits) => {
          const cur = userIn.value.trim();
          if (digits.length === 13 && (!cur || (cur.endsWith("0000") && cur.length === 17))) {
            userIn.value = `${digits}0000`;
          }
        };

        glnIn.addEventListener("input", () => {
          const digits = glnIn.value.replace(/\D/g, "").slice(0, 13);
          glnIn.value = digits;
          syncUserFromGln(digits);
        });

        if (phSel) {
          phSel.onchange = () => {
            if (!phSel.value) return;
            glnIn.value = phSel.value;
            syncUserFromGln(phSel.value);
          };
        }

        togglePass.onclick = () => {
          const show = passIn.type === "password";
          passIn.type = show ? "text" : "password";
          togglePass.textContent = show ? "Gizle" : "Göster";
        };

        const testBtn = Array.from(root.querySelectorAll("#modal-foot-slot button"))
          .find((b) => b.textContent === "Bağlantıyı ve Token'ı Test Et");
        if (testBtn) {
          testBtn.onclick = async () => {
            const environment = root.querySelector("#its-cfg-env").value;
            const username = userIn.value.trim();
            const password = passIn.value;
            if (!username || !password) {
              box.className = "alert alert-error";
              box.textContent = "Token testi için İTS Kullanıcı Adı ve Parola alanlarını doldurun.";
              return;
            }
            testBtn.disabled = true;
            testBtn.textContent = "Test ediliyor...";
            box.className = "alert hidden";
            try {
              const res = await apiFetch("/api/its/token", {
                method: "POST",
                skipAuthRedirect: true,
                body: { environment, username, password },
              });
              st.tokenVerified = true;
              st.tokenPreview = res.token_preview || "";
              const proxyRadio = root.querySelector('input[name="itsMode"][value="proxy"]');
              if (proxyRadio) proxyRadio.checked = true;
              box.className = "alert alert-ok";
              box.innerHTML = `<span>Bağlantı başarılı! Önizleme: <code class="mono">${esc(st.tokenPreview)}</code></span>`;
            } catch (e) {
              st.tokenVerified = false;
              box.className = "alert alert-error";
              box.textContent = `Token alınamadı: ${e.message}`;
            } finally {
              testBtn.disabled = false;
              testBtn.textContent = "Bağlantıyı ve Token'ı Test Et";
            }
          };
        }
      },
      actions: [
        { label: "Kapat", className: "btn-ghost", onClick: (_, close) => close() },
        { label: "Bağlantıyı ve Token'ı Test Et", className: "btn-outline" },
        {
          label: "Ayarları Uygula",
          className: "btn-primary",
          onClick: (root, close) => {
            const gln = root.querySelector("#its-cfg-gln").value.trim();
            if (gln && !/^\d{13}$/.test(gln)) {
              toast("Eczane GLN numarası 13 haneli rakam olmalıdır", "error");
              return;
            }
            const modeEl = root.querySelector('input[name="itsMode"]:checked');
            st.config = {
              mode: modeEl ? modeEl.value : "simulation",
              environment: root.querySelector("#its-cfg-env").value,
              gln,
              username: root.querySelector("#its-cfg-user").value.trim(),
              password: root.querySelector("#its-cfg-pass").value,
              rememberSession: root.querySelector("#its-cfg-remember").checked,
            };
            saveSessionCfg();
            close();
            drawHeaderStatus();
            drawInspector();
            toast("İTS bağlantı ve kimlik ayarları güncellendi", "ok");
          },
        },
      ],
    });
  }

  async function simulateItsCall(mod, payload) {
    await new Promise((r) => setTimeout(r, 350));
    if (mod.isPtsModule) {
      return {
        transferDetails: [
          {
            transferId: 904512,
            sourceGln: "8680001001001",
            destinationGln: st.config.gln,
            packageCount: 1,
            date: st.context.ptsEndDate,
          },
        ],
        message: "Simülasyon PTS sorgusu başarılı.",
      };
    }
    const list = (payload.productList || []).map((p) => ({
      gtin: p.gtin,
      sn: p.sn,
      uc: "00000",
      message: mod.id === "verify" ? "Ürün Doğrulandı (Simülasyon)" : "İşlem Başarılı (Simülasyon)",
    }));
    return {
      notificationId: Number(String(Date.now()).slice(-8)),
      productList: list,
    };
  }

  function applyItsResponse(mod, responseData) {
    if (mod.isPtsModule) {
      toast("PTS sorgusu tamamlandı; detaylar JSON Yanıt panelindedir.", "ok");
      return;
    }
    const list = responseData.productList || responseData.responseObjectList || [];
    if (!Array.isArray(list) || !list.length) {
      toast("İTS yanıtı alındı; detaylar JSON önizleme panelindedir.", "info");
      return;
    }
    const rmap = new Map();
    list.forEach((r) => rmap.set(`${r.gtin}_${r.sn}`, r));
    let okCount = 0;
    let errCount = 0;
    for (const item of st.items) {
      const found = rmap.get(`${item.gtin}_${item.sn}`);
      if (found) {
        const code = String(found.uc ?? found.responseCode ?? "00000");
        const isOk = code === "00000" || code === "0";
        item.status = isOk ? "success" : "error";
        item.itsCode = code;
        item.itsMessage = found.message || found.responseMessage || (isOk ? "Başarılı" : "Hata");
        if (isOk) okCount++;
        else errCount++;
      }
    }
    toast(
      errCount === 0
        ? `Bildirim tamamlandı: ${okCount} ürün işlendi`
        : `Tamamlandı: ${okCount} başarılı, ${errCount} hatalı`,
      errCount === 0 ? "ok" : "warn",
    );
  }

  container.innerHTML = `
    <div class="card">
      <div class="card-head" style="margin-bottom:10px;gap:10px;flex-wrap:wrap;">
        <div>
          <h3 class="card-title">İTS v2 İşlem Modülleri</h3>
          <div class="soft" style="font-size:12.5px;">
            Aktif GLN: <strong id="its-gln-lbl" class="mono"></strong> · Kullanıcı: <strong id="its-user-lbl" class="mono"></strong>
          </div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <span id="its-conn-badge" class="badge badge-warn">Simülasyon Modu</span>
          <button id="its-settings-btn" type="button" class="btn btn-sm btn-outline">${icons.system} İTS Bağlantı &amp; Kimlik Ayarları</button>
        </div>
      </div>
      <div id="its-modules-grid" class="its-modules-grid"></div>
    </div>

    <div id="its-reconcile-card" class="card hidden"></div>

    <div id="its-work-card" class="card">
      <div class="card-head" style="margin-bottom:12px;">
        <div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <h3 id="its-active-title" class="card-title">Mal Alım Bildirimi</h3>
            <span id="its-active-endpoint" class="badge badge-neutral mono">/common/app/accept/</span>
          </div>
          <div id="its-active-desc" class="soft" style="font-size:12.5px;margin-top:3px;"></div>
        </div>
      </div>

      <div id="its-context-area" style="margin-bottom:12px;"></div>

      <div>
        <label for="its-barcode-input" style="display:block;font-size:12.5px;font-weight:600;color:var(--text-muted);margin-bottom:6px;">
          Karekod (GS1 DataMatrix) Okutma Alanı <span class="soft">— Enter veya Listeye Ekle ile ekleyin</span>
        </label>
        <div class="scan-input-row">
          <div class="scan-input-wrap">
            <input id="its-barcode-input" class="scan-input" type="text" autocomplete="off" spellcheck="false" placeholder="010869954609001121100000012345<GS>1727123110LOT2026A">
          </div>
          <button id="its-add-btn" type="button" class="btn btn-primary btn-lg">Listeye Ekle</button>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;align-items:center;">
          <button id="its-load-session-btn" type="button" class="btn btn-sm btn-primary">${icons.sessions} Sayım Oturumundan Yükle</button>
          <button id="its-sample-btn" type="button" class="btn btn-sm btn-outline">${icons.plus} Örnek Karekod Okut</button>
          <button id="its-bulk-btn" type="button" class="btn btn-sm btn-outline">Toplu Yapıştır</button>
          <button id="its-clear-btn" type="button" class="btn btn-sm btn-ghost" style="margin-left:auto;">Listeyi Temizle</button>
        </div>
      </div>
    </div>

    <div id="its-list-card" class="card">
      <div class="card-head" style="gap:10px;flex-wrap:wrap;">
        <div class="pills">
          <span class="badge badge-neutral">Toplam: <strong id="its-stat-total" class="num">0</strong></span>
          <span class="badge badge-ok">Başarılı: <strong id="its-stat-ok" class="num">0</strong></span>
          <span class="badge badge-error">Hatalı: <strong id="its-stat-err" class="num">0</strong></span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button id="its-csv-btn" type="button" class="btn btn-sm btn-outline">${icons.download} CSV İndir</button>
          <button id="its-json-btn" type="button" class="btn btn-sm btn-outline">${icons.download} JSON İndir</button>
          <button id="its-send-btn" type="button" class="btn btn-primary">Bildirimi İTS'ye Gönder</button>
        </div>
      </div>
      <div id="its-table-wrap"></div>
    </div>

    <div id="its-json-card" class="card">
      <div class="card-head" style="margin-bottom:0;">
        <div>
          <h3 class="card-title">İTS v2 JSON İstek / Yanıt Önizleme</h3>
          <div class="soft" style="font-size:12px;">Giden JSON gövdesini ve İTS sunucusundan dönen ham yanıtı inceleyin.</div>
        </div>
        <button id="its-inspector-toggle" type="button" class="btn btn-sm btn-outline">Göster / Gizle</button>
      </div>
      <div id="its-inspector-content" class="hidden" style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);">
        <div class="its-json-grid">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
              <strong style="font-size:12px;">Giden JSON İsteği</strong>
              <button id="its-copy-req" type="button" class="btn btn-sm btn-ghost">Kopyala</button>
            </div>
            <div id="its-endpoint-bar" class="badge badge-neutral mono" style="margin-bottom:6px;">POST /common/app/accept/</div>
            <pre id="its-req-json" class="its-pre">{}</pre>
          </div>
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
              <strong style="font-size:12px;">Gelen İTS Yanıtı</strong>
              <button id="its-copy-res" type="button" class="btn btn-sm btn-ghost">Kopyala</button>
            </div>
            <div id="its-status-bar" class="badge badge-neutral mono" style="margin-bottom:6px;">Henüz gönderim yapılmadı</div>
            <pre id="its-res-json" class="its-pre">// Bildirim gönderildiğinde İTS yanıtı burada görünür</pre>
          </div>
        </div>
      </div>
    </div>
  `;

  const glnLbl = container.querySelector("#its-gln-lbl");
  const userLbl = container.querySelector("#its-user-lbl");
  const connBadge = container.querySelector("#its-conn-badge");
  const modsGrid = container.querySelector("#its-modules-grid");
  const reconcileCard = container.querySelector("#its-reconcile-card");
  const workCard = container.querySelector("#its-work-card");
  const listCard = container.querySelector("#its-list-card");
  const jsonCard = container.querySelector("#its-json-card");
  const titleEl = container.querySelector("#its-active-title");
  const epEl = container.querySelector("#its-active-endpoint");
  const descEl = container.querySelector("#its-active-desc");
  const ctxArea = container.querySelector("#its-context-area");
  const bcInput = container.querySelector("#its-barcode-input");
  const tableWrap = container.querySelector("#its-table-wrap");
  const statTotal = container.querySelector("#its-stat-total");
  const statOk = container.querySelector("#its-stat-ok");
  const statErr = container.querySelector("#its-stat-err");
  const sendBtn = container.querySelector("#its-send-btn");
  const inspContent = container.querySelector("#its-inspector-content");
  const epBar = container.querySelector("#its-endpoint-bar");
  const stBar = container.querySelector("#its-status-bar");
  const reqPre = container.querySelector("#its-req-json");
  const resPre = container.querySelector("#its-res-json");

  function drawHeaderStatus() {
    glnLbl.textContent = st.config.gln || "Girilmedi";
    userLbl.textContent = st.config.username || "Girilmedi";
    connBadge.className = "badge";
    if (st.config.mode === "simulation") {
      connBadge.classList.add("badge-warn");
      connBadge.textContent = "Simülasyon Modu";
    } else if (st.config.environment === "live") {
      connBadge.classList.add("badge-ok");
      connBadge.textContent = st.tokenVerified ? "İTS Canlı (Doğrulandı)" : "İTS Canlı (Dahili Proxy)";
    } else {
      connBadge.classList.add("badge-primary");
      connBadge.textContent = st.tokenVerified ? "İTS Test (Doğrulandı)" : "İTS Test (Dahili Proxy)";
    }
  }

  function drawModules() {
    modsGrid.innerHTML = ITS_MODULES.map((m) => `
      <button type="button" class="its-mod-btn ${m.id === st.activeModuleId ? "active" : ""}" data-mod="${m.id}">
        <strong>${esc(m.name)}</strong>
        <span>${esc(m.subtitle)}</span>
      </button>
    `).join("");
    modsGrid.querySelectorAll(".its-mod-btn").forEach((b) => {
      b.onclick = () => {
        st.activeModuleId = b.dataset.mod;
        st.items.forEach((it) => {
          it.status = "pending";
          it.itsCode = null;
          it.itsMessage = "Bekliyor";
        });
        st.lastResponseJson = null;
        st.lastStatusText = "Henüz gönderim yapılmadı";
        drawAll();
        bcInput.focus();
      };
    });
  }

  function drawContext() {
    const mod = getMod();
    titleEl.textContent = mod.name;
    epEl.textContent = getEndpoint();
    descEl.textContent = mod.description;
    sendBtn.textContent = mod.isPtsModule ? "PTS Paketlerini İTS'den Sorgula" : "Bildirimi İTS'ye Gönder";

    if (mod.hasSaleToggle) {
      const isRx = st.context.saleMode === "prescription";
      ctxArea.innerHTML = `
        <div class="alert alert-info" style="flex-direction:column;align-items:stretch;">
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <strong style="font-size:12.5px;">Satış Türü:</strong>
            <button id="its-sale-retail" type="button" class="btn btn-sm ${!isRx ? "btn-primary" : "btn-outline"}">Elden / Perakende (/common/app/retail/)</button>
            <button id="its-sale-rx" type="button" class="btn btn-sm ${isRx ? "btn-primary" : "btn-outline"}">Reçeteli Satış (/prescription/app/pharmacysale/)</button>
          </div>
          ${isRx ? `
            <div class="form-row" style="margin-top:8px;">
              <div class="field"><label for="its-rx-no">Reçete No</label><input id="its-rx-no" type="text" value="${esc(st.context.prescriptionNo)}" placeholder="ör. 2A8F9K1"></div>
              <div class="field"><label for="its-tckn">Hasta TCKN</label><input id="its-tckn" type="text" maxlength="11" inputmode="numeric" value="${esc(st.context.tckn)}" placeholder="11 haneli TCKN"></div>
            </div>
          ` : ""}
        </div>
      `;
      ctxArea.querySelector("#its-sale-retail").onclick = () => {
        st.context.saleMode = "retail";
        drawContext();
        drawInspector();
      };
      ctxArea.querySelector("#its-sale-rx").onclick = () => {
        st.context.saleMode = "prescription";
        drawContext();
        drawInspector();
      };
      const rxIn = ctxArea.querySelector("#its-rx-no");
      const tcIn = ctxArea.querySelector("#its-tckn");
      if (rxIn) rxIn.oninput = () => { st.context.prescriptionNo = rxIn.value.trim(); drawInspector(); };
      if (tcIn) tcIn.oninput = () => {
        st.context.tckn = tcIn.value.replace(/\D/g, "").slice(0, 11);
        tcIn.value = st.context.tckn;
        drawInspector();
      };
      return;
    }

    if (mod.requiresTargetGln) {
      const phOpts = pharmacies
        .filter((p) => p.gln)
        .map((p) => ({ name: `${p.name} (${p.district})`, gln: p.gln }));
      const allGlnChoices = [...phOpts, ...QUICK_GLNS];
      ctxArea.innerHTML = `
        <div class="form-row">
          <div class="field" style="flex:1;">
            <label for="its-target-gln">${esc(mod.targetGlnLabel || "Karşı Taraf GLN (13 Hane)")} ${mod.targetGlnOptional ? "" : "*"}</label>
            <input id="its-target-gln" type="text" class="mono" maxlength="13" inputmode="numeric" value="${esc(st.context.targetGln)}" placeholder="8680001001001">
          </div>
          <div class="field" style="flex:1;">
            <label for="its-quick-gln">Kayıtlı Eczane / Depo Hızlı Seçim</label>
            <select id="its-quick-gln">
              <option value="">— Listeden Seçin —</option>
              ${allGlnChoices.map((x) => `<option value="${esc(x.gln)}" ${x.gln === st.context.targetGln ? "selected" : ""}>${esc(x.name)} (${esc(x.gln)})</option>`).join("")}
            </select>
          </div>
        </div>
      `;
      const glnIn = ctxArea.querySelector("#its-target-gln");
      const qSel = ctxArea.querySelector("#its-quick-gln");
      glnIn.oninput = () => {
        st.context.targetGln = glnIn.value.replace(/\D/g, "").slice(0, 13);
        glnIn.value = st.context.targetGln;
        drawInspector();
      };
      qSel.onchange = () => {
        if (!qSel.value) return;
        st.context.targetGln = qSel.value;
        glnIn.value = qSel.value;
        drawInspector();
        bcInput.focus();
      };
      return;
    }

    if (mod.isPtsModule) {
      ctxArea.innerHTML = `
        <div class="alert alert-info" style="flex-direction:column;align-items:stretch;">
          <div class="form-row">
            <div class="field"><label for="its-pts-start">Başlangıç Tarihi</label><input id="its-pts-start" type="date" value="${esc(st.context.ptsStartDate)}"></div>
            <div class="field"><label for="its-pts-end">Bitiş Tarihi</label><input id="its-pts-end" type="date" value="${esc(st.context.ptsEndDate)}"></div>
            <div class="field"><label for="its-pts-src">Gönderici Depo GLN</label><input id="its-pts-src" type="text" class="mono" maxlength="13" value="${esc(st.context.ptsSourceGln)}" placeholder="Tümü için boş bırakın"></div>
          </div>
          <div style="display:flex;justify-content:flex-end;margin-top:8px;">
            <button id="its-pts-demo" type="button" class="btn btn-sm btn-primary">${icons.plus} Örnek PTS Paketini Çek (5 Ürün)</button>
          </div>
        </div>
      `;
      ctxArea.querySelector("#its-pts-start").onchange = (e) => { st.context.ptsStartDate = e.target.value; drawInspector(); };
      ctxArea.querySelector("#its-pts-end").onchange = (e) => { st.context.ptsEndDate = e.target.value; drawInspector(); };
      ctxArea.querySelector("#its-pts-src").oninput = (e) => {
        st.context.ptsSourceGln = e.target.value.replace(/\D/g, "").slice(0, 13);
        e.target.value = st.context.ptsSourceGln;
        drawInspector();
      };
      ctxArea.querySelector("#its-pts-demo").onclick = () => {
        let added = 0;
        const addedGtins = new Set();
        for (let i = 0; i < 5; i++) {
          const parsed = parseGs1Item(generateSampleCode());
          if (addParsedItem(parsed)) {
            added++;
            addedGtins.add(parsed.gtin);
          }
        }
        drawTable();
        drawInspector();
        if (addedGtins.size) resolveCatalogNames(Array.from(addedGtins));
        toast(`Örnek PTS paketinden ${added} adet ürün eklendi`, "ok");
      };
      return;
    }

    ctxArea.innerHTML = "";
  }

  function drawTable() {
    const total = st.items.length;
    const okCnt = st.items.filter((i) => i.status === "success").length;
    const errCnt = st.items.filter((i) => i.status === "error").length;
    statTotal.textContent = fmtNum(total);
    statOk.textContent = fmtNum(okCnt);
    statErr.textContent = fmtNum(errCnt);
    sendBtn.disabled = !getMod().isPtsModule && total === 0;

    if (!total) {
      tableWrap.innerHTML = `<div class="empty-state">Henüz karekod eklenmedi. USB okuyucudan okutun veya <strong>Sayım Oturumundan Yükle</strong> düğmesini kullanın.</div>`;
      return;
    }

    tableWrap.innerHTML = `
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Ürün Adı / GTIN</th>
              <th>Seri No (SN)</th>
              <th>SKT (XD)</th>
              <th>Parti No (BN)</th>
              <th>Durum / İTS Yanıtı</th>
              <th class="td-right">Sil</th>
            </tr>
          </thead>
          <tbody>
            ${st.items.map((it, idx) => {
              let badge = `<span class="badge badge-neutral">Bekliyor</span>`;
              if (it.status === "success") badge = `<span class="badge badge-ok">${esc(it.itsCode)} — ${esc(it.itsMessage)}</span>`;
              else if (it.status === "error") badge = `<span class="badge badge-error">${esc(it.itsCode)} — ${esc(it.itsMessage)}</span>`;
              let prodCell;
              if (it.name) {
                prodCell = `<div><strong>${esc(it.name)}</strong></div><div class="mono soft" style="font-size:11.5px;">${esc(it.gtin)}</div>`;
              } else if (pendingGtins.has(it.gtin)) {
                prodCell = `<div class="mono">${esc(it.gtin)}</div><div class="soft" style="font-size:11.5px;">Katalogdan aranıyor...</div>`;
              } else if (gtinNameCache.has(it.gtin)) {
                prodCell = `<div class="mono">${esc(it.gtin)}</div><div class="soft" style="font-size:11.5px;">Katalogda kayıtlı değil</div>`;
              } else {
                prodCell = `<div class="mono">${esc(it.gtin)}</div>`;
              }
              return `
                <tr>
                  <td class="soft num">${total - idx}</td>
                  <td>${prodCell}</td>
                  <td class="mono"><strong>${esc(it.sn)}</strong></td>
                  <td class="num">${esc(fmtDate(it.xd))}</td>
                  <td class="mono">${esc(it.bn)}</td>
                  <td>${badge}</td>
                  <td class="td-actions"><button type="button" class="btn btn-sm btn-ghost its-del-row" data-id="${esc(it.id)}">Sil</button></td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
    tableWrap.querySelectorAll(".its-del-row").forEach((btn) => {
      btn.onclick = () => {
        st.items = st.items.filter((x) => x.id !== btn.dataset.id);
        drawTable();
        drawInspector();
        bcInput.focus();
      };
    });
  }

  function drawInspector() {
    const baseHost = st.config.environment === "live" ? "https://its2.saglik.gov.tr" : "https://itstest2.saglik.gov.tr";
    epBar.textContent = `POST ${baseHost}${getEndpoint()}`;
    stBar.textContent = st.lastStatusText;
    reqPre.textContent = JSON.stringify(buildPayload(), null, 2);
    resPre.textContent = st.lastResponseJson
      ? JSON.stringify(st.lastResponseJson, null, 2)
      : "// Bildirim gönderildiğinde İTS yanıtı burada görünür";
  }

  function transferReconcileToModule(list, targetModuleId) {
    if (!list || !list.length) {
      toast("Aktarılacak karekod bulunmuyor", "warn");
      return;
    }
    st.items = [];
    let added = 0;
    for (const r of list) {
      if (addParsedItem({
        gtin: r.gtin,
        sn: r.sn,
        xd: r.xd || "",
        bn: r.bn || "",
        name: r.name || "",
        raw: r.raw || "",
      })) {
        added++;
      }
    }
    st.activeModuleId = targetModuleId;
    st.lastResponseJson = null;
    st.lastStatusText = "Henüz gönderim yapılmadı";
    drawAll();
    toast(`${added} karekod ${getMod().name} listesine aktarıldı`, "ok");
  }

  function exportReconcileCsv(list, label) {
    if (!list || !list.length) {
      toast("Dışa aktarılacak kayıt yok", "warn");
      return;
    }
    const header = ["GTIN", "SeriNo", "UrunAdi", "SKT", "LOT", "Raf", "Karekod"];
    const rows = list.map((r) => [
      `="${r.gtin}"`,
      `="${r.sn}"`,
      `"${String(r.name || "").replace(/"/g, '""')}"`,
      r.xd || "",
      r.bn || "",
      `"${String(r.area || "").replace(/"/g, '""')}"`,
      `"${String(r.raw || "").replace(/"/g, '""')}"`,
    ]);
    const csv = "\uFEFF" + [header.join(";"), ...rows.map((x) => x.join(";"))].join("\r\n");
    downloadText(csv, `its_mutabakat_${label}_${st.reconcileSessionId}.csv`, "text/csv;charset=utf-8;");
    toast("Mutabakat CSV dosyası indirildi", "ok");
  }

  function drawReconcileCard() {
    const res = st.reconcileResult;
    const sum = res?.summary || null;
    const activeTab = st.reconcileTab || "only_counted";
    const tabRows = res
      ? (activeTab === "only_counted" ? res.only_counted : activeTab === "only_its" ? res.only_its : res.matched) || []
      : [];

    reconcileCard.innerHTML = `
      <div class="card-head" style="margin-bottom:12px;">
        <div>
          <h3 class="card-title">İTS Sahiplik &amp; Karekod Mutabakatı</h3>
          <div class="soft" style="font-size:12.5px;">Sayılan fiziksel karekodları İTS karekod listesiyle (.txt, .csv, .xlsx veya metin) karşılaştırın.</div>
        </div>
      </div>

      ${!sessions.length ? `<div class="alert alert-warn">Mutabakat yapmak için önce en az bir sayım oturumu oluşturmalısınız.</div>` : `
        <div class="form-row" style="margin-bottom:12px;">
          <div class="field" style="flex:1.5;">
            <label for="rec-sess">1. Sayım Oturumu *</label>
            <select id="rec-sess">
              ${sessions.map((s) => `<option value="${s.id}" ${Number(st.reconcileSessionId) === s.id ? "selected" : ""}>#${s.id} ${s.pharmacy_name ? `${esc(s.pharmacy_name)} — ` : ""}${esc(s.name)} (${fmtNum(s.scans)} okuma)</option>`).join("")}
            </select>
          </div>
          <div class="field" style="flex:1.5;">
            <label for="rec-file">2. İTS Karekod Dosyası (.txt, .csv, .xlsx)</label>
            <input id="rec-file" type="file" accept=".txt,.csv,.xlsx,.xlsm" style="padding:6px;">
          </div>
        </div>

        <div class="field" style="margin-bottom:12px;">
          <label for="rec-text">veya İTS Karekodlarını Buraya Yapıştırın <span class="soft">(dosya seçmediyseniz kullanılır)</span></label>
          <textarea id="rec-text" rows="3" class="mono" placeholder="Her satıra bir GS1 DataMatrix karekod yapıştırın..."></textarea>
        </div>

        <div style="display:flex;justify-content:flex-end;margin-bottom:${res ? "16px" : "0"};">
          <button id="rec-run-btn" type="button" class="btn btn-primary">${icons.its} Mutabakat Analizi Yap</button>
        </div>
      `}

      ${sum ? `
        <div style="border-top:1px solid var(--border);padding-top:14px;display:flex;flex-direction:column;gap:12px;">
          <div class="grid-4">
            <div class="kpi-card">
              <div class="kpi-label">Rafta Sayılan</div>
              <div class="kpi-value">${fmtNum(sum.counted_total)}</div>
              <div class="kpi-sub">Fiziksel karekod</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-label">İTS Listesi</div>
              <div class="kpi-value">${fmtNum(sum.its_total)}</div>
              <div class="kpi-sub">Yüklenen tekil karekod</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-label">Tam Eşleşen</div>
              <div class="kpi-value" style="color:var(--ok);">${fmtNum(sum.matched_count)}</div>
              <div class="kpi-sub">Hem rafta hem İTS'de var</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-label">Uyumsuz Karekod</div>
              <div class="kpi-value" style="color:${(sum.only_counted_count + sum.only_its_count) ? "var(--error)" : "var(--ok)"};">${fmtNum(sum.only_counted_count + sum.only_its_count)}</div>
              <div class="kpi-sub">Rafta fazla: ${fmtNum(sum.only_counted_count)} · İTS fazla: ${fmtNum(sum.only_its_count)}</div>
            </div>
          </div>

          <div class="tabs" style="margin-bottom:4px;">
            <button type="button" class="tab rec-tab ${activeTab === "only_counted" ? "active" : ""}" data-tab="only_counted">Rafta Var – İTS'de Yok (${fmtNum(sum.only_counted_count)})</button>
            <button type="button" class="tab rec-tab ${activeTab === "only_its" ? "active" : ""}" data-tab="only_its">İTS'de Var – Rafta Yok (${fmtNum(sum.only_its_count)})</button>
            <button type="button" class="tab rec-tab ${activeTab === "matched" ? "active" : ""}" data-tab="matched">Eşleşenler (${fmtNum(sum.matched_count)})</button>
          </div>

          ${activeTab === "only_counted" ? `
            <div class="alert alert-warn">
              <span><strong>Rafta fiziksel olarak sayılan ancak İTS listesinde bulunmayan</strong> karekodlar (Mal Alım, Takas Alma veya Doğrulama adayları).</span>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button id="rec-exp-csv" type="button" class="btn btn-sm btn-outline">${icons.download} CSV İndir</button>
                <button id="rec-to-verify" type="button" class="btn btn-sm btn-outline">Doğrulamaya Aktar</button>
                <button id="rec-to-accept" type="button" class="btn btn-sm btn-primary">Mal Alım'a Aktar</button>
              </div>
            </div>
          ` : activeTab === "only_its" ? `
            <div class="alert alert-error">
              <span><strong>İTS listesinde eczane üzerinde görünüp fiziksel sayımda çıkmayan</strong> karekodlar (Satış, Sarf veya Doğrulama adayları).</span>
              <div style="display:flex;gap:6px;flex-wrap:wrap;">
                <button id="rec-exp-csv" type="button" class="btn btn-sm btn-outline">${icons.download} CSV İndir</button>
                <button id="rec-to-verify" type="button" class="btn btn-sm btn-outline">Doğrulamaya Aktar</button>
                <button id="rec-to-sale" type="button" class="btn btn-sm btn-primary">Satış Bildirimine Aktar</button>
              </div>
            </div>
          ` : ""}

          ${tabRows.length ? `
            <div class="table-wrap" style="max-height:300px;overflow-y:auto;">
              <table>
                <thead>
                  <tr>
                    <th>Ürün / GTIN</th>
                    <th>Seri No (SN)</th>
                    <th>SKT</th>
                    <th>LOT</th>
                    <th>Raf</th>
                  </tr>
                </thead>
                <tbody>
                  ${tabRows.map((r) => `
                    <tr>
                      <td>
                        <div><strong>${esc(r.name || "İsimsiz İlaç")}</strong></div>
                        <div class="mono soft" style="font-size:11.5px;">${esc(r.gtin)}</div>
                      </td>
                      <td class="mono"><strong>${esc(r.sn)}</strong></td>
                      <td class="num">${esc(fmtDate(r.xd))}</td>
                      <td class="mono">${esc(r.bn || "—")}</td>
                      <td>${esc(r.area || "—")}</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          ` : `<div class="empty-state" style="padding:22px;">Bu grupta kayıt bulunmuyor.</div>`}
        </div>
      ` : ""}
    `;

    const sessSel = reconcileCard.querySelector("#rec-sess");
    if (sessSel) {
      sessSel.onchange = (e) => {
        st.reconcileSessionId = Number(e.target.value);
      };
    }
    const runBtn = reconcileCard.querySelector("#rec-run-btn");
    if (runBtn) {
      runBtn.onclick = async () => {
        const pickSid = Number(reconcileCard.querySelector("#rec-sess")?.value || 0);
        if (!pickSid) {
          toast("Önce bir sayım oturumu seçmelisiniz", "error");
          return;
        }
        st.reconcileSessionId = pickSid;
        const fInput = reconcileCard.querySelector("#rec-file");
        const txtVal = (reconcileCard.querySelector("#rec-text")?.value || "").trim();
        const fileObj = fInput?.files?.[0] || null;
        if (!fileObj && !txtVal) {
          toast("Lütfen İTS karekod dosyası seçin veya karekodları metin kutusuna yapıştırın", "error");
          return;
        }
        runBtn.disabled = true;
        runBtn.textContent = "Karşılaştırılıyor...";
        try {
          let data;
          if (fileObj) {
            const fd = new FormData();
            fd.append("file", fileObj);
            data = await apiFetch(`/api/its/reconcile/${pickSid}`, {
              method: "POST",
              body: fd,
              isForm: true,
            });
          } else {
            data = await apiFetch(`/api/its/reconcile/${pickSid}`, {
              method: "POST",
              body: { text: txtVal },
            });
          }
          st.reconcileResult = data;
          st.reconcileTab = data.summary?.only_counted_count ? "only_counted" : data.summary?.only_its_count ? "only_its" : "matched";
          toast("İTS mutabakat analizi tamamlandı", "ok");
          drawReconcileCard();
        } catch (e) {
          toast(e.message, "error");
          runBtn.disabled = false;
          runBtn.textContent = "Mutabakat Analizi Yap";
        }
      };
    }

    reconcileCard.querySelectorAll(".rec-tab").forEach((b) => {
      b.onclick = () => {
        st.reconcileTab = b.dataset.tab;
        drawReconcileCard();
      };
    });

    const expBtn = reconcileCard.querySelector("#rec-exp-csv");
    if (expBtn) expBtn.onclick = () => exportReconcileCsv(tabRows, activeTab);
    const toVer = reconcileCard.querySelector("#rec-to-verify");
    if (toVer) toVer.onclick = () => transferReconcileToModule(tabRows, "verify");
    const toAcc = reconcileCard.querySelector("#rec-to-accept");
    if (toAcc) toAcc.onclick = () => transferReconcileToModule(tabRows, "accept");
    const toSale = reconcileCard.querySelector("#rec-to-sale");
    if (toSale) toSale.onclick = () => transferReconcileToModule(tabRows, "sale");
  }

  function drawAll() {
    drawHeaderStatus();
    drawModules();
    const isRec = Boolean(getMod().isReconcileModule);
    reconcileCard.classList.toggle("hidden", !isRec);
    workCard.classList.toggle("hidden", isRec);
    listCard.classList.toggle("hidden", isRec);
    jsonCard.classList.toggle("hidden", isRec);
    if (isRec) {
      drawReconcileCard();
      return;
    }
    drawContext();
    drawTable();
    drawInspector();
  }

  const handleAddSingle = () => {
    const raw = bcInput.value.trim();
    if (!raw) return;
    const aliases = ctx.config.gs_aliases || ["<GS>", "{GS}", "^]", "\u241d"];
    try {
      const parsed = parseGs1Item(raw, aliases);
      if (addParsedItem(parsed)) {
        const cachedName = gtinNameCache.get(parsed.gtin) || "";
        bcInput.value = "";
        drawTable();
        drawInspector();
        toast(
          cachedName
            ? `${cachedName} — Karekod eklendi (SN: ${parsed.sn})`
            : `Karekod eklendi (SN: ${parsed.sn})`,
          "ok",
        );
        if (!gtinNameCache.has(parsed.gtin)) {
          resolveCatalogNames([parsed.gtin]);
        }
      } else {
        toast(`Mükerrer karekod: ${parsed.sn}`, "warn");
        bcInput.select();
      }
    } catch (e) {
      toast(e.message, "error");
      bcInput.select();
    }
    bcInput.focus();
  };

  bcInput.addEventListener("keydown", (e) => {
    if ((e.ctrlKey && !e.altKey && (e.key === "]" || e.code === "BracketRight")) || e.key === "GroupSeparator") {
      e.preventDefault();
      const pos = bcInput.selectionStart ?? bcInput.value.length;
      bcInput.value = bcInput.value.slice(0, pos) + GS + bcInput.value.slice(bcInput.selectionEnd ?? pos);
      bcInput.setSelectionRange(pos + 1, pos + 1);
      return;
    }
    if (e.key === "Enter") {
      e.preventDefault();
      handleAddSingle();
    }
  });
  container.querySelector("#its-add-btn").onclick = handleAddSingle;
  container.querySelector("#its-sample-btn").onclick = () => {
    bcInput.value = generateSampleCode();
    handleAddSingle();
  };
  container.querySelector("#its-load-session-btn").onclick = openLoadSessionModal;
  container.querySelector("#its-bulk-btn").onclick = openBulkPasteModal;
  container.querySelector("#its-clear-btn").onclick = () => {
    if (!st.items.length) return;
    st.items = [];
    st.lastResponseJson = null;
    st.lastStatusText = "Henüz gönderim yapılmadı";
    drawTable();
    drawInspector();
    toast("Karekod listesi temizlendi", "info");
    bcInput.focus();
  };
  container.querySelector("#its-settings-btn").onclick = openSettingsModal;

  container.querySelector("#its-csv-btn").onclick = () => {
    if (!st.items.length) {
      toast("Dışa aktarılacak karekod bulunmuyor", "warn");
      return;
    }
    const header = ["GTIN", "Ürün Adı", "Seri No", "SKT", "Parti No", "ITS Kodu", "ITS Mesaji"];
    const rows = st.items.map((i) => [
      `="${i.gtin}"`,
      `"${String(i.name || "").replace(/"/g, '""')}"`,
      `="${i.sn}"`,
      i.xd,
      i.bn,
      i.itsCode || "",
      `"${String(i.itsMessage || "").replace(/"/g, '""')}"`,
    ]);
    const csv = "\uFEFF" + [header.join(";"), ...rows.map((r) => r.join(";"))].join("\r\n");
    downloadText(csv, `its_${st.activeModuleId}_${new Date().toISOString().slice(0, 10)}.csv`, "text/csv;charset=utf-8;");
    toast("CSV dosyası indirildi", "ok");
  };

  container.querySelector("#its-json-btn").onclick = () => {
    const payload = {
      module: st.activeModuleId,
      endpoint: getEndpoint(),
      timestamp: new Date().toISOString(),
      request: buildPayload(),
      response: st.lastResponseJson,
    };
    downloadText(JSON.stringify(payload, null, 2), `its_${st.activeModuleId}_${new Date().toISOString().slice(0, 10)}.json`, "application/json");
    toast("JSON dosyası indirildi", "ok");
  };

  sendBtn.onclick = async () => {
    const mod = getMod();
    const endpoint = getEndpoint();
    if (!mod.isPtsModule && !st.items.length) return;
    if (mod.requiresTargetGln && !mod.targetGlnOptional && !/^\d{13}$/.test(st.context.targetGln)) {
      toast("Lütfen geçerli 13 haneli Karşı Taraf GLN numarası girin", "error");
      return;
    }

    const payload = buildPayload();
    sendBtn.disabled = true;
    sendBtn.textContent = "Gönderiliyor...";
    try {
      let responseData;
      if (st.config.mode === "simulation") {
        responseData = await simulateItsCall(mod, payload);
        st.lastStatusText = `200 OK — Simülasyon (${new Date().toLocaleTimeString("tr-TR")})`;
      } else {
        if (!st.config.username || !st.config.password) {
          openSettingsModal();
          throw new Error("Gerçek İTS bağlantısı için Kullanıcı Adı ve Parola girilmelidir.");
        }
        const res = await apiFetch("/api/its/notify", {
          method: "POST",
          skipAuthRedirect: true,
          body: {
            environment: st.config.environment,
            username: st.config.username,
            password: st.config.password,
            endpoint,
            payload,
          },
        });
        responseData = res.its_response || res.data || res;
        st.tokenVerified = true;
        drawHeaderStatus();
        st.lastStatusText = `HTTP ${res.status_code || 200} — Gerçek İTS Yanıtı (${new Date().toLocaleTimeString("tr-TR")})`;
      }
      st.lastResponseJson = responseData;
      applyItsResponse(mod, responseData);
      drawTable();
      drawInspector();
    } catch (e) {
      st.lastResponseJson = { error: e.message };
      st.lastStatusText = `Hata — ${new Date().toLocaleTimeString("tr-TR")}`;
      drawInspector();
      toast(e.message, "error");
    } finally {
      sendBtn.disabled = !mod.isPtsModule && st.items.length === 0;
      sendBtn.textContent = mod.isPtsModule ? "PTS Paketlerini İTS'den Sorgula" : "Bildirimi İTS'ye Gönder";
      bcInput.focus();
    }
  };

  container.querySelector("#its-inspector-toggle").onclick = () => {
    st.inspectorOpen = !st.inspectorOpen;
    inspContent.classList.toggle("hidden", !st.inspectorOpen);
  };
  const copyTxt = (txt, msg) => {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(() => toast(msg, "ok")).catch(() => toast("Kopyalanamadı", "error"));
    }
  };
  container.querySelector("#its-copy-req").onclick = () => copyTxt(reqPre.textContent, "İstek JSON kopyalandı");
  container.querySelector("#its-copy-res").onclick = () => copyTxt(resPre.textContent, "Yanıt JSON kopyalandı");

  drawAll();

  if (prefillCodes.length && st.activeModuleId !== "reconcile") {
    const aliases = ctx.config.gs_aliases || ["<GS>", "{GS}", "^]", "\u241d"];
    let added = 0;
    const addedGtins = new Set();
    for (const raw of prefillCodes) {
      try {
        const parsed = parseGs1Item(raw, aliases);
        if (addParsedItem(parsed)) {
          added++;
          addedGtins.add(parsed.gtin);
        }
      } catch { /* ignore */ }
    }
    if (added > 0) {
      drawTable();
      drawInspector();
      if (addedGtins.size) resolveCatalogNames(Array.from(addedGtins));
      toast(`${added} adet karekod İTS bildirim listesine aktarıldı`, "ok");
    }
  } else if (pendingSidInit && st.activeModuleId !== "reconcile") {
    try {
      await loadFromSession(pendingSidInit);
    } catch (e) {
      toast(e.message, "error");
    }
  }
  if (st.activeModuleId !== "reconcile") bcInput.focus();
}
