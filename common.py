"""HTTP katmanı yardımcıları (JSON yanıt üretimi ve kimlik doğrulama dekoratörü)."""
from functools import wraps

from flask import g, jsonify, request

from core_time import FMT, fmt_date_tr, now, now_str  # noqa: F401
from services.auth_service import AuthService

_auth_service = AuthService()


def err(msg, code=400, /, **extra):
    return jsonify({"ok": False, "error": msg, **extra}), code


def ok(**data):
    return jsonify({"ok": True, **data})


def login_required(*roles, allow_pending=False):
    """Bearer token doğrular. roles boşsa her giriş yapmış kullanıcı geçer.
    allow_pending=True: şifresini değiştirmesi gereken kullanıcıya da izin verir."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            auth = request.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                return err("Oturum gerekli", 401)
            token = auth[7:].strip()
            user, status_code, message = _auth_service.authenticate_token(
                token,
                roles=roles,
                allow_pending=allow_pending,
            )
            if user is None:
                return err(message, status_code)
            g.user = user
            g.token = token
            return fn(*args, **kwargs)
        return wrapper
    return deco
