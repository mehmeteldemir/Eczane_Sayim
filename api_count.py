import csv
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
import math
import os
import re
import sqlite3
from datetime import date, datetime, timedelta

from flask import Blueprint, g, jsonify, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
import events
import gs1
from api_sessions import _can_see, _zones_of
from common import FMT, err, fmt_date_tr, login_required, now, now_str, ok

bp = Blueprint("count", __name__, url_prefix="/api/sessions")

EXCEL_ALLOWED_EXT = (".xlsx", ".xlsm", ".csv")
MAX_EXCEL_SCAN_ROWS = 50_000
MAX_EXCEL_QTY = 100_000
_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_HEADER_A = frozenset({
    "barkod", "barkod no", "barkodu", "karekod", "karekod barkod",
    "barkod karekod", "barkod veya karekod", "karekod veya barkod",
    "datamatrix", "data matrix", "its karekod", "gtin", "ean",
    "kod", "urun kodu", "stok kodu", "veri", "veriler", "okutma",
})
_HEADER_B = frozenset({
    "adet", "miktar", "miktari", "sayim", "sayilan", "sayi",
    "stok", "stok miktari", "kutu", "qty", "quantity",
})


# ---------------------------------------------------------------- yardımcılar
def _load(conn, sid, need_open=False):
    """(oturum, hata_cevabı) döner."""
    sess = conn.execute("SELECT * FROM count_sessions WHERE id=?", (sid,)).fetchone()
    if not sess or not _can_see(conn, sid, g.user):
        return None, err("Oturum bulunamadı", 404)
    if need_open and sess["status"] != "acik":
        durum = {"kilitli": "kilitli", "kapali": "kapalı"}.get(sess["status"], sess["status"])
        return None, err(f"Oturum {durum}; okutma yapılamaz", 409)
    if need_open and not sess["pharmacy_id"]:
        return None, err("Bu oturuma eczane bağlı değil; sayıma başlamadan önce oturuma bir eczane seçin", 409)
    return sess, None


def _parse_qty(v):
    if v in (None, ""):
        return 1
    if isinstance(v, bool):
        raise ValueError("Miktar tam sayı olmalı")
    if isinstance(v, float):
        if not v.is_integer():
            raise ValueError("Miktar tam sayı olmalı")
        q = int(v)
    elif isinstance(v, int):
        q = v
    elif isinstance(v, str):
        s = v.strip()
        if not re.fullmatch(r"[+-]?\d+", s):
            raise ValueError("Miktar tam sayı olmalı")
        q = int(s)
    else:
        raise ValueError("Miktar tam sayı olmalı")
    if q < 0:
        raise ValueError("Miktar negatif olamaz")
    if q < 1 or q > config.MAX_QTY_PER_SCAN:
        raise ValueError(f"Miktar 1-{config.MAX_QTY_PER_SCAN} arasında tam sayı olmalı")
    return q


def _resolve(conn, key):
    """Alternatif barkodu ana anahtara çevirir. (ana_anahtar, ürün_satırı|None)."""
    p = conn.execute(
        "SELECT key, name, kind, reg_type, cold_chain FROM products WHERE key=?", (key,)
    ).fetchone()
    if p:
        return p["key"], p
    a = conn.execute("SELECT key FROM product_barcodes WHERE barcode=?", (key,)).fetchone()
    if a:
        p = conn.execute(
            "SELECT key, name, kind, reg_type, cold_chain FROM products WHERE key=?",
            (a["key"],),
        ).fetchone()
        return a["key"], p
    return key, None


def _area(conn, sid, uid):
    r = conn.execute("SELECT area FROM session_users WHERE session_id=? AND user_id=?",
                     (sid, uid)).fetchone()
    return (r["area"] or "") if r else ""


def _resolve_pass(conn, sess, user, req_pass=None) -> int:
    if not sess["blind_mode"]:
        return 1
    su = conn.execute(
        "SELECT count_pass FROM session_users WHERE session_id=? AND user_id=?",
        (sess["id"], user["id"]),
    ).fetchone()
    assigned = int(su["count_pass"] or 1) if su else None
    if user["role"] == "sayimci" and assigned in (1, 2):
        return assigned
    if req_pass in (1, 2, "1", "2"):
        return int(req_pass)
    return assigned if assigned in (1, 2) else 1


def _item_dict(r):
    keys = r.keys()
    return {"id": r["id"], "key": r["key"], "kind": r["kind"], "serial": r["serial"],
            "lot": r["lot"], "expiry": r["expiry"], "qty": r["qty"],
            "count_pass": r["count_pass"] if "count_pass" in keys else 1,
            "created_at": r["created_at"]}


def _parse_ts(v):
    """İstemci zaman damgası (çevrimdışı okuma). Geçersizse veya gelecekteyse şimdi."""
    try:
        t = datetime.strptime(str(v), FMT)
    except (TypeError, ValueError):
        return now_str()
    return min(t, now()).strftime(FMT)


def register_scan(conn, sess, user, raw, qty, client_uuid, area, created_at=None,
                  *, allow_drug_barcode=False, include_totals=True, count_pass=1):
    sid = sess["id"]
    blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
    c_pass = int(count_pass) if blind and int(count_pass or 1) in (1, 2) else 1

    def fail(status, msg, sound="error", **extra):
        return {"ok": False, "status": status, "message": msg, "sound": sound, **extra}

    def synced(prev):
        return {"ok": True, "status": "synced_before", "sound": "ok",
                "message": "Bu okuma daha önce kaydedilmiş", "item": _item_dict(prev)}

    if client_uuid:
        prev = conn.execute("SELECT * FROM count_items WHERE session_id=? AND client_uuid=?",
                            (sid, client_uuid)).fetchone()
        if prev:
            return synced(prev)

    res = gs1.parse_scan(raw or "")
    if not res.ok:
        return fail("rejected", res.error or "Barkod okunamadı")

    key, prod = _resolve(conn, res.key)
    warnings = list(res.warnings)
    kind = res.kind

    # SKT
    if res.expiry:
        today = date.today()
        if res.expiry < today.isoformat():
            if config.EXPIRED_POLICY == "reddet":
                return fail("rejected", f"SKT geçmiş ({fmt_date_tr(res.expiry)})", expiry=res.expiry)
            warnings.append(f"SKT GEÇMİŞ ({fmt_date_tr(res.expiry)})")
        elif res.expiry <= (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat():
            warnings.append(f"SKT yakın ({fmt_date_tr(res.expiry)})")

    # İlaç olduğu bilinen ürün düz barkodla sayılamaz (Excel toplu aktarımında izin verilebilir)
    if kind == "urun" and prod and prod["kind"] == "ilac" \
            and config.REQUIRE_DATAMATRIX_FOR_DRUGS and not allow_drug_barcode:
        return fail("rejected", "Bu ürün ilaç: karekodu (DataMatrix) okutun",
                    name=prod["name"] or "")

    qty = 1 if kind == "ilac" else qty

    stock = None
    if sess["stock_import_id"]:
        stock = conn.execute("SELECT name, qty FROM stock_items WHERE import_id=? AND key=?",
                             (sess["stock_import_id"], key)).fetchone()
        if not stock and not (blind and user["role"] == "sayimci"):
            warnings.append("Bu ürün stok listesinde yok")
    name = (stock["name"] if stock and stock["name"]
            else (prod["name"] if prod and prod["name"] else ""))

    try:
        cur = conn.execute(
            "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
            "qty, raw, area, count_pass, client_uuid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, user["id"], key, kind, res.serial, res.lot, res.expiry, qty,
             (raw or "")[:200], area or None, c_pass, client_uuid, created_at or now_str()))
    except sqlite3.IntegrityError as e:
        if "client_uuid" in str(e) and client_uuid:
            prev = conn.execute("SELECT * FROM count_items WHERE session_id=? AND client_uuid=?",
                                (sid, client_uuid)).fetchone()
            if prev:
                return synced(prev)
        if res.serial is not None:
            dup = conn.execute(
                "SELECT ci.created_at, u.username FROM count_items ci "
                "JOIN users u ON u.id = ci.user_id "
                "WHERE ci.session_id=? AND ci.count_pass=? AND ci.key=? AND ci.serial=? AND ci.deleted=0",
                (sid, c_pass, key, res.serial)).fetchone()
            if dup:
                who = "" if (blind and user["role"] == "sayimci" and dup["username"] != user["username"]) else f" ({dup['username']}, {dup['created_at']})"
                return fail("duplicate", f"Bu seri daha önce okutulmuş{who}",
                            name=name, serial=res.serial)
        raise

    item_id = cur.lastrowid
    if area:
        conn.execute(
            "UPDATE session_zones SET status='sayiliyor' "
            "WHERE session_id=? AND name=? AND status='bekliyor'",
            (sid, area),
        )
    if prod is None:
        conn.execute("INSERT OR IGNORE INTO products(key, kind) VALUES (?,?)", (key, kind))
    elif kind == "ilac" and prod["kind"] != "ilac":
        conn.execute("UPDATE products SET kind='ilac' WHERE key=?", (key,))

    counted = {}
    if include_totals:
        if blind:
            t = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN count_pass=? THEN qty ELSE 0 END),0) AS pass_total, "
                "COALESCE(SUM(CASE WHEN user_id=? AND count_pass=? THEN qty ELSE 0 END),0) AS mine "
                "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
                (c_pass, user["id"], c_pass, sid, key)).fetchone()
            if user["role"] == "sayimci":
                counted = {"mine": t["mine"], "count_pass": c_pass}
            else:
                counted = {"product_total": t["pass_total"], "mine": t["mine"], "count_pass": c_pass}
                if stock:
                    counted["stock_qty"] = stock["qty"]
        else:
            t = conn.execute(
                "SELECT COALESCE(SUM(qty),0) AS total, "
                "COALESCE(SUM(CASE WHEN user_id=? THEN qty ELSE 0 END),0) AS mine "
                "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
                (user["id"], sid, key)).fetchone()
            counted = {"product_total": t["total"], "mine": t["mine"]}
            if stock and (user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER):
                counted["stock_qty"] = stock["qty"]

    reg_type = (prod["reg_type"] if prod and prod["reg_type"] else "normal")
    cold_chain = bool(prod["cold_chain"]) if prod else False

    return {"ok": True, "status": "saved", "sound": "warn" if warnings else "ok",
            "message": "Kaydedildi", "name": name, "warnings": warnings, "counted": counted,
            "reg_type": reg_type, "cold_chain": cold_chain, "count_pass": c_pass,
            "item": {"id": item_id, "key": key, "kind": kind, "serial": res.serial,
                     "lot": res.lot, "expiry": res.expiry, "qty": qty, "count_pass": c_pass,
                     "reg_type": reg_type, "cold_chain": cold_chain}}


