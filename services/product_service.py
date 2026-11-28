"""Ürün kataloğu yönetimi, Excel/CSV katalog aktarımı ve dışa aktarma iş kuralları."""
import os
import re
import uuid
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from io import BytesIO

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
import gs1
from common import now_str
from repositories.audit_repository import AuditRepository
from repositories.product_repository import ProductRepository
from services.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableError,
    ValidationError,
)
from services.spreadsheet import (
    ALLOWED_EXT,
    cell_text,
    clean_barcode,
    cleanup_uploads,
    find_upload,
    fold,
    read_table,
    write_error_report,
)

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


def _product_dict(r, barcodes: list[str]) -> dict:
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


def _build_filter(
    q: str,
    kind: str,
    has_price: str,
    reg_type: str = "",
    cold_chain: str = "",
    special: str = "",
) -> tuple[str, list]:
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


def _parse_decimal(v, empty_msg: str = "Değer boş") -> Decimal:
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


def _parse_price(v, allow_empty: bool = True) -> float | None:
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


def _parse_kind(v) -> str | None:
    txt = fold(cell_text(v))
    if not txt:
        return None
    if txt in _KIND_DRUG:
        return "ilac"
    if txt in _KIND_PROD:
        return "urun"
    return None


def _parse_reg_type(v) -> str | None:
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


def _parse_cold_chain(v) -> int | None:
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


def _guess_mapping(headers) -> dict[str, int]:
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


def _read_excel_rows(ws, max_rows: int):
    out = []
    for idx, row in enumerate(ws.iter_rows(values_only=True)):
        if idx >= max_rows:
            break
        out.append(list(row))
    return _trim_trailing_empty_cols(out) if out else [[""]]


def _inspect_csv(path: str, header_row: int | None) -> dict:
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


def _inspect_excel(path: str, sheet_name: str | None, header_row: int | None) -> dict:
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
            score = sum(_FIELD_WEIGHTS.get(k, 10) for k in mp) + (
                min(approx_rows, 100000) / 100000.0 if approx_rows else 0.0
            )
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


def _inspect_file(path: str, sheet_name=None, header_row=None) -> dict:
    if header_row is not None:
        try:
            header_row = int(header_row)
        except (TypeError, ValueError):
            raise ValueError("Geçersiz başlık satırı")
    if path.lower().endswith(".csv"):
        return _inspect_csv(path, header_row)
    return _inspect_excel(path, sheet_name, header_row)


def _iter_sheet_rows(path: str, sheet_name: str | None, header_row: int):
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
        for xl, row in enumerate(
            ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1
        ):
            yield xl, row
    finally:
        wb.close()


def _resolve_col_map(mapping: dict) -> dict[str, int | None]:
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


def _cell_at(row, idx: int | None):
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
            new_rows.append((
                key, ent["name"] or None, final_kind, ent["grp"] or None,
                ent["company"] or None, new_price, p_ts, final_reg, final_cold,
            ))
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
            update_rows.append((
                new_name or None, new_kind, new_grp or None, new_company or None,
                new_price, p_ts, new_reg, new_cold, key,
            ))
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


