"""Stok içe aktarma ve stok kayıtları için veri erişim katmanı."""


class StockRepository:
    """stock_imports ve stock_items sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def pharmacy_exists(self, pharmacy_id: int) -> bool:
        """Eczanenin var olup olmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM pharmacies WHERE id=?", (pharmacy_id,)
            ).fetchone()
            is not None
        )

    def create_import(self, name: str, source_file, pharmacy_id: int | None, created_by: int) -> int:
        """Yeni stok içe aktarma kaydı oluşturur ve kimliğini döner."""
        cur = self._connection.execute(
            "INSERT INTO stock_imports(name, source_file, pharmacy_id, created_by) VALUES (?,?,?,?)",
            (name, source_file, pharmacy_id, created_by),
        )
        return cur.lastrowid

    def insert_stock_items(self, rows: list[tuple]) -> None:
        """Stok kalemlerini toplu ekler."""
        self._connection.executemany(
            "INSERT INTO stock_items(import_id, key, name, qty) VALUES (?,?,?,?)",
            rows,
        )

    def upsert_products_from_stock(self, rows: list[tuple]) -> None:
        """Stok dosyasından gelen ürünleri katalogda ekler veya günceller."""
        self._connection.executemany(
            "INSERT INTO products(key, name, kind, grp) VALUES (?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET "
            "name = COALESCE(NULLIF(excluded.name,''), products.name), "
            "kind = CASE WHEN excluded.kind = 'ilac' THEN 'ilac' ELSE products.kind END, "
            "grp = COALESCE(NULLIF(excluded.grp,''), products.grp)",
            rows,
        )

    def upsert_alt_barcodes(self, rows: list[tuple]) -> None:
        """Alternatif barkod eşlemelerini ekler."""
        self._connection.executemany(
            "INSERT OR REPLACE INTO product_barcodes(barcode, key) VALUES (?,?)",
            rows,
        )

    def list_imports(self, pharmacy_id: int | None):
        """Stok içe aktarma kayıtlarını özet istatistikleriyle listeler."""
        where = ""
        params = []
        if pharmacy_id:
            where = "WHERE i.pharmacy_id = ?"
            params.append(pharmacy_id)
        return self._connection.execute(
            "SELECT i.id, i.name, i.source_file, i.pharmacy_id, "
            "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
            "i.created_at, u.username AS created_by, "
            "(SELECT COUNT(*) FROM stock_items WHERE import_id = i.id) AS products, "
            "(SELECT COALESCE(SUM(qty),0) FROM stock_items WHERE import_id = i.id) AS total_qty, "
            "(SELECT COUNT(*) FROM count_sessions WHERE stock_import_id = i.id) AS sessions "
            "FROM stock_imports i LEFT JOIN users u ON u.id = i.created_by "
            "LEFT JOIN pharmacies ph ON ph.id = i.pharmacy_id "
            f"{where} ORDER BY i.id DESC",
            params,
        ).fetchall()

    def get_import_meta(self, imp_id: int):
        """Stok kaydının üst bilgisini döner."""
        return self._connection.execute(
            "SELECT * FROM stock_imports WHERE id=?", (imp_id,)
        ).fetchone()

    def count_import_items(self, imp_id: int, q: str) -> int:
        """Stok kaydındaki filtrelenmiş satır sayısını döner."""
        where, params = "WHERE import_id = ?", [imp_id]
        if q:
            where += " AND (key LIKE ? OR name LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        return self._connection.execute(
            f"SELECT COUNT(*) FROM stock_items {where}", params
        ).fetchone()[0]

    def list_import_items(self, imp_id: int, q: str, limit: int, offset: int):
        """Stok kaydındaki ürünleri sayfalı olarak getirir."""
        where, params = "WHERE import_id = ?", [imp_id]
        if q:
            where += " AND (key LIKE ? OR name LIKE ?)"
            params += [f"%{q}%", f"%{q}%"]
        return self._connection.execute(
            f"SELECT key, name, qty FROM stock_items {where} ORDER BY name, key LIMIT ? OFFSET ?",
            params + [limit, offset],
        ).fetchall()

    def import_exists(self, imp_id: int) -> bool:
        """Stok kaydının varlığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM stock_imports WHERE id=?", (imp_id,)
            ).fetchone()
            is not None
        )

    def is_linked_to_session(self, imp_id: int) -> bool:
        """Stok kaydının bir sayım oturumuna bağlı olup olmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM count_sessions WHERE stock_import_id=?", (imp_id,)
            ).fetchone()
            is not None
        )

    def delete_import(self, imp_id: int) -> None:
        """Stok kaydını siler."""
        self._connection.execute("DELETE FROM stock_imports WHERE id=?", (imp_id,))
