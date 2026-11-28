import base64
import binascii
import csv
from datetime import date
import hashlib
from io import BytesIO, StringIO
import json

from flask import Blueprint, g, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
import gs1
from api_sessions import _can_see
from common import FMT, err, fmt_date_tr, login_required, now, now_str, ok

bp = Blueprint("report", __name__, url_prefix="/api/sessions")

STATUS_LABELS = {"esit": "Eşit", "tolerans": "Tolerans içinde", "eksik": "Eksik",
                 "fazla": "Fazla", "sayilmadi": "Sayılmadı", "stokta_yok": "Stokta yok"}
STATUS_FILL = {"esit": "C6EFCE", "tolerans": "FFF2CC", "eksik": "FFC7CE",
               "fazla": "FFEB9C", "sayilmadi": "F4B084", "stokta_yok": "D9D2E9"}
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
HEADER_FILL = PatternFill("solid", fgColor="1F3864")

_TR = str.maketrans("İIıÇçĞğÖöŞşÜü", "iiiccggoossuu")


def _fold(s):
    return str(s or "").translate(_TR).lower()


def _num(x):
    x = round(float(x), 3)
    return int(x) if x.is_integer() else x


# ---------------------------------------------------------------- hesaplama
def _tolerance(stock_qty):
    return max(config.DIFF_TOLERANCE_QTY, abs(stock_qty) * config.DIFF_TOLERANCE_PCT / 100.0)


def _status(stock_qty, counted, diff):
    if stock_qty is None:
        return "stokta_yok" if counted > 0 else "esit"
    if diff == 0:
        return "esit"
    if counted == 0:
        return "sayilmadi"
    if abs(diff) <= _tolerance(stock_qty):
        return "tolerans"
    return "eksik" if diff < 0 else "fazla"


def _session(conn, sid):
    s = conn.execute(
        "SELECT s.*, i.name AS stock_name, "
        "ph.id AS ph_id, ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
        "ph.pharmacist_name AS pharmacy_pharmacist, ph.phone AS pharmacy_phone, "
        "ph.gln AS pharmacy_gln, ph.address AS pharmacy_address "
        "FROM count_sessions s "
        "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
        "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
        "WHERE s.id = ?",
        (sid,),
    ).fetchone()
    if not s:
        return None, err("Oturum bulunamadı", 404)
    return s, None


def _pharmacy_info(sess):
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


def build_rows(conn, sess):
    sid, imp = sess["id"], sess["stock_import_id"]
    blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
    stock = {r["key"]: r for r in conn.execute(
        "SELECT key, name, qty FROM stock_items WHERE import_id=?", (imp,))} if imp else {}

    if blind:
        counted = {
            r["key"]: r
            for r in conn.execute(
                "SELECT key, "
                "COALESCE(SUM(CASE WHEN count_pass=1 THEN qty ELSE 0 END), 0) AS p1_qty, "
                "COALESCE(SUM(CASE WHEN count_pass=2 THEN qty ELSE 0 END), 0) AS p2_qty, "
                "SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END) AS drugs "
                "FROM count_items WHERE session_id=? AND deleted=0 GROUP BY key",
                (sid,),
            )
        }
        resolutions = {
            r["key"]: r
            for r in conn.execute(
                "SELECT br.key, br.resolved_qty, br.note, br.resolved_at, "
                "COALESCE(u.full_name, u.username, '') AS resolved_by_name "
                "FROM blind_resolutions br LEFT JOIN users u ON u.id = br.resolved_by "
                "WHERE br.session_id=?",
                (sid,),
            )
        }
    else:
        counted = {r["key"]: r for r in conn.execute(
            "SELECT key, SUM(qty) AS qty, SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END) AS drugs "
            "FROM count_items WHERE session_id=? AND deleted=0 GROUP BY key", (sid,))}
        resolutions = {}

    keys = list(set(stock) | set(counted) | set(resolutions))
    prods = {}
    for idx in range(0, len(keys), 500):
        chunk = keys[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT key, name, kind, grp, company, price, reg_type, cold_chain "
            f"FROM products WHERE key IN ({ph})",
            chunk,
        ):
            prods[r["key"]] = r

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
        name = (st["name"] if st and st["name"] else (p["name"] if p and p["name"] else ""))
        kind = "ilac" if (c and c["drugs"]) or (p and p["kind"] == "ilac") else "urun"
        price = round(float(p["price"]), 2) if p and p["price"] is not None else None
        reg_type = (p["reg_type"] if p and p["reg_type"] else "normal")
        cold_chain = bool(p["cold_chain"]) if p else False
        is_special = (reg_type != "normal") or cold_chain
        counted_value = round(cnt * price, 2) if price is not None else None
        diff_value = round(diff * price, 2) if price is not None else None
        rows.append({"key": key, "name": name, "group": (p["grp"] if p else "") or "",
                     "company": (p["company"] if p else "") or "",
                     "kind": kind, "reg_type": reg_type, "cold_chain": cold_chain,
                     "is_special": is_special,
                     "price": price, "stock": stock_qty, "counted": cnt, "diff": diff,
                     "counted_value": counted_value, "diff_value": diff_value,
                     "status": status, "label": STATUS_LABELS[status], **blind_meta})
    return rows


def summarize(rows):
    counts = {k: 0 for k in STATUS_LABELS}
    stock_total = counted_total = 0.0
    stock_products = counted_of_stock = 0
    priced_products = 0
    special_products = special_diff_products = 0
    cold_chain_products = cold_chain_diff_products = 0
    stock_value = counted_value = diff_value = 0.0
    missing_value = surplus_value = 0.0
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
    return {"status_counts": counts, "products": len(rows),
            "stock_products": stock_products, "counted_of_stock": counted_of_stock,
            "counted_pct": pct, "stock_total": round(stock_total, 3),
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
            "surplus_value": round(surplus_value, 2)}


