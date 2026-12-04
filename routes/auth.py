"""Oturum açma, kapama ve kendi parolasını değiştirme HTTP uç noktaları."""
import secrets

from flask import Blueprint, g, make_response, request

import config
from common import login_required, ok
from services.auth_service import AuthService, public_user

bp = Blueprint("auth", __name__, url_prefix="/api")
_service = AuthService()


def _cookie_security_kwargs() -> dict:
    return {
        "samesite": "Lax",
        "secure": bool(config.HTTPS_ENABLED or request.is_secure),
        "max_age": max(int(config.TOKEN_TTL_HOURS) * 3600, 60),
        "path": "/",
    }


@bp.post("/login")
def login():
    client_ip = (request.remote_addr or "unknown").strip()
    data = request.get_json(silent=True) or {}
    result = _service.login(data.get("username") or "", data.get("password") or "", client_ip)
    resp = make_response(ok(**result))
    cookie_opts = _cookie_security_kwargs()
    resp.set_cookie(
        config.SESSION_COOKIE_NAME,
        result["token"],
        httponly=True,
        **cookie_opts,
    )
    resp.set_cookie(
        config.CSRF_COOKIE_NAME,
        secrets.token_urlsafe(24),
        httponly=False,
        **cookie_opts,
    )
    return resp


@bp.post("/logout")
@login_required(allow_pending=True)
def logout():
    _service.logout(g.token, g.user["id"])
    resp = make_response(ok())
    resp.delete_cookie(config.SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(config.CSRF_COOKIE_NAME, path="/")
    return resp


@bp.get("/me")
@login_required(allow_pending=True)
def me():
    return ok(user=public_user(g.user))


@bp.post("/me/password")
@login_required(allow_pending=True)
def change_password():
    data = request.get_json(silent=True) or {}
    _service.change_password(
        g.user,
        g.token,
        data.get("old_password") or "",
        data.get("new_password") or "",
    )
    return ok()
