"""Stok dosyası önizleme, doğrulama, içe aktarma ve yönetim iş kuralları."""
import os
import re
import uuid
from decimal import Decimal, InvalidOperation

import config
import db
import gs1
from repositories.audit_repository import AuditRepository
from repositories.stock_repository import StockRepository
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

FIELDS = {
    "barcode": ["barkod", "barkod no", "gtin", "ean", "urun kodu", "stok kodu", "kod"],
    "qty": ["stok", "stok miktari", "miktar", "adet", "mevcut", "bakiye", "kalan", "stok adedi"],
    "name": ["urun adi", "urun ad", "stok adi", "ad", "adi", "isim", "urun", "aciklama", "tanim"],
    "group": ["grup", "urun grubu", "kategori", "sinif"],
    "alt_barcode": ["alternatif barkod", "barkod 2", "ikinci barkod", "alt barkod"],
    "kind": ["tur", "turu", "urun turu", "tip", "tipi", "kind"],
}


def parse_qty(v) -> int:
    """Stok miktarı hücresini negatif olmayan tam sayıya çevirir."""
    s = cell_text(v).replace(" ", "")
    if s == "":
        if config.EMPTY_QTY_AS_ZERO:
            return 0
        raise ValueError("Miktar boş")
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
        raise ValueError(f"Miktar sayı değil: {s}")
    if not d.is_finite():
        raise ValueError(f"Miktar geçersiz: {s}")
    if d < 0:
        raise ValueError(f"Stok miktarı negatif olamaz: {s}")
    if d != d.to_integral_value():
        raise ValueError(f"Stok miktarı tam sayı olmalıdır: {s}")
    return int(d)


def guess_header_row(df) -> int:
    """İlk 20 satır içinde başlık satırını tahmin eder."""
    for i in range(min(20, len(df))):
        vals = [cell_text(x) for x in df.iloc[i]]
        texts = [v for v in vals if v and not re.fullmatch(r"[\d.,\-\s]+", v)]
        if len(texts) >= 2:
            return i + 1
    return 1


def guess_mapping(headers) -> dict[str, int]:
    """Başlık metinlerinden sütun eşlemesini tahmin eder."""
    folded = [fold(h) for h in headers]
    mapping, used = {}, set()
    for field, syns in FIELDS.items():
        for i, h in enumerate(folded):
            if i not in used and h in syns:
                mapping[field] = i
                used.add(i)
                break
    for field, syns in FIELDS.items():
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


def process_stock_rows(df, mapping: dict, header_row: int, warnings_out=None):
    """Satırları doğrular. (ürünler, hatalar, birleştirilen tekrar sayısı) döner."""
    ncols = df.shape[1]

    def col(field):
        c = mapping.get(field)
        if c is None or c == "":
            return None
        c = int(c)
        if not 0 <= c < ncols:
            raise ValueError(f"Geçersiz sütun seçimi: {field}")
        return c

    c_bc, c_qty = col("barcode"), col("qty")
    if c_bc is None or c_qty is None:
        raise ValueError("Barkod ve miktar sütunları zorunludur")
    c_name, c_grp, c_alt, c_kind = col("name"), col("group"), col("alt_barcode"), col("kind")

    items, errors, dup = {}, [], 0
    for i in range(header_row, len(df)):
        row = df.iloc[i]
        xl = i + 1
        bc_text = clean_barcode(row.iloc[c_bc])
        name = cell_text(row.iloc[c_name]) if c_name is not None else ""
        qty_text = cell_text(row.iloc[c_qty])
        if not bc_text and not qty_text and not name:
            continue

        res = gs1.parse_scan(bc_text) if bc_text else None
        if res is None or not res.ok:
            errors.append({
                "row": xl,
                "barcode": bc_text,
                "reason": (res.error if res else "Barkod boş") or "Barkod geçersiz",
            })
            continue
        try:
            qty = parse_qty(row.iloc[c_qty])
        except ValueError as e:
            errors.append({"row": xl, "barcode": bc_text, "reason": str(e)})
            continue

        grp = cell_text(row.iloc[c_grp]) if c_grp is not None else ""
        kind_val = None
        if c_kind is not None and fold(cell_text(row.iloc[c_kind])) == "ilac":
            kind_val = "ilac"
        alt = None
        if c_alt is not None:
            at = clean_barcode(row.iloc[c_alt])
            if at:
                ar = gs1.parse_scan(at)
                if ar.ok and ar.key != res.key:
                    alt = ar.key

        key = res.key
        if key in items:
            dup += 1
            policy = config.STOCK_DUP_POLICY
            if policy == "hata":
                errors.append({
                    "row": xl,
                    "barcode": bc_text,
                    "reason": f"Aynı barkod tekrar ediyor (ilk satır {items[key]['row']})",
                })
                continue
            it = items[key]
            it["qty"] = qty if policy == "son" else it["qty"] + qty
            it["name"] = it["name"] or name
            it["grp"] = it["grp"] or grp
            it["alt"] = it["alt"] or alt
            if kind_val == "ilac":
                it["kind"] = "ilac"
        else:
            items[key] = {"name": name, "qty": qty, "grp": grp, "alt": alt, "kind": kind_val, "row": xl}

        if warnings_out is not None and res.warnings:
            warnings_out.append({"row": xl, "barcode": bc_text, "warnings": list(res.warnings)})
    return items, errors, dup