def skt_status(expiry):
    if not expiry:
        return None, "SKT yok"
    days = (date.fromisoformat(expiry) - date.today()).days
    if days < 0:
        return days, "Geçmiş"
    if days <= config.EXPIRY_WARN_DAYS:
        return days, "Yakın"
    return days, "Normal"


def lot_rows(conn, sess):
    return conn.execute(
        "SELECT ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, p.price, ci.lot, ci.expiry, SUM(ci.qty) AS qty "
        "FROM count_items ci LEFT JOIN products p ON p.key = ci.key "
        "LEFT JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
        "WHERE ci.session_id=? AND ci.deleted=0 "
        "AND (ci.kind='ilac' OR ci.expiry IS NOT NULL OR ci.lot IS NOT NULL) "
        "GROUP BY ci.key, ci.lot, ci.expiry "
        "ORDER BY (ci.expiry IS NULL), ci.expiry, name",
        (sess["stock_import_id"], sess["id"])).fetchall()


# ---------------------------------------------------------------- JSON rapor
@bp.get("/<int:sid>/report")
@login_required("admin", "yetkili")
def report(sid):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        rows = build_rows(conn, sess)
        rc_row = conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status='bekliyor' THEN 1 ELSE 0 END), 0) AS pending, "
            "COALESCE(SUM(CASE WHEN status='kontrol_edildi' THEN 1 ELSE 0 END), 0) AS checked "
            "FROM recount_tasks WHERE session_id=?",
            (sid,),
        ).fetchone()
    summary = summarize(rows)

    statuses = [s for s in (request.args.get("status") or "").split(",") if s in STATUS_LABELS]
    kind = request.args.get("kind")
    reg_type = (request.args.get("reg_type") or "").strip()
    cold_chain = (request.args.get("cold_chain") or "").strip()
    special = (request.args.get("special") or "").strip()
    q = _fold(request.args.get("q") or "").strip()
    min_diff_val = request.args.get("min_diff_value", type=float)
    sel = rows
    if statuses:
        sel = [r for r in sel if r["status"] in statuses]
    elif request.args.get("only_diff") in ("1", "true"):
        sel = [r for r in sel if r["status"] in DIFF_STATUSES]
    if kind in ("ilac", "urun"):
        sel = [r for r in sel if r["kind"] == kind]
    if reg_type in REG_LABELS:
        sel = [r for r in sel if r.get("reg_type") == reg_type]
    if cold_chain == "1":
        sel = [r for r in sel if r.get("cold_chain")]
    if special in ("1", "true"):
        sel = [r for r in sel if r.get("is_special")]
    if q:
        sel = [r for r in sel if q in _fold(r["key"]) or q in _fold(r["name"])]
    if min_diff_val is not None and min_diff_val > 0:
        sel = [r for r in sel if r["diff_value"] is not None and abs(r["diff_value"]) >= min_diff_val]

    sort_mode = request.args.get("sort")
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

    limit = min(max(request.args.get("limit", config.REPORT_DEFAULT_LIMIT, type=int), 1),
                config.REPORT_MAX_LIMIT)
    offset = max(request.args.get("offset", 0, type=int), 0)
    return ok(session={"id": sess["id"], "name": sess["name"], "status": sess["status"],
                       "blind_mode": bool(sess["blind_mode"]),
                       "stock_import_id": sess["stock_import_id"],
                       "stock_name": sess["stock_name"], "has_stock": bool(sess["stock_import_id"]),
                       "pharmacy": _pharmacy_info(sess)},
              recount_summary={"total": rc_row["total"], "pending": rc_row["pending"], "checked": rc_row["checked"]},
              tolerance={"qty": config.DIFF_TOLERANCE_QTY, "pct": config.DIFF_TOLERANCE_PCT},
              summary=summary, total=len(sel), rows=sel[offset:offset + limit])


@bp.get("/<int:sid>/report/lots")
@login_required("admin", "yetkili")
def report_lots(sid):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        raw_lots = lot_rows(conn, sess)
    rows = []
    expired_units = near_units = normal_units = no_expiry_units = 0
    expired_value = near_value = normal_value = no_expiry_value = 0.0
    priced_rows = 0
    for r in raw_lots:
        days, label = skt_status(r["expiry"])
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
    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"],
                 "stock_name": sess["stock_name"], "has_stock": bool(sess["stock_import_id"]),
                 "pharmacy": _pharmacy_info(sess)},
        summary={"total_rows": len(rows), "priced_rows": priced_rows,
                 "expired_units": _num(expired_units),
                 "near_units": _num(near_units), "normal_units": _num(normal_units),
                 "no_expiry_units": _num(no_expiry_units),
                 "expired_value": round(expired_value, 2),
                 "near_value": round(near_value, 2),
                 "normal_value": round(normal_value, 2),
                 "no_expiry_value": round(no_expiry_value, 2),
                 "total_risk_value": round(expired_value + near_value, 2)},
        rows=rows,
    )


# ---------------------------------------------------------------- Excel
def _add(ws, values):
    ws.append(values)
    for c in ws[ws.max_row]:
        if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
            c.data_type = "s"          # ürün adı formül sanılmasın


def _header(ws, headers, widths):
    ws.append(headers)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"


def _finish(ws):
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions


def build_workbook(conn, sess, rows, summary):
    wb = Workbook()

    # --- Özet
    ws = wb.active
    ws.title = "Özet"
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 30
    lots = lot_rows(conn, sess)
    expired = near = 0
    for r in lots:
        _, label = skt_status(r["expiry"])
        if label == "Geçmiş":
            expired += r["qty"]
        elif label == "Yakın":
            near += r["qty"]
    info = [
        ("Oturum", sess["name"]),
    ]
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

    # --- Karşılaştırma / Farklılar
    heads = ["Barkod", "Ürün Adı", "Grup", "Tür", "Stok", "Sayılan", "Fark", "Durum",
             "Reçete / Mevzuat", "Soğuk Zincir"]
    widths = [18, 44, 16, 10, 10, 10, 10, 18, 17, 13]

    def fill_sheet(ws, data):
        _header(ws, heads, widths)
        for r in data:
            reg_lbl = REG_LABELS.get(r.get("reg_type") or "normal", r.get("reg_type") or "Normal")
            _add(ws, [r["key"], r["name"], r["group"], "İlaç" if r["kind"] == "ilac" else "Ürün",
                      None if r["stock"] is None else _num(r["stock"]),
                      _num(r["counted"]), _num(r["diff"]), r["label"],
                      reg_lbl, "Evet" if r.get("cold_chain") else "Hayır"])
            ws.cell(ws.max_row, 1).number_format = "@"
            ws.cell(ws.max_row, 8).fill = PatternFill("solid", fgColor=STATUS_FILL[r["status"]])
        _finish(ws)

    by_name = sorted(rows, key=lambda r: (_fold(r["name"] or r["key"]), r["key"]))
    fill_sheet(wb.create_sheet("Karşılaştırma"), by_name)
    diffs = sorted([r for r in rows if r["status"] in DIFF_STATUSES],
                   key=lambda r: -abs(r["diff"]))
    fill_sheet(wb.create_sheet("Farklılar"), diffs)

    # --- İlaç LOT-SKT
    ws = wb.create_sheet("İlaç LOT-SKT")
    _header(ws, ["Barkod", "Ürün Adı", "LOT", "SKT", "Adet", "Kalan Gün", "SKT Durumu"],
            [18, 44, 16, 12, 8, 11, 14])
    skt_fill = {"Geçmiş": "FFC7CE", "Yakın": "FFEB9C"}
    for r in lots:
        days, label = skt_status(r["expiry"])
        _add(ws, [r["key"], r["name"] or "", r["lot"] or "", fmt_date_tr(r["expiry"]),
                  _num(r["qty"]), days, label])
        ws.cell(ws.max_row, 1).number_format = "@"
        if label in skt_fill:
            ws.cell(ws.max_row, 7).fill = PatternFill("solid", fgColor=skt_fill[label])
    _finish(ws)

    # --- Okutmalar
    if config.EXPORT_DETAIL_SHEET:
        ws = wb.create_sheet("Okutmalar")
        _header(ws, ["No", "Zaman", "Kullanıcı", "Barkod", "Ürün Adı", "Tür", "Seri", "LOT",
                     "SKT", "Adet", "Bölge"], [7, 20, 14, 18, 40, 8, 18, 14, 12, 7, 14])
        for r in conn.execute(
                "SELECT ci.id, ci.created_at, u.username, ci.key, COALESCE(si.name, p.name) AS name, "
                "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.area FROM count_items ci "
                "JOIN users u ON u.id = ci.user_id LEFT JOIN products p ON p.key = ci.key "
                "LEFT JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
                "WHERE ci.session_id=? AND ci.deleted=0 ORDER BY ci.id",
                (sess["stock_import_id"], sess["id"])):
            _add(ws, [r["id"], fmt_date_tr(r["created_at"]), r["username"], r["key"], r["name"] or "",
                      "İlaç" if r["kind"] == "ilac" else "Ürün", r["serial"] or "",
                      r["lot"] or "", fmt_date_tr(r["expiry"]), r["qty"], r["area"] or ""])
            ws.cell(ws.max_row, 4).number_format = "@"
        _finish(ws)
    return wb


@bp.get("/<int:sid>/report/export")
@login_required("admin", "yetkili")
def export_report(sid):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        rows = build_rows(conn, sess)
        wb = build_workbook(conn, sess, rows, summarize(rows))
        db.audit(conn, g.user["id"], "rapor_indirildi", f"oturum={sid}")
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf, as_attachment=True,
        download_name=f"sayim_raporu_{sid}_{now():%Y%m%d_%H%M}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _canonical_gs1(r):
    if r["raw"]:
        norm = gs1._normalize(r["raw"])
        if norm.startswith("01"):
            return norm
    parts = [f"01{r['key']}21{r['serial']}"]
    has_exp = False
    exp = r["expiry"] or ""
    if len(exp) == 10 and exp[4] == "-" and exp[7] == "-":
        parts.append(f"{gs1.GS}17{exp[2:4]}{exp[5:7]}{exp[8:10]}")
        has_exp = True
    if r["lot"]:
        parts.append(f"{'' if has_exp else gs1.GS}10{r['lot']}")
    return "".join(parts)


def _csv_safe(v):
    s = str(v or "")
    return ("'" + s) if s[:1] in ("=", "+", "-", "@") else s


@bp.get("/<int:sid>/report/export-its")
@login_required("admin", "yetkili")
def export_its(sid):
    fmt = (request.args.get("format") or "txt").lower()
    if fmt not in ("txt", "csv"):
        return err("Desteklenen biçimler: txt veya csv")

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        rows = conn.execute(
            "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.raw, ci.area, ci.created_at, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (sess["stock_import_id"], sid),
        ).fetchall()
        db.audit(conn, g.user["id"], "its_disa_aktarildi", f"oturum={sid} ({fmt}, {len(rows)} seri)")

    ts_tag = now().strftime("%Y%m%d_%H%M")
    if fmt == "txt":
        payload = "\r\n".join(_canonical_gs1(r) for r in rows)
        buf = BytesIO(payload.encode("utf-8"))
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"its_karekodlar_{sid}_{ts_tag}.txt",
            mimetype="text/plain; charset=utf-8",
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
            _canonical_gs1(r),
            _csv_safe(r["name"]),
            _csv_safe(r["area"]),
            fmt_date_tr(r["created_at"]),
        ])
    buf = BytesIO(sio.getvalue().encode("utf-8-sig"))
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"its_karekodlar_{sid}_{ts_tag}.csv",
        mimetype="text/csv; charset=utf-8",
    )