class ProductService:
    """Ürün kataloğu CRUD, toplu içe aktarma ve Excel dışa aktarma iş kuralları."""

    def __init__(self, conn_factory=None, repo_cls=ProductRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def list_products(self, filters: dict, limit: int, offset: int) -> dict:
        """Filtrelenmiş ürün kataloğunu ve sayaç özetlerini döner."""
        w_sql, params = _build_filter(
            filters.get("q", ""),
            filters.get("kind", ""),
            filters.get("has_price", ""),
            reg_type=filters.get("reg_type", ""),
            cold_chain=filters.get("cold_chain", ""),
            special=filters.get("special", ""),
        )
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            total = repo.count_filtered(w_sql, params)
            priced_total = repo.count_priced()
            special_total = repo.count_special()
            rows = repo.list_filtered(w_sql, params, limit, offset)
            bmap = repo.barcodes_map([r["key"] for r in rows])
            items = [_product_dict(r, bmap.get(r["key"], [])) for r in rows]
        return {
            "total": total,
            "priced_total": priced_total,
            "special_total": special_total,
            "items": items,
        }

    def create_product(self, data: dict, user_id: int) -> dict:
        """Yeni katalog ürünü oluşturur."""
        raw_bc = (data.get("barcode") or "").strip()
        name = (data.get("name") or "").strip()
        kind = data.get("kind") or "urun"
        grp = (data.get("grp") or "").strip()
        company = (data.get("company") or "").strip()
        alt_raw = (data.get("alt_barcode") or "").strip()
        reg_type = (data.get("reg_type") or "normal").strip()
        cold_chain = 1 if data.get("cold_chain") in (True, 1, "1", "true", "evet") else 0

        if not raw_bc:
            raise ValidationError("Barkod zorunludur")
        if not name:
            raise ValidationError("Ürün adı zorunludur")
        if kind not in ("ilac", "urun"):
            raise ValidationError("Geçersiz ürün türü (ilac veya urun olmalı)")
        if reg_type not in REG_TYPES:
            raise ValidationError("Geçersiz reçete / mevzuat sınıfı")

        res = gs1.parse_scan(clean_barcode(raw_bc))
        if not res.ok:
            raise ValidationError(res.error or "Geçersiz barkod")
        key = res.key

        try:
            price = _parse_price(data.get("price"), allow_empty=True) if "price" in data else None
        except ValueError as e:
            raise ValidationError(str(e))

        alt_key = None
        if alt_raw:
            ar = gs1.parse_scan(clean_barcode(alt_raw))
            if not ar.ok:
                raise ValidationError(ar.error or "Geçersiz alternatif barkod")
            if ar.key == key:
                raise ValidationError("Alternatif barkod ana barkodla aynı olamaz")
            alt_key = ar.key

        p_ts = now_str() if price is not None else None
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if repo.exists(key):
                raise ConflictError("Bu barkoda sahip ürün zaten kayıtlı")
            if repo.barcode_exists(key):
                raise ConflictError("Bu barkod başka bir ürüne alternatif barkod olarak tanımlı")
            if alt_key:
                if repo.exists(alt_key):
                    raise ConflictError("Alternatif barkod başka bir ana ürün olarak kayıtlı")
                if repo.barcode_exists(alt_key):
                    raise ConflictError("Bu alternatif barkod başka bir ürüne bağlı")

            repo.insert(key, name, kind, grp or None, company or None, price, p_ts, reg_type, cold_chain)
            if alt_key:
                repo.add_barcode(alt_key, key)
            self._audit_cls(conn).record(user_id, "urun_eklendi", f"{key} ({kind}, {reg_type})")
            created = repo.get_by_key(key)
            bmap = repo.barcodes_map([key])
        return _product_dict(created, bmap.get(key, []))

    def update_product(self, key: str, data: dict, user_id: int) -> dict:
        """Kayıtlı ürünü ve alternatif barkodlarını günceller."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            p = repo.get_by_key(key)
            if not p:
                raise NotFoundError("Ürün bulunamadı")

            name = ((data.get("name") if "name" in data else p["name"]) or "").strip()
            kind = data.get("kind", p["kind"])
            if kind not in ("ilac", "urun"):
                raise ValidationError("Geçersiz ürün türü (ilac veya urun olmalı)")
            reg_type = ((data.get("reg_type") if "reg_type" in data else (p["reg_type"] or "normal")) or "normal").strip()
            if reg_type not in REG_TYPES:
                raise ValidationError("Geçersiz reçete / mevzuat sınıfı")
            if "cold_chain" in data:
                cold_chain = 1 if data.get("cold_chain") in (True, 1, "1", "true", "evet") else 0
            else:
                cold_chain = int(p["cold_chain"] or 0)
            grp = ((data.get("grp") if "grp" in data else p["grp"]) or "").strip()
            company = ((data.get("company") if "company" in data else p["company"]) or "").strip()

            price = p["price"]
            price_updated_at = p["price_updated_at"]
            if "price" in data:
                try:
                    next_price = _parse_price(data.get("price"), allow_empty=True)
                except ValueError as e:
                    raise ValidationError(str(e))
                if next_price is None:
                    price = None
                    price_updated_at = None
                elif not _prices_equal(price, next_price):
                    price = next_price
                    price_updated_at = now_str()

            repo.update(
                key, name or None, kind, grp or None, company or None,
                price, price_updated_at, reg_type, cold_chain,
            )

            add_bc = (data.get("add_barcode") or "").strip()
            if add_bc:
                res = gs1.parse_scan(add_bc)
                if not res.ok:
                    raise ValidationError(res.error or "Geçersiz alternatif barkod")
                bc_key = res.key
                if bc_key == key:
                    raise ValidationError("Alternatif barkod ana barkodla aynı olamaz")
                if repo.exists(bc_key):
                    raise ConflictError("Bu barkod başka bir ana ürün olarak kayıtlı")
                existing_bc = repo.get_barcode_owner(bc_key)
                if existing_bc and existing_bc["key"] != key:
                    raise ConflictError("Bu alternatif barkod başka bir ürüne bağlı")
                repo.add_barcode(bc_key, key)

            rem_bc = (data.get("remove_barcode") or "").strip()
            if rem_bc:
                repo.remove_barcode(rem_bc, key)

            self._audit_cls(conn).record(user_id, "urun_guncellendi", f"{key} ({kind}, {reg_type})")
            updated = repo.get_by_key(key)
            bmap = repo.barcodes_map([key])
        return _product_dict(updated, bmap.get(key, []))

    def delete_product(self, key: str, user_id: int) -> None:
        """Tek ürünü katalogdan siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            p = repo.get_by_key(key)
            if not p:
                raise NotFoundError("Ürün bulunamadı")
            repo.delete(key)
            self._audit_cls(conn).record(user_id, "urun_silindi", f"{key} ({p['name'] or '-'})")

    def bulk_delete_products(self, raw_keys, user_id: int) -> int:
        """Verilen ürün anahtarı listesini toplu siler."""
        if not isinstance(raw_keys, list) or not raw_keys:
            raise ValidationError("Silinecek ürün listesi zorunludur")

        keys, seen = [], set()
        for item in raw_keys:
            if not isinstance(item, str):
                raise ValidationError("Geçersiz ürün anahtarı")
            k = item.strip()
            if not k or k in seen:
                continue
            seen.add(k)
            keys.append(k)
            if len(keys) > 500:
                raise ValidationError("Tek seferde en fazla 500 ürün silinebilir")

        if not keys:
            raise ValidationError("Silinecek geçerli ürün anahtarı bulunamadı")

        with self._conn() as conn:
            deleted_count = self._repo_cls(conn).bulk_delete(keys)
            if deleted_count == 0:
                raise NotFoundError("Silinecek kayıtlı ürün bulunamadı")
            self._audit_cls(conn).record(user_id, "urun_toplu_silindi", f"{deleted_count} ürün")
        return deleted_count

    def preview_import(self, file_storage, payload: dict) -> dict:
        """Yeni yüklenen veya mevcut dosyanın sayfa/başlık önizlemesini döner."""
        if file_storage is not None:
            if not file_storage.filename:
                raise ValidationError("Dosya seçilmedi")
            ext = os.path.splitext(file_storage.filename)[1].lower()
            if ext not in ALLOWED_EXT:
                raise ValidationError("Yalnızca .xlsx, .xlsm veya .csv dosyaları yüklenebilir")

            cleanup_uploads()
            file_id = uuid.uuid4().hex
            path = os.path.join(config.UPLOAD_DIR, file_id + ext)
            file_storage.save(path)
            try:
                info = _inspect_file(path)
            except ValueError as e:
                self._remove_silent(path)
                raise ValidationError(str(e))
            except Exception as e:
                self._remove_silent(path)
                raise ValidationError(f"Dosya okunamadı: {e}")
            return {"file_id": file_id, "filename": file_storage.filename, **info}

        file_id = payload.get("file_id")
        path = find_upload(file_id)
        if not path:
            raise NotFoundError("Dosya bulunamadı veya süresi doldu; yeniden yükleyin")
        try:
            info = _inspect_file(
                path,
                sheet_name=payload.get("sheet_name"),
                header_row=payload.get("header_row"),
            )
        except ValueError as e:
            raise ValidationError(str(e))
        except Exception as e:
            raise ValidationError(f"Sayfa okunamadı: {e}")
        return {"file_id": file_id, **info}

    def import_catalog(self, data: dict, user_id: int) -> dict:
        """Katalog dosyasını doğrular ve seçilen moda göre ürünlere işler."""
        file_id = data.get("file_id")
        path = find_upload(file_id)
        if not path:
            raise NotFoundError("Dosya bulunamadı veya süresi doldu; yeniden yükleyin")

        mode = data.get("mode") or "upsert"
        if mode not in ("upsert", "price_only"):
            raise ValidationError("Geçersiz aktarım modu")
        default_kind = data.get("default_kind") or "urun"
        if default_kind not in ("ilac", "urun"):
            raise ValidationError("Geçersiz varsayılan ürün türü")
        try:
            header_row = int(data.get("header_row") or 1)
        except (TypeError, ValueError):
            raise ValidationError("Geçersiz başlık satırı")
        if header_row < 1:
            raise ValidationError("Başlık satırı en az 1 olmalıdır")

        try:
            cols = _resolve_col_map(data.get("mapping") or {})
        except ValueError as e:
            raise ValidationError(str(e))

        if cols["barcode"] is None:
            raise ValidationError("Barkod sütunu zorunludur")
        if mode == "price_only" and cols["price"] is None:
            raise ValidationError("Sadece fiyat güncelleme modunda Fiyat sütunu zorunludur")
        if mode == "upsert" and not any(
            cols[k] is not None
            for k in ("name", "price", "company", "group", "kind", "reg_type", "cold_chain", "alt_barcode")
        ):
            raise ValidationError("Barkod dışında en az bir bilgi sütunu (Ürün Adı, Fiyat, Firma vb.) seçin")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            existing = repo.get_all_for_import()
            alt_to_key = repo.get_all_barcodes_map()

        try:
            entries, errors, warnings, dup_count, processed_rows = _parse_import_rows(
                path, data.get("sheet_name"), header_row, cols, mode, existing, alt_to_key
            )
        except ValueError as e:
            raise ValidationError(str(e))
        except Exception as e:
            raise ValidationError(f"Dosya işlenemedi: {e}")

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

        if data.get("dry_run"):
            return {"dry_run": True, **summary}
        if errors and not data.get("skip_errors"):
            raise UnprocessableError(
                "Hatalı satırlar var; düzeltin veya 'hatalıları atla' seçeneğini kullanın",
                **summary,
            )
        if mode == "price_only" and (c["update_count"] + c["unchanged_count"]) == 0:
            raise ValidationError("Katalogla eşleşen ürün bulunamadı")
        if mode == "upsert" and not entries:
            raise ValidationError("İçe aktarılacak geçerli satır yok")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if plan["new_rows"]:
                repo.bulk_insert_products(plan["new_rows"])
            if plan["update_rows"]:
                if mode == "price_only":
                    repo.bulk_update_prices(plan["update_rows"])
                else:
                    repo.bulk_update_products(plan["update_rows"])
            if plan["alt_rows"]:
                repo.bulk_insert_barcodes(plan["alt_rows"])
            audit_action = "toplu_fiyat_yuklendi" if mode == "price_only" else "katalog_ice_aktarildi"
            self._audit_cls(conn).record(
                user_id,
                audit_action,
                f"yeni={c['new_count']} guncellenen={c['update_count']} fiyat_degisen={c['price_changed_count']}",
            )

        self._remove_silent(path)
        return summary

    def get_error_report_path(self, file_id: str) -> str:
        """Katalog hata raporunun yolunu doğrular ve döner."""
        if not re.fullmatch(r"[0-9a-f]{32}", file_id):
            raise ValidationError("Geçersiz kimlik")
        p = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
        if not os.path.exists(p):
            raise NotFoundError("Rapor bulunamadı")
        return p

    def export_products_excel(self, filters: dict) -> BytesIO:
        """Filtrelenmiş ürün kataloğunu Excel dosyası (BytesIO) olarak üretir."""
        w_sql, params = _build_filter(
            filters.get("q", ""),
            filters.get("kind", ""),
            filters.get("has_price", ""),
            reg_type=filters.get("reg_type", ""),
            cold_chain=filters.get("cold_chain", ""),
            special=filters.get("special", ""),
        )
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            rows = repo.list_for_export(w_sql, params)
            bmap = repo.barcodes_map([r["key"] for r in rows])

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
        return buf

    @staticmethod
    def _remove_silent(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass
