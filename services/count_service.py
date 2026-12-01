"""Sayım okutma, toplu okutma, Excel aktarımı, düzenleme, anomali ve ilerleme iş kuralları."""
import csv
from dataclasses import dataclass
import math
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
import events
import gs1
from core_time import FMT, fmt_date_tr, now, now_str
from repositories.audit_repository import AuditRepository
from repositories.count_repository import CountRepository
from services.barcode_lookup_service import trigger_async_barcode_lookup
from services.errors import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    UnprocessableError,
    ValidationError,
)
from services.session_service import can_see_session, zones_of

EXCEL_ALLOWED_EXT = (".xlsx", ".xlsm", ".csv")
MAX_EXCEL_SCAN_ROWS = 50_000
MAX_EXCEL_QTY = 100_000
_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_ILLEGAL_XL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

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


def _load_session(conn, sid: int, user: dict, need_open: bool = False, repo=None):
    count_repo = repo if repo is not None else CountRepository(conn)
    sess = count_repo.get_session(sid)
    if not sess or not can_see_session(conn, sid, user):
        raise NotFoundError("Oturum bulunamadı")
    if need_open and sess["status"] != "acik":
        durum = {"kilitli": "kilitli", "kapali": "kapalı"}.get(sess["status"], sess["status"])
        raise ConflictError(f"Oturum {durum}; okutma yapılamaz")
    if need_open and not sess["pharmacy_id"]:
        raise ConflictError(
            "Bu oturuma eczane bağlı değil; sayıma başlamadan önce oturuma bir eczane seçin"
        )
    return sess


def _parse_qty(v) -> int:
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


def _resolve_pass(repo: CountRepository, sess, user: dict, req_pass=None) -> int:
    if not sess["blind_mode"]:
        return 1
    su = repo.get_user_count_pass(sess["id"], user["id"])
    assigned = int(su["count_pass"] or 1) if su else None
    if user["role"] == "sayimci" and assigned in (1, 2):
        return assigned
    if req_pass in (1, 2, "1", "2"):
        return int(req_pass)
    return assigned if assigned in (1, 2) else 1


def _item_dict(r) -> dict:
    keys = r.keys()
    return {
        "id": r["id"],
        "key": r["key"],
        "kind": r["kind"],
        "serial": r["serial"],
        "lot": r["lot"],
        "expiry": r["expiry"],
        "qty": r["qty"],
        "count_pass": r["count_pass"] if "count_pass" in keys else 1,
        "created_at": r["created_at"],
    }


def _parse_ts(v) -> str:
    try:
        t = datetime.strptime(str(v), FMT)
    except (TypeError, ValueError):
        return now_str()
    return min(t, now()).strftime(FMT)


@dataclass(frozen=True)
class ScanRequest:
    """Tek bir okutma isteğinin girdi alanlarını taşıyan DTO."""
    raw: str
    qty: int = 1
    client_uuid: str | None = None
    area: str = ""
    created_at: str | None = None
    allow_drug_barcode: bool = False
    include_totals: bool = True
    count_pass: int = 1


def _scan_fail(status: str, msg: str, sound: str = "error", **extra) -> dict:
    return {"ok": False, "status": status, "message": msg, "sound": sound, **extra}


def _scan_synced(prev) -> dict:
    return {
        "ok": True,
        "status": "synced_before",
        "sound": "ok",
        "message": "Bu okuma daha önce kaydedilmiş",
        "item": _item_dict(prev),
    }