@bp.get("/<int:sid>/report/export-stock")
@login_required("admin", "yetkili")
def export_stock(sid):
    fmt = (request.args.get("format") or "xlsx").lower()
    if fmt not in ("xlsx", "csv"):
        return err("Desteklenen biçimler: xlsx veya csv")

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        rows = [r for r in build_rows(conn, sess) if r["counted"] > 0]
        rows.sort(key=lambda r: (_fold(r["name"] or r["key"]), r["key"]))
        db.audit(conn, g.user["id"], "stok_sablonu_indirildi", f"oturum={sid} ({fmt}, {len(rows)} ürün)")

    ts_tag = now().strftime("%Y%m%d_%H%M")
    if fmt == "csv":
        sio = StringIO()
        writer = csv.writer(sio, delimiter=";", lineterminator="\r\n")
        writer.writerow(["Barkod", "UrunAdi", "SayilanAdet", "Tur"])
        for r in rows:
            cnt = _num(r["counted"])
            writer.writerow([
                r["key"],
                _csv_safe(r["name"]),
                cnt,
                "İlaç" if r["kind"] == "ilac" else "Ürün",
            ])
        buf = BytesIO(sio.getvalue().encode("utf-8-sig"))
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"eczane_stok_aktarim_{sid}_{ts_tag}.csv",
            mimetype="text/csv; charset=utf-8",
        )

    wb = Workbook()
    ws = wb.active
    ws.title = "Sayım Stok Aktarım"
    _header(ws, ["Barkod", "Ürün Adı", "Sayılan Adet", "Tür"],
            [18, 44, 14, 10])
    for r in rows:
        _add(ws, [r["key"], r["name"], _num(r["counted"]),
                  "İlaç" if r["kind"] == "ilac" else "Ürün"])
        ws.cell(ws.max_row, 1).number_format = "@"
    _finish(ws)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"eczane_stok_aktarim_{sid}_{ts_tag}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ---------------------------------------------------------------- ürün okutma detayı & kontrol listesi
@bp.get("/<int:sid>/report/product/<path:key>")
@login_required("admin", "yetkili")
def report_product_detail(sid, key):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem

        imp = sess["stock_import_id"]
        st = conn.execute(
            "SELECT name, qty FROM stock_items WHERE import_id=? AND key=?",
            (imp, key),
        ).fetchone() if imp else None
        prod = conn.execute(
            "SELECT key, name, kind, grp, company, price, reg_type, cold_chain FROM products WHERE key=?",
            (key,),
        ).fetchone()
        cnt_row = conn.execute(
            "SELECT COALESCE(SUM(qty), 0) AS qty, "
            "COALESCE(SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END), 0) AS drugs "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (sid, key),
        ).fetchone()

        stock_qty = _num(st["qty"]) if st else None
        counted_qty = _num(cnt_row["qty"])
        diff = _num(counted_qty - (stock_qty or 0))
        st_code = _status(float(st["qty"]) if st else None, float(counted_qty), float(diff))
        name = (st["name"] if st and st["name"] else (prod["name"] if prod and prod["name"] else ""))
        kind = "ilac" if (cnt_row["drugs"] > 0 or (prod and prod["kind"] == "ilac")) else "urun"
        price = round(float(prod["price"]), 2) if prod and prod["price"] is not None else None

        by_user_area = [
            dict(r)
            for r in conn.execute(
                "SELECT u.id AS user_id, u.username, u.full_name, "
                "COALESCE(NULLIF(TRIM(ci.area), ''), 'Belirtilmemiş') AS area, "
                "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units, "
                "MAX(ci.created_at) AS last_scan "
                "FROM count_items ci JOIN users u ON u.id = ci.user_id "
                "WHERE ci.session_id=? AND ci.key=? AND ci.deleted=0 "
                "GROUP BY u.id, COALESCE(NULLIF(TRIM(ci.area), ''), 'Belirtilmemiş') "
                "ORDER BY units DESC, scans DESC",
                (sid, key),
            ).fetchall()
        ]

        scans = [
            dict(r)
            for r in conn.execute(
                "SELECT ci.id, ci.user_id, u.username, u.full_name, ci.kind, ci.serial, "
                "ci.lot, ci.expiry, ci.qty, ci.area, ci.created_at "
                "FROM count_items ci JOIN users u ON u.id = ci.user_id "
                "WHERE ci.session_id=? AND ci.key=? AND ci.deleted=0 "
                "ORDER BY ci.id DESC LIMIT 300",
                (sid, key),
            ).fetchall()
        ]

    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"]},
        product={
            "key": key,
            "name": name,
            "kind": kind,
            "reg_type": (prod["reg_type"] if prod and prod["reg_type"] else "normal"),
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
        by_user_area=by_user_area,
        scans=scans,
    )


def _area_hints_map(conn, sid: int) -> dict[str, str]:
    rows = conn.execute(
        "SELECT key, COALESCE(NULLIF(TRIM(area), ''), 'Belirtilmemiş') AS area_lbl, "
        "SUM(qty) AS units "
        "FROM count_items WHERE session_id=? AND deleted=0 "
        "GROUP BY key, COALESCE(NULLIF(TRIM(area), ''), 'Belirtilmemiş') "
        "ORDER BY key, units DESC",
        (sid,),
    ).fetchall()
    grouped: dict[str, list[str]] = {}
    for r in rows:
        grouped.setdefault(r["key"], []).append(f"{r['area_lbl']} ({r['units']})")
    return {k: ", ".join(v[:4]) for k, v in grouped.items()}


