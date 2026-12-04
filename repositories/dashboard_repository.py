"""Dashboard KPI, grafik ve özet sorguları için veri erişim katmanı."""


class DashboardRepository:
    """Ana gösterge paneli sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def session_counts(self):
        """Toplam ve açık oturum sayılarını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN status='acik' THEN 1 ELSE 0 END), 0) AS open_cnt "
            "FROM count_sessions"
        ).fetchone()

    def today_totals(self, today_start: str):
        """Bugün yapılan okutma, adet ve aktif kullanıcı sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units, "
            "COUNT(DISTINCT user_id) AS active_users "
            "FROM count_items WHERE deleted=0 AND created_at >= ?",
            (today_start,),
        ).fetchone()

    def scans_since(self, since_ts: str) -> int:
        """Belirtilen zamandan sonraki okutma sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM count_items WHERE deleted=0 AND created_at >= ?",
            (since_ts,),
        ).fetchone()[0]

    def catalog_count(self) -> int:
        """Katalogdaki ürün sayısını döner."""
        return self._connection.execute("SELECT COUNT(*) FROM products").fetchone()[0]

    def active_pharmacy_count(self) -> int:
        """Aktif eczane sayısını döner."""
        return self._connection.execute("SELECT COUNT(*) FROM pharmacies WHERE active = 1").fetchone()[0]

    def open_expiry_summary(self, today_iso: str, soon_iso: str):
        """Açık oturumlardaki miadı geçmiş ve yaklaşan ürün adetlerini döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN ci.expiry < ? THEN ci.qty ELSE 0 END), 0) AS expired_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN ci.qty ELSE 0 END), 0) AS near_units "
            "FROM count_items ci "
            "JOIN count_sessions s ON s.id = ci.session_id "
            "WHERE s.status = 'acik' AND ci.deleted = 0 AND ci.expiry IS NOT NULL",
            (today_iso, today_iso, soon_iso),
        ).fetchone()

    def list_open_sessions(self):
        """Açık sayım oturumlarının özetlerini döner."""
        return self._connection.execute(
            "SELECT s.id, s.name, s.stock_import_id, s.pharmacy_id, "
            "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
            "i.name AS stock_name, "
            "COUNT(ci.id) AS scans, COALESCE(SUM(ci.qty), 0) AS units, "
            "COUNT(DISTINCT ci.key) AS distinct_products, "
            "COUNT(DISTINCT ci.user_id) AS active_users, "
            "MAX(ci.created_at) AS last_scan "
            "FROM count_sessions s "
            "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
            "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
            "LEFT JOIN count_items ci ON ci.session_id = s.id AND ci.deleted = 0 "
            "WHERE s.status = 'acik' "
            "GROUP BY s.id ORDER BY s.id DESC LIMIT 10"
        ).fetchall()

    def session_stock_progress(self, import_id: int, session_id: int) -> tuple[int, int]:
        """Stok kaydındaki toplam ürün sayısını ve bu oturumda sayılan eşleşen sayıyı döner."""
        return self.batch_session_stock_progress([(session_id, import_id)]).get(session_id, (0, 0))

    def batch_session_stock_progress(self, pairs: list[tuple[int, int]]) -> dict[int, tuple[int, int]]:
        """Açık oturumların stok toplamı ve sayılan eşleşen sayısını toplu sorgularla döner."""
        if not pairs:
            return {}
        imp_ids = sorted({imp_id for _, imp_id in pairs if imp_id})
        sids = sorted({sid for sid, _ in pairs})
        if not imp_ids or not sids:
            return {}

        imp_ph = ",".join("?" for _ in imp_ids)
        stock_counts = {
            r["import_id"]: r["cnt"]
            for r in self._connection.execute(
                f"SELECT import_id, COUNT(*) AS cnt FROM stock_items "
                f"WHERE import_id IN ({imp_ph}) GROUP BY import_id",
                imp_ids,
            )
        }
        sid_ph = ",".join("?" for _ in sids)
        counted_map = {
            r["session_id"]: r["cnt"]
            for r in self._connection.execute(
                f"SELECT s.id AS session_id, COUNT(DISTINCT ci.key) AS cnt "
                f"FROM count_sessions s "
                f"JOIN count_items ci ON ci.session_id = s.id AND ci.deleted = 0 "
                f"JOIN stock_items si ON si.import_id = s.stock_import_id AND si.key = ci.key "
                f"WHERE s.id IN ({sid_ph}) GROUP BY s.id",
                sids,
            )
        }
        return {
            sid: (stock_counts.get(imp_id, 0), counted_map.get(sid, 0))
            for sid, imp_id in pairs
        }

    def hourly_activity(self, start_str: str) -> dict[str, tuple[int, int]]:
        """Saatlik okutma ve adet dağılımını döner."""
        return {
            r["h"]: (r["scans"], r["units"])
            for r in self._connection.execute(
                "SELECT strftime('%Y-%m-%d %H', created_at) AS h, "
                "COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units "
                "FROM count_items WHERE deleted=0 AND created_at >= ? GROUP BY h",
                (start_str,),
            )
        }

    def area_breakdown(self, session_id: int | None):
        """Seçili oturum veya tüm açık oturumlar için raf/bölge dağılımını döner."""
        if session_id:
            return self._connection.execute(
                "SELECT COALESCE(NULLIF(TRIM(ci.area), ''), 'Bölge Belirtilmemiş') AS area, "
                "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units "
                "FROM count_items ci "
                "WHERE ci.session_id = ? AND ci.deleted = 0 "
                "GROUP BY area ORDER BY units DESC, scans DESC LIMIT 10",
                (session_id,),
            ).fetchall()
        return self._connection.execute(
            "SELECT COALESCE(NULLIF(TRIM(ci.area), ''), 'Bölge Belirtilmemiş') AS area, "
            "COUNT(*) AS scans, COALESCE(SUM(ci.qty), 0) AS units "
            "FROM count_items ci "
            "JOIN count_sessions s ON s.id = ci.session_id "
            "WHERE s.status = 'acik' AND ci.deleted = 0 "
            "GROUP BY area ORDER BY units DESC, scans DESC LIMIT 10"
        ).fetchall()

    def top_users_today(self, today_start: str):
        """Bugün en çok sayım yapan kullanıcıları döner."""
        return self._connection.execute(
            "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, "
            "COALESCE(SUM(ci.qty), 0) AS units, MAX(ci.created_at) AS last_scan "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.deleted = 0 AND ci.created_at >= ? "
            "GROUP BY u.id ORDER BY units DESC, scans DESC LIMIT 10",
            (today_start,),
        ).fetchall()

    def top_users_open_sessions(self):
        """Açık oturumlarda en çok sayım yapan kullanıcıları döner."""
        return self._connection.execute(
            "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, "
            "COALESCE(SUM(ci.qty), 0) AS units, MAX(ci.created_at) AS last_scan "
            "FROM count_items ci "
            "JOIN count_sessions s ON s.id = ci.session_id "
            "JOIN users u ON u.id = ci.user_id "
            "WHERE s.status = 'acik' AND ci.deleted = 0 "
            "GROUP BY u.id ORDER BY units DESC, scans DESC LIMIT 10"
        ).fetchall()
