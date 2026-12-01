"""Sayım raporları, Excel/CSV dışa aktarım, kontrol listesi, trend, çift kör ve imza servisi."""
import base64
import binascii
import csv
import hashlib
import json
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
from core_time import fmt_date_tr, now, now_str
from repositories.audit_repository import AuditRepository
from repositories.report_repository import ReportRepository
from services.errors import ConflictError, ForbiddenError, NotFoundError, ValidationError
from services.pdf_protocol_renderer import render_protocol_pdf
from services.session_service import can_see_session
from services.spreadsheet import canonical_gs1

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
REG_LABELS = {
    "normal": "Normal",
    "kirmizi": "Kırmızı Reçete",
    "yesil": "Yeşil Reçete",
    "mor": "Mor Reçete",
    "turuncu": "Turuncu Reçete",
    "kontrole_tabi": "Kontrole Tabi",
}
SIGNATURE_ROLES = {
    "sorumlu": "Sayım Sorumlusu",
    "eczaci": "Eczacı / Mesul Müdür",
    "denetci": "Kontrol / Onay",
}
ROLE_LABELS = {
    "admin": "Yönetici",
    "yetkili": "Yetkili",
    "sayimci": "Sayımcı",
}
_TR_MONTHS = (
    "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
    "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
)
_EXPIRY_BUCKETS = (
    ("expired", "SKT Geçmiş"),
    ("d0_30", "0–30 Gün"),
    ("d31_90", "31–90 Gün"),
    ("m3_6", "3–6 Ay"),
    ("m6_12", "6–12 Ay"),
    ("m12_plus", "12+ Ay"),
    ("no_expiry", "SKT Yok"),
)
HEADER_FILL = PatternFill("solid", fgColor="1F3864")

_TR = str.maketrans("İIıÇçĞğÖöŞşÜü", "iiiccggoossuu")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_DATA_PREFIX = "data:image/png;base64,"


def _fold(s) -> str:
    return str(s or "").translate(_TR).lower()


def _num(x):
    x = round(float(x), 3)
    return int(x) if x.is_integer() else x


def _tolerance(stock_qty: float) -> float:
    return max(config.DIFF_TOLERANCE_QTY, abs(stock_qty) * config.DIFF_TOLERANCE_PCT / 100.0)


def _status(stock_qty, counted: float, diff: float) -> str:
    if stock_qty is None:
        return "stokta_yok" if counted > 0 else "esit"
    if diff == 0:
        return "esit"
    if counted == 0:
        return "sayilmadi"
    if abs(diff) <= _tolerance(stock_qty):
        return "tolerans"
    return "eksik" if diff < 0 else "fazla"


def _pharmacy_info(sess) -> dict | None:
    if not sess["ph_id"]:
        return None
    return {
        "id": sess["ph_id"],
        "name": sess["pharmacy_name"],
        "district": sess["pharmacy_district"],
        "pharmacist_name": sess["pharmacy_pharmacist"],
        "phone": sess["pharmacy_phone"],
        "gln": sess["pharmacy_gln"] or "",
        "address": sess["pharmacy_address"] or "",
    }


def _skt_status(expiry):
    if not expiry:
        return None, "SKT yok"
    days = (date.fromisoformat(expiry) - date.today()).days
    if days < 0:
        return days, "Geçmiş"
    if days <= config.EXPIRY_WARN_DAYS:
        return days, "Yakın"
    return days, "Normal"


def _csv_safe(v) -> str:
    s = str(v or "")
    return ("'" + s) if s[:1] in ("=", "+", "-", "@") else s


def _add(ws, values) -> None:
    ws.append(values)
    for c in ws[ws.max_row]:
        if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
            c.data_type = "s"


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


def _build_rows(repo: ReportRepository, sess) -> list[dict]:
    sid, imp = sess["id"], sess["stock_import_id"]
    blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
    stock = repo.get_stock_map(imp) if imp else {}

    if blind:
        counted = repo.get_blind_counts_map(sid)
        resolutions = repo.get_blind_resolutions_map(sid)
    else:
        counted = repo.get_standard_counts_map(sid)
        resolutions = {}

    keys = list(set(stock) | set(counted) | set(resolutions))
    prods = repo.get_products_map(keys)

    rows = []
    for key in keys:
        st, c, p = stock.get(key), counted.get(key), prods.get(key)
        stock_qty = float(st["qty"]) if st else None
        blind_meta = {}
        if blind:
            p1 = round(float(c["p1_qty"]), 3) if c else 0.0
            p2 = round(float(c["p2_qty"]), 3) if c else 0.0
            res_row = resolutions.get(key)
            if res_row is not None:
                cnt = round(float(res_row["resolved_qty"]), 3)
                b_status = "onaylandi"
            elif p1 == p2:
                cnt = p1
                b_status = "eslesti"
            else:
                cnt = p1
                b_status = "uyusmazlik"
            blind_meta = {
                "pass1_qty": _num(p1),
                "pass2_qty": _num(p2),
                "resolved_qty": res_row["resolved_qty"] if res_row is not None else None,
                "blind_status": b_status,
            }
        else:
            cnt = round(float(c["qty"]), 3) if c else 0.0

        diff = round(cnt - (stock_qty or 0.0), 3)
        status = _status(stock_qty, cnt, diff)
        name = st["name"] if st and st["name"] else (p["name"] if p and p["name"] else "")
        kind = "ilac" if (c and c["drugs"]) or (p and p["kind"] == "ilac") else "urun"
        price = round(float(p["price"]), 2) if p and p["price"] is not None else None
        reg_type = p["reg_type"] if p and p["reg_type"] else "normal"
        cold_chain = bool(p["cold_chain"]) if p else False
        is_special = (reg_type != "normal") or cold_chain
        counted_value = round(cnt * price, 2) if price is not None else None
        diff_value = round(diff * price, 2) if price is not None else None
        rows.append({
            "key": key,
            "name": name,
            "group": (p["grp"] if p else "") or "",
            "company": (p["company"] if p else "") or "",
            "kind": kind,
            "reg_type": reg_type,
            "cold_chain": cold_chain,
            "is_special": is_special,
            "price": price,
            "stock": stock_qty,
            "counted": cnt,
            "diff": diff,
            "counted_value": counted_value,
            "diff_value": diff_value,
            "status": status,
            "label": STATUS_LABELS[status],
            **blind_meta,
        })
    return rows


def _summarize(rows: list[dict]) -> dict:
    counts = {k: 0 for k in STATUS_LABELS}
    stock_total = counted_total = 0.0
    stock_products = counted_of_stock = priced_products = 0
    special_products = special_diff_products = cold_chain_products = cold_chain_diff_products = 0
    stock_value = counted_value = diff_value = missing_value = surplus_value = 0.0
    for r in rows:
        counts[r["status"]] += 1
        counted_total += r["counted"]
        is_diff = r["status"] in DIFF_STATUSES
        if r.get("is_special"):
            special_products += 1
            if is_diff:
                special_diff_products += 1
        if r.get("cold_chain"):
            cold_chain_products += 1
            if is_diff:
                cold_chain_diff_products += 1
        if r["stock"] is not None:
            stock_total += r["stock"]
            stock_products += 1
            if r["counted"] > 0:
                counted_of_stock += 1
        if r.get("price") is not None:
            priced_products += 1
            counted_value += r["counted"] * r["price"]
            if r["stock"] is not None:
                stock_value += r["stock"] * r["price"]
            diff_val = r["diff"] * r["price"]
            diff_value += diff_val
            if r["diff"] < 0:
                missing_value += abs(diff_val)
            elif r["diff"] > 0:
                surplus_value += diff_val
    pct = round(100.0 * counted_of_stock / stock_products, 1) if stock_products else 0.0
    return {
        "status_counts": counts,
        "products": len(rows),
        "stock_products": stock_products,
        "counted_of_stock": counted_of_stock,
        "counted_pct": pct,
        "stock_total": round(stock_total, 3),
        "counted_total": round(counted_total, 3),
        "diff_total": round(counted_total - stock_total, 3),
        "priced_products": priced_products,
        "special_products": special_products,
        "special_diff_products": special_diff_products,
        "cold_chain_products": cold_chain_products,
        "cold_chain_diff_products": cold_chain_diff_products,
        "blind_conflicts": sum(1 for r in rows if r.get("blind_status") == "uyusmazlik"),
        "blind_resolved": sum(1 for r in rows if r.get("blind_status") == "onaylandi"),
        "stock_value": round(stock_value, 2),
        "counted_value": round(counted_value, 2),
        "diff_value": round(diff_value, 2),
        "missing_value": round(missing_value, 2),
        "surplus_value": round(surplus_value, 2),
    }


