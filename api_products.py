from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO
import os
import re
import uuid

from flask import Blueprint, g, jsonify, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
import pandas as pd

from api_stock import (
    ALLOWED_EXT,
    cell_text,
    clean_barcode,
    cleanup_uploads,
    find_upload,
    fold,
    read_table,
    write_error_report,
)
from common import err, login_required, now, now_str, ok
import config
import db
import gs1

bp = Blueprint("products", __name__, url_prefix="/api/products")

HEADER_FILL = PatternFill("solid", fgColor="1F3864")

CATALOG_FIELDS = {
    "barcode": ["barkod", "barkod no", "gtin", "ean", "urun kodu", "stok kodu", "kod"],
    "name": ["urun adi", "urun ad", "ilac adi", "ilac ad", "stok adi", "ad", "adi", "isim", "urun", "aciklama", "tanim"],
    "company": ["firma", "firma adi", "uretici", "marka", "ruhsat sahibi", "tedarikci", "company"],
    "price": ["fiyat", "fiyati", "psf", "satis fiyati", "birim fiyat", "perakende satis fiyati", "kdv dahil fiyat", "etiket fiyati", "tutar", "price"],
    "group": ["grup", "urun grubu", "kategori", "sinif", "atc", "atc kodu"],
    "kind": ["tur", "turu", "urun turu", "tip", "tipi", "kind"],
    "reg_type": ["recete", "recete turu", "recete tipi", "renkli recete", "mevzuat", "kontrol turu"],
    "cold_chain": ["soguk zincir", "soguk", "isi takip", "buzdolabi"],
    "alt_barcode": ["alternatif barkod", "barkod 2", "ikinci barkod", "alt barkod"],
}

REG_TYPES = ("normal", "kirmizi", "yesil", "mor", "turuncu", "kontrole_tabi")
REG_LABELS = {
    "normal": "Normal",
    "kirmizi": "Kırmızı Reçete",
    "yesil": "Yeşil Reçete",
    "mor": "Mor Reçete",
    "turuncu": "Turuncu Reçete",
    "kontrole_tabi": "Kontrole Tabi",
}

_KIND_DRUG = {"ilac", "drug", "receteli", "karekod", "karekodlu"}
_KIND_PROD = {"urun", "product", "otc", "itriyat", "dermokozmetik", "medikal", "diger"}
_FIELD_WEIGHTS = {"barcode": 100, "name": 30, "price": 30}


# ---------------------------------------------------------------- yardımcılar
def _barcodes_map(conn, keys):
    out = {k: [] for k in keys}
    for idx in range(0, len(keys), 500):
        chunk = keys[idx:idx + 500]
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT barcode, key FROM product_barcodes WHERE key IN ({ph}) ORDER BY barcode",
            chunk,
        ):
            out[r["key"]].append(r["barcode"])
    return out


def _product_dict(r, barcodes):
    keys = r.keys()
    return {
        "key": r["key"],
        "name": r["name"] or "",
        "kind": r["kind"],
        "grp": r["grp"] or "",
        "company": r["company"] or "",
        "price": r["price"],
        "price_updated_at": r["price_updated_at"] or "",
        "reg_type": (r["reg_type"] if "reg_type" in keys and r["reg_type"] else "normal"),
        "cold_chain": bool(r["cold_chain"]) if "cold_chain" in keys else False,
        "created_at": r["created_at"],
        "barcodes": barcodes,
    }


def _build_filter(q: str, kind: str, has_price: str, reg_type: str = "", cold_chain: str = "", special: str = ""):
    where, params = [], []
    if kind in ("ilac", "urun"):
        where.append("p.kind = ?")
        params.append(kind)
    if has_price == "1":
        where.append("p.price IS NOT NULL")
    elif has_price == "0":
        where.append("p.price IS NULL")
    if reg_type in REG_TYPES:
        where.append("p.reg_type = ?")
        params.append(reg_type)
    if cold_chain == "1":
        where.append("p.cold_chain = 1")
    elif cold_chain == "0":
        where.append("p.cold_chain = 0")
    if special == "1":
        where.append("(p.reg_type <> 'normal' OR p.cold_chain = 1)")
    if q:
        like = f"%{q}%"
        where.append(
            "(p.key LIKE ? OR p.name LIKE ? OR p.grp LIKE ? OR p.company LIKE ? "
            "OR EXISTS (SELECT 1 FROM product_barcodes pb WHERE pb.key = p.key AND pb.barcode LIKE ?))"
        )
        params.extend([like, like, like, like, like])
    w_sql = ("WHERE " + " AND ".join(where)) if where else ""
    return w_sql, params


