"""Kullanıcı yönetimi HTTP uç noktaları."""
from flask import Blueprint, g, request

from common import login_required, ok
from services.user_service import UserService

bp = Blueprint("users", __name__, url_prefix="/api/users")
_service = UserService()


@bp.get("")
@login_required("admin", "yetkili")
def list_users():
    return ok(users=_service.list_users(g.user["role"]))


@bp.post("")
@login_required("admin")
def create_user():
    data = request.get_json(silent=True) or {}
    res = _service.create_user(data, g.user["id"])
    return ok(**res), 201


@bp.patch("/<int:uid>")
@login_required("admin")
def update_user(uid):
    data = request.get_json(silent=True) or {}
    result = _service.update_user(uid, data, g.user["id"])
    return ok(**result)


@bp.delete("/<int:uid>")
@login_required("admin")
def delete_user(uid):
    deleted = _service.delete_user(uid, g.user["id"])
    return ok(deleted=deleted)
