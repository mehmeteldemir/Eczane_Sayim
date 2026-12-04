import assert from "node:assert/strict";
import test from "node:test";

import {
  GS_CHAR,
  gtinCheckDigit,
  isValidGtinCheckDigit,
  normalizeGs1Client,
  previewGs1Client,
} from "../../static/js/gs1_client.js";
import { csvCell, esc, fmtDate, fmtDateTime, makeUuid } from "../../static/js/ui.js";

test("esc HTML ozel karakterlerini guvenle kacirir", () => {
  assert.equal(esc(`<script src="x">'&`), "&lt;script src=&quot;x&quot;&gt;&#39;&amp;");
  assert.equal(esc(null), "");
});

test("csvCell formul enjeksiyonu oneklerini tek tirnakla etkisizlestirir", () => {
  assert.equal(csvCell("=CMD|' /C calc'!A0"), `"'=CMD|' /C calc'!A0"`);
  assert.equal(csvCell("  +SUM(A1:A2)"), `"'  +SUM(A1:A2)"`);
  assert.equal(csvCell('Normal "Urun"'), '"Normal ""Urun"""');
});

test("fmtDate ve fmtDateTime ISO tarihlerini TR bicimine cevirir", () => {
  assert.equal(fmtDate("2027-04-15"), "15.04.2027");
  assert.equal(fmtDate(""), "—");
  assert.equal(fmtDateTime("2026-12-03 21:30:45"), "03.12.2026 21:30:45");
});

test("makeUuid bos olmayan benzersiz dizgi uretir", () => {
  const a = makeUuid("scan");
  const b = makeUuid("scan");
  assert.ok(a.length >= 8);
  assert.notEqual(a, b);
});

test("gs1_client GTIN kontrol basamagi ve karekod onizlemesini dogrular", () => {
  const cd = gtinCheckDigit("0869954601001");
  const gtin = `0869954601001${cd}`;
  assert.equal(isValidGtinCheckDigit(gtin), true);
  assert.equal(isValidGtinCheckDigit(`0869954601001${(cd + 1) % 10}`), false);

  const raw = `01${gtin}21SERI001<GS>1728123110LOT9`;
  const norm = normalizeGs1Client(raw);
  assert.ok(norm.includes(GS_CHAR));

  const prev = previewGs1Client(raw);
  assert.equal(prev.kind, "datamatrix");
  assert.equal(prev.gtin, gtin);
  assert.equal(prev.validFormat, true);
  assert.equal(prev.hasGs, true);
});