def _parse_decimal(v, empty_msg="Değer boş"):
    if isinstance(v, bool):
        raise ValueError("Geçersiz sayı")
    if v is None or (isinstance(v, float) and pd.isna(v)):
        raise ValueError(empty_msg)
    s = re.sub(r"(?:₺|\b(?:tl|try)\b)", "", str(v), flags=re.IGNORECASE).strip()
    s = s.replace(" ", "")
    if not s or s.lower() in ("nan", "nat", "none"):
        raise ValueError(empty_msg)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if s.count(",") > 1 else s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Sayı geçersiz: {v}")
    if not d.is_finite():
        raise ValueError(f"Sayı geçersiz: {v}")
    return d


def _parse_price(v, allow_empty=True):
    if isinstance(v, bool):
        raise ValueError("Fiyat sayı olmalıdır")
    if v is None or (isinstance(v, float) and pd.isna(v)):
        if allow_empty:
            return None
        raise ValueError("Fiyat boş")
    raw_clean = re.sub(r"(?:₺|\b(?:tl|try)\b)", "", str(v), flags=re.IGNORECASE).strip()
    if not raw_clean or raw_clean.lower() in ("nan", "nat", "none"):
        if allow_empty:
            return None
        raise ValueError("Fiyat boş")
    d = _parse_decimal(raw_clean, "Fiyat boş")
    if d < 0:
        raise ValueError("Fiyat negatif olamaz")
    return float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _parse_kind(v):
    txt = fold(cell_text(v))
    if not txt:
        return None
    if txt in _KIND_DRUG:
        return "ilac"
    if txt in _KIND_PROD:
        return "urun"
    return None


def _parse_reg_type(v):
    txt = fold(cell_text(v))
    if not txt:
        return None
    if txt in ("normal", "beyaz", "beyaz recete", "standart"):
        return "normal"
    if "kirmizi" in txt or "uyusturucu" in txt:
        return "kirmizi"
    if "yesil" in txt or "psikotrop" in txt:
        return "yesil"
    if "mor" in txt:
        return "mor"
    if "turuncu" in txt:
        return "turuncu"
    if "kontrol" in txt:
        return "kontrole_tabi"
    return None


def _parse_cold_chain(v):
    if isinstance(v, bool):
        return 1 if v else 0
    txt = fold(cell_text(v))
    if not txt:
        return None
    if txt in ("1", "evet", "true", "var", "soguk", "soguk zincir", "+", "x"):
        return 1
    if txt in ("0", "hayir", "false", "yok", "-"):
        return 0
    return None


