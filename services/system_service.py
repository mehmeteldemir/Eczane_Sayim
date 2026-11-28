"""Sistem yönetimi, yedekleme, bütünlük kontrolü, ayarlar ve ağ bilgisi servisi."""
import logging
import os
import re
import socket
import threading
import time
from datetime import datetime

import config
import db
import maintenance
from common import FMT, now_str
from repositories.audit_repository import AuditRepository
from repositories.user_repository import UserRepository
from services.errors import (
    ConflictError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
    ValidationError,
)

logger = logging.getLogger("sayim")
BACKUP_NAME_RE = re.compile(r"^sayim_\d{8}_\d{6}(?:_\d{1,3})?\.db$")

_scheduler_started = False
_scheduler_lock = threading.Lock()


def get_lan_ips() -> list[str]:
    """Yerel ağ (LAN) IPv4 adreslerini tespit eder."""
    ips = []
    for target in (("8.8.8.8", 80), ("10.255.255.255", 1)):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.connect(target)
                ip = s.getsockname()[0]
                if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                    ips.append(ip)
            finally:
                s.close()
        except OSError:
            pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            if ip and not ip.startswith(("127.", "169.254.")) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def run_scheduled_backup_if_due(now_dt: datetime | None = None) -> dict | None:
    """Otomatik yedekleme aralığı dolduysa yeni yedek alır ve bütünlüğünü doğrular."""
    hours = int(config.AUTO_BACKUP_HOURS or 0)
    if hours <= 0:
        return None
    ref_now = now_dt or datetime.now()
    existing = db.list_backups()
    if existing:
        try:
            latest_dt = datetime.strptime(existing[0]["created_at"], FMT)
            age_sec = (ref_now - latest_dt).total_seconds()
            if age_sec < hours * 3600:
                return None
        except ValueError:
            pass
    info = db.create_backup()
    chk = db.check_integrity(info["filename"])
    with db.get_conn() as conn:
        AuditRepository(conn).record(
            None,
            "zamanlanmis_yedek",
            f"{info['filename']} (butunluk={'ok' if chk['ok'] else 'hata'})",
        )
    return {**info, "integrity_ok": chk["ok"]}


def start_backup_scheduler() -> None:
    """Arka planda periyodik yedekleme iş parçacığını bir kez başlatır."""
    global _scheduler_started
    with _scheduler_lock:
        if _scheduler_started:
            return
        _scheduler_started = True

    def _loop():
        while True:
            time.sleep(60)
            if maintenance.is_active():
                continue
            try:
                result = run_scheduled_backup_if_due()
                if result:
                    logger.info(
                        "Zamanlanmış yedek alındı: %s (bütünlük=%s)",
                        result["filename"],
                        result["integrity_ok"],
                    )
            except Exception:
                logger.exception("Zamanlanmış yedekleme başarısız")

    t = threading.Thread(target=_loop, name="sayim-auto-backup", daemon=True)
    t.start()


