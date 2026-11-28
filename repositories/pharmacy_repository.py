"""Eczane kayıtları için veri erişim katmanı."""

_SELECT = (
    "SELECT p.*, "
    "(SELECT COUNT(*) FROM count_sessions s WHERE s.pharmacy_id = p.id) AS sessions_count, "
    "(SELECT COUNT(*) FROM count_sessions s WHERE s.pharmacy_id = p.id AND s.status = 'acik') AS open_sessions_count, "
    "(SELECT COUNT(*) FROM stock_imports si WHERE si.pharmacy_id = p.id) AS imports_count "
    "FROM pharmacies p "
)


class PharmacyRepository:
    """pharmacies tablosu üzerindeki tüm SQL sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def list_filtered(self, q: str, only_active: bool):
        """Arama ve aktiflik filtresine göre eczaneleri getirir."""
        where, params = [], []
        if only_active:
            where.append("p.active = 1")
        if q:
            like = f"%{q}%"
            where.append(
                "(p.name LIKE ? OR p.district LIKE ? OR p.pharmacist_name LIKE ? "
                "OR p.phone LIKE ? OR COALESCE(p.gln, '') LIKE ?)"
            )
            params.extend([like] * 5)
        w_sql = ("WHERE " + " AND ".join(where)) if where else ""
        return self._connection.execute(
            _SELECT + w_sql + " ORDER BY p.active DESC, p.name COLLATE NOCASE ASC",
            params,
        ).fetchall()

    def get_with_counts(self, pid: int):
        """Sayım ve stok sayılarıyla tek eczane kaydını döner."""
        return self._connection.execute(_SELECT + "WHERE p.id=?", (pid,)).fetchone()

    def get_by_id(self, pid: int):
        """Ham eczane kaydını döner."""
        return self._connection.execute("SELECT * FROM pharmacies WHERE id=?", (pid,)).fetchone()

    def gln_exists(self, gln: str, exclude_id: int | None = None) -> bool:
        """Verilen GLN'nin başka bir eczanede kayıtlı olup olmadığını döner."""
        if exclude_id is None:
            row = self._connection.execute(
                "SELECT 1 FROM pharmacies WHERE gln=?", (gln,)
            ).fetchone()
        else:
            row = self._connection.execute(
                "SELECT 1 FROM pharmacies WHERE gln=? AND id<>?", (gln, exclude_id)
            ).fetchone()
        return row is not None

    def insert(self, vals: dict, created_by: int) -> int:
        """Yeni eczane ekler ve oluşturulan kimliği döner."""
        cur = self._connection.execute(
            "INSERT INTO pharmacies(name, district, pharmacist_name, phone, gln, address, note, active, created_by) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                vals["name"],
                vals["district"],
                vals["pharmacist_name"],
                vals["phone"],
                vals["gln"],
                vals["address"],
                vals["note"],
                vals["active"],
                created_by,
            ),
        )
        return cur.lastrowid

    def update(self, pid: int, vals: dict) -> None:
        """Mevcut eczane kaydını günceller."""
        self._connection.execute(
            "UPDATE pharmacies SET name=?, district=?, pharmacist_name=?, phone=?, "
            "gln=?, address=?, note=?, active=? WHERE id=?",
            (
                vals["name"],
                vals["district"],
                vals["pharmacist_name"],
                vals["phone"],
                vals["gln"],
                vals["address"],
                vals["note"],
                vals["active"],
                pid,
            ),
        )

    def has_references(self, pid: int) -> bool:
        """Eczaneye bağlı sayım oturumu veya stok kaydı olup olmadığını döner."""
        has_sess = self._connection.execute(
            "SELECT 1 FROM count_sessions WHERE pharmacy_id=? LIMIT 1", (pid,)
        ).fetchone()
        if has_sess is not None:
            return True
        has_imp = self._connection.execute(
            "SELECT 1 FROM stock_imports WHERE pharmacy_id=? LIMIT 1", (pid,)
        ).fetchone()
        return has_imp is not None

    def delete(self, pid: int) -> None:
        """Eczane kaydını siler."""
        self._connection.execute("DELETE FROM pharmacies WHERE id=?", (pid,))
