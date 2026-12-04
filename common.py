"""HTTP katmanı yardımcıları (JSON yanıt üretimi ve kimlik doğrulama dekoratörü)."""
import hmac
from functools import wraps

from flask import g, jsonify, request

import config
from core_time import FMT, fmt_date_tr, now, now_str  # noqa: F401
from services.auth_service import AuthService

_auth_service = AuthService()
_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def err(msg, code=400, /, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), code


def ok(**data):
    return jsonify({"ok": True, **data})


def _extract_auth_token() -> tuple[str | None, str]:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip(), "bearer"
    cookie_token = (request.cookies.get(config.SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        return cookie_token, "cookie"
    return None, ""


def _csrf_valid() -> bool:
    if request.method.upper() not in _MUTATING_METHODS:
        return True
    csrf_cookie = (request.cookies.get(config.CSRF_COOKIE_NAME) or "").strip()
    csrf_header = (request.headers.get(config.CSRF_HEADER_NAME) or "").strip()
    if not csrf_cookie or not csrf_header:
        return False
    return hmac.compare_digest(csrf_cookie, csrf_header)


def login_required(*roles, allow_pending=False):
    """Bearer token veya HttpOnly oturum çerezi doğrular.
    roles boşsa her giriş yapmış kullanıcı geçer.
    allow_pending=True: şifresini değiştirmesi gereken kullanıcıya da izin verir."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            token, auth_source = _extract_auth_token()
            if not token:
                return err("Oturum gerekli", 401)
            if auth_source == "cookie" and not _csrf_valid():
                return err("CSRF doğrulaması başarısız", 403)
            user, status_code, message = _auth_service.authenticate_token(
                token,
                roles=roles,
                allow_pending=allow_pending,
            )
            if user is None:
                return err(message, status_code)
            g.user = user
            g.token = token
            g.auth_source = auth_source
            return fn(*args, **kwargs)
        return wrapper
    return deco
