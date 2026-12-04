"""Sayım raporları için çok sayfalı Excel (.xlsx) çalışma kitabı oluşturucuları."""
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
from core_time import fmt_date_tr, now
from services.domain_constants import REG_LABELS
from services.spreadsheet import append_safe_row

STATUS_LABELS = {
    "esit": "Eşit",
    "tolerans": "Tolerans içinde",
    "eksik": "Eksik",
    "fazla": "Fazla",
    "sayilmadi": "Sayılmadı",
    "stokta_yok": "Stokta yok",
}
STATUS_FILL = {
    "esit": "C6EFCE",
    "tolerans": "FFF2CC",
    "eksik": "FFC7CE",
    "fazla": "FFEB9C",
    "sayilmadi": "F4B084",
    "stokta_yok": "D9D2E9",
}
DIFF_STATUSES = ("eksik", "fazla", "sayilmadi", "stokta_yok")
SESSION_STATUS = {"acik": "Açık", "kilitli": "Kilitli", "kapali": "Kapalı"}
HEADER_FILL = PatternFill("solid", fgColor="1F3864")


def _add(ws, values) -> None:
    append_safe_row(ws, values)


def _header(ws, headers, widths) -> None:
    ws.append(headers)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"


def _finish(ws) -> None:
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions


def build_report_workbook(repo, sess, rows: list[dict], summary: dict, *, skt_status_fn, num_fn, fold_fn) -> Workbook:
    """Ana sayım raporu Excel çalışma kitabını (Özet, Karşılaştırma, Farklılar, LOT-SKT, Okutmalar) üretir."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Özet"
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 30
    lots = repo.get_lot_rows(sess["id"], sess["stock_import_id"])
    expired = near = 0
    for r in lots:
        _, label = skt_status_fn(r["expiry"])
        if label == "Geçmiş":
            expired += r["qty"]
        elif label == "Yakın":
            near += r["qty"]
    info = [("Oturum", sess["name"])]
    if sess["ph_id"]:
        info.extend([
            ("Eczane Adı", sess["pharmacy_name"]),
            ("Semt", sess["pharmacy_district"]),
            ("Eczacı Adı Soyadı", sess["pharmacy_pharmacist"]),
            ("Telefon", sess["pharmacy_phone"]),
        ])
        if sess["pharmacy_gln"]:
            info.append(("GLN No", sess["pharmacy_gln"]))
        if sess["pharmacy_address"]:
            info.append(("Adres", sess["pharmacy_address"]))
    info.extend([
        ("Durum", SESSION_STATUS.get(sess["status"], sess["status"])),
        ("Stok kaydı", sess["stock_name"] or "Bağlı değil"),
        ("Rapor zamanı", fmt_date_tr(now())),
        ("Tolerans (adet)", config.DIFF_TOLERANCE_QTY),
        ("Tolerans (%)", config.DIFF_TOLERANCE_PCT),
        (None, None),
    ])
    for label, v in info:
        _add(ws, [label, v])
    for k, label in STATUS_LABELS.items():
        _add(ws, [f"{label} (ürün sayısı)", summary["status_counts"][k]])
        ws.cell(ws.max_row, 1).fill = PatternFill("solid", fgColor=STATUS_FILL[k])
    for label, v in [
        (None, None),
        ("Stok listesindeki ürün sayısı", summary["stock_products"]),
        ("Bunlardan sayılan ürün sayısı", summary["counted_of_stock"]),
        ("Sayılma oranı (%)", summary["counted_pct"]),
        ("Toplam stok (adet)", num_fn(summary["stock_total"])),
        ("Toplam sayılan (adet)", num_fn(summary["counted_total"])),
        ("Toplam fark (adet)", num_fn(summary["diff_total"])),
        (None, None),
        ("SKT'si geçmiş ilaç (adet)", num_fn(expired)),
        (f"SKT'si {config.EXPIRY_WARN_DAYS} gün içinde dolacak ilaç (adet)", num_fn(near)),
    ]:
        _add(ws, [label, v])
    if summary.get("special_products"):
        for label, v in [
            (None, None),
            ("Kontrole tabi / soğuk zincir ürün sayısı", summary["special_products"]),
            ("Kontrole tabi / soğuk zincir farklı ürün sayısı", summary["special_diff_products"]),
            ("Soğuk zincir (+2/+8 °C) ürün sayısı", summary["cold_chain_products"]),
            ("Soğuk zincir farklı ürün sayısı", summary["cold_chain_diff_products"]),
        ]:
            _add(ws, [label, v])
    for row in ws.iter_rows(min_col=1, max_col=1):
        if row[0].value:
            row[0].font = Font(bold=True)

    heads = [
        "Barkod", "Ürün Adı", "Grup", "Tür", "Stok", "Sayılan", "Fark", "Durum",
        "Reçete / Mevzuat", "Soğuk Zincir",
    ]
    widths = [18, 44, 16, 10, 10, 10, 10, 18, 17, 13]

    def fill_sheet(sheet, data):
        _header(sheet, heads, widths)
        for r in data:
            reg_lbl = REG_LABELS.get(r.get("reg_type") or "normal", r.get("reg_type") or "Normal")
            _add(sheet, [
                r["key"], r["name"], r["group"], "İlaç" if r["kind"] == "ilac" else "Ürün",
                None if r["stock"] is None else num_fn(r["stock"]),
                num_fn(r["counted"]), num_fn(r["diff"]), r["label"],
                reg_lbl, "Evet" if r.get("cold_chain") else "Hayır",
            ])
            sheet.cell(sheet.max_row, 1).number_format = "@"
            sheet.cell(sheet.max_row, 8).fill = PatternFill("solid", fgColor=STATUS_FILL[r["status"]])
        _finish(sheet)

    by_name = sorted(rows, key=lambda r: (fold_fn(r["name"] or r["key"]), r["key"]))
    fill_sheet(wb.create_sheet("Karşılaştırma"), by_name)
    diffs = sorted([r for r in rows if r["status"] in DIFF_STATUSES], key=lambda r: -abs(r["diff"]))
    fill_sheet(wb.create_sheet("Farklılar"), diffs)

    ws = wb.create_sheet("İlaç LOT-SKT")
    _header(
        ws,
        ["Barkod", "Ürün Adı", "LOT", "SKT", "Adet", "Kalan Gün", "SKT Durumu"],
        [18, 44, 16, 12, 8, 11, 14],
    )
    skt_fill = {"Geçmiş": "FFC7CE", "Yakın": "FFEB9C"}
    for r in lots:
        days, label = skt_status_fn(r["expiry"])
        _add(ws, [r["key"], r["name"] or "", r["lot"] or "", fmt_date_tr(r["expiry"]), num_fn(r["qty"]), days, label])
        ws.cell(ws.max_row, 1).number_format = "@"
        if label in skt_fill:
            ws.cell(ws.max_row, 7).fill = PatternFill("solid", fgColor=skt_fill[label])
    _finish(ws)

    if config.EXPORT_DETAIL_SHEET:
        ws = wb.create_sheet("Okutmalar")
        _header(
            ws,
            ["No", "Zaman", "Kullanıcı", "Barkod", "Ürün Adı", "Tür", "Seri", "LOT", "SKT", "Adet", "Bölge"],
            [7, 20, 14, 18, 40, 8, 18, 14, 12, 7, 14],
        )
        for r in repo.iter_detail_scans(sess["id"], sess["stock_import_id"]):
            _add(ws, [
                r["id"], fmt_date_tr(r["created_at"]), r["username"], r["key"], r["name"] or "",
                "İlaç" if r["kind"] == "ilac" else "Ürün", r["serial"] or "",
                r["lot"] or "", fmt_date_tr(r["expiry"]), r["qty"], r["area"] or "",
            ])
            ws.cell(ws.max_row, 4).number_format = "@"
        _finish(ws)
    return wb


def build_stock_export_workbook(rows: list[dict], *, num_fn) -> Workbook:
    """Sayılan ürünleri eczane stok aktarımı için Excel çalışma kitabına yazar."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Sayım Stok Aktarım"
    _header(ws, ["Barkod", "Ürün Adı", "Sayılan Adet", "Tür"], [18, 44, 14, 10])
    for r in rows:
        _add(ws, [r["key"], r["name"], num_fn(r["counted"]), "İlaç" if r["kind"] == "ilac" else "Ürün"])
        ws.cell(ws.max_row, 1).number_format = "@"
    _finish(ws)
    return wb


