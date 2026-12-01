"""WSGI sunucusunu HTTP (Waitress) veya HTTPS (Cheroot + TLS) olarak başlatır."""
import logging

import certs
import config

logger = logging.getLogger("sayim.server")


def url_scheme() -> str:
    """Yapılandırmaya göre 'https' veya 'http' döner."""
    return "https" if config.HTTPS_ENABLED else "http"


def build_url(host: str) -> str:
    """Verilen IP/host için tam erişim adresini üretir."""
    return f"{url_scheme()}://{host}:{config.PORT}"


def serve_app(wsgi_app, lan_ips: list[str]) -> None:
    """Uygulamayı yapılandırmaya uygun sunucuyla bloklayarak çalıştırır."""
    if config.HTTPS_ENABLED:
        _serve_https(wsgi_app, lan_ips)
        return
    _serve_http(wsgi_app)


def _serve_http(wsgi_app) -> None:
    try:
        from waitress import serve
    except ImportError:
        wsgi_app.run(host=config.HOST, port=config.PORT, threaded=True, use_reloader=False)
        return
    logger.info("HTTP sunucusu başlatılıyor (%s:%s)", config.HOST, config.PORT)
    serve(wsgi_app, host=config.HOST, port=config.PORT, threads=config.WAITRESS_THREADS)


def _serve_https(wsgi_app, lan_ips: list[str]) -> None:
    from cheroot.ssl.builtin import BuiltinSSLAdapter
    from cheroot.wsgi import Server

    if certs.ensure_self_signed_cert(config.SSL_CERT_FILE, config.SSL_KEY_FILE, lan_ips):
        logger.warning("Kendinden imzalı sertifika üretildi: %s", config.SSL_CERT_FILE)
    server = Server((config.HOST, config.PORT), wsgi_app, numthreads=config.WAITRESS_THREADS)
    server.ssl_adapter = BuiltinSSLAdapter(config.SSL_CERT_FILE, config.SSL_KEY_FILE)
    logger.info("HTTPS sunucusu başlatılıyor (%s:%s)", config.HOST, config.PORT)
    try:
        server.start()
    finally:
        server.stop()


if __name__ == "__main__":
    print(build_url("127.0.0.1"))
