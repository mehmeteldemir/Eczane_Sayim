"""Kimlik doğrulama, parola değişimi, token doğrulama ve IP hız sınırı."""
import secrets
import threading
import time
from datetime import timedelta

from werkzeug.security import check_password_hash, generate_password_hash

import config
import db
import security
from core_time import FMT, now, now_str
from repositories.audit_repository import AuditRepository
from repositories.user_repository import UserRepository
from services.errors import (
    LockedError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
)

_login_ip_lock = threading.Lock()
_login_ip_failures: dict[str, list[float]] = {}
_admin_ip_locks: dict[tuple[str, str], float] = {}
_admin_ip_fail_counts: dict[tuple[str, str], int] = {}
_MAX_TRACKED_LOGIN_IPS = 2048
_LOCALHOST_IPS = frozenset({"127.0.0.1", "::1", "localhost"})
_DUMMY_PASSWORD_HASH = generate_password_hash("sayim-timing-shield-placeholder")

_token_cleanup_lock = threading.Lock()
_last_token_cleanup_mono = 0.0
_TOKEN_CLEANUP_INTERVAL_SEC = 300.0


def reset_login_rate_limiter() -> None:
    """IP bazlı başarısız giriş sayacını ve geçici yönetici kilitlerini sıfırlar."""
    with _login_ip_lock:
        _login_ip_failures.clear()
        _admin_ip_locks.clear()
        _admin_ip_fail_counts.clear()


def _check_login_ip_limit(ip: str) -> int | None:
    max_attempts = max(int(config.LOGIN_RATE_LIMIT_MAX or 0), 0)
    window_sec = max(int(config.LOGIN_RATE_LIMIT_WINDOW_SEC or 0), 1)
    if max_attempts <= 0:
        return None
    now_mono = time.monotonic()
    cutoff = now_mono - window_sec
    with _login_ip_lock:
        hits = [t for t in _login_ip_failures.get(ip, ()) if t > cutoff]
        if hits:
            _login_ip_failures[ip] = hits
        else:
            _login_ip_failures.pop(ip, None)
        if len(hits) >= max_attempts:
            return max(1, int(hits[0] + window_sec - now_mono) + 1)
    return None


def _record_login_ip_failure(ip: str) -> None:
    max_attempts = max(int(config.LOGIN_RATE_LIMIT_MAX or 0), 0)
    window_sec = max(int(config.LOGIN_RATE_LIMIT_WINDOW_SEC or 0), 1)
    if max_attempts <= 0:
        return
    now_mono = time.monotonic()
    cutoff = now_mono - window_sec
    with _login_ip_lock:
        if len(_login_ip_failures) >= _MAX_TRACKED_LOGIN_IPS and ip not in _login_ip_failures:
            stale = [k for k, v in _login_ip_failures.items() if not v or v[-1] <= cutoff]
            for k in stale:
                _login_ip_failures.pop(k, None)
            if len(_login_ip_failures) >= _MAX_TRACKED_LOGIN_IPS:
                oldest_ip = min(_login_ip_failures, key=lambda k: _login_ip_failures[k][-1])
                _login_ip_failures.pop(oldest_ip, None)
        hits = [t for t in _login_ip_failures.get(ip, ()) if t > cutoff]
        hits.append(now_mono)
        _login_ip_failures[ip] = hits


def _is_admin_ip_locked(username: str, ip: str) -> bool:
    now_mono = time.monotonic()
    key = (username, ip)
    with _login_ip_lock:
        until = _admin_ip_locks.get(key)
        if until is None:
            return False
        if until <= now_mono:
            _admin_ip_locks.pop(key, None)
            return False
        return True


