"""Ürün kataloğu HTTP uç noktaları."""
from flask import Blueprint, g, request, send_file

from common import login_required, now, ok
from services.product_service import ProductService

bp = Blueprint("products", __name__, url_prefix="/api/products")
_service = ProductService()


def _filters_from_args() -> dict:
    return {
        "q": (request.args.get("q") or "").strip(),
        "kind": request.args.get("kind") or "",
        "has_price": request.args.get("has_price") or "",
        "reg_type": request.args.get("reg_type") or "",
        "cold_chain": request.args.get("cold_chain") or "",
        "special": request.args.get("special") or "",
    }


@bp.get("")
@login_required("admin", "yetkili")
def list_products():
    limit = min(max(request.args.get("limit", 100, type=int), 1), 500)
    offset = max(request.args.get("offset", 0, type=int), 0)
    return ok(**_service.list_products(_filters_from_args(), limit, offset))


@bp.post("")
@login_required("admin", "yetkili")
def create_product():
    d = request.get_json(silent=True) or {}
    return ok(product=_service.create_product(d, g.user["id"])), 201


@bp.patch("/<path:key>")
@login_required("admin", "yetkili")
def update_product(key):
    d = request.get_json(silent=True) or {}
    return ok(product=_service.update_product(key, d, g.user["id"]))


@bp.delete("/<path:key>")
@login_required("admin", "yetkili")
def delete_product(key):
    _service.delete_product(key, g.user["id"])
    return ok(deleted=key)


@bp.post("/bulk-delete")
@login_required("admin", "yetkili")
def bulk_delete_products():
    d = request.get_json(silent=True) or {}
    deleted_count = _service.bulk_delete_products(d.get("keys"), g.user["id"])
    return ok(deleted=deleted_count)


@bp.post("/import/preview")
@login_required("admin", "yetkili")
def import_preview():
    f = request.files.get("file")
    payload = request.get_json(silent=True) or {}
    return ok(**_service.preview_import(f, payload))


@bp.post("/import")
@login_required("admin", "yetkili")
def import_catalog():
    d = request.get_json(silent=True) or {}
    return ok(**_service.import_catalog(d, g.user["id"]))


@bp.get("/import/error-report/<file_id>")
@login_required("admin", "yetkili")
def import_error_report(file_id):
    p = _service.get_error_report_path(file_id)
    return send_file(p, as_attachment=True, download_name="katalog_hatali_satirlar.xlsx")


@bp.get("/export")
@login_required("admin", "yetkili")
def export_products():
    buf = _service.export_products_excel(_filters_from_args())
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"urun_katalogu_{now():%Y%m%d_%H%M}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