def _list_recount_tasks(conn, sess, user):
    sid = sess["id"]
    imp = sess["stock_import_id"]
    show_stock = user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER
    rows = conn.execute(
        "SELECT rt.id, rt.key, rt.expected_stock, rt.snapshot_counted, rt.hint_areas, "
        "rt.note, rt.status, rt.checked_qty, rt.checked_note, rt.checked_at, rt.created_at, "
        "u.username AS checked_by_username, u.full_name AS checked_by_full_name, "
        "COALESCE(NULLIF(si.name, ''), p.name) AS name, COALESCE(p.kind, 'urun') AS kind, "
        "COALESCE((SELECT SUM(ci.qty) FROM count_items ci "
        "          WHERE ci.session_id = rt.session_id AND ci.key = rt.key AND ci.deleted = 0), 0) AS live_counted "
        "FROM recount_tasks rt "
        "LEFT JOIN products p ON p.key = rt.key "
        "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = rt.key "
        "LEFT JOIN users u ON u.id = rt.checked_by "
        "WHERE rt.session_id = ? "
        "ORDER BY (rt.status = 'kontrol_edildi'), rt.id DESC",
        (imp, sid),
    ).fetchall()

    tasks = []
    pending_cnt = 0
    checked_cnt = 0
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
        "summary": {
            "total": len(tasks),
            "pending": pending_cnt,
            "checked": checked_cnt,
        },
        "tasks": tasks,
    }


@bp.get("/<int:sid>/recount-tasks")
@login_required()
def get_recount_tasks(sid):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem or not _can_see(conn, sid, g.user, status=sess["status"]):
            return err("Oturum bulunamadı", 404)
        data = _list_recount_tasks(conn, sess, g.user)
    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"]},
        **data,
    )


@bp.post("/<int:sid>/recount-tasks")
@login_required("admin", "yetkili")
def create_recount_tasks(sid):
    d = request.get_json(silent=True) or {}
    req_keys = d.get("keys")
    req_statuses = d.get("statuses")
    note = str(d.get("note") or "").strip()[:200]
    reset_checked = bool(d.get("reset_checked"))

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        if sess["status"] == "kapali":
            return err("Kapalı oturumda kontrol listesi oluşturulamaz", 409)

        all_rows = build_rows(conn, sess)
        row_map = {r["key"]: r for r in all_rows}
        hints_map = _area_hints_map(conn, sid)

        if isinstance(req_keys, list) and req_keys:
            selected = []
            for raw_k in req_keys:
                k = str(raw_k or "").strip()
                if not k:
                    continue
                if k in row_map:
                    selected.append(row_map[k])
                else:
                    selected.append({"key": k, "stock": None, "counted": 0})
            reset_checked = True
        else:
            if isinstance(req_statuses, list) and req_statuses:
                allowed = [s for s in req_statuses if s in DIFF_STATUSES]
                if not allowed:
                    return err("Geçerli en az bir fark durumu seçmelisiniz")
            else:
                allowed = list(DIFF_STATUSES)
            selected = [r for r in all_rows if r["status"] in allowed]

        if not selected:
            return err("Kontrol listesine eklenecek farklı ürün bulunamadı")

        to_upsert = [
            (
                sid,
                r["key"],
                int(round(r["stock"])) if r.get("stock") is not None else None,
                int(round(r.get("counted") or 0)),
                hints_map.get(r["key"], ""),
                note,
                g.user["id"],
            )
            for r in selected
        ]

        if reset_checked:
            conn.executemany(
                "INSERT INTO recount_tasks(session_id, key, expected_stock, snapshot_counted, "
                "hint_areas, note, status, created_by) VALUES (?,?,?,?,?,?,'bekliyor',?) "
                "ON CONFLICT(session_id, key) DO UPDATE SET "
                "expected_stock = excluded.expected_stock, "
                "snapshot_counted = excluded.snapshot_counted, "
                "hint_areas = excluded.hint_areas, "
                "note = COALESCE(NULLIF(excluded.note, ''), recount_tasks.note), "
                "status = 'bekliyor', checked_qty = NULL, checked_note = NULL, "
                "checked_by = NULL, checked_at = NULL",
                to_upsert,
            )
        else:
            conn.executemany(
                "INSERT INTO recount_tasks(session_id, key, expected_stock, snapshot_counted, "
                "hint_areas, note, status, created_by) VALUES (?,?,?,?,?,?,'bekliyor',?) "
                "ON CONFLICT(session_id, key) DO UPDATE SET "
                "expected_stock = excluded.expected_stock, "
                "snapshot_counted = excluded.snapshot_counted, "
                "hint_areas = excluded.hint_areas, "
                "note = COALESCE(NULLIF(excluded.note, ''), recount_tasks.note)",
                to_upsert,
            )

        db.audit(
            conn,
            g.user["id"],
            "kontrol_listesi_olusturuldu",
            f"oturum={sid} urun={len(to_upsert)}",
        )
        data = _list_recount_tasks(conn, sess, g.user)
    return ok(added_or_updated=len(to_upsert), **data), 201


