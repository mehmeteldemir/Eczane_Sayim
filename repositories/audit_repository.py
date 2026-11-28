"""Denetim kaydı (audit_log) veri erişimi."""


class AuditRepository:
    """audit_log tablosuna yazma işlemlerini kapsüller."""

    def __init__(self, connection):
        self._connection = connection

    def record(self, user_id, action: str, detail: str = "") -> None:
        """Bir denetim kaydı ekler."""
        self._connection.execute(
            "INSERT INTO audit_log(user_id, action, detail) VALUES (?,?,?)",
            (user_id, action, detail),
        )