def _modify_guard(sess, item, user):
    """Silme/düzeltme yetkisi. Uygunsa None, değilse hata cevabı."""
    if sess["status"] == "kapali":
        return err("Oturum kapalı", 409)
    if user["role"] == "sayimci":
        if sess["status"] != "acik":
            return err("Oturum kilitli", 409)
        if item["user_id"] != user["id"]:
            return err("Yalnızca kendi okumanızı değiştirebilirsiniz", 403)
        age = now() - datetime.strptime(item["created_at"], FMT)
        if age > timedelta(minutes=config.UNDO_WINDOW_MINUTES):
            return err(f"{config.UNDO_WINDOW_MINUTES} dakikadan eski okumayı yetkili düzeltebilir", 403)
    return None


def _delete_item(conn, sess, item, user):
    conn.execute("UPDATE count_items SET deleted=1 WHERE id=?", (item["id"],))
    db.audit(conn, user["id"], "okutma_silindi",
             f"oturum={sess['id']} #{item['id']} {item['key']} seri={item['serial']}")


# ---------------------------------------------------------------- okutma
@bp.post("/<int:sid>/scan")
@login_required()
def scan(sid):
    d = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid, need_open=True)
        if problem:
            return problem
        try:
            qty = _parse_qty(d.get("qty"))
        except ValueError as e:
            return err(str(e))
        cu = (str(d["client_uuid"])[:64] if d.get("client_uuid") else None)
        area = _area(conn, sid, g.user["id"]) or str(d.get("area") or "")[:40]
        c_pass = _resolve_pass(conn, sess, g.user, d.get("count_pass"))
        result = register_scan(conn, sess, g.user, d.get("raw"), qty, cu, area, count_pass=c_pass)
    if result.get("ok") and result.get("status") == "saved":
        events.publish("scan", session_id=sid, item_id=result["item"]["id"])
    return jsonify(result)


@bp.post("/<int:sid>/scan-batch")
@login_required()
def scan_batch(sid):
    d = request.get_json(silent=True) or {}
    items = d.get("items")
    if not isinstance(items, list) or not items:
        return err("items listesi gerekli")
    if len(items) > config.MAX_BATCH_SIZE:
        return err(f"Tek seferde en fazla {config.MAX_BATCH_SIZE} okuma gönderilebilir")

    with db.get_conn() as conn:
        sess, problem = _load(conn, sid, need_open=True)
        if problem:
            return problem
        area = _area(conn, sid, g.user["id"])
        default_pass = _resolve_pass(conn, sess, g.user, d.get("count_pass"))
        results, saved, failed = [], 0, 0
        for idx, it in enumerate(items):
            if not isinstance(it, dict) or not it.get("client_uuid"):
                res = {"ok": False, "status": "rejected",
                       "message": "client_uuid gerekli", "sound": "error"}
            else:
                try:
                    qty = _parse_qty(it.get("qty"))
                    item_area = area or str(it.get("area") or "")[:40]
                    item_pass = _resolve_pass(conn, sess, g.user, it.get("count_pass") or default_pass)
                    res = register_scan(conn, sess, g.user, it.get("raw"), qty,
                                        str(it["client_uuid"])[:64], item_area,
                                        created_at=_parse_ts(it.get("scanned_at")),
                                        count_pass=item_pass)
                except ValueError as e:
                    res = {"ok": False, "status": "rejected", "message": str(e),
                           "sound": "error"}
            res["index"] = idx
            res["client_uuid"] = it.get("client_uuid") if isinstance(it, dict) else None
            saved += 1 if res["ok"] else 0
            failed += 0 if res["ok"] else 1
            results.append(res)
    if saved > 0:
        events.publish("scan_batch", session_id=sid, saved=saved)
    return ok(results=results, saved=saved, failed=failed)


# ---------------------------------------------------------------- excel'den okutma aktarımı
def _fold_header(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(val or "").translate(_TR_FOLD).lower()).strip()


def _cell_display(v) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        return str(int(v)) if v.is_integer() else str(v)
    s = str(v).strip()
    return "" if s.lower() in ("nan", "nat", "none") else s


def _clean_code(v) -> str:
    if v is None or isinstance(v, bool):
        return ""
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        return str(int(v)) if v.is_integer() else str(v)
    s = str(v).strip()
    if s.lower() in ("nan", "nat", "none"):
        return ""
    s = re.sub(r"_x001[dD]_", gs1.GS, s)
    s = s.lstrip("'").strip()
    s_nospace = s.replace(" ", "")
    if re.fullmatch(r"\d+(\.\d+)?[eE][+-]?\d+", s_nospace):
        try:
            d = Decimal(s_nospace)
            if d.is_finite() and d == d.to_integral_value():
                return format(d.to_integral_value(), "f")
        except InvalidOperation:
            pass
    if re.fullmatch(r"\d+\.0+", s_nospace):
        return s_nospace.split(".")[0]
    return s_nospace


def _is_datamatrix_scan(raw_code: str, res: gs1.ScanResult) -> bool:
    if not res.ok:
        return False
    norm = gs1._normalize(raw_code)
    return norm.startswith("01") and len(norm) >= 16 and len(res.key) == 14