def _evaluate_expiry_policy(expiry: str | None, warnings: list[str]) -> dict | None:
    if not expiry:
        return None
    today = date.today()
    if expiry < today.isoformat():
        if config.EXPIRED_POLICY == "reddet":
            return _scan_fail("rejected", f"SKT geçmiş ({fmt_date_tr(expiry)})", expiry=expiry)
        warnings.append(f"SKT GEÇMİŞ ({fmt_date_tr(expiry)})")
    elif expiry <= (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat():
        warnings.append(f"SKT yakın ({fmt_date_tr(expiry)})")
    return None


def _validate_drug_policy(kind: str, prod, allow_drug_barcode: bool) -> dict | None:
    if (
        kind == "urun"
        and prod
        and prod["kind"] == "ilac"
        and config.REQUIRE_DATAMATRIX_FOR_DRUGS
        and not allow_drug_barcode
    ):
        return _scan_fail("rejected", "Bu ürün ilaç: karekodu (DataMatrix) okutun", name=prod["name"] or "")
    return None


def _resolve_stock_and_name(repo, sess, key: str, prod, blind: bool, user: dict, warnings: list[str]):
    stock = None
    if sess["stock_import_id"]:
        stock = repo.get_stock_item(sess["stock_import_id"], key)
        if not stock and not (blind and user["role"] == "sayimci"):
            warnings.append("Bu ürün stok listesinde yok")
    name = (
        stock["name"]
        if stock and stock["name"]
        else (prod["name"] if prod and prod["name"] else "")
    )
    return stock, name


def _handle_scan_integrity_error(
    exc: sqlite3.IntegrityError,
    repo,
    sid: int,
    c_pass: int,
    key: str,
    serial: str | None,
    client_uuid: str | None,
    blind: bool,
    user: dict,
    name: str,
) -> dict | None:
    if "client_uuid" in str(exc) and client_uuid:
        prev = repo.get_item_by_client_uuid(sid, client_uuid)
        if prev:
            return _scan_synced(prev)
    if serial is not None:
        dup = repo.find_duplicate_serial(sid, c_pass, key, serial)
        if dup:
            who = (
                ""
                if (blind and user["role"] == "sayimci" and dup["username"] != user["username"])
                else f" ({dup['username']}, {dup['created_at']})"
            )
            return _scan_fail("duplicate", f"Bu seri daha önce okutulmuş{who}", name=name, serial=serial)
    return None


def _compute_scan_totals(repo, sid: int, key: str, c_pass: int, blind: bool, user: dict, stock) -> dict:
    if blind:
        t = repo.get_blind_totals(sid, key, c_pass, user["id"])
        if user["role"] == "sayimci":
            return {"mine": t["mine"], "count_pass": c_pass}
        counted = {"product_total": t["pass_total"], "mine": t["mine"], "count_pass": c_pass}
        if stock:
            counted["stock_qty"] = stock["qty"]
        return counted
    t = repo.get_product_totals(sid, key, user["id"])
    counted = {"product_total": t["total"], "mine": t["mine"]}
    if stock and (user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER):
        counted["stock_qty"] = stock["qty"]
    return counted


def register_scan(
    conn,
    sess,
    user: dict,
    raw,
    qty: int = 1,
    client_uuid: str | None = None,
    area: str = "",
    created_at: str | None = None,
    *,
    allow_drug_barcode: bool = False,
    include_totals: bool = True,
    count_pass: int = 1,
    repo=None,
) -> dict:
    """Tek bir okutmayı ayrıştırır, doğrular, veritabanına yazar ve yanıt sözlüğünü döner."""
    req = raw if isinstance(raw, ScanRequest) else ScanRequest(
        raw=raw or "",
        qty=qty,
        client_uuid=client_uuid,
        area=area,
        created_at=created_at,
        allow_drug_barcode=allow_drug_barcode,
        include_totals=include_totals,
        count_pass=count_pass,
    )
    count_repo = repo if repo is not None else CountRepository(conn)
    sid = sess["id"]
    blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
    c_pass = int(req.count_pass) if blind and int(req.count_pass or 1) in (1, 2) else 1

    if req.client_uuid:
        prev = count_repo.get_item_by_client_uuid(sid, req.client_uuid)
        if prev:
            return _scan_synced(prev)

    res = gs1.parse_scan(req.raw or "")
    if not res.ok:
        return _scan_fail("rejected", res.error or "Barkod okunamadı")

    key, prod = count_repo.resolve_product(res.key)
    warnings = list(res.warnings)
    kind = res.kind

    if (err_resp := _evaluate_expiry_policy(res.expiry, warnings)):
        return err_resp
    if (err_resp := _validate_drug_policy(kind, prod, req.allow_drug_barcode)):
        return err_resp

    effective_qty = 1 if kind == "ilac" else req.qty
    stock, name = _resolve_stock_and_name(count_repo, sess, key, prod, blind, user, warnings)

    try:
        item_id = count_repo.insert_item((
            sid, user["id"], key, kind, res.serial, res.lot, res.expiry,
            effective_qty, (req.raw or "")[:200], req.area or None, c_pass,
            req.client_uuid, req.created_at or now_str(),
        ))
    except sqlite3.IntegrityError as exc:
        handled = _handle_scan_integrity_error(
            exc, count_repo, sid, c_pass, key, res.serial, req.client_uuid, blind, user, name
        )
        if handled is not None:
            return handled
        raise

    if req.area:
        count_repo.mark_zone_active(sid, req.area)
    if prod is None:
        count_repo.ensure_product_exists(key, kind)
    elif kind == "ilac" and prod["kind"] != "ilac":
        count_repo.upgrade_product_to_drug(key)

    counted = (
        _compute_scan_totals(count_repo, sid, key, c_pass, blind, user, stock)
        if req.include_totals
        else {}
    )
    reg_type = prod["reg_type"] if prod and prod["reg_type"] else "normal"
    cold_chain = bool(prod["cold_chain"]) if prod else False

    return {
        "ok": True,
        "status": "saved",
        "sound": "warn" if warnings else "ok",
        "message": "Kaydedildi",
        "name": name,
        "warnings": warnings,
        "counted": counted,
        "reg_type": reg_type,
        "cold_chain": cold_chain,
        "count_pass": c_pass,
        "item": {
            "id": item_id,
            "key": key,
            "kind": kind,
            "serial": res.serial,
            "lot": res.lot,
            "expiry": res.expiry,
            "qty": effective_qty,
            "count_pass": c_pass,
            "reg_type": reg_type,
            "cold_chain": cold_chain,
        },
    }


def _modify_guard(sess, item, user: dict) -> None:
    if sess["status"] == "kapali":
        raise ConflictError("Oturum kapalı")
    if user["role"] == "sayimci":
        if sess["status"] != "acik":
            raise ConflictError("Oturum kilitli")
        if item["user_id"] != user["id"]:
            raise ForbiddenError("Yalnızca kendi okumanızı değiştirebilirsiniz")
        age = now() - datetime.strptime(item["created_at"], FMT)
        if age > timedelta(minutes=config.UNDO_WINDOW_MINUTES):
            raise ForbiddenError(f"{config.UNDO_WINDOW_MINUTES} dakikadan eski okumayı yetkili düzeltebilir")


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


def _preparse_excel_scan_rows(data_rows: list[tuple[int, object, object]]):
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
) -> dict:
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

    saved = datamatrix_count = barcode_count = barcode_units = warning_count = duplicate_count = 0
    preview_items, errors = [], []

    for xl, code_a, b_disp, is_dm, qty, pre, pre_err in parsed_rows:
        if pre_err is not None:
            errors.append({"row": xl, "raw": code_a, "qty_raw": b_disp, "status": "rejected", "reason": pre_err})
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
            sid, user["id"], key, kind, pre.serial, pre.lot, pre.expiry,
            eff_qty, code_a[:200], area or None, c_pass, ts_now,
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


