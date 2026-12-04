"""Sayım okutmaları, Excel toplu aktarımı, anomali ve ilerleme sorguları için veri erişim katmanı."""


class CountRepository:
    """count_items ve ilişkili sayım sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def get_session(self, sid: int):
        """Oturum kaydını döner."""
        return self._connection.execute(
            "SELECT * FROM count_sessions WHERE id=?", (sid,)
        ).fetchone()

    def resolve_product(self, key: str):
        """Alternatif barkodu ana ürün anahtarına çözer."""
        p = self._connection.execute(
            "SELECT key, name, kind, reg_type, cold_chain FROM products WHERE key=?",
            (key,),
        ).fetchone()
        if p:
            return p["key"], p
        a = self._connection.execute(
            "SELECT key FROM product_barcodes WHERE barcode=?", (key,)
        ).fetchone()
        if a:
            p = self._connection.execute(
                "SELECT key, name, kind, reg_type, cold_chain FROM products WHERE key=?",
                (a["key"],),
            ).fetchone()
            return a["key"], p
        return key, None

    def get_user_area(self, sid: int, uid: int) -> str:
        """Kullanıcının oturumdaki atanmış bölgesini döner."""
        r = self._connection.execute(
            "SELECT area FROM session_users WHERE session_id=? AND user_id=?",
            (sid, uid),
        ).fetchone()
        return (r["area"] or "") if r else ""

    def get_user_count_pass(self, sid: int, uid: int):
        """Kullanıcının oturumdaki sayım turunu döner."""
        return self._connection.execute(
            "SELECT count_pass FROM session_users WHERE session_id=? AND user_id=?",
            (sid, uid),
        ).fetchone()

    def get_item_by_client_uuid(self, sid: int, client_uuid: str):
        """Çevrimdışı eşleme için client_uuid ile kayıt arar."""
        return self._connection.execute(
            "SELECT * FROM count_items WHERE session_id=? AND client_uuid=?",
            (sid, client_uuid),
        ).fetchone()

    def get_stock_item(self, import_id: int, key: str):
        """Stok kaydından ürün adı ve stok miktarını döner."""
        return self._connection.execute(
            "SELECT name, qty FROM stock_items WHERE import_id=? AND key=?",
            (import_id, key),
        ).fetchone()

    def insert_item(self, params: tuple) -> int:
        """Yeni sayım kalemi ekler ve kimliğini döner."""
        cur = self._connection.execute(
            "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
            "qty, raw, area, count_pass, client_uuid, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            params,
        )
        return cur.lastrowid

    def find_duplicate_serial(self, sid: int, count_pass: int, key: str, serial: str):
        """Aynı oturum ve turda okutulmuş seri numarasını döner."""
        return self._connection.execute(
            "SELECT ci.created_at, u.username FROM count_items ci "
            "JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.count_pass=? AND ci.key=? AND ci.serial=? AND ci.deleted=0",
            (sid, count_pass, key, serial),
        ).fetchone()

    def mark_zone_active(self, sid: int, area: str) -> None:
        """Beklemedeki rafı sayılıyor durumuna çeker."""
        self._connection.execute(
            "UPDATE session_zones SET status='sayiliyor' "
            "WHERE session_id=? AND name=? AND status='bekliyor'",
            (sid, area),
        )

    def ensure_product_exists(self, key: str, kind: str) -> None:
        """Katalogda yoksa temel ürün kaydı açar."""
        self._connection.execute(
            "INSERT OR IGNORE INTO products(key, kind) VALUES (?,?)", (key, kind)
        )

    def upgrade_product_to_drug(self, key: str) -> None:
        """Karekodu okutulan ürünün türünü ilaca yükseltir."""
        self._connection.execute("UPDATE products SET kind='ilac' WHERE key=?", (key,))

    def get_blind_totals(self, sid: int, key: str, c_pass: int, user_id: int):
        """Çift kör modda tur ve kullanıcı toplamlarını döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN count_pass=? THEN qty ELSE 0 END),0) AS pass_total, "
            "COALESCE(SUM(CASE WHEN user_id=? AND count_pass=? THEN qty ELSE 0 END),0) AS mine "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (c_pass, user_id, c_pass, sid, key),
        ).fetchone()

    def get_product_totals(self, sid: int, key: str, user_id: int):
        """Standart modda ürün toplamı ve kullanıcı toplamını döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(qty),0) AS total, "
            "COALESCE(SUM(CASE WHEN user_id=? THEN qty ELSE 0 END),0) AS mine "
            "FROM count_items WHERE session_id=? AND key=? AND deleted=0",
            (user_id, sid, key),
        ).fetchone()

    def get_last_user_item(self, sid: int, user_id: int):
        """Kullanıcının oturumdaki silinmemiş son okutmasını döner."""
        return self._connection.execute(
            "SELECT * FROM count_items WHERE session_id=? AND user_id=? AND deleted=0 "
            "ORDER BY id DESC LIMIT 1",
            (sid, user_id),
        ).fetchone()

    def get_active_item(self, sid: int, iid: int):
        """Silinmemiş sayım kalemini döner."""
        return self._connection.execute(
            "SELECT * FROM count_items WHERE id=? AND session_id=? AND deleted=0",
            (iid, sid),
        ).fetchone()

    def soft_delete_item(self, iid: int) -> None:
        """Sayım kalemini mantıksal olarak siler."""
        self._connection.execute("UPDATE count_items SET deleted=1 WHERE id=?", (iid,))

    def update_item_qty(self, iid: int, qty: int) -> None:
        """Sayım kaleminin miktarını günceller."""
        self._connection.execute("UPDATE count_items SET qty=? WHERE id=?", (qty, iid))

    def load_excel_lookup_maps(self, sess, c_pass: int, raw_keys: set[str]):
        """Excel içe aktarma için salt-okunur katalog, stok ve seri haritalarını yükler."""
        alt_map: dict[str, str] = {}
        key_list = list(raw_keys)
        for idx in range(0, len(key_list), 500):
            chunk = key_list[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT barcode, key FROM product_barcodes WHERE barcode IN ({ph})", chunk
            ):
                alt_map[r["barcode"]] = r["key"]

        resolved_keys = list(raw_keys | set(alt_map.values()))
        prod_map: dict[str, dict] = {}
        stock_map: dict[str, dict] = {}
        existing_serials: dict[tuple[str, str], tuple[str, str]] = {}
        imp_id = sess["stock_import_id"]
        sid = sess["id"]

        for idx in range(0, len(resolved_keys), 500):
            chunk = resolved_keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT key, name, kind FROM products WHERE key IN ({ph})", chunk
            ):
                prod_map[r["key"]] = {"name": r["name"] or "", "kind": r["kind"]}
            if imp_id:
                for r in self._connection.execute(
                    f"SELECT key, name, qty FROM stock_items WHERE import_id=? AND key IN ({ph})",
                    [imp_id] + chunk,
                ):
                    stock_map[r["key"]] = {"name": r["name"] or "", "qty": r["qty"]}
            for r in self._connection.execute(
                f"SELECT ci.key, ci.serial, ci.created_at, u.username "
                f"FROM count_items ci JOIN users u ON u.id = ci.user_id "
                f"WHERE ci.session_id=? AND ci.count_pass=? AND ci.deleted=0 "
                f"AND ci.serial IS NOT NULL AND ci.key IN ({ph})",
                [sid, c_pass] + chunk,
            ):
                existing_serials[(r["key"], r["serial"])] = (r["username"], r["created_at"])

        return alt_map, prod_map, stock_map, existing_serials

    def begin_immediate(self) -> None:
        """Yazma kilidini erken alır."""
        self._connection.execute("BEGIN IMMEDIATE")

    def get_existing_serials_for_keys(
        self, sid: int, c_pass: int, keys: list[str]
    ) -> set[tuple[str, str]]:
        """Verilen ürün anahtarları için oturumda aktif olan (key, serial) çiftlerini döner."""
        existing: set[tuple[str, str]] = set()
        for idx in range(0, len(keys), 500):
            chunk = keys[idx:idx + 500]
            ph = ",".join("?" for _ in chunk)
            for r in self._connection.execute(
                f"SELECT key, serial FROM count_items "
                f"WHERE session_id=? AND count_pass=? AND deleted=0 "
                f"AND serial IS NOT NULL AND key IN ({ph})",
                [sid, c_pass] + chunk,
            ):
                existing.add((r["key"], r["serial"]))
        return existing

    def bulk_insert_excel_items(self, rows: list[tuple]) -> None:
        """Excel okutmalarını toplu olarak ekler."""
        self._connection.executemany(
            "INSERT INTO count_items(session_id, user_id, key, kind, serial, lot, expiry, "
            "qty, raw, area, count_pass, client_uuid, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?)",
            rows,
        )

    def bulk_insert_missing_products(self, rows: list[tuple]) -> None:
        """Eksik katalog ürünlerini toplu ekler."""
        self._connection.executemany(
            "INSERT OR IGNORE INTO products(key, kind) VALUES (?,?)", rows
        )

    def bulk_upgrade_drugs(self, keys: list[tuple]) -> None:
        """Karekodu okunan ürünleri ilaç türüne yükseltir."""
        self._connection.executemany(
            "UPDATE products SET kind='ilac' WHERE key=? AND kind<>'ilac'", keys
        )

    def search_catalog(self, imp_id: int | None, raw_like: str, folded_q: str, fold_fn):
        """Oturum stok ve ürün kataloğunda Türkçe katlamalı arama yapar."""
        self._connection.create_function("tr_fold", 1, fold_fn)
        if imp_id:
            return self._connection.execute(
                "SELECT p.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
                "p.kind, p.grp, p.company "
                "FROM products p "
                "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = p.key "
                "WHERE p.key LIKE ? OR tr_fold(COALESCE(NULLIF(si.name, ''), p.name)) LIKE ? "
                "OR EXISTS (SELECT 1 FROM product_barcodes pb WHERE pb.key = p.key AND pb.barcode LIKE ?) "
                "UNION "
                "SELECT si2.key, si2.name, 'urun' AS kind, '' AS grp, '' AS company "
                "FROM stock_items si2 "
                "WHERE si2.import_id = ? AND NOT EXISTS (SELECT 1 FROM products p2 WHERE p2.key = si2.key) "
                "AND (si2.key LIKE ? OR tr_fold(si2.name) LIKE ?) "
                "ORDER BY name LIMIT 25",
                (imp_id, raw_like, folded_q, raw_like, imp_id, raw_like, folded_q),
            ).fetchall()
        return self._connection.execute(
            "SELECT p.key, p.name, p.kind, p.grp, p.company FROM products p "
            "WHERE p.key LIKE ? OR tr_fold(p.name) LIKE ? "
            "OR EXISTS (SELECT 1 FROM product_barcodes pb WHERE pb.key = p.key AND pb.barcode LIKE ?) "
            "ORDER BY (p.name IS NULL OR p.name = ''), p.name LIMIT 25",
            (raw_like, folded_q, raw_like),
        ).fetchall()

    @staticmethod
    def build_items_query(sess, args: dict, user: dict) -> tuple[str, list, bool, bool]:
        """Sayım okutma listesi ve Excel aktarımı için filtreli SQL FROM/WHERE parçasını kurar."""
        q = (args.get("q") or "").strip()
        kind = (args.get("kind") or "").strip()
        area = (args.get("area") or "").strip()
        user_id = args.get("user_id")
        count_pass_filter = args.get("count_pass")
        staff = user["role"] in ("admin", "yetkili")
        mine = bool(args.get("mine")) or not staff
        include_deleted = staff and bool(args.get("include_deleted"))

        where, params = ["ci.session_id = ?"], [sess["id"]]
        if mine:
            where.append("ci.user_id = ?")
            params.append(user["id"])
        elif staff and user_id:
            where.append("ci.user_id = ?")
            params.append(user_id)
        if staff and count_pass_filter in (1, 2):
            where.append("ci.count_pass = ?")
            params.append(count_pass_filter)
        if kind in ("ilac", "urun"):
            where.append("ci.kind = ?")
            params.append(kind)
        if area:
            where.append("ci.area = ?")
            params.append(area)
        if not include_deleted:
            where.append("ci.deleted = 0")
        if q:
            like = f"%{q}%"
            if staff and not mine:
                where.append(
                    "(ci.key LIKE ? OR p.name LIKE ? OR si.name LIKE ? "
                    "OR ci.serial LIKE ? OR ci.lot LIKE ? OR ci.area LIKE ? "
                    "OR u.username LIKE ? OR u.full_name LIKE ?)"
                )
                params += [like] * 8
            else:
                where.append(
                    "(ci.key LIKE ? OR p.name LIKE ? OR si.name LIKE ? "
                    "OR ci.serial LIKE ? OR ci.lot LIKE ?)"
                )
                params += [like] * 5

        w = " AND ".join(where)
        base = (
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE " + w
        )
        base_params = [sess["stock_import_id"]] + params
        return base, base_params, mine, include_deleted

    def count_items_filtered(self, base_sql: str, base_params: list) -> int:
        """Filtreye uyan sayım kalemi sayısını döner."""
        return self._connection.execute("SELECT COUNT(*) " + base_sql, base_params).fetchone()[0]

    def list_items_filtered(self, base_sql: str, base_params: list, limit: int, offset: int):
        """Filtrelenmiş sayım kalemlerini sayfalı getirir."""
        return self._connection.execute(
            "SELECT ci.id, ci.user_id, ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.area, ci.count_pass, ci.created_at, ci.deleted, "
            "p.reg_type, p.cold_chain, "
            "u.username, u.full_name " + base_sql + " ORDER BY ci.id DESC LIMIT ? OFFSET ?",
            base_params + [limit, offset],
        ).fetchall()

    def list_items_for_export(self, base_sql: str, base_params: list):
        """Excel dışa aktarması için tüm eşleşen sayım kalemlerini getirir."""
        return self._connection.execute(
            "SELECT ci.id, ci.key, COALESCE(NULLIF(si.name, ''), p.name) AS name, "
            "ci.kind, ci.serial, ci.lot, ci.expiry, ci.qty, ci.raw, ci.area, "
            "ci.count_pass, ci.created_at, ci.deleted, u.username, u.full_name "
            + base_sql + " ORDER BY ci.id DESC",
            base_params,
        ).fetchall()

    def get_high_qty_anomalies(self, imp_id, sid: int, high_thr: int):
        """Tek okutmada yüksek adet girilmiş kayıtları döner."""
        return self._connection.execute(
            "SELECT ci.id, ci.key, ci.qty, ci.area, ci.created_at, u.username, u.full_name, "
            "COALESCE(NULLIF(si.name, ''), p.name) AS name "
            "FROM count_items ci "
            "JOIN users u ON u.id = ci.user_id "
            "LEFT JOIN products p ON p.key = ci.key "
            "LEFT JOIN stock_items si ON si.import_id = ? AND si.key = ci.key "
            "WHERE ci.session_id = ? AND ci.deleted = 0 AND ci.kind <> 'ilac' AND ci.qty >= ? "
            "ORDER BY ci.qty DESC, ci.id DESC LIMIT 30",
            (imp_id, sid, high_thr),
        ).fetchall()

    def get_multi_delete_anomalies(self, sid: int):
        """Çok sayıda okutma silen kullanıcıları döner."""
        return self._connection.execute(
            "SELECT u.username, u.full_name, COUNT(*) AS del_cnt, MAX(ci.created_at) AS last_at "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id = ? AND ci.deleted = 1 "
            "GROUP BY ci.user_id HAVING COUNT(*) >= 3 "
            "ORDER BY del_cnt DESC",
            (sid,),
        ).fetchall()

    def get_burst_anomalies(self, sid: int):
        """Dakikada 35+ okuma yapılan zaman dilimlerini döner."""
        return self._connection.execute(
            "SELECT u.username, u.full_name, strftime('%Y-%m-%d %H:%M', ci.created_at) AS minute_slot, "
            "COUNT(*) AS sc_cnt, SUM(ci.qty) AS un_cnt "
            "FROM count_items ci JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id = ? AND ci.deleted = 0 AND (ci.raw IS NULL OR ci.raw NOT LIKE '[MANUEL]%') "
            "GROUP BY ci.user_id, minute_slot HAVING COUNT(*) >= 35 "
            "ORDER BY sc_cnt DESC LIMIT 10",
            (sid,),
        ).fetchall()

    def count_blind_conflicts(self, sid: int) -> int:
        """Çift kör sayımda çözülmemiş tur uyuşmazlığı sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT ci.key FROM count_items ci "
            "  WHERE ci.session_id = ? AND ci.deleted = 0 "
            "  AND NOT EXISTS (SELECT 1 FROM blind_resolutions br WHERE br.session_id = ci.session_id AND br.key = ci.key) "
            "  GROUP BY ci.key "
            "  HAVING COALESCE(SUM(CASE WHEN ci.count_pass=1 THEN ci.qty ELSE 0 END), 0) <> "
            "         COALESCE(SUM(CASE WHEN ci.count_pass=2 THEN ci.qty ELSE 0 END), 0)"
            ")",
            (sid,),
        ).fetchone()[0]

    def get_progress_totals(self, sid: int):
        """Oturum toplam okuma, adet, farklı ürün ve son okutma zamanını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) AS scans, COALESCE(SUM(qty),0) AS units, "
            "COUNT(DISTINCT key) AS products, MAX(created_at) AS last_scan "
            "FROM count_items WHERE session_id=? AND deleted=0",
            (sid,),
        ).fetchone()

    def get_units_by_kind(self, sid: int) -> dict[str, int]:
        """Ürün türüne göre toplam adetleri döner."""
        return {
            r["kind"]: r["units"]
            for r in self._connection.execute(
                "SELECT kind, SUM(qty) AS units FROM count_items "
                "WHERE session_id=? AND deleted=0 GROUP BY kind",
                (sid,),
            )
        }

    def get_assigned_users_progress(self, sid: int):
        """Oturuma atanmış kullanıcıları döner."""
        return self._connection.execute(
            "SELECT u.id, u.username, u.full_name, su.area FROM session_users su "
            "JOIN users u ON u.id = su.user_id WHERE su.session_id=?",
            (sid,),
        ).fetchall()

    def get_user_scan_stats(self, sid: int):
        """Kullanıcı bazlı okuma istatistiklerini döner."""
        return self._connection.execute(
            "SELECT u.id, u.username, u.full_name, COUNT(*) AS scans, SUM(ci.qty) AS units, "
            "MAX(ci.created_at) AS last_scan FROM count_items ci "
            "JOIN users u ON u.id = ci.user_id "
            "WHERE ci.session_id=? AND ci.deleted=0 GROUP BY u.id",
            (sid,),
        ).fetchall()

    def get_expiry_stats(self, sid: int, today_iso: str, soon_iso: str):
        """Miadı geçmiş ve yaklaşan ürün istatistiklerini döner."""
        return self._connection.execute(
            "SELECT COALESCE(SUM(CASE WHEN ci.expiry < ? THEN 1 ELSE 0 END),0) AS expired, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN 1 ELSE 0 END),0) AS near, "
            "COALESCE(SUM(CASE WHEN ci.expiry < ? THEN ci.qty ELSE 0 END),0) AS expired_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? THEN ci.qty ELSE 0 END),0) AS near_units, "
            "COALESCE(SUM(CASE WHEN ci.expiry < ? AND p.price IS NOT NULL THEN ci.qty * p.price ELSE 0 END),0) AS expired_val, "
            "COALESCE(SUM(CASE WHEN ci.expiry >= ? AND ci.expiry <= ? AND p.price IS NOT NULL THEN ci.qty * p.price ELSE 0 END),0) AS near_val "
            "FROM count_items ci LEFT JOIN products p ON p.key = ci.key "
            "WHERE ci.session_id=? AND ci.deleted=0 AND ci.expiry IS NOT NULL",
            (
                today_iso, today_iso, soon_iso,
                today_iso, today_iso, soon_iso,
                today_iso, today_iso, soon_iso, sid,
            ),
        ).fetchone()

    def get_pharmacy_summary(self, pharmacy_id: int):
        """İlerleme çıktısı için eczane bilgisini döner."""
        return self._connection.execute(
            "SELECT id, name, district, pharmacist_name, phone, gln FROM pharmacies WHERE id=?",
            (pharmacy_id,),
        ).fetchone()

    def get_units_by_pass(self, sid: int) -> dict[str, int]:
        """Tur bazlı adet dağılımını döner."""
        return {
            str(r["count_pass"]): r["units"]
            for r in self._connection.execute(
                "SELECT count_pass, SUM(qty) AS units FROM count_items "
                "WHERE session_id=? AND deleted=0 GROUP BY count_pass",
                (sid,),
            )
        }

    def get_stock_progress_counts(self, imp_id: int, sid: int) -> tuple[int, int, int]:
        """Stok ürün sayısı, sayılan stok ürünü sayısı ve stok dışı ürün sayısını döner."""
        stock_products = self._connection.execute(
            "SELECT COUNT(*) FROM stock_items WHERE import_id=?", (imp_id,)
        ).fetchone()[0]
        counted_of_stock = self._connection.execute(
            "SELECT COUNT(DISTINCT ci.key) FROM count_items ci "
            "JOIN stock_items si ON si.key = ci.key AND si.import_id = ? "
            "WHERE ci.session_id=? AND ci.deleted=0",
            (imp_id, sid),
        ).fetchone()[0]
        not_in_stock = self._connection.execute(
            "SELECT COUNT(DISTINCT key) FROM count_items WHERE session_id=? AND deleted=0 "
            "AND key NOT IN (SELECT key FROM stock_items WHERE import_id=?)",
            (sid, imp_id),
        ).fetchone()[0]
        return stock_products, counted_of_stock, not_in_stock
