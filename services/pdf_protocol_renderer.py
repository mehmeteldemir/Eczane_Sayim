"""Resmi A4 PDF sayım kapanış tutanağı üreticisi (fpdf2, tam Türkçe Unicode destekli)."""
import base64
from io import BytesIO
import logging
import os

from fpdf import FPDF

from core_time import fmt_date_tr, now_str

logger = logging.getLogger("sayim")

_FONT_CANDIDATES = (
    (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
    (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
    (r"C:\Windows\Fonts\calibri.ttf", r"C:\Windows\Fonts\calibrib.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
)

_STATUS_TR = {
    "acik": "Açık",
    "kilitli": "Kilitli",
    "kapali": "Kapalı",
}

_ROW_STATUS_TR = {
    "esit": "Eşit",
    "tolerans": "Tolerans",
    "eksik": "Eksik",
    "fazla": "Fazla",
    "sayilmadi": "Sayılmadı",
    "stokta_yok": "Stokta Yok",
    "sayildi": "Sayıldı",
}

_ROLE_ORDER = (
    ("sorumlu", "Sayım Sorumlusu"),
    ("eczaci", "Mesul Müdür / Eczacı"),
    ("denetci", "Denetçi"),
)

_MAX_PDF_DIFF_ROWS = 200
_PNG_PREFIX = "data:image/png;base64,"
_LATIN1_FALLBACK_TRANS = str.maketrans({
    "ç": "c", "Ç": "C",
    "ğ": "g", "Ğ": "G",
    "ı": "i", "İ": "I",
    "ö": "o", "Ö": "O",
    "ş": "s", "Ş": "S",
    "ü": "u", "Ü": "U",
    "—": "-", "–": "-",
    "…": "...", "·": "|",
})


def _row_get(row, *keys, default=None):
    """sqlite3.Row ve dict nesnelerinden güvenli alan okur."""
    if row is None:
        return default
    if isinstance(row, dict):
        for k in keys:
            if k in row:
                return row[k]
        return default
    row_keys = row.keys() if hasattr(row, "keys") else ()
    for k in keys:
        if k in row_keys:
            return row[k]
    return default


def _pdf_text(text, font: str) -> str:
    """Helvetica yedeğinde Unicode kaynaklı çökme olmaması için metni Latin-1 uyumlu kılar."""
    s = str(text or "")
    if font == "SayimTR":
        return s
    return s.translate(_LATIN1_FALLBACK_TRANS).encode("latin-1", "replace").decode("latin-1")


def _find_unicode_fonts() -> tuple[str, str] | None:
    for regular, bold in _FONT_CANDIDATES:
        if os.path.isfile(regular) and os.path.isfile(bold):
            return regular, bold
    return None


def _fmt_num(val) -> str:
    if val is None:
        return "-"
    f = float(val)
    if f.is_integer():
        return f"{int(f):,}".replace(",", ".")
    return f"{f:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_money(val) -> str:
    if val is None:
        return "-"
    return f"{_fmt_num(round(float(val), 2))} TL"


def _truncate(text: str, max_len: int) -> str:
    s = str(text or "").strip().replace("\n", " ").replace("\r", " ")
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


class _ProtocolPDF(FPDF):
    """Alt bilgi ve sayfa numarası içeren A4 tutanak belgesi."""

    def __init__(self, record_hash: str, session_id: int, font_family: str):
        super().__init__(orientation="P", unit="mm", format="A4")
        self._record_hash = record_hash
        self._session_id = session_id
        self._font_family = font_family
        self.set_auto_page_break(auto=True, margin=16)

    def footer(self):
        self.set_y(-12)
        self.set_draw_color(203, 213, 225)
        self.line(12, self.get_y(), 198, self.get_y())
        self.set_font(self._font_family, "", 8)
        self.set_text_color(100, 116, 139)
        self.cell(
            120,
            6,
            _pdf_text(f"Oturum #{self._session_id}  |  Bütünlük Kodu: {self._record_hash}", self._font_family),
            align="L",
        )
        self.cell(0, 6, _pdf_text(f"Sayfa {self.page_no()} / {{nb}}", self._font_family), align="R")


def _configure_fonts(pdf: _ProtocolPDF) -> str:
    fonts = _find_unicode_fonts()
    if fonts:
        regular, bold = fonts
        pdf.add_font("SayimTR", "", regular)
        pdf.add_font("SayimTR", "B", bold)
        return "SayimTR"
    return "Helvetica"


def _render_header(pdf: _ProtocolPDF, font: str, sess, record_hash: str) -> None:
    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font(font, "B", 13)
    pdf.cell(0, 10, _pdf_text("ECZANE VE MEDİKAL STOK SAYIM TUTANAĞI", font), new_x="LMARGIN", new_y="NEXT", align="C", fill=True)
    pdf.ln(3)

    status_label = _STATUS_TR.get(sess["status"], sess["status"])
    pdf.set_text_color(30, 41, 59)
    pdf.set_font(font, "B", 9.5)
    pdf.cell(96, 6, _pdf_text(_truncate(f"Oturum #{sess['id']} — {sess['name']}", 55), font))
    pdf.set_font(font, "", 9)
    pdf.cell(0, 6, _pdf_text(f"Durum: {status_label}   |   Düzenlenme: {fmt_date_tr(now_str())}", font), new_x="LMARGIN", new_y="NEXT", align="R")

    meta_parts = [f"Açılış: {fmt_date_tr(sess['created_at'])}"]
    if sess["closed_at"]:
        meta_parts.append(f"Kapanış: {fmt_date_tr(sess['closed_at'])}")
    meta_parts.append(f"Doğrulama Kodu: {record_hash}")
    pdf.set_text_color(71, 85, 105)
    pdf.set_font(font, "", 8.5)
    pdf.cell(0, 5, _pdf_text("   |   ".join(meta_parts), font), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)


def _render_pharmacy_box(pdf: _ProtocolPDF, font: str, sess) -> None:
    if not _row_get(sess, "ph_id"):
        return
    ph_name = _row_get(sess, "pharmacy_name", "ph_name") or "-"
    ph_district = _row_get(sess, "pharmacy_district", "ph_district") or "-"
    ph_gln = _row_get(sess, "pharmacy_gln", "ph_gln") or "-"
    ph_pharmacist = _row_get(sess, "pharmacy_pharmacist", "ph_pharmacist") or "-"
    ph_phone = _row_get(sess, "pharmacy_phone", "ph_phone") or "-"
    ph_address = _row_get(sess, "pharmacy_address", "ph_address") or ""

    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(203, 213, 225)
    y0 = pdf.get_y()
    pdf.rect(12, y0, 186, 17, style="DF")
    pdf.set_xy(15, y0 + 2)
    pdf.set_font(font, "B", 9)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(95, 5, _pdf_text(_truncate(f"Eczane: {ph_name} ({ph_district})", 56), font))
    pdf.set_font(font, "", 8.5)
    pdf.cell(0, 5, _pdf_text(f"GLN: {ph_gln}", font), new_x="LMARGIN", new_y="NEXT", align="R")

    pdf.set_x(15)
    pdf.set_text_color(51, 65, 85)
    pdf.cell(95, 5, _pdf_text(_truncate(f"Mesul Müdür / Eczacı: {ph_pharmacist}", 54), font))
    pdf.cell(0, 5, _pdf_text(f"Tel: {ph_phone}", font), new_x="LMARGIN", new_y="NEXT", align="R")

    if ph_address:
        pdf.set_x(15)
        pdf.set_font(font, "", 8)
        pdf.cell(0, 4.5, _pdf_text(_truncate(f"Adres: {ph_address}", 110), font), new_x="LMARGIN", new_y="NEXT")
    pdf.set_y(y0 + 19)


def _render_summary_section(pdf: _ProtocolPDF, font: str, summary: dict) -> None:
    pdf.set_font(font, "B", 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 6.5, _pdf_text("1. Sayım ve Mali Özet", font), new_x="LMARGIN", new_y="NEXT")

    rows = [
        ("Toplam Ürün Kalemi", _fmt_num(summary["products"]), "Stok Değeri", _fmt_money(summary["stock_value"])),
        ("Referans Stok Adedi", _fmt_num(summary["stock_total"]), "Sayılan Değer", _fmt_money(summary["counted_value"])),
        ("Fiziksel Sayılan Adet", _fmt_num(summary["counted_total"]), "Eksik Mali Tutar", _fmt_money(summary["missing_value"])),
        ("Net Adet Farkı", _fmt_num(summary["diff_total"]), "Fazla Mali Tutar", _fmt_money(summary["surplus_value"])),
        ("Stok Kapsama Oranı", f"%{summary['counted_pct']}", "Net Mali Fark", _fmt_money(summary["diff_value"])),
        (
            "Özel Reçeteli (Farklı)",
            f"{summary['special_products']} ({summary['special_diff_products']})",
            "Soğuk Zincir (Farklı)",
            f"{summary['cold_chain_products']} ({summary['cold_chain_diff_products']})",
        ),
    ]

    pdf.set_draw_color(226, 232, 240)
    for idx, (l1, v1, l2, v2) in enumerate(rows):
        pdf.set_fill_color(248, 250, 252) if idx % 2 == 0 else pdf.set_fill_color(255, 255, 255)
        pdf.set_font(font, "", 8.5)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(48, 6, _pdf_text(f" {l1}", font), border=1, fill=True)
        pdf.set_font(font, "B", 8.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(45, 6, _pdf_text(f"{v1} ", font), border=1, align="R", fill=True)
        pdf.set_font(font, "", 8.5)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(48, 6, _pdf_text(f" {l2}", font), border=1, fill=True)
        pdf.set_font(font, "B", 8.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(45, 6, _pdf_text(f"{v2} ", font), border=1, align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

    sc = summary.get("status_counts") or {}
    dist = (
        f"Eşit: {sc.get('esit', 0)}  |  Tolerans: {sc.get('tolerans', 0)}  |  "
        f"Eksik: {sc.get('eksik', 0)}  |  Fazla: {sc.get('fazla', 0)}  |  "
        f"Sayılmadı: {sc.get('sayilmadi', 0)}  |  Stokta Yok: {sc.get('stokta_yok', 0)}"
    )
    pdf.set_font(font, "", 8)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(0, 6, _pdf_text(dist, font), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)


def _render_diff_table(pdf: _ProtocolPDF, font: str, diff_rows: list[dict]) -> None:
    pdf.set_font(font, "B", 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 6.5, _pdf_text(f"2. Fark Tespit Edilen Kalemler ({len(diff_rows)} ürün)", font), new_x="LMARGIN", new_y="NEXT")

    if not diff_rows:
        pdf.set_font(font, "", 8.5)
        pdf.set_text_color(22, 101, 52)
        pdf.cell(0, 6, _pdf_text("Stok ile fiziksel sayım arasında herhangi bir fark tespit edilmemiştir.", font), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)
        return

    cols = [
        ("Barkod / GTIN", 30, "L"),
        ("Ürün Adı", 68, "L"),
        ("Stok", 16, "R"),
        ("Sayılan", 16, "R"),
        ("Fark", 16, "R"),
        ("Mali Fark", 22, "R"),
        ("Durum", 18, "C"),
    ]

    def _draw_header():
        pdf.set_fill_color(30, 41, 59)
        pdf.set_text_color(255, 255, 255)
        pdf.set_font(font, "B", 8)
        for title, width, align in cols:
            pdf.cell(width, 6, _pdf_text(title, font), border=1, align=align, fill=True)
        pdf.ln()

    _draw_header()
    shown = diff_rows[:_MAX_PDF_DIFF_ROWS]
    pdf.set_draw_color(226, 232, 240)
    for idx, r in enumerate(shown):
        if pdf.get_y() > 268:
            pdf.add_page()
            _draw_header()
        pdf.set_fill_color(248, 250, 252) if idx % 2 == 0 else pdf.set_fill_color(255, 255, 255)
        pdf.set_font(font, "", 7.5)
        pdf.set_text_color(15, 23, 42)
        diff_val = (r["diff"] * r["price"]) if r.get("price") is not None else None
        values = [
            _truncate(r["key"], 18),
            _truncate(r.get("name") or "-", 38),
            _fmt_num(r.get("stock")),
            _fmt_num(r.get("counted")),
            _fmt_num(r.get("diff")),
            _fmt_money(diff_val),
            _ROW_STATUS_TR.get(r["status"], r["status"]),
        ]
        for (_, width, align), val in zip(cols, values, strict=True):
            pdf.cell(width, 5.5, _pdf_text(val, font), border=1, align=align, fill=True)
        pdf.ln()

    if len(diff_rows) > _MAX_PDF_DIFF_ROWS:
        pdf.set_font(font, "", 8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(
            0,
            6,
            _pdf_text(
                f"Not: Toplam {len(diff_rows)} fark kaleminden en yüksek etkili ilk {_MAX_PDF_DIFF_ROWS} ürün listelenmiştir; tam liste Excel raporundadır.",
                font,
            ),
            new_x="LMARGIN",
            new_y="NEXT",
        )
    pdf.ln(3)


def _decode_png_bytes(sig_data: str) -> BytesIO | None:
    if not sig_data or not sig_data.startswith(_PNG_PREFIX):
        return None
    try:
        raw = base64.b64decode(sig_data[len(_PNG_PREFIX):].strip())
        return BytesIO(raw) if raw.startswith(b"\x89PNG\r\n\x1a\n") else None
    except Exception:
        return None


def _render_signatures(pdf: _ProtocolPDF, font: str, signatures: dict) -> None:
    if pdf.get_y() > 225:
        pdf.add_page()

    pdf.set_font(font, "B", 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 6.5, _pdf_text("3. Resmi Beyan ve İmza Onayı", font), new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font, "", 8.5)
    pdf.set_text_color(51, 65, 85)
    pdf.multi_cell(
        0,
        4.5,
        _pdf_text(
            "Yukarıda özetlenen fiziksel stok sayımı, belirtilen tarihler arasında yapılmış olup "
            "tespit edilen adet ve mali farklar taraflarca kontrol edilerek işbu tutanak ile kayıt altına alınmıştır.",
            font,
        ),
    )
    pdf.ln(3)

    box_w = 59
    gap = 4.5
    box_h = 38
    y0 = pdf.get_y()

    for idx, (role_key, role_label) in enumerate(_ROLE_ORDER):
        x = 12 + idx * (box_w + gap)
        pdf.set_draw_color(203, 213, 225)
        pdf.set_fill_color(255, 255, 255)
        pdf.rect(x, y0, box_w, box_h, style="DF")

        pdf.set_xy(x + 2, y0 + 2)
        pdf.set_font(font, "B", 8)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(box_w - 4, 4.5, _pdf_text(role_label, font), align="C")

        sig = signatures.get(role_key)
        if sig:
            png_buf = _decode_png_bytes(sig.get("signature_data", ""))
            if png_buf is not None:
                try:
                    pdf.image(png_buf, x=x + 8, y=y0 + 7.5, w=box_w - 16, h=15)
                except Exception as exc:
                    logger.warning("PDF imza görseli işlenemedi (%s): %s", role_key, exc)
            pdf.set_xy(x + 2, y0 + 23.5)
            pdf.set_font(font, "B", 7.8)
            pdf.set_text_color(15, 23, 42)
            pdf.cell(box_w - 4, 4, _pdf_text(_truncate(sig["signer_name"], 28), font), align="C")
            pdf.set_xy(x + 2, y0 + 27.5)
            pdf.set_font(font, "", 7)
            pdf.set_text_color(71, 85, 105)
            title_txt = sig.get("signer_title") or ""
            pdf.cell(box_w - 4, 3.8, _pdf_text(_truncate(title_txt, 30), font), align="C")
            pdf.set_xy(x + 2, y0 + 31.5)
            valid_txt = "Doğrulandı" if sig.get("hash_valid") else "Veri Değişti"
            pdf.cell(box_w - 4, 3.8, _pdf_text(f"{fmt_date_tr(sig['signed_at'])[:16]} · {valid_txt}", font), align="C")
        else:
            pdf.set_draw_color(203, 213, 225)
            pdf.line(x + 8, y0 + 25, x + box_w - 8, y0 + 25)
            pdf.set_xy(x + 2, y0 + 27)
            pdf.set_font(font, "", 7.5)
            pdf.set_text_color(148, 163, 184)
            pdf.cell(box_w - 4, 4, _pdf_text("Ad Soyad / İmza", font), align="C")


def render_protocol_pdf(
    sess,
    summary: dict,
    diff_rows: list[dict],
    signatures: dict,
    record_hash: str,
) -> BytesIO:
    """Sayım oturumu için resmi A4 PDF tutanağını bellek içi BytesIO olarak üretir."""
    fonts = _find_unicode_fonts()
    font_name = "SayimTR" if fonts else "Helvetica"
    pdf = _ProtocolPDF(record_hash=record_hash, session_id=sess["id"], font_family=font_name)
    pdf.set_margins(12, 12, 12)
    font = _configure_fonts(pdf)
    pdf.alias_nb_pages()
    pdf.add_page()

    _render_header(pdf, font, sess, record_hash)
    _render_pharmacy_box(pdf, font, sess)
    _render_summary_section(pdf, font, summary)
    _render_diff_table(pdf, font, diff_rows)
    _render_signatures(pdf, font, signatures)

    buf = BytesIO(bytes(pdf.output()))
    buf.seek(0)
    return buf