def build_expiry_actions_workbook(data: dict, days: int) -> Workbook:
    """İmha ve iade listesi Excel çalışma kitabını üretir."""
    wb = Workbook()
    ws_comp = wb.active
    ws_comp.title = "Firma Bazlı Özet"
    _header(
        ws_comp,
        ["Firma / Ruhsat Sahibi", "Kalem Sayısı", "İmha Adedi (SKT Geçmiş)", f"İade Adedi (≤{days} Gün)", "Toplam Riskli Adet"],
        [34, 14, 22, 22, 18],
    )
    for c in data["by_company"]:
        _add(ws_comp, [c["company"], c["item_count"], c["expired_units"], c["near_units"], c["total_units"]])
    _finish(ws_comp)

    cols_h = ["Aksiyon", "Firma", "Barkod", "Ürün Adı", "LOT", "SKT", "Kalan Gün", "Adet", "Raf / Bölge", "Reçete / Soğuk Zincir"]
    cols_w = [20, 28, 18, 42, 15, 12, 11, 9, 18, 22]

    def _fill_action_sheet(sheet, items_subset):
        _header(sheet, cols_h, cols_w)
        for it in items_subset:
            tags = []
            if it["reg_type"] != "normal":
                tags.append(REG_LABELS.get(it["reg_type"], it["reg_type"]))
            if it["cold_chain"]:
                tags.append("Soğuk Zincir")
            _add(sheet, [
                it["action_label"], it["company"], it["key"], it["name"],
                it["lot"], fmt_date_tr(it["expiry"]), it["days_left"], it["qty"],
                it["areas"], ", ".join(tags) or "Normal",
            ])
            sheet.cell(sheet.max_row, 3).number_format = "@"
        _finish(sheet)

    _fill_action_sheet(wb.create_sheet("İmha Listesi"), [x for x in data["items"] if x["action"] == "imha"])
    _fill_action_sheet(wb.create_sheet("İade Listesi"), [x for x in data["items"] if x["action"] == "iade"])
    return wb