def _xl_safe_text(val) -> str:
    if val is None:
        return ""
    s = str(val).replace(gs1.GS, "<GS>")
    return _ILLEGAL_XL_RE.sub("", s)


def _build_items_query(sess, args: dict, user: dict):
    q = (args.get("q") or "").strip()
    kind = (args.get("kind") or "").strip()
    area = (args.get("area") or "").strip()
    user_id = args.get("user_id")
    count_pass_filter = args.get("count_pass")
    staff = user["role"] in ("admin", "yetkili")
    mine = bool(args.get("mine")) or not staff
    include_deleted = staff and bool(args.get("include_deleted"))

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


def _detect_anomalies(conn, sess) -> list[dict]:
    repo = CountRepository(conn)
    sid = sess["id"]
    imp = sess["stock_import_id"]
    high_thr = max(int(config.ANOMALY_HIGH_QTY), 2)
    anomalies: list[dict] = []

    for r in repo.get_high_qty_anomalies(imp, sid, high_thr):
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

    for r in repo.get_multi_delete_anomalies(sid):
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

    for r in repo.get_burst_anomalies(sid):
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
        conflict_cnt = repo.count_blind_conflicts(sid)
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


class CountService:
    """Sayım oturumu okutma, toplu aktarım, düzeltme ve canlı ilerleme iş kuralları."""

    def __init__(self, conn_factory=None, repo_cls=CountRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def scan(self, sid: int, data: dict, user: dict) -> dict:
        """Tek karekod/barkod okutmasını kaydeder."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user, need_open=True)
            try:
                qty = _parse_qty(data.get("qty"))
            except ValueError as e:
                raise ValidationError(str(e))
            repo = self._repo_cls(conn)
            cu = str(data["client_uuid"])[:64] if data.get("client_uuid") else None
            area = repo.get_user_area(sid, user["id"]) or str(data.get("area") or "")[:40]
            c_pass = _resolve_pass(repo, sess, user, data.get("count_pass"))
            result = register_scan(conn, sess, user, data.get("raw"), qty, cu, area, count_pass=c_pass)
        if result.get("ok") and result.get("status") == "saved":
            events.publish("scan", session_id=sid, item_id=result["item"]["id"])
            if not result.get("name"):
                trigger_async_barcode_lookup(
                    result["item"]["key"],
                    kind_hint=result["item"]["kind"],
                    user_id=user["id"],
                )
        return result

    def scan_batch(self, sid: int, data: dict, user: dict) -> dict:
        """Çevrimdışı birikmiş toplu okutmaları işler."""
        items = data.get("items")
        if not isinstance(items, list) or not items:
            raise ValidationError("items listesi gerekli")
        if len(items) > config.MAX_BATCH_SIZE:
            raise ValidationError(f"Tek seferde en fazla {config.MAX_BATCH_SIZE} okuma gönderilebilir")

        with self._conn() as conn:
            sess = _load_session(conn, sid, user, need_open=True)
            repo = self._repo_cls(conn)
            area = repo.get_user_area(sid, user["id"])
            default_pass = _resolve_pass(repo, sess, user, data.get("count_pass"))
            results, saved, failed = [], 0, 0
            for idx, it in enumerate(items):
                if not isinstance(it, dict) or not it.get("client_uuid"):
                    res = {"ok": False, "status": "rejected", "message": "client_uuid gerekli", "sound": "error"}
                else:
                    try:
                        qty = _parse_qty(it.get("qty"))
                        item_area = area or str(it.get("area") or "")[:40]
                        item_pass = _resolve_pass(repo, sess, user, it.get("count_pass") or default_pass)
                        res = register_scan(
                            conn,
                            sess,
                            user,
                            it.get("raw"),
                            qty,
                            str(it["client_uuid"])[:64],
                            item_area,
                            created_at=_parse_ts(it.get("scanned_at")),
                            count_pass=item_pass,
                        )
                    except ValueError as e:
                        res = {"ok": False, "status": "rejected", "message": str(e), "sound": "error"}
                res["index"] = idx
                res["client_uuid"] = it.get("client_uuid") if isinstance(it, dict) else None
                saved += 1 if res["ok"] else 0
                failed += 0 if res["ok"] else 1
                results.append(res)
        if saved > 0:
            events.publish("scan_batch", session_id=sid, saved=saved)
            for res in results:
                if res.get("ok") and res.get("status") == "saved" and not res.get("name") and res.get("item"):
                    trigger_async_barcode_lookup(
                        res["item"]["key"],
                        kind_hint=res["item"]["kind"],
                        user_id=user["id"],
                    )
        return {"results": results, "saved": saved, "failed": failed}

    @staticmethod
    def build_import_template() -> BytesIO:
        """Örnek Excel sayım şablonunu üretir."""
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
        return buf

    def import_excel_scans(
        self,
        sid: int,
        file_storage,
        *,
        dry_run: bool,
        skip_header_arg: str,
        allow_drug_barcode: bool,
        req_area: str,
        user: dict,
    ) -> dict:
        """Excel/CSV sayım dosyasını ayrıştırır; dry_run'da yazma kilidi açmadan önizler."""
        if not file_storage or not file_storage.filename:
            raise ValidationError("Dosya seçilmedi")

        ro_conn = db.connect()
        try:
            sess = _load_session(ro_conn, sid, user, need_open=True)
        finally:
            ro_conn.close()

        try:
            raw_rows = _read_scan_rows(file_storage.filename, file_storage.read())
        except ValueError as e:
            raise ValidationError(str(e))
        except Exception as e:
            raise ValidationError(f"Dosya okunamadı: {e}")

        if not raw_rows:
            raise ValidationError("Dosyada işlenecek veri satırı bulunamadı")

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
                return {
                    "dry_run": True,
                    "filename": file_storage.filename,
                    "total_rows": 0,
                    "header_skipped": True,
                    "first_row_preview": first_row_preview,
                    "valid_count": 0,
                    "saved": 0,
                    "datamatrix_count": 0,
                    "barcode_count": 0,
                    "barcode_units": 0,
                    "total_units": 0,
                    "warning_count": 0,
                    "error_count": 0,
                    "duplicate_count": 0,
                    "preview_items": [],
                    "errors": [],
                }
            raise ValidationError("Başlık satırı dışında işlenecek veri satırı bulunamadı")

        parsed_rows, raw_keys = _preparse_excel_scan_rows(data_rows)
        ts_now = now_str()

        ro_conn = db.connect()
        try:
            ro_repo = self._repo_cls(ro_conn)
            sess = _load_session(ro_conn, sid, user, need_open=True, repo=ro_repo)
            area = ro_repo.get_user_area(sid, user["id"]) or req_area
            c_pass = _resolve_pass(ro_repo, sess, user)
            alt_map, prod_map, stock_map, existing_serials = ro_repo.load_excel_lookup_maps(
                sess, c_pass, raw_keys
            )
        finally:
            ro_conn.close()

        ev = _evaluate_excel_scans_in_memory(
            parsed_rows,
            sess=sess,
            user=user,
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
            "dry_run": dry_run,
            "filename": file_storage.filename,
            "total_rows": len(data_rows),
            "header_skipped": header_skipped,
            "first_row_preview": first_row_preview,
            "valid_count": ev["saved"],
            "saved": 0 if dry_run else ev["saved"],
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
        if dry_run:
            return payload

        if ev["saved"] == 0:
            raise UnprocessableError(
                "Dosyada sayım listesine eklenecek geçerli satır bulunamadı",
                **payload,
            )

        conn = db.connect()
        try:
            repo = self._repo_cls(conn)
            repo.begin_immediate()
            _load_session(conn, sid, user, need_open=True, repo=repo)

            insert_rows = ev["insert_rows"]
            serial_keys = sorted({row[2] for row in insert_rows if row[4] is not None})
            if serial_keys:
                live_serials = repo.get_existing_serials_for_keys(sid, c_pass, serial_keys)
                if live_serials:
                    filtered = [
                        row for row in insert_rows
                        if row[4] is None or (row[2], row[4]) not in live_serials
                    ]
                    skipped_concurrent = len(insert_rows) - len(filtered)
                    if skipped_concurrent:
                        insert_rows = filtered
                        payload["saved"] = len(insert_rows)
                        payload["valid_count"] = len(insert_rows)
                        payload["duplicate_count"] += skipped_concurrent
                        payload["total_units"] = sum(row[7] for row in insert_rows)
                        payload["datamatrix_count"] = sum(1 for row in insert_rows if row[4] is not None)
                        payload["barcode_count"] = sum(1 for row in insert_rows if row[4] is None)
                        payload["barcode_units"] = sum(row[7] for row in insert_rows if row[4] is None)

            if not insert_rows:
                conn.rollback()
                raise UnprocessableError(
                    "Dosyada sayım listesine eklenecek geçerli satır bulunamadı",
                    **payload,
                )

            repo.bulk_insert_excel_items(insert_rows)
            if ev["new_products"]:
                repo.bulk_insert_missing_products(list(ev["new_products"].items()))
            if ev["upgraded_drug_keys"]:
                repo.bulk_upgrade_drugs([(k,) for k in ev["upgraded_drug_keys"]])
            if area:
                repo.mark_zone_active(sid, area)

            safe_fname = os.path.basename(file_storage.filename)[:80]
            self._audit_cls(conn).record(
                user["id"],
                "excel_sayim_aktarildi",
                f"oturum={sid} dosya={safe_fname} kayit={payload['saved']} adet={payload['total_units']} atlanan={len(ev['errors'])}",
            )
            payload["zones"] = zones_of(conn, sid)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        events.publish("excel_import", session_id=sid, saved=payload["saved"])
        return payload

    def catalog_search(self, sid: int, q: str, user: dict) -> list[dict]:
        """Oturum stok listesi ve ürün kataloğunda ürün arar."""
        if len(q) < 2:
            return []
        folded_q = f"%{_fold_header(q)}%"
        raw_like = f"%{q}%"
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            rows = self._repo_cls(conn).search_catalog(
                sess["stock_import_id"], raw_like, folded_q, _fold_header
            )
        return [
            {
                "key": r["key"],
                "name": r["name"] or "",
                "kind": r["kind"] or "urun",
                "grp": r["grp"] or "",
                "company": r["company"] or "",
            }
            for r in rows
        ]

    def manual_add(self, sid: int, data: dict, user: dict) -> dict:
        """Barkodu okunamayan veya listeden seçilen ürünü manuel ekler."""
        raw_key = str(data.get("key") or "").strip()
        if not raw_key:
            raise ValidationError("Ürün veya barkod seçmelisiniz")

        serial = str(data.get("serial") or "").strip()[:20] or None
        if serial and any(ch.isspace() for ch in serial):
            raise ValidationError("Seri numarası boşluk içeremez")
        lot = str(data.get("lot") or "").strip()[:20] or None

        raw_exp = str(data.get("expiry") or "").strip()
        expiry = None
        if raw_exp:
            try:
                expiry = date.fromisoformat(raw_exp).isoformat()
            except ValueError:
                raise ValidationError("Son kullanma tarihi YYYY-AA-GG biçiminde olmalıdır")

        try:
            qty = 1 if serial else _parse_qty(data.get("qty"))
        except ValueError as e:
            raise ValidationError(str(e))

        with self._conn() as conn:
            sess = _load_session(conn, sid, user, need_open=True)
            repo = self._repo_cls(conn)

            parsed = gs1.parse_scan(raw_key)
            candidate_key = parsed.key if parsed.ok else raw_key
            key, prod = repo.resolve_product(candidate_key)
            if not key or len(key) > 48:
                raise ValidationError("Geçersiz ürün barkodu")

            warnings = ["Manuel giriş (karekodu okunamayan / isimden seçilen kayıt)"]
            if expiry:
                today = date.today()
                if expiry < today.isoformat():
                    if config.EXPIRED_POLICY == "reddet":
                        return {
                            "ok": False,
                            "status": "rejected",
                            "sound": "error",
                            "message": f"SKT geçmiş ({fmt_date_tr(expiry)})",
                            "expiry": expiry,
                        }
                    warnings.append(f"SKT GEÇMİŞ ({fmt_date_tr(expiry)})")
                elif expiry <= (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat():
                    warnings.append(f"SKT yakın ({fmt_date_tr(expiry)})")

            kind = "ilac" if serial else "urun"
            stock = None
            if sess["stock_import_id"]:
                stock = repo.get_stock_item(sess["stock_import_id"], key)
                if not stock:
                    warnings.append("Bu ürün stok listesinde yok")
            name = (
                stock["name"]
                if stock and stock["name"]
                else (prod["name"] if prod and prod["name"] else "")
            )

            area = repo.get_user_area(sid, user["id"]) or str(data.get("area") or "").strip()[:40]
            c_pass = _resolve_pass(repo, sess, user, data.get("count_pass"))
            blind = bool(sess["blind_mode"]) if "blind_mode" in sess.keys() else False
            try:
                item_id = repo.insert_item((
                    sid, user["id"], key, kind, serial, lot, expiry, qty,
                    f"[MANUEL] {key}", area or None, c_pass, None, now_str(),
                ))
            except sqlite3.IntegrityError:
                if serial is not None:
                    dup = repo.find_duplicate_serial(sid, c_pass, key, serial)
                    who = (
                        ""
                        if (blind and user["role"] == "sayimci" and dup and dup["username"] != user["username"])
                        else (f" ({dup['username']}, {dup['created_at']})" if dup else "")
                    )
                    return {
                        "ok": False,
                        "status": "duplicate",
                        "sound": "error",
                        "message": f"Bu seri daha önce okutulmuş{who}",
                        "name": name,
                        "serial": serial,
                    }
                raise

            if area:
                repo.mark_zone_active(sid, area)
            if prod is None:
                repo.ensure_product_exists(key, kind)

            self._audit_cls(conn).record(
                user["id"],
                "manuel_okutma_eklendi",
                f"oturum={sid} #{item_id} {key} adet={qty} seri={serial or '-'}",
            )

            t = repo.get_product_totals(sid, key, user["id"])
            counted = {"product_total": t["total"], "mine": t["mine"]}
            if stock and (user["role"] != "sayimci" or config.SHOW_STOCK_TO_COUNTER):
                counted["stock_qty"] = stock["qty"]

        events.publish("manual_add", session_id=sid, item_id=item_id)
        return {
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
        }

    def undo_last(self, sid: int, user: dict) -> dict:
        """Kullanıcının oturumdaki son okutmasını geri alır."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            repo = self._repo_cls(conn)
            item = repo.get_last_user_item(sid, user["id"])
            if not item:
                raise NotFoundError("Geri alınacak okuma yok")
            _modify_guard(sess, item, user)
            repo.soft_delete_item(item["id"])
            self._audit_cls(conn).record(
                user["id"],
                "okutma_silindi",
                f"oturum={sess['id']} #{item['id']} {item['key']} seri={item['serial']}",
            )
            removed = _item_dict(item)
        events.publish("item_deleted", session_id=sid, item_id=removed["id"])
        return removed

    def delete_item(self, sid: int, iid: int, user: dict) -> None:
        """Belirli bir okutmayı siler."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            repo = self._repo_cls(conn)
            item = repo.get_active_item(sid, iid)
            if not item:
                raise NotFoundError("Okuma bulunamadı")
            _modify_guard(sess, item, user)
            repo.soft_delete_item(item["id"])
            self._audit_cls(conn).record(
                user["id"],
                "okutma_silindi",
                f"oturum={sess['id']} #{item['id']} {item['key']} seri={item['serial']}",
            )
        events.publish("item_deleted", session_id=sid, item_id=iid)

    def edit_item(self, sid: int, iid: int, raw_qty, user: dict) -> int:
        """Seri numarasız ürün okutmasının miktarını günceller."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            repo = self._repo_cls(conn)
            item = repo.get_active_item(sid, iid)
            if not item:
                raise NotFoundError("Okuma bulunamadı")
            if item["kind"] == "ilac":
                raise ValidationError("Seri numaralı ilaç okumasının miktarı değiştirilemez (her biri 1)")
            _modify_guard(sess, item, user)
            try:
                qty = _parse_qty(raw_qty)
            except ValueError as e:
                raise ValidationError(str(e))
            repo.update_item_qty(iid, qty)
            self._audit_cls(conn).record(
                user["id"],
                "okutma_duzeltildi",
                f"oturum={sid} #{iid} {item['key']} {item['qty']} -> {qty}",
            )
        events.publish("item_edited", session_id=sid, item_id=iid, qty=qty)
        return qty

    def list_items(self, sid: int, query_args: dict, user: dict, limit: int, offset: int) -> dict:
        """Oturumdaki okutmaları rol kurallarına göre sayfalı listeler."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            base, base_params, _, _ = _build_items_query(sess, query_args, user)
            repo = self._repo_cls(conn)
            total = repo.count_items_filtered(base, base_params)
            rows = repo.list_items_filtered(base, base_params, limit, offset)
        return {"total": total, "items": [dict(r) for r in rows], "server_time": now_str()}

    def export_items_excel(self, sid: int, query_args: dict, user: dict) -> tuple[BytesIO, str]:
        """Filtrelenmiş okutmaları iki sayfalı Excel çalışma kitabı olarak üretir."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            base, base_params, mine, include_deleted = _build_items_query(sess, query_args, user)
            rows = self._repo_cls(conn).list_items_for_export(base, base_params)
            self._audit_cls(conn).record(
                user["id"],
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
        return buf, fname

    def get_anomalies(self, sid: int, user: dict) -> dict:
        """Oturumdaki şüpheli veya dikkat gerektiren sayım kayıtlarını tespit eder."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            items = _detect_anomalies(conn, sess)
        crit = sum(1 for x in items if x["severity"] == "kritik")
        return {
            "session": {"id": sess["id"], "name": sess["name"], "status": sess["status"]},
            "threshold_high_qty": config.ANOMALY_HIGH_QTY,
            "summary": {"total": len(items), "critical": crit, "warning": len(items) - crit},
            "anomalies": items,
        }

    def get_progress(self, sid: int, user: dict) -> dict:
        """Oturumun canlı ilerleme, kullanıcı, SKT, raf ve anomali özetini döner."""
        with self._conn() as conn:
            sess = _load_session(conn, sid, user)
            repo = self._repo_cls(conn)
            t = repo.get_progress_totals(sid)
            by_kind = repo.get_units_by_kind(sid)

            users = {
                r["id"]: {
                    "id": r["id"],
                    "username": r["username"],
                    "full_name": r["full_name"],
                    "area": r["area"],
                    "scans": 0,
                    "units": 0,
                    "last_scan": None,
                }
                for r in repo.get_assigned_users_progress(sid)
            }
            for r in repo.get_user_scan_stats(sid):
                users.setdefault(
                    r["id"],
                    {"id": r["id"], "username": r["username"], "full_name": r["full_name"], "area": None},
                )
                users[r["id"]].update(scans=r["scans"], units=r["units"], last_scan=r["last_scan"])

            today = date.today()
            soon = (today + timedelta(days=config.EXPIRY_WARN_DAYS)).isoformat()
            exp = repo.get_expiry_stats(sid, today.isoformat(), soon)

            pharmacy = None
            if sess["pharmacy_id"]:
                pr = repo.get_pharmacy_summary(sess["pharmacy_id"])
                if pr:
                    pharmacy = {
                        "id": pr["id"],
                        "name": pr["name"],
                        "district": pr["district"],
                        "pharmacist_name": pr["pharmacist_name"],
                        "phone": pr["phone"],
                        "gln": pr["gln"] or "",
                    }

            zones = zones_of(conn, sid)
            by_pass = repo.get_units_by_pass(sid)
            anomalies = _detect_anomalies(conn, sess)
            out = {
                "session": {
                    "id": sess["id"],
                    "name": sess["name"],
                    "status": sess["status"],
                    "blind_mode": bool(sess["blind_mode"]),
                    "pharmacy": pharmacy,
                },
                "scans": t["scans"],
                "units": t["units"],
                "distinct_products": t["products"],
                "last_scan": t["last_scan"],
                "by_kind": by_kind,
                "by_pass": by_pass,
                "anomaly_count": len(anomalies),
                "critical_anomaly_count": sum(1 for a in anomalies if a["severity"] == "kritik"),
                "users": sorted(users.values(), key=lambda x: -(x["units"] or 0)),
                "expired_scans": exp["expired"],
                "near_expiry_scans": exp["near"],
                "expired_units": exp["expired_units"],
                "near_expiry_units": exp["near_units"],
                "expired_value": round(float(exp["expired_val"] or 0), 2),
                "near_expiry_value": round(float(exp["near_val"] or 0), 2),
                "zones": zones,
                "zones_total": len(zones),
                "zones_completed": sum(1 for z in zones if z["status"] == "tamamlandi"),
            }

            imp = sess["stock_import_id"]
            if imp:
                sp, cs, nis = repo.get_stock_progress_counts(imp, sid)
                out["stock_products"] = sp
                out["counted_of_stock"] = cs
                out["not_in_stock_products"] = nis
        return out