class SystemService:
    """Sağlık, denetim kaydı, ayarlar ve yedekleme işlemlerini yürütür."""

    def __init__(self, conn_factory=None, user_repo_cls=UserRepository, audit_cls=AuditRepository):
        self._conn_factory = conn_factory
        self._user_repo_cls = user_repo_cls
        self._audit_cls = audit_cls

    def _conn(self):
        return self._conn_factory() if self._conn_factory is not None else db.get_conn()

    def check_health(self, started_monotonic: float) -> dict:
        """Veritabanı bağlantısını sınar ve sunucu çalışma süresini döner."""
        try:
            with self._conn() as conn:
                conn.execute("SELECT 1").fetchone()
        except Exception:
            raise ServiceUnavailableError("Veritabanı erişilemiyor")
        ts = now_str()
        return {
            "status": "ok",
            "db": "ok",
            "uptime_sec": int(time.monotonic() - started_monotonic),
            "server_time": ts,
            "time": ts,
        }

    def list_audit(self, q: str, action: str, limit: int) -> list[dict]:
        """Denetim kayıtlarını listeler."""
        with self._conn() as conn:
            rows = self._user_repo_cls(conn).list_audit_logs(q, action, limit)
        return [dict(r) for r in rows]

    def get_public_config(self) -> dict:
        """İstemci arayüzünün ihtiyaç duyduğu salt-okunur ayarları döner."""
        return {
            "show_stock_to_counter": config.SHOW_STOCK_TO_COUNTER,
            "max_qty_per_scan": config.MAX_QTY_PER_SCAN,
            "undo_window_minutes": config.UNDO_WINDOW_MINUTES,
            "expiry_warn_days": config.EXPIRY_WARN_DAYS,
            "expired_policy": config.EXPIRED_POLICY,
            "require_datamatrix_for_drugs": config.REQUIRE_DATAMATRIX_FOR_DRUGS,
            "diff_tolerance_qty": config.DIFF_TOLERANCE_QTY,
            "diff_tolerance_pct": config.DIFF_TOLERANCE_PCT,
            "anomaly_high_qty": config.ANOMALY_HIGH_QTY,
            "auto_backup_hours": config.AUTO_BACKUP_HOURS,
            "max_upload_mb": config.MAX_UPLOAD_MB,
        }

    def list_backups(self) -> list[dict]:
        """Mevcut yedek dosyalarını listeler."""
        return db.list_backups()

    def create_backup(self, user_id: int) -> dict:
        """Yeni veritabanı yedeği alır ve denetim kaydına işler."""
        info = db.create_backup()
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "yedek_alindi", info["filename"])
        return info

    def resolve_backup_path(self, filename: str) -> str:
        """İndirilecek yedek dosyasının güvenli tam yolunu döner."""
        if not BACKUP_NAME_RE.match(filename):
            raise ValidationError("Geçersiz yedek dosya adı")
        path = os.path.abspath(os.path.join(config.BACKUP_DIR, filename))
        if not os.path.isfile(path):
            raise NotFoundError("Yedek bulunamadı")
        return path

    def restore_backup(self, filename: str, user_id: int, username: str) -> dict:
        """Bakım penceresi altında yedeği geri yükler."""
        try:
            with maintenance.maintenance_window():
                info = db.restore_backup(filename)
        except RuntimeError as e:
            raise ConflictError(str(e))
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))
        logger.warning("Yedek geri yüklendi: %s (kullanıcı=%s)", filename, username)
        with self._conn() as conn:
            self._audit_cls(conn).record(
                user_id,
                "yedek_geri_yuklendi",
                f"{filename} (önceki: {info['safety_backup']})",
            )
        return info

    def delete_backup(self, filename: str, user_id: int) -> dict:
        """Yedek dosyasını siler."""
        try:
            info = db.delete_backup(filename)
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "yedek_silindi", filename)
        return info

    def check_integrity(self) -> dict:
        """Canlı veritabanının bütünlük kontrolünü çalıştırır."""
        try:
            return db.check_integrity(None)
        except Exception:
            logger.exception("Veritabanı bütünlük kontrolü başarısız")
            raise ServiceError(
                "Bütünlük kontrolü çalıştırılamadı; ayrıntılar sunucu logunda",
                status_code=500,
            )

    def verify_backup(self, filename: str) -> dict:
        """Belirtilen yedek dosyasının bütünlüğünü kontrol eder."""
        try:
            return db.check_integrity(filename)
        except ValueError as e:
            raise ValidationError(str(e))
        except FileNotFoundError as e:
            raise NotFoundError(str(e))

    def get_settings(self) -> dict:
        """Canlı düzenlenebilir ayarları döner."""
        return config.get_editable_settings()

    def update_settings(self, data: dict, user_id: int) -> dict:
        """Canlı ayarları doğrular, diske yazar ve denetim kaydına işler."""
        try:
            updated = config.update_settings(data)
        except ValueError as e:
            raise ValidationError(str(e))
        summary = ", ".join(f"{k}={updated[k]}" for k in sorted(data) if k in updated)
        with self._conn() as conn:
            self._audit_cls(conn).record(user_id, "ayarlar_guncellendi", summary[:240])
        return updated