def _record_admin_ip_failure(username: str, ip: str) -> bool:
    """Uzak IP'den gelen yönetici başarısız denemesini yalnızca o IP için kilitler (DoS koruması)."""
    key = (username, ip)
    now_mono = time.monotonic()
    with _login_ip_lock:
        expired_locks = [k for k, until in _admin_ip_locks.items() if until <= now_mono]
        for k in expired_locks:
            _admin_ip_locks.pop(k, None)
        if len(_admin_ip_locks) >= _MAX_TRACKED_LOGIN_IPS and key not in _admin_ip_locks:
            oldest_key = min(_admin_ip_locks, key=lambda k: _admin_ip_locks[k])
            _admin_ip_locks.pop(oldest_key, None)
        if len(_admin_ip_fail_counts) >= _MAX_TRACKED_LOGIN_IPS and key not in _admin_ip_fail_counts:
            _admin_ip_fail_counts.pop(next(iter(_admin_ip_fail_counts)), None)

        fails = _admin_ip_fail_counts.get(key, 0) + 1
        if fails >= config.MAX_FAILED_LOGINS:
            _admin_ip_fail_counts.pop(key, None)
            _admin_ip_locks[key] = now_mono + config.LOCK_MINUTES * 60
            return True
        _admin_ip_fail_counts[key] = fails
        return False


def _clear_admin_ip_failures(username: str, ip: str) -> None:
    key = (username, ip)
    with _login_ip_lock:
        _admin_ip_fail_counts.pop(key, None)
        _admin_ip_locks.pop(key, None)


def _should_cleanup_expired_tokens() -> bool:
    global _last_token_cleanup_mono
    now_mono = time.monotonic()
    with _token_cleanup_lock:
        if now_mono - _last_token_cleanup_mono < _TOKEN_CLEANUP_INTERVAL_SEC:
            return False
        _last_token_cleanup_mono = now_mono
        return True


def temp_password() -> str:
    """Geçici kullanıcı parolası üretir."""
    return secrets.token_urlsafe(7)


def public_user(r) -> dict:
    """Kullanıcı satırından parola özetini gizleyerek istemciye dönecek sözlüğü kurar."""
    return {
        "id": r["id"],
        "username": r["username"],
        "full_name": r["full_name"],
        "role": r["role"],
        "active": bool(r["active"]),
        "must_change_password": bool(r["must_change_password"]),
        "locked_until": r["locked_until"],
        "created_at": r["created_at"],
    }


def password_error(pw: str) -> str | None:
    """Parola uzunluk kuralını kontrol eder."""
    if len(pw or "") < config.MIN_PASSWORD_LEN:
        return f"Şifre en az {config.MIN_PASSWORD_LEN} karakter olmalı"
    return None