class StockService:
    """Stok dosyası yükleme, içe aktarma ve sorgulama iş kuralları."""

    def __init__(self, conn_factory=None, repo_cls=StockRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def preview_upload(self, file_storage) -> dict:
        """Yüklenen stok dosyasını kaydeder, önizleme ve sütun tahminlerini döner."""
        if not file_storage or not file_storage.filename:
            raise ValidationError("Dosya seçilmedi")
        ext = os.path.splitext(file_storage.filename)[1].lower()
        if ext not in ALLOWED_EXT:
            raise ValidationError("Yalnızca .xlsx, .xlsm veya .csv dosyaları yüklenebilir")

        cleanup_uploads()
        file_id = uuid.uuid4().hex
        path = os.path.join(config.UPLOAD_DIR, file_id + ext)
        file_storage.save(path)
        try:
            df = read_table(path)
        except Exception as e:
            self._remove_silent(path)
            raise ValidationError(f"Dosya okunamadı: {e}")
        if df.empty:
            self._remove_silent(path)
            raise ValidationError("Dosya boş")

        header_row = guess_header_row(df)
        headers = [cell_text(x) for x in df.iloc[header_row - 1]]
        sample = [[cell_text(x) for x in r] for r in df.iloc[:config.PREVIEW_ROWS].values.tolist()]
        return {
            "file_id": file_id,
            "filename": file_storage.filename,
            "total_rows": len(df),
            "header_row": header_row,
            "headers": headers,
            "mapping": guess_mapping(headers),
            "sample": sample,
        }

    def import_stock(self, data: dict, user_id: int) -> dict:
        """Önceden yüklenmiş stok dosyasını doğrular ve (dry_run değilse) veritabanına yazar."""
        file_id = data.get("file_id")
        path = find_upload(file_id)
        if not path:
            raise NotFoundError("Dosya bulunamadı veya süresi doldu; yeniden yükleyin")

        dry = bool(data.get("dry_run"))
        name = (data.get("name") or "").strip()
        if not dry and not name:
            raise ValidationError("İçe aktarma için bir ad girin (ör. 'Kasım 2026 stok')")
        pharmacy_id = self._parse_pharmacy_id(data.get("pharmacy_id"))

        warnings = []
        try:
            header_row = int(data.get("header_row") or 1)
            df = read_table(path)
            items, errors, dup = process_stock_rows(
                df, data.get("mapping") or {}, header_row, warnings_out=warnings
            )
        except ValueError as e:
            raise ValidationError(str(e))
        except Exception as e:
            raise ValidationError(f"Dosya işlenemedi: {e}")

        summary = {
            "total_rows": max(len(df) - header_row, 0),
            "products": len(items),
            "total_qty": sum(int(i["qty"]) for i in items.values()),
            "duplicates_merged": dup,
            "error_count": len(errors),
            "errors": errors[:config.ERROR_REPORT_LIMIT],
            "warning_count": len(warnings),
            "warnings": warnings[:config.ERROR_REPORT_LIMIT],
        }
        if errors:
            write_error_report(file_id, errors)
            summary["error_report"] = f"/api/stock/error-report/{file_id}"

        if dry:
            return {"dry_run": True, **summary}
        if errors and not data.get("skip_errors"):
            raise UnprocessableError(
                "Hatalı satırlar var; düzeltin veya 'hatalıları atla' seçeneğini kullanın",
                **summary,
            )
        if not items:
            raise ValidationError("İçe aktarılacak geçerli satır yok")

        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if pharmacy_id is not None and not repo.pharmacy_exists(pharmacy_id):
                raise NotFoundError("Seçilen eczane bulunamadı")
            imp_id = repo.create_import(name, data.get("source_file"), pharmacy_id, user_id)
            repo.insert_stock_items([(imp_id, k, v["name"], v["qty"]) for k, v in items.items()])
            repo.upsert_products_from_stock(
                [(k, v["name"], v["kind"] or "urun", v["grp"]) for k, v in items.items()]
            )
            alt_rows = [(v["alt"], k) for k, v in items.items() if v["alt"]]
            if alt_rows:
                repo.upsert_alt_barcodes(alt_rows)
            self._audit_cls(conn).record(
                user_id,
                "stok_ice_aktarildi",
                f"{name}: {len(items)} ürün, {len(errors)} hatalı satır atlandı",
            )
        self._remove_silent(path)
        return {"import_id": imp_id, **summary}

    @staticmethod
    def _parse_pharmacy_id(raw_pid) -> int | None:
        if raw_pid in (None, ""):
            return None
        if isinstance(raw_pid, bool):
            raise ValidationError("Geçersiz eczane kimliği")
        try:
            return int(raw_pid)
        except (TypeError, ValueError):
            raise ValidationError("Geçersiz eczane kimliği")

    @staticmethod
    def _remove_silent(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass

    def get_error_report_path(self, file_id: str) -> str:
        """Hatalı satırlar Excel dosyasının yolunu doğrular ve döner."""
        if not re.fullmatch(r"[0-9a-f]{32}", file_id):
            raise ValidationError("Geçersiz kimlik")
        p = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
        if not os.path.exists(p):
            raise NotFoundError("Rapor bulunamadı")
        return p

    def list_imports(self, pharmacy_id: int | None) -> list[dict]:
        """Stok içe aktarma kayıtlarını listeler."""
        with self._conn() as conn:
            rows = self._repo_cls(conn).list_imports(pharmacy_id)
        return [dict(r) for r in rows]

    def get_import_detail(self, imp_id: int, q: str, limit: int, offset: int) -> dict:
        """Belirli bir stok kaydının üst bilgisini ve kalemlerini sayfalı döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            meta = repo.get_import_meta(imp_id)
            if not meta:
                raise NotFoundError("Kayıt bulunamadı")
            total = repo.count_import_items(imp_id, q)
            rows = repo.list_import_items(imp_id, q, limit, offset)
        return {"meta": dict(meta), "total": total, "items": [dict(r) for r in rows]}

    def delete_import(self, imp_id: int, user_id: int) -> None:
        """Oturuma bağlı değilse stok kaydını siler."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            if not repo.import_exists(imp_id):
                raise NotFoundError("Kayıt bulunamadı")
            if repo.is_linked_to_session(imp_id):
                raise ConflictError("Bu stok bir sayım oturumuna bağlı, silinemez")
            repo.delete_import(imp_id)
            self._audit_cls(conn).record(user_id, "stok_silindi", str(imp_id))