def _build_workbook(repo: ReportRepository, sess, rows: list[dict], summary: dict) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Özet"
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 30
    lots = repo.get_lot_rows(sess["id"], sess["stock_import_id"])
    expired = near = 0
    for r in lots:
        _, label = _skt_status(r["expiry"])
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
        ("Toplam stok (adet)", _num(summary["stock_total"])),
        ("Toplam sayılan (adet)", _num(summary["counted_total"])),
        ("Toplam fark (adet)", _num(summary["diff_total"])),
        (None, None),
        ("SKT'si geçmiş ilaç (adet)", _num(expired)),
        (f"SKT'si {config.EXPIRY_WARN_DAYS} gün içinde dolacak ilaç (adet)", _num(near)),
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
                None if r["stock"] is None else _num(r["stock"]),
                _num(r["counted"]), _num(r["diff"]), r["label"],
                reg_lbl, "Evet" if r.get("cold_chain") else "Hayır",
            ])
            sheet.cell(sheet.max_row, 1).number_format = "@"
            sheet.cell(sheet.max_row, 8).fill = PatternFill("solid", fgColor=STATUS_FILL[r["status"]])
        _finish(sheet)

    by_name = sorted(rows, key=lambda r: (_fold(r["name"] or r["key"]), r["key"]))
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
        days, label = _skt_status(r["expiry"])
        _add(ws, [r["key"], r["name"] or "", r["lot"] or "", fmt_date_tr(r["expiry"]), _num(r["qty"]), days, label])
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


def _area_hints_map(repo: ReportRepository, sid: int) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    for r in repo.get_area_unit_rows(sid):
        grouped.setdefault(r["key"], []).append(f"{r['area_lbl']} ({r['units']})")
    return {k: ", ".join(v[:4]) for k, v in grouped.items()}


def _list_recount_tasks(repo: ReportRepository, sess, user: dict) -> dict:
    show_stock = user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER
    rows = repo.list_recount_tasks_rows(sess["id"], sess["stock_import_id"])
    tasks = []
    pending_cnt = checked_cnt = 0
    for r in rows:
        if r["status"] == "kontrol_edildi":
            checked_cnt += 1
        else:
            pending_cnt += 1
        exp_st = r["expected_stock"] if (show_stock and r["expected_stock"] is not None) else None
        live_cnt = int(r["live_counted"] or 0)
        item = {
            "id": r["id"],
            "key": r["key"],
            "name": r["name"] or "",
            "kind": r["kind"],
            "live_counted": live_cnt,
            "snapshot_counted": r["snapshot_counted"],
            "hint_areas": r["hint_areas"] or "",
            "note": r["note"] or "",
            "status": r["status"],
            "checked_qty": r["checked_qty"],
            "checked_note": r["checked_note"] or "",
            "checked_by": r["checked_by_full_name"] or r["checked_by_username"] or "",
            "checked_at": r["checked_at"] or "",
            "created_at": r["created_at"],
        }
        if show_stock:
            item["expected_stock"] = exp_st
            item["diff"] = (live_cnt - exp_st) if exp_st is not None else None
        tasks.append(item)

    return {
        "summary": {"total": len(tasks), "pending": pending_cnt, "checked": checked_cnt},
        "tasks": tasks,
    }


def _build_expiry_actions(repo: ReportRepository, sess, days_threshold: int) -> dict:
    today = date.today()
    today_iso = today.isoformat()
    limit_iso = (today + timedelta(days=days_threshold)).isoformat()
    item_rows = repo.list_expiry_action_rows(sess["id"], sess["stock_import_id"], limit_iso)

    companies: dict[str, dict] = {}
    expired_serials: list[str] = []
    near_serials: list[str] = []
    expired_units = near_units = 0
    expired_value = near_value = 0.0
    grouped_lots: dict[tuple, dict] = {}

    for r in item_rows:
        exp_str = r["expiry"]
        days_left = (date.fromisoformat(exp_str) - today).days
        action_type = "imha" if exp_str < today_iso else "iade"
        comp_name = (r["company"] or "").strip() or "Belirtilmemiş Firma"
        price = round(float(r["price"]), 2) if r["price"] is not None else None
        qty = int(r["qty"] or 1)
        line_val = round(qty * price, 2) if price is not None else 0.0

        if action_type == "imha":
            expired_units += qty
            expired_value += line_val
            if r["serial"]:
                expired_serials.append(canonical_gs1(r))
        else:
            near_units += qty
            near_value += line_val
            if r["serial"]:
                near_serials.append(canonical_gs1(r))

        lot_key = (comp_name, r["key"], r["lot"] or "", exp_str, action_type)
        if lot_key not in grouped_lots:
            grouped_lots[lot_key] = {
                "company": comp_name,
                "key": r["key"],
                "name": r["name"] or "",
                "lot": r["lot"] or "",
                "expiry": exp_str,
                "days_left": days_left,
                "action": action_type,
                "action_label": "İmha / Deaktivasyon" if action_type == "imha" else "Depo İade / Erken Çıkış",
                "qty": 0,
                "price": price,
                "value": 0.0 if price is not None else None,
                "reg_type": r["reg_type"] or "normal",
                "cold_chain": bool(r["cold_chain"]),
                "areas": set(),
                "serial_count": 0,
            }
        g_entry = grouped_lots[lot_key]
        g_entry["qty"] += qty
        if price is not None:
            g_entry["value"] = round((g_entry["value"] or 0.0) + line_val, 2)
        if r["area"]:
            g_entry["areas"].add(r["area"])
        if r["serial"]:
            g_entry["serial_count"] += 1

    flat_items: list[dict] = []
    for g_entry in grouped_lots.values():
        g_entry["areas"] = ", ".join(sorted(g_entry["areas"]))
        flat_items.append(g_entry)
        comp = companies.setdefault(g_entry["company"], {
            "company": g_entry["company"],
            "expired_units": 0,
            "near_units": 0,
            "total_units": 0,
            "total_value": 0.0,
            "item_count": 0,
        })
        comp["item_count"] += 1
        comp["total_units"] += g_entry["qty"]
        if g_entry["action"] == "imha":
            comp["expired_units"] += g_entry["qty"]
        else:
            comp["near_units"] += g_entry["qty"]
        if g_entry["value"] is not None:
            comp["total_value"] = round(comp["total_value"] + g_entry["value"], 2)

    by_company = sorted(
        companies.values(),
        key=lambda c: (-c["expired_units"], -c["total_value"], -c["total_units"], c["company"]),
    )
    flat_items.sort(key=lambda x: (0 if x["action"] == "imha" else 1, x["expiry"], x["company"], x["name"]))

    return {
        "summary": {
            "days_threshold": days_threshold,
            "expired_units": expired_units,
            "near_units": near_units,
            "total_units": expired_units + near_units,
            "expired_value": round(expired_value, 2),
            "near_value": round(near_value, 2),
            "total_value": round(expired_value + near_value, 2),
            "company_count": len(by_company),
            "expired_serial_count": len(expired_serials),
            "near_serial_count": len(near_serials),
            "total_serial_count": len(expired_serials) + len(near_serials),
        },
        "by_company": by_company,
        "items": flat_items,
        "serials": {"expired": expired_serials, "near": near_serials},
    }


