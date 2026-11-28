"""HTTP katmanı: istek ayrıştırma, yetki kontrolü ve yanıt üretimi."""
from flask import Flask

from common import err
from services.errors import ServiceError


def register_error_handlers(app: Flask) -> None:
    """ServiceError türlerini JSON hata yanıtlarına eşleyen işleyiciyi kaydeder."""

    @app.errorhandler(ServiceError)
    def _service_error(error: ServiceError):
        resp, status = err(error.message, error.status_code, **error.extra)
        for key, value in error.headers.items():
            resp.headers[key] = value
        return resp, status


def register_blueprints(app: Flask) -> None:
    """Tüm route blueprint'lerini uygulamaya kaydeder."""
    from routes.auth import bp as auth_bp
    from routes.count import bp as count_bp
    from routes.its import bp as its_bp
    from routes.pharmacies import bp as pharmacies_bp
    from routes.products import bp as products_bp
    from routes.report import bp as report_bp
    from routes.sessions import bp as sessions_bp
    from routes.stock import bp as stock_bp
    from routes.system import bp as system_bp
    from routes.users import bp as users_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(system_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(sessions_bp)
    app.register_blueprint(count_bp)
    app.register_blueprint(report_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(pharmacies_bp)
    app.register_blueprint(its_bp)
