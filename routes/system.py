"""Sistem, yedekleme, ayarlar, dashboard ve SSE canlı akış HTTP uç noktaları."""
import queue
import sys
import time

from flask import Blueprint, Response, current_app, g, render_template, request, send_file, stream_with_context

import events
from common import err, login_required, now_str, ok
from services.auth_service import AuthService
from services.dashboard_service import DashboardService
from services.system_service import SystemService

bp = Blueprint("system", __name__)
_system_service = SystemService()
_dashboard_service = DashboardService()
_auth_service = AuthService()

DEFAULT_SSE_TOKEN_RECHECK_SEC = 30.0


def _sse_recheck_interval() -> float:
    app_mod = sys.modules.get("app")
    if app_mod is not None and hasattr(app_mod, "SSE_TOKEN_RECHECK_SEC"):
        return float(app_mod.SSE_TOKEN_RECHECK_SEC)
    return DEFAULT_SSE_TOKEN_RECHECK_SEC


@bp.get("/")
def index():
    return render_template("index.html")


@bp.get("/api/health")
def health():
    started = current_app.config.get("STARTED_MONOTONIC", time.monotonic())
    return ok(**_system_service.check_health(started))


@bp.get("/api/audit")
@login_required("admin")
def audit_log():
    limit = min(max(request.args.get("limit", 100, type=int), 1), 500)
    q = (request.args.get("q") or "").strip()
    action = (request.args.get("action") or "").strip()
    return ok(items=_system_service.list_audit(q, action, limit))


@bp.get("/api/config")
@login_required()
def app_config():
    return ok(config=_system_service.get_public_config())


@bp.get("/api/backups")
@login_required("admin")
def list_backups():
    return ok(backups=_system_service.list_backups())


@bp.post("/api/backups")
@login_required("admin")
def create_backup():
    info = _system_service.create_backup(g.user["id"])
    return ok(backup=info), 201


@bp.get("/api/backups/<filename>")
@login_required("admin")
def download_backup(filename):
    path = _system_service.resolve_backup_path(filename)
    return send_file(path, as_attachment=True, download_name=filename)


@bp.post("/api/backups/<filename>/restore")
@login_required("admin")
def restore_backup_route(filename):
    info = _system_service.restore_backup(filename, g.user["id"], g.user["username"])
    return ok(**info)


@bp.delete("/api/backups/<filename>")
@login_required("admin")
def delete_backup_route(filename):
    info = _system_service.delete_backup(filename, g.user["id"])
    return ok(**info)


@bp.get("/api/system/integrity")
@login_required("admin")
def system_integrity_route():
    return ok(integrity=_system_service.check_integrity())


@bp.get("/api/backups/<filename>/verify")
@login_required("admin")
def verify_backup_route(filename):
    return ok(integrity=_system_service.verify_backup(filename))


@bp.post("/api/events/ticket")
@login_required("admin", "yetkili")
def create_sse_ticket():
    ticket = events.issue_ticket(g.token, g.user["id"])
    return ok(ticket=ticket, expires_in=int(events.SSE_TICKET_TTL_SEC))


@bp.get("/api/events")
def sse_events():
    auth = request.headers.get("Authorization", "")
    token = ""
    if auth.startswith("Bearer "):
        token = auth[7:].strip()
    else:
        if request.args.get("token"):
            return err("Güvenlik gereği token URL parametresiyle taşınamaz; /api/events/ticket kullanın", 401)
        ticket = (request.args.get("ticket") or "").strip()
        if not ticket:
            return err("Oturum gerekli", 401)
        consumed = events.consume_ticket(ticket)
        if not consumed:
            return err("SSE bileti geçersiz, süresi dolmuş veya daha önce kullanılmış", 401)
        token, _ = consumed

    valid, status_code, msg_err = _auth_service.validate_sse_token(token)
    if not valid:
        return err(msg_err, status_code)

    filter_sid = request.args.get("session_id", type=int)
    once = request.args.get("once") in ("1", "true")

    def _stream():
        with events.subscribe() as q:
            if q is None:
                yield events.format_sse("busy", {"ok": False, "reason": "max_subscribers"})
                return
            yield events.format_sse("connected", {"ok": True, "server_time": now_str()})
            if once:
                while True:
                    try:
                        msg = q.get_nowait()
                    except queue.Empty:
                        break
                    if filter_sid is None or msg.get("session_id") in (None, filter_sid):
                        yield events.format_sse("update", msg, event_id=msg.get("seq"))
                return

            last_auth_check = time.monotonic()
            while True:
                recheck_sec = _sse_recheck_interval()
                try:
                    msg = q.get(timeout=15.0)
                    now_mono = time.monotonic()
                    if now_mono - last_auth_check >= recheck_sec:
                        still_ok, _, _ = _auth_service.validate_sse_token(token)
                        if not still_ok:
                            yield events.format_sse("expired", {"ok": False, "reason": "token_expired"})
                            return
                        last_auth_check = now_mono
                    if filter_sid is None or msg.get("session_id") in (None, filter_sid):
                        yield events.format_sse("update", msg, event_id=msg.get("seq"))
                except queue.Empty:
                    now_mono = time.monotonic()
                    if now_mono - last_auth_check >= recheck_sec:
                        still_ok, _, _ = _auth_service.validate_sse_token(token)
                        if not still_ok:
                            yield events.format_sse("expired", {"ok": False, "reason": "token_expired"})
                            return
                        last_auth_check = now_mono
                    yield ": keepalive\n\n"

    return Response(
        stream_with_context(_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@bp.get("/api/settings")
@login_required("admin")
def get_settings_route():
    return ok(settings=_system_service.get_settings())


@bp.patch("/api/settings")
@login_required("admin")
def update_settings_route():
    data = request.get_json(silent=True) or {}
    return ok(settings=_system_service.update_settings(data, g.user["id"]))


@bp.get("/api/dashboard")
@login_required("admin", "yetkili")
def dashboard():
    session_id = request.args.get("session_id", type=int)
    return ok(**_dashboard_service.get_dashboard(session_id))
