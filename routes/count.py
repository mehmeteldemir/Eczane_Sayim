"""Sayım okutma, Excel aktarımı, düzenleme ve canlı ilerleme HTTP uç noktaları."""
from flask import Blueprint, g, jsonify, request, send_file

from common import login_required, ok
from services.count_service import CountService

bp = Blueprint("count", __name__, url_prefix="/api/sessions")
_service = CountService()


def _items_query_args() -> dict:
    return {
        "q": request.args.get("q") or "",
        "kind": request.args.get("kind") or "",
        "area": request.args.get("area") or "",
        "user_id": request.args.get("user_id", type=int),
        "count_pass": request.args.get("count_pass", type=int),
        "mine": request.args.get("mine") in ("1", "true"),
        "include_deleted": request.args.get("include_deleted") in ("1", "true"),
    }


@bp.post("/<int:sid>/scan")
@login_required()
def scan(sid):
    d = request.get_json(silent=True) or {}
    return jsonify(_service.scan(sid, d, g.user))


@bp.post("/<int:sid>/scan-batch")
@login_required()
def scan_batch(sid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.scan_batch(sid, d, g.user))


@bp.get("/import-template")
@login_required()
def scan_import_template():
    buf = _service.build_import_template()
    return send_file(
        buf,
        as_attachment=True,
        download_name="sayim_sablonu.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.post("/<int:sid>/import-excel")
@login_required()
def import_excel_scans(sid):
    f = request.files.get("file")
    dry_run = str(request.form.get("dry_run") or "").strip().lower() in ("1", "true", "evet", "yes")
    skip_header_arg = str(request.form.get("skip_header") or "auto").strip().lower()
    allow_drug_raw = str(request.form.get("allow_drug_barcode") or "1").strip().lower()
    allow_drug_barcode = allow_drug_raw not in ("0", "false", "hayir", "hayır", "no")
    req_area = str(request.form.get("area") or "").strip()[:40]
    res = _service.import_excel_scans(
        sid,
        f,
        dry_run=dry_run,
        skip_header_arg=skip_header_arg,
        allow_drug_barcode=allow_drug_barcode,
        req_area=req_area,
        user=g.user,
    )
    return ok(**res)


@bp.get("/<int:sid>/catalog-search")
@login_required()
def session_catalog_search(sid):
    q = (request.args.get("q") or "").strip()
    return ok(items=_service.catalog_search(sid, q, g.user))


@bp.post("/<int:sid>/manual-add")
@login_required()
def manual_add_scan(sid):
    d = request.get_json(silent=True) or {}
    return jsonify(_service.manual_add(sid, d, g.user))


@bp.post("/<int:sid>/undo")
@login_required()
def undo_last(sid):
    return ok(removed=_service.undo_last(sid, g.user))


@bp.delete("/<int:sid>/items/<int:iid>")
@login_required()
def delete_item(sid, iid):
    _service.delete_item(sid, iid, g.user)
    return ok()


@bp.patch("/<int:sid>/items/<int:iid>")
@login_required()
def edit_item(sid, iid):
    d = request.get_json(silent=True) or {}
    qty = _service.edit_item(sid, iid, d.get("qty"), g.user)
    return ok(qty=qty)


@bp.get("/<int:sid>/items")
@login_required()
def list_items(sid):
    limit = min(max(request.args.get("limit", 50, type=int), 1), 500)
    offset = max(request.args.get("offset", 0, type=int), 0)
    return ok(**_service.list_items(sid, _items_query_args(), g.user, limit, offset))


@bp.get("/<int:sid>/items/export")
@login_required()
def export_items_excel(sid):
    buf, fname = _service.export_items_excel(sid, _items_query_args(), g.user)
    return send_file(
        buf,
        as_attachment=True,
        download_name=fname,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.get("/<int:sid>/anomalies")
@login_required("admin", "yetkili")
def session_anomalies(sid):
    return ok(**_service.get_anomalies(sid, g.user))


@bp.get("/<int:sid>/progress")
@login_required("admin", "yetkili")
def progress(sid):
    return ok(**_service.get_progress(sid, g.user))
