"""Sayım oturumları ve raf yönetimi HTTP uç noktaları."""
from flask import Blueprint, g, request

from common import login_required, ok
from services.session_service import SessionService

bp = Blueprint("sessions", __name__, url_prefix="/api/sessions")
_service = SessionService()


@bp.post("")
@login_required("admin", "yetkili")
def create_session():
    d = request.get_json(silent=True) or {}
    sid = _service.create_session(d, g.user["id"])
    return ok(id=sid), 201


@bp.get("")
@login_required()
def list_sessions():
    pharmacy_id = request.args.get("pharmacy_id", type=int)
    return ok(sessions=_service.list_sessions(g.user, pharmacy_id))


@bp.get("/<int:sid>")
@login_required()
def get_session(sid):
    return ok(session=_service.get_session(sid, g.user))


@bp.delete("/<int:sid>")
@login_required("admin")
def delete_session(sid):
    _service.delete_session(sid, g.user["id"])
    return ok()


@bp.patch("/<int:sid>")
@login_required("admin", "yetkili")
def update_session(sid):
    d = request.get_json(silent=True) or {}
    auto_backup = _service.update_session(sid, d, g.user)
    return ok(auto_backup=auto_backup) if auto_backup else ok()


@bp.get("/<int:sid>/zones")
@login_required()
def list_zones(sid):
    return ok(zones=_service.list_zones(sid, g.user))


@bp.post("/<int:sid>/zones")
@login_required("admin", "yetkili")
def add_zones(sid):
    d = request.get_json(silent=True) or {}
    return ok(zones=_service.add_zones(sid, d, g.user["id"])), 201


@bp.patch("/<int:sid>/zones/<int:zid>")
@login_required()
def update_zone(sid, zid):
    d = request.get_json(silent=True) or {}
    updated, zones = _service.update_zone(sid, zid, d.get("status"), g.user)
    return ok(zone=updated, zones=zones)


@bp.delete("/<int:sid>/zones/<int:zid>")
@login_required("admin", "yetkili")
def delete_zone(sid, zid):
    return ok(zones=_service.delete_zone(sid, zid, g.user["id"]))


@bp.post("/<int:sid>/merge")
@login_required("admin", "yetkili")
def merge_sessions(sid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.merge_sessions(sid, d, g.user))