def build_expiry_analysis_workbook(data: dict) -> Workbook:
    """SKT yaşlandırma, aylık miat takvimi ve FEFO çoklu LOT raporunu XLSX kitabına yazar."""
    wb = Workbook()
    ws_b = wb.active
    ws_b.title = "SKT Yaşlandırma"
    _header(
        ws_b,
        ["Miat Dilimi", "Ürün Çeşidi", "LOT Grubu", "Toplam Adet", "Pay (%)", "Toplam Tutar (TL)"],
        [20, 14, 14, 14, 12, 18],
    )
    for b in data["buckets"]:
        _add(ws_b, [b["label"], b["product_count"], b["lot_count"], b["units"], b["pct"], b["value"]])
    _finish(ws_b)

    ws_m = wb.create_sheet("Aylık Miat Takvimi")
    _header(
        ws_m,
        ["Ay", "Dönem", "Durum", "Ürün Çeşidi", "LOT Grubu", "Toplam Adet", "Toplam Tutar (TL)"],
        [12, 18, 14, 14, 14, 14, 18],
    )
    for m in data["monthly"]:
        _add(ws_m, [
            m["month"],
            m["label"],
            "Geçmiş" if m["is_expired"] else "Gelecek",
            m["product_count"],
            m["lot_count"],
            m["units"],
            m["value"],
        ])
    _finish(ws_m)

    ws_f = wb.create_sheet("FEFO Çoklu LOT")
    _header(
        ws_f,
        [
            "Barkod", "Ürün Adı", "Firma", "LOT Sayısı", "FEFO Sıra",
            "LOT", "SKT", "Kalan Gün", "SKT Durumu", "Adet", "Tutar (TL)", "Raf / Bölge",
        ],
        [18, 40, 24, 12, 11, 16, 12, 11, 13, 10, 14, 20],
    )
    for p in data["fefo_products"]:
        for lot in p["lots"]:
            _add(ws_f, [
                p["key"],
                p["name"],
                p["company"],
                p["lot_count"],
                lot["fefo_order"],
                lot["lot"],
                fmt_date_tr(lot["expiry"]),
                lot["days_left"],
                lot["skt_status"],
                lot["qty"],
                lot["value"],
                lot["areas"],
            ])
            ws_f.cell(ws_f.max_row, 1).number_format = "@"
    _finish(ws_f)
    return wb


def build_operations_workbook(data: dict) -> Workbook:
    """Sayım operasyonu ve veri kalitesi raporunu çok sayfalı XLSX kitabına yazar."""
    wb = Workbook()
    ws_u = wb.active
    ws_u.title = "Sayımcı Performansı"
    _header(
        ws_u,
        [
            "Kullanıcı Adı", "Ad Soyad", "Rol", "Okutma", "Toplam Adet", "Farklı Ürün",
            "İptal Okutma", "İptal Oranı (%)", "Süre (dk)", "Hız (ad/dk)",
            "Raflar / Bölgeler", "İlk Okutma", "Son Okutma",
        ],
        [16, 24, 12, 10, 12, 12, 12, 14, 11, 12, 26, 20, 20],
    )
    for u in data["users"]:
        _add(ws_u, [
            u["username"],
            u["full_name"],
            u["role_label"],
            u["scans"],
            u["units"],
            u["distinct_products"],
            u["deleted_scans"],
            u["cancel_rate_pct"],
            u["active_minutes"],
            u["rate_per_min"],
            u["areas"],
            fmt_date_tr(u["first_scan"]),
            fmt_date_tr(u["last_scan"]),
        ])
    _finish(ws_u)

    ws_h = wb.create_sheet("Saatlik Yoğunluk")
    _header(
        ws_h,
        ["Saat Dilimi", "Okutma Sayısı", "Toplam Adet", "Aktif Sayımcı"],
        [20, 16, 16, 16],
    )
    for h in data["hourly"]:
        _add(ws_h, [h["label"], h["scans"], h["units"], h["active_users"]])
    _finish(ws_h)

    ws_g = wb.create_sheet("Eksik Katalog")
    _header(
        ws_g,
        ["Barkod", "Ürün Adı", "Tür", "Sayılan Adet", "Okutma", "Katalogda Var mı", "Eksik Alanlar", "Raflar"],
        [18, 40, 10, 13, 10, 16, 28, 22],
    )
    for g in data["catalog_gaps"]:
        _add(ws_g, [
            g["key"],
            g["name"],
            "İlaç" if g["kind"] == "ilac" else "Ürün",
            g["counted"],
            g["scans"],
            "Evet" if g["in_catalog"] else "Hayır",
            ", ".join(g["missing_fields"]),
            g["areas"],
        ])
        ws_g.cell(ws_g.max_row, 1).number_format = "@"
    _finish(ws_g)
    return wb
