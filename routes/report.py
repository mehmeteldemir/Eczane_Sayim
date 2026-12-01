"""Raporlar, kontrol listesi, miat aksiyonları, trend, çift kör ve imza HTTP uç noktaları."""
from flask import Blueprint, g, request, send_file

import config
from common import login_required, now, ok
from services.report_service import ReportService

bp = Blueprint("report", __name__, url_prefix="/api/sessions")
_service = ReportService()


@bp.get("/<int:sid>/report")
@login_required("admin", "yetkili")
def report(sid):
    query_args = {
        "status": request.args.get("status") or "",
        "only_diff": request.args.get("only_diff") in ("1", "true"),
        "kind": request.args.get("kind"),
        "reg_type": request.args.get("reg_type") or "",
        "cold_chain": request.args.get("cold_chain") or "",
        "special": request.args.get("special") in ("1", "true"),
        "q": request.args.get("q") or "",
        "min_diff_value": request.args.get("min_diff_value", type=float),
        "sort": request.args.get("sort"),
    }
    limit = min(max(request.args.get("limit", config.REPORT_DEFAULT_LIMIT, type=int), 1), config.REPORT_MAX_LIMIT)
    offset = max(request.args.get("offset", 0, type=int), 0)
    return ok(**_service.get_report(sid, query_args, limit, offset))


@bp.get("/<int:sid>/report/lots")
@login_required("admin", "yetkili")
def report_lots(sid):
    return ok(**_service.get_report_lots(sid))


@bp.get("/<int:sid>/report/export")
@login_required("admin", "yetkili")
def export_report(sid):
    buf = _service.export_report_excel(sid, g.user["id"])
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"sayim_raporu_{sid}_{now():%Y%m%d_%H%M}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@bp.get("/<int:sid>/report/export-pdf")
@login_required("admin", "yetkili")
def export_report_pdf(sid):
    buf, fname = _service.export_pdf_protocol(sid, g.user["id"])
    return send_file(
        buf,
        as_attachment=True,
        download_name=fname,
        mimetype="application/pdf",
    )


@bp.get("/<int:sid>/report/export-its")
@login_required("admin", "yetkili")
def export_its(sid):
    fmt = (request.args.get("format") or "txt").lower()
    buf, fname, mime = _service.export_its(sid, fmt, g.user["id"])
    return send_file(buf, as_attachment=True, download_name=fname, mimetype=mime)


@bp.get("/<int:sid>/report/export-stock")
@login_required("admin", "yetkili")
def export_stock(sid):
    fmt = (request.args.get("format") or "xlsx").lower()
    buf, fname, mime = _service.export_stock(sid, fmt, g.user["id"])
    return send_file(buf, as_attachment=True, download_name=fname, mimetype=mime)


@bp.get("/<int:sid>/report/product/<path:key>")
@login_required("admin", "yetkili")
def report_product_detail(sid, key):
    return ok(**_service.get_product_detail(sid, key))


@bp.get("/<int:sid>/recount-tasks")
@login_required()
def get_recount_tasks(sid):
    return ok(**_service.list_recount_tasks(sid, g.user))


@bp.post("/<int:sid>/recount-tasks")
@login_required("admin", "yetkili")
def create_recount_tasks(sid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.create_recount_tasks(sid, d, g.user)), 201


@bp.patch("/<int:sid>/recount-tasks/<int:tid>")
@login_required()
def update_recount_task(sid, tid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.update_recount_task(sid, tid, d, g.user))


@bp.delete("/<int:sid>/recount-tasks")
@login_required("admin", "yetkili")
def clear_recount_tasks(sid):
    only_checked = request.args.get("only_checked") in ("1", "true")
    return ok(**_service.clear_recount_tasks(sid, only_checked, g.user))


@bp.get("/<int:sid>/report/expiry-actions")
@login_required("admin", "yetkili")
def report_expiry_actions(sid):
    days = request.args.get("days", config.EXPIRY_WARN_DAYS, type=int)
    days = min(max(days or config.EXPIRY_WARN_DAYS, 1), 3650)
    return ok(**_service.get_expiry_actions(sid, days))


@bp.get("/<int:sid>/report/export-expiry-actions")
@login_required("admin", "yetkili")
def export_expiry_actions(sid):
    days = request.args.get("days", config.EXPIRY_WARN_DAYS, type=int)
    days = min(max(days or config.EXPIRY_WARN_DAYS, 1), 3650)
    fmt = (request.args.get("format") or "xlsx").lower()
    bucket = (request.args.get("bucket") or "all").lower()
    buf, fname, mime = _service.export_expiry_actions(sid, days, fmt, bucket, g.user["id"])
    return send_file(buf, as_attachment=True, download_name=fname, mimetype=mime)


@bp.get("/<int:sid>/report/trend")
@login_required("admin", "yetkili")
def report_trend(sid):
    req_prev_id = request.args.get("prev_session_id", type=int)
    return ok(**_service.get_trend(sid, req_prev_id))


@bp.get("/<int:sid>/blind-comparison")
@login_required("admin", "yetkili")
def blind_comparison(sid):
    only_conflict = request.args.get("only_conflict") in ("1", "true")
    return ok(**_service.get_blind_comparison(sid, only_conflict))


@bp.post("/<int:sid>/blind-resolve")
@login_required("admin", "yetkili")
def blind_resolve(sid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.resolve_blind(sid, d, g.user))


@bp.get("/<int:sid>/signatures")
@login_required("admin", "yetkili")
def get_signatures(sid):
    return ok(**_service.get_signatures(sid))


@bp.post("/<int:sid>/signatures")
@login_required("admin", "yetkili")
def save_signature(sid):
    d = request.get_json(silent=True) or {}
    return ok(**_service.save_signature(sid, d, g.user["id"])), 201


@bp.delete("/<int:sid>/signatures/<role_key>")
@login_required("admin", "yetkili")
def delete_signature(sid, role_key):
    deleted = _service.delete_signature(sid, role_key, g.user["id"])
    return ok(deleted=deleted)


@bp.get("/<int:sid>/report/expiry-analysis")
@login_required("admin", "yetkili")
def report_expiry_analysis(sid):
    only_multi_lot = request.args.get("only_multi_lot") in ("1", "true")
    return ok(**_service.get_expiry_analysis(sid, only_multi_lot=only_multi_lot))


@bp.get("/<int:sid>/report/export-expiry-analysis")
@login_required("admin", "yetkili")
def export_expiry_analysis(sid):
    only_multi_lot = request.args.get("only_multi_lot") in ("1", "true")
    buf, fname, mime = _service.export_expiry_analysis_excel(sid, only_multi_lot, g.user["id"])
    return send_file(buf, as_attachment=True, download_name=fname, mimetype=mime)


@bp.get("/<int:sid>/report/operations")
@login_required("admin", "yetkili")
def report_operations(sid):
    return ok(**_service.get_operations_report(sid))


@bp.get("/<int:sid>/report/export-operations")
@login_required("admin", "yetkili")
def export_operations(sid):
    buf, fname, mime = _service.export_operations_excel(sid, g.user["id"])
    return send_file(buf, as_attachment=True, download_name=fname, mimetype=mime)
