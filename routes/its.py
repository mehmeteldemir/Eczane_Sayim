"""İTS entegrasyon HTTP uç noktaları."""
from flask import Blueprint, g, request

from common import login_required, ok
from services.its_service import ItsService

bp = Blueprint("its", __name__, url_prefix="/api/its")
_service = ItsService()


@bp.get("/health")
@login_required("admin", "yetkili")
def its_health():
    return ok(**_service.health())


@bp.post("/token")
@login_required("admin", "yetkili")
def test_token():
    d = request.get_json(silent=True) or {}
    return ok(**_service.test_token(d, g.user["id"]))


@bp.post("/notify")
@login_required("admin", "yetkili")
def notify_its():
    d = request.get_json(silent=True) or {}
    return ok(**_service.notify_its(d, g.user["id"], g.user["role"]))


@bp.post("/lookup-gtins")
@login_required("admin", "yetkili")
def lookup_gtin_names():
    d = request.get_json(silent=True) or {}
    return ok(names=_service.lookup_gtin_names(d.get("gtins")))


@bp.get("/session-items/<int:sid>")
@login_required("admin", "yetkili")
def session_its_items(sid):
    return ok(**_service.get_session_items(sid))


@bp.post("/reconcile/<int:sid>")
@login_required("admin", "yetkili")
def reconcile_its_session(sid):
    f = request.files.get("file")
    payload = {} if (f and f.filename) else (request.get_json(silent=True) or {})
    return ok(**_service.reconcile_session(sid, f, payload, g.user["id"]))
