"""Kimlik doğrulama, parola değişimi, SSE token doğrulama ve IP hız sınırı."""
import secrets
import threading
import time
from datetime import timedelta

from werkzeug.security import check_password_hash, generate_password_hash

import config
import db
import security
from common import FMT, fmt_date_tr, now, now_str
from repositories.audit_repository import AuditRepository
from repositories.user_repository import UserRepository
from services.errors import (
    ForbiddenError,
    LockedError,
    TooManyRequestsError,
    UnauthorizedError,
    ValidationError,
)

_login_ip_lock = threading.Lock()
_login_ip_failures: dict[str, list[float]] = {}
_MAX_TRACKED_LOGIN_IPS = 2048


def reset_login_rate_limiter() -> None:
    """IP bazlı başarısız giriş sayacını sıfırlar (testler ve yönetim için)."""
    with _login_ip_lock:
        _login_ip_failures.clear()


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
    """Giriş, çıkış, parola değiştirme ve SSE token doğrulama işlemlerini yürütür."""

    def __init__(self, conn_factory=None, repo_cls=UserRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._repo_cls = repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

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
        auth_error = None
        result = None
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            audit = self._audit_cls(conn)
            u = repo.get_by_username(username)
            if not u or not u["active"]:
                _record_login_ip_failure(client_ip)
                auth_error = UnauthorizedError(bad)
            elif u["locked_until"] and u["locked_until"] > now_str():
                _record_login_ip_failure(client_ip)
                auth_error = LockedError(
                    f"Hesap geçici olarak kilitli ({fmt_date_tr(u['locked_until'])} saatine kadar)"
                )
            elif not check_password_hash(u["password_hash"], password):
                _record_login_ip_failure(client_ip)
                fails = u["failed_logins"] + 1
                locked = None
                if fails >= config.MAX_FAILED_LOGINS:
                    locked = (now() + timedelta(minutes=config.LOCK_MINUTES)).strftime(FMT)
                    fails = 0
                    audit.record(u["id"], "hesap_kilitlendi", f"{config.LOCK_MINUTES} dk")
                repo.update_login_failure(u["id"], fails, locked)
                auth_error = UnauthorizedError(bad)
            else:
                repo.clear_login_failures(u["id"])
                repo.delete_expired_tokens(now_str())
                token = secrets.token_urlsafe(32)
                exp = (now() + timedelta(hours=config.TOKEN_TTL_HOURS)).strftime(FMT)
                repo.insert_token(security.hash_token(token), u["id"], exp)
                audit.record(u["id"], "giris", client_ip)
                user_data = public_user(u)
                user_data["locked_until"] = None
                result = {"token": token, "expires_at": exp, "user": user_data}

        if auth_error is not None:
            raise auth_error
        return result

    def logout(self, token: str, user_id: int) -> None:
        """Geçerli oturum token'ını siler."""
        with self._conn() as conn:
            self._repo_cls(conn).delete_token(security.hash_token(token))
            self._audit_cls(conn).record(user_id, "cikis")

    def change_password(self, user: dict, token: str, old_pw: str, new_pw: str) -> None:
        """Kullanıcının kendi parolasını değiştirir ve diğer oturumlarını sonlandırır."""
        if not check_password_hash(user["password_hash"], old_pw):
            raise ValidationError("Mevcut şifre hatalı")
        if old_pw == new_pw:
            raise ValidationError("Yeni şifre eskisiyle aynı olamaz")
        if (msg := password_error(new_pw)):
            raise ValidationError(msg)
        with self._conn() as conn:
            repo = self._repo_cls(conn)
            repo.update_password(user["id"], generate_password_hash(new_pw), 0)
            repo.delete_other_tokens(user["id"], security.hash_token(token))
            self._audit_cls(conn).record(user["id"], "sifre_degisti")

    def validate_sse_token(self, token: str) -> tuple[bool, int, str]:
        """SSE akışı için token geçerliliğini ve admin/yetkili rolünü doğrular."""
        if not token:
            return False, 401, "Oturum gerekli"
        with self._conn() as conn:
            row = self._repo_cls(conn).find_session_by_token_hash(security.hash_token(token))
        if not row or row["expires_at"] < now_str() or not row["active"]:
            return False, 401, "Oturum geçersiz veya süresi dolmuş"
        if row["must_change_password"]:
            return False, 403, "Önce şifrenizi değiştirmelisiniz"
        if row["role"] not in ("admin", "yetkili"):
            return False, 403, "Bu işlem için yetkiniz yok"
        return True, 200, ""
