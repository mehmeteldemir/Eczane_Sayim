"""Kullanıcılar, oturum token'ları ve denetim kayıtları için veri erişim katmanı."""


class UserRepository:
    """users, tokens ve audit_log sorgularını kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def ping(self) -> bool:
        """Veritabanı bağlantısının çalıştığını doğrular."""
        return self._connection.execute("SELECT 1").fetchone() is not None

    def get_by_username(self, username: str):
        """Kullanıcı adına göre kullanıcı satırını döner."""
        return self._connection.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()

    def get_by_id(self, uid: int):
        """Kimliğe göre kullanıcı satırını döner."""
        return self._connection.execute(
            "SELECT * FROM users WHERE id=?", (uid,)
        ).fetchone()

    def username_exists(self, username: str) -> bool:
        """Kullanıcı adının kayıtlı olup olmadığını döner."""
        return (
            self._connection.execute(
                "SELECT 1 FROM users WHERE username=?", (username,)
            ).fetchone()
            is not None
        )

    def list_active_summary(self):
        """Yetkili rolü için aktif kullanıcı özetlerini döner."""
        return self._connection.execute(
            "SELECT id, username, full_name, role, active FROM users "
            "WHERE active = 1 ORDER BY username"
        ).fetchall()

    def list_all(self):
        """Tüm kullanıcıları sıralı getirir."""
        return self._connection.execute("SELECT * FROM users ORDER BY username").fetchall()

    def count_active_admins(self) -> int:
        """Etkin yönetici sayısını döner."""
        return self._connection.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin' AND active=1"
        ).fetchone()[0]

    def insert(self, username: str, full_name: str, password_hash: str, role: str) -> int:
        """Yeni kullanıcı ekler ve kimliğini döner."""
        cur = self._connection.execute(
            "INSERT INTO users(username, full_name, password_hash, role, must_change_password) "
            "VALUES (?,?,?,?,1)",
            (username, full_name, password_hash, role),
        )
        return cur.lastrowid

    def update_basic(self, uid: int, full_name: str, role: str, active: int) -> None:
        """Kullanıcının ad, rol ve aktiflik alanlarını günceller."""
        self._connection.execute(
            "UPDATE users SET full_name=?, role=?, active=? WHERE id=?",
            (full_name, role, active, uid),
        )

    def update_password(self, uid: int, password_hash: str, must_change: int) -> None:
        """Kullanıcının parola özetini günceller."""
        self._connection.execute(
            "UPDATE users SET password_hash=?, must_change_password=? WHERE id=?",
            (password_hash, must_change, uid),
        )

    def reset_password_and_unlock(self, uid: int, password_hash: str) -> None:
        """Parolayı geçici şifreyle sıfırlar ve kilidi kaldırır."""
        self._connection.execute(
            "UPDATE users SET password_hash=?, must_change_password=1, "
            "failed_logins=0, locked_until=NULL WHERE id=?",
            (password_hash, uid),
        )

    def update_login_failure(self, uid: int, failed_logins: int, locked_until: str | None) -> None:
        """Başarısız giriş sayacını ve kilit zamanını günceller."""
        self._connection.execute(
            "UPDATE users SET failed_logins=?, locked_until=? WHERE id=?",
            (failed_logins, locked_until, uid),
        )

    def record_login_failure_atomic(self, uid: int, max_failed: int, locked_until: str) -> bool:
        """Başarısız giriş sayacını SQL içinde atomik artırır; kilitlendiyse True döner."""
        cur = self._connection.execute(
            "UPDATE users SET "
            "failed_logins = CASE WHEN failed_logins + 1 >= ? THEN 0 ELSE failed_logins + 1 END, "
            "locked_until = CASE WHEN failed_logins + 1 >= ? THEN ? ELSE locked_until END "
            "WHERE id = ?",
            (max_failed, max_failed, locked_until, uid),
        )
        if cur.rowcount == 0:
            return False
        row = self._connection.execute(
            "SELECT failed_logins, locked_until FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
        return bool(row and row["failed_logins"] == 0 and row["locked_until"] == locked_until)

    def clear_login_failures(self, uid: int) -> None:
        """Başarısız giriş sayacını ve kilidi temizler."""
        self._connection.execute(
            "UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (uid,)
        )

    def has_references(self, uid: int) -> bool:
        """Kullanıcıya bağlı geçmiş kayıt olup olmadığını döner."""
        queries = (
            ("SELECT 1 FROM count_items WHERE user_id=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM count_sessions WHERE created_by=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM session_users WHERE user_id=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM stock_imports WHERE created_by=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM pharmacies WHERE created_by=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM session_zones WHERE completed_by=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM recount_tasks WHERE checked_by=? OR created_by=? LIMIT 1", (uid, uid)),
            ("SELECT 1 FROM blind_resolutions WHERE resolved_by=? LIMIT 1", (uid,)),
            ("SELECT 1 FROM session_signatures WHERE signed_by=? LIMIT 1", (uid,)),
        )
        return any(self._connection.execute(sql, params).fetchone() is not None for sql, params in queries)

    def delete(self, uid: int) -> None:
        """Kullanıcıyı ve token'larını siler."""
        self._connection.execute("DELETE FROM tokens WHERE user_id=?", (uid,))
        self._connection.execute("DELETE FROM users WHERE id=?", (uid,))

    def insert_token(self, token_hash: str, user_id: int, expires_at: str) -> None:
        """Hashlenmiş oturum token'ı kaydeder."""
        self._connection.execute(
            "INSERT INTO tokens(token, user_id, expires_at) VALUES (?,?,?)",
            (token_hash, user_id, expires_at),
        )

    def delete_token(self, token_hash: str) -> None:
        """Belirtilen token'ı siler."""
        self._connection.execute("DELETE FROM tokens WHERE token = ?", (token_hash,))

    def delete_user_tokens(self, uid: int) -> None:
        """Kullanıcının tüm oturumlarını kapatır."""
        self._connection.execute("DELETE FROM tokens WHERE user_id=?", (uid,))

    def delete_other_tokens(self, uid: int, current_token_hash: str) -> None:
        """Geçerli oturum dışındaki tüm oturumları kapatır."""
        self._connection.execute(
            "DELETE FROM tokens WHERE user_id=? AND token<>?",
            (uid, current_token_hash),
        )

    def delete_expired_tokens(self, now_iso: str) -> None:
        """Süresi dolmuş token'ları temizler."""
        self._connection.execute("DELETE FROM tokens WHERE expires_at < ?", (now_iso,))

    def get_password_hash(self, uid: int) -> str | None:
        """Kullanıcının yalnızca parola özetini döner."""
        row = self._connection.execute(
            "SELECT password_hash FROM users WHERE id = ?", (uid,)
        ).fetchone()
        return row["password_hash"] if row else None

    def find_session_by_token_hash(self, token_hash: str):
        """Token özetine karşılık gelen güvenli kullanıcı alanlarını ve bitiş süresini döner."""
        return self._connection.execute(
            "SELECT u.id, u.username, u.full_name, u.role, u.active, "
            "u.must_change_password, u.failed_logins, u.locked_until, u.created_at, "
            "t.expires_at "
            "FROM tokens t JOIN users u ON u.id = t.user_id WHERE t.token = ?",
            (token_hash,),
        ).fetchone()

    def list_audit_logs(self, q: str, action: str, limit: int):
        """Denetim kayıtlarını filtrelenmiş olarak döner."""
        where, params = [], []
        if action:
            where.append("a.action = ?")
            params.append(action)
        if q:
            like = f"%{q}%"
            where.append(
                "(a.action LIKE ? OR COALESCE(a.detail, '') LIKE ? OR COALESCE(u.username, '') LIKE ?)"
            )
            params.extend([like, like, like])
        w_sql = ("WHERE " + " AND ".join(where)) if where else ""
        params.append(limit)
        return self._connection.execute(
            "SELECT a.id, a.created_at, a.action, a.detail, u.username "
            f"FROM audit_log a LEFT JOIN users u ON u.id = a.user_id {w_sql} "
            "ORDER BY a.id DESC LIMIT ?",
            params,
        ).fetchall()
