"""Oturum açma, kapama ve kendi parolasını değiştirme HTTP uç noktaları."""
from flask import Blueprint, g, request

from common import login_required, ok
from services.auth_service import AuthService, public_user

bp = Blueprint("auth", __name__, url_prefix="/api")
_service = AuthService()


@bp.post("/login")
def login():
    client_ip = (request.remote_addr or "unknown").strip()
    data = request.get_json(silent=True) or {}
    result = _service.login(data.get("username") or "", data.get("password") or "", client_ip)
    return ok(**result)


@bp.post("/logout")
@login_required(allow_pending=True)
def logout():
    _service.logout(g.token, g.user["id"])
    return ok()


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