def _parse_excel_qty(v) -> int:
    if v is None:
        return 1
    if isinstance(v, bool):
        raise ValueError("B sütunundaki adet geçersiz")
    if isinstance(v, int):
        q = v
    elif isinstance(v, float):
        if math.isnan(v):
            return 1
        if math.isinf(v) or not v.is_integer():
            raise ValueError("B sütunundaki adet tam sayı olmalı")
        q = int(v)
    else:
        s = str(v).strip().replace(" ", "")
        if not s or s.lower() in ("nan", "nat", "none"):
            return 1
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            s = s.replace(",", ".")
        elif s.count(".") > 1:
            s = s.replace(".", "")
        try:
            d = Decimal(s)
        except InvalidOperation:
            raise ValueError(f"B sütunundaki adet sayı değil: {v}")
        if not d.is_finite() or d != d.to_integral_value():
            raise ValueError(f"B sütunundaki adet tam sayı olmalı: {v}")
        q = int(d)

    limit = max(config.MAX_QTY_PER_SCAN, MAX_EXCEL_QTY)
    if q < 1 or q > limit:
        raise ValueError(f"B sütunundaki adet 1-{limit} arasında tam sayı olmalı (gelen: {q})")
    return q


def _is_header_row(a_disp: str, b_disp: str) -> bool:
    fa, fb = _fold_header(a_disp), _fold_header(b_disp)
    if fa in _HEADER_A:
        return True
    if fb in _HEADER_B:
        code = _clean_code(a_disp)
        if not code:
            return True
        parsed = gs1.parse_scan(code)
        if not _is_datamatrix_scan(code, parsed) and not code.isdigit():
            return True
    return False


