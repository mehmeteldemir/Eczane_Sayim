"""Servis katmanının fırlattığı, HTTP durum koduna eşlenen iş hataları."""


class ServiceError(Exception):
    """Tüm iş hatalarının tabanı; route katmanı bunu JSON hata yanıtına çevirir."""

    status_code = 400

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
        **extra,
    ):
        super().__init__(message)
        self.message = message
        if status_code is not None:
            self.status_code = status_code
        self.headers = headers or {}
        self.extra = extra


class ValidationError(ServiceError):
    """Girdi doğrulaması başarısız olduğunda fırlatılır (400)."""

    status_code = 400


class UnauthorizedError(ServiceError):
    """Kimlik doğrulama başarısız olduğunda veya oturum geçersizse fırlatılır (401)."""

    status_code = 401


class ForbiddenError(ServiceError):
    """Kullanıcının işleme yetkisi olmadığında fırlatılır (403)."""

    status_code = 403


class NotFoundError(ServiceError):
    """İstenen kayıt bulunamadığında fırlatılır (404)."""

    status_code = 404


class ConflictError(ServiceError):
    """Kayıt mevcut durumla çakıştığında fırlatılır (409)."""

    status_code = 409


class UnprocessableError(ServiceError):
    """Dosya veya toplu işlem doğrulama hatalarında fırlatılır (422)."""

    status_code = 422


class LockedError(ServiceError):
    """Hesap geçici olarak kilitliyse fırlatılır (423)."""

    status_code = 423


class TooManyRequestsError(ServiceError):
    """İstek sınırı aşıldığında fırlatılır (429)."""

    status_code = 429


class GatewayError(ServiceError):
    """Dış servis (İTS vb.) iletişim hatasında fırlatılır (varsayılan 502)."""

    status_code = 502


class ServiceUnavailableError(ServiceError):
    """Servis geçici olarak erişilemediğinde fırlatılır (503)."""

    status_code = 503
