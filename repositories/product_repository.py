"""Ürün kataloğu ve alternatif barkodlar için veri erişim katmanı."""

_PRODUCT_COLS = (
    "key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, created_at"
)


def _gtin_candidates(raw_code: str) -> list[str]:
    code = str(raw_code or "").strip().replace(" ", "")
    if not code or len(code) > 48:
        return []
    cands: list[str] = [code]
    if code.isascii() and code.isdigit():
        if len(code) in (8, 12, 13, 14):
            z14 = code.zfill(14)
            if z14 not in cands:
                cands.append(z14)
        if len(code) == 14 and code.startswith("0"):
            ean13 = code[1:]
            if ean13 not in cands:
                cands.append(ean13)
    return cands


class ProductRepository:
    """products ve product_barcodes sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def count_filtered(self, w_sql: str, params: list) -> int:
        """Filtreye uyan ürün sayısını döner."""
        return self._connection.execute(
            f"SELECT COUNT(*) FROM products p {w_sql}", params
        ).fetchone()[0]

    def count_priced(self) -> int:
        """Fiyatı tanımlı ürün sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM products WHERE price IS NOT NULL"
        ).fetchone()[0]

    def count_special(self) -> int:
        """Özel reçeteli veya soğuk zincir ürün sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM products WHERE reg_type <> 'normal' OR cold_chain = 1"
        ).fetchone()[0]

    def list_filtered(self, w_sql: str, params: list, limit: int, offset: int):
        """Filtreye uyan ürünleri sayfalı döner."""
        return self._connection.execute(
            f"SELECT p.key, p.name, p.kind, p.grp, p.company, p.price, p.price_updated_at, "
            f"p.reg_type, p.cold_chain, p.created_at "
            f"FROM products p {w_sql} "
            "ORDER BY COALESCE(NULLIF(p.name,''), p.key), p.key LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()

    def list_for_export(self, w_sql: str, params: list):
        """Dışa aktarma için tüm eşleşen ürünleri döner."""
        return self._connection.execute(
            f"SELECT p.key, p.name, p.kind, p.grp, p.company, p.reg_type, p.cold_chain "
            f"FROM products p {w_sql} "
            "ORDER BY COALESCE(NULLIF(p.name,''), p.key), p.key",
            params,
        ).fetchall()

    def barcodes_map(self, keys: list[str]) -> dict[str, list[str]]:
        """Verilen anahtarlar için alternatif barkod listelerini döner."""
        out = {k: [] for k in keys}
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT barcode, key FROM product_barcodes WHERE key IN ({ph}) ORDER BY barcode",
                chunk,
            ):
                out[r["key"]].append(r["barcode"])
        return out

    def get_by_key(self, key: str):
        """Ana barkoduna göre ürünü döner."""
        return self._connection.execute(
            f"SELECT {_PRODUCT_COLS} FROM products WHERE key=?", (key,)
        ).fetchone()

    def exists(self, key: str) -> bool:
        """Ürünün kayıtlı olup olmadığını döner."""
        return (
            self._connection.execute("SELECT 1 FROM products WHERE key=?", (key,)).fetchone()
            is not None
        )

    def barcode_exists(self, barcode: str) -> bool:
        """Alternatif barkodun kayıtlı olup olmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM product_barcodes WHERE barcode=?", (barcode,)
            ).fetchone()
            is not None
        )

    def get_barcode_owner(self, barcode: str):
        """Alternatif barkodun bağlı olduğu ana ürün anahtarını döner."""
        return self._connection.execute(
            "SELECT key FROM product_barcodes WHERE barcode=?", (barcode,)
        ).fetchone()

    def insert(self, key: str, name, kind: str, grp, company, price, price_updated_at, reg_type: str, cold_chain: int) -> None:
        """Yeni ürün ekler."""
        self._connection.execute(
            "INSERT INTO products(key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain),
        )

    def update(self, key: str, name, kind: str, grp, company, price, price_updated_at, reg_type: str, cold_chain: int) -> None:
        """Mevcut ürünü günceller."""
        self._connection.execute(
            "UPDATE products SET name=?, kind=?, grp=?, company=?, price=?, price_updated_at=?, "
            "reg_type=?, cold_chain=? WHERE key=?",
            (name, kind, grp, company, price, price_updated_at, reg_type, cold_chain, key),
        )

    def add_barcode(self, barcode: str, key: str) -> None:
        """Ürüne alternatif barkod bağlar."""
        self._connection.execute(
            "INSERT OR IGNORE INTO product_barcodes(barcode, key) VALUES (?,?)",
            (barcode, key),
        )

    def remove_barcode(self, barcode: str, key: str) -> None:
        """Ürünün alternatif barkodunu kaldırır."""
        self._connection.execute(
            "DELETE FROM product_barcodes WHERE barcode=? AND key=?", (barcode, key)
        )

    def delete(self, key: str) -> None:
        """Ürünü siler."""
        self._connection.execute("DELETE FROM products WHERE key=?", (key,))

    def bulk_delete(self, keys: list[str]) -> int:
        """Verilen anahtar listesini 500'lük parçalar halinde siler."""
        deleted_count = 0
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            cur = self._connection.execute(f"DELETE FROM products WHERE key IN ({ph})", chunk)
            deleted_count += cur.rowcount
        return deleted_count

    def get_all_for_import(self) -> dict:
        """Katalog içe aktarma karşılaştırması için tüm ürünleri döner."""
        return {
            r["key"]: r
            for r in self._connection.execute(
                "SELECT key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain FROM products"
            ).fetchall()
        }

    def get_all_barcodes_map(self) -> dict[str, str]:
        """Tüm alternatif barkod -> ana anahtar eşlemesini döner."""
        return {
            r["barcode"]: r["key"]
            for r in self._connection.execute("SELECT barcode, key FROM product_barcodes").fetchall()
        }

    def bulk_insert_products(self, rows: list[tuple]) -> None:
        """Katalog içe aktarmada yeni ürünleri toplu ekler."""
        self._connection.executemany(
            "INSERT INTO products(key, name, kind, grp, company, price, price_updated_at, reg_type, cold_chain) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def bulk_update_prices(self, rows: list[tuple]) -> None:
        """Yalnızca fiyat güncelleme modunda fiyatları toplu günceller."""
        self._connection.executemany(
            "UPDATE products SET price=?, price_updated_at=? WHERE key=?",
            rows,
        )

    def bulk_update_products(self, rows: list[tuple]) -> None:
        """Upsert modunda mevcut ürünleri toplu günceller."""
        self._connection.executemany(
            "UPDATE products SET name=?, kind=?, grp=?, company=?, price=?, price_updated_at=?, "
            "reg_type=?, cold_chain=? WHERE key=?",
            rows,
        )

    def bulk_insert_barcodes(self, rows: list[tuple]) -> None:
        """Yeni alternatif barkodları toplu ekler."""
        self._connection.executemany(
            "INSERT OR IGNORE INTO product_barcodes(barcode, key) VALUES (?,?)",
            rows,
        )

    def lookup_names_by_codes(self, codes: list[str]) -> dict[str, str]:
        """Verilen kodlar için `products` ve `product_barcodes` tablolarından ürün adlarını çözer."""
        code_cands: dict[str, list[str]] = {}
        all_cands: list[str] = []
        seen_cand: set[str] = set()
        for raw in codes:
            c = str(raw or "").strip().replace(" ", "")
            if not c or c in code_cands:
                continue
            cands = _gtin_candidates(c)
            if not cands:
                continue
            code_cands[c] = cands
            for cand in cands:
                if cand not in seen_cand:
                    seen_cand.add(cand)
                    all_cands.append(cand)

        if not all_cands:
            return {}

        alt_map: dict[str, str] = {}
        for idx in range(0, len(all_cands), 500):
            chunk = all_cands[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT barcode, key FROM product_barcodes WHERE barcode IN ({ph})",
                chunk,
            ):
                alt_map[r["barcode"]] = r["key"]

        prod_keys = list(dict.fromkeys(all_cands + list(alt_map.values())))
        prod_names: dict[str, str] = {}
        for idx in range(0, len(prod_keys), 500):
            chunk = prod_keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT key, name FROM products WHERE key IN ({ph})",
                chunk,
            ):
                if r["name"]:
                    prod_names[r["key"]] = r["name"]

        resolved: dict[str, str] = {}
        for code, cands in code_cands.items():
            found = ""
            for cand in cands:
                if cand in prod_names:
                    found = prod_names[cand]
                    break
            if not found:
                for cand in cands:
                    mapped_key = alt_map.get(cand)
                    if mapped_key and mapped_key in prod_names:
                        found = prod_names[mapped_key]
                        break
            if found:
                resolved[code] = found
        return resolved