@bp.patch("/<int:sid>/recount-tasks/<int:tid>")
@login_required()
def update_recount_task(sid, tid):
    d = request.get_json(silent=True) or {}
    status = d.get("status", "kontrol_edildi")
    if status not in ("bekliyor", "kontrol_edildi"):
        return err("Geçersiz kontrol durumu")

    raw_cqty = d.get("checked_qty")
    if raw_cqty in (None, ""):
        checked_qty = None
    elif isinstance(raw_cqty, bool):
        return err("Kontrol adedi tam sayı olmalıdır")
    else:
        try:
            checked_qty = int(raw_cqty)
        except (TypeError, ValueError):
            return err("Kontrol adedi tam sayı olmalıdır")
        if checked_qty < 0 or checked_qty > 100_000:
            return err("Kontrol adedi 0-100000 arasında olmalıdır")

    checked_note = str(d.get("checked_note") or "").strip()[:240]

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem or not _can_see(conn, sid, g.user, status=sess["status"]):
            return err("Oturum bulunamadı", 404)
        if sess["status"] == "kapali":
            return err("Kapalı oturumda kontrol listesi değiştirilemez", 409)
        if g.user["role"] == "sayimci" and sess["status"] != "acik":
            return err("Oturum kilitli; değişiklik yapılamaz", 409)

        task = conn.execute(
            "SELECT * FROM recount_tasks WHERE id=? AND session_id=?", (tid, sid)
        ).fetchone()
        if not task:
            return err("Kontrol görevi bulunamadı", 404)

        if status == "kontrol_edildi":
            conn.execute(
                "UPDATE recount_tasks SET status='kontrol_edildi', checked_qty=?, checked_note=?, "
                "checked_by=?, checked_at=? WHERE id=?",
                (checked_qty, checked_note or None, g.user["id"], now_str(), tid),
            )
        else:
            conn.execute(
                "UPDATE recount_tasks SET status='bekliyor', checked_qty=NULL, checked_note=NULL, "
                "checked_by=NULL, checked_at=NULL WHERE id=?",
                (tid,),
            )

        db.audit(
            conn,
            g.user["id"],
            "kontrol_gorevi_guncellendi",
            f"oturum={sid} #{tid} {task['key']} durum={status}",
        )
        data = _list_recount_tasks(conn, sess, g.user)
    return ok(**data)


@bp.delete("/<int:sid>/recount-tasks")
@login_required("admin", "yetkili")
def clear_recount_tasks(sid):
    only_checked = request.args.get("only_checked") in ("1", "true")
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        if sess["status"] == "kapali":
            return err("Kapalı oturumda kontrol listesi silinemez", 409)
        if only_checked:
            cur = conn.execute(
                "DELETE FROM recount_tasks WHERE session_id=? AND status='kontrol_edildi'",
                (sid,),
            )
        else:
            cur = conn.execute("DELETE FROM recount_tasks WHERE session_id=?", (sid,))
        db.audit(
            conn,
            g.user["id"],
            "kontrol_listesi_temizlendi",
            f"oturum={sid} silinen={cur.rowcount}",
        )
        data = _list_recount_tasks(conn, sess, g.user)
    return ok(deleted=cur.rowcount, **data)


# ---------------------------------------------------------------- imha & iade aksiyon listesi (Adım 3)
def _build_expiry_actions(conn, sess, days_threshold: int):
    from datetime import timedelta

    sid = sess["id"]
    imp = sess["stock_import_id"]
    today = date.today()
    today_iso = today.isoformat()
    limit_iso = (today + timedelta(days=days_threshold)).isoformat()

    item_rows = conn.execute(
        "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.qty, ci.raw, ci.area, "
        "COALESCE(NULLIF(si.name, ''), p.name) AS name, "
        "p.company, p.price, p.reg_type, p.cold_chain "
        "FROM count_items ci "
        "LEFT JOIN products p ON p.key = ci.key "
        "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
        "WHERE ci.session_id = ? AND ci.deleted = 0 "
        "AND ci.expiry IS NOT NULL AND ci.expiry <= ? "
        "ORDER BY ci.expiry, p.company, name",
        (imp, sid, limit_iso),
    ).fetchall()

    companies: dict[str, dict] = {}
    expired_serials: list[str] = []
    near_serials: list[str] = []
    expired_units = near_units = 0
    expired_value = near_value = 0.0
    flat_items: list[dict] = []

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
                expired_serials.append(_canonical_gs1(r))
        else:
            near_units += qty
            near_value += line_val
            if r["serial"]:
                near_serials.append(_canonical_gs1(r))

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
        "serials": {
            "expired": expired_serials,
            "near": near_serials,
        },
    }


@bp.get("/<int:sid>/report/expiry-actions")
@login_required("admin", "yetkili")
def report_expiry_actions(sid):
    days = request.args.get("days", config.EXPIRY_WARN_DAYS, type=int)
    days = min(max(days or config.EXPIRY_WARN_DAYS, 1), 3650)
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        data = _build_expiry_actions(conn, sess, days)
    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"],
                 "pharmacy": _pharmacy_info(sess)},
        **data,
    )


@bp.get("/<int:sid>/report/export-expiry-actions")
@login_required("admin", "yetkili")
def export_expiry_actions(sid):
    days = request.args.get("days", config.EXPIRY_WARN_DAYS, type=int)
    days = min(max(days or config.EXPIRY_WARN_DAYS, 1), 3650)
    fmt = (request.args.get("format") or "xlsx").lower()
    bucket = (request.args.get("bucket") or "all").lower()
    if fmt not in ("xlsx", "txt"):
        return err("Desteklenen biçimler: xlsx veya txt")
    if bucket not in ("all", "expired", "near"):
        return err("Geçersiz grup seçimi (all, expired veya near olmalı)")

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        data = _build_expiry_actions(conn, sess, days)
        db.audit(conn, g.user["id"], "miat_aksiyon_indirildi", f"oturum={sid} gun={days} ({fmt})")

    ts_tag = now().strftime("%Y%m%d_%H%M")
    if fmt == "txt":
        codes = []
        if bucket in ("all", "expired"):
            codes.extend(data["serials"]["expired"])
        if bucket in ("all", "near"):
            codes.extend(data["serials"]["near"])
        buf = BytesIO("\r\n".join(codes).encode("utf-8"))
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"its_miat_karekodlar_{sid}_{bucket}_{ts_tag}.txt",
            mimetype="text/plain; charset=utf-8",
        )

    wb = Workbook()
    ws_comp = wb.active
    ws_comp.title = "Firma Bazlı Özet"
    _header(
        ws_comp,
        ["Firma / Ruhsat Sahibi", "Kalem Sayısı", "İmha Adedi (SKT Geçmiş)",
         f"İade Adedi (≤{days} Gün)", "Toplam Riskli Adet"],
        [34, 14, 22, 22, 18],
    )
    for c in data["by_company"]:
        _add(ws_comp, [
            c["company"], c["item_count"], c["expired_units"],
            c["near_units"], c["total_units"],
        ])
    _finish(ws_comp)

    cols_h = ["Aksiyon", "Firma", "Barkod", "Ürün Adı", "LOT", "SKT", "Kalan Gün",
              "Adet", "Raf / Bölge", "Reçete / Soğuk Zincir"]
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
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"imha_ve_iade_listesi_{sid}_{ts_tag}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


# ---------------------------------------------------------------- dönemsel sayım karşılaştırması / trend (Adım 3)
@bp.get("/<int:sid>/report/trend")
@login_required("admin", "yetkili")
def report_trend(sid):
    req_prev_id = request.args.get("prev_session_id", type=int)
    with db.get_conn() as conn:
        curr_sess, problem = _session(conn, sid)
        if problem:
            return problem

        if curr_sess["ph_id"]:
            cand_rows = conn.execute(
                "SELECT s.id, s.name, s.status, s.created_at, s.closed_at, i.name AS stock_name, "
                "(SELECT COALESCE(SUM(qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
                "FROM count_sessions s LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
                "WHERE s.pharmacy_id = ? AND s.id <> ? "
                "ORDER BY (s.id < ?) DESC, s.id DESC",
                (curr_sess["ph_id"], sid, sid),
            ).fetchall()
        else:
            cand_rows = conn.execute(
                "SELECT s.id, s.name, s.status, s.created_at, s.closed_at, i.name AS stock_name, "
                "(SELECT COALESCE(SUM(qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
                "FROM count_sessions s LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
                "WHERE s.id <> ? ORDER BY (s.id < ?) DESC, s.id DESC",
                (sid, sid),
            ).fetchall()

        candidates = [dict(r) for r in cand_rows]
        if not candidates:
            return ok(
                session={"id": curr_sess["id"], "name": curr_sess["name"]},
                previous_candidates=[],
                previous_session=None,
                kpis=None,
                chronic_missing=[],
                changes=[],
            )

        chosen_prev_id = req_prev_id if any(c["id"] == req_prev_id for c in candidates) else candidates[0]["id"]
        prev_sess, prev_prob = _session(conn, chosen_prev_id)
        if prev_prob:
            return prev_prob

        curr_rows = build_rows(conn, curr_sess)
        prev_rows = build_rows(conn, prev_sess)

    curr_sum = summarize(curr_rows)
    prev_sum = summarize(prev_rows)
    curr_map = {r["key"]: r for r in curr_rows}
    prev_map = {r["key"]: r for r in prev_rows}

    all_keys = set(curr_map) | set(prev_map)
    chronic_missing = []
    changes = []

    for key in all_keys:
        cr = curr_map.get(key)
        pr = prev_map.get(key)
        c_cnt = cr["counted"] if cr else 0.0
        p_cnt = pr["counted"] if pr else 0.0
        delta_qty = round(c_cnt - p_cnt, 3)
        price = (cr["price"] if cr and cr["price"] is not None else (pr["price"] if pr else None))
        delta_val = round(delta_qty * price, 2) if price is not None else None
        name = (cr["name"] if cr and cr["name"] else (pr["name"] if pr else ""))
        reg_type = (cr["reg_type"] if cr else (pr["reg_type"] if pr else "normal"))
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

    return ok(
        session={"id": curr_sess["id"], "name": curr_sess["name"], "created_at": curr_sess["created_at"]},
        previous_candidates=candidates,
        previous_session={
            "id": prev_sess["id"],
            "name": prev_sess["name"],
            "status": prev_sess["status"],
            "created_at": prev_sess["created_at"],
            "closed_at": prev_sess["closed_at"],
        },
        kpis={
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
        chronic_missing=chronic_missing[:100],
        changes=changes[:200],
    )


# ---------------------------------------------------------------- çift kör sayım mutabakatı (Adım 4)
@bp.get("/<int:sid>/blind-comparison")
@login_required("admin", "yetkili")
def blind_comparison(sid):
    only_conflict = request.args.get("only_conflict") in ("1", "true")
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        rows = build_rows(conn, sess)
        res_meta = {
            r["key"]: {
                "note": r["note"] or "",
                "resolved_at": r["resolved_at"] or "",
                "resolved_by": r["resolved_by_name"] or "",
            }
            for r in conn.execute(
                "SELECT br.key, br.note, br.resolved_at, COALESCE(u.full_name, u.username, '') AS resolved_by_name "
                "FROM blind_resolutions br LEFT JOIN users u ON u.id = br.resolved_by "
                "WHERE br.session_id=?",
                (sid,),
            )
        }
        pass_users = {}
        for r in conn.execute(
            "SELECT ci.key, ci.count_pass, GROUP_CONCAT(DISTINCT u.username) AS users "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.deleted=0 GROUP BY ci.key, ci.count_pass",
            (sid,),
        ):
            pass_users.setdefault(r["key"], {})[r["count_pass"]] = r["users"] or ""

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

    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"],
                 "blind_mode": bool(sess["blind_mode"])},
        summary={
            "total": len(rows),
            "matched": matched,
            "conflicts": conflicts,
            "resolved": resolved,
        },
        items=items,
    )


