"""Sayım raporları, kontrol listesi, miat aksiyonları, trend, çift kör ve imza veri erişimi."""


class ReportRepository:
    """Raporlama ve tutanak tabloları üzerindeki tüm SQL sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def get_session_with_pharmacy(self, sid: int):
        """Oturumu stok ve eczane detaylarıyla döner."""
        return self._connection.execute(
            "SELECT s.*, i.name AS stock_name, "
            "ph.id AS ph_id, ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
            "ph.pharmacist_name AS pharmacy_pharmacist, ph.phone AS pharmacy_phone, "
            "ph.gln AS pharmacy_gln, ph.address AS pharmacy_address "
            "FROM count_sessions s "
            "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
            "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "WHERE s.id = ?",
            (sid,),
        ).fetchone()

    def get_stock_map(self, imp_id: int) -> dict:
        """Stok kaydındaki ürün sözlüğünü döner."""
        return {
            r["key"]: r
            for r in self._connection.execute(
                "SELECT key, name, qty FROM stock_items WHERE import_id=?", (imp_id,)
            )
        }

    def get_blind_counts_map(self, sid: int) -> dict:
        """Çift kör modda 1. ve 2. tur toplamlarını ürün bazında döner."""
        return {
            r["key"]: r
            for r in self._connection.execute(
                "SELECT key, "
                "COALESCE(SUM(CASE WHEN count_pass=1 THEN qty ELSE 0 END), 0) AS p1_qty, "
                "COALESCE(SUM(CASE WHEN count_pass=2 THEN qty ELSE 0 END), 0) AS p2_qty, "
                "SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END) AS drugs "
                "FROM count_items WHERE session_id=? AND deleted=0 GROUP BY key",
                (sid,),
            )
        }

    def get_blind_resolutions_map(self, sid: int) -> dict:
        """Çift kör hakem onaylarını ürün bazında döner."""
        return {
            r["key"]: r
            for r in self._connection.execute(
                "SELECT br.key, br.resolved_qty, br.note, br.resolved_at, "
                "COALESCE(u.full_name, u.username, '') AS resolved_by_name "
                "FROM blind_resolutions br LEFT JOIN users u ON u.id = br.resolved_by "
                "WHERE br.session_id=?",
                (sid,),
            )
        }

    def get_standard_counts_map(self, sid: int) -> dict:
        """Standart modda ürün bazlı sayılan toplamları döner."""
        return {
            r["key"]: r
            for r in self._connection.execute(
                "SELECT key, SUM(qty) AS qty, SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END) AS drugs "
                "FROM count_items WHERE session_id=? AND deleted=0 GROUP BY key",
                (sid,),
            )
        }

    def get_products_map(self, keys: list[str]) -> dict:
        """Verilen anahtar listesi için ürün kataloğu satırlarını döner."""
        prods = {}
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT key, name, kind, grp, company, price, reg_type, cold_chain "
                f"FROM products WHERE key IN ({ph})",
                chunk,
            ):
                prods[r["key"]] = r
        return prods

    def get_lot_rows(self, sid: int, imp_id):
        """LOT ve SKT bazında gruplanmış ilaç/ürün satırlarını döner."""
        return self._connection.execute(
            "SELECT ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, p.price, ci.lot, ci.expiry, SUM(ci.qty) AS qty "
            "FROM count_items ci LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
            "WHERE ci.session_id=? AND ci.deleted=0 "
            "AND (ci.kind='ilac' OR ci.expiry IS NOT NULL OR ci.lot IS NOT NULL) "
            "GROUP BY ci.key, ci.lot, ci.expiry "
            "ORDER BY (ci.expiry IS NULL), ci.expiry, name",
            (imp_id, sid),
        ).fetchall()

    def get_recount_summary(self, sid: int):
        """Kontrol listesi özet sayılarını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status='bekliyor' THEN 1 ELSE 0 END), 0) AS pending, "
            "COALESCE(SUM(CASE WHEN status='kontrol_edildi' THEN 1 ELSE 0 END), 0) AS checked "
            "FROM recount_tasks WHERE session_id=?",
            (sid,),
        ).fetchone()

    def iter_detail_scans(self, sid: int, imp_id):
        """Excel raporu Okutmalar sayfası için satırları döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.created_at, u.username, ci.key, COALESCE(si.name, p.name) AS name, "
            "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.area FROM count_items ci "
            "JOIN users u ON u.id = ci.user_id LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
            "WHERE ci.session_id=? AND ci.deleted=0 ORDER BY ci.id",
            (imp_id, sid),
        )

    def list_its_serial_rows(self, sid: int, imp_id):
        """Oturumdaki tüm serili İTS okutmalarını döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.raw, ci.area, ci.created_at, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.serial IS NOT NULL "
            "ORDER BY ci.id",
            (imp_id, sid),
        ).fetchall()

    def get_stock_item(self, imp_id: int, key: str):
        """Tek ürün için stok satırını döner."""
        return self._connection.execute(
            "SELECT name, qty FROM stock_items WHERE import_id=? AND key=?", (imp_id, key)
        ).fetchone()

    def get_product_meta(self, key: str):
        """Tek ürünün katalog metadata'sını döner."""
        return self._connection.execute(
            "SELECT key, name, kind, grp, company, price, reg_type, cold_chain FROM products WHERE key=?",
            (key,),
        ).fetchone()

    def get_product_count_agg(self, sid: int, key: str):
        """Tek ürünün oturumdaki toplam okutma miktarını döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(qty), 0) AS qty, "
            "COALESCE(SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END), 0) AS drugs "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (sid, key),
        ).fetchone()

    def get_blind_product_agg(self, sid: int, key: str):
        """Çift kör modda tek ürünün 1. ve 2. tur toplamlarını döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN count_pass=1 THEN qty ELSE 0 END), 0) AS p1_qty, "
            "COALESCE(SUM(CASE WHEN count_pass=2 THEN qty ELSE 0 END), 0) AS p2_qty, "
            "COALESCE(SUM(CASE WHEN kind='ilac' THEN 1 ELSE 0 END), 0) AS drugs "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (sid, key),
        ).fetchone()

    def get_blind_resolution(self, sid: int, key: str):
        """Tek ürünün çift kör hakem onayını döner."""
        return self._connection.execute(
            "SELECT resolved_qty FROM blind_resolutions WHERE session_id=? AND key=?",
            (sid, key),
        ).fetchone()

    def get_product_user_area_breakdown(self, sid: int, key: str):
        """Ürün detayında kullanıcı ve raf dağılımını döner."""
        return self._connection.execute(
            "SELECT u.id AS user_id, u.username, u.full_name, "
            "COALESCE(NULLIF(TRIM(ci.area), ''), 'Belirtilmemiş') AS area, "
            "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units, "
            "MAX(ci.created_at) AS last_scan "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.key=? AND ci.deleted=0 "
            "GROUP BY u.id, COALESCE(NULLIF(TRIM(ci.area), ''), 'Belirtilmemiş') "
            "ORDER BY units DESC, scans DESC",
            (sid, key),
        ).fetchall()

    def get_product_recent_scans(self, sid: int, key: str):
        """Ürün detayında son 300 okutmayı döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.user_id, u.username, u.full_name, ci.kind, ci.serial, "
            "ci.lot, ci.expiry, ci.qty, ci.area, ci.created_at "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.key=? AND ci.deleted=0 "
            "ORDER BY ci.id DESC LIMIT 300",
            (sid, key),
        ).fetchall()

    def get_area_unit_rows(self, sid: int):
        """Ürünlerin okutulduğu rafları adetlerine göre döner."""
        return self._connection.execute(
            "SELECT key, COALESCE(NULLIF(TRIM(area), ''), 'Belirtilmemiş') AS area_lbl, "
            "SUM(qty) AS units "
            "FROM count_items WHERE session_id=? AND deleted=0 "
            "GROUP BY key, COALESCE(NULLIF(TRIM(area), ''), 'Belirtilmemiş') "
            "ORDER BY key, units DESC",
            (sid,),
        ).fetchall()

    def list_recount_tasks_rows(self, sid: int, imp_id):
        """Kontrol görevi satırlarını canlı sayılan adetle birlikte döner."""
        return self._connection.execute(
            "SELECT rt.id, rt.key, rt.expected_stock, rt.snapshot_counted, rt.hint_areas, "
            "rt.note, rt.status, rt.checked_qty, rt.checked_note, rt.checked_at, rt.created_at, "
            "u.username AS checked_by_username, u.full_name AS checked_by_full_name, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name, COALESCE(p.kind, 'urun') AS kind, "
            "COALESCE((SELECT SUM(ci.qty) FROM count_items ci "
            "          WHERE ci.session_id = rt.session_id AND ci.key = rt.key AND ci.deleted = 0), 0) AS live_counted "
            "FROM recount_tasks rt "
            "LEFT JOIN products p ON p.key = rt.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = rt.key "
            "LEFT JOIN users u ON u.id = rt.checked_by "
            "WHERE rt.session_id = ? "
            "ORDER BY (rt.status = 'kontrol_edildi'), rt.id DESC",
            (imp_id, sid),
        ).fetchall()

    def upsert_recount_tasks(self, rows: list[tuple], reset_checked: bool) -> None:
        """Kontrol listesi görevlerini ekler veya günceller."""
        if reset_checked:
            self._connection.executemany(
                "INSERT INTO recount_tasks(session_id, key, expected_stock, snapshot_counted, "
                "hint_areas, note, status, created_by) VALUES (?,?,?,?,?,?,'bekliyor',?) "
                "ON CONFLICT(session_id, key) DO UPDATE SET "
                "expected_stock = excluded.expected_stock, "
                "snapshot_counted = excluded.snapshot_counted, "
                "hint_areas = excluded.hint_areas, "
                "note = COALESCE(NULLIF(excluded.note, ''), recount_tasks.note), "
                "status = 'bekliyor', checked_qty = NULL, checked_note = NULL, "
                "checked_by = NULL, checked_at = NULL",
                rows,
            )
            return
        self._connection.executemany(
            "INSERT INTO recount_tasks(session_id, key, expected_stock, snapshot_counted, "
            "hint_areas, note, status, created_by) VALUES (?,?,?,?,?,?,'bekliyor',?) "
            "ON CONFLICT(session_id, key) DO UPDATE SET "
            "expected_stock = excluded.expected_stock, "
            "snapshot_counted = excluded.snapshot_counted, "
            "hint_areas = excluded.hint_areas, "
            "note = COALESCE(NULLIF(excluded.note, ''), recount_tasks.note)",
            rows,
        )

    def get_recount_task(self, sid: int, tid: int):
        """Belirli bir kontrol görevini döner."""
        return self._connection.execute(
            "SELECT * FROM recount_tasks WHERE id=? AND session_id=?", (tid, sid)
        ).fetchone()

    def mark_recount_checked(self, tid: int, checked_qty, checked_note: str | None, user_id: int, checked_at: str) -> None:
        """Kontrol görevini kontrol edildi olarak işaretler."""
        self._connection.execute(
            "UPDATE recount_tasks SET status='kontrol_edildi', checked_qty=?, checked_note=?, "
            "checked_by=?, checked_at=? WHERE id=?",
            (checked_qty, checked_note, user_id, checked_at, tid),
        )

    def reset_recount_task(self, tid: int) -> None:
        """Kontrol görevini bekliyor durumuna döndürür."""
        self._connection.execute(
            "UPDATE recount_tasks SET status='bekliyor', checked_qty=NULL, checked_note=NULL, "
            "checked_by=NULL, checked_at=NULL WHERE id=?",
            (tid,),
        )

    def clear_recount_tasks(self, sid: int, only_checked: bool) -> int:
        """Kontrol görevlerini siler ve silinen satır sayısını döner."""
        if only_checked:
            cur = self._connection.execute(
                "DELETE FROM recount_tasks WHERE session_id=? AND status='kontrol_edildi'",
                (sid,),
            )
        else:
            cur = self._connection.execute(
                "DELETE FROM recount_tasks WHERE session_id=?", (sid,)
            )
        return cur.rowcount

    def list_expiry_action_rows(self, sid: int, imp_id, limit_iso: str):
        """Miat eşiği içindeki sayım kalemlerini firma ve fiyat bilgisiyle döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.key, ci.serial, ci.lot, ci.expiry, ci.qty, ci.raw, ci.area, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "p.company, p.price, p.reg_type, p.cold_chain "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id = ? AND ci.deleted = 0 "
            "AND ci.expiry IS NOT NULL AND ci.expiry <= ? "
            "ORDER BY ci.expiry, p.company, name",
            (imp_id, sid, limit_iso),
        ).fetchall()

    def list_trend_candidates(self, sid: int, pharmacy_id: int | None):
        """Trend karşılaştırması için aday önceki oturumları döner."""
        if pharmacy_id:
            return self._connection.execute(
                "SELECT s.id, s.name, s.status, s.created_at, s.closed_at, i.name AS stock_name, "
                "(SELECT COALESCE(SUM(qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
                "FROM count_sessions s LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
                "WHERE s.pharmacy_id = ? AND s.id <> ? "
                "ORDER BY (s.id < ?) DESC, s.id DESC",
                (pharmacy_id, sid, sid),
            ).fetchall()
        return self._connection.execute(
            "SELECT s.id, s.name, s.status, s.created_at, s.closed_at, i.name AS stock_name, "
            "(SELECT COALESCE(SUM(qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
            "FROM count_sessions s LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
            "WHERE s.id <> ? ORDER BY (s.id < ?) DESC, s.id DESC",
            (sid, sid),
        ).fetchall()

    def get_blind_pass_users(self, sid: int) -> dict[str, dict[int, str]]:
        """Çift kör modda ürün ve tur bazında kullanıcı adlarını döner."""
        pass_users: dict[str, dict[int, str]] = {}
        for r in self._connection.execute(
            "SELECT ci.key, ci.count_pass, GROUP_CONCAT(DISTINCT u.username) AS users "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.deleted=0 GROUP BY ci.key, ci.count_pass",
            (sid,),
        ):
            pass_users.setdefault(r["key"], {})[r["count_pass"]] = r["users"] or ""
        return pass_users

    def delete_blind_resolution(self, sid: int, key: str) -> None:
        """Çift kör hakem onayını kaldırır."""
        self._connection.execute(
            "DELETE FROM blind_resolutions WHERE session_id=? AND key=?", (sid, key)
        )

    def upsert_blind_resolution(self, sid: int, key: str, qty: int, note: str | None, user_id: int, ts: str) -> None:
        """Çift kör hakem onayını kaydeder veya günceller."""
        self._connection.execute(
            "INSERT INTO blind_resolutions(session_id, key, resolved_qty, note, resolved_by, resolved_at) "
            "VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(session_id, key) DO UPDATE SET "
            "resolved_qty=excluded.resolved_qty, note=excluded.note, "
            "resolved_by=excluded.resolved_by, resolved_at=excluded.resolved_at",
            (sid, key, qty, note, user_id, ts),
        )

    def list_signatures(self, sid: int):
        """Oturumun dijital tutanak imzalarını döner."""
        return self._connection.execute(
            "SELECT ss.*, COALESCE(u.full_name, u.username, '') AS signed_by_name "
            "FROM session_signatures ss LEFT JOIN users u ON u.id = ss.signed_by "
            "WHERE ss.session_id=? ORDER BY ss.role_key",
            (sid,),
        ).fetchall()

    def upsert_signature(
        self, sid: int, role_key: str, signer_name: str, signer_title: str | None,
        sig_data: str, record_hash: str, user_id: int, ts: str,
    ) -> None:
        """Dijital tutanak imzasını ekler veya günceller."""
        self._connection.execute(
            "INSERT INTO session_signatures(session_id, role_key, signer_name, signer_title, "
            "signature_data, record_hash, signed_by, signed_at) VALUES (?,?,?,?,?,?,?,?) "
            "ON CONFLICT(session_id, role_key) DO UPDATE SET "
            "signer_name=excluded.signer_name, signer_title=excluded.signer_title, "
            "signature_data=excluded.signature_data, record_hash=excluded.record_hash, "
            "signed_by=excluded.signed_by, signed_at=excluded.signed_at",
            (sid, role_key, signer_name, signer_title, sig_data, record_hash, user_id, ts),
        )

    def delete_signature(self, sid: int, role_key: str) -> None:
        """Dijital tutanak imzasını siler."""
        self._connection.execute(
            "DELETE FROM session_signatures WHERE session_id=? AND role_key=?",
            (sid, role_key),
        )

    def get_expiry_lot_detail_rows(self, sid: int, imp_id):
        """Miat yaşlandırma ve FEFO raporu için LOT/SKT bazlı detaylı satırları döner."""
        return self._connection.execute(
            "SELECT ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "p.company, p.price, p.reg_type, p.cold_chain, "
            "ci.lot, ci.expiry, SUM(ci.qty) AS qty, "
            "GROUP_CONCAT(DISTINCT NULLIF(TRIM(ci.area), '')) AS areas "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
            "WHERE ci.session_id=? AND ci.deleted=0 "
            "AND (ci.kind='ilac' OR ci.expiry IS NOT NULL OR ci.lot IS NOT NULL) "
            "GROUP BY ci.key, ci.lot, ci.expiry "
            "ORDER BY (ci.expiry IS NULL), ci.expiry, name, ci.lot",
            (imp_id, sid),
        ).fetchall()

    def get_user_operation_rows(self, sid: int):
        """Oturumdaki kullanıcı bazlı sayım, hız ve iptal metriklerini döner."""
        return self._connection.execute(
            "SELECT u.id AS user_id, u.username, u.full_name, u.role, "
            "SUM(CASE WHEN ci.deleted=0 THEN 1 ELSE 0 END) AS scans, "
            "COALESCE(SUM(CASE WHEN ci.deleted=0 THEN ci.qty ELSE 0 END), 0) AS units, "
            "COUNT(DISTINCT CASE WHEN ci.deleted=0 THEN ci.key END) AS distinct_products, "
            "SUM(CASE WHEN ci.deleted=1 THEN 1 ELSE 0 END) AS deleted_scans, "
            "COALESCE(SUM(CASE WHEN ci.deleted=1 THEN ci.qty ELSE 0 END), 0) AS deleted_units, "
            "MIN(CASE WHEN ci.deleted=0 THEN ci.created_at END) AS first_scan, "
            "MAX(CASE WHEN ci.deleted=0 THEN ci.created_at END) AS last_scan, "
            "GROUP_CONCAT(DISTINCT CASE WHEN ci.deleted=0 THEN NULLIF(TRIM(ci.area), '') END) AS areas "
            "FROM count_items ci "
            "JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? "
            "GROUP BY u.id, u.username, u.full_name, u.role "
            "ORDER BY units DESC, scans DESC, u.username",
            (sid,),
        ).fetchall()

    def get_hourly_operation_rows(self, sid: int):
        """Oturumdaki saatlik okutma, kutu adedi ve aktif kullanıcı dağılımını döner."""
        return self._connection.execute(
            "SELECT substr(ci.created_at, 1, 13) AS hour_key, "
            "COUNT(*) AS scans, "
            "COALESCE(SUM(ci.qty), 0) AS units, "
            "COUNT(DISTINCT ci.user_id) AS active_users "
            "FROM count_items ci "
            "WHERE ci.session_id=? AND ci.deleted=0 "
            "GROUP BY substr(ci.created_at, 1, 13) "
            "ORDER BY hour_key",
            (sid,),
        ).fetchall()

    def get_catalog_gap_rows(self, sid: int, imp_id):
        """Sayımda okutulan ancak katalog bilgileri eksik kalan ürünleri döner."""
        return self._connection.execute(
            "SELECT ci.key, p.key AS catalog_key, p.name AS catalog_name, "
            "si.name AS stock_name, "
            "CASE WHEN SUM(CASE WHEN ci.kind='ilac' THEN 1 ELSE 0 END) > 0 "
            "     OR COALESCE(p.kind, '') = 'ilac' THEN 'ilac' ELSE 'urun' END AS kind, "
            "p.company, p.grp, p.price, "
            "COALESCE(SUM(ci.qty), 0) AS counted, "
            "COUNT(*) AS scans, "
            "GROUP_CONCAT(DISTINCT NULLIF(TRIM(ci.area), '')) AS areas "
            "FROM count_items ci "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 "
            "GROUP BY ci.key "
            "HAVING p.key IS NULL "
            "   OR TRIM(COALESCE(p.name, '')) = '' "
            "   OR TRIM(COALESCE(p.company, '')) = '' "
            "   OR TRIM(COALESCE(p.grp, '')) = '' "
            "   OR p.price IS NULL "
            "ORDER BY (p.key IS NOT NULL), counted DESC, ci.key",
            (imp_id, sid),
        ).fetchall()
