"""Eczane yönetimi HTTP uç noktaları."""
from flask import Blueprint, g, request

from common import login_required, ok
from services.pharmacy_service import PharmacyService

bp = Blueprint("pharmacies", __name__, url_prefix="/api/pharmacies")
_service = PharmacyService()


@bp.get("")
@login_required("admin", "yetkili")
def list_pharmacies():
    q = (request.args.get("q") or "").strip()
    only_active = request.args.get("active") in ("1", "true")
    return ok(pharmacies=_service.list_pharmacies(q=q, only_active=only_active))


@bp.post("")
@login_required("admin", "yetkili")
def create_pharmacy():
    data = request.get_json(silent=True) or {}
    pid, pharmacy = _service.create_pharmacy(data, g.user["id"])
    return ok(id=pid, pharmacy=pharmacy), 201


@bp.patch("/<int:pid>")
@login_required("admin", "yetkili")
def update_pharmacy(pid):
    data = request.get_json(silent=True) or {}
    pharmacy = _service.update_pharmacy(pid, data, g.user["id"])
    return ok(pharmacy=pharmacy)


@bp.delete("/<int:pid>")
@login_required("admin")
def delete_pharmacy(pid):
    _service.delete_pharmacy(pid, g.user["id"])
    return ok()
