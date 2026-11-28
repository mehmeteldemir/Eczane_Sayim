"""Stok yükleme, listeleme ve silme HTTP uç noktaları."""
from flask import Blueprint, g, request, send_file

from common import login_required, ok
from services.stock_service import StockService

bp = Blueprint("stock", __name__, url_prefix="/api/stock")
_service = StockService()


@bp.post("/preview")
@login_required("admin", "yetkili")
def preview():
    res = _service.preview_upload(request.files.get("file"))
    return ok(**res)


@bp.post("/import")
@login_required("admin", "yetkili")
def do_import():
    d = request.get_json(silent=True) or {}
    return ok(**_service.import_stock(d, g.user["id"]))


@bp.get("/error-report/<file_id>")
@login_required("admin", "yetkili")
def error_report(file_id):
    p = _service.get_error_report_path(file_id)
    return send_file(p, as_attachment=True, download_name="hatali_satirlar.xlsx")


@bp.get("/imports")
@login_required("admin", "yetkili")
def list_imports():
    pharmacy_id = request.args.get("pharmacy_id", type=int)
    return ok(imports=_service.list_imports(pharmacy_id))


@bp.get("/imports/<int:imp_id>")
@login_required("admin", "yetkili")
def get_import(imp_id):
    q = (request.args.get("q") or "").strip()
    limit = min(max(request.args.get("limit", 100, type=int), 1), 1000)
    offset = max(request.args.get("offset", 0, type=int), 0)
    return ok(**_service.get_import_detail(imp_id, q, limit, offset))


@bp.delete("/imports/<int:imp_id>")
@login_required("admin")
def delete_import(imp_id):
    _service.delete_import(imp_id, g.user["id"])
    return ok()