@bp.post("/<int:sid>/blind-resolve")
@login_required("admin", "yetkili")
def blind_resolve(sid):
    d = request.get_json(silent=True) or {}
    key = str(d.get("key") or "").strip()
    if not key:
        return err("Ürün barkodu gerekli")

    clear_flag = bool(d.get("clear"))
    raw_qty = d.get("resolved_qty")
    note = str(d.get("note") or "").strip()[:200]

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        if sess["status"] == "kapali" and g.user["role"] != "admin":
            return err("Kapalı oturumda hakem onayı yalnızca yönetici tarafından değiştirilebilir", 403)

        if clear_flag:
            conn.execute("DELETE FROM blind_resolutions WHERE session_id=? AND key=?", (sid, key))
            db.audit(conn, g.user["id"], "cift_kor_onay_kaldirildi", f"oturum={sid} {key}")
            return ok(cleared=True, key=key)

        if isinstance(raw_qty, bool) or raw_qty in (None, ""):
            return err("Onaylanan nihai adet girilmelidir")
        try:
            qty = int(raw_qty)
        except (TypeError, ValueError):
            return err("Onaylanan adet tam sayı olmalıdır")
        if qty < 0 or qty > 100_000:
            return err("Onaylanan adet 0-100000 arasında olmalıdır")

        ts = now_str()
        conn.execute(
            "INSERT INTO blind_resolutions(session_id, key, resolved_qty, note, resolved_by, resolved_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(session_id, key) DO UPDATE SET "
            "resolved_qty=excluded.resolved_qty, note=excluded.note, "
            "resolved_by=excluded.resolved_by, resolved_at=excluded.resolved_at",
            (sid, key, qty, note or None, g.user["id"], ts),
        )
        db.audit(conn, g.user["id"], "cift_kor_hakem_onayi", f"oturum={sid} {key} nihai={qty}")
    return ok(key=key, resolved_qty=qty, resolved_at=ts)


# ---------------------------------------------------------------- dijital imzalı resmi tutanak (Adım 4)
SIGNATURE_ROLES = {
    "sorumlu": "Sayım Sorumlusu",
    "eczaci": "Eczacı / Mesul Müdür",
    "denetci": "Kontrol / Onay",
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


@bp.get("/<int:sid>/signatures")
@login_required("admin", "yetkili")
def get_signatures(sid):
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        summary = summarize(build_rows(conn, sess))
        curr_hash = _compute_session_hash(sess, summary)
        sig_rows = conn.execute(
            "SELECT ss.*, COALESCE(u.full_name, u.username, '') AS signed_by_name "
            "FROM session_signatures ss LEFT JOIN users u ON u.id = ss.signed_by "
            "WHERE ss.session_id=? ORDER BY ss.role_key",
            (sid,),
        ).fetchall()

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

    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"]},
        record_hash=curr_hash,
        roles=SIGNATURE_ROLES,
        signatures=signatures,
    )


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PNG_DATA_PREFIX = "data:image/png;base64,"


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


@bp.post("/<int:sid>/signatures")
@login_required("admin", "yetkili")
def save_signature(sid):
    d = request.get_json(silent=True) or {}
    role_key = str(d.get("role_key") or "").strip()
    if role_key not in SIGNATURE_ROLES:
        return err("Geçersiz imza rolü (sorumlu, eczaci veya denetci olmalı)")

    signer_name = str(d.get("signer_name") or "").strip()[:100]
    if not signer_name:
        return err("İmzalayan kişinin adı soyadı zorunludur")
    signer_title = str(d.get("signer_title") or "").strip()[:100]
    sig_data = str(d.get("signature_data") or "").strip()
    sig_err = _validate_signature_png(sig_data)
    if sig_err:
        return err(sig_err)

    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        if sess["status"] == "kapali":
            return err("Kapalı oturumda dijital imza eklenemez veya değiştirilemez", 409)
        summary = summarize(build_rows(conn, sess))
        curr_hash = _compute_session_hash(sess, summary)
        ts = now_str()
        conn.execute(
            "INSERT INTO session_signatures(session_id, role_key, signer_name, signer_title, "
            "signature_data, record_hash, signed_by, signed_at) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(session_id, role_key) DO UPDATE SET "
            "signer_name=excluded.signer_name, signer_title=excluded.signer_title, "
            "signature_data=excluded.signature_data, record_hash=excluded.record_hash, "
            "signed_by=excluded.signed_by, signed_at=excluded.signed_at",
            (sid, role_key, signer_name, signer_title or None, sig_data, curr_hash, g.user["id"], ts),
        )
        db.audit(
            conn,
            g.user["id"],
            "tutanak_imzalandi",
            f"oturum={sid} rol={role_key} imzalayan={signer_name} kod={curr_hash}",
        )
    return ok(role_key=role_key, signer_name=signer_name, record_hash=curr_hash, signed_at=ts), 201


@bp.delete("/<int:sid>/signatures/<role_key>")
@login_required("admin", "yetkili")
def delete_signature(sid, role_key):
    if role_key not in SIGNATURE_ROLES:
        return err("Geçersiz imza rolü")
    with db.get_conn() as conn:
        sess, problem = _session(conn, sid)
        if problem:
            return problem
        if sess["status"] == "kapali":
            return err("Kapalı oturumda dijital imza silinemez", 409)
        conn.execute("DELETE FROM session_signatures WHERE session_id=? AND role_key=?", (sid, role_key))
        db.audit(conn, g.user["id"], "tutanak_imzasi_silindi", f"oturum={sid} rol={role_key}")
    return ok(deleted=role_key)