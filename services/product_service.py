"""Ürün kataloğu yönetimi, Excel/CSV katalog aktarımı ve dışa aktarma iş kuralları."""
from io import BytesIO
import os
import re
import sqlite3

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import config
import db
import gs1
from core_time import now_str
from repositories.audit_repository import AuditRepository
from repositories.product_repository import ProductRepository
from services.domain_constants import REG_LABELS, REG_TYPES
from services.errors import (
    ConflictError,
    NotFoundError,
    ValidationError,
)
from services.product_catalog_importer import (
    CATALOG_FIELDS,
    _prices_equal,
    execute_catalog_import,
    parse_cold_chain as _parse_cold_chain,
    parse_price as _parse_price,
    preview_catalog_import,
)
from services.spreadsheet import (
    append_safe_row,
    clean_barcode,
    workbook_to_bytes,
)

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
__all__ = [
    "CATALOG_FIELDS",
    "ProductService",
    "REG_LABELS",
    "REG_TYPES",
    "_parse_cold_chain",
]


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


class ProductService:
    """Ürün kataloğu CRUD, toplu içe aktarma ve Excel dışa aktarma iş kuralları."""

    def __init__(self, conn_factory=None, repo_cls=ProductRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self, immediate: bool = False):
        if self._conn_factory is not None:
            return self._conn_factory()
        return db.get_conn(immediate=immediate)

    def list_products(self, filters: dict, limit: int, offset: int) -> dict:
        """Filtrelenmiş ürün kataloğunu ve sayaç özetlerini döner."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            w_sql, params = repo.build_filter(filters)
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
        with self._conn(immediate=True) as conn:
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

            try:
                repo.insert(key, name, kind, grp or None, company or None, price, p_ts, reg_type, cold_chain)
                if alt_key:
                    repo.add_barcode(alt_key, key)
            except sqlite3.IntegrityError:
                raise ConflictError("Bu barkoda sahip ürün veya alternatif barkod zaten kayıtlı")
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
        return preview_catalog_import(self, file_storage, payload)

    def import_catalog(self, data: dict, user_id: int) -> dict:
        """Katalog dosyasını doğrular ve seçilen moda göre ürünlere işler."""
        return execute_catalog_import(self, data, user_id)

    def get_error_report_path(self, file_id: str) -> str:
        """Katalog hata raporunun yolunu doğrular ve döner."""
        if not re.fullmatch(r"[0-9a-f]{32}", file_id or ""):
            raise ValidationError("Geçersiz kimlik")
        p = os.path.join(config.UPLOAD_DIR, f"{file_id}_errors.xlsx")
        if not os.path.exists(p):
            raise NotFoundError("Rapor bulunamadı")
        return p

    def export_products_excel(self, filters: dict) -> BytesIO:
        """Filtrelenmiş ürün kataloğunu Excel dosyası (BytesIO) olarak üretir."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            w_sql, params = repo.build_filter(filters)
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
            append_safe_row(ws, [
                r["key"],
                r["name"] or "",
                r["company"] or "",
                r["grp"] or "",
                "İlaç" if r["kind"] == "ilac" else "Ürün",
                alts,
                reg_lbl,
                "Evet" if r["cold_chain"] else "Hayır",
            ])
            ws.cell(ws.max_row, 1).number_format = "@"

        if ws.max_row > 1:
            ws.auto_filter.ref = ws.dimensions

        return workbook_to_bytes(wb)

    @staticmethod
    def _remove_silent(path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass
