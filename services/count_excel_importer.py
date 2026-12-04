"""Sayım ekranı Excel/CSV toplu okutma şablonu, önizleme ve içe aktarma yardımcıları."""
import csv
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO, StringIO
import logging
import math
import os
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

import config
import db
import events
import gs1
from core_time import fmt_date_tr, now_str
from services.errors import UnprocessableError, ValidationError
from services.session_service import zones_of
from services.spreadsheet import ALLOWED_EXT, load_xlsx_bytes_readonly, workbook_to_bytes

logger = logging.getLogger("sayim")

EXCEL_ALLOWED_EXT = ALLOWED_EXT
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
        raise ValueError("Yalnızca .xlsx veya .csv dosyaları yüklenebilir")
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

    wb = load_xlsx_bytes_readonly(raw_bytes)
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
    return workbook_to_bytes(wb)


def import_excel_scans(
    service,
    sid: int,
    file_storage,
    *,
    dry_run: bool,
    skip_header_arg: str,
    allow_drug_barcode: bool,
    req_area: str,
    user: dict,
    load_session_fn,
    resolve_pass_fn,
) -> dict:
    """Excel/CSV sayım dosyasını ayrıştırır; dry_run'da yazma kilidi açmadan önizler."""
    if not file_storage or not file_storage.filename:
        raise ValidationError("Dosya seçilmedi")

    with service._conn() as ro_conn:
        sess = load_session_fn(ro_conn, sid, user, need_open=True)

    try:
        raw_rows = _read_scan_rows(file_storage.filename, file_storage.read())
    except ValueError as e:
        raise ValidationError(str(e))
    except Exception:
        logger.exception("Sayım Excel dosyası okunamadı")
        raise ValidationError("Dosya okunamadı; geçerli bir .xlsx veya .csv dosyası yükleyin")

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
        ro_repo = service._repo_cls(ro_conn)
        sess = load_session_fn(ro_conn, sid, user, need_open=True, repo=ro_repo)
        area = ro_repo.get_user_area(sid, user["id"]) or req_area
        c_pass = resolve_pass_fn(ro_repo, sess, user)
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

    with service._conn(immediate=True) as conn:
        repo = service._repo_cls(conn)
        load_session_fn(conn, sid, user, need_open=True, repo=repo)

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
        service._audit_cls(conn).record(
            user["id"],
            "excel_sayim_aktarildi",
            f"oturum={sid} dosya={safe_fname} kayit={payload['saved']} adet={payload['total_units']} atlanan={len(ev['errors'])}",
        )
        payload["zones"] = zones_of(conn, sid)

    events.publish("excel_import", session_id=sid, saved=payload["saved"])
    return payload
