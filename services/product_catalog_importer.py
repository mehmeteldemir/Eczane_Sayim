"""Ürün kataloğu Excel/CSV önizleme, sütun eşleme ve toplu içe aktarma yardımcıları."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging
import os
import re
import uuid

from openpyxl import load_workbook
import pandas as pd

import config
from core_time import now_str
import gs1
from services.domain_constants import KIND_DRUG, KIND_PROD, VALID_PRODUCT_KINDS
from services.errors import NotFoundError, UnprocessableError, ValidationError
from services.spreadsheet import (
    ALLOWED_EXT,
    MAX_UPLOAD_ROWS,
    cell_text,
    clean_barcode,
    cleanup_uploads,
    find_upload,
    fold,
    guess_column_mapping,
    read_table,
    validate_xlsx_archive,
    write_error_report,
)

logger = logging.getLogger("sayim")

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
_FIELD_WEIGHTS = {"barcode": 100, "name": 30, "price": 30}


def parse_decimal(v, empty_msg: str = "Değer boş") -> Decimal:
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


def parse_price(v, allow_empty: bool = True) -> float | None:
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
    d = parse_decimal(raw_clean, "Fiyat boş")
    if d < 0:
        raise ValueError("Fiyat negatif olamaz")
    return float(d.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def parse_kind(v) -> str | None:
    txt = fold(cell_text(v))
    if not txt:
        return None
    if txt in KIND_DRUG:
        return "ilac"
    if txt in KIND_PROD:
        return "urun"
    return None


def parse_reg_type(v) -> str | None:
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


def parse_cold_chain(v) -> int | None:
    if isinstance(v, bool):
        return 1 if v else 0
    raw = cell_text(v).strip()
    if raw == "+":
        return 1
    if raw == "-":
        return 0
    txt = fold(raw)
    if not txt:
        return None
    if txt in ("1", "evet", "true", "var", "soguk", "soguk zincir", "x"):
        return 1
    if txt in ("0", "hayir", "false", "yok"):
        return 0
    return None


def _prices_equal(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return round(float(a), 2) == round(float(b), 2)


def _guess_mapping(headers) -> dict[str, int]:
    return guess_column_mapping(headers, CATALOG_FIELDS)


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
    validate_xlsx_archive(path)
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
        if len(df) - header_row > MAX_UPLOAD_ROWS:
            raise ValueError(f"Dosyada çok fazla satır var (en fazla {MAX_UPLOAD_ROWS})")
        for i in range(header_row, len(df)):
            yield i + 1, df.iloc[i].tolist()
        return

    validate_xlsx_archive(path)
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        if sheet_name:
            if sheet_name not in wb.sheetnames:
                raise ValueError("Seçilen sayfa bulunamadı")
            ws = wb[sheet_name]
        else:
            ws = wb.active
        for count, (row_num, row) in enumerate(
            enumerate(ws.iter_rows(min_row=header_row + 1, values_only=True), start=header_row + 1),
            start=1,
        ):
            if count > MAX_UPLOAD_ROWS:
                raise ValueError(f"Dosyada çok fazla satır var (en fazla {MAX_UPLOAD_ROWS})")
            yield row_num, row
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


def _merge_entry(target: dict, src: dict) -> None:
    target["name"] = src["name"] or target["name"]
    target["company"] = src["company"] or target["company"]
    target["grp"] = src["grp"] or target["grp"]
    target["alt"] = src["alt"] or target["alt"]
    if src["price"] is not None:
        target["price"] = src["price"]
    if src["kind"]:
        target["kind"] = src["kind"]
    if src["reg_type"]:
        target["reg_type"] = src["reg_type"]
    if src["cold_chain"] is not None:
        target["cold_chain"] = src["cold_chain"]


def _parse_import_rows(path, sheet_name, header_row, cols, mode):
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

        key = res.key
        try:
            price = parse_price(price_raw, allow_empty=(mode == "upsert")) if c_price is not None else None
        except ValueError as e:
            errors.append({"row": xl, "barcode": bc_text, "reason": str(e)})
            continue

        name = cell_text(name_raw) if c_name is not None else ""
        company = cell_text(comp_raw) if c_comp is not None else ""
        grp = cell_text(_cell_at(row, c_grp)) if c_grp is not None else ""
        kind_val = parse_kind(_cell_at(row, c_kind)) if c_kind is not None else None
        reg_val = parse_reg_type(_cell_at(row, c_reg)) if c_reg is not None else None
        cold_val = parse_cold_chain(_cell_at(row, c_cold)) if c_cold is not None else None

        alt = None
        if c_alt is not None:
            alt_text = clean_barcode(_cell_at(row, c_alt))
            if alt_text:
                ar = gs1.parse_scan(alt_text)
                if ar.ok and ar.key != key:
                    alt = ar.key

        ent = {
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
        if key in entries:
            dup_count += 1
            _merge_entry(entries[key], ent)
        else:
            entries[key] = ent

        if res.warnings:
            warnings.append({"row": xl, "barcode": bc_text, "warnings": list(res.warnings)})

    return entries, errors, warnings, dup_count, processed_rows


def _remap_entries_with_barcodes(raw_entries: dict, alt_to_key: dict[str, str], dup_count: int):
    if not alt_to_key:
        return raw_entries, dup_count
    remapped: dict = {}
    for raw_key, ent in raw_entries.items():
        canon = alt_to_key.get(raw_key, raw_key)
        if canon in remapped:
            dup_count += 1
            _merge_entry(remapped[canon], ent)
        else:
            remapped[canon] = ent
    return remapped, dup_count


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


def preview_catalog_import(service, file_storage, payload: dict) -> dict:
    """Yeni yüklenen veya mevcut dosyanın sayfa/başlık önizlemesini döner."""
    if file_storage is not None:
        if not file_storage.filename:
            raise ValidationError("Dosya seçilmedi")
        ext = os.path.splitext(file_storage.filename)[1].lower()
        if ext not in ALLOWED_EXT:
            raise ValidationError("Yalnızca .xlsx veya .csv dosyaları yüklenebilir")

        cleanup_uploads()
        file_id = uuid.uuid4().hex
        path = os.path.join(config.UPLOAD_DIR, file_id + ext)
        file_storage.save(path)
        try:
            info = _inspect_file(path)
        except ValueError as e:
            service._remove_silent(path)
            raise ValidationError(str(e))
        except Exception:
            service._remove_silent(path)
            logger.exception("Katalog önizleme dosyası okunamadı")
            raise ValidationError("Dosya okunamadı; geçerli bir .xlsx veya .csv dosyası yükleyin")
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
    except Exception:
        logger.exception("Katalog sayfası okunamadı (file_id=%s)", file_id)
        raise ValidationError("Sayfa okunamadı; dosya biçimini kontrol edin")
    return {"file_id": file_id, **info}


def execute_catalog_import(service, data: dict, user_id: int) -> dict:
    """Önceden yüklenmiş katalog dosyasını doğrular ve toplu olarak içeri aktarır."""
    file_id = data.get("file_id")
    path = find_upload(file_id)
    if not path:
        raise NotFoundError("Dosya bulunamadı veya süresi doldu; yeniden yükleyin")

    mode = data.get("mode") or "upsert"
    if mode not in ("upsert", "price_only"):
        raise ValidationError("Geçersiz aktarım modu")
    default_kind = data.get("default_kind") or "urun"
    if default_kind not in VALID_PRODUCT_KINDS:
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

    try:
        raw_entries, errors, warnings, dup_count, processed_rows = _parse_import_rows(
            path, data.get("sheet_name"), header_row, cols, mode
        )
    except ValueError as e:
        raise ValidationError(str(e))
    except Exception:
        logger.exception("Katalog dosyası işlenemedi (file_id=%s)", file_id)
        raise ValidationError("Dosya işlenemedi; sütun eşleştirmesini ve dosya biçimini kontrol edin")

    is_dry_run = bool(data.get("dry_run"))
    ts = now_str()
    with service._conn(immediate=not is_dry_run) as conn:
        repo = service._repo_cls(conn)
        alt_to_key = repo.get_barcodes_by_codes(list(raw_entries))
        entries, dup_count = _remap_entries_with_barcodes(raw_entries, alt_to_key, dup_count)
        existing = repo.get_existing_by_keys(list(entries))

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

        if is_dry_run:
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
        service._audit_cls(conn).record(
            user_id,
            audit_action,
            f"yeni={c['new_count']} guncellenen={c['update_count']} fiyat_degisen={c['price_changed_count']}",
        )

    service._remove_silent(path)
    return summary
