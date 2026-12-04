/**
 * İstemci tarafı saf GS1 / barkod normalleştirme, GTIN kontrol basamağı ve hızlı önizleme yardımcıları.
 * DOM bağımlılığı yoktur (tarayıcı ve Node testlerinde doğrudan çalışır).
 */

export const GS_CHAR = "\x1d";

export function normalizeGs1Client(raw) {
  let s = String(raw ?? "").trim();
  if (!s) return "";
  for (const alias of ["<GS>", "{GS}", "^]", "\u241d", "\\u001d", "_x001d_", "_x001D_"]) {
    s = s.split(alias).join(GS_CHAR);
  }
  return s.replace(/[\r\n\t]+/g, "").replace(/\s+/g, "");
}

export function gtinCheckDigit(digitsWithoutCheck) {
  const s = String(digitsWithoutCheck || "");
  if (!/^\d+$/.test(s)) return null;
  let total = 0;
  for (let i = 0; i < s.length; i++) {
    const revIdx = s.length - 1 - i;
    const digit = Number(s[revIdx]);
    total += digit * (i % 2 === 0 ? 3 : 1);
  }
  return (10 - (total % 10)) % 10;
}

export function isValidGtinCheckDigit(code) {
  const s = String(code || "").trim();
  if (!/^\d{8}$|^\d{12,14}$/.test(s)) return false;
  const expected = gtinCheckDigit(s.slice(0, -1));
  return expected !== null && expected === Number(s.slice(-1));
}

export function previewGs1Client(raw) {
  const norm = normalizeGs1Client(raw);
  if (!norm) {
    return { validFormat: false, kind: "unknown", gtin: "", hasGs: false };
  }
  if (/^01\d{14}/.test(norm)) {
    const gtin = norm.slice(2, 16);
    return {
      validFormat: isValidGtinCheckDigit(gtin),
      kind: "datamatrix",
      gtin,
      hasGs: norm.includes(GS_CHAR),
    };
  }
  if (/^\d{8}$|^\d{12,14}$/.test(norm)) {
    return {
      validFormat: isValidGtinCheckDigit(norm),
      kind: "barcode",
      gtin: norm.padStart(14, "0"),
      hasGs: false,
    };
  }
  return { validFormat: /^[A-Za-z0-9._\-/]+$/.test(norm), kind: "internal", gtin: "", hasGs: false };
}