def _prices_equal(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return round(float(a), 2) == round(float(b), 2)


def _guess_mapping(headers):
    folded = [fold(h) for h in headers]
    mapping, used = {}, set()
    for field, syns in CATALOG_FIELDS.items():
        for i, h in enumerate(folded):
            if i not in used and h in syns:
                mapping[field] = i
                used.add(i)
                break
    for field, syns in CATALOG_FIELDS.items():
        if field in mapping:
            continue
        for i, h in enumerate(folded):
            if i in used or not h:
                continue
            if any(len(s) >= 4 and s in h for s in syns):
                mapping[field] = i
                used.add(i)
                break
    return mapping


def _trim_trailing_empty_cols(rows):
    last_col = 0
    for row in rows:
        for idx in range(len(row) - 1, -1, -1):
            if cell_text(row[idx]) != "":
                if idx > last_col:
                    last_col = idx
                break
    keep = max(last_col + 1, 1)
    return [[cell_text(r[i]) if i < len(r) else "" for i in range(keep)] for r in rows]


def _guess_header_and_mapping(sample_rows):
    best = None
    for i, row in enumerate(sample_rows[:20]):
        mp = _guess_mapping(row)
        score = sum(_FIELD_WEIGHTS.get(k, 10) for k in mp)
        if best is None or score > best[0]:
            best = (score, i, row, mp)
    if best and best[0] > 0:
        return best[1] + 1, best[2], best[3]
    for i, row in enumerate(sample_rows[:20]):
        texts = [v for v in row if v and not re.fullmatch(r"[\d.,\-\s]+", v)]
        if len(texts) >= 2:
            return i + 1, row, _guess_mapping(row)
    first = sample_rows[0] if sample_rows else [""]
    return 1, first, _guess_mapping(first)


def _read_excel_rows(ws, max_rows):
    out = []
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if idx >= max_rows:
            break
        out.append(list(row))
    return _trim_trailing_empty_cols(out) if out else [[""]]


def _inspect_csv(path, header_row):
    df = read_table(path)
    if df.empty:
        raise ValueError("Dosya boş")
    take = max(20, config.PREVIEW_ROWS, (header_row or 1) + 5)
    raw_rows = [[cell_text(x) for x in r] for r in df.iloc[:take].values.tolist()]
    trimmed = _trim_trailing_empty_cols(raw_rows)
    if header_row is not None:
        if header_row < 1 or header_row > len(df):
            raise ValueError(f"Başlık satırı 1-{len(df)} arasında olmalıdır")
        headers = trimmed[header_row - 1]
        mapping = _guess_mapping(headers)
    else:
        header_row, headers, mapping = _guess_header_and_mapping(trimmed)
    display_len = max(config.PREVIEW_ROWS, min(len(trimmed), header_row + 5))
    return {
        "sheets": [{"name": "CSV", "rows": len(df)}],
        "sheet_name": "CSV",
        "total_rows": len(df),
        "header_row": header_row,
        "headers": headers,
        "mapping": mapping,
        "sample": trimmed[:display_len],
    }


def _inspect_excel(path, sheet_name, header_row):
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if not wb.sheetnames:
            raise ValueError("Excel dosyasında sayfa bulunamadı")
        if sheet_name is not None and sheet_name not in wb.sheetnames:
            raise ValueError("Seçilen sayfa bulunamadı")

        scan_limit = max(20, config.PREVIEW_ROWS)
        sheets_meta = []
        best_sheet = None
        for sn in wb.sheetnames:
            ws = wb[sn]
            sample = _read_excel_rows(ws, scan_limit)
            approx_rows = ws.max_row if isinstance(ws.max_row, int) and ws.max_row > 0 else len(sample)
            hr, hdrs, mp = _guess_header_and_mapping(sample)
            score = sum(_FIELD_WEIGHTS.get(k, 10) for k in mp) + (min(approx_rows, 100000) / 100000.0 if approx_rows else 0.0)
            sheets_meta.append({"name": sn, "rows": approx_rows})
            cand = (score, sn, approx_rows, hr, hdrs, mp, sample)
            if sheet_name == sn or (sheet_name is None and (best_sheet is None or score > best_sheet[0])):
                best_sheet = cand

        _, chosen_name, approx_rows, hr, headers, mapping, sample = best_sheet
        if header_row is not None:
            if header_row < 1 or (approx_rows and header_row > approx_rows):
                raise ValueError(f"Başlık satırı geçersiz (toplam {approx_rows} satır)")
            ws = wb[chosen_name]
            sample = _read_excel_rows(ws, max(config.PREVIEW_ROWS, header_row + 5))
            if header_row > len(sample):
                raise ValueError(f"Başlık satırı boş alanda ({header_row})")
            hr = header_row
            headers = sample[hr - 1]
            mapping = _guess_mapping(headers)
        else:
            sample = sample[:max(config.PREVIEW_ROWS, min(len(sample), hr + 5))]

        return {
            "sheets": sheets_meta,
            "sheet_name": chosen_name,
            "total_rows": approx_rows,
            "header_row": hr,
            "headers": headers,
            "mapping": mapping,
            "sample": sample,
        }
    finally:
        wb.close()


def _inspect_file(path, sheet_name=None, header_row=None):
    if header_row is not None:
        try:
            header_row = int(header_row)
        except (TypeError, ValueError):
            raise ValueError("Geçersiz başlık satırı")
    if path.lower().endswith(".csv"):
        return _inspect_csv(path, header_row)
    return _inspect_excel(path, sheet_name, header_row)


def _iter_sheet_rows(path, sheet_name, header_row):
    if path.lower().endswith(".csv"):
        df = read_table(path)
        for i in range(header_row, len(df)):
            yield i + 1, df.iloc[i].tolist()
        return

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name:
            if sheet_name not in wb.sheetnames:
                raise ValueError("Seçilen sayfa bulunamadı")
            ws = wb[sheet_name]
        else:
            ws = wb.active
        for xl, row in enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1):
            yield xl, row
    finally:
        wb.close()


def _resolve_col_map(mapping):
    cols = {}
    for field in CATALOG_FIELDS:
        raw = mapping.get(field)
        if raw is None or raw == "":
            cols[field] = None
            continue
        try:
            idx = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"Geçersiz sütun seçimi: {field}")
        if idx < 0:
            raise ValueError(f"Geçersiz sütun seçimi: {field}")
        cols[field] = idx
    return cols


def _cell_at(row, idx):
    return row[idx] if idx is not None and idx < len(row) else None


