"""Sayım uygulaması giriş noktası ve Flask uygulama fabrikası (app factory)."""
import logging
import time

from flask import Flask, g, request

import config
import db
import maintenance
import routes
import security
import server
from common import err
from services.auth_service import reset_login_rate_limiter  # noqa: F401
from services.system_service import (  # noqa: F401
    get_lan_ips,
    run_scheduled_backup_if_due,
    start_backup_scheduler,
)

logger = logging.getLogger("sayim")

SSE_TOKEN_RECHECK_SEC = config.SSE_TOKEN_RECHECK_SEC

_CSP_POLICY = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)


def create_app() -> Flask:
    """Yapılandırılmış Flask uygulamasını oluşturur ve tüm katmanları bağlar."""
    flask_app = Flask(__name__)
    flask_app.json.ensure_ascii = False
    flask_app.secret_key = security.resolve_secret_key(config.SECRET_KEY, config.BASE_DIR)
    flask_app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    flask_app.config["TEMPLATES_AUTO_RELOAD"] = True
    flask_app.config["MAX_CONTENT_LENGTH"] = config.MAX_UPLOAD_MB * 1024 * 1024
    flask_app.config["STARTED_MONOTONIC"] = time.monotonic()

    @flask_app.before_request
    def _block_during_maintenance():
        if request.path.startswith("/api/"):
            if request.path == "/api/events":
                if maintenance.is_active():
                    resp, status = err(
                        "Sistem bakımda (yedek geri yükleniyor). Lütfen birazdan tekrar deneyin.",
                        503,
                    )
                    resp.headers["Retry-After"] = "10"
                    return resp, status
                return None
            if not maintenance.try_enter_request():
                resp, status = err(
                    "Sistem bakımda (yedek geri yükleniyor). Lütfen birazdan tekrar deneyin.",
                    503,
                )
                resp.headers["Retry-After"] = "10"
                return resp, status
            g._maintenance_tracked = True
        return None

    @flask_app.teardown_request
    def _release_maintenance_tracking(_exc=None):
        if getattr(g, "_maintenance_tracked", False):
            g._maintenance_tracked = False
            maintenance.exit_request()

    @flask_app.after_request
    def _apply_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(self), microphone=(), geolocation=()")
        response.headers.setdefault("Content-Security-Policy", _CSP_POLICY)
        if config.HTTPS_ENABLED or request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.path.startswith("/api/") and request.path != "/api/events":
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("Pragma", "no-cache")
        return response

    routes.register_error_handlers(flask_app)
    routes.register_blueprints(flask_app)

    @flask_app.errorhandler(404)
    def _404(_):
        return err("Bulunamadı", 404)

    @flask_app.errorhandler(405)
    def _405(_):
        return err("Yöntem desteklenmiyor", 405)

    @flask_app.errorhandler(413)
    def _413(_):
        return err(f"Dosya çok büyük (en fazla {config.MAX_UPLOAD_MB} MB)", 413)

    @flask_app.errorhandler(500)
    def _500(e):
        logger.error(
            "İşlenmeyen hata: %s %s",
            request.method,
            request.path,
            exc_info=getattr(e, "original_exception", None) or e,
        )
        detail = ""
        if config.DEBUG_ERRORS:
            orig = getattr(e, "original_exception", None) or e
            detail = f": {type(orig).__name__}: {orig}"
        return err("Sunucu hatası" + detail, 500)

    return flask_app


app = create_app()


if __name__ == "__main__":
    from logging_setup import configure_logging

    configure_logging(config.LOG_DIR)
    db.init_db()
    logger.info("Sayım sunucusu başlatılıyor (%s:%s)", config.HOST, config.PORT)
    start_backup_scheduler()
    lan_urls = [server.build_url(ip) for ip in get_lan_ips()]
    print("=" * 56)
    print(f"  Yerel Erişim : {server.build_url('127.0.0.1')}")
    for u in lan_urls:
        print(f"  Ağ / Mobil   : {u}")
    print("=" * 56)
    server.serve_app(app, get_lan_ips())