def _compute_session_hash(sess, summary: dict) -> str:
    payload = json.dumps(
        {
            "sid": sess["id"],
            "ph": sess["ph_id"],
            "stock": sess["stock_import_id"],
            "products": summary.get("products", 0),
            "counted": summary.get("counted_total", 0),
            "diff": summary.get("diff_total", 0),
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16].upper()
    return f"{digest[:4]}-{digest[4:8]}-{digest[8:12]}-{digest[12:16]}"


def _validate_signature_png(sig_data: str) -> str | None:
    if not sig_data.startswith(_PNG_DATA_PREFIX) or len(sig_data) < 60:
        return "Geçerli bir dijital imza çizimi gerekli"
    if len(sig_data) > 250_000:
        return "İmza verisi çok büyük"
    b64_payload = sig_data[len(_PNG_DATA_PREFIX):].strip()
    try:
        raw_bytes = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError):
        return "İmza verisi geçerli Base64 formatında değil"
    if len(raw_bytes) < 45 or not raw_bytes.startswith(_PNG_MAGIC) or raw_bytes[12:16] != b"IHDR":
        return "İmza verisi geçerli bir PNG görseli değil"
    return None


def _expiry_bucket_code(days_left: int | None) -> str:
    if days_left is None:
        return "no_expiry"
    if days_left < 0:
        return "expired"
    if days_left <= 30:
        return "d0_30"
    if days_left <= 90:
        return "d31_90"
    if days_left <= 180:
        return "m3_6"
    if days_left <= 365:
        return "m6_12"
    return "m12_plus"


def _format_month_tr(ym: str) -> str:
    try:
        year_s, month_s = ym.split("-", 1)
        m_idx = int(month_s)
        if 1 <= m_idx <= 12:
            return f"{_TR_MONTHS[m_idx]} {year_s}"
    except (ValueError, AttributeError):
        pass
    return ym


def _parse_dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.strptime(str(ts)[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _format_hour_tr(hour_key: str) -> str:
    try:
        dt = datetime.strptime(hour_key, "%Y-%m-%d %H")
        return dt.strftime("%d.%m %H:00")
    except ValueError:
        return hour_key


def _clean_areas(raw_areas: str | None) -> str:
    if not raw_areas:
        return ""
    parts = sorted({p.strip() for p in str(raw_areas).split(",") if p.strip()})
    return ", ".join(parts)


def _build_expiry_analysis(repo: ReportRepository, sess, only_multi_lot: bool = False) -> dict:
    raw_rows = repo.get_expiry_lot_detail_rows(sess["id"], sess["stock_import_id"])
    today = date.today()
    today_ym = today.strftime("%Y-%m")

    bucket_map = {
        code: {
            "code": code,
            "label": label,
            "units": 0,
            "value": 0.0,
            "lot_count": 0,
            "_keys": set(),
        }
        for code, label in _EXPIRY_BUCKETS
    }
    monthly_map: dict[str, dict] = {}
    products_map: dict[str, dict] = {}

    total_units = 0
    total_value = 0.0
    priced_units = 0

    for r in raw_rows:
        exp_str = (r["expiry"] or "").strip() or None
        days_left, skt_label = _skt_status(exp_str)
        qty = _num(r["qty"])
        price = round(float(r["price"]), 2) if r["price"] is not None else None
        val = round(float(r["qty"]) * price, 2) if price is not None else None
        areas = _clean_areas(r["areas"])

        total_units += qty
        if val is not None:
            total_value += val
            priced_units += qty

        b_code = _expiry_bucket_code(days_left)
        b_entry = bucket_map[b_code]
        b_entry["units"] += qty
        if val is not None:
            b_entry["value"] = round(b_entry["value"] + val, 2)
        b_entry["lot_count"] += 1
        b_entry["_keys"].add(r["key"])

        if exp_str and len(exp_str) >= 7:
            ym = exp_str[:7]
            m_entry = monthly_map.setdefault(ym, {
                "month": ym,
                "label": _format_month_tr(ym),
                "is_expired": ym < today_ym,
                "units": 0,
                "value": 0.0,
                "lot_count": 0,
                "_keys": set(),
            })
            m_entry["units"] += qty
            if val is not None:
                m_entry["value"] = round(m_entry["value"] + val, 2)
            m_entry["lot_count"] += 1
            m_entry["_keys"].add(r["key"])

        p_entry = products_map.setdefault(r["key"], {
            "key": r["key"],
            "name": r["name"] or "",
            "company": (r["company"] or "").strip(),
            "reg_type": r["reg_type"] or "normal",
            "cold_chain": bool(r["cold_chain"]),
            "total_qty": 0,
            "total_value": 0.0,
            "_has_price": False,
            "lots": [],
        })
        p_entry["total_qty"] += qty
        if val is not None:
            p_entry["total_value"] = round(p_entry["total_value"] + val, 2)
            p_entry["_has_price"] = True
        p_entry["lots"].append({
            "lot": (r["lot"] or "").strip(),
            "expiry": exp_str or "",
            "days_left": days_left,
            "skt_status": skt_label,
            "qty": qty,
            "price": price,
            "value": val,
            "areas": areas,
        })

    buckets = []
    for code, _ in _EXPIRY_BUCKETS:
        b = bucket_map[code]
        pct = round(100.0 * b["units"] / total_units, 1) if total_units else 0.0
        buckets.append({
            "code": b["code"],
            "label": b["label"],
            "units": _num(b["units"]),
            "value": round(b["value"], 2),
            "product_count": len(b["_keys"]),
            "lot_count": b["lot_count"],
            "pct": pct,
        })

    monthly = []
    for ym in sorted(monthly_map):
        m = monthly_map[ym]
        monthly.append({
            "month": m["month"],
            "label": m["label"],
            "is_expired": m["is_expired"],
            "units": _num(m["units"]),
            "value": round(m["value"], 2),
            "product_count": len(m["_keys"]),
            "lot_count": m["lot_count"],
        })

    fefo_all = []
    multi_lot_products = 0
    for p in products_map.values():
        p["lots"].sort(key=lambda x: (x["expiry"] == "", x["expiry"], x["lot"]))
        for idx, lot_item in enumerate(p["lots"], 1):
            lot_item["fefo_order"] = idx
        lot_count = len(p["lots"])
        if lot_count >= 2:
            multi_lot_products += 1
        earliest = p["lots"][0] if p["lots"] else None
        fefo_all.append({
            "key": p["key"],
            "name": p["name"],
            "company": p["company"],
            "reg_type": p["reg_type"],
            "cold_chain": p["cold_chain"],
            "total_qty": _num(p["total_qty"]),
            "total_value": round(p["total_value"], 2) if p["_has_price"] else None,
            "lot_count": lot_count,
            "is_multi_lot": lot_count >= 2,
            "earliest_expiry": earliest["expiry"] if earliest else "",
            "earliest_days_left": earliest["days_left"] if earliest else None,
            "lots": p["lots"],
        })

    fefo_all.sort(key=lambda x: (
        x["earliest_expiry"] == "",
        x["earliest_expiry"],
        -x["lot_count"],
        _fold(x["name"] or x["key"]),
    ))
    fefo_filtered = [p for p in fefo_all if p["is_multi_lot"]] if only_multi_lot else fefo_all

    return {
        "summary": {
            "total_units": _num(total_units),
            "total_value": round(total_value, 2),
            "priced_units": _num(priced_units),
            "distinct_products": len(fefo_all),
            "multi_lot_products": multi_lot_products,
            "total_lot_groups": len(raw_rows),
            "month_count": len(monthly),
        },
        "buckets": buckets,
        "monthly": monthly,
        "fefo_products": fefo_filtered,
    }


def _build_operations_report(repo: ReportRepository, sess) -> dict:
    user_rows = repo.get_user_operation_rows(sess["id"])
    hourly_rows = repo.get_hourly_operation_rows(sess["id"])
    gap_rows = repo.get_catalog_gap_rows(sess["id"], sess["stock_import_id"])

    users = []
    total_scans = total_units = deleted_scans = deleted_units = 0
    first_dt = last_dt = None
    first_str = last_str = None

    for r in user_rows:
        scans = int(r["scans"] or 0)
        units = _num(r["units"] or 0)
        del_scans = int(r["deleted_scans"] or 0)
        del_units = _num(r["deleted_units"] or 0)
        total_scans += scans
        total_units += units
        deleted_scans += del_scans
        deleted_units += del_units

        u_first = _parse_dt(r["first_scan"])
        u_last = _parse_dt(r["last_scan"])
        if u_first and (first_dt is None or u_first < first_dt):
            first_dt = u_first
            first_str = r["first_scan"]
        if u_last and (last_dt is None or u_last > last_dt):
            last_dt = u_last
            last_str = r["last_scan"]

        if u_first and u_last:
            active_min = round(max((u_last - u_first).total_seconds() / 60.0, 0.0), 1)
            rate_per_min = round(float(units) / max(active_min, 1.0), 1) if scans > 0 else 0.0
        else:
            active_min = 0.0
            rate_per_min = 0.0

        total_attempts = scans + del_scans
        cancel_rate = round(100.0 * del_scans / total_attempts, 1) if total_attempts else 0.0
        users.append({
            "user_id": r["user_id"],
            "username": r["username"],
            "full_name": r["full_name"] or "",
            "role": r["role"],
            "role_label": ROLE_LABELS.get(r["role"], r["role"]),
            "scans": scans,
            "units": units,
            "distinct_products": int(r["distinct_products"] or 0),
            "deleted_scans": del_scans,
            "deleted_units": del_units,
            "cancel_rate_pct": cancel_rate,
            "areas": _clean_areas(r["areas"]),
            "first_scan": r["first_scan"] or "",
            "last_scan": r["last_scan"] or "",
            "active_minutes": active_min,
            "rate_per_min": rate_per_min,
        })

    hourly = [
        {
            "hour_key": r["hour_key"],
            "label": _format_hour_tr(r["hour_key"]),
            "scans": int(r["scans"] or 0),
            "units": _num(r["units"] or 0),
            "active_users": int(r["active_users"] or 0),
        }
        for r in hourly_rows
    ]

    catalog_gaps = []
    missing_catalog = missing_name = missing_company = missing_group = missing_price = 0
    for r in gap_rows:
        in_catalog = bool(r["catalog_key"])
        has_name = bool((r["catalog_name"] or "").strip())
        has_company = bool((r["company"] or "").strip())
        has_group = bool((r["grp"] or "").strip())
        has_price = r["price"] is not None

        missing_fields = []
        if not in_catalog:
            missing_catalog += 1
            missing_fields.append("Katalogda Yok")
        else:
            if not has_name:
                missing_name += 1
                missing_fields.append("Ürün Adı")
            if not has_company:
                missing_company += 1
                missing_fields.append("Firma")
            if not has_group:
                missing_group += 1
                missing_fields.append("Grup")
            if not has_price:
                missing_price += 1
                missing_fields.append("Fiyat")

        catalog_gaps.append({
            "key": r["key"],
            "name": (r["stock_name"] or "").strip() or (r["catalog_name"] or "").strip(),
            "kind": r["kind"],
            "counted": _num(r["counted"] or 0),
            "scans": int(r["scans"] or 0),
            "areas": _clean_areas(r["areas"]),
            "in_catalog": in_catalog,
            "has_name": has_name,
            "has_company": has_company,
            "has_group": has_group,
            "has_price": has_price,
            "missing_fields": missing_fields,
        })

    if first_dt and last_dt:
        duration_min = round(max((last_dt - first_dt).total_seconds() / 60.0, 0.0), 1)
        overall_rate = round(float(total_units) / max(duration_min, 1.0), 1) if total_scans > 0 else 0.0
    else:
        duration_min = 0.0
        overall_rate = 0.0

    return {
        "summary": {
            "total_scans": total_scans,
            "total_units": _num(total_units),
            "deleted_scans": deleted_scans,
            "deleted_units": _num(deleted_units),
            "active_users": sum(1 for u in users if u["scans"] > 0),
            "active_hours": len(hourly),
            "first_scan": first_str or "",
            "last_scan": last_str or "",
            "duration_minutes": duration_min,
            "overall_rate_per_min": overall_rate,
            "incomplete_catalog_count": len(catalog_gaps),
            "missing_catalog_count": missing_catalog,
            "missing_name_count": missing_name,
            "missing_company_count": missing_company,
            "missing_group_count": missing_group,
            "missing_price_count": missing_price,
        },
        "users": users,
        "hourly": hourly,
        "catalog_gaps": catalog_gaps,
    }


class ReportService:
    """Sayım raporlama, kontrol listesi, miat aksiyonu, trend, çift kör ve imza iş kuralları."""

    def __init__(self, conn_factory=None, repo_cls=ReportRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    @staticmethod
    def _require_session(repo: ReportRepository, sid: int):
        sess = repo.get_session_with_pharmacy(sid)
        if not sess:
            raise NotFoundError("Oturum bulunamadı")
        return sess

    def get_report(self, sid: int, query_args: dict, limit: int, offset: int) -> dict:
        """Stok-sayım karşılaştırma raporunu filtreli ve sayfalı olarak döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = _build_rows(repo, sess)
            rc_row = repo.get_recount_summary(sid)
        summary = _summarize(rows)

        statuses = [s for s in (query_args.get("status") or "").split(",") if s in STATUS_LABELS]
        kind = query_args.get("kind")
        reg_type = (query_args.get("reg_type") or "").strip()
        cold_chain = (query_args.get("cold_chain") or "").strip()
        special = (query_args.get("special") or "").strip()
        q = _fold(query_args.get("q") or "").strip()
        min_diff_val = query_args.get("min_diff_value")

        sel = rows
        if statuses:
            sel = [r for r in sel if r["status"] in statuses]
        elif query_args.get("only_diff"):
            sel = [r for r in sel if r["status"] in DIFF_STATUSES]
        if kind in ("ilac", "urun"):
            sel = [r for r in sel if r["kind"] == kind]
        if reg_type in REG_LABELS:
            sel = [r for r in sel if r.get("reg_type") == reg_type]
        if cold_chain == "1":
            sel = [r for r in sel if r.get("cold_chain")]
        if special:
            sel = [r for r in sel if r.get("is_special")]
        if q:
            sel = [r for r in sel if q in _fold(r["key"]) or q in _fold(r["name"])]
        if min_diff_val is not None and min_diff_val > 0:
            sel = [r for r in sel if r["diff_value"] is not None and abs(r["diff_value"]) >= min_diff_val]

        sort_mode = query_args.get("sort")
        if sort_mode == "diff_value":
            sel.sort(key=lambda r: (
                -(abs(r["diff_value"]) if r["diff_value"] is not None else -1.0),
                -abs(r["diff"]),
                r["key"],
            ))
        elif sort_mode == "diff":
            sel.sort(key=lambda r: -abs(r["diff"]))
        else:
            sel.sort(key=lambda r: (_fold(r["name"] or r["key"]), r["key"]))

        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "blind_mode": bool(sess["blind_mode"]),
                "stock_import_id": sess["stock_import_id"],
                "stock_name": sess["stock_name"],
                "has_stock": bool(sess["stock_import_id"]),
                "pharmacy": _pharmacy_info(sess),
            },
            "recount_summary": {
                "total": rc_row["total"],
                "pending": rc_row["pending"],
                "checked": rc_row["checked"],
            },
            "tolerance": {"qty": config.DIFF_TOLERANCE_QTY, "pct": config.DIFF_TOLERANCE_PCT},
            "summary": summary,
            "total": len(sel),
            "rows": sel[offset:offset + limit],
        }

    def get_report_lots(self, sid: int) -> dict:
        """LOT ve SKT bazlı risk raporunu döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            raw_lots = repo.get_lot_rows(sid, sess["stock_import_id"])
        rows = []
        expired_units = near_units = normal_units = no_expiry_units = 0
        expired_value = near_value = normal_value = no_expiry_value = 0.0
        priced_rows = 0
        for r in raw_lots:
            days, label = _skt_status(r["expiry"])
            qty = _num(r["qty"])
            price = round(float(r["price"]), 2) if r["price"] is not None else None
            val = round(float(r["qty"]) * price, 2) if price is not None else None
            if price is not None:
                priced_rows += 1
            if label == "Geçmiş":
                expired_units += qty
                if val is not None:
                    expired_value += val
            elif label == "Yakın":
                near_units += qty
                if val is not None:
                    near_value += val
            elif label == "Normal":
                normal_units += qty
                if val is not None:
                    normal_value += val
            else:
                no_expiry_units += qty
                if val is not None:
                    no_expiry_value += val
            rows.append({
                "key": r["key"],
                "name": r["name"] or "",
                "lot": r["lot"] or "",
                "expiry": r["expiry"] or "",
                "qty": qty,
                "price": price,
                "value": val,
                "days_left": days,
                "skt_status": label,
            })
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "stock_name": sess["stock_name"],
                "has_stock": bool(sess["stock_import_id"]),
                "pharmacy": _pharmacy_info(sess),
            },
            "summary": {
                "total_rows": len(rows),
                "priced_rows": priced_rows,
                "expired_units": _num(expired_units),
                "near_units": _num(near_units),
                "normal_units": _num(normal_units),
                "no_expiry_units": _num(no_expiry_units),
                "expired_value": round(expired_value, 2),
                "near_value": round(near_value, 2),
                "normal_value": round(normal_value, 2),
                "no_expiry_value": round(no_expiry_value, 2),
                "total_risk_value": round(expired_value + near_value, 2),
            },
            "rows": rows,
        }

    def export_report_excel(self, sid: int, user_id: int) -> BytesIO:
        """Çok sayfalı tam sayım raporunu Excel (BytesIO) olarak üretir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = _build_rows(repo, sess)
            wb = _build_workbook(repo, sess, rows, _summarize(rows))
            self._audit_cls(conn).record(user_id, "rapor_indirildi", f"oturum={sid}")
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    def export_pdf_protocol(self, sid: int, user_id: int) -> tuple[BytesIO, str]:
        """Dijital imzalı resmi A4 PDF sayım tutanağını (BytesIO, dosya adı) olarak üretir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = _build_rows(repo, sess)
            summary = _summarize(rows)
            record_hash = _compute_session_hash(sess, summary)
            sig_rows = repo.list_signatures(sid)
            self._audit_cls(conn).record(user_id, "pdf_tutanak_indirildi", f"oturum={sid}")

        signatures = {
            r["role_key"]: {
                "role_key": r["role_key"],
                "signer_name": r["signer_name"],
                "signer_title": r["signer_title"] or "",
                "signature_data": r["signature_data"],
                "record_hash": r["record_hash"],
                "hash_valid": r["record_hash"] == record_hash,
                "signed_at": r["signed_at"],
            }
            for r in sig_rows
        }
        diff_rows = [r for r in rows if r["status"] in DIFF_STATUSES]
        diff_rows.sort(
            key=lambda r: (
                -abs((r["diff"] * r["price"]) if r.get("price") is not None else 0.0),
                -abs(r["diff"]),
                r["key"],
            )
        )
        buf = render_protocol_pdf(sess, summary, diff_rows, signatures, record_hash)
        fname = f"sayim_tutanagi_{sid}_{now():%Y%m%d_%H%M}.pdf"
        return buf, fname

    def export_its(self, sid: int, fmt: str, user_id: int) -> tuple[BytesIO, str, str]:
        """Oturumdaki karekodları TXT veya CSV dosyası olarak döner."""
        if fmt not in ("txt", "csv"):
            raise ValidationError("Desteklenen biçimler: txt veya csv")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = repo.list_its_serial_rows(sid, sess["stock_import_id"])
            self._audit_cls(conn).record(
                user_id, "its_disa_aktarildi", f"oturum={sid} ({fmt}, {len(rows)} seri)"
            )

        ts_tag = now().strftime("%Y%m%d_%H%M")
        if fmt == "txt":
            payload = "\r\n".join(canonical_gs1(r) for r in rows)
            return (
                BytesIO(payload.encode("utf-8")),
                f"its_karekodlar_{sid}_{ts_tag}.txt",
                "text/plain; charset=utf-8",
            )

        sio = StringIO()
        writer = csv.writer(sio, delimiter=";", lineterminator="\r\n")
        writer.writerow(["GTIN", "SeriNo", "LOT", "SKT", "Karekod", "UrunAdi", "Bolge", "OkutmaZamani"])
        for r in rows:
            writer.writerow([
                r["key"],
                r["serial"] or "",
                r["lot"] or "",
                fmt_date_tr(r["expiry"]),
                canonical_gs1(r),
                _csv_safe(r["name"]),
                _csv_safe(r["area"]),
                fmt_date_tr(r["created_at"]),
            ])
        return (
            BytesIO(sio.getvalue().encode("utf-8-sig")),
            f"its_karekodlar_{sid}_{ts_tag}.csv",
            "text/csv; charset=utf-8",
        )

    def export_stock(self, sid: int, fmt: str, user_id: int) -> tuple[BytesIO, str, str]:
        """Sayılan ürünleri eczane stok aktarımı için XLSX veya CSV olarak döner."""
        if fmt not in ("xlsx", "csv"):
            raise ValidationError("Desteklenen biçimler: xlsx veya csv")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = [r for r in _build_rows(repo, sess) if r["counted"] > 0]
            rows.sort(key=lambda r: (_fold(r["name"] or r["key"]), r["key"]))
            self._audit_cls(conn).record(
                user_id, "stok_sablonu_indirildi", f"oturum={sid} ({fmt}, {len(rows)} ürün)"
            )

        ts_tag = now().strftime("%Y%m%d_%H%M")
        if fmt == "csv":
            sio = StringIO()
            writer = csv.writer(sio, delimiter=";", lineterminator="\r\n")
            writer.writerow(["Barkod", "UrunAdi", "SayilanAdet", "Tur"])
            for r in rows:
                writer.writerow([
                    r["key"],
                    _csv_safe(r["name"]),
                    _num(r["counted"]),
                    "İlaç" if r["kind"] == "ilac" else "Ürün",
                ])
            return (
                BytesIO(sio.getvalue().encode("utf-8-sig")),
                f"eczane_stok_aktarim_{sid}_{ts_tag}.csv",
                "text/csv; charset=utf-8",
            )

        wb = Workbook()
        ws = wb.active
        ws.title = "Sayım Stok Aktarım"
        _header(ws, ["Barkod", "Ürün Adı", "Sayılan Adet", "Tür"], [18, 44, 14, 10])
        for r in rows:
            _add(ws, [r["key"], r["name"], _num(r["counted"]), "İlaç" if r["kind"] == "ilac" else "Ürün"])
            ws.cell(ws.max_row, 1).number_format = "@"
        _finish(ws)
        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return (
            buf,
            f"eczane_stok_aktarim_{sid}_{ts_tag}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def get_product_detail(self, sid: int, key: str) -> dict:
        """Tek bir ürünün oturumdaki okutma detayı ve kullanıcı/raf dağılımını döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            imp = sess["stock_import_id"]
            st = repo.get_stock_item(imp, key) if imp else None
            prod = repo.get_product_meta(key)
            cnt_row = repo.get_product_count_agg(sid, key)

            stock_qty = _num(st["qty"]) if st else None
            counted_qty = _num(cnt_row["qty"])
            diff = _num(counted_qty - (stock_qty or 0))
            st_code = _status(float(st["qty"]) if st else None, float(counted_qty), float(diff))
            name = st["name"] if st and st["name"] else (prod["name"] if prod and prod["name"] else "")
            kind = "ilac" if (cnt_row["drugs"] > 0 or (prod and prod["kind"] == "ilac")) else "urun"
            price = round(float(prod["price"]), 2) if prod and prod["price"] is not None else None

            by_user_area = [dict(r) for r in repo.get_product_user_area_breakdown(sid, key)]
            scans = [dict(r) for r in repo.get_product_recent_scans(sid, key)]

        return {
            "session": {"id": sess["id"], "name": sess["name"], "status": sess["status"]},
            "product": {
                "key": key,
                "name": name,
                "kind": kind,
                "reg_type": prod["reg_type"] if prod and prod["reg_type"] else "normal",
                "cold_chain": bool(prod["cold_chain"]) if prod else False,
                "group": (prod["grp"] if prod else "") or "",
                "company": (prod["company"] if prod else "") or "",
                "price": price,
                "stock": stock_qty,
                "counted": counted_qty,
                "diff": diff,
                "status": st_code,
                "label": STATUS_LABELS[st_code],
            },
            "by_user_area": by_user_area,
            "scans": scans,
        }

    def list_recount_tasks(self, sid: int, user: dict) -> dict:
        """Oturumun yeniden sayım kontrol listesini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = repo.get_session_with_pharmacy(sid)
            if not sess or not can_see_session(conn, sid, user, status=sess["status"]):
                raise NotFoundError("Oturum bulunamadı")
            data = _list_recount_tasks(repo, sess, user)
        return {
            "session": {"id": sess["id"], "name": sess["name"], "status": sess["status"]},
            **data,
        }

    def create_recount_tasks(self, sid: int, data: dict, user: dict) -> dict:
        """Farklı ürünlerden veya seçili anahtarlardan kontrol görevleri oluşturur."""
        req_keys = data.get("keys")
        req_statuses = data.get("statuses")
        note = str(data.get("note") or "").strip()[:200]
        reset_checked = bool(data.get("reset_checked"))

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            if sess["status"] == "kapali":
                raise ConflictError("Kapalı oturumda kontrol listesi oluşturulamaz")

            all_rows = _build_rows(repo, sess)
            row_map = {r["key"]: r for r in all_rows}
            hints_map = _area_hints_map(repo, sid)

            if isinstance(req_keys, list) and req_keys:
                selected = []
                for raw_k in req_keys:
                    k = str(raw_k or "").strip()
                    if not k:
                        continue
                    selected.append(row_map[k] if k in row_map else {"key": k, "stock": None, "counted": 0})
                reset_checked = True
            else:
                if isinstance(req_statuses, list) and req_statuses:
                    allowed = [s for s in req_statuses if s in DIFF_STATUSES]
                    if not allowed:
                        raise ValidationError("Geçerli en az bir fark durumu seçmelisiniz")
                else:
                    allowed = list(DIFF_STATUSES)
                selected = [r for r in all_rows if r["status"] in allowed]

            if not selected:
                raise ValidationError("Kontrol listesine eklenecek farklı ürün bulunamadı")

            to_upsert = [
                (
                    sid,
                    r["key"],
                    int(round(r["stock"])) if r.get("stock") is not None else None,
                    int(round(r.get("counted") or 0)),
                    hints_map.get(r["key"], ""),
                    note,
                    user["id"],
                )
                for r in selected
            ]
            repo.upsert_recount_tasks(to_upsert, reset_checked)
            self._audit_cls(conn).record(
                user["id"], "kontrol_listesi_olusturuldu", f"oturum={sid} urun={len(to_upsert)}"
            )
            listed = _list_recount_tasks(repo, sess, user)
        return {"added_or_updated": len(to_upsert), **listed}

    def update_recount_task(self, sid: int, tid: int, data: dict, user: dict) -> dict:
        """Kontrol görevinin durumunu ve sayılan kontrol adedini günceller."""
        status = data.get("status", "kontrol_edildi")
        if status not in ("bekliyor", "kontrol_edildi"):
            raise ValidationError("Geçersiz kontrol durumu")

        raw_cqty = data.get("checked_qty")
        if raw_cqty in (None, ""):
            checked_qty = None
        elif isinstance(raw_cqty, bool):
            raise ValidationError("Kontrol adedi tam sayı olmalıdır")
        else:
            try:
                checked_qty = int(raw_cqty)
            except (TypeError, ValueError):
                raise ValidationError("Kontrol adedi tam sayı olmalıdır")
            if checked_qty < 0 or checked_qty > 100_000:
                raise ValidationError("Kontrol adedi 0-100000 arasında olmalıdır")

        checked_note = str(data.get("checked_note") or "").strip()[:240]
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = repo.get_session_with_pharmacy(sid)
            if not sess or not can_see_session(conn, sid, user, status=sess["status"]):
                raise NotFoundError("Oturum bulunamadı")
            if sess["status"] == "kapali":
                raise ConflictError("Kapalı oturumda kontrol listesi değiştirilemez")
            if user["role"] == "sayimci" and sess["status"] != "acik":
                raise ConflictError("Oturum kilitli; değişiklik yapılamaz")

            task = repo.get_recount_task(sid, tid)
            if not task:
                raise NotFoundError("Kontrol görevi bulunamadı")

            if status == "kontrol_edildi":
                repo.mark_recount_checked(tid, checked_qty, checked_note or None, user["id"], now_str())
            else:
                repo.reset_recount_task(tid)

            self._audit_cls(conn).record(
                user["id"],
                "kontrol_gorevi_guncellendi",
                f"oturum={sid} #{tid} {task['key']} durum={status}",
            )
            return _list_recount_tasks(repo, sess, user)

    def clear_recount_tasks(self, sid: int, only_checked: bool, user: dict) -> dict:
        """Kontrol listesini kısmen veya tamamen temizler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            if sess["status"] == "kapali":
                raise ConflictError("Kapalı oturumda kontrol listesi silinemez")
            deleted_cnt = repo.clear_recount_tasks(sid, only_checked)
            self._audit_cls(conn).record(
                user["id"], "kontrol_listesi_temizlendi", f"oturum={sid} silinen={deleted_cnt}"
            )
            listed = _list_recount_tasks(repo, sess, user)
        return {"deleted": deleted_cnt, **listed}

    def get_expiry_actions(self, sid: int, days: int) -> dict:
        """Miat eşiğine göre imha ve depo iade aksiyon listesini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_expiry_actions(repo, sess, days)
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "pharmacy": _pharmacy_info(sess),
            },
            **data,
        }

    def export_expiry_actions(self, sid: int, days: int, fmt: str, bucket: str, user_id: int) -> tuple[BytesIO, str, str]:
        """İmha/iade listesini XLSX veya TXT karekod dosyası olarak üretir."""
        if fmt not in ("xlsx", "txt"):
            raise ValidationError("Desteklenen biçimler: xlsx veya txt")
        if bucket not in ("all", "expired", "near"):
            raise ValidationError("Geçersiz grup seçimi (all, expired veya near olmalı)")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_expiry_actions(repo, sess, days)
            self._audit_cls(conn).record(
                user_id, "miat_aksiyon_indirildi", f"oturum={sid} gun={days} ({fmt})"
            )

        ts_tag = now().strftime("%Y%m%d_%H%M")
        if fmt == "txt":
            codes = []
            if bucket in ("all", "expired"):
                codes.extend(data["serials"]["expired"])
            if bucket in ("all", "near"):
                codes.extend(data["serials"]["near"])
            return (
                BytesIO("\r\n".join(codes).encode("utf-8")),
                f"its_miat_karekodlar_{sid}_{bucket}_{ts_tag}.txt",
                "text/plain; charset=utf-8",
            )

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

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        return (
            buf,
            f"imha_ve_iade_listesi_{sid}_{ts_tag}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def get_trend(self, sid: int, req_prev_id: int | None) -> dict:
        """Mevcut oturumu önceki bir sayım oturumuyla karşılaştırır."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            curr_sess = self._require_session(repo, sid)
            candidates = [dict(r) for r in repo.list_trend_candidates(sid, curr_sess["ph_id"])]
            if not candidates:
                return {
                    "session": {"id": curr_sess["id"], "name": curr_sess["name"]},
                    "previous_candidates": [],
                    "previous_session": None,
                    "kpis": None,
                    "chronic_missing": [],
                    "changes": [],
                }

            chosen_prev_id = req_prev_id if any(c["id"] == req_prev_id for c in candidates) else candidates[0]["id"]
            prev_sess = self._require_session(repo, chosen_prev_id)
            curr_rows = _build_rows(repo, curr_sess)
            prev_rows = _build_rows(repo, prev_sess)

        curr_sum = _summarize(curr_rows)
        prev_sum = _summarize(prev_rows)
        curr_map = {r["key"]: r for r in curr_rows}
        prev_map = {r["key"]: r for r in prev_rows}

        chronic_missing, changes = [], []
        for key in set(curr_map) | set(prev_map):
            cr, pr = curr_map.get(key), prev_map.get(key)
            c_cnt = cr["counted"] if cr else 0.0
            p_cnt = pr["counted"] if pr else 0.0
            delta_qty = round(c_cnt - p_cnt, 3)
            price = cr["price"] if cr and cr["price"] is not None else (pr["price"] if pr else None)
            delta_val = round(delta_qty * price, 2) if price is not None else None
            name = cr["name"] if cr and cr["name"] else (pr["name"] if pr else "")
            reg_type = cr["reg_type"] if cr else (pr["reg_type"] if pr else "normal")
            cold_chain = bool(cr["cold_chain"] if cr else (pr["cold_chain"] if pr else False))

            p_status = pr["status"] if pr else "yok"
            c_status = cr["status"] if cr else "yok"

            if (
                pr and cr
                and p_status in ("eksik", "sayilmadi")
                and c_status in ("eksik", "sayilmadi")
                and pr["diff"] < 0 and cr["diff"] < 0
            ):
                total_loss = round(abs(pr["diff"]) + abs(cr["diff"]), 3)
                chronic_missing.append({
                    "key": key,
                    "name": name,
                    "kind": cr["kind"],
                    "reg_type": reg_type,
                    "cold_chain": cold_chain,
                    "prev_diff": _num(pr["diff"]),
                    "curr_diff": _num(cr["diff"]),
                    "total_missing": _num(total_loss),
                    "loss_value": round(total_loss * price, 2) if price is not None else None,
                })

            if delta_qty != 0 or c_status != p_status:
                changes.append({
                    "key": key,
                    "name": name,
                    "kind": (cr or pr)["kind"],
                    "group": (cr or pr)["group"],
                    "reg_type": reg_type,
                    "cold_chain": cold_chain,
                    "prev_counted": _num(p_cnt),
                    "curr_counted": _num(c_cnt),
                    "delta_qty": _num(delta_qty),
                    "price": price,
                    "delta_value": delta_val,
                    "prev_status": STATUS_LABELS.get(p_status, "Öncekinde Yok"),
                    "curr_status": STATUS_LABELS.get(c_status, "Yenide Yok"),
                })

        chronic_missing.sort(key=lambda x: (-(x["loss_value"] or -1), -x["total_missing"], x["key"]))
        changes.sort(key=lambda x: (-(abs(x["delta_value"]) if x["delta_value"] is not None else -1), -abs(x["delta_qty"]), x["key"]))

        prev_diffs = sum(prev_sum["status_counts"][k] for k in DIFF_STATUSES)
        curr_diffs = sum(curr_sum["status_counts"][k] for k in DIFF_STATUSES)

        return {
            "session": {"id": curr_sess["id"], "name": curr_sess["name"], "created_at": curr_sess["created_at"]},
            "previous_candidates": candidates,
            "previous_session": {
                "id": prev_sess["id"],
                "name": prev_sess["name"],
                "status": prev_sess["status"],
                "created_at": prev_sess["created_at"],
                "closed_at": prev_sess["closed_at"],
            },
            "kpis": {
                "prev_counted_total": _num(prev_sum["counted_total"]),
                "curr_counted_total": _num(curr_sum["counted_total"]),
                "delta_units": _num(round(curr_sum["counted_total"] - prev_sum["counted_total"], 3)),
                "prev_counted_value": prev_sum["counted_value"],
                "curr_counted_value": curr_sum["counted_value"],
                "delta_value": round(curr_sum["counted_value"] - prev_sum["counted_value"], 2),
                "prev_diff_products": prev_diffs,
                "curr_diff_products": curr_diffs,
                "delta_diff_products": curr_diffs - prev_diffs,
                "chronic_missing_count": len(chronic_missing),
            },
            "chronic_missing": chronic_missing[:100],
            "changes": changes[:200],
        }

    def get_blind_comparison(self, sid: int, only_conflict: bool) -> dict:
        """Çift kör modda 1. ve 2. tur karşılaştırmasını döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            rows = _build_rows(repo, sess)
            res_meta = {
                key: {
                    "note": r["note"] or "",
                    "resolved_at": r["resolved_at"] or "",
                    "resolved_by": r["resolved_by_name"] or "",
                }
                for key, r in repo.get_blind_resolutions_map(sid).items()
            }
            pass_users = repo.get_blind_pass_users(sid)

        items = []
        matched = conflicts = resolved = 0
        for r in rows:
            p1 = r.get("pass1_qty", _num(r["counted"]))
            p2 = r.get("pass2_qty", 0)
            b_st = r.get("blind_status") or ("eslesti" if p1 == p2 else "uyusmazlik")
            if b_st == "onaylandi":
                resolved += 1
            elif b_st == "uyusmazlik":
                conflicts += 1
            else:
                matched += 1

            if only_conflict and b_st != "uyusmazlik":
                continue
            rm = res_meta.get(r["key"], {})
            pu = pass_users.get(r["key"], {})
            items.append({
                "key": r["key"],
                "name": r["name"],
                "kind": r["kind"],
                "reg_type": r["reg_type"],
                "cold_chain": r["cold_chain"],
                "stock": _num(r["stock"]) if r["stock"] is not None else None,
                "pass1_qty": p1,
                "pass2_qty": p2,
                "pass_diff": _num(p1 - p2),
                "pass1_users": pu.get(1, ""),
                "pass2_users": pu.get(2, ""),
                "resolved_qty": r.get("resolved_qty"),
                "final_counted": _num(r["counted"]),
                "blind_status": b_st,
                "note": rm.get("note", ""),
                "resolved_by": rm.get("resolved_by", ""),
                "resolved_at": rm.get("resolved_at", ""),
            })

        items.sort(key=lambda x: (
            0 if x["blind_status"] == "uyusmazlik" else (1 if x["blind_status"] == "onaylandi" else 2),
            -abs(x["pass_diff"]),
            x["key"],
        ))
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "blind_mode": bool(sess["blind_mode"]),
            },
            "summary": {"total": len(rows), "matched": matched, "conflicts": conflicts, "resolved": resolved},
            "items": items,
        }

    def resolve_blind(self, sid: int, data: dict, user: dict) -> dict:
        """Çift kör tur uyuşmazlığı için hakem onayı kaydeder veya kaldırır."""
        key = str(data.get("key") or "").strip()
        if not key:
            raise ValidationError("Ürün barkodu gerekli")

        clear_flag = bool(data.get("clear"))
        raw_qty = data.get("resolved_qty")
        note = str(data.get("note") or "").strip()[:200]

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            if sess["status"] == "kapali" and user["role"] != "admin":
                raise ForbiddenError("Kapalı oturumda hakem onayı yalnızca yönetici tarafından değiştirilebilir")

            if clear_flag:
                repo.delete_blind_resolution(sid, key)
                self._audit_cls(conn).record(user["id"], "cift_kor_onay_kaldirildi", f"oturum={sid} {key}")
                return {"cleared": True, "key": key}

            if isinstance(raw_qty, bool) or raw_qty in (None, ""):
                raise ValidationError("Onaylanan nihai adet girilmelidir")
            try:
                qty = int(raw_qty)
            except (TypeError, ValueError):
                raise ValidationError("Onaylanan adet tam sayı olmalıdır")
            if qty < 0 or qty > 100_000:
                raise ValidationError("Onaylanan adet 0-100000 arasında olmalıdır")

            ts = now_str()
            repo.upsert_blind_resolution(sid, key, qty, note or None, user["id"], ts)
            self._audit_cls(conn).record(user["id"], "cift_kor_hakem_onayi", f"oturum={sid} {key} nihai={qty}")
        return {"key": key, "resolved_qty": qty, "resolved_at": ts}

    def get_signatures(self, sid: int) -> dict:
        """Oturum tutanak imzalarını ve doğrulama hash'ini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            summary = _summarize(_build_rows(repo, sess))
            curr_hash = _compute_session_hash(sess, summary)
            sig_rows = repo.list_signatures(sid)

        signatures = {}
        for r in sig_rows:
            signatures[r["role_key"]] = {
                "role_key": r["role_key"],
                "role_label": SIGNATURE_ROLES.get(r["role_key"], r["role_key"]),
                "signer_name": r["signer_name"],
                "signer_title": r["signer_title"] or "",
                "signature_data": r["signature_data"],
                "record_hash": r["record_hash"],
                "hash_valid": r["record_hash"] == curr_hash,
                "signed_by_name": r["signed_by_name"],
                "signed_at": r["signed_at"],
            }
        return {
            "session": {"id": sess["id"], "name": sess["name"], "status": sess["status"]},
            "record_hash": curr_hash,
            "roles": SIGNATURE_ROLES,
            "signatures": signatures,
        }

    def save_signature(self, sid: int, data: dict, user_id: int) -> dict:
        """Tutanak için PNG dijital imzayı doğrulayıp kaydeder."""
        role_key = str(data.get("role_key") or "").strip()
        if role_key not in SIGNATURE_ROLES:
            raise ValidationError("Geçersiz imza rolü (sorumlu, eczaci veya denetci olmalı)")

        signer_name = str(data.get("signer_name") or "").strip()[:100]
        if not signer_name:
            raise ValidationError("İmzalayan kişinin adı soyadı zorunludur")
        signer_title = str(data.get("signer_title") or "").strip()[:100]
        sig_data = str(data.get("signature_data") or "").strip()
        sig_err = _validate_signature_png(sig_data)
        if sig_err:
            raise ValidationError(sig_err)

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            if sess["status"] == "kapali":
                raise ConflictError("Kapalı oturumda dijital imza eklenemez veya değiştirilemez")
            summary = _summarize(_build_rows(repo, sess))
            curr_hash = _compute_session_hash(sess, summary)
            ts = now_str()
            repo.upsert_signature(
                sid, role_key, signer_name, signer_title or None, sig_data, curr_hash, user_id, ts
            )
            self._audit_cls(conn).record(
                user_id,
                "tutanak_imzalandi",
                f"oturum={sid} rol={role_key} imzalayan={signer_name} kod={curr_hash}",
            )
        return {
            "role_key": role_key,
            "signer_name": signer_name,
            "record_hash": curr_hash,
            "signed_at": ts,
        }

    def delete_signature(self, sid: int, role_key: str, user_id: int) -> str:
        """Tutanaktaki dijital imzayı siler."""
        if role_key not in SIGNATURE_ROLES:
            raise ValidationError("Geçersiz imza rolü")
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            if sess["status"] == "kapali":
                raise ConflictError("Kapalı oturumda dijital imza silinemez")
            repo.delete_signature(sid, role_key)
            self._audit_cls(conn).record(user_id, "tutanak_imzasi_silindi", f"oturum={sid} rol={role_key}")
        return role_key

    def get_expiry_analysis(self, sid: int, only_multi_lot: bool = False) -> dict:
        """SKT yaşlandırma dilimleri, aylık miat takvimi ve FEFO/çoklu LOT raporunu döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_expiry_analysis(repo, sess, only_multi_lot=only_multi_lot)
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "pharmacy": _pharmacy_info(sess),
            },
            **data,
        }

    def export_expiry_analysis_excel(
        self, sid: int, only_multi_lot: bool, user_id: int
    ) -> tuple[BytesIO, str, str]:
        """SKT yaşlandırma, aylık miat takvimi ve FEFO çoklu LOT raporunu XLSX olarak üretir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_expiry_analysis(repo, sess, only_multi_lot=only_multi_lot)
            self._audit_cls(conn).record(
                user_id, "miat_fefo_raporu_indirildi", f"oturum={sid}"
            )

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

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        ts_tag = now().strftime("%Y%m%d_%H%M")
        return (
            buf,
            f"miat_takvimi_fefo_{sid}_{ts_tag}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    def get_operations_report(self, sid: int) -> dict:
        """Sayımcı performansı, saatlik yoğunluk ve eksik katalog raporunu döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_operations_report(repo, sess)
        return {
            "session": {
                "id": sess["id"],
                "name": sess["name"],
                "status": sess["status"],
                "created_at": sess["created_at"],
                "closed_at": sess["closed_at"],
                "pharmacy": _pharmacy_info(sess),
            },
            **data,
        }

    def export_operations_excel(self, sid: int, user_id: int) -> tuple[BytesIO, str, str]:
        """Sayım operasyonu ve veri kalitesi raporunu çok sayfalı XLSX olarak üretir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            sess = self._require_session(repo, sid)
            data = _build_operations_report(repo, sess)
            self._audit_cls(conn).record(
                user_id, "operasyon_raporu_indirildi", f"oturum={sid}"
            )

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

        buf = BytesIO()
        wb.save(buf)
        buf.seek(0)
        ts_tag = now().strftime("%Y%m%d_%H%M")
        return (
            buf,
            f"operasyon_veri_kalitesi_{sid}_{ts_tag}.xlsx",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