def _parse_import_rows(path, sheet_name, header_row, cols, mode, existing, alt_to_key):
    entries, errors, warnings = {}, [], []
    dup_count, processed_rows = 0, 0
    c_bc, c_name, c_comp = cols["barcode"], cols["name"], cols["company"]
    c_price, c_grp, c_kind, c_alt = cols["price"], cols["group"], cols["kind"], cols["alt_barcode"]
    c_reg, c_cold = cols.get("reg_type"), cols.get("cold_chain")

    for xl, row in _iter_sheet_rows(path, sheet_name, header_row):
        bc_raw = _cell_at(row, c_bc)
        name_raw = _cell_at(row, c_name)
        comp_raw = _cell_at(row, c_comp)
        price_raw = _cell_at(row, c_price)
        if (
            cell_text(bc_raw) == ""
            and cell_text(name_raw) == ""
            and cell_text(comp_raw) == ""
            and cell_text(price_raw) == ""
        ):
            continue

        processed_rows += 1
        bc_text = clean_barcode(bc_raw)
        res = gs1.parse_scan(bc_text) if bc_text else None
        if res is None or not res.ok:
            errors.append({
                "row": xl,
                "barcode": bc_text,
                "reason": (res.error if res else "Barkod boş") or "Barkod geçersiz",
            })
            continue

        key = alt_to_key.get(res.key, res.key)
        try:
            price = _parse_price(price_raw, allow_empty=(mode == "upsert")) if c_price is not None else None
        except ValueError as e:
            errors.append({"row": xl, "barcode": bc_text, "reason": str(e)})
            continue

        name = cell_text(name_raw) if c_name is not None else ""
        company = cell_text(comp_raw) if c_comp is not None else ""
        grp = cell_text(_cell_at(row, c_grp)) if c_grp is not None else ""
        kind_val = _parse_kind(_cell_at(row, c_kind)) if c_kind is not None else None
        reg_val = _parse_reg_type(_cell_at(row, c_reg)) if c_reg is not None else None
        cold_val = _parse_cold_chain(_cell_at(row, c_cold)) if c_cold is not None else None

        alt = None
        if c_alt is not None:
            alt_text = clean_barcode(_cell_at(row, c_alt))
            if alt_text:
                ar = gs1.parse_scan(alt_text)
                if ar.ok and ar.key != key:
                    alt = ar.key

        if key in entries:
            dup_count += 1
            cur = entries[key]
            cur["name"] = name or cur["name"]
            cur["company"] = company or cur["company"]
            cur["grp"] = grp or cur["grp"]
            cur["alt"] = alt or cur["alt"]
            if price is not None:
                cur["price"] = price
            if kind_val:
                cur["kind"] = kind_val
            if reg_val:
                cur["reg_type"] = reg_val
            if cold_val is not None:
                cur["cold_chain"] = cold_val
        else:
            entries[key] = {
                "row": xl,
                "name": name,
                "company": company,
                "grp": grp,
                "price": price,
                "kind": kind_val,
                "reg_type": reg_val,
                "cold_chain": cold_val,
                "alt": alt,
            }

        if res.warnings:
            warnings.append({"row": xl, "barcode": bc_text, "warnings": list(res.warnings)})

    return entries, errors, warnings, dup_count, processed_rows


def _build_import_plan(entries, existing, mode, default_kind, ts):
    new_rows, update_rows, alt_candidates = [], [], []
    not_found, preview_changes = [], []
    new_keys = set()
    new_count = update_count = price_changed_count = unchanged_count = not_found_count = 0

    for key, ent in entries.items():
        old = existing.get(key)
        if old is None:
            if mode == "price_only":
                not_found_count += 1
                if len(not_found) < 50:
                    not_found.append({"row": ent["row"], "barcode": key, "name": ent["name"], "price": ent["price"]})
                continue
            final_kind = ent["kind"] or default_kind
            final_reg = ent["reg_type"] or "normal"
            final_cold = int(ent["cold_chain"]) if ent["cold_chain"] is not None else 0
            new_price = ent["price"]
            p_ts = ts if new_price is not None else None
            new_rows.append((key, ent["name"] or None, final_kind, ent["grp"] or None, ent["company"] or None, new_price, p_ts, final_reg, final_cold))
            new_keys.add(key)
            new_count += 1
            if new_price is not None:
                price_changed_count += 1
            if ent["alt"]:
                alt_candidates.append((ent["alt"], key))
            if len(preview_changes) < 15:
                preview_changes.append({
                    "key": key,
                    "name": ent["name"] or key,
                    "action": "new",
                    "old_price": None,
                    "new_price": new_price,
                })
            continue

        new_price = ent["price"] if ent["price"] is not None else old["price"]
        price_changed = ent["price"] is not None and not _prices_equal(old["price"], new_price)
        if price_changed:
            price_changed_count += 1

        if mode == "price_only":
            if price_changed:
                update_rows.append((new_price, ts, key))
                update_count += 1
                if len(preview_changes) < 15:
                    preview_changes.append({
                        "key": key,
                        "name": old["name"] or ent["name"] or key,
                        "action": "price",
                        "old_price": old["price"],
                        "new_price": new_price,
                    })
            else:
                unchanged_count += 1
            continue

        old_reg = old["reg_type"] or "normal"
        old_cold = int(old["cold_chain"] or 0)
        new_name = ent["name"] or (old["name"] or "")
        new_company = ent["company"] or (old["company"] or "")
        new_grp = ent["grp"] or (old["grp"] or "")
        new_kind = ent["kind"] or ("ilac" if default_kind == "ilac" else old["kind"])
        new_reg = ent["reg_type"] or old_reg
        new_cold = int(ent["cold_chain"]) if ent["cold_chain"] is not None else old_cold
        p_ts = ts if price_changed else old["price_updated_at"]
        changed = (
            price_changed
            or new_name != (old["name"] or "")
            or new_company != (old["company"] or "")
            or new_grp != (old["grp"] or "")
            or new_kind != old["kind"]
            or new_reg != old_reg
            or new_cold != old_cold
        )
        if changed:
            update_rows.append((new_name or None, new_kind, new_grp or None, new_company or None, new_price, p_ts, new_reg, new_cold, key))
            update_count += 1
            if len(preview_changes) < 15:
                preview_changes.append({
                    "key": key,
                    "name": new_name or key,
                    "action": "price" if price_changed else "update",
                    "old_price": old["price"],
                    "new_price": new_price,
                })
        else:
            unchanged_count += 1

        if ent["alt"]:
            alt_candidates.append((ent["alt"], key))

    alt_rows = [
        (alt_bc, key)
        for alt_bc, key in alt_candidates
        if alt_bc not in existing and alt_bc not in new_keys
    ]
    return {
        "new_rows": new_rows,
        "update_rows": update_rows,
        "alt_rows": alt_rows,
        "counts": {
            "new_count": new_count,
            "update_count": update_count,
            "price_changed_count": price_changed_count,
            "unchanged_count": unchanged_count,
            "not_found_count": not_found_count,
        },
        "not_found": not_found,
        "preview_changes": preview_changes,
    }