def _read_scan_rows(filename: str, raw_bytes: bytes) -> list[tuple[int, object, object]]:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in EXCEL_ALLOWED_EXT:
        raise ValueError("Yalnızca .xlsx, .xlsm veya .csv dosyaları yüklenebilir")
    if not raw_bytes:
        raise ValueError("Dosya boş")

    rows: list[tuple[int, object, object]] = []
    if ext == ".csv":
        text = None
        for enc in ("utf-8-sig", "cp1254", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise ValueError("CSV kodlaması okunamadı")

        sample_lines = [ln for ln in text.splitlines()[:25] if ln.strip()]
        best_delim = None
        best_hits = 0
        for cand in (";", "\t", ","):
            hits = sum(1 for ln in sample_lines if cand in ln)
            if hits > best_hits:
                best_hits = hits
                best_delim = cand

        raw_iter = (
            csv.reader(StringIO(text), delimiter=best_delim)
            if best_delim
            else ([ln] for ln in text.splitlines())
        )
        for idx, r in enumerate(raw_iter, start=1):
            a_val = r[0] if len(r) > 0 else None
            b_val = r[1] if len(r) > 1 else None
            if _cell_display(a_val) == "" and _cell_display(b_val) == "":
                continue
            rows.append((idx, a_val, b_val))
            if len(rows) > MAX_EXCEL_SCAN_ROWS:
                raise ValueError(f"Dosyada çok fazla satır var (en fazla {MAX_EXCEL_SCAN_ROWS})")
        return rows

    wb = load_workbook(BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        if not wb.sheetnames:
            raise ValueError("Excel dosyasında sayfa bulunamadı")
        ws = wb[wb.sheetnames[0]]
        for idx, r in enumerate(ws.iter_rows(values_only=True), start=1):
            a_val = r[0] if r and len(r) > 0 else None
            b_val = r[1] if r and len(r) > 1 else None
            if _cell_display(a_val) == "" and _cell_display(b_val) == "":
                continue
            rows.append((idx, a_val, b_val))
            if len(rows) > MAX_EXCEL_SCAN_ROWS:
                raise ValueError(f"Dosyada çok fazla satır var (en fazla {MAX_EXCEL_SCAN_ROWS})")
        return rows
    finally:
        wb.close()


@bp.get("/import-template")
@login_required()
def scan_import_template():
    wb = Workbook()
    ws = wb.active
    ws.title = "Sayım Verisi"
    ws.append(["Barkod / Karekod", "Adet"])
    header_fill = PatternFill("solid", fgColor="0F766E")
    header_font = Font(color="FFFFFF", bold=True)
    for col_idx in (1, 2):
        cell = ws.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")

    sample_gtin = "0869954601001" + str(gs1.check_digit("0869954601001"))
    sample_ean = "869954601002" + str(gs1.check_digit("869954601002"))
    ws.append([f"01{sample_gtin}21SERI000011728123110LOT01", ""])
    ws.append([sample_ean, 10])
    ws.cell(2, 1).data_type = "s"
    ws.cell(3, 1).data_type = "s"
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 14

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name="sayim_sablonu.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _preparse_excel_scan_rows(data_rows: list[tuple[int, object, object]]):
    """Dosya satırlarını veritabanı kilidi açmadan CPU'da ayrıştırır."""
    parsed_rows = []
    raw_keys: set[str] = set()
    for xl, raw_a, raw_b in data_rows:
        code_a = _clean_code(raw_a)
        b_disp = _cell_display(raw_b)
        if not code_a:
            parsed_rows.append((xl, "", b_disp, False, 0, None, "A sütununda barkod veya karekod boş"))
            continue

        pre = gs1.parse_scan(code_a)
        if not pre.ok:
            parsed_rows.append((xl, code_a[:80], b_disp, False, 0, None, pre.error or "Barkod okunamadı"))
            continue

        is_dm = _is_datamatrix_scan(code_a, pre)
        if is_dm:
            qty = 1
        else:
            try:
                qty = _parse_excel_qty(raw_b)
            except ValueError as exc:
                parsed_rows.append((xl, code_a[:80], b_disp, False, 0, None, str(exc)))
                continue

        raw_keys.add(pre.key)
        parsed_rows.append((xl, code_a, b_disp, is_dm, qty, pre, None))
    return parsed_rows, raw_keys


def _load_excel_lookup_maps(conn, sess, c_pass: int, raw_keys: set[str]):
    """Excel doğrulaması için gerekli katalog, stok ve seri kümelerini salt okunur sorgularla yükler."""
    alt_map: dict[str, str] = {}
    key_list = list(raw_keys)
    for idx in range(0, len(key_list), 500):
        chunk = key_list[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT barcode, key FROM product_barcodes WHERE barcode IN ({ph})", chunk):
            alt_map[r["barcode"]] = r["key"]

    resolved_keys = list(raw_keys | set(alt_map.values()))
    prod_map: dict[str, dict] = {}
    stock_map: dict[str, dict] = {}
    existing_serials: dict[tuple[str, str], tuple[str, str]] = {}
    imp_id = sess["stock_import_id"]
    sid = sess["id"]

    for idx in range(0, len(resolved_keys), 500):
        chunk = resolved_keys[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(f"SELECT key, name, kind FROM products WHERE key IN ({ph})", chunk):
            prod_map[r["key"]] = {"name": r["name"] or "", "kind": r["kind"]}
        if imp_id:
            for r in conn.execute(
                f"SELECT key, name, qty FROM stock_items WHERE import_id=? AND key IN ({ph})",
                [imp_id] + chunk,
            ):
                stock_map[r["key"]] = {"name": r["name"] or "", "qty": r["qty"]}
        for r in conn.execute(
            f"SELECT ci.key, ci.serial, ci.created_at, u.username "
            f"FROM count_items ci JOIN users u ON u.id = ci.user_id "
            f"WHERE ci.session_id=? AND ci.count_pass=? AND ci.deleted=0 "
            f"AND ci.serial IS NOT NULL AND ci.key IN ({ph})",
            [sid, c_pass] + chunk,
        ):
            existing_serials[(r["key"], r["serial"])] = (r["username"], r["created_at"])

    return alt_map, prod_map, stock_map, existing_serials


def _evaluate_excel_scans_in_memory(
    parsed_rows,
    *,
    sess,
    user,
    area: str,
    c_pass: int,
    ts_now: str,
    allow_drug_barcode: bool,
    alt_map: dict[str, str],
    prod_map: dict[str, dict],
    stock_map: dict[str, dict],
    existing_serials: dict[tuple[str, str], tuple[str, str]],
):
    sid = sess["id"]
    blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
    has_stock = bool(sess["stock_import_id"])
    today_dt = date.today()
    today_iso = today_dt.isoformat()
    soon_iso = (today_dt + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat()

    batch_serials: dict[tuple[str, str], tuple[str, str]] = {}
    new_products: dict[str, str] = {}
    upgraded_drug_keys: set[str] = set()
    insert_rows: list[tuple] = []

    saved = 0
    datamatrix_count = 0
    barcode_count = 0
    barcode_units = 0
    warning_count = 0
    duplicate_count = 0
    preview_items = []
    errors = []

    for xl, code_a, b_disp, is_dm, qty, pre, pre_err in parsed_rows:
        if pre_err is not None:
            errors.append({
                "row": xl,
                "raw": code_a,
                "qty_raw": b_disp,
                "status": "rejected",
                "reason": pre_err,
            })
            continue

        key = alt_map.get(pre.key, pre.key)
        prod = prod_map.get(key)
        warnings = list(pre.warnings)
        kind = pre.kind
        qty_disp = "1" if is_dm else (b_disp or "1")

        if pre.expiry:
            if pre.expiry < today_iso:
                if config.EXPIRED_POLICY == "reddet":
                    errors.append({
                        "row": xl,
                        "raw": code_a[:80],
                        "qty_raw": qty_disp,
                        "status": "rejected",
                        "reason": f"SKT geçmiş ({fmt_date_tr(pre.expiry)})",
                    })
                    continue
                warnings.append(f"SKT GEÇMİŞ ({fmt_date_tr(pre.expiry)})")
            elif pre.expiry <= soon_iso:
                warnings.append(f"SKT yakın ({fmt_date_tr(pre.expiry)})")

        if (
            kind == "urun"
            and prod
            and prod["kind"] == "ilac"
            and config.REQUIRE_DATAMATRIX_FOR_DRUGS
            and not allow_drug_barcode
        ):
            errors.append({
                "row": xl,
                "raw": code_a[:80],
                "qty_raw": qty_disp,
                "status": "rejected",
                "reason": "Bu ürün ilaç: karekodu (DataMatrix) okutun",
            })
            continue

        eff_qty = 1 if kind == "ilac" else qty
        stock = stock_map.get(key) if has_stock else None
        if has_stock and not stock and not (blind and user["role"] == "sayimci"):
            warnings.append("Bu ürün stok listesinde yok")
        name = (
            stock["name"]
            if stock and stock["name"]
            else (prod["name"] if prod and prod["name"] else "")
        )

        if pre.serial is not None:
            spair = (key, pre.serial)
            dup = existing_serials.get(spair) or batch_serials.get(spair)
            if dup is not None:
                dup_user, dup_ts = dup
                who = (
                    ""
                    if (blind and user["role"] == "sayimci" and dup_user != user["username"])
                    else f" ({dup_user}, {dup_ts})"
                )
                duplicate_count += 1
                errors.append({
                    "row": xl,
                    "raw": code_a[:80],
                    "qty_raw": qty_disp,
                    "status": "duplicate",
                    "reason": f"Bu seri daha önce okutulmuş{who}",
                })
                continue
            batch_serials[spair] = (user["username"], ts_now)

        if prod is None:
            prod_map[key] = {"name": "", "kind": kind}
            new_products[key] = kind
        elif kind == "ilac" and prod["kind"] != "ilac":
            prod["kind"] = "ilac"
            if key in new_products:
                new_products[key] = "ilac"
            else:
                upgraded_drug_keys.add(key)

        insert_rows.append((
            sid,
            user["id"],
            key,
            kind,
            pre.serial,
            pre.lot,
            pre.expiry,
            eff_qty,
            code_a[:200],
            area or None,
            c_pass,
            ts_now,
        ))
        saved += 1
        if is_dm:
            datamatrix_count += 1
        else:
            barcode_count += 1
            barcode_units += eff_qty
        if warnings:
            warning_count += 1
        if len(preview_items) < 50:
            preview_items.append({
                "row": xl,
                "key": key,
                "name": name,
                "kind": kind,
                "is_datamatrix": is_dm,
                "serial": pre.serial,
                "lot": pre.lot,
                "expiry": pre.expiry,
                "qty": eff_qty,
                "warnings": warnings,
            })

    return {
        "saved": saved,
        "datamatrix_count": datamatrix_count,
        "barcode_count": barcode_count,
        "barcode_units": barcode_units,
        "total_units": datamatrix_count + barcode_units,
        "warning_count": warning_count,
        "duplicate_count": duplicate_count,
        "preview_items": preview_items,
        "errors": errors,
        "insert_rows": insert_rows,
        "new_products": new_products,
        "upgraded_drug_keys": upgraded_drug_keys,
    }


@bp.post("/<int:sid>/import-excel")
@login_required()
def import_excel_scans(sid):
    f = request.files.get("file")
    if not f or not f.filename:
        return err("Dosya seçilmedi")

    dry_run = str(request.form.get("dry_run") or "").strip().lower() in ("1", "true", "evet", "yes")
    skip_header_arg = str(request.form.get("skip_header") or "auto").strip().lower()
    allow_drug_raw = str(request.form.get("allow_drug_barcode") or "1").strip().lower()
    allow_drug_barcode = allow_drug_raw not in ("0", "false", "hayir", "hayır", "no")
    req_area = str(request.form.get("area") or "").strip()[:40]

    # Önce oturum durumunu hızlıca salt okunur kontrol et (kilitli/kapalı oturumda büyük dosya ayrıştırma)
    ro_conn = db.connect()
    try:
        sess, problem = _load(ro_conn, sid, need_open=True)
        if problem:
            return problem
        area = _area(ro_conn, sid, g.user["id"]) or req_area
        c_pass = _resolve_pass(ro_conn, sess, g.user)
    finally:
        ro_conn.close()

    try:
        raw_rows = _read_scan_rows(f.filename, f.read())
    except ValueError as e:
        return err(str(e))
    except Exception as e:
        return err(f"Dosya okunamadı: {e}")

    if not raw_rows:
        return err("Dosyada işlenecek veri satırı bulunamadı")

    first_xl, first_a, first_b = raw_rows[0]
    first_row_preview = [_cell_display(first_a)[:80], _cell_display(first_b)[:30]]
    if skip_header_arg in ("1", "true", "evet", "yes"):
        header_skipped = True
    elif skip_header_arg in ("0", "false", "hayir", "hayır", "no"):
        header_skipped = False
    else:
        header_skipped = first_xl == 1 and _is_header_row(first_row_preview[0], first_row_preview[1])

    data_rows = raw_rows[1:] if header_skipped else raw_rows
    if not data_rows:
        if dry_run and header_skipped:
            return ok(
                dry_run=True,
                filename=f.filename,
                total_rows=0,
                header_skipped=True,
                first_row_preview=first_row_preview,
                valid_count=0,
                saved=0,
                datamatrix_count=0,
                barcode_count=0,
                barcode_units=0,
                total_units=0,
                warning_count=0,
                error_count=0,
                duplicate_count=0,
                preview_items=[],
                errors=[],
            )
        return err("Başlık satırı dışında işlenecek veri satırı bulunamadı")

    # GS1 / barkod ayrıştırmasını veritabanı bağlantısı tutmadan bellekte tamamla
    parsed_rows, raw_keys = _preparse_excel_scan_rows(data_rows)
    ts_now = now_str()

    if dry_run:
        # Salt okunur önizleme: tek bir INSERT / write-lock açmadan bellekte doğrula
        ro_conn = db.connect()
        try:
            sess, problem = _load(ro_conn, sid, need_open=True)
            if problem:
                return problem
            area = _area(ro_conn, sid, g.user["id"]) or req_area
            c_pass = _resolve_pass(ro_conn, sess, g.user)
            alt_map, prod_map, stock_map, existing_serials = _load_excel_lookup_maps(
                ro_conn, sess, c_pass, raw_keys
            )
        finally:
            ro_conn.close()

        ev = _evaluate_excel_scans_in_memory(
            parsed_rows,
            sess=sess,
            user=g.user,
            area=area,
            c_pass=c_pass,
            ts_now=ts_now,
            allow_drug_barcode=allow_drug_barcode,
            alt_map=alt_map,
            prod_map=prod_map,
            stock_map=stock_map,
            existing_serials=existing_serials,
        )
        return ok(
            dry_run=True,
            filename=f.filename,
            total_rows=len(data_rows),
            header_skipped=header_skipped,
            first_row_preview=first_row_preview,
            valid_count=ev["saved"],
            saved=0,
            datamatrix_count=ev["datamatrix_count"],
            barcode_count=ev["barcode_count"],
            barcode_units=ev["barcode_units"],
            total_units=ev["total_units"],
            warning_count=ev["warning_count"],
            error_count=len(ev["errors"]),
            duplicate_count=ev["duplicate_count"],
            preview_items=ev["preview_items"],
            errors=ev["errors"][:config.ERROR_REPORT_LIMIT],
        )

    # Gerçek kayıt: kısa ömürlü tek transaction içinde toplu executemany kullan
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        sess, problem = _load(conn, sid, need_open=True)
        if problem:
            conn.rollback()
            return problem
        area = _area(conn, sid, g.user["id"]) or req_area
        c_pass = _resolve_pass(conn, sess, g.user)
        alt_map, prod_map, stock_map, existing_serials = _load_excel_lookup_maps(
            conn, sess, c_pass, raw_keys
        )
        ev = _evaluate_excel_scans_in_memory(
            parsed_rows,
            sess=sess,
            user=g.user,
            area=area,
            c_pass=c_pass,
            ts_now=ts_now,
            allow_drug_barcode=allow_drug_barcode,
            alt_map=alt_map,
            prod_map=prod_map,
            stock_map=stock_map,
            existing_serials=existing_serials,
        )

        payload = {
            "dry_run": False,
            "filename": f.filename,
            "total_rows": len(data_rows),
            "header_skipped": header_skipped,
            "first_row_preview": first_row_preview,
            "valid_count": ev["saved"],
            "saved": ev["saved"],
            "datamatrix_count": ev["datamatrix_count"],
            "barcode_count": ev["barcode_count"],
            "barcode_units": ev["barcode_units"],
            "total_units": ev["total_units"],
            "warning_count": ev["warning_count"],
            "error_count": len(ev["errors"]),
            "duplicate_count": ev["duplicate_count"],
            "preview_items": ev["preview_items"],
            "errors": ev["errors"][:config.ERROR_REPORT_LIMIT],
        }

        if ev["saved"] == 0:
            conn.rollback()
            return jsonify({
                "ok": False,
                "error": "Dosyada sayım listesine eklenecek geçerli satır bulunamadı",
                **payload,
            }), 422

        conn.executemany(
            "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
            "qty, raw, area, count_pass, client_uuid, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
            ev["insert_rows"],
        )
        if ev["new_products"]:
            conn.executemany(
                "INSERT OR IGNORE INTO products(key, kind) VALUES (?,?)",
                list(ev["new_products"].items()),
            )
        if ev["upgraded_drug_keys"]:
            conn.executemany(
                "UPDATE products SET kind='ilac' WHERE key=? AND kind<>'ilac'",
                [(k,) for k in ev["upgraded_drug_keys"]],
            )
        if area:
            conn.execute(
                "UPDATE session_zones SET status='sayiliyor' "
                "WHERE session_id=? AND name=? AND status='bekliyor'",
                (sid, area),
            )

        safe_fname = os.path.basename(f.filename)[:80]
        db.audit(
            conn,
            g.user["id"],
            "excel_sayim_aktarildi",
            f"oturum={sid} dosya={safe_fname} kayit={ev['saved']} adet={ev['total_units']} atlanan={len(ev['errors'])}",
        )
        payload["zones"] = _zones_of(conn, sid)
        conn.commit()
        events.publish("excel_import", session_id=sid, saved=ev["saved"])
        return ok(**payload)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------- isimden arama & manuel ürün ekleme
@bp.get("/<int:sid>/catalog-search")
@login_required()
def session_catalog_search(sid):
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return ok(items=[])
    folded_q = f"%{_fold_header(q)}%"
    raw_like = f"%{q}%"

    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        conn.create_function("tr_fold", 1, _fold_header)
        imp = sess["stock_import_id"]
        if imp:
            rows = conn.execute(
                "SELECT p.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
                "p.kind, p.grp, p.company "
                "FROM products p "
                "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = p.key "
                "WHERE p.key LIKE ? OR tr_fold(COALESCE(NULLIF(si.name, ''), p.name)) LIKE ? "
                "OR EXISTS (SELECT 1 FROM product_barcodes pb WHERE pb.key = p.key AND pb.barcode LIKE ?) "
                "UNION "
                "SELECT si2.key, si2.name, 'urun' AS kind, '' AS grp, '' AS company "
                "FROM stock_items si2 "
                "WHERE si2.import_id = ? AND NOT EXISTS (SELECT 1 FROM products p2 WHERE p2.key = si2.key) "
                "AND (si2.key LIKE ? OR tr_fold(si2.name) LIKE ?) "
                "ORDER BY name LIMIT 25",
                (imp, raw_like, folded_q, raw_like, imp, raw_like, folded_q),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT p.key, p.name, p.kind, p.grp, p.company FROM products p "
                "WHERE p.key LIKE ? OR tr_fold(p.name) LIKE ? "
                "OR EXISTS (SELECT 1 FROM product_barcodes pb WHERE pb.key = p.key AND pb.barcode LIKE ?) "
                "ORDER BY (p.name IS NULL OR p.name = ''), p.name LIMIT 25",
                (raw_like, folded_q, raw_like),
            ).fetchall()

    items = [
        {
            "key": r["key"],
            "name": r["name"] or "",
            "kind": r["kind"] or "urun",
            "grp": r["grp"] or "",
            "company": r["company"] or "",
        }
        for r in rows
    ]
    return ok(items=items)


@bp.post("/<int:sid>/manual-add")
@login_required()
def manual_add_scan(sid):
    d = request.get_json(silent=True) or {}
    raw_key = str(d.get("key") or "").strip()
    if not raw_key:
        return err("Ürün veya barkod seçmelisiniz")

    serial = str(d.get("serial") or "").strip()[:20] or None
    if serial and any(ch.isspace() for ch in serial):
        return err("Seri numarası boşluk içeremez")
    lot = str(d.get("lot") or "").strip()[:20] or None

    raw_exp = str(d.get("expiry") or "").strip()
    expiry = None
    if raw_exp:
        try:
            expiry = date.fromisoformat(raw_exp).isoformat()
        except ValueError:
            return err("Son kullanma tarihi YYYY-AA-GG biçiminde olmalıdır")

    try:
        qty = 1 if serial else _parse_qty(d.get("qty"))
    except ValueError as e:
        return err(str(e))

    with db.get_conn() as conn:
        sess, problem = _load(conn, sid, need_open=True)
        if problem:
            return problem

        parsed = gs1.parse_scan(raw_key)
        candidate_key = parsed.key if parsed.ok else raw_key
        key, prod = _resolve(conn, candidate_key)
        if not key or len(key) > 48:
            return err("Geçersiz ürün barkodu")

        warnings = ["Manuel giriş (karekodu okunamayan / isimden seçilen kayıt)"]
        if expiry:
            today = date.today()
            if expiry < today.isoformat():
                if config.EXPIRED_POLICY == "reddet":
                    return jsonify({
                        "ok": False,
                        "status": "rejected",
                        "sound": "error",
                        "message": f"SKT geçmiş ({fmt_date_tr(expiry)})",
                        "expiry": expiry,
                    })
                warnings.append(f"SKT GEÇMİŞ ({fmt_date_tr(expiry)})")
            elif expiry <= (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat():
                warnings.append(f"SKT yakın ({fmt_date_tr(expiry)})")

        kind = "ilac" if serial else "urun"
        stock = None
        if sess["stock_import_id"]:
            stock = conn.execute(
                "SELECT name, qty FROM stock_items WHERE import_id=? AND key=?",
                (sess["stock_import_id"], key),
            ).fetchone()
            if not stock:
                warnings.append("Bu ürün stok listesinde yok")
        name = (
            stock["name"]
            if stock and stock["name"]
            else (prod["name"] if prod and prod["name"] else "")
        )

        area = _area(conn, sid, g.user["id"]) or str(d.get("area") or "").strip()[:40]
        c_pass = _resolve_pass(conn, sess, g.user, d.get("count_pass"))
        blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
        try:
            cur = conn.execute(
                "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
                "qty, raw, area, count_pass, client_uuid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sid,
                    g.user["id"],
                    key,
                    kind,
                    serial,
                    lot,
                    expiry,
                    qty,
                    f"[MANUEL] {key}",
                    area or None,
                    c_pass,
                    None,
                    now_str(),
                ),
            )
        except sqlite3.IntegrityError:
            if serial is not None:
                dup = conn.execute(
                    "SELECT ci.created_at, u.username FROM count_items ci "
                    "JOIN users u ON u.id = ci.user_id "
                    "WHERE ci.session_id=? AND ci.count_pass=? AND ci.key=? AND ci.serial=? AND ci.deleted=0",
                    (sid, c_pass, key, serial),
                ).fetchone()
                who = "" if (blind and g.user["role"] == "sayimci" and dup and dup["username"] != g.user["username"]) else (f" ({dup['username']}, {dup['created_at']})" if dup else "")
                return jsonify({
                    "ok": False,
                    "status": "duplicate",
                    "sound": "error",
                    "message": f"Bu seri daha önce okutulmuş{who}",
                    "name": name,
                    "serial": serial,
                })
            raise

        item_id = cur.lastrowid
        if area:
            conn.execute(
                "UPDATE session_zones SET status='sayiliyor' "
                "WHERE session_id=? AND name=? AND status='bekliyor'",
                (sid, area),
            )
        if prod is None:
            conn.execute("INSERT OR IGNORE INTO products(key, kind) VALUES (?,?)", (key, kind))

        db.audit(
            conn,
            g.user["id"],
            "manuel_okutma_eklendi",
            f"oturum={sid} #{item_id} {key} adet={qty} seri={serial or '-'}",
        )

        t = conn.execute(
            "SELECT COALESCE(SUM(qty),0) AS total, "
            "COALESCE(SUM(CASE WHEN user_id=? THEN qty ELSE 0 END),0) AS mine "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (g.user["id"], sid, key),
        ).fetchone()
        counted = {"product_total": t["total"], "mine": t["mine"]}
        if stock and (g.user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER):
            counted["stock_qty"] = stock["qty"]

    events.publish("manual_add", session_id=sid, item_id=item_id)
    return jsonify({
        "ok": True,
        "status": "saved",
        "sound": "warn",
        "message": "Manuel kayıt eklendi",
        "name": name,
        "warnings": warnings,
        "counted": counted,
        "item": {
            "id": item_id,
            "key": key,
            "kind": kind,
            "serial": serial,
            "lot": lot,
            "expiry": expiry,
            "qty": qty,
        },
    })


# ---------------------------------------------------------------- geri alma / düzeltme
@bp.post("/<int:sid>/undo")
@login_required()
def undo_last(sid):
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        item = conn.execute(
            "SELECT * FROM count_items WHERE session_id=? AND user_id=? AND deleted=0 "
            "ORDER BY id DESC LIMIT 1", (sid, g.user["id"])).fetchone()
        if not item:
            return err("Geri alınacak okuma yok", 404)
        bad = _modify_guard(sess, item, g.user)
        if bad:
            return bad
        _delete_item(conn, sess, item, g.user)
    events.publish("item_deleted", session_id=sid, item_id=item["id"])
    return ok(removed=_item_dict(item))


@bp.delete("/<int:sid>/items/<int:iid>")
@login_required()
def delete_item(sid, iid):
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        item = conn.execute("SELECT * FROM count_items WHERE id=? AND session_id=? AND deleted=0",
                            (iid, sid)).fetchone()
        if not item:
            return err("Okuma bulunamadı", 404)
        bad = _modify_guard(sess, item, g.user)
        if bad:
            return bad
        _delete_item(conn, sess, item, g.user)
    events.publish("item_deleted", session_id=sid, item_id=iid)
    return ok()


@bp.patch("/<int:sid>/items/<int:iid>")
@login_required()
def edit_item(sid, iid):
    d = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        item = conn.execute("SELECT * FROM count_items WHERE id=? AND session_id=? AND deleted=0",
                            (iid, sid)).fetchone()
        if not item:
            return err("Okuma bulunamadı", 404)
        if item["kind"] == "ilac":
            return err("Seri numaralı ilaç okumasının miktarı değiştirilemez (her biri 1)")
        bad = _modify_guard(sess, item, g.user)
        if bad:
            return bad
        try:
            qty = _parse_qty(d.get("qty"))
        except ValueError as e:
            return err(str(e))
        conn.execute("UPDATE count_items SET qty=? WHERE id=?", (qty, iid))
        db.audit(conn, g.user["id"], "okutma_duzeltildi",
                 f"oturum={sid} #{iid} {item['key']} {item['qty']} -> {qty}")
    events.publish("item_edited", session_id=sid, item_id=iid, qty=qty)
    return ok(qty=qty)


_ILLEGAL_XL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _xl_safe_text(val) -> str:
    """Excel hücresi için XML uyumlu güvenli metin üretir."""
    if val is None:
        return ""
    s = str(val).replace(gs1.GS, "<GS>")
    return _ILLEGAL_XL_RE.sub("", s)


def _build_items_query(sess, args, user):
    """Sayım/Canlı Takip filtreleri ve RBAC kurallarına göre SQL parçalarını hazırlar."""
    q = (args.get("q") or "").strip()
    kind = (args.get("kind") or "").strip()
    area = (args.get("area") or "").strip()
    user_id = args.get("user_id", type=int)
    count_pass_filter = args.get("count_pass", type=int)
    staff = user["role"] in ("admin", "yetkili")
    mine = (args.get("mine") in ("1", "true")) or not staff
    include_deleted = staff and args.get("include_deleted") in ("1", "true")

    where, params = ["ci.session_id = ?"], [sess["id"]]
    if mine:
        where.append("ci.user_id = ?")
        params.append(user["id"])
    elif staff and user_id:
        where.append("ci.user_id = ?")
        params.append(user_id)
    if staff and count_pass_filter in (1, 2):
        where.append("ci.count_pass = ?")
        params.append(count_pass_filter)
    if kind in ("ilac", "urun"):
        where.append("ci.kind = ?")
        params.append(kind)
    if area:
        where.append("ci.area = ?")
        params.append(area)
    if not include_deleted:
        where.append("ci.deleted = 0")
    if q:
        like = f"%{q}%"
        if staff and not mine:
            where.append(
                "(ci.key LIKE ? OR p.name LIKE ? OR si.name LIKE ? "
                "OR ci.serial LIKE ? OR ci.lot LIKE ? OR ci.area LIKE ? "
                "OR u.username LIKE ? OR u.full_name LIKE ?)"
            )
            params += [like] * 8
        else:
            where.append(
                "(ci.key LIKE ? OR p.name LIKE ? OR si.name LIKE ? "
                "OR ci.serial LIKE ? OR ci.lot LIKE ?)"
            )
            params += [like] * 5

    w = " AND ".join(where)
    base = (
        "FROM count_items ci JOIN users u ON u.id = ci.user_id "
        "LEFT JOIN products p ON p.key = ci.key "
        "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
        "WHERE " + w
    )
    base_params = [sess["stock_import_id"]] + params
    return base, base_params, mine, include_deleted


# ---------------------------------------------------------------- listeleme / ilerleme
@bp.get("/<int:sid>/items")
@login_required()
def list_items(sid):
    limit = min(max(request.args.get("limit", 50, type=int), 1), 500)
    offset = max(request.args.get("offset", 0, type=int), 0)
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        base, base_params, _, _ = _build_items_query(sess, request.args, g.user)
        total = conn.execute("SELECT COUNT(*) " + base, base_params).fetchone()[0]
        rows = conn.execute(
            "SELECT ci.id, ci.user_id, ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.area, ci.count_pass, ci.created_at, ci.deleted, "
            "p.reg_type, p.cold_chain, "
            "u.username, u.full_name " + base +
            " ORDER BY ci.id DESC LIMIT ? OFFSET ?",
            base_params + [limit, offset],
        ).fetchall()
    return ok(total=total, items=[dict(r) for r in rows], server_time=now_str())


@bp.get("/<int:sid>/items/export")
@login_required()
def export_items_excel(sid):
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        base, base_params, mine, include_deleted = _build_items_query(sess, request.args, g.user)
        rows = conn.execute(
            "SELECT ci.id, ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.raw, ci.area, "
            "ci.count_pass, ci.created_at, ci.deleted, u.username, u.full_name "
            + base + " ORDER BY ci.id DESC",
            base_params,
        ).fetchall()
        db.audit(
            conn,
            g.user["id"],
            "okutmalar_excel_aktarildi",
            f"oturum={sid} kayit={len(rows)} mine={int(mine)}",
        )

    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="0F766E")
    header_font = Font(color="FFFFFF", bold=True)
    header_align = Alignment(vertical="center")

    ws = wb.active
    ws.title = "Okutulan Ürünler"
    headers = [
        "Sıra", "Zaman", "Barkod / GTIN", "Ürün Adı", "Tür", "Adet",
        "Seri No", "LOT", "SKT", "Bölge / Raf", "Kullanıcı", "Ham Barkod / Karekod",
    ]
    widths = [8, 20, 18, 38, 10, 10, 22, 16, 13, 18, 22, 42]
    if include_deleted:
        headers.append("Durum")
        widths.append(12)

    ws.append(headers)
    for col_idx, w_val in enumerate(widths, start=1):
        cell = ws.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align
        ws.column_dimensions[get_column_letter(col_idx)].width = w_val
    ws.freeze_panes = "A2"

    text_cols = {3, 7, 8, 12}
    summary_map: dict[tuple[str, str, str], list[int]] = {}
    for idx, r in enumerate(rows, start=1):
        kind_lbl = "İlaç" if r["kind"] == "ilac" else "Ürün"
        user_lbl = _xl_safe_text(r["full_name"] or r["username"] or "")
        prod_name = _xl_safe_text(r["name"] or "")
        row_vals = [
            idx,
            _xl_safe_text(fmt_date_tr(r["created_at"])),
            _xl_safe_text(r["key"] or ""),
            prod_name,
            kind_lbl,
            int(r["qty"] or 0),
            _xl_safe_text(r["serial"] or ""),
            _xl_safe_text(r["lot"] or ""),
            _xl_safe_text(fmt_date_tr(r["expiry"])),
            _xl_safe_text(r["area"] or ""),
            user_lbl,
            _xl_safe_text(r["raw"] or ""),
        ]
        if include_deleted:
            row_vals.append("Silindi" if r["deleted"] else "Aktif")
        ws.append(row_vals)
        row_no = idx + 1
        for col_idx in text_cols:
            ws.cell(row_no, col_idx).number_format = "@"

        if not r["deleted"]:
            skey = (_xl_safe_text(r["key"] or ""), prod_name, kind_lbl)
            if skey not in summary_map:
                summary_map[skey] = [0, 0]
            summary_map[skey][0] += 1
            summary_map[skey][1] += int(r["qty"] or 0)

    if rows:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{len(rows) + 1}"

    ws_sum = wb.create_sheet("Ürün Bazlı Özet")
    sum_headers = ["Barkod / GTIN", "Ürün Adı", "Tür", "Okuma Sayısı", "Toplam Adet"]
    sum_widths = [18, 40, 12, 14, 14]
    ws_sum.append(sum_headers)
    for col_idx, w_val in enumerate(sum_widths, start=1):
        cell = ws_sum.cell(1, col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_align
        ws_sum.column_dimensions[get_column_letter(col_idx)].width = w_val
    ws_sum.freeze_panes = "A2"

    sorted_sum = sorted(summary_map.items(), key=lambda item: (-item[1][1], item[0][1], item[0][0]))
    for s_idx, ((s_key, s_name, s_kind), (scan_cnt, qty_sum)) in enumerate(sorted_sum, start=2):
        ws_sum.append([s_key, s_name, s_kind, scan_cnt, qty_sum])
        ws_sum.cell(s_idx, 1).number_format = "@"

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"sayim_oturum_{sid}_{'okutmalarim' if mine else 'canli_okutmalar'}.xlsx"
    return send_file(
        buf,
        as_attachment=True,
        download_name=fname,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _detect_anomalies(conn, sess) -> list[dict]:
    sid = sess["id"]
    imp = sess["stock_import_id"]
    high_thr = max(int(config.ANOMALY_HIGH_QTY), 2)
    anomalies: list[dict] = []

    high_rows = conn.execute(
        "SELECT ci.id, ci.key, ci.qty, ci.area, ci.created_at, u.username, u.full_name, "
        "COALESCE(NULLIF(si.name, ''), p.name) AS name "
        "FROM count_items ci "
        "JOIN users u ON u.id = ci.user_id "
        "LEFT JOIN products p ON p.key = ci.key "
        "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
        "WHERE ci.session_id = ? AND ci.deleted = 0 AND ci.kind <> 'ilac' AND ci.qty >= ? "
        "ORDER BY ci.qty DESC, ci.id DESC LIMIT 30",
        (imp, sid, high_thr),
    ).fetchall()
    for r in high_rows:
        who = r["full_name"] or r["username"]
        sev = "kritik" if r["qty"] >= max(high_thr * 5, 500) else "uyari"
        anomalies.append({
            "type": "yuksek_adet",
            "severity": sev,
            "item_id": r["id"],
            "key": r["key"],
            "name": r["name"] or r["key"],
            "username": r["username"],
            "user_label": who,
            "area": r["area"] or "",
            "value": r["qty"],
            "created_at": r["created_at"],
            "title": f"Tek okutmada yüksek adet: {r['qty']} ad.",
            "detail": f"{who} kullanıcısı {r['name'] or r['key']} ürününe tek seferde {r['qty']} adet girdi.",
        })

    del_rows = conn.execute(
        "SELECT u.username, u.full_name, COUNT(*) AS del_cnt, MAX(ci.created_at) AS last_at "
        "FROM count_items ci JOIN users u ON u.id = ci.user_id "
        "WHERE ci.session_id = ? AND ci.deleted = 1 "
        "GROUP BY ci.user_id HAVING COUNT(*) >= 3 "
        "ORDER BY del_cnt DESC",
        (sid,),
    ).fetchall()
    for r in del_rows:
        who = r["full_name"] or r["username"]
        anomalies.append({
            "type": "coklu_silme",
            "severity": "uyari",
            "item_id": None,
            "key": "",
            "name": "",
            "username": r["username"],
            "user_label": who,
            "area": "",
            "value": r["del_cnt"],
            "created_at": r["last_at"] or "",
            "title": f"Çoklu okutma silme ({r['del_cnt']} kayıt)",
            "detail": f"{who} kullanıcısına ait bu oturumda {r['del_cnt']} adet silinmiş okutma bulunuyor.",
        })

    burst_rows = conn.execute(
        "SELECT u.username, u.full_name, strftime('%Y-%m-%d %H:%M', ci.created_at) AS minute_slot, "
        "COUNT(*) AS sc_cnt, SUM(ci.qty) AS un_cnt "
        "FROM count_items ci JOIN users u ON u.id = ci.user_id "
        "WHERE ci.session_id = ? AND ci.deleted = 0 AND (ci.raw IS NULL OR ci.raw NOT LIKE '[MANUEL]%') "
        "GROUP BY ci.user_id, minute_slot HAVING COUNT(*) >= 35 "
        "ORDER BY sc_cnt DESC LIMIT 10",
        (sid,),
    ).fetchall()
    for r in burst_rows:
        who = r["full_name"] or r["username"]
        anomalies.append({
            "type": "hiz_asimi",
            "severity": "uyari",
            "item_id": None,
            "key": "",
            "name": "",
            "username": r["username"],
            "user_label": who,
            "area": "",
            "value": r["sc_cnt"],
            "created_at": f"{r['minute_slot']}:00",
            "title": f"Olağandışı okuma hızı ({r['sc_cnt']} okuma/dk)",
            "detail": f"{who} kullanıcısı {fmt_date_tr(r['minute_slot'])} dakikasında {r['sc_cnt']} okutma ({r['un_cnt']} adet) gerçekleştirdi.",
        })

    if sess["blind_mode"]:
        conflict_cnt = conn.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT ci.key FROM count_items ci "
            "  WHERE ci.session_id = ? AND ci.deleted = 0 "
            "  AND NOT EXISTS (SELECT 1 FROM blind_resolutions br WHERE br.session_id = ci.session_id AND br.key = ci.key) "
            "  GROUP BY ci.key "
            "  HAVING COALESCE(SUM(CASE WHEN ci.count_pass=1 THEN ci.qty ELSE 0 END), 0) <> "
            "         COALESCE(SUM(CASE WHEN ci.count_pass=2 THEN ci.qty ELSE 0 END), 0)"
            ")",
            (sid,),
        ).fetchone()[0]
        if conflict_cnt > 0:
            anomalies.append({
                "type": "cift_kor_fark",
                "severity": "kritik",
                "item_id": None,
                "key": "",
                "name": "",
                "username": "",
                "user_label": "Çift Kör Denetim",
                "area": "",
                "value": conflict_cnt,
                "created_at": now_str(),
                "title": f"Çift kör sayımda {conflict_cnt} üründe tur uyuşmazlığı",
                "detail": f"1. Tur ve 2. Tur sayımcılarının farklı saydığı {conflict_cnt} kalem hakem onayı bekliyor.",
            })

    return anomalies


@bp.get("/<int:sid>/anomalies")
@login_required("admin", "yetkili")
def session_anomalies(sid):
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        items = _detect_anomalies(conn, sess)
    crit = sum(1 for x in items if x["severity"] == "kritik")
    warn = len(items) - crit
    return ok(
        session={"id": sess["id"], "name": sess["name"], "status": sess["status"]},
        threshold_high_qty=config.ANOMALY_HIGH_QTY,
        summary={"total": len(items), "critical": crit, "warning": warn},
        anomalies=items,
    )


@bp.get("/<int:sid>/progress")
@login_required("admin", "yetkili")
def progress(sid):
    with db.get_conn() as conn:
        sess, problem = _load(conn, sid)
        if problem:
            return problem
        t = conn.execute(
            "SELECT COUNT(*) AS scans, COALESCE(SUM(qty),0) AS units, "
            "COUNT(DISTINCT key) AS products, MAX(created_at) AS last_scan "
            "FROM count_items WHERE session_id=? AND deleted=0", (sid,)).fetchone()
        by_kind = {r["kind"]: r["units"] for r in conn.execute(
            "SELECT kind, SUM(qty) AS units FROM count_items "
            "WHERE session_id=? AND deleted=0 GROUP BY kind", (sid,))}

        users = {r["id"]: {"id": r["id"], "username": r["username"],
                           "full_name": r["full_name"], "area": r["area"],
                           "scans": 0, "units": 0, "last_scan": None}
                 for r in conn.execute(
                     "SELECT u.id, u.username, u.full_name, su.area FROM session_users su "
                     "JOIN users u ON u.id = su.user_id WHERE su.session_id=?", (sid,))}
        for r in conn.execute(
                "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, SUM(ci.qty) AS units, "
                "MAX(ci.created_at) AS last_scan FROM count_items ci "
                "JOIN users u ON u.id = ci.user_id "
                "WHERE ci.session_id=? AND ci.deleted=0 GROUP BY u.id", (sid,)):
            users.setdefault(r["id"], {"id": r["id"], "username": r["username"],
                                       "full_name": r["full_name"], "area": None})
            users[r["id"]].update(scans=r["scans"], units=r["units"], last_scan=r["last_scan"])

        today = date.today()
        soon = (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat()
        exp = conn.execute(
            "SELECT COALESCE(SUM(CASE WHEN ci.expiry < ? THEN 1 ELSE 0 END),0) AS expired, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN 1 ELSE 0 END),0) AS near, "
            "COALESCE(SUM(CASE WHEN ci.expiry < ? THEN ci.qty ELSE 0 END),0) AS expired_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN ci.qty ELSE 0 END),0) AS near_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry < ? AND p.price IS NOT NULL THEN ci.qty * p.price ELSE 0 END),0) AS expired_val, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? AND p.price IS NOT NULL THEN ci.qty * p.price ELSE 0 END),0) AS near_val "
            "FROM count_items ci LEFT JOIN products p ON p.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.expiry IS NOT NULL",
            (today.isoformat(), today.isoformat(), soon,
             today.isoformat(), today.isoformat(), soon,
             today.isoformat(), today.isoformat(), soon, sid)).fetchone()

        pharmacy = None
        if sess["pharmacy_id"]:
            pr = conn.execute(
                "SELECT id, name, district, pharmacist_name, phone, gln FROM pharmacies WHERE id=?",
                (sess["pharmacy_id"],),
            ).fetchone()
            if pr:
                pharmacy = {
                    "id": pr["id"],
                    "name": pr["name"],
                    "district": pr["district"],
                    "pharmacist_name": pr["pharmacist_name"],
                    "phone": pr["phone"],
                    "gln": pr["gln"] or "",
                }

        zones = _zones_of(conn, sid)
        by_pass = {
            str(r["count_pass"]): r["units"]
            for r in conn.execute(
                "SELECT count_pass, SUM(qty) AS units FROM count_items "
                "WHERE session_id=? AND deleted=0 GROUP BY count_pass",
                (sid,),
            )
        }
        anomalies = _detect_anomalies(conn, sess)
        out = {"session": {"id": sess["id"], "name": sess["name"], "status": sess["status"],
                           "blind_mode": bool(sess["blind_mode"]),
                           "pharmacy": pharmacy},
               "scans": t["scans"], "units": t["units"], "distinct_products": t["products"],
               "last_scan": t["last_scan"], "by_kind": by_kind, "by_pass": by_pass,
               "anomaly_count": len(anomalies),
               "critical_anomaly_count": sum(1 for a in anomalies if a["severity"] == "kritik"),
               "users": sorted(users.values(), key=lambda x: -(x["units"] or 0)),
               "expired_scans": exp["expired"], "near_expiry_scans": exp["near"],
               "expired_units": exp["expired_units"], "near_expiry_units": exp["near_units"],
               "expired_value": round(float(exp["expired_val"] or 0), 2),
               "near_expiry_value": round(float(exp["near_val"] or 0), 2),
               "zones": zones,
               "zones_total": len(zones),
               "zones_completed": sum(1 for z in zones if z["status"] == "tamamlandi")}

        imp = sess["stock_import_id"]
        if imp:
            out["stock_products"] = conn.execute(
                "SELECT COUNT(*) FROM stock_items WHERE import_id=?", (imp,)).fetchone()[0]
            out["counted_of_stock"] = conn.execute(
                "SELECT COUNT(DISTINCT ci.key) FROM count_items ci "
                "JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
                "WHERE ci.session_id=? AND ci.deleted=0", (imp, sid)).fetchone()[0]
            out["not_in_stock_products"] = conn.execute(
                "SELECT COUNT(DISTINCT key) FROM count_items WHERE session_id=? AND deleted=0 "
                "AND key NOT IN (SELECT key FROM stock_items WHERE import_id=?)",
                (sid, imp)).fetchone()[0]
    return ok(**out)