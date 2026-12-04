"""Sayım oturumları, oturum kullanıcıları ve raflar (zones) için veri erişim katmanı."""

_SELECT = (
    "SELECT s.*, i.name AS stock_name, "
    "ph.name AS pharmacy_name, ph.district AS pharmacy_district, "
    "ph.pharmacist_name AS pharmacy_pharmacist, ph.phone AS pharmacy_phone, ph.gln AS pharmacy_gln, "
    "(SELECT COUNT(*) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS scans, "
    "(SELECT COALESCE(SUM(ci.qty), 0) FROM count_items ci WHERE ci.session_id = s.id AND ci.deleted = 0) AS units "
    "FROM count_sessions s "
    "LEFT JOIN stock_imports i ON i.id = s.stock_import_id "
    "LEFT JOIN pharmacies ph ON ph.id = s.pharmacy_id "
)


class SessionRepository:
    """count_sessions, session_users ve session_zones sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def get_by_id(self, sid: int):
        """Ham oturum kaydını döner."""
        return self._connection.execute(
            "SELECT * FROM count_sessions WHERE id=?", (sid,)
        ).fetchone()

    def get_status(self, sid: int):
        """Oturum durumunu döner."""
        return self._connection.execute(
            "SELECT status FROM count_sessions WHERE id=?", (sid,)
        ).fetchone()

    def get_with_details(self, sid: int):
        """Eczane, stok ve okutma istatistikleriyle oturum kaydını döner."""
        return self._connection.execute(
            _SELECT + "WHERE s.id = ?", (sid,)
        ).fetchone()

    def list_for_sayimci(self, user_id: int, pharmacy_id: int | None):
        """Sayımcının görebileceği açık/kilitli oturumları listeler."""
        where = (
            "WHERE s.status <> 'kapali' AND s.pharmacy_id IS NOT NULL AND ("
            "NOT EXISTS (SELECT 1 FROM session_users WHERE session_id = s.id) "
            "OR EXISTS (SELECT 1 FROM session_users WHERE session_id = s.id AND user_id = ?))"
        )
        params = [user_id]
        if pharmacy_id:
            where += " AND s.pharmacy_id = ?"
            params.append(pharmacy_id)
        return self._connection.execute(
            _SELECT + where + " ORDER BY s.id DESC", params
        ).fetchall()

    def list_all(self, pharmacy_id: int | None):
        """Admin/yetkili için tüm oturumları listeler."""
        if pharmacy_id:
            return self._connection.execute(
                _SELECT + "WHERE s.pharmacy_id = ? ORDER BY s.id DESC",
                (pharmacy_id,),
            ).fetchall()
        return self._connection.execute(_SELECT + "ORDER BY s.id DESC").fetchall()

    def get_users(self, sid: int) -> list[dict]:
        """Oturuma atanmış kullanıcıları döner."""
        return self.get_users_batch([sid]).get(sid, [])

    def get_users_batch(self, session_ids: list[int]) -> dict[int, list[dict]]:
        """Birden çok oturuma atanmış kullanıcıları tek sorguda döner."""
        if not session_ids:
            return {}
        out: dict[int, list[dict]] = {sid: [] for sid in session_ids}
        for idx in range(0, len(session_ids), 500):
            chunk = session_ids[idx:idx + 500]
            ph_marks = ",".join("?" for _ in chunk)
            rows = self._connection.execute(
                f"SELECT su.session_id, su.user_id AS id, u.username, u.full_name, su.area, su.count_pass "
                f"FROM session_users su JOIN users u ON u.id = su.user_id "
                f"WHERE su.session_id IN ({ph_marks})",
                chunk,
            ).fetchall()
            for r in rows:
                sid = r["session_id"]
                out.setdefault(sid, []).append({
                    "id": r["id"],
                    "username": r["username"],
                    "full_name": r["full_name"],
                    "area": r["area"],
                    "count_pass": r["count_pass"],
                })
        return out

    def get_active_user(self, uid: int):
        """Kullanıcının aktiflik bilgisini döner."""
        return self._connection.execute(
            "SELECT active FROM users WHERE id=?", (uid,)
        ).fetchone()

    def replace_users(self, sid: int, rows: list[tuple]) -> None:
        """Oturum kullanıcı atamalarını yeniler."""
        self._connection.execute("DELETE FROM session_users WHERE session_id=?", (sid,))
        self._connection.executemany(
            "INSERT INTO session_users(session_id, user_id, area, count_pass) VALUES (?,?,?,?)",
            rows,
        )

    def get_user_area(self, sid: int, uid: int) -> str:
        """Kullanıcıya oturumda atanmış bölge adını döner."""
        su = self._connection.execute(
            "SELECT area FROM session_users WHERE session_id=? AND user_id=?",
            (sid, uid),
        ).fetchone()
        return (su["area"] or "").strip() if su else ""

    def count_assigned_users(self, sid: int) -> int:
        """Oturuma atanmış kullanıcı sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM session_users WHERE session_id=?", (sid,)
        ).fetchone()[0]

    def is_user_assigned(self, sid: int, uid: int) -> bool:
        """Kullanıcının oturuma atanıp atanmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM session_users WHERE session_id=? AND user_id=?",
                (sid, uid),
            ).fetchone()
            is not None
        )

    def get_zones_with_stats(self, sid: int) -> list[dict]:
        """Oturum raflarını okutma/adet istatistikleriyle döner."""
        return self.get_zones_with_stats_batch([sid]).get(sid, [])

    def get_zones_with_stats_batch(self, session_ids: list[int]) -> dict[int, list[dict]]:
        """Birden çok oturumun raflarını ve istatistiklerini toplu sorgularla döner."""
        if not session_ids:
            return {}
        out: dict[int, list[dict]] = {sid: [] for sid in session_ids}
        stats: dict[tuple[int, str], dict] = {}
        for idx in range(0, len(session_ids), 500):
            chunk = session_ids[idx:idx + 500]
            ph_marks = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT session_id, area, COUNT(*) AS scans, COALESCE(SUM(qty), 0) AS units "
                f"FROM count_items WHERE session_id IN ({ph_marks}) AND deleted=0 "
                f"AND area IS NOT NULL AND area <> '' GROUP BY session_id, area",
                chunk,
            ):
                stats[(r["session_id"], r["area"])] = {"scans": r["scans"], "units": r["units"]}

            rows = self._connection.execute(
                f"SELECT sz.session_id, sz.id, sz.name, sz.status, sz.completed_by, sz.completed_at, "
                f"u.username AS completed_by_username, u.full_name AS completed_by_full_name "
                f"FROM session_zones sz LEFT JOIN users u ON u.id = sz.completed_by "
                f"WHERE sz.session_id IN ({ph_marks}) ORDER BY sz.session_id, sz.sort_order, sz.id",
                chunk,
            ).fetchall()
            for r in rows:
                sid = r["session_id"]
                st = stats.get((sid, r["name"]), {"scans": 0, "units": 0})
                comp_name = r["completed_by_full_name"] or r["completed_by_username"] or ""
                out.setdefault(sid, []).append({
                    "id": r["id"],
                    "name": r["name"],
                    "status": r["status"],
                    "scans": st["scans"],
                    "units": st["units"],
                    "completed_by": r["completed_by"],
                    "completed_by_name": comp_name,
                    "completed_at": r["completed_at"] or "",
                })
        return out

    def get_zones_raw(self, sid: int):
        """Oturumdaki rafların id, ad ve sıralama bilgilerini döner."""
        return self._connection.execute(
            "SELECT id, name, sort_order FROM session_zones WHERE session_id=?", (sid,)
        ).fetchall()

    def get_zone(self, sid: int, zid: int):
        """Belirli bir raf kaydını döner."""
        return self._connection.execute(
            "SELECT * FROM session_zones WHERE id=? AND session_id=?", (zid, sid)
        ).fetchone()

    def update_zone_meta(self, zid: int, name: str, sort_order: int) -> None:
        """Raf adını ve sıra numarasını günceller."""
        self._connection.execute(
            "UPDATE session_zones SET name=?, sort_order=? WHERE id=?",
            (name, sort_order, zid),
        )

    def insert_zone(self, sid: int, name: str, sort_order: int, status: str | None = None) -> int:
        """Yeni raf ekler ve kimliğini döner."""
        if status is None:
            cur = self._connection.execute(
                "INSERT INTO session_zones(session_id, name, sort_order) VALUES (?,?,?)",
                (sid, name, sort_order),
            )
        else:
            cur = self._connection.execute(
                "INSERT INTO session_zones(session_id, name, status, sort_order) VALUES (?,?,?,?)",
                (sid, name, status, sort_order),
            )
        return cur.lastrowid

    def update_zone_status(self, zid: int, status: str, completed_by: int | None, completed_at: str | None) -> None:
        """Raf durumunu günceller."""
        self._connection.execute(
            "UPDATE session_zones SET status=?, completed_by=?, completed_at=? WHERE id=?",
            (status, completed_by, completed_at, zid),
        )

    def delete_zone_by_id(self, zid: int) -> None:
        """Rafı siler."""
        self._connection.execute("DELETE FROM session_zones WHERE id=?", (zid,))

    def get_active_pharmacy(self, pid: int):
        """Aktiflik kontrolü için eczane bilgisini döner."""
        return self._connection.execute(
            "SELECT id, name, active FROM pharmacies WHERE id=?", (pid,)
        ).fetchone()

    def stock_import_exists(self, imp_id: int) -> bool:
        """Stok kaydının varlığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM stock_imports WHERE id=?", (imp_id,)
            ).fetchone()
            is not None
        )

    def has_active_scans(self, sid: int) -> bool:
        """Oturumda silinmemiş okutma olup olmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM count_items WHERE session_id=? AND deleted=0 LIMIT 1",
                (sid,),
            ).fetchone()
            is not None
        )

    def insert_session(self, name: str, imp_id, pid: int, blind_mode: int, note: str, created_by: int) -> int:
        """Yeni sayım oturumu ekler ve kimliğini döner."""
        cur = self._connection.execute(
            "INSERT INTO count_sessions(name, stock_import_id, pharmacy_id, blind_mode, note, created_by) "
            "VALUES (?,?,?,?,?,?)",
            (name, imp_id, pid, blind_mode, note, created_by),
        )
        return cur.lastrowid

    def update_session(self, sid: int, name: str, note: str, status: str, imp_id, pid: int, blind_mode: int, closed_at: str | None) -> None:
        """Sayım oturumunu günceller."""
        self._connection.execute(
            "UPDATE count_sessions SET name=?, note=?, status=?, stock_import_id=?, pharmacy_id=?, "
            "blind_mode=?, closed_at=? WHERE id=?",
            (name, note, status, imp_id, pid, blind_mode, closed_at, sid),
        )

    def delete_session(self, sid: int) -> None:
        """Sayım oturumunu siler."""
        self._connection.execute("DELETE FROM count_sessions WHERE id=?", (sid,))

    def get_by_ids(self, ids: list[int]):
        """Verilen oturum kimliklerine ait satırları döner."""
        ph_marks = ",".join("?" for _ in ids)
        return self._connection.execute(
            f"SELECT * FROM count_sessions WHERE id IN ({ph_marks})", ids
        ).fetchall()

    def get_active_serials(self, sid: int) -> set[tuple[str, str]]:
        """Hedef oturumdaki silinmemiş serili okutmaların (key, serial) kümesini döner."""
        return {
            (r["key"], r["serial"])
            for r in self._connection.execute(
                "SELECT key, serial FROM count_items "
                "WHERE session_id=? AND deleted=0 AND serial IS NOT NULL",
                (sid,),
            )
        }

    def get_items_for_sessions(self, src_ids: list[int]):
        """Kaynak oturumlardaki silinmemiş okutmaları sıralı döner."""
        ph_marks = ",".join("?" for _ in src_ids)
        return self._connection.execute(
            f"SELECT * FROM count_items WHERE session_id IN ({ph_marks}) AND deleted=0 "
            "ORDER BY session_id, id",
            src_ids,
        ).fetchall()

    def bulk_insert_merged_items(self, rows: list[tuple]) -> None:
        """Birleştirilen okutmaları hedef oturuma toplu ekler."""
        self._connection.executemany(
            "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
            "qty, raw, area, client_uuid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )

    def get_max_zone_sort_order(self, sid: int) -> int:
        """Oturumdaki en yüksek raf sıra numarasını döner."""
        return self._connection.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM session_zones WHERE session_id=?",
            (sid,),
        ).fetchone()[0]

    def get_source_zones(self, src_ids: list[int]):
        """Kaynak oturumların raflarını sıralı döner."""
        ph_marks = ",".join("?" for _ in src_ids)
        return self._connection.execute(
            f"SELECT name, status FROM session_zones WHERE session_id IN ({ph_marks}) "
            "ORDER BY session_id, sort_order, id",
            src_ids,
        ).fetchall()

    def close_sessions(self, src_ids: list[int], closed_at: str) -> None:
        """Kaynak oturumları kapalı durumuna geçirir."""
        ph_marks = ",".join("?" for _ in src_ids)
        self._connection.execute(
            f"UPDATE count_sessions SET status='kapali', closed_at=COALESCE(closed_at, ?) "
            f"WHERE id IN ({ph_marks})",
            [closed_at] + src_ids,
        )