# ---------------------------------------------------------------- uç noktalar
@bp.get("")
@login_required("admin", "yetkili")
def list_products():
    q = (request.args.get("q") or "").strip()
    kind = request.args.get("kind") or ""
    has_price = request.args.get("has_price") or ""
    reg_type = request.args.get("reg_type") or ""
    cold_chain = request.args.get("cold_chain") or ""
    special = request.args.get("special") or ""
    limit = min(max(request.args.get("limit", 100, type=int), 1), 500)
    offset = max(request.args.get("offset", 0, type=int), 0)

    w_sql, params = _build_filter(q, kind, has_price, reg_type=reg_type, cold_chain=cold_chain, special=special)
    with db.get_conn() as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM products p {w_sql}", params).fetchone()[0]
        priced_total = conn.execute("SELECT COUNT(*) FROM products WHERE price IS NOT NULL").fetchone()[0]
        special_total = conn.execute(
            "SELECT COUNT(*) FROM products WHERE reg_type <> 'normal' OR cold_chain = 1"
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT p.key, p.name, p.kind, p.grp, p.company, p.price, p.price_updated_at, "
            f"p.reg_type, p.cold_chain, p.created_at "
            f"FROM products p {w_sql} "
            "ORDER BY COALESCE(NULLIF(p.name,''), p.key), p.key LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()
        bmap = _barcodes_map(conn, [r["key"] for r in rows])
        items = [_product_dict(r, bmap.get(r["key"], [])) for r in rows]
    return ok(total=total, priced_total=priced_total, special_total=special_total, items=items)


@bp.post("")
@login_required("admin", "yetkili")
def create_product():
    d = request.get_json(silent=True) or {}
    raw_bc = (d.get("barcode") or "").strip()
    name = (d.get("name") or "").strip()
    kind = d.get("kind") or "urun"
    grp = (d.get("grp") or "").strip()
    company = (d.get("company") or "").strip()
    alt_raw = (d.get("alt_barcode") or "").strip()
    reg_type = (d.get("reg_type") or "normal").strip()
    cold_chain = 1 if d.get("cold_chain") in (True, 1, "1", "true", "evet") else 0

    if not raw_bc:
        return err("Barkod zorunludur")
    if not name:
        return err("Ürün adı zorunludur")
    if kind not in ("ilac", "urun"):
        return err("Geçersiz ürün türü (ilac veya urun olmalı)")
    if reg_type not in REG_TYPES:
        return err("Geçersiz reçete / mevzuat sınıfı")

    res = gs1.parse_scan(clean_barcode(raw_bc))
    if not res.ok:
        return err(res.error or "Geçersiz barkod")
    key = res.key

    try:
        price = _parse_price(d.get("price"), allow_empty=True) if "price" in d else None
    except ValueError as e:
        return err(str(e))

    alt_key = None
    if alt_raw:
        ar = gs1.parse_scan(clean_barcode(alt_raw))
        if not ar.ok:
            return err(ar.error or "Geçersiz alternatif barkod")
        if ar.key == key:
            return err("Alternatif barkod ana barkodla aynı olamaz")
        alt_key = ar.key

    ts = now_str()
    p_ts = ts if price is not None else None
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM products WHERE key=?", (key,)).fetchone():
            return err("Bu barkoda sahip ürün zaten kayıtlı", 409)
        if conn.execute("SELECT 1 FROM product_barcodes WHERE barcode=?", (key,)).fetchone():
            return err("Bu barkod başka bir ürüne alternatif barkod olarak tanımlı", 409)
        if alt_key:
            if conn.execute("SELECT 1 FROM products WHERE key=?", (alt_key,)).fetchone():
                return err("Alternatif barkod başka bir ana ürün olarak kayıtlı", 409)
            if conn.execute("SELECT 1 FROM product_barcodes WHERE barcode=?", (alt_key,)).fetchone():
                return err("Bu alternatif barkod başka bir ürüne bağlı", 409)

        conn.execute(
            "INSERT INTO products(key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (key, name, kind, grp or None, company or None, price, p_ts, reg_type, cold_chain),
        )
        if alt_key:
            conn.execute("INSERT INTO product_barcodes(barcode, key) VALUES (?,?)", (alt_key, key))
        db.audit(conn, g.user["id"], "urun_eklendi", f"{key} ({kind}, {reg_type})")
        created = conn.execute(
            "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, created_at "
            "FROM products WHERE key=?",
            (key,),
        ).fetchone()
        bmap = _barcodes_map(conn, [key])
    return ok(product=_product_dict(created, bmap.get(key, []))), 201


@bp.patch("/<path:key>")
@login_required("admin", "yetkili")
def update_product(key):
    d = request.get_json(silent=True) or {}
    with db.get_conn() as conn:
        p = conn.execute(
            "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, created_at "
            "FROM products WHERE key=?",
            (key,),
        ).fetchone()
        if not p:
            return err("Ürün bulunamadı", 404)

        name = (d.get("name") if "name" in d else p["name"])
        name = (name or "").strip()
        kind = d.get("kind", p["kind"])
        if kind not in ("ilac", "urun"):
            return err("Geçersiz ürün türü (ilac veya urun olmalı)")
        reg_type = (d.get("reg_type") if "reg_type" in d else (p["reg_type"] or "normal"))
        reg_type = (reg_type or "normal").strip()
        if reg_type not in REG_TYPES:
            return err("Geçersiz reçete / mevzuat sınıfı")
        if "cold_chain" in d:
            cold_chain = 1 if d.get("cold_chain") in (True, 1, "1", "true", "evet") else 0
        else:
            cold_chain = int(p["cold_chain"] or 0)
        grp = (d.get("grp") if "grp" in d else p["grp"])
        grp = (grp or "").strip()
        company = (d.get("company") if "company" in d else p["company"])
        company = (company or "").strip()

        price = p["price"]
        price_updated_at = p["price_updated_at"]
        if "price" in d:
            try:
                next_price = _parse_price(d.get("price"), allow_empty=True)
            except ValueError as e:
                return err(str(e))
            if next_price is None:
                price = None
                price_updated_at = None
            elif not _prices_equal(price, next_price):
                price = next_price
                price_updated_at = now_str()

        conn.execute(
            "UPDATE products SET name=?, kind=?, grp=?, company=?, price=?, price_updated_at=?, "
            "reg_type=?, cold_chain=? WHERE key=?",
            (name or None, kind, grp or None, company or None, price, price_updated_at, reg_type, cold_chain, key),
        )

        add_bc = (d.get("add_barcode") or "").strip()
        if add_bc:
            res = gs1.parse_scan(add_bc)
            if not res.ok:
                return err(res.error or "Geçersiz alternatif barkod")
            bc_key = res.key
            if bc_key == key:
                return err("Alternatif barkod ana barkodla aynı olamaz")
            if conn.execute("SELECT 1 FROM products WHERE key=?", (bc_key,)).fetchone():
                return err("Bu barkod başka bir ana ürün olarak kayıtlı", 409)
            existing = conn.execute(
                "SELECT key FROM product_barcodes WHERE barcode=?", (bc_key,)
            ).fetchone()
            if existing and existing["key"] != key:
                return err("Bu alternatif barkod başka bir ürüne bağlı", 409)
            conn.execute(
                "INSERT OR IGNORE INTO product_barcodes(barcode, key) VALUES (?,?)",
                (bc_key, key),
            )

        rem_bc = (d.get("remove_barcode") or "").strip()
        if rem_bc:
            conn.execute("DELETE FROM product_barcodes WHERE barcode=? AND key=?", (rem_bc, key))

        db.audit(conn, g.user["id"], "urun_guncellendi", f"{key} ({kind}, {reg_type})")
        updated = conn.execute(
            "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, created_at "
            "FROM products WHERE key=?",
            (key,),
        ).fetchone()
        bmap = _barcodes_map(conn, [key])
    return ok(product=_product_dict(updated, bmap.get(key, [])))


@bp.delete("/<path:key>")
@login_required("admin", "yetkili")
def delete_product(key):
    with db.get_conn() as conn:
        p = conn.execute("SELECT key, name FROM products WHERE key=?", (key,)).fetchone()
        if not p:
            return err("Ürün bulunamadı", 404)
        conn.execute("DELETE FROM products WHERE key=?", (key,))
        db.audit(conn, g.user["id"], "urun_silindi", f"{key} ({p['name'] or '-'})")
    return ok(deleted=key)


@bp.post("/bulk-delete")
@login_required("admin", "yetkili")
def bulk_delete_products():
    d = request.get_json(silent=True) or {}
    raw_keys = d.get("keys")
    if not isinstance(raw_keys, list) or not raw_keys:
        return err("Silinecek ürün listesi zorunludur")

    keys = []
    seen = set()
    for item in raw_keys:
        if not isinstance(item, str):
            return err("Geçersiz ürün anahtarı")
        k = item.strip()
        if not k or k in seen:
            continue
        seen.add(k)
        keys.append(k)
        if len(keys) > 500:
            return err("Tek seferde en fazla 500 ürün silinebilir")

    if not keys:
        return err("Silinecek geçerli ürün anahtarı bulunamadı")

    deleted_count = 0
    with db.get_conn() as conn:
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            cur = conn.execute(f"DELETE FROM products WHERE key IN ({ph})", chunk)
            deleted_count += cur.rowcount
        if deleted_count == 0:
            return err("Silinecek kayıtlı ürün bulunamadı", 404)
        db.audit(conn, g.user["id"], "urun_toplu_silindi", f"{deleted_count} ürün")
    return ok(deleted=deleted_count)


@bp.post("/import/preview")
@login_required("admin", "yetkili")
def import_preview():
    f = request.files.get("file")
    if f is not None:
        if not f.filename:
            return err("Dosya seçilmedi")
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in ALLOWED_EXT:
            return err("Yalnızca .xlsx, .xlsm veya .csv dosyaları yüklenebilir")

        cleanup_uploads()
        file_id = uuid.uuid4().hex
        path = os.path.join(config.UPLOAD_DIR, file_id + ext)
        f.save(path)
        try:
            info = _inspect_file(path)
        except ValueError as e:
            try:
                os.remove(path)
            except OSError:
                pass
            return err(str(e))
        except Exception as e:
            try:
                os.remove(path)
            except OSError:
                pass
            return err(f"Dosya okunamadı: {e}")
        return ok(file_id=file_id, filename=f.filename, **info)

    d = request.get_json(silent=True) or {}
    file_id = d.get("file_id")
    path = find_upload(file_id)
    if not path:
        return err("Dosya bulunamadı veya süresi doldu; yeniden yükleyin", 404)
    try:
        info = _inspect_file(path, sheet_name=d.get("sheet_name"), header_row=d.get("header_row"))
    except ValueError as e:
        return err(str(e))
    except Exception as e:
        return err(f"Sayfa okunamadı: {e}")
    return ok(file_id=file_id, **info)


@bp.post("/import")
@login_required("admin", "yetkili")
def import_catalog():
    d = request.get_json(silent=True) or {}
    file_id = d.get("file_id")
    path = find_upload(file_id)
    if not path:
        return err("Dosya bulunamadı veya süresi doldu; yeniden yükleyin", 404)

    mode = d.get("mode") or "upsert"
    if mode not in ("upsert", "price_only"):
        return err("Geçersiz aktarım modu")
    default_kind = d.get("default_kind") or "urun"
    if default_kind not in ("ilac", "urun"):
        return err("Geçersiz varsayılan ürün türü")
    try:
        header_row = int(d.get("header_row") or 1)
    except (TypeError, ValueError):
        return err("Geçersiz başlık satırı")
    if header_row < 1:
        return err("Başlık satırı en az 1 olmalıdır")

    try:
        cols = _resolve_col_map(d.get("mapping") or {})
    except ValueError as e:
        return err(str(e))

    if cols["barcode"] is None:
        return err("Barkod sütunu zorunludur")
    if mode == "price_only" and cols["price"] is None:
        return err("Sadece fiyat güncelleme modunda Fiyat sütunu zorunludur")
    if mode == "upsert" and not any(
        cols[k] is not None for k in ("name", "price", "company", "group", "kind", "reg_type", "cold_chain", "alt_barcode")
    ):
        return err("Barkod dışında en az bir bilgi sütunu (Ürün Adı, Fiyat, Firma vb.) seçin")

    with db.get_conn() as conn:
        existing = {
            r["key"]: r
            for r in conn.execute(
                "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain FROM products"
            ).fetchall()
        }
        alt_to_key = {
            r["barcode"]: r["key"]
            for r in conn.execute("SELECT barcode, key FROM product_barcodes").fetchall()
        }

    try:
        entries, errors, warnings, dup_count, processed_rows = _parse_import_rows(
            path, d.get("sheet_name"), header_row, cols, mode, existing, alt_to_key
        )
    except ValueError as e:
        return err(str(e))
    except Exception as e:
        return err(f"Dosya işlenemedi: {e}")

    ts = now_str()
    plan = _build_import_plan(entries, existing, mode, default_kind, ts)
    c = plan["counts"]
    summary = {
        "mode": mode,
        "total_rows": processed_rows,
        "valid_rows": len(entries),
        "new_count": c["new_count"],
        "update_count": c["update_count"],
        "price_changed_count": c["price_changed_count"],
        "unchanged_count": c["unchanged_count"],
        "not_found_count": c["not_found_count"],
        "not_found": plan["not_found"],
        "duplicates_in_file": dup_count,
        "error_count": len(errors),
        "errors": errors[:config.ERROR_REPORT_LIMIT],
        "warning_count": len(warnings),
        "warnings": warnings[:config.ERROR_REPORT_LIMIT],
        "preview_changes": plan["preview_changes"],
    }
    if errors:
        write_error_report(file_id, errors)
        summary["error_report"] = f"/api/products/import/error-report/{file_id}"

    if d.get("dry_run"):
        return ok(dry_run=True, **summary)
    if errors and not d.get("skip_errors"):
        return jsonify({
            "ok": False,
            "error": "Hatalı satırlar var; düzeltin veya 'hatalıları atla' seçeneğini kullanın",
            **summary,
        }), 422
    if mode == "price_only" and (c["update_count"] + c["unchanged_count"]) == 0:
        return err("Katalogla eşleşen ürün bulunamadı")
    if mode == "upsert" and not entries:
        return err("İçe aktarılacak geçerli satır yok")

    with db.get_conn() as conn:
        if plan["new_rows"]:
            conn.executemany(
                "INSERT INTO products(key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                plan["new_rows"],
            )
        if plan["update_rows"]:
            if mode == "price_only":
                conn.executemany(
                    "UPDATE products SET price=?, price_updated_at=? WHERE key=?",
                    plan["update_rows"],
                )
            else:
                conn.executemany(
                    "UPDATE products SET name=?, kind=?, grp=?, company=?, price=?, price_updated_at=?, "
                    "reg_type=?, cold_chain=? WHERE key=?",
                    plan["update_rows"],
                )
        if plan["alt_rows"]:
            conn.executemany(
                "INSERT OR IGNORE INTO product_barcodes(barcode, key) VALUES (?,?)",
                plan["alt_rows"],
            )
        audit_action = "toplu_fiyat_yuklendi" if mode == "price_only" else "katalog_ice_aktarildi"
        db.audit(
            conn,
            g.user["id"],
            audit_action,
            f"yeni={c['new_count']} guncellenen={c['update_count']} fiyat_degisen={c['price_changed_count']}",
        )

    try:
        os.remove(path)
    except OSError:
        pass
    return ok(**summary)


@bp.get("/import/error-report/<file_id>")
@login_required("admin", "yetkili")
def import_error_report(file_id):
    if not re.fullmatch(r"[0-9a-f]{32}", file_id):
        return err("Geçersiz kimlik", 400)
    p = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
    if not os.path.exists(p):
        return err("Rapor bulunamadı", 404)
    return send_file(p, as_attachment=True, download_name="katalog_hatali_satirlar.xlsx")


@bp.get("/export")
@login_required("admin", "yetkili")
def export_products():
    q = (request.args.get("q") or "").strip()
    kind = request.args.get("kind") or ""
    has_price = request.args.get("has_price") or ""
    reg_type = request.args.get("reg_type") or ""
    cold_chain = request.args.get("cold_chain") or ""
    special = request.args.get("special") or ""
    w_sql, params = _build_filter(q, kind, has_price, reg_type=reg_type, cold_chain=cold_chain, special=special)

    with db.get_conn() as conn:
        rows = conn.execute(
            f"SELECT p.key, p.name, p.kind, p.grp, p.company, "
            f"p.reg_type, p.cold_chain "
            f"FROM products p {w_sql} "
            "ORDER BY COALESCE(NULLIF(p.name,''), p.key), p.key",
            params,
        ).fetchall()
        bmap = _barcodes_map(conn, [r["key"] for r in rows])

    wb = Workbook()
    ws = wb.active
    ws.title = "Ürün Kataloğu"
    headers = [
        "Barkod", "Ürün Adı", "Firma", "Grup", "Tür",
        "Alternatif Barkodlar", "Reçete / Mevzuat", "Soğuk Zincir",
    ]
    widths = [18, 44, 30, 18, 10, 26, 18, 14]
    ws.append(headers)
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = HEADER_FILL
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = "A2"

    for r in rows:
        alts = ", ".join(bmap.get(r["key"], []))
        reg_lbl = REG_LABELS.get(r["reg_type"] or "normal", r["reg_type"] or "Normal")
        ws.append([
            r["key"],
            r["name"] or "",
            r["company"] or "",
            r["grp"] or "",
            "İlaç" if r["kind"] == "ilac" else "Ürün",
            alts,
            reg_lbl,
            "Evet" if r["cold_chain"] else "Hayır",
        ])
        for c in ws[ws.max_row]:
            if isinstance(c.value, str) and c.value[:1] in ("=", "+", "-", "@"):
                c.data_type = "s"
        ws.cell(ws.max_row, 1).number_format = "@"

    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"urun_katalogu_{now():%Y%m%d_%H%M}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
