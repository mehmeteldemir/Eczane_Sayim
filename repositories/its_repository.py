"""İTS sorguları ve oturum/stok ad çözümlemesi için veri erişim katmanı."""


class ItsRepository:
    """İTS oturum kalemleri ve mutabakatı için salt-okunur sorguları kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def get_session_header(self, sid: int):
        """Oturumun eczane GLN ve stok bilgisini döner."""
        return self._connection.execute(
            "SELECT s.id, s.name, s.stock_import_id, ph.name AS pharmacy_name, ph.gln AS pharmacy_gln "
            "FROM count_sessions s LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "WHERE s.id = ?",
            (sid,),
        ).fetchone()

    def list_serial_items_with_names(self, sid: int, stock_import_id: int | None):
        """Oturumdaki serili okutmaları stok ve ürün adlarıyla birlikte döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.raw, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (stock_import_id, sid),
        ).fetchall()

    def list_serial_items_for_reconcile(self, sid: int):
        """Mutabakat için oturumdaki tüm serili okutmaları döner."""
        return self._connection.execute(
            "SELECT ci.key, ci.serial, ci.lot, ci.expiry, ci.area, ci.raw "
            "FROM count_items ci "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (sid,),
        ).fetchall()

    def get_stock_names_by_keys(self, import_id: int, keys: list[str]) -> dict[str, str]:
        """Stok kaydındaki ürün adlarını 500'lük parçalarla çözer."""
        names: dict[str, str] = {}
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for sr in self._connection.execute(
                f"SELECT key, name FROM stock_items WHERE import_id=? AND key IN ({ph})",
                [import_id] + chunk,
            ):
                if sr["name"]:
                    names[sr["key"]] = sr["name"]
        return names
