export const STATUS_STYLE = {
  esit: { label: "Eşit", cls: "badge-ok" },
  tolerans: { label: "Tolerans", cls: "badge-warn" },
  eksik: { label: "Eksik", cls: "badge-error" },
  fazla: { label: "Fazla", cls: "badge-warn" },
  sayilmadi: { label: "Sayılmadı", cls: "badge-orange" },
  stokta_yok: { label: "Stokta yok", cls: "badge-purple" },
};

export const SKT_STYLE = {
  "Geçmiş": "badge-error",
  "Yakın": "badge-warn",
  "Normal": "badge-ok",
  "SKT yok": "badge-neutral",
};

export const ZONE_STATUS_LABEL = {
  bekliyor: "Bekliyor",
  sayiliyor: "Sayılıyor",
  tamamlandi: "Tamamlandı",
};

export function fmtTL(val) {
  if (val === null || val === undefined || val === "") return "—";
  const n = Number(val);
  if (Number.isNaN(n)) return "—";
  return `${n.toLocaleString("tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ₺`;
}