class AuthService:
    """Giriş, çıkış, parola değiştirme ve token doğrulama işlemlerini yürütür."""

    def __init__(self, conn_factory=None, repo_cls=UserRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self, immediate: bool = False):
        if self._conn_factory is not None:
            return self._conn_factory()
        return db.get_conn(immediate=immediate)

    def login(self, username_raw: str, password: str, client_ip: str) -> dict:
        """Kullanıcıyı doğrular, başarısız denemeleri ve hesap kilidini yönetir, token üretir."""
        retry_after = _check_login_ip_limit(client_ip)
        if retry_after is not None:
            raise TooManyRequestsError(
                "Çok fazla başarısız giriş denemesi yapıldı. Lütfen biraz bekleyip tekrar deneyin.",
                headers={"Retry-After": str(retry_after)},
            )

        username = (username_raw or "").strip().lower()
        bad = "Kullanıcı adı veya şifre hatalı"
        with self._conn() as ro_conn:
            u = self._repo_cls(ro_conn).get_by_username(username)

        if not u or not u["active"]:
            check_password_hash(_DUMMY_PASSWORD_HASH, password)
            _record_login_ip_failure(client_ip)
            raise UnauthorizedError(bad)
        if u["role"] == "admin" and client_ip not in _LOCALHOST_IPS and _is_admin_ip_locked(username, client_ip):
            _record_login_ip_failure(client_ip)
            raise LockedError("Çok fazla başarısız deneme nedeniyle giriş geçici olarak kilitlendi")
        if u["locked_until"] and u["locked_until"] > now_str():
            if not (u["role"] == "admin" and client_ip in _LOCALHOST_IPS):
                _record_login_ip_failure(client_ip)
                raise LockedError("Çok fazla başarısız deneme nedeniyle giriş geçici olarak kilitlendi")

        pw_ok = check_password_hash(u["password_hash"], password)
        with self._conn(immediate=True) as conn:
            repo = self._repo_cls(conn)
            audit = self._audit_cls(conn)
            if not pw_ok:
                _record_login_ip_failure(client_ip)
                self._handle_failed_password(repo, audit, u, username, client_ip)
                auth_error = UnauthorizedError(bad)
                result = None
            else:
                auth_error = None
                result = self._complete_login(repo, audit, u, username, client_ip)

        if auth_error is not None:
            raise auth_error
        return result

    @staticmethod
    def _handle_failed_password(repo, audit, user_row, username: str, client_ip: str) -> None:
        if user_row["role"] == "admin" and client_ip not in _LOCALHOST_IPS:
            if _record_admin_ip_failure(username, client_ip):
                audit.record(user_row["id"], "hesap_kilitlendi", f"ip={client_ip} ({config.LOCK_MINUTES} dk)")
            return
        locked_ts = (now() + timedelta(minutes=config.LOCK_MINUTES)).strftime(FMT)
        if hasattr(repo, "record_login_failure_atomic"):
            if repo.record_login_failure_atomic(user_row["id"], config.MAX_FAILED_LOGINS, locked_ts):
                audit.record(user_row["id"], "hesap_kilitlendi", f"{config.LOCK_MINUTES} dk")
            return
        fails = user_row["failed_logins"] + 1
        locked = None
        if fails >= config.MAX_FAILED_LOGINS:
            locked = locked_ts
            fails = 0
            audit.record(user_row["id"], "hesap_kilitlendi", f"{config.LOCK_MINUTES} dk")
        repo.update_login_failure(user_row["id"], fails, locked)

    @staticmethod
    def _complete_login(repo, audit, user_row, username: str, client_ip: str) -> dict:
        repo.clear_login_failures(user_row["id"])
        _clear_admin_ip_failures(username, client_ip)
        if _should_cleanup_expired_tokens():
            repo.delete_expired_tokens(now_str())
        token = secrets.token_urlsafe(32)
        exp = (now() + timedelta(hours=config.TOKEN_TTL_HOURS)).strftime(FMT)
        repo.insert_token(security.hash_token(token), user_row["id"], exp)
        audit.record(user_row["id"], "giris", client_ip)
        user_data = public_user(user_row)
        user_data["locked_until"] = None
        return {"token": token, "expires_at": exp, "user": user_data}

    def logout(self, token: str, user_id: int) -> None:
        """Geçerli oturum token'ını siler."""
        with self._conn() as conn:
            self._repo_cls(conn).delete_token(security.hash_token(token))
            self._audit_cls(conn).record(user_id, "cikis")

    def change_password(self, user: dict, token: str, old_pw: str, new_pw: str) -> None:
        """Kullanıcının kendi parolasını değiştirir ve diğer oturumlarını sonlandırır."""
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            stored_hash = user.get("password_hash") or repo.get_password_hash(user["id"])
            if not stored_hash or not check_password_hash(stored_hash, old_pw):
                raise ValidationError("Mevcut şifre hatalı")
            if old_pw == new_pw:
                raise ValidationError("Yeni şifre eskisiyle aynı olamaz")
            if (msg := password_error(new_pw)):
                raise ValidationError(msg)
            repo.update_password(user["id"], generate_password_hash(new_pw), 0)
            repo.delete_other_tokens(user["id"], security.hash_token(token))
            self._audit_cls(conn).record(user["id"], "sifre_degisti")

    def authenticate_token(
        self,
        token: str,
        roles: tuple[str, ...] = (),
        *,
        allow_pending: bool = False,
    ) -> tuple[dict | None, int, str]:
        """Bearer token'ı doğrular; HTTP decorator'ı ve SSE için tek doğrulama kaynağıdır."""
        if not token:
            return None, 401, "Oturum gerekli"
        with self._conn() as conn:
            row = self._repo_cls(conn).find_session_by_token_hash(security.hash_token(token))
        if not row or row["expires_at"] < now_str() or not row["active"]:
            return None, 401, "Oturum geçersiz veya süresi dolmuş"
        if row["must_change_password"] and not allow_pending:
            return None, 403, "Önce şifrenizi değiştirmelisiniz"
        if roles and row["role"] not in roles:
            return None, 403, "Bu işlem için yetkiniz yok"
        return dict(row), 200, ""

    def validate_sse_token(self, token: str) -> tuple[bool, int, str]:
        """SSE akışı için token geçerliliğini ve admin/yetkili rolünü doğrular."""
        user, status_code, message = self.authenticate_token(token, roles=("admin", "yetkili"))
        return user is not None, status_code, message
