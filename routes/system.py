"""Sistem, yedekleme, ayarlar, dashboard ve SSE canlı akış HTTP uç noktaları."""
from functools import lru_cache
from pathlib import Path
import queue
import sys
import time

from flask import Blueprint, Response, current_app, g, render_template, request, send_file, stream_with_context

import config
import events
import maintenance
from common import err, login_required, now_str, ok
from services.auth_service import AuthService
from services.dashboard_service import DashboardService
from services.system_service import SystemService

bp = Blueprint("system", __name__)
_system_service = SystemService()
_dashboard_service = DashboardService()
_auth_service = AuthService()


def _sse_recheck_interval() -> float:
    app_mod = sys.modules.get("app")
    if app_mod is not None and hasattr(app_mod, "SSE_TOKEN_RECHECK_SEC"):
        return float(app_mod.SSE_TOKEN_RECHECK_SEC)
    return float(config.SSE_TOKEN_RECHECK_SEC)


@lru_cache(maxsize=1)
def _asset_version() -> str:
    """Statik CSS/JS dosyalarının en güncel değişiklik zamanından önbellek sürümü üretir."""
    static_root = Path(config.BASE_DIR) / "static"
    latest = 0
    for sub in ("css", "js"):
        base = static_root / sub
        if not base.exists():
            continue
        for p in base.rglob("*"):
            if p.is_file():
                try:
                    mtime = int(p.stat().st_mtime)
                    if mtime > latest:
                        latest = mtime
                except OSError:
                    continue
    return str(latest or 1)


@bp.get("/")
def index():
    return render_template("index.html", asset_version=_asset_version())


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


@bp.get("/api/system/mobile-connect")
@login_required()
def mobile_connect():
    selected_ip = (request.args.get("ip") or "").strip() or None
    return ok(**_system_service.get_mobile_connect_info(selected_ip))


@bp.get("/sertifika.crt")
def download_ca_certificate():
    """Telefon ve bilgisayarların HTTPS uyarısını kaldırmak için kuracağı genel kök CA sertifikasını indirir."""
    ca_path = _system_service.resolve_ca_cert_path()
    return send_file(
        ca_path,
        as_attachment=True,
        download_name="sayim_ca.crt",
        mimetype="application/x-x509-ca-cert",
    )


@bp.get("/api/backups")
@login_required("admin")
def list_backups():
    return ok(backups=_system_service.list_backups())


@bp.get("/api/backups/sync-status")
@login_required("admin")
def backup_sync_status():
    return ok(sync=_system_service.get_backup_sync_status())


@bp.post("/api/backups/sync-test")
@login_required("admin")
def test_backup_sync():
    data = request.get_json(silent=True) or {}
    path_override = data.get("backup_sync_dir") if "backup_sync_dir" in data else None
    return ok(**_system_service.test_backup_sync_dir(path_override))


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
    info = _system_service.restore_backup(
        filename,
        g.user["id"],
        g.user["username"],
        current_token=g.token,
        expires_at=g.user.get("expires_at"),
    )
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


def _resolve_sse_token() -> tuple[str | None, int, str]:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip(), 200, ""
    if request.args.get("token"):
        return None, 401, "Güvenlik gereği token URL parametresiyle taşınamaz; /api/events/ticket kullanın"
    ticket = (request.args.get("ticket") or "").strip()
    if ticket:
        consumed = events.consume_ticket(ticket)
        if not consumed:
            return None, 401, "SSE bileti geçersiz, süresi dolmuş veya daha önce kullanılmış"
        return consumed[0], 200, ""
    cookie_token = (request.cookies.get(config.SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        return cookie_token, 200, ""
    return None, 401, "Oturum gerekli"


def _drain_pending_sse(q: queue.Queue, filter_sid: int | None):
    while True:
        try:
            msg = q.get_nowait()
        except queue.Empty:
            return
        if filter_sid is None or msg.get("session_id") in (None, filter_sid):
            yield events.format_sse("update", msg, event_id=msg.get("seq"))


def _sse_stream(token: str, filter_sid: int | None, once: bool):
    with events.subscribe() as q:
        if q is None:
            yield events.format_sse("busy", {"ok": False, "reason": "max_subscribers"})
            return
        yield events.format_sse("connected", {"ok": True, "server_time": now_str()})
        if once:
            yield from _drain_pending_sse(q, filter_sid)
            return

        last_auth_check = time.monotonic()
        while True:
            if maintenance.is_active():
                yield events.format_sse("closed", {"ok": False, "reason": "maintenance"})
                return
            recheck_sec = _sse_recheck_interval()
            try:
                msg = q.get(timeout=15.0)
                is_keepalive = False
            except queue.Empty:
                msg = None
                is_keepalive = True

            if msg is events.EVICTED:
                yield events.format_sse("closed", {"ok": False, "reason": "evicted"})
                return

            now_mono = time.monotonic()
            if now_mono - last_auth_check >= recheck_sec:
                still_ok, _, _ = _auth_service.validate_sse_token(token)
                if not still_ok:
                    yield events.format_sse("expired", {"ok": False, "reason": "token_expired"})
                    return
                last_auth_check = now_mono

            if is_keepalive:
                yield ": keepalive\n\n"
            elif filter_sid is None or msg.get("session_id") in (None, filter_sid):
                yield events.format_sse("update", msg, event_id=msg.get("seq"))


@bp.get("/api/events")
def sse_events():
    token, status_code, msg_err = _resolve_sse_token()
    if not token:
        return err(msg_err, status_code)

    valid, status_code, msg_err = _auth_service.validate_sse_token(token)
    if not valid:
        return err(msg_err, status_code)

    filter_sid = request.args.get("session_id", type=int)
    once = request.args.get("once") in ("1", "true")
    return Response(
        stream_with_context(_sse_stream(token, filter_sid, once)),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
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
